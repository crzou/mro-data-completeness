"""Build events from a Dataset (docs/model.md, section 5).

An event is one corrective work order plus everything linked to it. Linking is exact: an asset_ref
links only when it equals an asset_id, a parts issue only when its work_order_id equals the work
order's ID. Fuzzy matching lives in fixes.py and only ever produces suggestions.

Accepted fixes are applied as `Adjustments` on top of the raw records, which are never changed, so
"usable now" and "usable if fixes are accepted" come from the same code.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from mro_completeness.domain import Domain
from mro_completeness.model import (
    ANOMALY_DOUBLE_ENTRY,
    WORK_TYPE_CORRECTIVE,
    Asset,
    Dataset,
    PartsIssue,
    SensorReading,
    WorkOrder,
)


@dataclass(frozen=True)
class Adjustments:
    """Fixes accepted (or being tried) on top of the raw data. Keys are work order or issue IDs."""

    asset_for_work_order: dict[str, str] = field(default_factory=dict)
    failure_mode_for_work_order: dict[str, str] = field(default_factory=dict)
    work_order_for_parts_issue: dict[str, str] = field(default_factory=dict)
    assumed_recorded: dict[str, frozenset[str]] = field(default_factory=dict)
    """work_order_id -> work order fields someone has agreed to look up (fill_from_records)."""

    def merged(self, other: Adjustments) -> Adjustments:
        assumed = dict(self.assumed_recorded)
        for work_order_id, names in other.assumed_recorded.items():
            assumed[work_order_id] = assumed.get(work_order_id, frozenset()) | names
        return Adjustments(
            asset_for_work_order={**self.asset_for_work_order, **other.asset_for_work_order},
            failure_mode_for_work_order={**self.failure_mode_for_work_order,
                                         **other.failure_mode_for_work_order},
            work_order_for_parts_issue={**self.work_order_for_parts_issue,
                                        **other.work_order_for_parts_issue},
            assumed_recorded=assumed,
        )


NO_ADJUSTMENTS = Adjustments()


@dataclass(frozen=True)
class Event:
    work_order: WorkOrder
    asset: Asset | None
    failure_mode: str | None
    parts: tuple[PartsIssue, ...]
    sensor_window: tuple[SensorReading, ...]
    later_failures: tuple[str, ...]
    """IDs of corrective work orders on the same asset and failure mode reported within
    follow_up_days after this one was completed."""
    assumed_recorded: frozenset[str] = frozenset()

    @property
    def work_order_id(self) -> str:
        return self.work_order.work_order_id

    @property
    def asset_type(self) -> str | None:
        return self.asset.asset_type if self.asset else None


def first_row_per_id(work_orders: list[WorkOrder]) -> list[WorkOrder]:
    """Duplicate work order IDs are kept by the connector (and recorded as anomalies); an event is
    counted once per ID, from the first row."""
    seen: dict[str, WorkOrder] = {}
    for work_order in work_orders:
        seen.setdefault(work_order.work_order_id, work_order)
    return list(seen.values())


def double_entry_ids(dataset: Dataset) -> set[str]:
    """Work orders the connector flagged as an exact copy of an earlier one under another ID. Both records
    stay in the dataset and the anomaly stays in the report; only the first is linked and counted.
    Possible double entries are not included: they may be separate failures, so they count."""
    return {a.record_id for a in dataset.anomalies
            if a.kind == ANOMALY_DOUBLE_ENTRY and a.source == "work_orders" and a.record_id is not None}


def times_conflict(work_order: WorkOrder) -> bool:
    """Completed before reported. One of the two times is probably wrong, and we can't tell which."""
    return (work_order.reported_at is not None and work_order.completed_at is not None
            and work_order.completed_at < work_order.reported_at)


def work_interval(work_order: WorkOrder) -> tuple[datetime, datetime] | None:
    """(earliest, latest) of reported_at and completed_at, whichever are known."""
    moments = [m for m in (work_order.reported_at, work_order.completed_at) if m is not None]
    return (min(moments), max(moments)) if moments else None


