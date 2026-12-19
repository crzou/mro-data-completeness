"""Suggested fixes, their candidates and evidence, the greedy cleaning plan, collecting items
(docs/model.md, section 8).

A fix is one decision for the user. Each candidate is one possible value that passes the fix's
matching rule; every candidate is checked against fixed evidence checks, shown as "for" and "against".
- One candidate: a normal suggestion; it can enter the greedy plan.
- Several candidates: ambiguous. All are shown in ID order, none recommended; not counted in
  "usable if fixed"; gain shown as a range across candidates.
- No candidates: listed as unmatched with the raw value.

Single-candidate fixes are grouped (one text spelling, one inferred failure mode, one target work
order). Ambiguous fixes are one per work order or parts issue, because the right answer can differ
between work orders that share the same text.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from mro_completeness.domain import Domain, in_words
from mro_completeness.linking import (
    NO_ADJUSTMENTS,
    Adjustments,
    Event,
    LinkingIndex,
    times_conflict,
    work_interval,
)
from mro_completeness.model import (
    STATUS_NEEDS_NEW_DATA,
    Asset,
    Candidate,
    CollectItem,
    PartsIssue,
    ScenarioKey,
    WorkOrder,
)
from mro_completeness.requirements import REQUIREMENTS, TIMES_TO_CHECK, TaskConfig
from mro_completeness.scoring import (
    EventOutcome,
    ScenarioCounts,
    count_scenarios,
    outcome_of,
    scenario_keys,
    usable_contributions,
)

MAP_ASSET_REF = "map_asset_ref"
LINK_PARTS_ISSUE = "link_parts_issue"
INFER_FAILURE_MODE = "infer_failure_mode"
FILL_FROM_RECORDS = "fill_from_records"
CHECK_CONFLICTING_TIMES = "check_conflicting_times"
COLLECT_SOURCE = "collect_source"
COLLECT_EXAMPLES = "collect_examples"

PART_MATCH_WINDOW = timedelta(hours=24)

SOURCE_FOR_REQUIREMENT = {"sensor_window_present": "sensor_readings", "parts_linked": "parts_issues"}
"""Requirements that a whole source supplies: with no records in it for an asset type, no cleaning helps."""


@dataclass(frozen=True)
class Proposal:
    """A fix before ranking: what it is, and what accepting each candidate would change."""

    fix_id: str
    kind: str
    title: str
    why_it_matters: str
    affected_work_orders: tuple[str, ...]
    candidates: tuple[Candidate, ...]
    options: tuple[Adjustments, ...]
    """One per candidate. fill_from_records and check_conflicting_times have no candidates and one option
    (someone looks the value up)."""

    @property
    def ambiguous(self) -> bool:
        return len(self.options) > 1


@dataclass(frozen=True)
class Unmatched:
    kind: str
    raw_value: str
    affected_work_orders: tuple[str, ...]


@dataclass(frozen=True)
class RankedFix:
    proposal: Proposal
    scenarios_moved_to_ready: int
    events_made_usable: int
    """Increase in usable (event, task) pairs, i.e. the sum over scenarios of the usable count change."""
    gain_range: tuple[int, int] | None = None


# --- Evidence ---------------------------------------------------------------------------------


def _work_orders(n: int) -> str:
    return f"{n} work order" if n == 1 else f"{n} work orders"


def _quoted(words: tuple[str, ...]) -> str:
    return "'" + " ".join(words) + "'"


def _ids(ids: list[str]) -> str:
    return ", ".join(sorted(ids))


def _for_and_against(results: dict[str, bool], text_for: str, text_against: str,
                     evidence_for: list[str], evidence_against: list[str]) -> None:
    """Add one line per side, naming the work orders where the check passed or failed."""
    passed = [w for w, ok in results.items() if ok]
    failed = [w for w, ok in results.items() if not ok]
    if passed:
        evidence_for.append(f"{text_for} ({_ids(passed)})")
    if failed:
        evidence_against.append(f"{text_against} ({_ids(failed)})")


def _issued_near(issue: PartsIssue, work_order: WorkOrder) -> bool:
    interval = work_interval(work_order)
    if interval is None or issue.issued_at is None:
        return False
    if times_conflict(work_order):  # either time may be wrong, so being near one of them is enough
        return any(abs(issue.issued_at - moment) <= PART_MATCH_WINDOW for moment in interval)
    return interval[0] - PART_MATCH_WINDOW <= issue.issued_at <= interval[1] + PART_MATCH_WINDOW


class EvidenceChecks:
    def __init__(self, index: LinkingIndex, domain: Domain) -> None:
        self.index = index
        self.domain = domain

    def part_issued_for_type(self, work_order: WorkOrder, asset_type: str | None) -> bool:
        """A part of this asset type was issued within 24 h of the work order (linked to it or unlinked)."""
        return asset_type is not None and any(
            self.domain.asset_type_of_part(issue.part_number) == asset_type and _issued_near(issue, work_order)
            for issue in self.index.parts_issues
            if issue.work_order_id in (None, work_order.work_order_id)
        )

    def readings_abnormal(self, work_order: WorkOrder, asset: Asset) -> bool | None:
        """None when there are no readings for the asset in the sensor window."""
        readings = self.index.readings_before(asset.asset_id, work_order.reported_at)
        if not readings:
            return None
        return any(self.domain.is_abnormal(asset.asset_type or "", r.metric, r.value) for r in readings)

    def symptom_fits_type(self, work_order: WorkOrder, asset_type: str | None) -> bool:
        if asset_type is None or asset_type not in self.domain.asset_types:
            return False
        modes = self.domain.asset_types[asset_type].failure_modes
        if work_order.failure_mode is not None:
            return work_order.failure_mode in modes
        return any(self.domain.matching_keywords(work_order.symptom_text, asset_type, m) for m in modes)


# --- map_asset_ref ----------------------------------------------------------------------------


def _ref_tokens(text: str) -> tuple[tuple[str, ...], tuple[int, ...]]:
    """Lowercase words and numbers (leading zeros dropped): 'cl 03', 'CL3' and 'CL-03' all give (cl, 3)."""
    parts = re.findall(r"[a-z]+|\d+", text.lower())
    return (tuple(p for p in parts if not p.isdigit()), tuple(int(p) for p in parts if p.isdigit()))


def _asset_tokens(asset: Asset) -> tuple[set[str], set[int]]:
    """Words from the asset's ID, name and type; numbers from its ID and name."""
    words: set[str] = set()
    numbers: set[int] = set()
    for text, take_numbers in ((asset.asset_id, True), (asset.asset_name, True), (asset.asset_type, False)):
        if text:
            w, n = _ref_tokens(text)
            words.update(w)
            if take_numbers:
                numbers.update(n)
    return words, numbers


