"""A hand-made Assessment that exercises every part of the report, for tests and a sample page.

Run `python -m tests.sample_assessment out/sample_report.html` to render it.
"""

from __future__ import annotations

import dataclasses
import sys
from datetime import datetime

from mro_completeness.model import (
    STATUS_FIXABLE,
    STATUS_NEEDS_NEW_DATA,
    STATUS_READY,
    Anomaly,
    Assessment,
    Candidate,
    CollectItem,
    Fix,
    ScenarioResult,
)

HOSTILE_SYMPTOM = '<script>alert("x")</script> grinding & "smoke"'
"""Text from the data that must be shown as text, never run as markup."""

CELLS = {
    "chairlift": ["brake_fault", "gearbox_wear", "bullwheel_bearing", "drive_motor_fault", "haul_rope_wear"],
    "snowcat": ["hydraulic_leak", "engine_overheat", "track_damage"],
    "snow_gun": ["nozzle_clog", "valve_freeze", "hose_burst"],
}
TASK_REQUIREMENTS = {
    "diagnose": ["asset_linked", "failure_mode_recorded", "symptom_recorded", "times_consistent",
                 "sensor_window_present"],
    "plan_repair": ["asset_linked", "failure_mode_recorded", "parts_linked", "labor_recorded",
                    "technician_recorded"],
    "check_fix_held": ["asset_linked", "failure_mode_recorded", "completion_recorded",
                       "times_consistent", "follow_up_observable"],
}
RARE = {"haul_rope_wear", "track_damage"}


def _scenario(task: str, asset_type: str, failure_mode: str) -> ScenarioResult:
    if failure_mode in RARE:
        total, now, fixed = 2, 0, 1
    elif (task, failure_mode) == ("check_fix_held", "brake_fault"):
        total, now, fixed = 3, 3, 3  # 3 more repairs are too recent to judge, so waiting is enough
    elif asset_type == "snowcat" and task == "diagnose":
        total, now, fixed = 9, 0, 0
    elif task == "plan_repair":
        total, now, fixed = 12, 3, 7
    elif (task, failure_mode) == ("diagnose", "gearbox_wear"):
        total, now, fixed = 4, 4, 6  # its missing events are unplaced, so no event here fails a check
    else:
        total, now, fixed = 14, 8, 10
    status = (STATUS_READY if now >= 5 else STATUS_FIXABLE if fixed >= 5 else STATUS_NEEDS_NEW_DATA)
    requirements = TASK_REQUIREMENTS[task]
    unmet = {requirements[0]: total - fixed, ("sensor_window_present" if task == "diagnose" else requirements[-2]): total - now} if now < total else {}
    fixes_needed = ["map-lift-3", "check-times"] if status == STATUS_FIXABLE else []
    return ScenarioResult(task, asset_type, failure_mode, status, now, fixed, total, unmet, fixes_needed)


