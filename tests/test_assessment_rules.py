"""The scoring and ranking rules on tiny hand-built datasets (docs/model.md, sections 5 to 8)."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

from mro_completeness.assess import assess
from mro_completeness.fixes import match_asset_ref
from mro_completeness.linking import build_events
from mro_completeness.model import (
    ANOMALY_DOUBLE_ENTRY,
    ANOMALY_POSSIBLE_DOUBLE_ENTRY,
    STATUS_FIXABLE,
    STATUS_NEEDS_NEW_DATA,
    STATUS_READY,
    Anomaly,
    Asset,
    Dataset,
    PartsIssue,
    SensorReading,
    WorkOrder,
)

ASSETS = [
    Asset("CL-01", "Chair 1 - Base Camp Quad", "chairlift", "Base", None),
    Asset("SC-01", "Snowcat 1", "snowcat", "Shop", None),
    Asset("SG-01", "Snow gun 1", "snow_gun", "Trail", None),
    Asset("SG-07", "Snow gun 7", "snow_gun", "Trail", None),
]
START = datetime(2025, 1, 1, 8, 0)
END_OF_DATA = datetime(2026, 1, 1)


def work_order(work_order_id: str, asset_ref: str | None, failure_mode: str | None, day: int, *,
               technician: str | None = "A. Tech", labor_hours: float | None = 2.0,
               completed_hours: float = 3.0) -> WorkOrder:
    reported = START + timedelta(days=day)
    return WorkOrder(work_order_id, asset_ref, "corrective", reported,
                     reported + timedelta(hours=completed_hours), "Something broke", failure_mode,
                     technician, labor_hours)


def part_for(order: WorkOrder, part_number: str) -> PartsIssue:
    return PartsIssue(f"PI-{order.work_order_id}", order.work_order_id, part_number, "A part", 1,
                      order.reported_at + timedelta(hours=1))


def dataset(work_orders: list[WorkOrder], parts: list[PartsIssue],
            readings: list[SensorReading] = ()) -> Dataset:
    return Dataset(ASSETS, work_orders, parts, list(readings), [], END_OF_DATA)


def tasks_file(tmp_path: Path, tasks: str, min_usable_events: int) -> Path:
    path = tmp_path / "tasks.toml"
    path.write_text(f"[settings]\nsensor_window_hours = 72\nfollow_up_days = 90\n"
                    f"min_usable_events = {min_usable_events}\n\n{tasks}", encoding="utf-8")
    return path


PLAN_REPAIR_ONLY = """
[tasks.plan_repair]
requirements = ["asset_linked", "failure_mode_recorded", "parts_linked", "labor_recorded", "technician_recorded"]
"""
CHECK_FIX_HELD_ONLY = """
[tasks.check_fix_held]
requirements = ["asset_linked", "failure_mode_recorded", "completion_recorded", "times_consistent", "follow_up_observable"]
"""


def scenario(assessment, task, asset_type, mode):
    [result] = [s for s in assessment.scenarios if (s.task, s.asset_type, s.failure_mode) == (task, asset_type, mode)]
    return result


def test_the_greedy_plan_credits_two_fixes_that_only_make_a_scenario_ready_together(tmp_path):
    # Brake scenario: two events, each missing both labor and technician. Looking up labor alone or the
    # technician alone makes no event usable; only both together make the scenario Ready.
    a1 = work_order("WO-1", "CL-01", "brake_fault", 1, technician=None, labor_hours=None)
    a2 = work_order("WO-2", "CL-01", "brake_fault", 20, technician=None, labor_hours=None)
    # Nozzle scenario: one complete event, one whose asset is written as free text. Mapping it alone
    # makes the scenario Ready, so it is the best first pick.
    b1 = work_order("WO-3", "SG-01", "nozzle_clog", 40)
    b2 = work_order("WO-4", "gun 7", "nozzle_clog", 60)
    orders = [a1, a2, b1, b2]
    parts = [part_for(a1, "LFT-1101"), part_for(a2, "LFT-1101"), part_for(b1, "SNG-3101"),
             part_for(b2, "SNG-3101")]

    assessment = assess(dataset(orders, parts), tasks_file(tmp_path, PLAN_REPAIR_ONLY, 2))

    plan = [(f.fix_id, f.scenarios_moved_to_ready, f.events_made_usable) for f in assessment.cleaning_plan]
    assert plan == [
        ("map_asset_ref:gun 7", 1, 1),
        ("fill_from_records:labor_hours", 0, 0),
        ("fill_from_records:technician", 1, 2),
    ]
    brake = scenario(assessment, "plan_repair", "chairlift", "brake_fault")
    assert (brake.status, brake.usable_now, brake.usable_if_fixed) == (STATUS_FIXABLE, 0, 2)
    assert brake.unmet == {"asset_linked": 0, "failure_mode_recorded": 0, "parts_linked": 0,
                           "labor_recorded": 2, "technician_recorded": 2}
    # Looking up labor gains nothing at its own step, but it does help: the pair only works together.
    assert all(f.scenarios_helped == [("plan_repair", "chairlift", "brake_fault")]
               for f in assessment.cleaning_plan if f.kind == "fill_from_records")
    assert brake.fixes_needed == ["fill_from_records:labor_hours", "fill_from_records:technician"]


def test_ties_on_scenarios_moved_are_broken_by_events_made_usable(tmp_path):
    # Neither fix moves a scenario (minimum 5), but mapping 'gun 7' makes two events usable and
    # mapping 'Snowcat 1' makes one.
    orders = [work_order("WO-1", "gun 7", "nozzle_clog", 1), work_order("WO-2", "gun 7", "nozzle_clog", 30),
              work_order("WO-3", "Snowcat 1", "hydraulic_leak", 50)]
    parts = [part_for(orders[0], "SNG-3101"), part_for(orders[1], "SNG-3101"),
             part_for(orders[2], "CAT-2101")]
    assessment = assess(dataset(orders, parts), tasks_file(tmp_path, PLAN_REPAIR_ONLY, 5))
    assert [(f.fix_id, f.events_made_usable) for f in assessment.cleaning_plan] == [
        ("map_asset_ref:gun 7", 2), ("map_asset_ref:Snowcat 1", 1)]


def test_a_repair_too_recent_to_judge_is_excluded_and_counted_as_not_yet_observable(tmp_path):
    old = work_order("WO-1", "CL-01", "brake_fault", 1)
    recent = WorkOrder("WO-2", "CL-01", "corrective", END_OF_DATA - timedelta(days=30),
                       END_OF_DATA - timedelta(days=29), "Brake slow", "brake_fault", "A. Tech", 1.0)
    assessment = assess(dataset([old, recent], []), tasks_file(tmp_path, CHECK_FIX_HELD_ONLY, 1))
    held = scenario(assessment, "check_fix_held", "chairlift", "brake_fault")
    assert (held.usable_now, held.events_total) == (1, 1)
    assert held.unmet == {"asset_linked": 0, "failure_mode_recorded": 0, "completion_recorded": 0,
                          "times_consistent": 0}
    assert assessment.not_yet_observable == {("check_fix_held", "chairlift", "brake_fault"): 1}


def test_when_completed_is_before_reported_neither_time_is_trusted_and_both_are_to_be_checked(tmp_path):
    backwards = work_order("WO-1", "SG-01", "nozzle_clog", 1, completed_hours=-5)
    reading = SensorReading("SG-01", backwards.reported_at - timedelta(hours=10), "water_pressure_bar", 30.0)
    both_tasks = CHECK_FIX_HELD_ONLY + """
