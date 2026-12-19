"""assess() finds every planted gap (docs/model.md, sections 5 to 9 and 11).

Runs on the committed data/powder_ridge and on freshly generated datasets with random seeds, using
_planted.json as the answer key. A failure message names the seed; regenerate that dataset with
`python -m generator --out <folder> --seed <seed>`.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import pytest

from generator.powder_ridge import generate
from mro_completeness.assess import assess
from mro_completeness.connectors import load_dataset
from mro_completeness.domain import in_words, load_domain
from mro_completeness.fixes import (
    CHECK_CONFLICTING_TIMES,
    COLLECT_EXAMPLES,
    COLLECT_SOURCE,
    FILL_FROM_RECORDS,
    INFER_FAILURE_MODE,
    LINK_PARTS_ISSUE,
    MAP_ASSET_REF,
)
from mro_completeness.linking import build_events, placement
from mro_completeness.model import (
    STATUS_FIXABLE,
    STATUS_NEEDS_NEW_DATA,
    STATUS_READY,
    WORK_TYPE_CORRECTIVE,
    Assessment,
    Dataset,
    Fix,
)
from mro_completeness.requirements import load_tasks

REPO = Path(__file__).resolve().parent.parent
COMMITTED = REPO / "data" / "powder_ridge"
DOMAIN = load_domain()
CONFIG = load_tasks()
MIN = CONFIG.settings.min_usable_events


@dataclass
class Assessed:
    name: str
    planted: dict
    dataset: Dataset
    assessment: Assessment

    def __repr__(self) -> str:  # what a failing assert prints
        return f"{self.name} dataset, seed {self.planted['seed']}"

    def is_corrective(self, work_order_id: str) -> bool:
        return any(w.work_order_id == work_order_id and w.work_type == WORK_TYPE_CORRECTIVE
                   for w in self.dataset.work_orders)

    def fixes(self, kind: str) -> list[Fix]:
        return [f for f in self.assessment.cleaning_plan if f.kind == kind]

    def fixes_covering(self, kind: str, work_order_id: str) -> list[Fix]:
        return [f for f in self.fixes(kind) if work_order_id in f.affected_work_orders]

    def no_recorded_time_is_near_the_part(self, gap: dict) -> bool:
        """The true work order's reported_at is unreadable and its completed_at is over 24 h from the issue."""
        [issue] = [p for p in self.dataset.parts_issues if p.issue_id == gap["issue_id"]]
        work_order = next(w for w in self.dataset.work_orders
                          if w.work_order_id == gap["true_work_order_id"])
        return work_order.reported_at is None and (
            work_order.completed_at is None
            or abs(work_order.completed_at - issue.issued_at) > timedelta(hours=24))

    def scenario(self, task: str, asset_type: str, failure_mode: str):
        [result] = [s for s in self.assessment.scenarios
                    if (s.task, s.asset_type, s.failure_mode) == (task, asset_type, failure_mode)]
        return result


@pytest.fixture(scope="module", params=["committed", "random_a", "random_b"])
def data(request, tmp_path_factory) -> Assessed:
    if request.param == "committed":
        folder = COMMITTED
    else:
        folder = tmp_path_factory.mktemp(request.param)
        generate(folder)  # no seed: a new random dataset every run
    planted = json.loads((folder / "_planted.json").read_text(encoding="utf-8"))
    dataset = load_dataset(folder)
    return Assessed(request.param, planted, dataset, assess(dataset))


def test_each_corrective_work_order_id_becomes_exactly_one_event_even_when_the_row_is_duplicated(data):
    events = build_events(data.dataset, 72, 90)
    assert len(events) == len({e.work_order_id for e in events}), data
    assert len(events) == data.planted["counts"]["corrective_work_orders"], data


def test_there_is_one_scenario_per_task_and_asset_type_and_failure_mode_cell(data):
    keys = [(s.task, s.asset_type, s.failure_mode) for s in data.assessment.scenarios]
    assert len(keys) == len(set(keys)) == 3 * 11, data


