"""Every gap the generator plants is visible in the loaded Dataset (docs/model.md, section 11).

Each test runs on the committed data/powder_ridge and on freshly generated datasets with random seeds,
so nothing depends on a lucky draw. A failure message names the seed; regenerate that dataset with
`python -m generator --out <folder> --seed <seed>`.
"""

from __future__ import annotations

import json
import re
import tomllib
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from generator.powder_ridge import FAILURE_PROFILES, generate
from mro_completeness.connectors import load_dataset
from mro_completeness.linking import build_events
from mro_completeness.model import (
    ANOMALY_COMPLETED_BEFORE_REPORTED,
    ANOMALY_DUPLICATE_ID,
    ANOMALY_UNPARSEABLE_VALUE,
    Dataset,
)

REPO = Path(__file__).resolve().parent.parent
COMMITTED = REPO / "data" / "powder_ridge"
with (REPO / "mro_completeness" / "failure_modes.toml").open("rb") as _handle:
    DOMAIN = tomllib.load(_handle)["asset_types"]
FOLLOW_UP_DAYS = 90  # tasks.toml setting (section 6)
SENSOR_WINDOW_HOURS = 72


@dataclass
class Generated:
    name: str
    planted: dict
    dataset: Dataset

    def __repr__(self) -> str:  # what a failing assert prints
        return f"{self.name} dataset, seed {self.planted['seed']}"

    def work_order(self, work_order_id: str):
        [work_order] = {w for w in self.dataset.work_orders if w.work_order_id == work_order_id}
        return work_order


@pytest.fixture(scope="module", params=["committed", "random_a", "random_b", "random_c"])
def data(request, tmp_path_factory) -> Generated:
    if request.param == "committed":
        folder = COMMITTED
    else:
        folder = tmp_path_factory.mktemp(request.param)
        generate(folder)  # no seed: a new random dataset every run
    planted = json.loads((folder / "_planted.json").read_text(encoding="utf-8"))
    return Generated(request.param, planted, load_dataset(folder))


def keyword_matches(keyword: str, text: str) -> bool:
    return re.search(rf"\b{re.escape(keyword)}\b", text, re.IGNORECASE) is not None


def test_every_source_loads_every_row(data):
    counts = data.planted["counts"]
    assert len(data.dataset.assets) == counts["assets"] == 40, data
    assert len(data.dataset.work_orders) == counts["work_order_rows"], data
    assert len(data.dataset.parts_issues) == counts["parts_issues"], data
    left_out = sum(a.get("readings", 0) for a in data.planted["anomalies"])  # error codes, stuck sensor
    assert left_out > 0 and len(data.dataset.sensor_readings) == counts["sensor_readings"] - left_out, data


def test_the_data_matches_the_documented_size_and_period(data):
    counts = data.planted["counts"]
    assert 150 <= counts["work_orders"] <= 240, data
    assert counts["preventive_work_orders"] > 0, data
    for work_order in data.dataset.work_orders:
        for moment in (work_order.reported_at, work_order.completed_at):
            if moment is not None:
                assert "2023-10-31" <= moment.isoformat() <= "2026-10-31T23:59", (data, work_order)


def test_the_only_anomalies_are_the_planted_ones(data):
    found = Counter((a.source, a.record_id, a.kind) for a in data.dataset.anomalies)
    planted = Counter((a["source"], a["record_id"], a["kind"]) for a in data.planted["anomalies"])
    assert found == planted, data


def test_every_kind_of_bad_record_in_the_doc_is_planted(data):
    assert {a["kind"] for a in data.planted["anomalies"]} == {
        "completed_before_reported", "duplicate_id", "unparseable_value", "future_date",
        "implausible_value", "missing_work_type", "double_entry", "possible_double_entry",
        "unknown_work_order",
        "sensor_error_value", "stuck_sensor"}, data


def test_future_dates_and_implausible_labor_hours_become_none(data):
    for anomaly in data.planted["anomalies"]:
        if anomaly["kind"] in ("future_date", "implausible_value"):
            assert getattr(data.work_order(anomaly["record_id"]), anomaly["field"]) is None, (data, anomaly)


def test_a_form_submitted_twice_is_one_event_and_a_possible_double_entry_is_two(data):
    event_ids = {e.work_order_id for e in build_events(data.dataset, SENSOR_WINDOW_HOURS, FOLLOW_UP_DAYS)}
    for kind, counted in (("double_entry", False), ("possible_double_entry", True)):
        [planted] = [a for a in data.planted["anomalies"] if a["kind"] == kind]
        assert planted["same_job_as"] in event_ids, (data, planted)
        assert (planted["record_id"] in event_ids) == counted, (data, planted)


def test_a_couple_of_technicians_cause_most_of_the_missing_paperwork(data):
    careless = data.planted["careless_technicians"]
    gaps = data.planted["missing_labor_or_technician"]
    assert len(careless) == 2 and sum(g["true_technician"] in careless for g in gaps) > len(gaps) / 2, data