[tasks.diagnose]
requirements = ["asset_linked", "failure_mode_recorded", "times_consistent", "sensor_window_present"]
"""
    assessment = assess(dataset([backwards], [], [reading]), tasks_file(tmp_path, both_tasks, 1))
    [fix] = assessment.cleaning_plan
    assert fix.kind == "check_conflicting_times"
    for task in ("check_fix_held", "diagnose"):
        result = scenario(assessment, task, "snow_gun", "nozzle_clog")
        assert (result.status, result.usable_now, result.unmet["times_consistent"]) == (STATUS_FIXABLE, 0, 1)
        assert result.fixes_needed == [fix.fix_id]


def test_a_missing_completion_time_is_looked_up_rather_than_called_a_conflict(tmp_path):
    order = replace(work_order("WO-1", "CL-01", "brake_fault", 1), completed_at=None)
    assessment = assess(dataset([order], []), tasks_file(tmp_path, CHECK_FIX_HELD_ONLY, 1))
    assert [f.fix_id for f in assessment.cleaning_plan] == ["fill_from_records:completed_at"]


def test_fixes_needed_leaves_out_fixes_the_scenario_can_do_without(tmp_path):
    # One usable event, and two separate fixes that would each add another. The minimum is 2, so one is
    # enough: the other helps but is not needed.
    orders = [work_order("WO-1", "SG-01", "nozzle_clog", 1), work_order("WO-2", "gun 7", "nozzle_clog", 20),
              work_order("WO-3", "gun 1", "nozzle_clog", 40)]
    assessment = assess(dataset(orders, [part_for(o, "SNG-3101") for o in orders]),
                        tasks_file(tmp_path, PLAN_REPAIR_ONLY, 2))
    result = scenario(assessment, "plan_repair", "snow_gun", "nozzle_clog")
    assert (result.usable_now, result.usable_if_fixed) == (1, 3)
    assert result.fixes_needed == ["map_asset_ref:gun 1"]


def test_a_fix_helps_a_scenario_when_it_closes_a_gap_there_even_if_the_event_still_lacks_readings():
    # Mapping the asset makes this event usable for planning the repair. Diagnosing still needs sensor
    # readings that don't exist, but the asset gap there is closed too.
    order = work_order("WO-1", "Cat 1", "hydraulic_leak", 1)
    assessment = assess(dataset([order], [part_for(order, "CAT-2101")]))
    [fix] = assessment.cleaning_plan
    assert fix.events_made_usable == 2
    assert fix.scenarios_helped == [(task, "snowcat", "hydraulic_leak")
                                    for task in ("diagnose", "plan_repair", "check_fix_held")]


def test_a_second_part_for_a_repair_that_already_has_one_helps_no_scenario():
    order = work_order("WO-1", "CL-01", "brake_fault", 1)
    extra = replace(part_for(order, "LFT-1102"), issue_id="PI-extra", work_order_id=None)
    [fix] = assess(dataset([order], [part_for(order, "LFT-1101"), extra])).cleaning_plan
    assert (fix.kind, fix.scenarios_helped) == ("link_parts_issue", [])


def test_scenarios_with_no_events_are_needs_new_data(tmp_path):
    assessment = assess(dataset([work_order("WO-1", "CL-01", "brake_fault", 1)], []))
    empty = scenario(assessment, "diagnose", "snowcat", "track_damage")
    assert (empty.status, empty.events_total, empty.usable_now) == (STATUS_NEEDS_NEW_DATA, 0, 0)


def test_a_task_short_of_usable_events_asks_for_examples_even_when_there_are_enough_events(tmp_path):
    # Three brake repairs, but only one has a part linked and no unlinked part is left to link.
    orders = [work_order(f"WO-{n}", "CL-01", "brake_fault", 20 * n) for n in (1, 2, 3)]
    tasks = tasks_file(tmp_path, PLAN_REPAIR_ONLY + CHECK_FIX_HELD_ONLY, 3)
    assessment = assess(dataset(orders, [part_for(orders[0], "LFT-1101")]), tasks)

    assert scenario(assessment, "check_fix_held", "chairlift", "brake_fault").status == STATUS_READY
    [item] = [c for c in assessment.collecting if "brake_fault" in c.title]
    assert item.scenarios_blocked == [("plan_repair", "chairlift", "brake_fault")]
    assert item.title == "Collect more examples of brake_fault on chairlift: 1 of 3 usable for plan_repair"
    assert "plan_repair: 1 of 3 events usable (2 fail parts_linked)." in item.why_it_matters


def test_when_waiting_out_the_follow_up_is_enough_the_item_says_to_wait(tmp_path):
    # Day 360 is five days before the end of the data, so that repair can't be judged yet.
    orders = [work_order("WO-1", "CL-01", "brake_fault", 1), work_order("WO-2", "CL-01", "brake_fault", 360)]
    assessment = assess(dataset(orders, []), tasks_file(tmp_path, CHECK_FIX_HELD_ONLY, 2))

    [item] = [c for c in assessment.collecting if "brake_fault" in c.title]
    assert item.title == ("Wait for recent brake_fault repairs on chairlift to finish their follow-up: "
                          "1 of 2 usable for check_fix_held")
    assert "1 more event is still inside its 90-day follow-up window" in item.why_it_matters
    assert "bring this to 2, enough without new examples" in item.why_it_matters


def test_when_waiting_is_not_enough_the_item_asks_for_examples_and_counts_the_waiting_ones(tmp_path):
    orders = [work_order("WO-1", "CL-01", "brake_fault", 1), work_order("WO-2", "CL-01", "brake_fault", 360)]
    assessment = assess(dataset(orders, []), tasks_file(tmp_path, CHECK_FIX_HELD_ONLY, 3))

    [item] = [c for c in assessment.collecting if "brake_fault" in c.title]
    assert item.title == "Collect more examples of brake_fault on chairlift: 1 of 3 usable for check_fix_held"
    assert "bring this to 2, still short of 3" in item.why_it_matters


def test_a_missing_source_is_not_also_blamed_on_too_few_examples(tmp_path):
    # Two brake repairs that only lack parts, and no chairlift part is recorded anywhere.
    orders = [work_order(f"WO-{n}", "CL-01", "brake_fault", 20 * n) for n in (1, 2)]
    assessment = assess(dataset(orders, []), tasks_file(tmp_path, PLAN_REPAIR_ONLY, 2))

    items = [c for c in assessment.collecting if ("plan_repair", "chairlift", "brake_fault") in c.scenarios_blocked]
    assert [c.kind for c in items] == ["collect_source"]


def test_a_duplicated_work_order_id_is_counted_once(tmp_path):
    order = work_order("WO-1", "CL-01", "brake_fault", 1)
    assessment = assess(dataset([order, order], []), tasks_file(tmp_path, CHECK_FIX_HELD_ONLY, 1))
    held = scenario(assessment, "check_fix_held", "chairlift", "brake_fault")
    assert (held.events_total, held.usable_now, held.status) == (1, 1, STATUS_READY)


def test_an_exact_double_entry_is_one_event_and_is_not_offered_for_an_unlinked_part(tmp_path):
    first = work_order("WO-1", "CL-01", "brake_fault", 1)
    copy = replace(first, work_order_id="WO-2")
    unlinked = replace(part_for(first, "LFT-1101"), work_order_id=None)
    flag = Anomaly("work_orders", "WO-2", ANOMALY_DOUBLE_ENTRY, "every field but the ID matches WO-1")
    data = replace(dataset([first, copy], [unlinked]), anomalies=[flag])

    assert [e.work_order_id for e in build_events(data, 72, 90)] == ["WO-1"]
    assessment = assess(data, tasks_file(tmp_path, PLAN_REPAIR_ONLY, 2))
    brake = scenario(assessment, "plan_repair", "chairlift", "brake_fault")
    assert (brake.events_total, brake.usable_if_fixed) == (1, 1)
    [fix] = assessment.cleaning_plan
    assert [c.value for c in fix.candidates] == ["WO-1"] and not fix.ambiguous
    assert assessment.anomalies == [flag]


def test_a_possible_double_entry_stays_an_event_and_a_candidate_for_an_unlinked_part(tmp_path):
    first = work_order("WO-1", "CL-01", "brake_fault", 1)
    similar = replace(first, work_order_id="WO-2", reported_at=first.reported_at + timedelta(minutes=30))
    unlinked = replace(part_for(first, "LFT-1101"), work_order_id=None)
    flag = Anomaly("work_orders", "WO-2", ANOMALY_POSSIBLE_DOUBLE_ENTRY, "may be the same job as WO-1")
    data = replace(dataset([first, similar], [unlinked]), anomalies=[flag])

    assert [e.work_order_id for e in build_events(data, 72, 90)] == ["WO-1", "WO-2"]
    assessment = assess(data, tasks_file(tmp_path, PLAN_REPAIR_ONLY, 2))
    assert scenario(assessment, "plan_repair", "chairlift", "brake_fault").events_total == 2
    [fix] = assessment.cleaning_plan
    assert [c.value for c in fix.candidates] == ["WO-1", "WO-2"] and fix.ambiguous
    assert assessment.anomalies == [flag]


def test_linking_is_exact_so_free_text_asset_refs_leave_the_event_unplaced():
    [event] = build_events(dataset([work_order("WO-1", "cl-01", "brake_fault", 1)], []), 72, 90)
    assert event.asset is None
    assessment = assess(dataset([work_order("WO-1", "cl-01", "brake_fault", 1)], []))
    assert assessment.unplaced_events == [("WO-1", "asset reference 'cl-01' is not an asset ID")]


def test_the_sensor_window_holds_only_readings_in_the_hours_before_the_report():
    order = work_order("WO-1", "SG-01", "nozzle_clog", 10)
    reported = order.reported_at
    readings = [SensorReading("SG-01", reported - timedelta(hours=h), "water_pressure_bar", 30.0)
                for h in (100, 72, 10, 0, -1)]
    [event] = build_events(dataset([order], [], readings), 72, 90)
    assert sorted(reported - r.measured_at for r in event.sensor_window) == [
        timedelta(0), timedelta(hours=10), timedelta(hours=72)]


def test_later_failures_are_the_same_failure_on_the_same_asset_within_the_follow_up_window():
    first = work_order("WO-1", "CL-01", "brake_fault", 1)
    orders = [first, work_order("WO-2", "CL-01", "brake_fault", 30), work_order("WO-3", "CL-01", "brake_fault", 200),
              work_order("WO-4", "CL-01", "gearbox_wear", 10)]
    events = {e.work_order_id: e for e in build_events(dataset(orders, []), 72, 90)}
    assert events["WO-1"].later_failures == ("WO-2",)


def test_asset_ref_matching_prefers_name_matches_and_falls_back_to_the_number_alone():
    assert [a.asset_id for a in match_asset_ref("Lift 1", ASSETS)[0]] == ["CL-01"]
    assert [a.asset_id for a in match_asset_ref("cat #1", ASSETS)[0]] == ["SC-01"]
    assert [a.asset_id for a in match_asset_ref("Base Camp Quad", ASSETS)[0]] == ["CL-01"]
    assert [a.asset_id for a in match_asset_ref("1", ASSETS)[0]] == ["CL-01", "SC-01", "SG-01"]
    assert [a.asset_id for a in match_asset_ref("groomer 1", ASSETS)[0]] == ["CL-01", "SC-01", "SG-01"]
    assert match_asset_ref("see notes", ASSETS)[0] == []
