"""Scenario counts and status (docs/model.md, section 7).

A scenario is (task, asset_type, failure_mode). Every task x every (asset_type, failure_mode) cell in
failure_modes.toml is a scenario, including cells with no events at all.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime

from mro_completeness.domain import Domain
from mro_completeness.linking import Event, placement
from mro_completeness.model import (
    STATUS_FIXABLE,
    STATUS_NEEDS_NEW_DATA,
    STATUS_READY,
    ScenarioKey,
)
from mro_completeness.requirements import REQUIREMENTS, TaskConfig, TaskOutcome, evaluate


@dataclass(frozen=True)
class EventOutcome:
    """Where one event is placed and how it does on every task."""

    work_order_id: str
    cell: tuple[str, str] | None
    """(asset_type, failure_mode), or None for an unplaced event."""
    unplaced_reason: str | None
    by_task: dict[str, TaskOutcome]


def outcome_of(event: Event, domain: Domain, config: TaskConfig, observed_until: datetime) -> EventOutcome:
    cell, reason = placement(event, domain)
    by_task = {task.task_id: evaluate(event, task, config.settings, observed_until) for task in config.tasks}
    return EventOutcome(event.work_order_id, cell, reason, by_task)


def scenario_keys(config: TaskConfig, domain: Domain) -> list[ScenarioKey]:
    """Task order from tasks.toml, then asset type and failure mode order from failure_modes.toml."""
    return [(task.task_id, asset_type, mode) for task in config.tasks for asset_type, mode in domain.cells()]


@dataclass
class ScenarioCounts:
    usable: int = 0
    events_total: int = 0
    """Placed events, not counting those not yet observable for this task."""
    not_yet_observable: int = 0
    unmet: dict[str, int] = field(default_factory=dict)


def count_scenarios(outcomes: Iterable[EventOutcome], config: TaskConfig,
                    domain: Domain) -> dict[ScenarioKey, ScenarioCounts]:
    counts = {}
    for task in config.tasks:
        for asset_type, mode in domain.cells():
            counts[(task.task_id, asset_type, mode)] = ScenarioCounts(
                unmet={r: 0 for r in task.requirement_ids
                       if not REQUIREMENTS[r].failing_means_not_yet_observable})
    for outcome in outcomes:
        if outcome.cell is None:
            continue
        for task_id, task_outcome in outcome.by_task.items():
            scenario = counts[(task_id, *outcome.cell)]
            if task_outcome.not_yet_observable:
                scenario.not_yet_observable += 1
                continue
            scenario.events_total += 1
            scenario.usable += task_outcome.usable
            for requirement_id in task_outcome.unmet:
                scenario.unmet[requirement_id] += 1
    return counts


def usable_contributions(outcome: EventOutcome) -> list[ScenarioKey]:
    """The scenarios this event counts as a usable event in."""
    if outcome.cell is None:
        return []
    return [(task_id, *outcome.cell) for task_id, t in outcome.by_task.items() if t.usable]


def status_of(usable_now: int, usable_if_fixed: int, min_usable_events: int) -> str:
    if usable_now >= min_usable_events:
        return STATUS_READY
    if usable_if_fixed >= min_usable_events:
        return STATUS_FIXABLE
    return STATUS_NEEDS_NEW_DATA

