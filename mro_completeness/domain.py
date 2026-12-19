"""Domain knowledge read from failure_modes.toml: asset types, their failure modes, part numbers, sensors.

This is the only way the rest of the tool learns what kinds of assets and failures exist. Another
organization supplies its own failure_modes.toml; no Python file changes.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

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


def in_words(identifier: str) -> str:
    """An identifier as a person would read it: 'seal_leak' -> 'seal leak'."""
    return identifier.replace("_", " ")


def keyword_in_text(keyword: str, text: str) -> bool:
    return re.search(rf"\b{re.escape(keyword)}\b", text, re.IGNORECASE) is not None


def load_domain(path: Path | None = None) -> Domain:
    """Read a failure modes file (the packaged one by default).

    Raises FileNotFoundError if it doesn't exist, and ValueError listing every problem if it is malformed.
    """
    path = path or FAILURE_MODES_FILE
    if not path.is_file():
        raise FileNotFoundError(f"No failure modes file at {path}")
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise ValueError(f"{path} is not valid TOML: {error}") from error
    problems = _problems(raw)
    if problems:
        raise ValueError(f"{path} is not a valid failure modes file:\n" + "\n".join(f"- {p}" for p in problems))
    return Domain({
        asset_type: AssetTypeProfile(
            asset_type=asset_type,
            part_number_prefix=info.get("part_number_prefix"),
            sensor_normal_ranges={m: (float(lo), float(hi))
                                  for m, (lo, hi) in info.get("sensor_normal_ranges", {}).items()},
            failure_modes={m: tuple(k.lower() for k in keywords)
                           for m, keywords in info["failure_modes"].items()},
        )
        for asset_type, info in raw["asset_types"].items()
    })


ASSET_TYPE_KEYS = ("part_number_prefix", "sensor_normal_ranges", "failure_modes")


def _problems(raw: dict[str, Any]) -> list[str]:
    """Everything wrong with a parsed failure modes file, in plain words. Empty when it is valid."""
    asset_types = raw.get("asset_types")
    if not isinstance(asset_types, dict) or not asset_types:
        return ["it has no [asset_types.<name>] tables"]
    problems = [f"unknown top-level key '{key}'; only asset_types is read" for key in raw if key != "asset_types"]
    for asset_type, info in asset_types.items():
        where = f"asset type '{asset_type}'"
        if not isinstance(info, dict):
            problems.append(f"{where} must be a table, [asset_types.{asset_type}]")
            continue
        problems += [f"{where} has an unknown key '{key}'; known: {', '.join(ASSET_TYPE_KEYS)}"
                     for key in info if key not in ASSET_TYPE_KEYS]

        prefix = info.get("part_number_prefix")
        if prefix is not None and not _is_text(prefix):
            problems.append(f"{where}: part_number_prefix must be non-empty text, not {prefix!r}")

        ranges = info.get("sensor_normal_ranges", {})
        if not isinstance(ranges, dict):
            problems.append(f"{where}: sensor_normal_ranges must be a table of metric = [low, high]")
        else:
            problems += [f"{where}: normal range of '{metric}' must be [low, high], two numbers in order, "
                         f"not {limits!r}" for metric, limits in ranges.items() if not _is_range(limits)]

        modes = info.get("failure_modes")
        if not isinstance(modes, dict) or not modes:
            problems.append(f"{where} has no failure modes; add [asset_types.{asset_type}.failure_modes]")
        else:
            problems += [f"{where}: keywords of '{mode}' must be a list of non-empty text, not {keywords!r}"
                         for mode, keywords in modes.items()
                         if not isinstance(keywords, list) or not all(_is_text(k) for k in keywords)]
    return problems


def _is_text(value: Any) -> bool:
    return isinstance(value, str) and value.strip() != ""


def _is_range(value: Any) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value)
            and value[0] <= value[1])
