"""Command line: python -m mro_completeness <data_folder> [--out FILE] [--json FILE] [--failure-modes FILE]."""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

from mro_completeness.assess import assess
from mro_completeness.connectors import load_dataset
from mro_completeness.domain import load_domain
from mro_completeness.model import STATUSES, Assessment
from mro_completeness.report import STATUS_LABEL, write_report
from mro_completeness.requirements import load_tasks


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m mro_completeness",
        description="Assess how complete an organization's maintenance data is for an MRO agent, "
                    "and write the report as one HTML file.",
    )
    parser.add_argument("data_folder", type=Path, help="folder with the organization's CSV sources")
    parser.add_argument("--out", type=Path, default=Path("out/report.html"),
                        help="where to write the HTML report (default: out/report.html)")
    parser.add_argument("--json", type=Path, default=None, dest="json_path",
                        help="also write the assessment as JSON to this file")
    parser.add_argument("--tasks", type=Path, default=None,
                        help="agent tasks file to use instead of the built-in tasks.toml")
    parser.add_argument("--failure-modes", type=Path, default=None,
                        help="the organization's asset types and failure modes file to use instead of the "
                             "built-in failure_modes.toml")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    # Everything the user supplies is checked here, so an error inside assess() is still seen as a bug.
    try:
        check_tasks_file(args.tasks)
        load_domain(args.failure_modes)
        dataset = load_dataset(args.data_folder)
    except (FileNotFoundError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    assessment = assess(dataset, args.tasks, args.failure_modes)
    report_path = write_report(assessment, args.out, source_name=args.data_folder.resolve().name)
    print(summary(assessment))
    print(f"Report: {report_path}")
    if args.json_path is not None:
        args.json_path.parent.mkdir(parents=True, exist_ok=True)
        args.json_path.write_text(assessment.to_json(), encoding="utf-8")
        print(f"JSON:   {args.json_path}")
    return 0


def check_tasks_file(path: Path | None) -> None:
    """Raise FileNotFoundError or ValueError, naming the file, if it can't be used."""
    if path is None:
        return
    if not path.is_file():
        raise FileNotFoundError(f"No tasks file at {path}")
    try:
        load_tasks(path)
    except KeyError as error:
        raise ValueError(f"{path} is not a valid tasks file: {error} is missing") from error
    except (ValueError, TypeError, AttributeError) as error:
        raise ValueError(f"{path} is not a valid tasks file: {error}") from error


def summary(assessment: Assessment) -> str:
    """A few lines for the terminal: status counts and the size of each list in the report."""
    counts = Counter(s.status for s in assessment.scenarios)
    plan = [f for f in assessment.cleaning_plan if not f.ambiguous]
    choices = len(assessment.cleaning_plan) - len(plan)
    status_line = ", ".join(f"{counts[status]} {STATUS_LABEL[status]}" for status in STATUSES)
    return "\n".join([
        f"Scenarios: {len(assessment.scenarios)} ({status_line})",
        f"Data observed until: {assessment.data_observed_until.isoformat(sep=' ')}",
        f"Cleaning plan: {len(plan)} fixes, {choices} needing your choice",
        f"Collect or wait: {len(assessment.collecting)} items",
        f"Anomalies: {len(assessment.anomalies)}",
    ])
