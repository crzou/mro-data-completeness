"""The report a site maintenance lead reads: can our data support an MRO agent, and what to fix first.

One static HTML file: inline CSS, no JavaScript, no external assets. Every value that comes from the
organization's data (asset references, symptom text, titles, evidence) goes through `_text`, which
escapes it, so nothing in the data can turn into markup.

Sections, in order: headline, scenario grid, cleaning plan, needs your choice, collect or wait, then
the supporting lists (unmatched values, unplaced events, not yet observable, anomalies, settings).
"""

from __future__ import annotations

import html
from collections import Counter
from datetime import datetime
from pathlib import Path

from mro_completeness.model import (
    STATUS_FIXABLE,
    STATUS_NEEDS_NEW_DATA,
    STATUS_READY,
    STATUSES,
    Assessment,
    Candidate,
    CollectItem,
    Fix,
    ScenarioKey,
    ScenarioResult,
)

# Plain-language wording for the kinds in docs/model.md, section 8. Unknown kinds fall back to the
# kind itself with underscores turned into spaces, so a new kind still renders.
WHAT_IS_WRONG = {
    "map_asset_ref": "These work orders name the asset in free text that matches no asset ID, so they "
                     "can't be tied to an asset.",
    "link_parts_issue": "A part left the store with no work order recorded, so the repair it was used "
                        "for doesn't show which parts it needed.",
    "infer_failure_mode": "These work orders have no failure mode recorded, so they can't be counted "
                          "toward any failure.",
    "fill_from_records": "A value the agent needs was left blank and can't be worked out from the other "
                         "records.",
    "check_conflicting_times": "These work orders say the repair was completed before the problem was "
                               "reported. One of the two times is probably wrong, and the record can't "
                               "show which.",
}
HOW_TO_RESOLVE = {
    "check_conflicting_times": "No value to suggest: check both the report time and the completion time, "
                               "without assuming either one is right.",
}
"""For fixes with no candidates, where the general "look it up" instruction isn't enough."""
FAILED_CHECK_LABELS = {
    "asset_linked": "asset not identified",
    "failure_mode_recorded": "failure mode missing",
    "symptom_recorded": "symptom missing",
    "sensor_window_present": "no sensor readings before the failure",
    "parts_linked": "no parts linked",
    "labor_recorded": "labor hours missing",
    "technician_recorded": "technician missing",
    "completion_recorded": "completion time missing",
    "times_consistent": "times conflict",
    "follow_up_observable": "too recent to judge",
}
"""Requirement IDs name what should be true; these say what is wrong when the check fails."""
UNMATCHED_KIND_LABELS = {
    "map_asset_ref": "Asset name that matches no asset",
    "link_parts_issue": "Parts issue with no matching work order",
    "infer_failure_mode": "Symptom text that matches no failure mode",
}
ANOMALY_LABELS = {
    "unparseable_value": "Unreadable value, treated as blank",
    "implausible_value": "Unlikely value, treated as blank",
    "future_date": "Date in the future, treated as blank",
    "completed_before_reported": "Completed before reported, both times kept",
    "duplicate_id": "Same ID used again, counted once",
    "double_entry": "Job entered twice, counted once",
    "possible_double_entry": "Job possibly entered twice, both counted",
    "missing_work_type": "No work type, not counted",
    "unknown_work_order": "Work order not found, part not linked",
    "sensor_error_value": "Sensor error code, not used",
    "stuck_sensor": "Stuck sensor, not used",
    "row_skipped": "Row missing a required value, not used",
    "malformed_row": "Extra cells in a row, not read",
    "missing_column": "Missing column, treated as blank",
    "unexpected_column": "Unknown column, not read",
    "source_missing": "Missing file, nothing read",
    "not_utf8": "Not UTF-8, read as Windows text",
    "time_zone_converted": "Time zone, converted to UTC",
}
"""What is wrong, then what was done about it. The section intro promises the second part."""
STATUS_CSS_CLASS = {
    STATUS_READY: "ready",
    STATUS_FIXABLE: "fixable",
    STATUS_NEEDS_NEW_DATA: "needs-data",
}
STATUS_LABEL = {
    STATUS_READY: "Ready",
    STATUS_FIXABLE: "Fixable",
    STATUS_NEEDS_NEW_DATA: "Needs data",
}
"""Short names shown to the reader; the JSON output keeps the full status names."""
STATUS_MEANING = {
    STATUS_READY: "enough usable examples now",
    STATUS_FIXABLE: "would be ready if the suggested cleaning fixes are accepted",
    STATUS_NEEDS_NEW_DATA: "cleaning isn't enough; more data or time is needed",
}
GRID_COLUMNS = (
    '<colgroup><col style="width:12%"><col style="width:17%"><col style="width:12%">'
    '<col style="width:10%"><col style="width:12%"><col style="width:7%"><col style="width:18%">'
    '<col style="width:12%"></colgroup>'
)
"""The same widths in every task's table, so the columns line up down the page."""
WORK_ORDER_LIST_SHOWN = 12
"""Work order lists longer than this are folded into a <details> element."""