class LinkingIndex:
    """Lookups built once per dataset, so events can be rebuilt cheaply under different adjustments."""

    def __init__(self, dataset: Dataset, sensor_window_hours: int, follow_up_days: int) -> None:
        self.dataset = dataset
        self.sensor_window = timedelta(hours=sensor_window_hours)
        self.follow_up = timedelta(days=follow_up_days)
        second_entries = double_entry_ids(dataset)
        self.work_orders = [w for w in first_row_per_id(dataset.work_orders)
                            if w.work_order_id not in second_entries]
        self.work_orders_by_id = {w.work_order_id: w for w in self.work_orders}
        self.corrective_work_orders = [w for w in self.work_orders
                                       if w.work_type == WORK_TYPE_CORRECTIVE]
        self.assets_by_id: dict[str, Asset] = {}
        for asset in dataset.assets:
            self.assets_by_id.setdefault(asset.asset_id, asset)
        self.parts_issues: list[PartsIssue] = []
        seen_issues: set[str] = set()
        for issue in dataset.parts_issues:
            if issue.issue_id not in seen_issues:
                seen_issues.add(issue.issue_id)
                self.parts_issues.append(issue)
        self.parts_by_work_order: dict[str, list[PartsIssue]] = {}
        for issue in self.parts_issues:
            if issue.work_order_id is not None:
                self.parts_by_work_order.setdefault(issue.work_order_id, []).append(issue)
        self.parts_issues_by_id = {p.issue_id: p for p in self.parts_issues}
        readings: dict[str, list[SensorReading]] = {}
        for reading in dataset.sensor_readings:
            readings.setdefault(reading.asset_id, []).append(reading)
        self.readings_by_asset = {a: sorted(rs, key=lambda r: r.measured_at) for a, rs in readings.items()}
        self.reading_times = {a: [r.measured_at for r in rs] for a, rs in self.readings_by_asset.items()}

    def readings_before(self, asset_id: str, moment: datetime | None) -> tuple[SensorReading, ...]:
        """Readings for the asset in the sensor window up to and including `moment`."""
        if moment is None or asset_id not in self.reading_times:
            return ()
        times = self.reading_times[asset_id]
        start = bisect_left(times, moment - self.sensor_window)
        end = bisect_right(times, moment)
        return tuple(self.readings_by_asset[asset_id][start:end])

    def build_event(self, work_order: WorkOrder, adjustments: Adjustments = NO_ADJUSTMENTS) -> Event:
        """One event without later_failures (which need every other event; see build_events)."""
        work_order_id = work_order.work_order_id
        asset_id = adjustments.asset_for_work_order.get(work_order_id, work_order.asset_ref)
        asset = self.assets_by_id.get(asset_id) if asset_id is not None else None
        failure_mode = adjustments.failure_mode_for_work_order.get(work_order_id, work_order.failure_mode)
        parts = list(self.parts_by_work_order.get(work_order_id, []))
        for issue_id, target in adjustments.work_order_for_parts_issue.items():
            issue = self.parts_issues_by_id.get(issue_id)
            if target == work_order_id and issue is not None and issue.work_order_id is None:
                parts.append(issue)
        return Event(
            work_order=work_order,
            asset=asset,
            failure_mode=failure_mode,
            parts=tuple(parts),
            sensor_window=self.readings_before(asset.asset_id, work_order.reported_at) if asset else (),
            later_failures=(),
            assumed_recorded=adjustments.assumed_recorded.get(work_order_id, frozenset()),
        )

    def build_events(self, adjustments: Adjustments = NO_ADJUSTMENTS) -> list[Event]:
        events = [self.build_event(w, adjustments) for w in self.corrective_work_orders]
        by_asset_and_mode: dict[tuple[str, str], list[Event]] = {}
        for event in events:
            if event.asset is not None and event.failure_mode is not None:
                by_asset_and_mode.setdefault((event.asset.asset_id, event.failure_mode), []).append(event)
        result = []
        for event in events:
            completed = event.work_order.completed_at
            later: tuple[str, ...] = ()
            if (event.asset is not None and event.failure_mode is not None and completed is not None
                    and not times_conflict(event.work_order)):
                later = tuple(
                    other.work_order_id
                    for other in by_asset_and_mode[(event.asset.asset_id, event.failure_mode)]
                    if other is not event and other.work_order.reported_at is not None
                    and completed < other.work_order.reported_at <= completed + self.follow_up
                )
            result.append(Event(event.work_order, event.asset, event.failure_mode, event.parts,
                                event.sensor_window, later, event.assumed_recorded))
        return result


def build_events(dataset: Dataset, sensor_window_hours: int, follow_up_days: int,
                 adjustments: Adjustments = NO_ADJUSTMENTS) -> list[Event]:
    """One event per corrective work order ID, leaving out exact double entries, in the order read."""
    return LinkingIndex(dataset, sensor_window_hours, follow_up_days).build_events(adjustments)


def placement(event: Event, domain: Domain) -> tuple[tuple[str, str] | None, str | None]:
    """((asset_type, failure_mode), None) for a placed event, or (None, reason) for an unplaced one."""
    reasons = []
    work_order = event.work_order
    if event.asset is None:
        if work_order.asset_ref is None:
            reasons.append("no asset recorded")
        else:
            reasons.append(f"asset reference '{work_order.asset_ref}' is not an asset ID")
    elif event.asset.asset_type is None:
        reasons.append(f"asset {event.asset.asset_id} has no asset type in the registry")
    elif event.asset.asset_type not in domain.asset_types:
        reasons.append(f"asset type '{event.asset.asset_type}' is not in the failure modes file")
    if event.failure_mode is None:
        reasons.append("no failure mode recorded")
    elif not reasons and not domain.has_cell(event.asset_type, event.failure_mode):  # type: ignore[arg-type]
        reasons.append(f"failure mode '{event.failure_mode}' is not listed for asset type "
                       f"'{event.asset_type}'")
    if reasons:
        return None, "; ".join(reasons)
    return (event.asset_type, event.failure_mode), None  # type: ignore[return-value]