def test_completed_before_reported_keeps_both_timestamps(data):
    planted = [a for a in data.planted["anomalies"] if a["kind"] == ANOMALY_COMPLETED_BEFORE_REPORTED]
    assert planted, data
    for anomaly in planted:
        work_order = data.work_order(anomaly["record_id"])
        assert work_order.completed_at < work_order.reported_at, data


def test_a_duplicated_work_order_appears_twice(data):
    planted = [a for a in data.planted["anomalies"] if a["kind"] == ANOMALY_DUPLICATE_ID]
    assert planted, data
    ids = Counter(w.work_order_id for w in data.dataset.work_orders)
    for anomaly in planted:
        assert ids[anomaly["record_id"]] == 2, data


def test_unparseable_values_become_none(data):
    planted = [a for a in data.planted["anomalies"] if a["kind"] == ANOMALY_UNPARSEABLE_VALUE]
    assert {a["field"] for a in planted} == {"reported_at", "labor_hours"}, data
    for anomaly in planted:
        assert getattr(data.work_order(anomaly["record_id"]), anomaly["field"]) is None, data


def test_free_text_asset_refs_are_kept_as_typed_and_match_no_asset_id(data):
    asset_ids = {a.asset_id for a in data.dataset.assets}
    planted = data.planted["free_text_asset_ref"]
    assert abs(len(planted) / data.planted["counts"]["work_orders"] - 0.30) < 0.01, data
    for gap in planted:
        work_order = data.work_order(gap["work_order_id"])
        assert work_order.asset_ref == gap["asset_ref"], data
        assert work_order.asset_ref not in asset_ids, data


def test_free_text_variants_recur_for_the_same_asset(data):
    variants = Counter(
        (g["asset_ref"], g["true_asset_id"]) for g in data.planted["free_text_asset_ref"]
        if g["kind"] == "variant")
    assert max(variants.values()) >= 2, data


def test_bare_number_refs_on_corrective_work_orders_fit_more_than_one_asset(data):
    bare = [g for g in data.planted["free_text_asset_ref"] if g["kind"] == "bare_number"]
    assert bare, data
    for gap in bare:
        assert data.work_order(gap["work_order_id"]).work_type == "corrective", data
        fitting = [a.asset_id for a in data.dataset.assets
                   if int(a.asset_id.split("-")[1]) == int(gap["asset_ref"])]
        assert len(fitting) > 1 and gap["true_asset_id"] in fitting, data


def test_some_free_text_refs_name_no_asset_at_all(data):
    assert any(g["kind"] == "no_match" for g in data.planted["free_text_asset_ref"]), data


def test_a_missing_failure_mode_is_none_and_the_symptom_has_a_keyword_for_the_true_mode(data):
    planted = data.planted["missing_failure_mode"]
    corrective = data.planted["counts"]["corrective_work_orders"]
    assert abs(len(planted) / corrective - 0.20) < 0.01, data
    for gap in planted:
        work_order = data.work_order(gap["work_order_id"])
        assert work_order.work_type == "corrective" and work_order.failure_mode is None, data
        asset_type = FAILURE_PROFILES[gap["true_failure_mode"]].asset_type
        keywords = DOMAIN[asset_type]["failure_modes"][gap["true_failure_mode"]]
        assert any(keyword_matches(k, work_order.symptom_text) for k in keywords), (data, gap)


def test_missing_labor_or_technician_is_none(data):
    planted = data.planted["missing_labor_or_technician"]
    corrective = data.planted["counts"]["corrective_work_orders"]
    assert abs(len(planted) / corrective - 0.08) < 0.01, data
    for gap in planted:
        assert getattr(data.work_order(gap["work_order_id"]), gap["missing"]) is None, data


def test_unlinked_parts_issues_have_no_work_order_id_and_every_other_issue_has_one(data):
    unlinked = {g["issue_id"] for g in data.planted["unlinked_parts_issue"]}
    assert abs(len(unlinked) / len(data.dataset.parts_issues) - 0.12) < 0.01, data
    mistyped = {a["record_id"]: a["written"] for a in data.planted["anomalies"]
                if a["kind"] == "unknown_work_order"}
    known_work_orders = {w.work_order_id for w in data.dataset.work_orders}
    for issue in data.dataset.parts_issues:
        if issue.issue_id in unlinked:
            assert issue.work_order_id is None, data
        elif issue.issue_id in mistyped:
            assert issue.work_order_id == mistyped[issue.issue_id], data
            assert issue.work_order_id not in known_work_orders, data
        else:
            assert issue.work_order_id in known_work_orders, data


def test_an_unlinked_part_was_issued_within_24_hours_of_its_true_work_order(data):
    true_report_times = {a["record_id"]: datetime.fromisoformat(a["true_value"])
                         for a in data.planted["anomalies"] if a.get("wrong_field") == "reported_at"}
    issues = {p.issue_id: p for p in data.dataset.parts_issues}
    for gap in data.planted["unlinked_parts_issue"]:
        work_order = data.work_order(gap["true_work_order_id"])
        reported_at = true_report_times.get(work_order.work_order_id, work_order.reported_at)
        if reported_at is None:
            continue  # the planted unparseable reported_at
        delay = issues[gap["issue_id"]].issued_at - reported_at
        assert timedelta(0) <= delay <= timedelta(hours=24), (data, gap)