def render_report(assessment: Assessment, source_name: str | None = None) -> str:
    """Return the whole report as one HTML document.

    `source_name` is shown in the title (e.g. the data folder's name); it is optional.
    """
    sections = [
        _headline(assessment, source_name),
        _scenario_grid(assessment),
        _cleaning_plan(assessment),
        _needs_your_choice(assessment),
        _collect_or_wait(assessment),
        _unmatched(assessment),
        _unplaced(assessment),
        _not_yet_observable(assessment),
        _anomalies(assessment),
        _settings(assessment),
    ]
    title = "MRO agent data readiness" + (f": {source_name}" if source_name else "")
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{_text(title)}</title>\n<style>{CSS}</style>\n</head>\n<body>\n<main>\n"
        + "\n".join(sections)
        + "\n</main>\n</body>\n</html>\n"
    )


def write_report(assessment: Assessment, path: Path | str, source_name: str | None = None) -> Path:
    """Render the report and write it to `path` (UTF-8), creating the folder if needed."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_report(assessment, source_name), encoding="utf-8")
    return path


# --- Sections -------------------------------------------------------------------------------


def _headline(a: Assessment, source_name: str | None) -> str:
    counts = Counter(s.status for s in a.scenarios)
    total = len(a.scenarios)
    tiles = "".join(
        f'<div class="tile {STATUS_CSS_CLASS[status]}"><div class="tile-number">{counts[status]}</div>'
        f'<div class="tile-label">{_text(STATUS_LABEL[status])}</div>'
        f'<div class="tile-meaning">{_text(STATUS_MEANING[status])}</div></div>'
        for status in STATUSES
    )
    heading = "Can this maintenance data support an MRO agent?"
    subtitle = f"Data: {_text(source_name)} · " if source_name else ""
    return (
        '<header id="headline">\n'
        f"<h1>{heading}</h1>\n"
        f'<p class="subtitle">{subtitle}records up to {_text(_when(a.data_observed_until))} · '
        f"{total} scenarios (agent task × asset type × failure mode)</p>\n"
        f'<p class="takeaway">{_text(takeaway(a))}</p>\n'
        f'<div class="tiles">{tiles}</div>\n'
        "<p class=\"note\">A scenario is <b>Ready</b> when it has at least "
        f"{_number(a.settings.get('min_usable_events'))} usable past events: complete work orders the "
        "agent can learn from and be tested on. The statuses are measured by fixed rules; the fixes "
        "below are suggestions for you to accept or reject.</p>\n"
        "</header>"
    )


def takeaway(a: Assessment) -> str:
    """The one-sentence summary at the top of the report."""
    counts = Counter(s.status for s in a.scenarios)
    total = len(a.scenarios)
    if total == 0:
        return "No scenarios could be assessed: no events could be placed by asset type and failure mode."
    needed = len({fix_id for s in a.scenarios for fix_id in s.fixes_needed})
    sentence = f"{counts[STATUS_READY]} of {total} scenarios are ready for the agent today"
    if counts[STATUS_FIXABLE]:
        sentence += (
            f"; accepting {needed} of the suggested cleaning fixes "
            f"would make {counts[STATUS_FIXABLE]} more ready"
        )
    if counts[STATUS_NEEDS_NEW_DATA]:
        sentence += (
            f"; {counts[STATUS_NEEDS_NEW_DATA]} need more data or time"
        )
    return sentence + "."


def _scenario_grid(a: Assessment) -> str:
    minimum = a.settings.get("min_usable_events")
    plan = [f for f in a.cleaning_plan if not f.ambiguous]
    steps = {fix.fix_id: (step, fix.title) for step, fix in enumerate(plan, start=1)}
    by_task: dict[str, list[ScenarioResult]] = {}
    for scenario in a.scenarios:
        by_task.setdefault(scenario.task, []).append(scenario)

    tables = []
    for task, scenarios in by_task.items():
        rows = []
        previous_type = None
        for s in sorted(scenarios, key=lambda s: (s.asset_type, s.failure_mode)):
            type_cell = _text(_words(s.asset_type)) if s.asset_type != previous_type else ""
            previous_type = s.asset_type
            rows.append(
                f'<tr class="{STATUS_CSS_CLASS.get(s.status, "")}">'
                f'<td class="asset-type">{type_cell}</td>'
                f"<td>{_text(_words(s.failure_mode))}</td>"
                f"<td>{_status_badge(s.status)}</td>"
                f'<td class="num">{s.usable_now}</td>'
                f'<td class="num">{s.usable_if_fixed}</td>'
                f'<td class="num">{s.events_total}</td>'
                f"<td>{_unmet(s)}</td>"
                f"<td>{_fixes_needed(s.fixes_needed, steps)}</td></tr>"
            )
        counts = Counter(s.status for s in scenarios)
        summary = ", ".join(f"{counts[status]} {STATUS_LABEL[status]}" for status in STATUSES)
        tables.append(
            f'<h3>Task: {_text(_words(task).capitalize())} <span class="muted">({summary})</span></h3>\n'
            f'<div class="table-scroll"><table class="grid">\n{GRID_COLUMNS}\n<thead><tr>'
            '<th>Asset type</th><th>Failure mode</th><th>Status</th>'
            f'<th class="num">Usable now<br><span class="muted">of {_number(minimum)} needed</span></th>'
            f'<th class="num">If fixes accepted<br><span class="muted">of {_number(minimum)} needed</span></th>'
            '<th class="num">Events</th><th>Why events aren\'t usable (number of events)</th>'
            '<th>Fixes that make it Ready</th></tr></thead>\n'
            f"<tbody>{''.join(rows)}</tbody>\n</table></div>"
        )
    body = "\n".join(tables) if tables else '<p class="empty">No scenarios were assessed.</p>'
    return _section(
        "scenario-grid",
        "Scenarios",
        "<p>Each row is one scenario the agent would face. <b>Usable now</b> counts past events that "
        "already meet every requirement of the task; <b>if fixes accepted</b> counts them after every "
        "single-candidate cleaning fix below is accepted (fixes that need your choice are not counted). "
        "<b>Fixes that make it Ready</b> names cleaning plan steps that together are enough; other "
        "combinations may work too. Reasons are shown only for scenarios that aren't Ready. "
        "Events too recent to judge are left out of these counts and listed under "
        "<a href=\"#not-yet-observable\">Not yet observable</a>.</p>\n" + body,
    )


def _cleaning_plan(a: Assessment) -> str:
    plan = [f for f in a.cleaning_plan if not f.ambiguous]
    if not plan:
        return _section("cleaning-plan", "Cleaning plan",
                        '<p class="empty">No cleaning fixes to suggest.</p>')
    status_of = {(s.task, s.asset_type, s.failure_mode): s.status for s in a.scenarios}
    needed = {fix_id for s in a.scenarios for fix_id in s.fixes_needed}
    ready_so_far = sum(1 for s in a.scenarios if s.status == STATUS_READY)
    shown, only_ready, helps_none = [], [], []
    for step, fix in enumerate(plan, start=1):
        ready_so_far += fix.scenarios_moved_to_ready
        not_ready = [key for key in fix.scenarios_helped if status_of.get(key) != STATUS_READY]
        item = _plan_step(a, step, fix, ready_so_far, not_ready)
        if not_ready or fix.fix_id in needed:
            shown.append(item)
        elif fix.scenarios_helped:
            only_ready.append(item)
        else:
            helps_none.append(item)

    body = (f'<ol class="plan">\n{"".join(shown)}\n</ol>' if shown else
            '<p class="empty">No cleaning fix helps a scenario that isn\'t Ready yet.</p>')
    body += _folded_steps(only_ready, "only helping scenarios already Ready")
    body += _folded_steps(helps_none, "not helping any scenario")
    return _section(
        "cleaning-plan",
        "Cleaning plan",
        "<p>Suggested fixes to the records you already have, best first. Shown in full: every fix that "
        "helps a scenario that isn't Ready yet, even if it isn't enough by itself. The rest are folded "
        "at the end and keep their step numbers. Nothing is changed until you accept a fix.</p>\n" + body,
    )


def _plan_step(a: Assessment, step: int, fix: Fix, ready_so_far: int, not_ready: list[ScenarioKey]) -> str:
    helps = "".join(f"<li>{_scenario_text(key)}{_also_needed(a, key)}</li>" for key in not_ready)
    helps_row = (f'<dt>Not-yet-Ready scenarios it helps</dt><dd><ul class="compact">{helps}</ul></dd>\n'
                 if helps else "")
    return (
        f'<li class="fix" id="plan-step-{step}" value="{step}">\n'
        f"<h3>{_text(fix.title)}</h3>\n"
        f'<p class="gain"><b>+{fix.scenarios_moved_to_ready}</b> '
        f"{_plural(fix.scenarios_moved_to_ready, 'scenario', 'scenarios')} Ready "
        f"({ready_so_far} of {len(a.scenarios)}) · <b>+{fix.events_made_usable}</b> usable "
        f"{_plural(fix.events_made_usable, 'example', 'examples')}</p>\n"
        "<dl>\n"
        f"<dt>What's wrong</dt><dd>{_text(_what_is_wrong(fix.kind))}</dd>\n"
        f"<dt>Why it matters to the agent</dt><dd>{_text(fix.why_it_matters)}</dd>\n"
        f"{helps_row}"
        f"<dt>Work orders affected</dt><dd>{_work_orders(fix.affected_work_orders)}</dd>\n"
        f"<dt>{'Suggested value' if fix.candidates else 'What to do'}</dt>"
        f"<dd>{_suggestion(fix)}</dd>\n"
        "</dl>\n</li>"
    )


def _also_needed(a: Assessment, key: ScenarioKey) -> str:
    """For a scenario cleaning can't make Ready: links to what has to be collected or waited for."""
    scenario = next((s for s in a.scenarios if (s.task, s.asset_type, s.failure_mode) == key), None)
    if scenario is None or scenario.status != STATUS_NEEDS_NEW_DATA:
        return ""
    links = [f'<a href="#collect-or-wait-{number}" title="{_text(item.title)}">item {number}</a>'
             for number, item in enumerate(a.collecting, start=1) if key in item.scenarios_blocked]
    also = f"{', '.join(links)} under Collect or wait" if links else "more data or time"
    return f' <span class="muted">(also needs {also})</span>'


