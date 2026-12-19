"""The connector interface (docs/model.md, section 4).

A connector reads one source and returns canonical records plus the anomalies it found.

To read the same kind of data from another system (say, work orders from a different product), write a
class with a `source_name` and a `load(folder, read_at)` method, and use it in `load_dataset`, which names its
four connectors by hand. A new kind of data (say, inspections) needs more: a record type and a field on
`Dataset` in model.py, and changes to linking, requirements and fixes before it affects the results.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Protocol

from mro_completeness.model import LoadResult

__all__ = ["Connector", "LoadResult"]


class Connector(Protocol):
    source_name: str  # e.g. "work_orders"

    def load(self, folder: Path, read_at: datetime | None = None) -> LoadResult:
        """`read_at` is when the data was read (default: now). A later time must be a typing error."""
        ...
