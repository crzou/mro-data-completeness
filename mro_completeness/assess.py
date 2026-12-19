"""assess(dataset) -> Assessment: the whole pipeline (docs/model.md, section 9)."""

from __future__ import annotations

from pathlib import Path

from mro_completeness.domain import load_domain
from mro_completeness.fixes import (
    Evaluator,
    RankedFix,
    collecting_items,
    fixes_needed,
    greedy_plan,
    propose_fixes,
    rank_ambiguous,
    scenarios_helped,
)
from mro_completeness.linking import NO_ADJUSTMENTS, LinkingIndex
from mro_completeness.model import STATUS_FIXABLE, Assessment, Dataset, Fix, ScenarioKey, ScenarioResult
from mro_completeness.requirements import load_tasks
from mro_completeness.scoring import count_scenarios, scenario_keys, status_of


def assess(dataset: Dataset, tasks_file: Path | None = None,
           failure_modes_file: Path | None = None) -> Assessment:
    """Assess a dataset against the agent tasks in tasks_file (default: the packaged tasks.toml).

    failure_modes_file holds the organization's asset types and failure modes (default: the packaged
    failure_modes.toml). A missing file raises FileNotFoundError; a malformed one raises ValueError
    listing everything wrong with it.
    """
    config = load_tasks(tasks_file)
    domain = load_domain(failure_modes_file)
    settings = config.settings
    observed_until = dataset.data_observed_until
    index = LinkingIndex(dataset, settings.sensor_window_hours, settings.follow_up_days)
    evaluator = Evaluator(index, domain, config, observed_until)

    now = evaluator.state(NO_ADJUSTMENTS)
    proposals, unmatched = propose_fixes(index, domain, config, observed_until)
    plan, after_fixes = greedy_plan(evaluator, proposals, now)
    ambiguous = rank_ambiguous(evaluator, proposals, after_fixes)

    counts_now = count_scenarios(now.outcomes.values(), config, domain)
    counts_fixed = count_scenarios(after_fixes.outcomes.values(), config, domain)
    scenarios = []
    statuses = {}
    for key in scenario_keys(config, domain):
        current, fixed = counts_now[key], counts_fixed[key]
        status = status_of(current.usable, fixed.usable, settings.min_usable_events)
        statuses[key] = status
        scenarios.append(ScenarioResult(
            task=key[0], asset_type=key[1], failure_mode=key[2], status=status,
            usable_now=current.usable, usable_if_fixed=fixed.usable,
            events_total=current.events_total, unmet=dict(current.unmet),
            fixes_needed=(fixes_needed(evaluator, plan, after_fixes, key)
                          if status == STATUS_FIXABLE else [])))

    return Assessment(
        data_observed_until=observed_until,
        settings=settings.as_dict(),
        scenarios=scenarios,
        unplaced_events=sorted((o.work_order_id, o.unplaced_reason) for o in now.outcomes.values()
                               if o.cell is None),  # type: ignore[misc]
        not_yet_observable={k: c.not_yet_observable for k, c in counts_now.items() if c.not_yet_observable},
        cleaning_plan=([_as_fix(r, scenarios_helped(evaluator, plan, after_fixes, r)) for r in plan]
                       + [_as_fix(r, []) for r in ambiguous]),
        unmatched=[(u.kind, u.raw_value, list(u.affected_work_orders)) for u in unmatched],
        collecting=collecting_items(index, domain, config, after_fixes, statuses),
        anomalies=list(dataset.anomalies),
    )


def _as_fix(ranked: RankedFix, helped: list[ScenarioKey]) -> Fix:
    p = ranked.proposal
    return Fix(
        fix_id=p.fix_id, kind=p.kind, title=p.title, why_it_matters=p.why_it_matters,
        affected_work_orders=list(p.affected_work_orders), candidates=list(p.candidates),
        ambiguous=p.ambiguous, scenarios_moved_to_ready=ranked.scenarios_moved_to_ready,
        events_made_usable=ranked.events_made_usable, gain_range=ranked.gain_range,
        scenarios_helped=helped)
