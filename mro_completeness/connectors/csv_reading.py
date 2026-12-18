"""Shared helpers for connectors that read CSV files.

The rule throughout: an empty cell is missing (None, no anomaly); a non-empty cell that does not parse
is also None, and an anomaly says which row, which column and what the raw text was. Nothing is guessed
and nothing is dropped without an anomaly.
"""

from __future__ import annotations

import csv
import math
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, TypeVar

from mro_completeness.model import (
    ANOMALY_DUPLICATE_ID,
    ANOMALY_MALFORMED_ROW,
    ANOMALY_MISSING_COLUMN,
    ANOMALY_SOURCE_MISSING,
    ANOMALY_UNEXPECTED_COLUMN,
    ANOMALY_UNPARSEABLE_VALUE,
    Anomaly,
)

T = TypeVar("T")


@dataclass
class CsvRow:
    """One data row: its line number in the file (header is line 1) and its cells by column name."""

    line_number: int
    cells: dict[str, str]


@dataclass
class RowParser:
    """Parses the cells of one row and records an anomaly for every value that does not parse."""

    source: str
    row: CsvRow
    record_id: str | None
    anomalies: list[Anomaly] = field(default_factory=list)

    def raw(self, column: str) -> str | None:
        """The stripped cell text, or None if the cell is empty or the column is absent."""
        text = self.row.cells.get(column)
        if text is None:
            return None
        text = text.strip()
        return text or None

    def as_text(self, column: str) -> str | None:
        return self.raw(column)

    def _parse(self, column: str, parse: Callable[[str], T], expected: str) -> T | None:
        text = self.raw(column)
        if text is None:
            return None
        try:
            return parse(text)
        except ValueError:
            self.anomalies.append(
                Anomaly(
                    source=self.source,
                    record_id=self.record_id,
                    kind=ANOMALY_UNPARSEABLE_VALUE,
                    detail=f"line {self.row.line_number}: {column}={text!r} is not {expected}",
                )
            )
            return None

    def as_datetime(self, column: str) -> datetime | None:
        return self._parse(column, datetime.fromisoformat, "an ISO 8601 timestamp")

    def as_date(self, column: str) -> date | None:
        return self._parse(column, date.fromisoformat, "an ISO 8601 date")

    def as_float(self, column: str) -> float | None:
        return self._parse(column, _finite_float, "a number")

    def as_int(self, column: str) -> int | None:
        return self._parse(column, int, "a whole number")

    def as_choice(self, column: str, allowed: tuple[str, ...]) -> str | None:
        def parse(text: str) -> str:
            if text not in allowed:
                raise ValueError(text)
            return text

        return self._parse(column, parse, "one of " + ", ".join(allowed))


def _finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(text)
    return value


def read_csv(
    path: Path, source: str, expected_columns: tuple[str, ...]
) -> tuple[list[CsvRow], list[Anomaly]]:
    """Read a CSV file with a header row. Problems with the file's shape become anomalies."""
    anomalies: list[Anomaly] = []
    if not path.is_file():
        anomalies.append(
            Anomaly(source, None, ANOMALY_SOURCE_MISSING, f"{path.name} not found in {path.parent}")
        )
        return [], anomalies

    rows: list[CsvRow] = []
    # utf-8-sig accepts files with or without a byte order mark (spreadsheet exports often add one).
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        header = [name.strip() for name in (reader.fieldnames or [])]
        reader.fieldnames = header
        for column in expected_columns:
            if column not in header:
                anomalies.append(
                    Anomaly(source, None, ANOMALY_MISSING_COLUMN, f"{path.name} has no {column} column")
                )
        for column in header:
            if column not in expected_columns:
                anomalies.append(
                    Anomaly(
                        source, None, ANOMALY_UNEXPECTED_COLUMN,
                        f"{path.name} has a column {column!r} that is not read",
                    )
                )
        for cells in reader:
            line_number = reader.line_num
            extra = cells.pop(None, None)  # type: ignore[call-overload]
            if extra:
                anomalies.append(
                    Anomaly(
                        source, None, ANOMALY_MALFORMED_ROW,
                        f"line {line_number}: {len(extra)} more cells than the header; not read",
                    )
                )
            rows.append(
                CsvRow(line_number, {k: v for k, v in cells.items() if v is not None})
            )
    return rows, anomalies


def duplicate_id_anomalies(
    source: str, records: list[Any], get_id: Callable[[Any], str]
) -> Iterator[Anomaly]:
    """One anomaly for every record whose ID was already used by an earlier record."""
    seen: dict[str, int] = {}
    for record in records:
        record_id = get_id(record)
        seen[record_id] = seen.get(record_id, 0) + 1
        if seen[record_id] > 1:
            yield Anomaly(
                source, record_id, ANOMALY_DUPLICATE_ID,
                f"{record_id} appears more than once (occurrence {seen[record_id]}); all rows kept",
            )