def test_each_status_follows_from_the_usable_counts_and_the_minimum(data):
    for s in data.assessment.scenarios:
        assert s.usable_if_fixed >= s.usable_now, (data, s)
        expected = (STATUS_READY if s.usable_now >= MIN
                    else STATUS_FIXABLE if s.usable_if_fixed >= MIN else STATUS_NEEDS_NEW_DATA)
        assert s.status == expected, (data, s)


def test_every_planted_free_text_asset_ref_gets_a_map_fix_offering_the_true_asset_or_is_unmatched(data):
    unmatched = {(kind, wo) for kind, _raw, ids in data.assessment.unmatched for wo in ids}
    for gap in data.planted["free_text_asset_ref"]:
        work_order_id = gap["work_order_id"]
        if not data.is_corrective(work_order_id):
            continue  # preventive work orders are not events, so no fix can make one usable
        if gap["kind"] == "no_match":
            assert (MAP_ASSET_REF, work_order_id) in unmatched, (data, gap)
            continue
        [fix] = data.fixes_covering(MAP_ASSET_REF, work_order_id)
        values = [c.value for c in fix.candidates]
        assert gap["true_asset_id"] in values, (data, gap, fix.title)
        if not fix.ambiguous:
            assert values == [gap["true_asset_id"]], (data, gap, fix.title)


def test_a_bare_number_asset_ref_produces_an_ambiguous_fix_listing_every_asset_with_that_number(data):
    bare = [g for g in data.planted["free_text_asset_ref"] if g["kind"] == "bare_number"]
    assert bare, data
    for gap in bare:
        [fix] = data.fixes_covering(MAP_ASSET_REF, gap["work_order_id"])
        values = [c.value for c in fix.candidates]
        assert fix.ambiguous and len(values) >= 2, (data, gap, values)
        assert values == sorted(values), (data, values)
        assert gap["true_asset_id"] in values, (data, gap, values)
        assert fix.gain_range is not None and fix.scenarios_moved_to_ready == 0, (data, fix)
        for candidate in fix.candidates:
            assert candidate.evidence_for and candidate.evidence_against, (data, candidate)


def test_every_planted_missing_failure_mode_gets_an_infer_fix_offering_the_true_failure_mode(data):
    for gap in data.planted["missing_failure_mode"]:
        [fix] = data.fixes_covering(INFER_FAILURE_MODE, gap["work_order_id"])
        values = [c.value for c in fix.candidates]
        assert gap["true_failure_mode"] in values, (data, gap, fix.title)
        if not fix.ambiguous:
            assert values == [gap["true_failure_mode"]], (data, gap, fix.title)


def test_every_planted_unlinked_parts_issue_gets_a_link_fix_offering_the_true_work_order(data):
    for gap in data.planted["unlinked_parts_issue"]:
        if data.no_recorded_time_is_near_the_part(gap):
            continue  # the next test
        matching = [f for f in data.fixes(LINK_PARTS_ISSUE)
                    if gap["issue_id"] in f.title]
        assert len(matching) == 1, (data, gap, [f.title for f in matching])
        [fix] = matching
        values = [c.value for c in fix.candidates]
        assert gap["true_work_order_id"] in values, (data, gap, fix.title)
        if not fix.ambiguous:
            assert values == [gap["true_work_order_id"]], (data, gap, fix.title)


def test_a_part_whose_true_work_order_has_no_readable_time_near_it_is_still_reported(data):
    # The planted unreadable reported_at on a long repair: nothing recorded ties the part to it.
    for gap in data.planted["unlinked_parts_issue"]:
        if data.no_recorded_time_is_near_the_part(gap):
            fixes = [f for f in data.fixes(LINK_PARTS_ISSUE) if gap["issue_id"] in f.title]
            unmatched = [raw for kind, raw, _ in data.assessment.unmatched
                         if kind == LINK_PARTS_ISSUE and gap["issue_id"] in raw]
            assert len(fixes) + len(unmatched) == 1, (data, gap)