def _folded_steps(items: list[str], description: str) -> str:
    if not items:
        return ""
    count = len(items)
    return (f'\n<details class="folded"><summary>{count} more {_plural(count, "fix", "fixes")}, {description}'
            f'</summary>\n<ol class="plan">\n{"".join(items)}\n</ol>\n</details>')


def _needs_your_choice(a: Assessment) -> str:
    choices = [f for f in a.cleaning_plan if f.ambiguous]
    if not choices:
        return _section("needs-your-choice", "Needs your choice",
                        '<p class="empty">No fixes with more than one possible answer.</p>')
    items = []
    for fix in choices:
        cards = "".join(_candidate_card(c) for c in fix.candidates)
        items.append(
            f'<li class="fix">\n'
            f"<h3>{_text(fix.title)}</h3>\n"
            f'<p class="gain">{_gain_range(fix.gain_range)} · {len(fix.candidates)} possible answers</p>\n'
            "<dl>\n"
            f"<dt>What's wrong</dt><dd>{_text(_what_is_wrong(fix.kind))}</dd>\n"
            f"<dt>Why it matters to the agent</dt><dd>{_text(fix.why_it_matters)}</dd>\n"
            f"<dt>Work orders affected</dt><dd>{_work_orders(fix.affected_work_orders)}</dd>\n"
            "</dl>\n"
            f'<div class="candidates">{cards}</div>\n</li>'
        )
    return _section(
        "needs-your-choice",
        "Needs your choice",
        "<p>Each of these has more than one answer that fits. <b>We don't recommend one</b>: the "
        "possible answers are listed by ID, not ranked, with the evidence for and against each. You "
        "may know which is right. These are not counted in \"if fixes accepted\" above, because the "
        "gain depends on which answer you pick.</p>\n"
        f'<ul class="plan">\n{"".join(items)}\n</ul>',
    )


