"""python -m generator --out data/powder_ridge [--seed N]"""

from __future__ import annotations

import argparse
from pathlib import Path

from generator.powder_ridge import generate


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="python -m generator",
        description="Write synthetic Powder Ridge maintenance data with planted gaps.",
    )
    parser.add_argument("--out", type=Path, required=True, help="folder to write the CSVs into")
    parser.add_argument("--seed", type=int, default=None,
                        help="reproduce a dataset; without it a seed is drawn and recorded in _planted.json")
    args = parser.parse_args()

    planted = generate(args.out, seed=args.seed)
    counts = planted["counts"]
    print(f"Wrote {args.out} (seed {planted['seed']})")
    for name, count in counts.items():
        print(f"  {name}: {count}")


if __name__ == "__main__":
    main()
