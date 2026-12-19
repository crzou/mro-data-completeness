"""The HTML report shows every section a site lead needs, and never lets data become markup."""

from __future__ import annotations

import dataclasses
import re
from html.parser import HTMLParser

from mro_completeness import model
from mro_completeness.model import ScenarioResult
from mro_completeness.report import render_report, write_report
from mro_completeness.report.html_report import ANOMALY_LABELS
from sample_assessment import HOSTILE_SYMPTOM, assessment_with_nothing_to_collect, sample_assessment

SECTION_IDS = [
    "headline", "scenario-grid", "cleaning-plan", "needs-your-choice", "collect-or-wait",
    "unmatched", "unplaced", "not-yet-observable", "anomalies", "settings",
]


def section(page: str, section_id: str) -> str:
    """The HTML of one section, from its opening tag to the next section or the end of <main>."""
    match = re.search(rf'id="{section_id}">(.*?)(?=<section id=|</main>)', page, re.DOTALL)
    assert match, f"no section {section_id}"
    return match.group(1)


class TagCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tags: list[str] = []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        self.tags.append(tag)


def test_the_report_has_every_section_in_the_order_the_site_lead_reads_them():
    page = render_report(sample_assessment())
    positions = [page.index(f'id="{section_id}"') for section_id in SECTION_IDS]
    assert positions == sorted(positions)


def test_the_headline_counts_scenarios_by_status_and_names_the_last_date_in_the_data():
    headline = section(render_report(sample_assessment()), "headline")
    statuses = [s.status for s in sample_assessment().scenarios]
    for status, label in (("Ready", "Ready"), ("Fixable", "Fixable"), ("Needs new data", "Needs data")):
        assert f'<div class="tile-number">{statuses.count(status)}</div><div class="tile-label">{label}<' in headline
    assert "31 Oct 2026, 16:45" in headline
    assert f"of {len(statuses)} scenarios are ready for the agent today" in headline


def test_the_takeaway_counts_only_the_fixes_needed_not_the_whole_plan():
    headline = section(render_report(sample_assessment()), "headline")
    fixable = sum(1 for s in sample_assessment().scenarios if s.status == "Fixable")
    assert f"accepting 2 of the suggested cleaning fixes would make {fixable} more ready" in headline


def test_every_scenario_status_is_written_as_a_word_not_shown_by_colour_alone():
    grid = section(render_report(sample_assessment()), "scenario-grid")
    badges = re.findall(r'<span class="badge [a-z-]+">([^<]+)</span>', grid)
    assert len(badges) == len(sample_assessment().scenarios)
    assert set(badges) == {"Ready", "Fixable", "Needs data"}


def test_the_scenario_grid_has_one_table_per_task_with_usable_now_and_if_fixed_against_the_minimum():
    grid = section(render_report(sample_assessment()), "scenario-grid")
    assert grid.count('<table class="grid">') == 3
    assert grid.count("of 5 needed") == 6
    assert "Plan repair" in grid and "Check fix held" in grid


def test_each_fixable_scenario_links_to_the_cleaning_plan_steps_that_make_it_ready():
    page = render_report(sample_assessment())
    grid = section(page, "scenario-grid")
    plan = section(page, "cleaning-plan")
    fixable = [s for s in sample_assessment().scenarios if s.status == "Fixable"]
    assert re.findall(r'href="#(plan-step-\d+)"', grid) == ["plan-step-1", "plan-step-5"] * len(fixable)
    for step, title in ((1, "Treat asset name &#x27;Lift 3&#x27;"), (5, "Check both the report time")):
        assert re.search(rf'title="{title}[^"]*">Step {step}</a>', grid)
        assert re.search(rf'id="plan-step-{step}" value="{step}">\s*<h3>{title}', plan)


def test_failed_checks_say_what_is_wrong_not_what_should_be_true():
    scenario = ScenarioResult("diagnose", "pump", "seal_leak", "Needs new data", 1, 1, 6,
                              {"times_consistent": 3, "sensor_window_present": 2, "a_new_check": 1})
    grid = section(render_report(dataclasses.replace(sample_assessment(), scenarios=[scenario])),
                   "scenario-grid")
    assert ("times conflict (3), no sensor readings before the failure (2), "
            "fails check: a new check (1)") in grid
    assert "times consistent" not in grid