def _collect_or_wait(a: Assessment) -> str:
    if not a.collecting:
        return _section("collect-or-wait", "Collect or wait",
                        '<p class="empty">Nothing to collect or wait for: cleaning is enough for every '
                        "scenario.</p>")
    items = "".join(_collect_item(number, item) for number, item in enumerate(a.collecting, start=1))
    return _section(
        "collect-or-wait",
        "Collect or wait",
        "<p>Cleaning alone can't make these scenarios Ready. Each item says what to collect or wait for, "
        "starting with those that block the most scenarios. Counts assume you accept every fix in the "
        "cleaning plan.</p>\n"
        f'<ol class="plan">\n{items}\n</ol>',
    )


def _collect_item(number: int, item: CollectItem) -> str:
    blocked = "".join(f"<li>{_scenario_text(key)}</li>" for key in item.scenarios_blocked)
    count = len(item.scenarios_blocked)
    return (
        f'<li class="fix" id="collect-or-wait-{number}">\n'
        f"<h3>{_text(item.title)}</h3>\n"
        f'<p class="gain">Blocks <b>{count}</b> {_plural(count, "scenario", "scenarios")}</p>\n'
        "<dl>\n"
        f"<dt>Why it matters to the agent</dt><dd>{_text(item.why_it_matters)}</dd>\n"
        f'<dt>Scenarios blocked</dt><dd><ul class="compact">{blocked}</ul></dd>\n'
        "</dl>\n</li>"
    )


