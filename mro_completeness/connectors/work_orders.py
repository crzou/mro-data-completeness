"""Connector for work orders: work_orders.csv."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

from mro_completeness.connectors.csv_reading import (
    RowParser,
    duplicate_id_anomalies,
    read_csv,
    time_zone_anomalies,
)
from mro_completeness.model import (
    ANOMALY_COMPLETED_BEFORE_REPORTED,
    ANOMALY_DOUBLE_ENTRY,
    ANOMALY_MISSING_WORK_TYPE,
    ANOMALY_POSSIBLE_DOUBLE_ENTRY,
    ANOMALY_ROW_SKIPPED,
    WORK_TYPES,
    Anomaly,
    LoadResult,
    WorkOrder,
)

COLUMNS = (
    "work_order_id", "asset_ref", "work_type", "reported_at", "completed_at", "symptom_text",
    "failure_mode", "technician", "labor_hours",
)

# Judgment calls, not researched figures.
MAX_LABOR_HOURS = 200.0
DOUBLE_ENTRY_WINDOW = timedelta(hours=2)


def double_entry_anomalies(work_orders: list[WorkOrder]) -> Iterator[Anomaly]:
    """Pairs of different IDs that are, or may be, one job entered twice.

    double_entry: every field but the ID matches an earlier row, so it is counted once.
    possible_double_entry: same asset text, work type and symptom, reported within DOUBLE_ENTRY_WINDOW
    while the earlier job was still open. It may be a second failure, so both count and a person checks.
    """
    first_rows: dict[str, WorkOrder] = {}
    for work_order in work_orders:  # a repeated ID is reported as duplicate_id
        first_rows.setdefault(work_order.work_order_id, work_order)
    # Without these fields a match says little: two nearly empty rows look alike without being one job.
    identifiable = [w for w in first_rows.values()
                    if w.asset_ref and w.work_type and w.symptom_text and w.reported_at]

    originals: dict[WorkOrder, WorkOrder] = {}
    for work_order in identifiable:
        original = originals.setdefault(replace(work_order, work_order_id=""), work_order)
        if original is not work_order:
            yield Anomaly(
                WorkOrdersConnector.source_name, work_order.work_order_id, ANOMALY_DOUBLE_ENTRY,
                f"every field but the ID matches {original.work_order_id}; counted as one job")

    latest: dict[tuple[str, str, str], WorkOrder] = {}
    for work_order in sorted(originals.values(), key=lambda w: (w.reported_at, w.work_order_id)):
        key = (work_order.asset_ref, work_order.work_type, work_order.symptom_text)
        earlier = latest.get(key)
        latest[key] = work_order
        if earlier is None or work_order.reported_at - earlier.reported_at > DOUBLE_ENTRY_WINDOW:
            continue
        # If the earlier job was finished, the same symptom is a new failure, which the agent needs to
        # see. A completion before its own report is a conflicting time, so it doesn't show that.
        finished_first = (earlier.completed_at is not None
                          and earlier.reported_at <= earlier.completed_at <= work_order.reported_at)
        if not finished_first:
            yield Anomaly(
                WorkOrdersConnector.source_name, work_order.work_order_id, ANOMALY_POSSIBLE_DOUBLE_ENTRY,
                f"may be the same job as {earlier.work_order_id}: same asset and symptom text, reported "
                f"{earlier.reported_at.isoformat()} and {work_order.reported_at.isoformat()}; both "
                "counted until someone checks")


class WorkOrdersConnector:
    source_name = "work_orders"
    file_name = "work_orders.csv"

    def load(self, folder: Path, read_at: datetime | None = None) -> LoadResult:
        read_at = read_at or datetime.now()
        rows, anomalies = read_csv(folder / self.file_name, self.source_name, COLUMNS)
        records: list[WorkOrder] = []
        zoned_times = 0
        for row in rows:
            parser = RowParser(self.source_name, row, record_id=None, read_at=read_at)
            work_order_id = parser.as_text("work_order_id")
            if work_order_id is None:
                anomalies.append(
                    Anomaly(self.source_name, None, ANOMALY_ROW_SKIPPED,
                            f"line {row.line_number}: no work_order_id")
                )
                continue
            parser.record_id = work_order_id
            work_order = WorkOrder(
                work_order_id=work_order_id,
                asset_ref=parser.as_text("asset_ref"),
                work_type=parser.as_choice("work_type", WORK_TYPES),
                reported_at=parser.as_datetime("reported_at"),
                completed_at=parser.as_datetime("completed_at"),
                symptom_text=parser.as_text("symptom_text"),
                failure_mode=parser.as_text("failure_mode"),
                technician=parser.as_text("technician"),
                labor_hours=parser.as_float_between("labor_hours", above=0, at_most=MAX_LABOR_HOURS),
            )
            if parser.raw("work_type") is None:
                parser.flag(ANOMALY_MISSING_WORK_TYPE, "work_type",
                            "is empty, so we can't tell whether this was a failure; not counted as an event")
            anomalies.extend(parser.anomalies)
            zoned_times += parser.zoned_times
            if (
                work_order.reported_at is not None
                and work_order.completed_at is not None
                and work_order.completed_at < work_order.reported_at
            ):
                # Both values are kept: we cannot know which one is wrong.
                anomalies.append(
                    Anomaly(
                        self.source_name, work_order_id, ANOMALY_COMPLETED_BEFORE_REPORTED,
                        f"line {row.line_number}: completed_at {work_order.completed_at.isoformat()} "
                        f"is before reported_at {work_order.reported_at.isoformat()}",
                    )
                )
            records.append(work_order)
        anomalies.extend(
            duplicate_id_anomalies(self.source_name, records, lambda w: w.work_order_id)
        )
        anomalies.extend(double_entry_anomalies(records))
        anomalies.extend(time_zone_anomalies(self.source_name, zoned_times))
        return LoadResult(records=records, anomalies=anomalies)
