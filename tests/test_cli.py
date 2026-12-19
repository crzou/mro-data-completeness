"""The command line loads the data, assesses it and writes the report (and JSON when asked).

The real `assess` is built separately, so these tests put a stand-in module in its place.
"""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import pytest

from mro_completeness import cli
from mro_completeness.model import Dataset
from sample_assessment import sample_assessment

DATA = Path(__file__).resolve().parent.parent / "data" / "powder_ridge"


@pytest.fixture
def stand_in_assess(monkeypatch):
    """Replace mro_completeness.assess with a module whose assess() returns the sample."""
    calls = []

    def assess(dataset, tasks_file=None):
        calls.append((dataset, tasks_file))
        return sample_assessment()

    module = types.ModuleType("mro_completeness.assess")
    module.assess = assess
    monkeypatch.setitem(sys.modules, "mro_completeness.assess", module)
    return calls


def test_the_command_loads_the_folder_assesses_it_and_writes_the_report(stand_in_assess, tmp_path, capsys):
    out = tmp_path / "out" / "report.html"
    assert cli.main([str(DATA), "--out", str(out)]) == 0

    (dataset, tasks_file), = stand_in_assess
    assert isinstance(dataset, Dataset) and dataset.work_orders
    assert tasks_file is None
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
    cli.main([str(DATA), "--out", str(tmp_path / "r.html"), "--tasks", "my_tasks.toml"])
    assert stand_in_assess[0][1] == Path("my_tasks.toml")


def test_a_missing_data_folder_is_an_error_message_not_a_traceback(stand_in_assess, tmp_path, capsys):
    assert cli.main([str(tmp_path / "nowhere"), "--out", str(tmp_path / "r.html")]) == 2
    assert "No data folder" in capsys.readouterr().err
    assert not (tmp_path / "r.html").exists()
