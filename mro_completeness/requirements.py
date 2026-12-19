"""Requirement checks and agent tasks (docs/model.md, section 6).

A requirement is a small named check on one event, with a plain-language sentence saying why the
agent needs it. Tasks are data (tasks.toml): a list of requirement IDs plus the shared settings.
Adding a new kind of check means adding one entry to REQUIREMENTS.
"""

from __future__ import annotations

import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from mro_completeness.linking import Event, times_conflict, work_interval

TASKS_FILE = Path(__file__).resolve().parent / "tasks.toml"


@dataclass(frozen=True)
class Settings:
    sensor_window_hours: int
    follow_up_days: int
    min_usable_events: int

    def as_dict(self) -> dict[str, int]:
        return {"sensor_window_hours": self.sensor_window_hours,
                "follow_up_days": self.follow_up_days,
                "min_usable_events": self.min_usable_events}


@dataclass(frozen=True)
class Requirement:
    requirement_id: str
    when_unmet: str
    """What is wrong when an event fails this check, in the user's words."""
    why_the_agent_needs_this: str
    check: Callable[[Event, Settings, datetime], bool]
    """(event, settings, data_observed_until) -> passes."""
    failing_means_not_yet_observable: bool = False
    """When True, an event failing this check is excluded from the task's counts (only time fixes it)."""
    field_someone_can_look_up: str | None = None
    """The work order field a fill_from_records fix would supply, if any."""
    field_in_words: str | None = None
    """That field as the user reads it, where its name with spaces isn't plain enough."""


TIMES_TO_CHECK = frozenset({"reported_at", "completed_at"})
"""Assumed sorted out once someone accepts a check_conflicting_times fix."""


def _times_consistent(event: Event, settings: Settings, observed_until: datetime) -> bool:
    return not times_conflict(event.work_order) or TIMES_TO_CHECK <= event.assumed_recorded


def _follow_up_observable(event: Event, settings: Settings, observed_until: datetime) -> bool:
    """The whole follow-up window after the repair lies inside the data.

    The window starts at the later of completed_at and reported_at. Normally that is completed_at; when
    it is missing, reported_at is the earliest the repair could have finished; when the two conflict,
    neither is trusted and the later one is the cautious choice. With neither time there is nothing to
    wait for, and completion_recorded fails instead.
    """
    interval = work_interval(event.work_order)
    return interval is None or interval[1] + timedelta(days=settings.follow_up_days) <= observed_until


def _recorded(field_name: str) -> Callable[[Event, Settings, datetime], bool]:
    def check(event: Event, settings: Settings, observed_until: datetime) -> bool:
        value = getattr(event.work_order, field_name)
        present = value is not None and (not isinstance(value, str) or value.strip() != "")
        return present or field_name in event.assumed_recorded
    return check


REQUIREMENTS: dict[str, Requirement] = {r.requirement_id: r for r in [
    Requirement(
        "asset_linked",
        "asset not identified",
        "The agent can only learn from a failure if it knows which asset failed, and so its type, "
        "history and sensors.",
        lambda event, settings, until: event.asset is not None,
    ),
    Requirement(
        "failure_mode_recorded",
        "failure mode missing",
        "The failure mode is the answer the agent is trained and tested against; without it the event "
        "teaches nothing.",
        lambda event, settings, until: event.failure_mode is not None,
    ),
    Requirement(
        "symptom_recorded",
        "symptom missing",
        "The symptom is what the agent starts from when diagnosing; without it there is no question to "
        "answer.",
        _recorded("symptom_text"),
        field_someone_can_look_up="symptom_text",
    ),
    Requirement(
        "sensor_window_present",
        "no sensor readings before the failure",
        "Readings before the failure let the agent tie a cause to measurable signals, not just words.",
        lambda event, settings, until: len(event.sensor_window) > 0,
    ),
    Requirement(
        "parts_linked",
        "no parts linked",
        "To recommend parts, the agent must see which parts a real repair of this failure used.",
        lambda event, settings, until: len(event.parts) > 0,
    ),
    Requirement(
        "labor_recorded",
        "labor hours missing",
        "To estimate effort and downtime, the agent must see how many hours the repair took.",
        _recorded("labor_hours"),
        field_someone_can_look_up="labor_hours",
    ),
    Requirement(
        "technician_recorded",
        "technician missing",
        "To plan who does the work, and to ask the right person, the agent must see who did the repair.",
        _recorded("technician"),
        field_someone_can_look_up="technician",
    ),
    Requirement(
        "completion_recorded",
        "completion time missing",
        "The follow-up window starts when the repair is done, so the agent needs a completion time.",
        _recorded("completed_at"),
        field_someone_can_look_up="completed_at",
        field_in_words="completion time",
    ),
    Requirement(
        "times_consistent",
        "times conflict",
        "A repair can't finish before the problem is reported, so one of the two times is probably wrong. "
        "The agent relies on both: the report time picks the sensor readings before the failure, and the "
        "completion time starts the follow-up window.",
        _times_consistent,
    ),
    Requirement(
        "follow_up_observable",
        "too recent to judge",
        "To see whether the same failure came back, the whole follow-up window after the repair must "
        "lie inside the data.",
        _follow_up_observable,
        failing_means_not_yet_observable=True,
    ),
]}


@dataclass(frozen=True)
class Task:
    task_id: str
    why: str
    requirement_ids: tuple[str, ...]


@dataclass(frozen=True)
class TaskConfig:
    settings: Settings
    tasks: tuple[Task, ...]


def load_tasks(path: Path | None = None) -> TaskConfig:
    """Read tasks.toml (the packaged one by default). Unknown requirement IDs are an error."""
    with (path or TASKS_FILE).open("rb") as handle:
        raw = tomllib.load(handle)
    settings = Settings(**{name: int(raw["settings"][name])
                           for name in ("sensor_window_hours", "follow_up_days", "min_usable_events")})
    tasks = []
    for task_id, info in raw["tasks"].items():
        unknown = [r for r in info["requirements"] if r not in REQUIREMENTS]
        if unknown:
            raise ValueError(f"Task {task_id} uses unknown requirements {unknown}; "
                             f"known: {sorted(REQUIREMENTS)}")
        tasks.append(Task(task_id, info.get("why", ""), tuple(info["requirements"])))
    return TaskConfig(settings, tuple(tasks))


@dataclass(frozen=True)
class TaskOutcome:
    """How one event does on one task."""

    not_yet_observable: bool
    unmet: tuple[str, ...]
    """Requirement IDs the event fails (excluding the not-yet-observable one)."""

    @property
    def usable(self) -> bool:
        return not self.not_yet_observable and not self.unmet


def evaluate(event: Event, task: Task, settings: Settings, observed_until: datetime) -> TaskOutcome:
    not_yet_observable = False
    unmet = []
    for requirement_id in task.requirement_ids:
        requirement = REQUIREMENTS[requirement_id]
        if requirement.check(event, settings, observed_until):
            continue
        if requirement.failing_means_not_yet_observable:
            not_yet_observable = True
        else:
            unmet.append(requirement_id)
    return TaskOutcome(not_yet_observable, tuple(unmet))
