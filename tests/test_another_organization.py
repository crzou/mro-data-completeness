"""Another organization is assessed with its own failure modes file and no change to the package."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from mro_completeness.assess import assess
from mro_completeness.connectors import load_dataset
from mro_completeness.domain import load_domain
from mro_completeness.model import STATUS_READY, Assessment
from mro_completeness.report import render_report

FACTORY_FAILURE_MODES = """
[asset_types.pump]
part_number_prefix = "PMP-"
sensor_normal_ranges = { pressure_bar = [2.0, 6.0] }
failure_modes = { seal_leak = ["seal", "dripping"], impeller_wear = ["impeller", "low flow"] }

[asset_types.conveyor]
failure_modes = { belt_tear = ["belt", "torn"] }
"""
ASSETS = """asset_id,asset_name,asset_type,location,installed_on
P-01,Coolant pump 1,pump,Hall A,2019-03-01
P-02,Coolant pump 2,pump,Hall B,2019-03-01
B-01,Packing belt 1,conveyor,Hall A,2020-06-15
"""
# Five complete seal leaks on P-01, one more written as "pump 2", and one belt repair.
WORK_ORDERS = """work_order_id,asset_ref,work_type,reported_at,completed_at,symptom_text,failure_mode,technician,labor_hours
F-1,P-01,corrective,2025-01-10T08:00,2025-01-10T11:00,Seal dripping,seal_leak,R. Diaz,3
F-2,P-01,corrective,2025-02-10T08:00,2025-02-10T11:00,Seal dripping,seal_leak,R. Diaz,3
F-3,P-01,corrective,2025-03-10T08:00,2025-03-10T11:00,Seal dripping,seal_leak,R. Diaz,3
F-4,P-01,corrective,2025-04-10T08:00,2025-04-10T11:00,Seal dripping,seal_leak,R. Diaz,3
F-5,P-01,corrective,2025-05-10T08:00,2025-05-10T11:00,Seal dripping,seal_leak,R. Diaz,3
F-6,pump 2,corrective,2025-06-10T08:00,2025-06-10T11:00,Low flow,,R. Diaz,3
F-7,B-01,corrective,2025-07-10T08:00,2025-07-10T11:00,Belt torn,belt_tear,R. Diaz,2
"""
PARTS_ISSUES = """issue_id,work_order_id,part_number,part_description,quantity,issued_at
I-1,F-1,PMP-10,Shaft seal,1,2025-01-10T09:00
I-2,F-2,PMP-10,Shaft seal,1,2025-02-10T09:00
I-3,F-3,PMP-10,Shaft seal,1,2025-03-10T09:00
I-4,F-4,PMP-10,Shaft seal,1,2025-04-10T09:00
I-5,F-5,PMP-10,Shaft seal,1,2025-05-10T09:00
I-7,F-7,BLT-20,Belt section,1,2025-07-10T09:00
"""
SENSOR_READINGS = """asset_id,measured_at,metric,value
P-01,2025-01-10T07:00,pressure_bar,1.2
P-01,2025-12-31T07:00,pressure_bar,4.0
"""


@pytest.fixture(scope="module")
def factory(tmp_path_factory) -> Assessment:
    folder = tmp_path_factory.mktemp("factory")
    for name, text in (("assets", ASSETS), ("work_orders", WORK_ORDERS), ("parts_issues", PARTS_ISSUES),
                       ("sensor_readings", SENSOR_READINGS)):
        (folder / f"{name}.csv").write_text(text, encoding="utf-8")
    failure_modes = folder / "factory.toml"
    failure_modes.write_text(FACTORY_FAILURE_MODES, encoding="utf-8")
    return assess(load_dataset(folder), failure_modes_file=failure_modes)


def test_the_scenarios_are_the_factorys_own_asset_types_and_failure_modes(factory):
    assert {(s.asset_type, s.failure_mode) for s in factory.scenarios} == {
        ("pump", "seal_leak"), ("pump", "impeller_wear"), ("conveyor", "belt_tear")}


def test_a_factory_scenario_with_enough_complete_repairs_is_ready(factory):
    [seal_leak] = [s for s in factory.scenarios if (s.task, s.failure_mode) == ("plan_repair", "seal_leak")]
    assert (seal_leak.status, seal_leak.usable_now) == (STATUS_READY, 5)


def test_fixes_are_suggested_from_the_factorys_asset_names_and_keywords(factory):
    suggested = {f.fix_id: [c.value for c in f.candidates] for f in factory.cleaning_plan}
    assert suggested["map_asset_ref:pump 2"] == ["P-02"]
    assert suggested["infer_failure_mode:impeller_wear"] == ["impeller_wear"]


def test_an_asset_type_without_a_part_number_prefix_is_not_said_to_have_no_parts_records(factory):
    collecting = [c.title for c in factory.collecting]
    assert "Start collecting sensor_readings for asset type conveyor" in collecting
    assert "Start collecting parts_issues for asset type conveyor" not in collecting


def test_neither_the_assessment_nor_the_report_mentions_the_ski_resort(factory):
    packaged = load_domain()
    names = [*packaged.asset_types, *(mode for _, mode in packaged.cells())]
    words = [w for name in names for w in (name, name.replace("_", " "))]
    ski_resort = re.compile(rf"{'|'.join(map(re.escape, words))}|\bski\b|snow|powder ridge|failure_modes\.toml",
                            re.IGNORECASE)
    for output in (factory.to_json(), render_report(factory)):
        assert ski_resort.findall(output) == []


def test_a_missing_failure_modes_file_is_named_in_the_error(tmp_path):
    with pytest.raises(FileNotFoundError, match="No failure modes file at .*nowhere.toml"):
        load_domain(tmp_path / "nowhere.toml")


@pytest.mark.parametrize(("text", "problem"), [
    ("[asset_types.pump", "is not valid TOML"),
    ("", "it has no [asset_types.<name>] tables"),
    ("[asset_types.pump]", "asset type 'pump' has no failure modes"),
    ("[asset_types]\npump = 3", "asset type 'pump' must be a table"),
    ("[asset_types.pump]\nfailure_mode = {}", "asset type 'pump' has an unknown key 'failure_mode'"),
    ("[asset_types.pump]\nfailure_modes = { leak = 'seal' }",
     "keywords of 'leak' must be a list of non-empty text, not 'seal'"),
    ("[asset_types.pump]\nfailure_modes = { leak = [''] }", "keywords of 'leak' must be a list"),
    ("[asset_types.pump]\npart_number_prefix = 7\nfailure_modes = { leak = [] }",
     "part_number_prefix must be non-empty text, not 7"),
    ("[asset_types.pump]\nsensor_normal_ranges = { bar = [6, 2] }\nfailure_modes = { leak = [] }",
     "normal range of 'bar' must be [low, high]"),
    ("version = 1\n[asset_types.pump]\nfailure_modes = { leak = [] }", "unknown top-level key 'version'"),
])
def test_a_malformed_failure_modes_file_gives_an_error_saying_what_is_wrong(tmp_path, text, problem):
    path = tmp_path / "factory.toml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match=re.escape(problem)) as error:
        load_domain(path)
    assert str(path) in str(error.value)


def test_every_problem_in_a_failure_modes_file_is_listed_at_once(tmp_path):
    path: Path = tmp_path / "factory.toml"
    path.write_text("[asset_types.pump]\npart_number_prefix = 7\n[asset_types.conveyor]\n", encoding="utf-8")
    with pytest.raises(ValueError) as error:
        load_domain(path)
    assert "asset type 'pump'" in str(error.value) and "asset type 'conveyor'" in str(error.value)
