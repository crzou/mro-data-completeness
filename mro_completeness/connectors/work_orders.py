"""Connector for work orders: work_orders.csv."""

from __future__ import annotations

from pathlib import Path

from mro_completeness.connectors.csv_reading import RowParser, duplicate_id_anomalies, read_csv
from mro_completeness.model import (
    ANOMALY_COMPLETED_BEFORE_REPORTED,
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


class WorkOrdersConnector:
    source_name = "work_orders"
    file_name = "work_orders.csv"

    def load(self, folder: Path) -> LoadResult:
        rows, anomalies = read_csv(folder / self.file_name, self.source_name, COLUMNS)
        records: list[WorkOrder] = []
        for row in rows:
            parser = RowParser(self.source_name, row, record_id=None)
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
                labor_hours=parser.as_float("labor_hours"),
            )
            anomalies.extend(parser.anomalies)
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
        return LoadResult(records=records, anomalies=anomalies)
