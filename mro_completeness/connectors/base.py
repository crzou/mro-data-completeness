"""The connector interface (docs/model.md, section 4).

A connector reads one source and returns canonical records plus the anomalies it found. Adding a new
system means writing one class with a `source_name` and a `load(folder)` method.
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from mro_completeness.model import LoadResult

__all__ = ["Connector", "LoadResult"]


class Connector(Protocol):
    source_name: str  # e.g. "work_orders"

    def load(self, folder: Path) -> LoadResult: ...