def test_snowcats_have_no_sensor_readings_and_every_other_asset_type_has_some(data):
    [missing] = data.planted["missing_source"]
    assert (missing["source"], missing["asset_type"]) == ("sensor_readings", "snowcat"), data
    types = {a.asset_id: a.asset_type for a in data.dataset.assets}
    with_readings = {types[r.asset_id] for r in data.dataset.sensor_readings}
    assert with_readings == {"chairlift", "snow_gun"}, data


def test_sensor_metrics_are_the_ones_declared_for_each_asset_type(data):
    types = {a.asset_id: a.asset_type for a in data.dataset.assets}
    for asset_id, metric in {(r.asset_id, r.metric) for r in data.dataset.sensor_readings}:
        assert metric in DOMAIN[types[asset_id]]["sensor_normal_ranges"], data


def test_some_failures_show_abnormal_readings_in_the_window_before_they_were_reported(data):
    types = {a.asset_id: a.asset_type for a in data.dataset.assets}
    readings: dict[str, list] = {}
    for reading in data.dataset.sensor_readings:
        readings.setdefault(reading.asset_id, []).append(reading)
    abnormal = 0
    for work_order in data.dataset.work_orders:
        if work_order.asset_ref not in readings or work_order.reported_at is None:
            continue
        ranges = DOMAIN[types[work_order.asset_ref]]["sensor_normal_ranges"]
        start = work_order.reported_at - timedelta(hours=SENSOR_WINDOW_HOURS)
        if any(start <= r.measured_at <= work_order.reported_at
               and not ranges[r.metric][0] <= r.value <= ranges[r.metric][1]
               for r in readings[work_order.asset_ref]):
            abnormal += 1
    assert abnormal >= 10, data


def test_rare_failure_modes_have_one_to_three_events(data):
    planted = {g["failure_mode"]: g["events"] for g in data.planted["rare_failure_modes"]}
    assert set(planted) == {"haul_rope_wear", "track_damage"}, data
    # Count distinct jobs: a planted duplicate row or double entry is the same event twice.
    double_entries = {a["record_id"] for a in data.planted["anomalies"] 
                      if a["kind"] in ("double_entry", "possible_double_entry")}
    recorded = Counter(w.failure_mode for w in {
        w.work_order_id: w for w in data.dataset.work_orders
        if w.work_order_id not in double_entries}.values())
    for mode, events in planted.items():
        assert 1 <= events <= 3, data
        assert recorded[mode] <= events, data


def test_every_recorded_failure_mode_and_part_belongs_to_the_asset_type(data):
    types = {a.asset_id: a.asset_type for a in data.dataset.assets}
    work_orders = {w.work_order_id: w for w in data.dataset.work_orders}
    for work_order in work_orders.values():
        if work_order.failure_mode and work_order.asset_ref in types:
            assert work_order.failure_mode in DOMAIN[types[work_order.asset_ref]]["failure_modes"]
    for issue in data.dataset.parts_issues:
        work_order = work_orders.get(issue.work_order_id or "")
        if work_order and work_order.asset_ref in types:
            prefix = DOMAIN[types[work_order.asset_ref]]["part_number_prefix"]
            assert issue.part_number.startswith(prefix), (data, issue)


def test_some_repairs_are_too_recent_to_judge_whether_they_held(data):
    recent = data.planted["recent_corrective_events"]
    assert len(recent) >= 2, data
    for work_order_id in recent:
        completed = data.work_order(work_order_id).completed_at
        assert completed + timedelta(days=FOLLOW_UP_DAYS) > data.dataset.data_observed_until, data


def test_data_observed_until_is_the_latest_timestamp_in_the_data(data):
    moments = [r.measured_at for r in data.dataset.sensor_readings]
    moments += [p.issued_at for p in data.dataset.parts_issues if p.issued_at]
    moments += [t for w in data.dataset.work_orders for t in (w.reported_at, w.completed_at) if t]
    assert data.dataset.data_observed_until == max(moments), data


def test_every_symptom_the_generator_writes_has_a_keyword_of_its_own_failure_mode():
    for mode, profile in FAILURE_PROFILES.items():
        keywords = DOMAIN[profile.asset_type]["failure_modes"][mode]
        for symptom in profile.symptoms:
            assert any(keyword_matches(k, symptom) for k in keywords), (mode, symptom)


def test_the_same_seed_writes_the_same_files(tmp_path):
    generate(tmp_path / "first", seed=7)
    generate(tmp_path / "second", seed=7)
    for name in ("assets.csv", "work_orders.csv", "parts_issues.csv", "sensor_readings.csv",
                 "_planted.json"):
        assert (tmp_path / "first" / name).read_bytes() == (tmp_path / "second" / name).read_bytes()