def _unmatched(a: Assessment) -> str:
    if not a.unmatched:
        return _section("unmatched", "Values we couldn't match",
                        '<p class="empty">Every free-text value matched at least one candidate.</p>')
    rows = "".join(
        f"<tr><td>{_text(UNMATCHED_KIND_LABELS.get(kind, _words(kind)))}</td>"
        f"<td><code>{_text(raw)}</code></td><td>{_work_orders(work_orders)}</td></tr>"
        for kind, raw, work_orders in a.unmatched
    )
    return _section(
        "unmatched",
        "Values we couldn't match",
        "<p>No suggestion passed the matching rules for these, so someone who knows the site will "
        "need to look them up.</p>\n"
        "<table><thead><tr><th>What</th><th>Value as recorded</th><th>Work orders</th></tr></thead>"
        f"<tbody>{rows}</tbody></table>",
    )


def _unplaced(a: Assessment) -> str:
    if not a.unplaced_events:
        return _section("unplaced", "Events that fit no scenario",
                        '<p class="empty">Every event was placed in a scenario.</p>')
    reasons = Counter(reason for _, reason in a.unplaced_events)
    summary = "".join(f"<li>{_text(reason)}: <b>{count}</b></li>" for reason, count in reasons.most_common())
    rows = "".join(f"<tr><td><code>{_text(wo)}</code></td><td>{_text(reason)}</td></tr>"
                   for wo, reason in a.unplaced_events)
    return _section(
        "unplaced",
        "Events that fit no scenario",
        f"<p>{len(a.unplaced_events)} {_plural(len(a.unplaced_events), 'event is', 'events are')} "
        "missing the asset type or the failure mode, so they count toward no scenario. Fixes above that "
        "would place them are scored like any other.</p>\n"
        f'<ul class="compact">{summary}</ul>\n'
        f"<details><summary>Show all {len(a.unplaced_events)}</summary>"
        f"<table><thead><tr><th>Work order</th><th>Reason</th></tr></thead><tbody>{rows}</tbody></table>"
        "</details>",
    )


