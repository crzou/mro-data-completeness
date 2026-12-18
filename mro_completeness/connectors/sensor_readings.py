"""Connector for sensor readings: sensor_readings.csv.

Every field of a SensorReading is required (a reading without a time, metric or value says nothing),
so a row missing any of them, or with one that does not parse, is skipped and recorded as an anomaly.
"""

from __future__ import annotations

from pathlib import Path

from mro_completeness.connectors.csv_reading import RowParser, read_csv
from mro_completeness.model import ANOMALY_ROW_SKIPPED, Anomaly, LoadResult, SensorReading

COLUMNS = ("asset_id", "measured_at", "metric", "value")


class SensorReadingsConnector:
    source_name = "sensor_readings"
    file_name = "sensor_readings.csv"

    def load(self, folder: Path) -> LoadResult:
        rows, anomalies = read_csv(folder / self.file_name, self.source_name, COLUMNS)
        records: list[SensorReading] = []
        for row in rows:
            parser = RowParser(self.source_name, row, record_id=None)
            asset_id = parser.as_text("asset_id")
            measured_at = parser.as_datetime("measured_at")
            metric = parser.as_text("metric")
            value = parser.as_float("value")
            anomalies.extend(parser.anomalies)
            missing = [
                name
                for name, parsed in (
                    ("asset_id", asset_id), ("measured_at", measured_at),
                    ("metric", metric), ("value", value),
                )
                if parsed is None
            ]
            if missing:
                anomalies.append(
                    Anomaly(
                        self.source_name, asset_id, ANOMALY_ROW_SKIPPED,
                        f"line {row.line_number}: no usable {', '.join(missing)}",
                    )
                )
                continue
            records.append(SensorReading(asset_id, measured_at, metric, value))  # type: ignore[arg-type]
        return LoadResult(records=records, anomalies=anomalies)
