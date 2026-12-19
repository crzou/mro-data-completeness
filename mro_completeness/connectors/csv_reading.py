"""Shared helpers for connectors that read CSV files.

The rule throughout: an empty cell is missing (None, no anomaly); a non-empty cell that does not parse
is also None, and an anomaly says which row, which column and what the raw text was. Nothing is guessed
and nothing is dropped without an anomaly.
"""

from __future__ import annotations

import csv
import io
import math
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, TypeVar

from mro_completeness.model import (
    ANOMALY_DUPLICATE_ID,
    ANOMALY_FUTURE_DATE,
    ANOMALY_IMPLAUSIBLE_VALUE,
    ANOMALY_MALFORMED_ROW,
    ANOMALY_MISSING_COLUMN,
    ANOMALY_NOT_UTF8,
    ANOMALY_SOURCE_MISSING,
    ANOMALY_TIME_ZONE_CONVERTED,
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
    read_at: datetime
    """When the data was read; anything dated later is a typing error."""
    anomalies: list[Anomaly] = field(default_factory=list)
    zoned_times: int = 0
    """How many timestamps in this row carried a time zone."""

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
        """A timestamp without a time zone. One that has a zone is converted to UTC and counted."""
        moment = self._parse(column, datetime.fromisoformat, "an ISO 8601 timestamp")
        if moment is None:
            return None
        if moment.tzinfo is not None:
            self.zoned_times += 1
            moment = moment.astimezone(timezone.utc).replace(tzinfo=None)
        # A day of slack, so a time zone difference is never mistaken for the future.
        if moment > self.read_at + timedelta(days=1):
            self.flag(ANOMALY_FUTURE_DATE, column, "is in the future")
            return None
        return moment

    def flag(self, kind: str, column: str, problem: str) -> None:
        text = self.raw(column)
        self.anomalies.append(Anomaly(
            self.source, self.record_id, kind,
            f"line {self.row.line_number}: {column}{'' if text is None else f'={text!r}'} {problem}"))

    def as_float_between(self, column: str, above: float, at_most: float) -> float | None:
        """A number in (above, at_most]; anything else is recorded as implausible and becomes None."""
        value = self.as_float(column)
        if value is not None and not above < value <= at_most:
            self.flag(ANOMALY_IMPLAUSIBLE_VALUE, column,
                      f"is not plausible (expected more than {above:g}, at most {at_most:g})")
            return None
        return value

    def as_date(self, column: str) -> date | None:
        day = self._parse(column, date.fromisoformat, "an ISO 8601 date")
        if day is not None and day > (self.read_at + timedelta(days=1)).date():
            self.flag(ANOMALY_FUTURE_DATE, column, "is in the future")
            return None
        return day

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


def _delimiter(text: str, expected_columns: tuple[str, ...]) -> str:
    """Comma, semicolon or tab: whichever makes the header match the most expected columns."""
    header = text.partition("\n")[0]

    def matches(delimiter: str) -> int:
        names = {name.strip() for name in next(csv.reader([header.strip()], delimiter=delimiter), [])}
        return len(names & set(expected_columns))

    return max((",", ";", "\t"), key=matches)  # max keeps the first, so a tie means comma


def time_zone_anomalies(source: str, zoned_times: int) -> list[Anomaly]:
    """One note per source, not one per timestamp."""
    if not zoned_times:
        return []
    return [Anomaly(source, None, ANOMALY_TIME_ZONE_CONVERTED,
                    f"{zoned_times} timestamps carry a time zone and were converted to UTC; times "
                    "without one are used as written, so sources may be hours apart")]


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
    content = path.read_bytes()
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = content.decode("cp1252", errors="replace")
        anomalies.append(Anomaly(source, None, ANOMALY_NOT_UTF8,
                                 f"{path.name} is not UTF-8; read as Windows text"))
    with io.StringIO(text, newline="") as handle:
        reader = csv.DictReader(handle, delimiter=_delimiter(text, expected_columns))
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
