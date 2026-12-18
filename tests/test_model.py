"""The output dataclasses can be written as JSON (docs/model.md, section 9)."""

from __future__ import annotations

import dataclasses
import json
from datetime import datetime

import pytest

from mro_completeness.model import (
    STATUS_FIXABLE,
    Anomaly,
    Assessment,
    Candidate,
    CollectItem,
    Fix,
    ScenarioResult,
    WorkOrder,
)


def small_assessment() -> Assessment:
    key = ("check_fix_held", "pump", "seal_leak")
    return Assessment(
        data_observed_until=datetime(2025, 3, 1, 12, 0),
        settings={"sensor_window_hours": 72, "follow_up_days": 90, "min_usable_events": 5},
        scenarios=[ScenarioResult("diagnose", "pump", "seal_leak", STATUS_FIXABLE, 3, 5, 8,
                                  {"symptom_recorded": 2})],
        unplaced_events=[("WO-9", "no failure_mode")],
        not_yet_observable={key: 2},
        cleaning_plan=[Fix("fix-1", "map_asset_ref", "Map 'pump one' to P-01", "why", ["WO-3"],
                           [Candidate("P-01", ["name match"], [])], False, 1, 2, None)],
        unmatched=[("map_asset_ref", "pump house", ["WO-7"])],
        collecting=[CollectItem("collect_source", "Collect pump sensors", "why", [key])],
        anomalies=[Anomaly("work_orders", "WO-1", "duplicate_id", "twice")],
    )


def test_an_assessment_written_as_json_reads_back_with_iso_dates_and_scenario_labels():
    data = json.loads(small_assessment().to_json())
    assert data["data_observed_until"] == "2025-03-01T12:00:00"
    assert data["not_yet_observable"] == {"check_fix_held x pump x seal_leak": 2}
    assert data["scenarios"][0]["unmet"] == {"symptom_recorded": 2}
    assert data["cleaning_plan"][0]["candidates"][0]["value"] == "P-01"
    assert data["collecting"][0]["scenarios_blocked"] == [["check_fix_held", "pump", "seal_leak"]]


def test_records_are_frozen():
    work_order = WorkOrder("WO-1", None, None, None, None, None, None, None, None)
    with pytest.raises(dataclasses.FrozenInstanceError):
        work_order.failure_mode = "seal_leak"  # type: ignore[misc]
