"""Connectors: one per source system, each returning canonical records (docs/model.md, section 4)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from mro_completeness.connectors.assets import AssetsConnector
from mro_completeness.connectors.base import Connector
from mro_completeness.connectors.parts_issues import PartsIssuesConnector
from mro_completeness.connectors.sensor_readings import SensorReadingsConnector
from mro_completeness.connectors.work_orders import WorkOrdersConnector
from mro_completeness.model import ANOMALY_UNKNOWN_WORK_ORDER, Anomaly, Dataset, LoadResult

__all__ = [
    "AssetsConnector",
    "Connector",
    "LoadResult",
    "PartsIssuesConnector",
    "SensorReadingsConnector",
    "WorkOrdersConnector",
    "load_dataset",
]


def load_dataset(folder: Path | str, read_at: datetime | None = None) -> Dataset:
    """Run every connector on one organization's folder and bundle the results.

    `read_at` is when the data was read (default: now); anything dated later is a typing error.
    """
    read_at = read_at or datetime.now()
    folder = Path(folder)
    if not folder.is_dir():
        raise FileNotFoundError(f"No data folder at {folder}")

    assets = AssetsConnector().load(folder, read_at)
    work_orders = WorkOrdersConnector().load(folder, read_at)
    parts_issues = PartsIssuesConnector().load(folder, read_at)
    sensor_readings = SensorReadingsConnector().load(folder, read_at)
    results: list[LoadResult] = [assets, work_orders, parts_issues, sensor_readings]

    # The one check that needs two sources: a part booked to a work order that doesn't exist.
    known_work_orders = {w.work_order_id for w in work_orders.records}
    unknown_work_orders = [
        Anomaly(PartsIssuesConnector.source_name, p.issue_id, ANOMALY_UNKNOWN_WORK_ORDER,
                f"work_order_id {p.work_order_id!r} is not in the work orders")
        for p in parts_issues.records
        if p.work_order_id is not None and p.work_order_id not in known_work_orders
    ]

    timestamps: list[datetime] = []
    for work_order in work_orders.records:
        timestamps += [t for t in (work_order.reported_at, work_order.completed_at) if t is not None]
    timestamps += [p.issued_at for p in parts_issues.records if p.issued_at is not None]
    timestamps += [r.measured_at for r in sensor_readings.records]
    if not timestamps:
        raise ValueError(f"No readable timestamps in any source in {folder}")

    return Dataset(
        assets=assets.records,
        work_orders=work_orders.records,
        parts_issues=parts_issues.records,
        sensor_readings=sensor_readings.records,
        anomalies=[anomaly for result in results for anomaly in result.anomalies]
        + unknown_work_orders,
        data_observed_until=max(timestamps),
    )