def test_every_planted_missing_labor_or_technician_gets_a_fill_from_records_fix(data):
    for gap in data.planted["missing_labor_or_technician"]:
        [fix] = data.fixes_covering(FILL_FROM_RECORDS, gap["work_order_id"])
        assert fix.fix_id == f"{FILL_FROM_RECORDS}:{gap['missing']}", (data, gap)
        assert fix.candidates == [] and not fix.ambiguous, (data, fix)


def test_work_orders_completed_before_reported_get_one_fix_to_check_both_times_whichever_is_wrong(data):
    planted = [a for a in data.planted["anomalies"] if a["kind"] == "completed_before_reported"]
    assert {a["wrong_field"] for a in planted} == {"reported_at", "completed_at"}, data
    [fix] = data.fixes(CHECK_CONFLICTING_TIMES)
    assert fix.affected_work_orders == sorted(a["record_id"] for a in planted), data
    assert fix.candidates == [] and not fix.ambiguous, data


def test_every_fixable_scenario_names_the_fixes_it_needs_and_no_other_scenario_does(data):
    plan = [f.fix_id for f in data.assessment.cleaning_plan if not f.ambiguous]
    for s in data.assessment.scenarios:
        assert bool(s.fixes_needed) == (s.status == STATUS_FIXABLE), (data, s)
        assert s.fixes_needed == [f for f in plan if f in s.fixes_needed], (data, s)


def test_every_fix_that_makes_an_event_usable_or_is_needed_by_a_scenario_says_which_it_helps(data):
    needed = {(fix_id, (s.task, s.asset_type, s.failure_mode))
              for s in data.assessment.scenarios for fix_id in s.fixes_needed}
    helped = {(f.fix_id, key) for f in data.assessment.cleaning_plan for key in f.scenarios_helped}
    assert needed <= helped, data
    for fix in data.assessment.cleaning_plan:
        assert fix.scenarios_helped or not fix.events_made_usable, (data, fix)
        assert not (fix.ambiguous and fix.scenarios_helped), (data, fix)


def test_asset_types_with_no_sensor_source_are_needs_new_data_for_diagnose_and_get_a_collect_item(data):
    for gap in data.planted["missing_source"]:
        asset_type = gap["asset_type"]
        diagnose = [("diagnose", asset_type, mode) for mode in DOMAIN.asset_types[asset_type].failure_modes]
        for key in diagnose:
            assert data.scenario(*key).status == STATUS_NEEDS_NEW_DATA, (data, key)
        [item] = [c for c in data.assessment.collecting
                  if c.kind == COLLECT_SOURCE and in_words(asset_type) in c.title
                  and in_words(gap["source"]) in c.title]
        assert sorted(item.scenarios_blocked) == sorted(diagnose), (data, item)


def test_rare_failure_modes_are_needs_new_data_for_every_task_and_get_a_collect_examples_item(data):
    for gap in data.planted["rare_failure_modes"]:
        cell = (gap["asset_type"], gap["failure_mode"])
        keys = [(task.task_id, *cell) for task in CONFIG.tasks]
        for key in keys:
            assert data.scenario(*key).status == STATUS_NEEDS_NEW_DATA, (data, key)
        [item] = [c for c in data.assessment.collecting
                  if c.kind == COLLECT_EXAMPLES and in_words(gap["failure_mode"]) in c.title]
        assert sorted(item.scenarios_blocked) == sorted(keys), (data, item)

def test_every_needs_new_data_scenario_is_in_a_collecting_item_and_no_other_scenario_is(data):
    blocked = {key for item in data.assessment.collecting for key in item.scenarios_blocked}
    needs_new_data = {(s.task, s.asset_type, s.failure_mode) for s in data.assessment.scenarios
                      if s.status == STATUS_NEEDS_NEW_DATA}
    assert blocked == needs_new_data, (data, blocked ^ needs_new_data)


