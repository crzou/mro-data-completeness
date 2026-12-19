"""Canonical records and assessment output: the shared contract in docs/model.md, sections 4 and 9.

Every other module builds on these names, so they match the doc exactly. `None` always means
"missing": connectors never guess a value they cannot parse (they record an `Anomaly` instead).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, fields, is_dataclass
from datetime import date, datetime
from typing import Any

# --- Section 4: canonical records -----------------------------------------------------------


@dataclass(frozen=True)
class Asset:
    asset_id: str
    asset_name: str | None
    asset_type: str | None
    location: str | None
    installed_on: date | None


@dataclass(frozen=True)
class WorkOrder:
    work_order_id: str
    asset_ref: str | None
    work_type: str | None
    reported_at: datetime | None
    completed_at: datetime | None
    symptom_text: str | None
    failure_mode: str | None
    technician: str | None
    labor_hours: float | None


@dataclass(frozen=True)
class PartsIssue:
    issue_id: str
    work_order_id: str | None
    part_number: str | None
    part_description: str | None
    quantity: int | None
    issued_at: datetime | None


@dataclass(frozen=True)
class SensorReading:
    asset_id: str
    measured_at: datetime
    metric: str
    value: float


@dataclass(frozen=True)
class Anomaly:
    source: str
    record_id: str | None
    kind: str
    detail: str


# The anomaly kinds connectors record. Plain strings so they read well in the report and in JSON.
ANOMALY_UNPARSEABLE_VALUE = "unparseable_value"
"""A cell had a value that is not valid for its column; the field was set to None."""
ANOMALY_COMPLETED_BEFORE_REPORTED = "completed_before_reported"
"""A work order's completed_at is earlier than its reported_at. Both values are kept."""
ANOMALY_DUPLICATE_ID = "duplicate_id"
"""Two or more rows share an ID. Every row is kept; one anomaly per extra row."""
ANOMALY_ROW_SKIPPED = "row_skipped"
"""A row could not become a record at all (its ID or a required value is missing or unparseable)."""
ANOMALY_MISSING_COLUMN = "missing_column"
"""The header lacks an expected column; that field is None in every record."""
ANOMALY_UNEXPECTED_COLUMN = "unexpected_column"
"""The header has a column the connector does not know; its values are not read."""
ANOMALY_MALFORMED_ROW = "malformed_row"
"""A row has more cells than the header; the extra cells are not read."""
ANOMALY_SOURCE_MISSING = "source_missing"
"""The source's file does not exist in the folder; the source contributes no records."""
ANOMALY_FUTURE_DATE = "future_date"
"""A timestamp later than today, so a typing error; the field was set to None."""
ANOMALY_IMPLAUSIBLE_VALUE = "implausible_value"
"""A number that can't be right for its column (e.g. 0 labor hours); the field was set to None."""
ANOMALY_MISSING_WORK_TYPE = "missing_work_type"
"""No work_type, so we can't tell whether the work order is a failure. Kept, but not an event."""
ANOMALY_UNKNOWN_WORK_ORDER = "unknown_work_order"
"""A parts issue names a work order that is not in the work orders source. Kept as written."""
ANOMALY_DOUBLE_ENTRY = "double_entry"
"""Every field but the ID matches an earlier work order. Both are kept, but it is one event; record_id is
the later row."""
ANOMALY_POSSIBLE_DOUBLE_ENTRY = "possible_double_entry"
"""Two work orders look like one job but differ somewhere, so a person should check. Both count;
record_id is the one reported later."""
ANOMALY_LIKELY_DOUBLE_ENTRY = ANOMALY_DOUBLE_ENTRY  # old name, until linking.py uses the new one
ANOMALY_SENSOR_ERROR_VALUE = "sensor_error_value"
"""Readings hold an error code such as -999 instead of a measurement; they are not used."""
ANOMALY_STUCK_SENSOR = "stuck_sensor"
"""A long run of identical readings, so the sensor had probably stopped measuring; not used."""
ANOMALY_NOT_UTF8 = "not_utf8"
"""The file is not UTF-8; it was read as Windows text, so accented letters may be wrong."""
ANOMALY_TIME_ZONE_CONVERTED = "time_zone_converted"
"""Timestamps carried a time zone and were converted to UTC. Sources without one may be hours apart."""

WORK_TYPE_CORRECTIVE = "corrective"
WORK_TYPE_PREVENTIVE = "preventive"
WORK_TYPES = (WORK_TYPE_CORRECTIVE, WORK_TYPE_PREVENTIVE)


@dataclass(frozen=True)
class LoadResult:
    """What one connector returns: its records plus every anomaly it found."""

    records: list[Any]
    anomalies: list[Anomaly]