def _word_fits(word: str, asset_words: set[str]) -> bool:
    """Equal to an asset word, or (3+ letters) part of one: 'lift' fits a type word ending in 'lift'."""
    return word in asset_words or (len(word) >= 3 and any(word in w for w in asset_words))


def match_asset_ref(raw: str, assets: list[Asset]) -> tuple[list[Asset], bool]:
    """The matching rule for map_asset_ref: normalized text match on name or number.

    Returns (candidates in asset ID order, matched_by_words). First every written word must fit the
    asset's ID, name or type words and every written number must be one of its numbers. If no asset
    passes that, any asset whose numbers include every written number is a candidate (number only).
    """
    words, numbers = _ref_tokens(raw)
    by_id = sorted(assets, key=lambda a: a.asset_id)
    tokens = {a.asset_id: _asset_tokens(a) for a in by_id}
    if words:
        strong = [a for a in by_id
                  if all(_word_fits(w, tokens[a.asset_id][0]) for w in words)
                  and all(n in tokens[a.asset_id][1] for n in numbers)]
        if strong:
            return strong, True
    if numbers:
        return [a for a in by_id if all(n in tokens[a.asset_id][1] for n in numbers)], False
    return [], False


def _asset_candidate(raw: str, asset: Asset, by_words: bool, work_orders: list[WorkOrder],
                     checks: EvidenceChecks) -> Candidate:
    evidence_for: list[str] = []
    evidence_against: list[str] = []
    words, numbers = _ref_tokens(raw)
    asset_type = in_words(asset.asset_type or "unknown type")
    if by_words:
        described = ", ".join(d for d in (asset.asset_name, asset_type) if d)
        evidence_for.append(f"Text match: '{raw}' fits {asset.asset_id} ({described}) by its ID, name or type")
    else:
        evidence_for.append(f"Number match: {', '.join(map(str, numbers))} is in {asset.asset_id}'s "
                            f"ID or name")
        if words:
            evidence_against.append(f"{_quoted(words)} fits nothing in {asset.asset_id}'s ID, "
                                    f"name or type")
        else:
            evidence_against.append("Only a number was written, and other assets share it")
    _for_and_against(
        {w.work_order_id: checks.part_issued_for_type(w, asset.asset_type) for w in work_orders},
        f"A part for {asset_type} assets was issued within 24 h",
        f"No part for {asset_type} assets was issued within 24 h",
        evidence_for, evidence_against)
    abnormal = {w.work_order_id: checks.readings_abnormal(w, asset) for w in work_orders}
    _for_and_against({w: bool(v) for w, v in abnormal.items() if v is not None},
                     f"{asset.asset_id} sensor readings look abnormal before the report",
                     f"{asset.asset_id} sensor readings look normal before the report",
                     evidence_for, evidence_against)
    no_readings = [w for w, v in abnormal.items() if v is None]
    if no_readings:
        evidence_against.append(f"No {asset.asset_id} sensor readings before the report "
                                f"({_ids(no_readings)})")
    _for_and_against(
        {w.work_order_id: checks.symptom_fits_type(w, asset.asset_type) for w in work_orders},
        f"Symptom or failure mode fits {asset_type} failure modes",
        f"Symptom or failure mode fits no {asset_type} failure mode",
        evidence_for, evidence_against)
    return Candidate(asset.asset_id, evidence_for, evidence_against)


