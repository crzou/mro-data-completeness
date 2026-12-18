"""The tool knows nothing about ski resorts outside failure_modes.toml (docs/model.md, section 2)."""

from __future__ import annotations

import re
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent.parent / "mro_completeness"
DOMAIN_WORDS = re.compile(r"chairlift|snowcat|snow_gun|snow gun|\bski\b|powder ridge", re.IGNORECASE)


def test_no_python_file_in_the_tool_mentions_the_ski_resort_domain():
    offenders = [
        f"{path.relative_to(PACKAGE.parent)}:{number}: {line.strip()}"
        for path in sorted(PACKAGE.rglob("*.py"))
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1)
        if DOMAIN_WORDS.search(line)
    ]
    assert offenders == []