def test_reasons_are_left_out_for_ready_scenarios_to_keep_the_table_short():
    grid = section(render_report(sample_assessment()), "scenario-grid")
    ready_rows = re.findall(r'<tr class="ready">.*?</tr>', grid)
    assert ready_rows and all("<td></td><td></td></tr>" in row for row in ready_rows)


def test_every_task_table_has_the_same_column_widths():
    grid = section(render_report(sample_assessment()), "scenario-grid")
    widths = [re.findall(r"width:(\d+)%", group) for group in re.findall(r"<colgroup>.*?</colgroup>", grid)]
    assert len(widths) == 3 and widths[0] == widths[1] == widths[2]
    assert sum(map(int, widths[0])) == 100


def test_a_fixable_scenario_where_no_event_fails_a_check_says_it_has_too_few_events():
    rows = re.findall(r"<tr class=.*?</tr>", section(render_report(sample_assessment()), "scenario-grid"))
    row = next(r for r in rows if "gearbox wear" in r)  # the diagnose table comes first
    assert "Fixable" in row
    assert "too few events" in row


def test_conflicting_times_ask_for_both_to_be_checked_without_saying_which_is_wrong():
    plan = section(render_report(sample_assessment()), "cleaning-plan")
    assert "completed before the problem was reported" in plan
    assert "check both the report time and the completion time, without assuming either one is right" in plan


def test_fixes_that_help_no_scenario_still_short_of_ready_are_folded_but_keep_their_step_number():
    plan = section(render_report(sample_assessment()), "cleaning-plan")
    shown, only_ready, helps_none = plan.split('<details class="folded">')
    assert re.findall(r'value="(\d+)"', shown) == ["1", "2", "3", "5"]
    assert re.findall(r'value="(\d+)"', only_ready) == ["4"]
    assert "1 more fix, only helping scenarios already Ready" in only_ready
    assert re.findall(r'value="(\d+)"', helps_none) == ["6"]
    assert "1 more fix, not helping any scenario" in helps_none


def test_a_shown_fix_names_the_scenarios_it_helps_and_what_else_they_need():
    plan = section(render_report(sample_assessment()), "cleaning-plan")
    assert ("Diagnose · snowcat · hydraulic leak <span class=\"muted\">(also needs "
            "<a href=\"#collect-or-wait-1\" title=\"Start collecting sensor readings for snowcats\">"
            "item 1</a> under Collect or wait)") in plan
    assert "<li>Diagnose · chairlift · gearbox wear</li>" in plan  # Fixable: cleaning is enough
    assert "<li>Diagnose · chairlift · brake fault" not in plan  # already Ready, so not listed


def test_the_cleaning_plan_keeps_the_given_order_and_leaves_out_fixes_that_need_a_choice():
    plan = section(render_report(sample_assessment()), "cleaning-plan")
    titles = ["Treat asset name &#x27;Lift 3&#x27; as CL-03", "Link parts issue PI-0311",
              "Record failure mode &#x27;nozzle_clog&#x27;", "Look up labor hours"]
    shown_titles = titles[:3]
    assert [plan.index(t) for t in shown_titles] == sorted(plan.index(t) for t in shown_titles)
    assert titles[3] in plan
    assert "Treat asset name &#x27;1&#x27;" not in plan
    assert "Description doesn&#x27;t mention the failure mode" in plan  # evidence against
    ready_now = sum(1 for s in sample_assessment().scenarios if s.status == "Ready")
    assert f"<b>+4</b> scenarios Ready ({ready_now + 4} of 33) · <b>+14</b> usable examples" in plan
    assert f"<b>+1</b> scenario Ready ({ready_now + 4 + 2 + 1} of 33) · <b>+1</b> usable example<" in plan
    assert "someone needs to look it up" in plan  # fill_from_records has no candidate