def _map_asset_ref_fixes(events: list[Event], index: LinkingIndex,
                         checks: EvidenceChecks) -> tuple[list[Proposal], list[Unmatched]]:
    groups: dict[tuple, list[WorkOrder]] = {}
    for event in events:
        ref = event.work_order.asset_ref
        if event.asset is None and ref is not None:
            groups.setdefault(_ref_tokens(ref), []).append(event.work_order)
    proposals, unmatched = [], []
    assets = list(index.assets_by_id.values())
    why = REQUIREMENTS["asset_linked"].why_the_agent_needs_this + \
        " Until the asset is known, these work orders count toward no scenario."
    for work_orders in groups.values():
        spellings = sorted({w.asset_ref for w in work_orders})  # type: ignore[misc]
        raw = " / ".join(spellings)
        ids = tuple(sorted(w.work_order_id for w in work_orders))
        candidates, by_words = match_asset_ref(spellings[0], assets)
        if not candidates:
            unmatched.append(Unmatched(MAP_ASSET_REF, raw, ids))
        elif len(candidates) == 1:
            [asset] = candidates
            proposals.append(Proposal(
                f"{MAP_ASSET_REF}:{raw}", MAP_ASSET_REF,
                f"Map asset reference '{raw}' to {asset.asset_id} ({_work_orders(len(ids))})", why, ids,
                (_asset_candidate(raw, asset, by_words, work_orders, checks),),
                (Adjustments(asset_for_work_order={w: asset.asset_id for w in ids}),)))
        else:
            for work_order in sorted(work_orders, key=lambda w: w.work_order_id):
                ref = work_order.asset_ref or ""
                proposals.append(Proposal(
                    f"{MAP_ASSET_REF}:{ref}@{work_order.work_order_id}", MAP_ASSET_REF,
                    f"Choose the asset for '{ref}' on {work_order.work_order_id}", why,
                    (work_order.work_order_id,),
                    tuple(_asset_candidate(ref, a, by_words, [work_order], checks) for a in candidates),
                    tuple(Adjustments(asset_for_work_order={work_order.work_order_id: a.asset_id})
                          for a in candidates)))
    return proposals, unmatched


# --- infer_failure_mode -----------------------------------------------------------------------


def failure_mode_candidates(event: Event, domain: Domain) -> dict[str, dict[str, list[str]]]:
    """failure_mode -> {asset_type: keywords matched}. Restricted to the asset's type when the asset is
    linked and its type is known; otherwise every asset type's failure modes are tried."""
    types = ([event.asset_type] if event.asset_type in domain.asset_types else list(domain.asset_types))
    result: dict[str, dict[str, list[str]]] = {}
    for asset_type in types:
        for mode in domain.asset_types[asset_type].failure_modes:  # type: ignore[index]
            keywords = domain.matching_keywords(event.work_order.symptom_text, asset_type, mode)  # type: ignore[arg-type]
            if keywords:
                result.setdefault(mode, {})[asset_type] = keywords  # type: ignore[index]
    return dict(sorted(result.items()))