def _not_yet_observable(a: Assessment) -> str:
    follow_up = _number(a.settings.get("follow_up_days"))
    items = [(key, count) for key, count in a.not_yet_observable.items() if count]
    if not items:
        return _section("not-yet-observable", "Not yet observable",
                        '<p class="empty">No events are too recent to judge.</p>')
    total = sum(count for _, count in items)
    rows = "".join(f"<tr><td>{_scenario_text(key)}</td><td class=\"num\">{count}</td></tr>"
                   for key, count in sorted(items))
    return _section(
        "not-yet-observable",
        "Not yet observable",
        f'<p class="time-only"><b>Only time fixes this.</b> {total} '
        f"{_plural(total, 'repair was', 'repairs were')} finished less than {follow_up} days before "
        f"the latest record ({_text(_when(a.data_observed_until))}), so we can't yet tell whether the "
        "fix held. These are not gaps in your data: they are left out of the counts above and will "
        "count once enough time has passed.</p>\n"
        "<table><thead><tr><th>Scenario</th><th class=\"num\">Events too recent</th></tr></thead>"
        f"<tbody>{rows}</tbody></table>",
    )


def _anomalies(a: Assessment) -> str:
    if not a.anomalies:
        return _section("anomalies", "Anomalies in the records",
                        '<p class="empty">No anomalies were found while reading the records.</p>')
    kinds = Counter(anomaly.kind for anomaly in a.anomalies)
    summary = "".join(f"<li>{_text(_anomaly_label(kind))}: <b>{count}</b></li>"
                      for kind, count in kinds.most_common())
    rows = "".join(
        f"<tr><td>{_text(_words(x.source))}</td><td><code>{_text(x.record_id or '')}</code></td>"
        f"<td>{_text(_anomaly_label(x.kind))}</td><td>{_text(x.detail)}</td></tr>"
        for x in a.anomalies
    )
    return _section(
        "anomalies",
        "Anomalies in the records",
        "<p>Records that can't be fully trusted. Nothing is dropped silently: each row says what was "
        "done. Check them at the source.</p>\n"
        f'<ul class="compact">{summary}</ul>\n'
        "<table><thead><tr><th>Source</th><th>Record</th><th>What we found and did</th><th>Detail</th></tr></thead>"
        f"<tbody>{rows}</tbody></table>",
    )


def _anomaly_label(kind: str) -> str:
    return ANOMALY_LABELS.get(kind, _words(kind).capitalize())


def _settings(a: Assessment) -> str:
    descriptions = {
        "min_usable_events": "Usable events a scenario needs to count as Ready.",
        "sensor_window_hours": "Hours of sensor readings before a fault is reported that count as its "
                               "sensor window.",
        "follow_up_days": "Days after a repair during which a repeat failure means the fix didn't hold.",
    }
    rows = "".join(
        f"<tr><td><code>{_text(name)}</code></td><td class=\"num\">{_text(str(value))}</td>"
        f"<td>{_text(descriptions.get(name, ''))}</td></tr>"
        for name, value in a.settings.items()
    )
    return _section(
        "settings",
        "Settings used",
        "<table><thead><tr><th>Setting</th><th class=\"num\">Value</th><th>Meaning</th></tr></thead>"
        f"<tbody>{rows}</tbody></table>\n"
        '<p class="note"><b>The minimum of usable events is a placeholder</b>, not a researched figure. '
        "How many examples are enough should be decided with industry expertise and real-world data, "
        "and may differ by task or by how critical the asset is.</p>",
    )


# --- Pieces ---------------------------------------------------------------------------------


def _section(anchor: str, heading: str, body: str) -> str:
    return f'<section id="{anchor}">\n<h2>{_text(heading)}</h2>\n{body}\n</section>'


def _status_badge(status: str) -> str:
    return f'<span class="badge {STATUS_CSS_CLASS.get(status, "")}">{_text(STATUS_LABEL.get(status, status))}</span>'


def _unmet(scenario: ScenarioResult) -> str:
    if scenario.status == STATUS_READY:
        return ""
    failing = sorted(((count, requirement) for requirement, count in scenario.unmet.items() if count),
                     key=lambda item: (-item[0], item[1]))
    if not failing:
        return '<span class="muted">too few events</span>'
    return ", ".join(f"{_text(_failed_check(requirement))} ({count})" for count, requirement in failing)