def test_collect_examples_items_give_the_usable_count_of_every_scenario_they_block_once(data):
    for item in data.assessment.collecting:
        if item.kind != COLLECT_EXAMPLES:
            continue
        stated = re.findall(r"(?<=\. )([A-Z][\w ]*) has (\d+)", item.why_it_matters)
        expected = [(in_words(key[0]).capitalize(), str(data.scenario(*key).usable_if_fixed))
                    for key in item.scenarios_blocked]
        assert stated == expected, (data, item.why_it_matters)
        assert not re.search(r"\d", item.title), (data, item.title)


def test_text_written_for_the_user_has_no_identifiers_such_as_failure_mode_ids_or_field_names(data):
    a = data.assessment
    texts = [reason for _, reason in a.unplaced_events]
    for item in [*a.cleaning_plan, *a.collecting]:
        texts += [item.title, item.why_it_matters]
    for fix in a.cleaning_plan:
        for candidate in fix.candidates:
            texts += candidate.evidence_for + candidate.evidence_against
    identifiers = {found for text in texts for found in re.findall(r"\b\w+_\w+\b", text)}
    assert identifiers == set(), data


def test_collecting_items_are_ranked_by_the_number_of_scenarios_they_block(data):
    blocked = [len(c.scenarios_blocked) for c in data.assessment.collecting]
    assert blocked == sorted(blocked, reverse=True), data


def test_recent_repairs_are_not_yet_observable_rather_than_failed(data):
    events = {e.work_order_id: e for e in build_events(data.dataset, 72, 90)}
    nyo = data.assessment.not_yet_observable
    for work_order_id in data.planted["recent_corrective_events"]:
        cell, _ = placement(events[work_order_id], DOMAIN)
        if cell is not None:
            assert nyo.get(("check_fix_held", *cell), 0) >= 1, (data, work_order_id)
    for (task, asset_type, mode), count in nyo.items():
        assert task == "check_fix_held", (data, task)
        held = data.scenario(task, asset_type, mode)
        diagnose = data.scenario("diagnose", asset_type, mode)
        # Not-yet-observable events leave the task's counts entirely: they are not failures.
        assert held.events_total + count == diagnose.events_total, (data, held)
        assert sum(held.unmet.values()) <= held.events_total - held.usable_now, (data, held)


def test_the_greedy_plan_comes_first_and_its_gains_add_up_to_the_fixable_scenarios(data):
    plan = data.assessment.cleaning_plan
    flags = [f.ambiguous for f in plan]
    assert flags == sorted(flags), data  # single-candidate fixes first, then "needs your choice"
    greedy = [f for f in plan if not f.ambiguous]
    fixable = [s for s in data.assessment.scenarios if s.status == STATUS_FIXABLE]
    assert sum(f.scenarios_moved_to_ready for f in greedy) == len(fixable), data
    assert sum(f.events_made_usable for f in greedy) == sum(
        s.usable_if_fixed - s.usable_now for s in data.assessment.scenarios), data
    assert all(f.gain_range is None for f in greedy), data


def test_ambiguous_fixes_list_candidates_in_id_order_and_are_ranked_by_the_top_of_their_gain_range(data):
    ambiguous = [f for f in data.assessment.cleaning_plan if f.ambiguous]
    for fix in ambiguous:
        values = [c.value for c in fix.candidates]
        assert len(values) >= 2 and values == sorted(values), (data, fix.title)
        low, high = fix.gain_range
        assert 0 <= low <= high, (data, fix)
    tops = [f.gain_range[1] for f in ambiguous]
    assert tops == sorted(tops, reverse=True), data


def test_every_unplaced_event_has_a_reason_and_every_anomaly_is_carried_through(data):
    assert data.assessment.unplaced_events, data
    assert all(reason for _wo, reason in data.assessment.unplaced_events), data
    assert data.assessment.anomalies == data.dataset.anomalies, data


def test_the_assessment_writes_as_json(data):
    written = json.loads(data.assessment.to_json())
    assert len(written["scenarios"]) == 33, data