def _mode_candidate(mode: str, matches: dict[str, tuple[Event, dict[str, list[str]]]]) -> Candidate:
    """matches: work_order_id -> (event, {asset_type: keywords})."""
    mode_words = in_words(mode)
    evidence_for: list[str] = []
    evidence_against: list[str] = []
    by_keyword: dict[str, list[str]] = {}
    for work_order_id, (_event, per_type) in matches.items():
        for keywords in per_type.values():
            for keyword in keywords:
                by_keyword.setdefault(keyword, []).append(work_order_id)
    for keyword, ids in sorted(by_keyword.items()):
        evidence_for.append(f"The symptom text has '{keyword}', a keyword for {mode_words} "
                            f"({_ids(sorted(set(ids)))})")
    linked = {w: e for w, (e, _) in matches.items() if e.asset is not None}
    unlinked = [w for w, (e, _) in matches.items() if e.asset is None]
    for work_order_id, event in linked.items():
        evidence_for.append(f"{mode_words.capitalize()} is a failure mode of {in_words(event.asset_type or '')}, the type of "
                            f"{event.asset.asset_id} ({work_order_id})")  # type: ignore[union-attr]
    if unlinked:
        types = sorted({t for w in unlinked for t in matches[w][1]})
        evidence_against.append(f"Asset not linked, so it can't be checked that {mode_words} "
                                f"(a failure mode of {', '.join(map(in_words, types))}) fits the asset ({_ids(unlinked)})")
    return Candidate(mode, evidence_for, evidence_against)


def _infer_failure_mode_fixes(events: list[Event], domain: Domain) -> tuple[list[Proposal], list[Unmatched]]:
    why = REQUIREMENTS["failure_mode_recorded"].why_the_agent_needs_this + \
        " Without it these work orders count toward no scenario."
    single: dict[str, dict[str, tuple[Event, dict[str, list[str]]]]] = {}
    proposals: list[Proposal] = []
    no_match: dict[str, list[str]] = {}
    for event in events:
        if event.failure_mode is not None:
            continue
        candidates = failure_mode_candidates(event, domain)
        if not candidates:
            no_match.setdefault(event.work_order.symptom_text or "(no symptom text)", []).append(
                event.work_order_id)
        elif len(candidates) == 1:
            [(mode, per_type)] = candidates.items()
            single.setdefault(mode, {})[event.work_order_id] = (event, per_type)
        else:
            work_order_id = event.work_order_id
            proposals.append(Proposal(
                f"{INFER_FAILURE_MODE}:@{work_order_id}", INFER_FAILURE_MODE,
                f"Choose the failure mode for {work_order_id}: '{event.work_order.symptom_text}'", why,
                (work_order_id,),
                tuple(_mode_candidate(m, {work_order_id: (event, per_type)})
                      for m, per_type in candidates.items()),
                tuple(Adjustments(failure_mode_for_work_order={work_order_id: m}) for m in candidates)))
    for mode, matches in sorted(single.items()):
        ids = tuple(sorted(matches))
        proposals.append(Proposal(
            f"{INFER_FAILURE_MODE}:{mode}", INFER_FAILURE_MODE,
            f"Set failure mode to {in_words(mode)} where the symptom text names it ({_work_orders(len(ids))})", why,
            ids, (_mode_candidate(mode, matches),),
            (Adjustments(failure_mode_for_work_order={w: mode for w in ids}),)))
    unmatched = [Unmatched(INFER_FAILURE_MODE, text, tuple(sorted(ids))) for text, ids in no_match.items()]
    return proposals, unmatched


# --- link_parts_issue -------------------------------------------------------------------------


def work_order_candidates(issue: PartsIssue, index: LinkingIndex, domain: Domain) -> list[WorkOrder]:
    """The matching rule for link_parts_issue: any work order (corrective or preventive) open within
    24 h of when the part was issued, whose asset is not of a different asset type than the part."""
    part_type = domain.asset_type_of_part(issue.part_number)
    result = []
    for work_order in index.work_orders:
        if not _issued_near(issue, work_order):
            continue
        asset = index.assets_by_id.get(work_order.asset_ref or "")
        if part_type is not None and asset is not None and asset.asset_type not in (None, part_type):
            continue
        result.append(work_order)
    return sorted(result, key=lambda w: w.work_order_id)