def _failed_check(requirement: str) -> str:
    return FAILED_CHECK_LABELS.get(requirement, f"fails check: {_words(requirement)}")


def _fixes_needed(fix_ids: list[str], steps: dict[str, tuple[int, str]]) -> str:
    """Links to the cleaning plan steps; a fix that isn't in the plan is shown by its ID, unlinked."""
    links = []
    for fix_id in fix_ids:
        if fix_id in steps:
            step, title = steps[fix_id]
            links.append(f'<a href="#plan-step-{step}" title="{_text(title)}">Step {step}</a>')
        else:
            links.append(f"<code>{_text(fix_id)}</code>")
    return ", ".join(links)


def _what_is_wrong(kind: str) -> str:
    return WHAT_IS_WRONG.get(kind, _words(kind).capitalize() + ".")


def _suggestion(fix: Fix) -> str:
    if not fix.candidates:
        return _text(HOW_TO_RESOLVE.get(
            fix.kind, "No value to suggest: someone needs to look it up in other records (for example "
                      "timesheets)."))
    return "".join(_candidate_card(c) for c in fix.candidates)


def _candidate_card(candidate: Candidate) -> str:
    def evidence(items: list[str], css: str, empty: str) -> str:
        if not items:
            return f'<li class="{css} none">{empty}</li>'
        return "".join(f'<li class="{css}">{_text(item)}</li>' for item in items)

    return (
        '<div class="candidate">'
        f'<div class="candidate-value"><code>{_text(candidate.value)}</code></div>'
        '<div class="evidence-heading">For</div><ul class="evidence">'
        + evidence(candidate.evidence_for, "for", "none")
        + '</ul><div class="evidence-heading">Against</div><ul class="evidence">'
        + evidence(candidate.evidence_against, "against", "none")
        + "</ul></div>"
    )


def _gain_range(gain_range: tuple[int, int] | None) -> str:
    if gain_range is None:
        return "Gain not known"
    low, high = gain_range
    if low == high:
        return f"<b>{low}</b> {_plural(high, 'scenario', 'scenarios')} moved to Ready, whichever you pick"
    return f"<b>{low} to {high}</b> scenarios moved to Ready, depending on which you pick"


def _work_orders(work_orders: list[str]) -> str:
    if not work_orders:
        return '<span class="muted">none</span>'
    codes = ", ".join(f"<code>{_text(wo)}</code>" for wo in work_orders)
    count = len(work_orders)
    if count <= WORK_ORDER_LIST_SHOWN:
        return f"{count}: {codes}"
    return f"<details><summary>{count} work orders</summary>{codes}</details>"


def _scenario_text(key: ScenarioKey) -> str:
    task, asset_type, failure_mode = key
    return (f"{_text(_words(task).capitalize())} · {_text(_words(asset_type))} · "
            f"{_text(_words(failure_mode))}")


def _text(value: object) -> str:
    """Escape anything that came from data before it goes into the page."""
    return html.escape(str(value), quote=True)


def _words(identifier: str) -> str:
    """'seal_leak' -> 'seal leak'."""
    return identifier.replace("_", " ")


def _when(moment: datetime) -> str:
    return f"{moment.day} {moment:%b %Y}" + (f", {moment:%H:%M}" if (moment.hour, moment.minute) != (0, 0) else "")


def _number(value: object) -> str:
    return "?" if value is None else _text(value)


def _plural(count: int, one: str, many: str) -> str:
    return one if count == 1 else many


