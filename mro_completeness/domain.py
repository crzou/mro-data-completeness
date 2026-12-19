"""Domain knowledge read from failure_modes.toml: asset types, their failure modes, part numbers, sensors.

This is the only way the rest of the tool learns what kinds of assets and failures exist. Another
organization supplies its own failure_modes.toml; no Python file changes.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

FAILURE_MODES_FILE = Path(__file__).resolve().parent / "failure_modes.toml"


@dataclass(frozen=True)
class AssetTypeProfile:
    asset_type: str
    part_number_prefix: str | None
    """Parts whose part_number starts with this belong to this asset type."""
    sensor_normal_ranges: dict[str, tuple[float, float]]
    """metric -> (low, high). Empty when the asset type has no sensors."""
    failure_modes: dict[str, tuple[str, ...]]
    """failure_mode -> lowercase symptom keywords, matched as whole words or phrases."""


@dataclass(frozen=True)
class Domain:
    asset_types: dict[str, AssetTypeProfile]

    def cells(self) -> list[tuple[str, str]]:
        """Every (asset_type, failure_mode) pair, in file order."""
        return [(t, m) for t, profile in self.asset_types.items() for m in profile.failure_modes]

    def has_cell(self, asset_type: str, failure_mode: str) -> bool:
        profile = self.asset_types.get(asset_type)
        return profile is not None and failure_mode in profile.failure_modes

    def asset_type_of_part(self, part_number: str | None) -> str | None:
        """The asset type whose part number prefix this part has, or None."""
        if not part_number:
            return None
        for asset_type, profile in self.asset_types.items():
            if profile.part_number_prefix and part_number.startswith(profile.part_number_prefix):
                return asset_type
        return None

    def matching_keywords(self, text: str | None, asset_type: str, failure_mode: str) -> list[str]:
        """The keywords of this failure mode that appear in text (whole words, any case)."""
        if not text or not self.has_cell(asset_type, failure_mode):
            return []
        keywords = self.asset_types[asset_type].failure_modes[failure_mode]
        return [k for k in keywords if keyword_in_text(k, text)]

    def is_abnormal(self, asset_type: str, metric: str, value: float) -> bool:
        """True when the reading is outside the normal range for its metric. Unknown metrics are not."""
        profile = self.asset_types.get(asset_type)
        if profile is None or metric not in profile.sensor_normal_ranges:
            return False
        low, high = profile.sensor_normal_ranges[metric]
        return not low <= value <= high


def keyword_in_text(keyword: str, text: str) -> bool:
    return re.search(rf"\b{re.escape(keyword)}\b", text, re.IGNORECASE) is not None


def load_domain(path: Path | None = None) -> Domain:
    with (path or FAILURE_MODES_FILE).open("rb") as handle:
        raw = tomllib.load(handle)["asset_types"]
    return Domain({
        asset_type: AssetTypeProfile(
            asset_type=asset_type,
            part_number_prefix=info.get("part_number_prefix"),
            sensor_normal_ranges={m: (float(lo), float(hi))
                                  for m, (lo, hi) in info.get("sensor_normal_ranges", {}).items()},
            failure_modes={m: tuple(k.lower() for k in keywords)
                           for m, keywords in info.get("failure_modes", {}).items()},
        )
        for asset_type, info in raw.items()
    })
