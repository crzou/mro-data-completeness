"""The command line loads the data, assesses it and writes the report (and JSON when asked).

Most tests put a stand-in in place of `assess`; the factory tests run the real thing.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from mro_completeness import cli
from mro_completeness.domain import load_domain
from mro_completeness.model import Dataset
from mro_completeness.requirements import TASKS_FILE
from sample_assessment import sample_assessment
from test_another_organization import (
    ASSETS,
    FACTORY_FAILURE_MODES,
    PARTS_ISSUES,
    SENSOR_READINGS,
    WORK_ORDERS,
)

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "powder_ridge"


@pytest.fixture
def stand_in_assess(monkeypatch):
    """Replace assess() with one that records its arguments and returns the sample."""
    calls = []

    def assess(dataset, tasks_file=None, failure_modes_file=None):
        calls.append((dataset, tasks_file, failure_modes_file))
        return sample_assessment()

    monkeypatch.setattr(cli, "assess", assess)
    return calls


@pytest.fixture
def factory_folder(tmp_path) -> Path:
    folder = tmp_path / "factory"
    folder.mkdir()
    for name, text in (("assets.csv", ASSETS), ("work_orders.csv", WORK_ORDERS),
                       ("parts_issues.csv", PARTS_ISSUES), ("sensor_readings.csv", SENSOR_READINGS),
                       ("factory.toml", FACTORY_FAILURE_MODES)):
        (folder / name).write_text(text, encoding="utf-8")
    return folder


def test_the_command_loads_the_folder_assesses_it_and_writes_the_report(stand_in_assess, tmp_path, capsys):
    out = tmp_path / "out" / "report.html"
    assert cli.main([str(DATA), "--out", str(out)]) == 0

    (dataset, tasks_file, failure_modes_file), = stand_in_assess
    assert isinstance(dataset, Dataset) and dataset.work_orders
    assert tasks_file is None and failure_modes_file is None
    page = out.read_text(encoding="utf-8")
    assert 'id="cleaning-plan"' in page and "powder_ridge" in page
    printed = capsys.readouterr().out
    assert "Scenarios: 33" in printed
    assert str(out) in printed


def test_the_json_option_writes_the_assessment_as_json(stand_in_assess, tmp_path):
    json_path = tmp_path / "assessment.json"
    assert cli.main([str(DATA), "--out", str(tmp_path / "r.html"), "--json", str(json_path)]) == 0
    written = json.loads(json_path.read_text(encoding="utf-8"))
    assert written == json.loads(sample_assessment().to_json())


def test_the_tasks_option_is_passed_to_assess(stand_in_assess, tmp_path):
    tasks = tmp_path / "my_tasks.toml"
    tasks.write_bytes(TASKS_FILE.read_bytes())
    assert cli.main([str(DATA), "--out", str(tmp_path / "r.html"), "--tasks", str(tasks)]) == 0
    assert stand_in_assess[0][1] == tasks


def test_a_missing_data_folder_is_an_error_message_not_a_traceback(stand_in_assess, tmp_path, capsys):
    assert cli.main([str(tmp_path / "nowhere"), "--out", str(tmp_path / "r.html")]) == 2
    assert "No data folder" in capsys.readouterr().err
    assert not (tmp_path / "r.html").exists()


def test_a_factory_is_assessed_with_its_own_failure_modes_and_no_ski_resort_words(factory_folder, tmp_path):
    out, json_path = tmp_path / "report.html", tmp_path / "factory.json"
    done = subprocess.run(
        [sys.executable, "-m", "mro_completeness", str(factory_folder), "--out", str(out),
         "--json", str(json_path), "--failure-modes", str(factory_folder / "factory.toml")],
        cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert "Scenarios: 9 (" in done.stdout  # 3 tasks x 3 failure modes

    page = out.read_text(encoding="utf-8")
    assert "seal leak" in page and "belt tear" in page
    packaged = load_domain()
    names = [*packaged.asset_types, *(mode for _, mode in packaged.cells())]
    ski_resort = re.compile("|".join(re.escape(w) for n in names for w in (n, n.replace("_", " ")))
                            + r"|\bski\b|snow|powder", re.IGNORECASE)
    for output in (page, json_path.read_text(encoding="utf-8"), done.stdout):
        assert ski_resort.findall(output) == []


@pytest.mark.parametrize(("option", "text", "message"), [
    ("--failure-modes", None, "No failure modes file at"),
    ("--failure-modes", "[asset_types.pump]", "asset type 'pump' has no failure modes"),
    ("--failure-modes", "[asset_types.pump", "is not valid TOML"),
    ("--tasks", None, "No tasks file at"),
    ("--tasks", "[tasks.diagnose", "is not a valid tasks file"),
    ("--tasks", "[tasks.diagnose]\nrequirements = []", "'settings' is missing"),
    ("--tasks", "settings = 3", "is not a valid tasks file"),
    ("--tasks", "[settings]\nsensor_window_hours = 72\nfollow_up_days = 90\nmin_usable_events = 5\n"
                "[tasks.diagnose]\nrequirements = ['made_up']", "unknown requirements ['made_up']"),
])
def test_a_missing_or_malformed_file_is_an_error_message_not_a_traceback(tmp_path, capsys, option, text, message):
    path, out = tmp_path / "mine.toml", tmp_path / "r.html"
    if text is not None:
        path.write_text(text, encoding="utf-8")
    assert cli.main([str(DATA), "--out", str(out), option, str(path)]) == 2
    error = capsys.readouterr().err
    assert error.startswith("error: ")
    assert message in error and str(path) in error
    assert not out.exists()