def _work_order_candidate(work_order: WorkOrder, issues: list[PartsIssue], index: LinkingIndex,
                          domain: Domain) -> Candidate:
    evidence_for: list[str] = []
    evidence_against: list[str] = []
    asset = index.assets_by_id.get(work_order.asset_ref or "")
    for issue in issues:
        start, end = work_interval(work_order)  # type: ignore[misc]
        assert issue.issued_at is not None
        if times_conflict(work_order):
            evidence_against.append(f"{issue.issue_id} was issued within 24 h of one of "
                                    f"{work_order.work_order_id}'s times, but it was completed before it "
                                    f"was reported, so its times can't be trusted")
        elif start <= issue.issued_at <= end:
            evidence_for.append(f"{issue.issue_id} was issued while {work_order.work_order_id} was open")
        else:
            hours = (start - issue.issued_at if issue.issued_at < start else issue.issued_at - end)
            side = "before it was reported" if issue.issued_at < start else "after it was completed"
            evidence_against.append(f"{issue.issue_id} was issued {hours.total_seconds() / 3600:.1f} h "
                                    f"{side} (within 24 h)")
        part_type = domain.asset_type_of_part(issue.part_number)
        if part_type is None:
            evidence_against.append(f"Part number {issue.part_number} doesn't show which asset type it is for")
        elif asset is None:
            evidence_against.append(f"{work_order.work_order_id}'s asset is not linked, so it can't be "
                                    f"checked that part {issue.part_number} ({in_words(part_type)}) belongs to it")
        else:
            evidence_for.append(f"Part number {issue.part_number} is for {in_words(part_type)} assets, "
                                f"the type of {asset.asset_id}")
    return Candidate(work_order.work_order_id, evidence_for, evidence_against)


def _link_parts_issue_fixes(index: LinkingIndex, domain: Domain) -> tuple[list[Proposal], list[Unmatched]]:
    why = REQUIREMENTS["parts_linked"].why_the_agent_needs_this + \
        " A part issued with no work order can't be tied to the repair that used it."
    by_target: dict[str, list[PartsIssue]] = {}
    proposals: list[Proposal] = []
    unmatched: list[Unmatched] = []
    for issue in index.parts_issues:
        if issue.work_order_id is not None:
            continue
        candidates = work_order_candidates(issue, index, domain)
        if not candidates:
            unmatched.append(Unmatched(LINK_PARTS_ISSUE, f"{issue.issue_id} ({issue.part_number})", ()))
        elif len(candidates) == 1:
            by_target.setdefault(candidates[0].work_order_id, []).append(issue)
        else:
            proposals.append(Proposal(
                f"{LINK_PARTS_ISSUE}:{issue.issue_id}", LINK_PARTS_ISSUE,
                f"Choose the work order for parts issue {issue.issue_id} ({issue.part_number})", why,
                tuple(w.work_order_id for w in candidates),
                tuple(_work_order_candidate(w, [issue], index, domain) for w in candidates),
                tuple(Adjustments(work_order_for_parts_issue={issue.issue_id: w.work_order_id})
                      for w in candidates)))
    for work_order_id, issues in sorted(by_target.items()):
        issue_ids = ", ".join(i.issue_id for i in issues)
        proposals.append(Proposal(
            f"{LINK_PARTS_ISSUE}:{work_order_id}", LINK_PARTS_ISSUE,
            f"Link parts issue {issue_ids} to {work_order_id}", why, (work_order_id,),
            (_work_order_candidate(index.work_orders_by_id[work_order_id], issues, index, domain),),
            (Adjustments(work_order_for_parts_issue={i.issue_id: work_order_id for i in issues}),)))
    return proposals, unmatched


# --- fill_from_records ------------------------------------------------------------------------


def _fill_from_records_fixes(events: list[Event], config: TaskConfig,
                             observed_until: datetime) -> list[Proposal]:
    used = {r for task in config.tasks for r in task.requirement_ids}
    proposals = []
    for requirement in REQUIREMENTS.values():
        name = requirement.field_someone_can_look_up
        if requirement.requirement_id not in used or name is None:
            continue
        ids = tuple(sorted(e.work_order_id for e in events
                           if not requirement.check(e, config.settings, observed_until)))
        if ids:
            proposals.append(Proposal(
                f"{FILL_FROM_RECORDS}:{name}", FILL_FROM_RECORDS,
                f"Look up {requirement.field_in_words or in_words(name)} for {_work_orders(len(ids))} in other records",
                requirement.why_the_agent_needs_this, ids, (),
                (Adjustments(assumed_recorded={w: frozenset({name}) for w in ids}),)))
    return proposals