def test_a_fix_with_several_candidates_shows_each_with_evidence_and_a_gain_range_and_recommends_none():
    choice = section(render_report(sample_assessment()), "needs-your-choice")
    assert choice.count('class="candidate"') == 3
    assert [choice.index(v) for v in ("CL-01", "SC-01", "SG-01")] == sorted(
        choice.index(v) for v in ("CL-01", "SC-01", "SG-01"))
    assert "0 to 2</b> scenarios moved to Ready" in choice
    assert "We don't recommend one" in choice
    assert "listed by ID, not ranked" in choice


def test_collect_or_wait_lists_each_item_with_the_scenarios_it_blocks():
    collecting = section(render_report(sample_assessment()), "collect-or-wait")
    assert "Start collecting sensor readings for snowcats" in collecting
    assert "Blocks <b>3</b> scenarios" in collecting
    assert "Diagnose · snowcat · hydraulic leak" in collecting


def test_a_waiting_item_is_never_described_as_data_to_collect():
    page = render_report(sample_assessment())
    collecting = section(page, "collect-or-wait")
    waiting = collecting.split('<li class="fix"')[-1]
    assert "Wait for recent brake fault repairs" in waiting
    assert "collect" not in waiting.lower().replace("collect-or-wait", "")
    assert "what to collect or wait for" in collecting
    assert collecting.count("Counts assume you accept every fix in the cleaning plan.") == 1
    headline = section(page, "headline")
    assert "need more data or time." in headline
    assert "more data or time is needed" in headline
    for untrue in ("never recorded", "new data"):
        assert untrue not in page


def test_an_empty_collecting_list_says_there_is_nothing_to_collect():
    collecting = section(render_report(assessment_with_nothing_to_collect()), "collect-or-wait")
    assert "Nothing to collect or wait for" in collecting
    assert "<ol" not in collecting


def test_too_recent_events_are_shown_apart_from_gaps_as_something_only_time_fixes():
    page = render_report(sample_assessment())
    recent = section(page, "not-yet-observable")
    assert "Only time fixes this." in recent
    assert "4 repairs were finished less than 90 days" in recent
    assert "Only time fixes this" not in section(page, "cleaning-plan")


def test_unmatched_values_unplaced_events_and_anomalies_are_all_listed():
    page = render_report(sample_assessment())
    assert "see notes" in section(page, "unmatched")
    assert "WO-0222" in section(page, "unplaced")
    anomalies = section(page, "anomalies")
    assert "WO-0133" in anomalies and "Same ID used again, counted once: <b>1</b>" in anomalies


def test_every_anomaly_kind_says_what_was_done_about_it():
    kinds = {value for name, value in vars(model).items() if name.startswith("ANOMALY_")}
    assert kinds == set(ANOMALY_LABELS)
    assert all(", " in label for label in ANOMALY_LABELS.values())
    anomalies = section(render_report(sample_assessment()), "anomalies")
    assert "Nothing is dropped silently: each row says what was done." in anomalies
    assert "kept and counted" not in anomalies


def test_the_settings_say_the_minimum_of_usable_events_is_a_placeholder():
    settings = section(render_report(sample_assessment()), "settings")
    assert "min_usable_events" in settings
    assert "placeholder" in settings


def test_html_in_the_data_is_shown_as_text_and_never_becomes_a_tag():
    page = render_report(sample_assessment())
    assert "<script" not in page
    assert "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;" in page
    collector = TagCollector()
    collector.feed(page)
    assert "script" not in collector.tags


def test_the_page_is_self_contained_with_no_scripts_or_outside_assets():
    page = render_report(sample_assessment())
    assert not re.search(r'(src|href)="(https?:)?//', page)
    assert "<link" not in page
    assert HOSTILE_SYMPTOM not in page


def test_write_report_creates_the_folder_and_writes_utf8(tmp_path):
    target = write_report(sample_assessment(), tmp_path / "nested" / "report.html", source_name="Sité")
    text = target.read_text(encoding="utf-8")
    assert text.startswith("<!DOCTYPE html>")
    assert "Sité" in text