def sample_assessment() -> Assessment:
    scenarios = [
        _scenario(task, asset_type, mode)
        for task in TASK_REQUIREMENTS
        for asset_type, modes in CELLS.items()
        for mode in modes
    ]
    cleaning_plan = [
        Fix(
            "map-lift-3", "map_asset_ref", "Treat asset name 'Lift 3' as CL-03",
            "Without the asset, the agent can't see which machine failed or its sensor readings.",
            [f"WO-{n:04d}" for n in (12, 48, 77, 103, 150, 151, 188, 201, 230, 244, 260, 271, 288, 290)],
            [Candidate("CL-03", ["Normalized text match: 'lift 3' -> CL-03",
                                 "A part for CL-03 was issued within 24 h"], [])],
            False, 4, 14, None, [("diagnose", "chairlift", "gearbox_wear"), ("diagnose", "chairlift", "brake_fault")],
        ),
        Fix(
            "link-PI-0311", "link_parts_issue", "Link parts issue PI-0311 to work order WO-0150",
            "To recommend parts, the agent needs to see what a real repair of this failure used.",
            ["WO-0150"],
            [Candidate("WO-0150", ["Issued 3 h after the work order was reported",
                                   "Part number belongs to this asset type"],
                       ["Description doesn't mention the failure mode"])],
            False, 2, 1, None, [("plan_repair", "chairlift", "brake_fault")],
        ),
        Fix(
            "infer-WO-0222", "infer_failure_mode", "Record failure mode 'nozzle_clog' for WO-0222",
            "An event with no failure mode counts toward no scenario.",
            ["WO-0222"],
            [Candidate("nozzle_clog", [f"Symptom text '{HOSTILE_SYMPTOM}' matches keyword 'clog'"], [])],
            False, 1, 1, None, [("plan_repair", "snow_gun", "nozzle_clog")],
        ),
        Fix(
            "fill-labor", "fill_from_records", "Look up labor hours for 9 repairs",
            "To estimate effort, the agent needs how long real repairs took.",
            ["WO-0031", "WO-0064", "WO-0099", "WO-0120", "WO-0143", "WO-0176", "WO-0210",
             "WO-0255", "WO-0279"],
            [], False, 0, 9, None, [("diagnose", "chairlift", "brake_fault")],
        ),
        Fix(
            "check-times", "check_conflicting_times",
            "Check both the report time and the completion time of 2 work orders completed before being "
            "reported",
            "The sensor window depends on the report time and the follow-up window on the completion time.",
            ["WO-0071", "WO-0192"], [], False, 0, 2, None, [("diagnose", "snowcat", "hydraulic_leak")],
        ),
        Fix(
            "link-PI-0400", "link_parts_issue", "Link parts issue PI-0400 to work order WO-0301",
            "To recommend parts, the agent needs to see what a real repair of this failure used.",
            ["WO-0301"], [Candidate("WO-0301", ["Issued 2 h after the work order was reported"], [])],
            False, 0, 0, None,
        ),
        Fix(
            "map-1", "map_asset_ref", "Treat asset name '1' as one of three assets",
            "Without the asset, the agent can't see which machine failed or its sensor readings.",
            ["WO-0005", "WO-0091", "WO-0166"],
            [
                Candidate("CL-01", ["Normalized number match: '1' -> CL-01",
                                    "Symptom keywords fit this asset type's failure modes"],
                          ["No part for CL-01 was issued within 24 h"]),
                Candidate("SC-01", ["Normalized number match: '1' -> SC-01",
                                    "A part for SC-01 was issued within 24 h"],
                          ["Symptom keywords don't fit this asset type's failure modes"]),
                Candidate("SG-01", ["Normalized number match: '1' -> SG-01"],
                          ["No part for SG-01 was issued within 24 h",
                           "Sensor readings for SG-01 look normal near reported_at"]),
            ],
            True, 0, 0, (0, 2),
        ),
    ]
    return Assessment(
        data_observed_until=datetime(2026, 10, 31, 16, 45),
        settings={"sensor_window_hours": 72, "follow_up_days": 90, "min_usable_events": 5},
        scenarios=scenarios,
        unplaced_events=[("WO-0222", "no failure_mode recorded"), ("WO-0005", "asset not linked"),
                         ("WO-0091", "asset not linked")],
        not_yet_observable={("check_fix_held", "chairlift", "brake_fault"): 3,
                            ("check_fix_held", "chairlift", "gearbox_wear"): 1},
        cleaning_plan=cleaning_plan,
        unmatched=[("map_asset_ref", "see notes", ["WO-0040", "WO-0118"]),
                   ("infer_failure_mode", HOSTILE_SYMPTOM, ["WO-0299"])],
        collecting=[
            CollectItem("collect_source", "Start collecting sensor readings for snowcats",
                        "To diagnose a fault, the agent needs the readings leading up to it.",
                        [("diagnose", "snowcat", m) for m in CELLS["snowcat"]]),
            CollectItem("collect_examples", "Collect more examples of haul rope wear",
                        "With 2 events, there are too few to learn from or test on (5 needed).",
                        [(t, "chairlift", "haul_rope_wear") for t in TASK_REQUIREMENTS]),
            CollectItem("collect_examples",
                        "Wait for recent brake fault repairs on chairlifts to finish their follow-up",
                        "3 of 5 usable now. Waiting would bring this to 6, enough without new examples.",
                        [("check_fix_held", "chairlift", "brake_fault")]),
        ],
        anomalies=[
            Anomaly("work_orders", "WO-0133", "duplicate_id", "Row 134 repeats WO-0133."),
            Anomaly("work_orders", "WO-0071", "completed_before_reported",
                    "completed_at 2024-01-03 08:00 is before reported_at 2024-01-04 09:30."),
            Anomaly("work_orders", "WO-0207", "unparseable_value", "reported_at 'last tuesday' is not a date."),
        ],
    )


def assessment_with_nothing_to_collect() -> Assessment:
    return dataclasses.replace(sample_assessment(), collecting=[])


if __name__ == "__main__":
    from mro_completeness.report import write_report

    target = sys.argv[1] if len(sys.argv) > 1 else "out/sample_report.html"
    print(write_report(sample_assessment(), target, source_name="powder_ridge (sample)"))
