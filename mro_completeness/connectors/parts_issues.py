"""Connector for parts issued from the store: parts_issues.csv."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from mro_completeness.connectors.csv_reading import (
    RowParser,
    duplicate_id_anomalies,
    read_csv,
    time_zone_anomalies,
)
from mro_completeness.model import ANOMALY_ROW_SKIPPED, Anomaly, LoadResult, PartsIssue

COLUMNS = ("issue_id", "work_order_id", "part_number", "part_description", "quantity", "issued_at")


class PartsIssuesConnector:
    source_name = "parts_issues"
    file_name = "parts_issues.csv"

    def load(self, folder: Path, read_at: datetime | None = None) -> LoadResult:
        read_at = read_at or datetime.now()
        rows, anomalies = read_csv(folder / self.file_name, self.source_name, COLUMNS)
        records: list[PartsIssue] = []
        zoned_times = 0
        for row in rows:
            parser = RowParser(self.source_name, row, record_id=None, read_at=read_at)
            issue_id = parser.as_text("issue_id")
            if issue_id is None:
                anomalies.append(
                    Anomaly(self.source_name, None, ANOMALY_ROW_SKIPPED,
                            f"line {row.line_number}: no issue_id")
                )
                continue
            parser.record_id = issue_id
            records.append(
                PartsIssue(
                    issue_id=issue_id,
                    # Empty means nobody recorded why the part left the store: a gap, not an error.
                    work_order_id=parser.as_text("work_order_id"),
                    part_number=parser.as_text("part_number"),
                    part_description=parser.as_text("part_description"),
                    quantity=parser.as_int("quantity"),
                    issued_at=parser.as_datetime("issued_at"),
                )
            )
            anomalies.extend(parser.anomalies)
            zoned_times += parser.zoned_times
        anomalies.extend(duplicate_id_anomalies(self.source_name, records, lambda p: p.issue_id))
        anomalies.extend(time_zone_anomalies(self.source_name, zoned_times))
        return LoadResult(records=records, anomalies=anomalies)