def _check_conflicting_times_fixes(events: list[Event], config: TaskConfig) -> list[Proposal]:
    """Never says which time is wrong: the suggestion is that someone checks both."""
    if not any("times_consistent" in task.requirement_ids for task in config.tasks):
        return []
    ids = tuple(sorted(e.work_order_id for e in events if times_conflict(e.work_order)))
    if not ids:
        return []
    return [Proposal(
        f"{CHECK_CONFLICTING_TIMES}:reported_at,completed_at", CHECK_CONFLICTING_TIMES,
        f"Check both the report time and the completion time of {_work_orders(len(ids))} completed before "
        f"being reported",
        REQUIREMENTS["times_consistent"].why_the_agent_needs_this, ids, (),
        (Adjustments(assumed_recorded={w: TIMES_TO_CHECK for w in ids}),))]


def propose_fixes(index: LinkingIndex, domain: Domain, config: TaskConfig,
                  observed_until: datetime) -> tuple[list[Proposal], list[Unmatched]]:
    """Every cleaning fix and every unmatched gap, from the raw data (no fixes applied)."""
    events = index.build_events(NO_ADJUSTMENTS)
    checks = EvidenceChecks(index, domain)
    map_fixes, map_unmatched = _map_asset_ref_fixes(events, index, checks)
    mode_fixes, mode_unmatched = _infer_failure_mode_fixes(events, domain)
    parts_fixes, parts_unmatched = _link_parts_issue_fixes(index, domain)
    lookup_fixes = (_fill_from_records_fixes(events, config, observed_until)
                    + _check_conflicting_times_fixes(events, config))
    unmatched = sorted(map_unmatched + mode_unmatched + parts_unmatched,
                       key=lambda u: (u.kind, u.raw_value))
    return map_fixes + mode_fixes + parts_fixes + lookup_fixes, unmatched


# --- Greedy ranking ---------------------------------------------------------------------------


@dataclass
class PlanState:
    """The data with some fixes accepted: adjustments, each event's outcome, usable count per scenario."""

    adjustments: Adjustments
    outcomes: dict[str, EventOutcome]
    usable: Counter = field(default_factory=Counter)


class Evaluator:
    def __init__(self, index: LinkingIndex, domain: Domain, config: TaskConfig,
                 observed_until: datetime) -> None:
        self.index = index
        self.domain = domain
        self.config = config
        self.observed_until = observed_until
        self.corrective_ids = {w.work_order_id for w in index.corrective_work_orders}

    def outcome(self, work_order_id: str, adjustments: Adjustments) -> EventOutcome:
        event = self.index.build_event(self.index.work_orders_by_id[work_order_id], adjustments)
        return outcome_of(event, self.domain, self.config, self.observed_until)

    def state(self, adjustments: Adjustments) -> PlanState:
        outcomes = {w: self.outcome(w, adjustments) for w in self.corrective_ids}
        usable = Counter(s for o in outcomes.values() for s in usable_contributions(o))
        return PlanState(adjustments, outcomes, usable)

    def try_option(self, state: PlanState, option: Adjustments,
                   affected: tuple[str, ...]) -> tuple[int, int, PlanState]:
        """(scenarios moved to Ready, events made usable, new state) if this option were accepted."""
        adjustments = state.adjustments.merged(option)
        outcomes = dict(state.outcomes)
        usable = Counter(state.usable)
        for work_order_id in affected:
            if work_order_id not in self.corrective_ids:
                continue
            usable.subtract(usable_contributions(outcomes[work_order_id]))
            outcomes[work_order_id] = self.outcome(work_order_id, adjustments)
            usable.update(usable_contributions(outcomes[work_order_id]))
        minimum = self.config.settings.min_usable_events
        changed = set(usable) | set(state.usable)
        moved = sum(1 for s in changed if state.usable[s] < minimum <= usable[s])
        events = sum(usable.values()) - sum(state.usable.values())
        return moved, events, PlanState(adjustments, outcomes, usable)


def greedy_plan(evaluator: Evaluator, proposals: list[Proposal],
                start: PlanState) -> tuple[list[RankedFix], PlanState]:
    """Repeatedly accept the single-candidate fix that moves the most scenarios to Ready (ties: most
    events made usable, then fix_id), recompute, repeat. Every single-candidate fix ends up in the plan."""
    remaining = [p for p in proposals if not p.ambiguous]
    state = start
    plan: list[RankedFix] = []
    while remaining:
        best = None
        for proposal in remaining:
            moved, events, new_state = evaluator.try_option(state, proposal.options[0],
                                                            proposal.affected_work_orders)
            key = (-moved, -events, proposal.fix_id)
            if best is None or key < best[0]:
                best = (key, proposal, moved, events, new_state)
        _, proposal, moved, events, state = best  # type: ignore[misc]
        plan.append(RankedFix(proposal, moved, events))
        remaining.remove(proposal)
    return plan, state


