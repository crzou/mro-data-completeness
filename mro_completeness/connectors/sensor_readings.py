"""Connector for sensor readings: sensor_readings.csv.

Every field of a SensorReading is required (a reading without a time, metric or value says nothing),
so a row missing any of them, or with one that does not parse, is skipped and recorded as an anomaly.
Error codes and long runs of identical values are not measurements either: they are left out, with one
anomaly per asset and metric (error codes) or per run (stuck sensor) saying how many and when.
"""

from __future__ import annotations

from datetime import datetime
from itertools import groupby
from pathlib import Path

from mro_completeness.connectors.csv_reading import RowParser, read_csv, time_zone_anomalies
from mro_completeness.model import (
    ANOMALY_ROW_SKIPPED,
    ANOMALY_SENSOR_ERROR_VALUE,
    ANOMALY_STUCK_SENSOR,
    Anomaly,
    LoadResult,
    SensorReading,
)

COLUMNS = ("asset_id", "measured_at", "metric", "value")

ERROR_VALUES = (-999.0, -999.9, -9999.0)  # codes loggers commonly write when a sensor fails
# A judgment call; tune it to how often the sensors report and how coarsely they round. At 10, healthy
# sensors in the generated data were occasionally flagged by chance.
MIN_STUCK_READINGS = 14


def leave_out_non_measurements(
    readings: list[SensorReading], source: str
) -> tuple[list[SensorReading], list[Anomaly]]:
    anomalies: list[Anomaly] = []
    left_out: set[int] = set()
    by_sensor: dict[tuple[str, str], list[SensorReading]] = {}
    for reading in readings:
        by_sensor.setdefault((reading.asset_id, reading.metric), []).append(reading)

    def leave_out(bad: list[SensorReading], kind: str, what: str) -> None:
        left_out.update(id(r) for r in bad)
        anomalies.append(Anomaly(
            source, bad[0].asset_id, kind,
            f"{bad[0].metric}: {len(bad)} readings {what} between {bad[0].measured_at.isoformat()} "
            f"and {bad[-1].measured_at.isoformat()}; not used"))

    for sensor_readings in by_sensor.values():
        sensor_readings.sort(key=lambda r: r.measured_at)
        errors = [r for r in sensor_readings if r.value in ERROR_VALUES]
        if errors:
            leave_out(errors, ANOMALY_SENSOR_ERROR_VALUE, "hold an error code")
        measured = [r for r in sensor_readings if r.value not in ERROR_VALUES]
        for value, run in groupby(measured, key=lambda r: r.value):
            same = list(run)
            if len(same) >= MIN_STUCK_READINGS:
                leave_out(same, ANOMALY_STUCK_SENSOR, f"in a row are exactly {value:g}")
    return [r for r in readings if id(r) not in left_out], anomalies


class SensorReadingsConnector:
    source_name = "sensor_readings"
    file_name = "sensor_readings.csv"

    def load(self, folder: Path, read_at: datetime | None = None) -> LoadResult:
        read_at = read_at or datetime.now()
        rows, anomalies = read_csv(folder / self.file_name, self.source_name, COLUMNS)
        records: list[SensorReading] = []
        zoned_times = 0
        for row in rows:
            parser = RowParser(self.source_name, row, record_id=None, read_at=read_at)
            asset_id = parser.as_text("asset_id")
            measured_at = parser.as_datetime("measured_at")
            metric = parser.as_text("metric")
            value = parser.as_float("value")
            anomalies.extend(parser.anomalies)
            zoned_times += parser.zoned_times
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
        records, sensor_anomalies = leave_out_non_measurements(records, self.source_name)
        anomalies.extend(sensor_anomalies)
        anomalies.extend(time_zone_anomalies(self.source_name, zoned_times))
        return LoadResult(records=records, anomalies=anomalies)
