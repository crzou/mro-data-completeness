"""Connector for the asset registry: assets.csv."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from mro_completeness.connectors.csv_reading import RowParser, duplicate_id_anomalies, read_csv
from mro_completeness.model import ANOMALY_ROW_SKIPPED, Anomaly, Asset, LoadResult

COLUMNS = ("asset_id", "asset_name", "asset_type", "location", "installed_on")


class AssetsConnector:
    source_name = "assets"
    file_name = "assets.csv"

    def load(self, folder: Path, read_at: datetime | None = None) -> LoadResult:
        read_at = read_at or datetime.now()
        rows, anomalies = read_csv(folder / self.file_name, self.source_name, COLUMNS)
        records: list[Asset] = []
        for row in rows:
            parser = RowParser(self.source_name, row, record_id=None, read_at=read_at)
            asset_id = parser.as_text("asset_id")
            if asset_id is None:
                anomalies.append(
                    Anomaly(self.source_name, None, ANOMALY_ROW_SKIPPED,
                            f"line {row.line_number}: no asset_id")
                )
                continue
            parser.record_id = asset_id
            records.append(
                Asset(
                    asset_id=asset_id,
                    asset_name=parser.as_text("asset_name"),
                    asset_type=parser.as_text("asset_type"),
                    location=parser.as_text("location"),
                    installed_on=parser.as_date("installed_on"),
                )
            )
            anomalies.extend(parser.anomalies)
        anomalies.extend(duplicate_id_anomalies(self.source_name, records, lambda a: a.asset_id))
        return LoadResult(records=records, anomalies=anomalies)