def scenarios_helped(evaluator: Evaluator, plan: list[RankedFix], after_plan: PlanState,
                     fix: RankedFix) -> list[ScenarioKey]:
    """Scenarios where leaving this one fix out of the full plan would leave an event with more gaps, or
    out of the scenario altogether. The event need not be usable: it may still lack something no
    cleaning can supply. Comparing with the full plan also credits fixes that only pay off together."""
    without = NO_ADJUSTMENTS
    for other in plan:
        if other is not fix:
            without = without.merged(other.proposal.options[0])
    helped: set[ScenarioKey] = set()
    for work_order_id in fix.proposal.affected_work_orders:
        if work_order_id not in evaluator.corrective_ids:
            continue
        gaps_with = _gaps(after_plan.outcomes[work_order_id])
        gaps_without = _gaps(evaluator.outcome(work_order_id, without))
        helped.update(s for s, gaps in gaps_with.items()
                      if s not in gaps_without or gaps_without[s] - gaps)
    return [s for s in scenario_keys(evaluator.config, evaluator.domain) if s in helped]


def _gaps(outcome: EventOutcome) -> dict[ScenarioKey, set[str]]:
    """Scenario -> unmet requirements, for the scenarios this event counts toward."""
    if outcome.cell is None:
        return {}
    return {(task_id, *outcome.cell): set(t.unmet) for task_id, t in outcome.by_task.items()
            if not t.not_yet_observable}


def fixes_needed(evaluator: Evaluator, plan: list[RankedFix], after_plan: PlanState,
                 scenario: ScenarioKey) -> list[str]:
    """Fix IDs that together are enough to make a Fixable scenario Ready, in plan order.

    Starts from every plan fix touching an event that ends up usable in the scenario, then drops fixes
    from the end of the plan while the rest are still enough. So each fix left is needed alongside the
    others, though a different combination may also work.
    """
    minimum = evaluator.config.settings.min_usable_events
    usable_events = [w for w, o in after_plan.outcomes.items() if scenario in usable_contributions(o)]

    def enough(proposals: list[Proposal]) -> bool:
        adjustments = NO_ADJUSTMENTS
        for proposal in proposals:
            adjustments = adjustments.merged(proposal.options[0])
        return sum(scenario in usable_contributions(evaluator.outcome(w, adjustments))
                   for w in usable_events) >= minimum

    needed = [r.proposal for r in plan if set(r.proposal.affected_work_orders) & set(usable_events)]
    for proposal in reversed(list(needed)):
        rest = [p for p in needed if p is not proposal]
        if enough(rest):
            needed = rest
    return [p.fix_id for p in needed]


def rank_ambiguous(evaluator: Evaluator, proposals: list[Proposal], after_plan: PlanState) -> list[RankedFix]:
    """Gain of each candidate measured on top of the whole greedy plan; ranked by the top of the range.

    scenarios_moved_to_ready and events_made_usable are 0: an ambiguous fix is not counted anywhere until
    the user picks a candidate. gain_range holds (min, max) scenarios moved to Ready across candidates.
    """
    ranked = []
    for proposal in proposals:
        if not proposal.ambiguous:
            continue
        gains = [evaluator.try_option(after_plan, option, proposal.affected_work_orders)[:2]
                 for option in proposal.options]
        moved = [g[0] for g in gains]
        ranked.append((-max(moved), -max(g[1] for g in gains), proposal.fix_id,
                       RankedFix(proposal, 0, 0, (min(moved), max(moved)))))
    return [r[-1] for r in sorted(ranked, key=lambda r: r[:3])]


# --- Collecting -------------------------------------------------------------------------------