@dataclass(frozen=True)
class Dataset:
    """All four sources of one organization, as canonical records."""

    assets: list[Asset]
    work_orders: list[WorkOrder]
    parts_issues: list[PartsIssue]
    sensor_readings: list[SensorReading]
    anomalies: list[Anomaly]
    data_observed_until: datetime
    """The latest timestamp seen in any source (dates such as installed_on are not timestamps)."""


# --- Section 9: assessment output -----------------------------------------------------------

ScenarioKey = tuple[str, str, str]
"""(task, asset_type, failure_mode), e.g. ("diagnose", "pump", "seal_leak")."""

STATUS_READY = "Ready"
STATUS_FIXABLE = "Fixable"
STATUS_NEEDS_NEW_DATA = "Needs new data"
STATUSES = (STATUS_READY, STATUS_FIXABLE, STATUS_NEEDS_NEW_DATA)

FIX_CATEGORY_CLEANING = "cleaning"
FIX_CATEGORY_COLLECTING = "collecting"


@dataclass(frozen=True)
class ScenarioResult:
    task: str
    asset_type: str
    failure_mode: str
    status: str
    """One of STATUSES."""
    usable_now: int
    usable_if_fixed: int
    events_total: int
    unmet: dict[str, int]
    """requirement_id -> number of events in this scenario that fail it."""
    fixes_needed: list[str] = field(default_factory=list)
    """Fixable scenarios only: fix_ids of cleaning fixes that together are enough to make it Ready, in
    plan order. Leaving any one of them out would not be enough. Other combinations may work too."""


@dataclass(frozen=True)
class Candidate:
    value: str
    """The proposed value: an asset_id, a work_order_id or a failure_mode."""
    evidence_for: list[str]
    evidence_against: list[str]


@dataclass(frozen=True)
class Fix:
    fix_id: str
    kind: str
    """map_asset_ref, link_parts_issue, infer_failure_mode, fill_from_records or
    check_conflicting_times (section 8)."""
    title: str
    why_it_matters: str
    affected_work_orders: list[str]
    candidates: list[Candidate]
    ambiguous: bool
    scenarios_moved_to_ready: int
    events_made_usable: int
    gain_range: tuple[int, int] | None
    """(min, max) across candidates; only for ambiguous fixes, otherwise None."""
    scenarios_helped: list[ScenarioKey] = field(default_factory=list)
    """Scenarios where this fix closes a gap in at least one event, even if that event still needs
    something else (say, a source nobody collects yet). Empty for ambiguous fixes."""


@dataclass(frozen=True)
class CollectItem:
    kind: str
    """collect_source or collect_examples (section 8)."""
    title: str
    why_it_matters: str
    scenarios_blocked: list[ScenarioKey]
    """The scenarios this item blocks; ranking uses len(scenarios_blocked)."""


@dataclass(frozen=True)
class Assessment:
    data_observed_until: datetime
    settings: dict[str, int]
    """sensor_window_hours, follow_up_days, min_usable_events (as in tasks.toml)."""
    scenarios: list[ScenarioResult]
    unplaced_events: list[tuple[str, str]]
    """(work_order_id, reason)."""
    not_yet_observable: dict[ScenarioKey, int]
    """Events excluded from a scenario's counts because their follow-up window is still open."""
    cleaning_plan: list[Fix]
    """The greedy plan of single-candidate fixes, then the ambiguous ("needs your choice") fixes,
    which have ambiguous=True (section 8)."""
    unmatched: list[tuple[str, str, list[str]]]
    """(kind, raw_value, affected_work_orders): gaps for which no candidate passed the matching rule."""
    collecting: list[CollectItem]
    anomalies: list[Anomaly]

    def to_json(self, indent: int | None = 2) -> str:
        return json.dumps(to_jsonable(self), indent=indent, ensure_ascii=False)


def scenario_label(key: ScenarioKey) -> str:
    """("diagnose", "pump", "seal_leak") -> "diagnose x pump x seal_leak"."""
    return " x ".join(key)


def to_jsonable(value: Any) -> Any:
    """Turn a dataclass tree into plain JSON types.

    Dates become ISO 8601 strings, tuples become lists, and tuple dictionary keys (scenario keys)
    become "task x asset_type x failure_mode" strings.
    """
    if is_dataclass(value) and not isinstance(value, type):
        return {f.name: to_jsonable(getattr(value, f.name)) for f in fields(value)}
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {
            (scenario_label(k) if isinstance(k, tuple) else str(k)): to_jsonable(v)
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [to_jsonable(v) for v in value]
    return value