CSS = """
:root { --ready:#1d6b33; --ready-bg:#e4f4e8; --fixable:#8a5300; --fixable-bg:#fff1d6;
  --needs:#a11d1d; --needs-bg:#fbe4e2; --ink:#1c2430; --muted:#5d6878; --line:#d9dee5; }
* { box-sizing: border-box; }
body { margin:0; background:#f6f7f9; color:var(--ink);
  font:15px/1.5 -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif; }
main { max-width:1320px; margin:0 auto; padding:32px 24px 64px; }
header, section { background:#fff; border:1px solid var(--line); border-radius:10px;
  padding:24px 28px; margin-bottom:20px; }
h1 { font-size:26px; margin:0 0 4px; }
h2 { font-size:20px; margin:0 0 12px; }
h3 { font-size:16px; margin:20px 0 8px; }
section > p, header > p { max-width:900px; }
.subtitle, .muted { color:var(--muted); }
.muted { font-weight:normal; }
.takeaway { font-size:18px; margin:16px 0; }
.note { color:var(--muted); font-size:14px; }
.empty { color:var(--muted); font-style:italic; }
.tiles { display:grid; grid-template-columns:repeat(3, 1fr); gap:12px; }
.tile { border-radius:8px; padding:14px 16px; border:2px solid transparent; }
.tile-number { font-size:34px; font-weight:700; line-height:1.1; }
.tile-label { font-weight:700; }
.tile-meaning { font-size:13px; }
.tile.ready { background:var(--ready-bg); color:var(--ready); border-color:var(--ready); }
.tile.fixable { background:var(--fixable-bg); color:var(--fixable); border-color:var(--fixable); }
.tile.needs-data { background:var(--needs-bg); color:var(--needs); border-color:var(--needs); }
table { border-collapse:collapse; width:100%; font-size:14px; margin:8px 0; }
th, td { text-align:left; padding:6px 10px; border-bottom:1px solid var(--line); vertical-align:top; }
th { font-size:13px; color:var(--muted); font-weight:600; }
td.num, th.num { text-align:right; white-space:nowrap; }
.table-scroll { overflow-x:auto; }
table.grid { table-layout:fixed; min-width:860px; }
table.grid th { white-space:normal; }
td.asset-type { font-weight:600; }
.badge { display:inline-block; padding:1px 8px; border-radius:10px; font-size:13px; font-weight:600;
  white-space:nowrap; border:1px solid; }
.badge.ready { color:var(--ready); background:var(--ready-bg); }
.badge.fixable { color:var(--fixable); background:var(--fixable-bg); }
.badge.needs-data { color:var(--needs); background:var(--needs-bg); }
ol.plan, ul.plan { padding-left:22px; }
li.fix { margin-bottom:18px; padding-bottom:14px; border-bottom:1px solid var(--line); }
li.fix:last-child { border-bottom:none; }
li.fix h3 { margin-top:4px; }
.gain { margin:0 0 8px; }
dl { display:grid; grid-template-columns:200px 1fr; gap:4px 16px; margin:0; }
dt { color:var(--muted); font-size:14px; }
dd { margin:0; }
.candidates { display:grid; grid-template-columns:repeat(auto-fit, minmax(240px, 1fr)); gap:12px;
  margin-top:12px; }
.candidate { border:1px solid var(--line); border-radius:8px; padding:10px 14px; background:#fbfcfd;
  margin:4px 0; }
.candidate-value { font-size:16px; font-weight:700; margin-bottom:4px; }
.evidence-heading { font-size:12px; text-transform:uppercase; letter-spacing:.04em;
  color:var(--muted); margin-top:6px; }
ul.evidence { list-style:none; padding:0; margin:2px 0; }
ul.evidence li::before { display:inline-block; width:18px; font-weight:700; }
ul.evidence li.for::before { content:"+"; color:var(--ready); }
ul.evidence li.against::before { content:"\\2212"; color:var(--needs); }
ul.evidence li.none { color:var(--muted); font-style:italic; }
ul.evidence li.none::before { content:""; }
.candidate-value code { font-size:15px; }
ul.compact { margin:4px 0; padding-left:20px; }
.time-only { background:#eef3fb; border-left:4px solid #4a6fa5; padding:10px 14px; }
code { font-family:Consolas, "SF Mono", Menlo, monospace; font-size:13px; background:#f0f2f5;
  padding:0 4px; border-radius:3px; }
#anomalies td code, #unplaced td code { white-space:nowrap; }
details.folded { margin-top:12px; padding:10px 14px; border:1px solid var(--line); border-radius:8px; }
details summary { cursor:pointer; color:#2f5d9e; }
@media print { body { background:#fff; } main { padding:0; } header, section { padding:16px; }
  table.grid { min-width:0; font-size:12px; } table.grid th { font-size:11px; }
  table.grid th, table.grid td { padding:4px 6px; } table.grid .badge { font-size:11px; padding:1px 6px; } header, section { break-inside:avoid-page; } }
"""