def collecting_items(index: LinkingIndex, domain: Domain, config: TaskConfig,
                     after_fixes: PlanState, statuses: dict[ScenarioKey, str]) -> list[CollectItem]:
    """Items no cleaning can fix, ranked by the number of scenarios they block (ties: title).

    Every "Needs new data" scenario is in at least one item. If a source it needs is missing for its
    asset type, it is in that source's item. If it would be short of usable events even with that source,
    or no source is missing, it is in the examples item for its asset type and failure mode.
    """
    needs_new_data = [s for s, status in statuses.items() if status == STATUS_NEEDS_NEW_DATA]
    requirements_of = {t.task_id: set(t.requirement_ids) for t in config.tasks}
    items: list[CollectItem] = []
    missing_source: dict[str, set[str]] = {asset_type: set() for asset_type in domain.asset_types}
    """asset_type -> requirements no event can meet, because the source behind them has no records."""

    types_with_records = {
        "sensor_readings": {index.assets_by_id[r.asset_id].asset_type
                            for r in index.dataset.sensor_readings if r.asset_id in index.assets_by_id},
        # By part number, or by the work order the part is linked to: an asset type may have no prefix.
        "parts_issues": ({domain.asset_type_of_part(p.part_number) for p in index.parts_issues}
                         | {asset.asset_type for work_order_id in index.parts_by_work_order
                            if (order := index.work_orders_by_id.get(work_order_id)) is not None
                            and (asset := index.assets_by_id.get(order.asset_ref or "")) is not None}),
    }
    for asset_type in domain.asset_types:
        for requirement_id, source in SOURCE_FOR_REQUIREMENT.items():
            if asset_type in types_with_records[source]:
                continue
            missing_source[asset_type].add(requirement_id)
            blocked = [s for s in needs_new_data
                       if s[1] == asset_type and requirement_id in requirements_of[s[0]]]
            if blocked:
                items.append(CollectItem(
                    COLLECT_SOURCE, f"Start collecting {in_words(source)} for {in_words(asset_type)} assets",
                    f"No {in_words(asset_type)} asset has any {in_words(source)}, so cleaning can't help. "
                    + REQUIREMENTS[requirement_id].why_the_agent_needs_this,
                    blocked))

    minimum = config.settings.min_usable_events
    outcomes = list(after_fixes.outcomes.values())
    counts = count_scenarios(outcomes, config, domain)
    usable_given_sources: Counter = Counter()
    """Events per scenario whose only gaps, if any, are sources missing for the asset type."""
    usable_after_waiting: Counter = Counter()
    """Events per scenario that lack nothing but the end of their follow-up window."""
    for outcome in outcomes:
        if outcome.cell is None:
            continue
        for task_id, result in outcome.by_task.items():
            scenario = (task_id, *outcome.cell)
            if result.not_yet_observable:
                usable_after_waiting[scenario] += not result.unmet
            else:
                usable_given_sources[scenario] += set(result.unmet) <= missing_source[outcome.cell[0]]

    for asset_type, mode in domain.cells():
        blocked = [s for s in needs_new_data
                   if s[1:] == (asset_type, mode) and usable_given_sources[s] < minimum]
        if not blocked:
            continue
        waiting_is_enough = all(counts[s].usable + usable_after_waiting[s] >= minimum for s in blocked)
        mode_words, type_words = in_words(mode), in_words(asset_type)
        title = (f"Wait for recent {mode_words} repairs on {type_words} assets to finish their follow-up"
                 if waiting_is_enough else f"Collect more examples of {mode_words} on {type_words} assets")
        items.append(CollectItem(
            COLLECT_EXAMPLES, title,
            f"The agent needs {minimum} usable examples per task to be trained and tested on {mode_words}. "
            + " ".join(_shortfall(s[0], counts[s], usable_after_waiting[s], config) for s in blocked),
            blocked))
    return sorted(items, key=lambda item: (-len(item.scenarios_blocked), item.title))


def _shortfall(task_id: str, counts: ScenarioCounts, usable_after_waiting: int, config: TaskConfig) -> str:
    """How many usable examples one task has, what its other events lack, and how far waiting would get it.

    Counted with every single-candidate fix accepted, like usable_if_fixed.
    """
    minimum = config.settings.min_usable_events
    task = in_words(task_id).capitalize()
    text = f"{task} has {counts.usable}"
    not_usable = counts.events_total - counts.usable
    if not_usable:
        lacking = ", ".join(f"{REQUIREMENTS[r].when_unmet} ({n})" for r, n in counts.unmet.items() if n)
        text += f"; {not_usable} more event{'' if not_usable == 1 else 's'} can't be used: {lacking}"
    text += "."
    if usable_after_waiting:
        total = counts.usable + usable_after_waiting
        one = usable_after_waiting == 1
        outcome = "enough without new examples" if total >= minimum else f"still short of {minimum}"
        text += (f" {usable_after_waiting} recent repair{' is' if one else 's are'} still inside "
                 f"{'its' if one else 'their'} {config.settings.follow_up_days}-day follow-up window; waiting "
                 f"would bring this to {total}, {outcome}.")
    return text
