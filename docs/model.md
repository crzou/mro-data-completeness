# Model: the shared contract

The single source of truth for every part of the code. If the code and this document disagree, this
document wins until it is changed here first. Sessions that find a problem with it report it instead of
working around it.

## 1. Words

| Word | Meaning |
| --- | --- |
| **Source** | One system an organization keeps data in: asset registry, work orders, parts issues, sensor readings. |
| **Connector** | Code that reads one source and returns canonical records (section 4). One connector per source. |
| **Event** | One corrective work order (a failure and its repair) together with everything linked to it. The unit we count. |
| **Agent task** | Something the MRO agent must do: `diagnose`, `plan_repair`, `check_fix_held`. Defined as data (section 6). |
| **Scenario** | agent task x asset type x failure mode, e.g. `diagnose x chairlift x brake_fault`. |
| **Usable event** | An event that meets every requirement of a task, so it can serve as a ground-truth example for that task in its scenario. |
| **Status** | Per scenario: **Ready**, **Fixable** or **Needs new data** (section 7). A measured result of fixed rules. |
| **Fix** | A suggested change that would make events usable (section 8). Always a suggestion; the user decides. |

## 2. The domain: Powder Ridge ski resort (synthetic)

40 assets, about 200 work orders over three seasons (2023-11-01 to 2026-10-31).

| Asset type | IDs | Failure modes |
| --- | --- | --- |
| `chairlift` | `CL-01` .. `CL-06` | `brake_fault`, `gearbox_wear`, `bullwheel_bearing`, `drive_motor_fault`, `haul_rope_wear` |
| `snowcat` | `SC-01` .. `SC-08` | `hydraulic_leak`, `engine_overheat`, `track_damage` |
| `snow_gun` | `SG-01` .. `SG-26` | `nozzle_clog`, `valve_freeze`, `hose_burst` |

11 asset-type x failure-mode cells, so 33 scenarios. The domain lives only in the generator and in
`failure_modes.toml`; nothing else in the code knows it is a ski resort.

## 3. Raw sources (what the generator writes, what connectors read)

One folder per organization, e.g. `data/powder_ridge/`. CSV, UTF-8, header row, ISO 8601 timestamps.
An empty cell means missing.

**`assets.csv`**: `asset_id, asset_name, asset_type, location, installed_on`

**`work_orders.csv`**: `work_order_id, asset_ref, work_type, reported_at, completed_at, symptom_text,
failure_mode, technician, labor_hours`
- `asset_ref` is whatever the person typed: usually an asset ID, sometimes free text ("Lift 3", "chair 3").
- `work_type` is `corrective` or `preventive`. Only corrective work orders become events.

**`parts_issues.csv`**: `issue_id, work_order_id, part_number, part_description, quantity, issued_at`
- `work_order_id` may be empty: the part left the store but nobody recorded why.

**`sensor_readings.csv`**: `asset_id, measured_at, metric, value`

## 4. Canonical records (Python, `mro_completeness/model.py`)

Frozen dataclasses. `None` means missing. Connectors never guess: a value that does not parse is
`None`, and the problem is recorded as an anomaly (below).

```python
Asset(asset_id: str, asset_name: str | None, asset_type: str | None, location: str | None,
      installed_on: date | None)

WorkOrder(work_order_id: str, asset_ref: str | None, work_type: str | None,
          reported_at: datetime | None, completed_at: datetime | None, symptom_text: str | None,
          failure_mode: str | None, technician: str | None, labor_hours: float | None)

PartsIssue(issue_id: str, work_order_id: str | None, part_number: str | None,
           part_description: str | None, quantity: int | None, issued_at: datetime | None)

SensorReading(asset_id: str, measured_at: datetime, metric: str, value: float)

Anomaly(source: str, record_id: str | None, kind: str, detail: str)
```

**Connector interface** (`mro_completeness/connectors/base.py`):

```python
class Connector(Protocol):
    source_name: str                      # "work_orders"
    def load(self, folder: Path, read_at: datetime | None = None) -> LoadResult: ...
    # read_at: when the data was read (default: now); anything dated later is a typing error

LoadResult(records: list[...], anomalies: list[Anomaly])
```

`Dataset` bundles the four record lists, all anomalies, and `data_observed_until: datetime`, the latest
timestamp seen in any source.

Reading the same kind of data from another system means writing one connector and using it in
`load_dataset`, which names its four connectors by hand. A new kind of data (say, inspections) also needs
a record type and a field on `Dataset`, and changes to linking, requirements and fixes.

**Anomalies are evidence.** Rows that cannot be trusted (unparseable dates, `completed_at` before
`reported_at`, duplicate IDs) are kept where possible, counted, and shown in the report. Nothing is
silently dropped.

| Also recorded as an anomaly | What happens to the value |
| --- | --- |
| A date more than a day after `read_at` (the slack covers time zones) | `None` |
| Labor hours of 0 or less, or over 200 | `None` |
| A blank `work_type` | Kept, but the work order can't be counted as an event |
| A parts issue for a work order that doesn't exist | Kept as written; it links to nothing |
| `double_entry`: two IDs, every other field matches, and asset, work type, symptom and report time are filled in | Both kept; counted as one event, from the first row |
| `possible_double_entry`: two IDs, same asset text, work type and symptom, reported within 2 hours and before the first was finished | Both kept and both counted; a person should check |
| Sensor error codes (-999 and similar), or 14 or more identical readings in a row | Those readings are not used |
| A file that isn't UTF-8, or timestamps with a time zone | Read as Windows text; converted to UTC |

A part booked to the second ID of a `double_entry` is not moved to the first, because linking is exact, so
the first job can look as if it used no part.

The limits (200 hours, 2 hours, 14 readings) are judgment calls, not researched figures.

## 5. Building events (`mro_completeness/linking.py`)

For each corrective work order:

| Event field | How it is linked | If it can't be |
| --- | --- | --- |
| `asset` | `asset_ref` exactly equals an `asset_id` | `None`; the raw `asset_ref` is kept for fix suggestions |
| `parts` | parts issues whose `work_order_id` equals this work order's ID | empty list |
| `sensor_window` | readings for the asset in the `sensor_window_hours` before `reported_at` | empty list |
| `later_failures` | corrective work orders on the same asset, same failure mode, within `follow_up_days` after `completed_at` | empty list |

Each job counts once. A repeated work order ID uses its first row. The second work order of a `double_entry`
(section 4) gets no event and is never offered for an unlinked part. Both work orders of a
`possible_double_entry` get an event and can be offered, because they may be separate failures.

Linking is exact. Fuzzy matching only ever produces **fix suggestions**, never links.

**Placing an event in a scenario** needs `asset.asset_type` and `failure_mode`. An event missing either
is **unplaced**: it counts toward no scenario, is listed in the report, and fixes that would place it
are scored like any other.

## 6. Agent tasks (data: `mro_completeness/tasks.toml`)

Each task is a list of requirement IDs. Each requirement is a small named check in
`mro_completeness/requirements.py` with a plain-language "why the agent needs this" sentence. Adding a
task means editing the TOML; adding a new kind of check means one function.

| Task | Requirements | Why |
| --- | --- | --- |
| `diagnose` | `asset_linked`, `failure_mode_recorded`, `symptom_recorded`, `times_consistent`, `sensor_window_present` | To learn and be tested on going from symptom and readings to a cause, the agent needs all three for the same failure on a known asset. |
| `plan_repair` | `asset_linked`, `failure_mode_recorded`, `parts_linked`, `labor_recorded`, `technician_recorded` | To recommend parts and effort, the agent needs to see what a real repair of that failure used. |
| `check_fix_held` | `asset_linked`, `failure_mode_recorded`, `completion_recorded`, `times_consistent`, `follow_up_observable` | To judge whether a repair worked, the agent needs the asset's history after the repair. |

Settings in the same file: `sensor_window_hours = 72`, `follow_up_days = 90`, `min_usable_events = 5`
(a placeholder; see README Limitations).

`times_consistent` fails when `completed_at` is before `reported_at`. One of the two is probably wrong and
the record can't show which, so neither is trusted: the sensor window depends on the report time and the
follow-up window on the completion time. The suggested fix is to check both.

`follow_up_observable` fails when `completed_at + follow_up_days` is after `data_observed_until`. Those
events are **not yet observable**: excluded from that task's counts and shown separately, because no
cleaning or collecting can fix them, only time.

## 7. Scenario status (`mro_completeness/scoring.py`)

For each scenario: `usable` = number of usable events.

| Status | Rule |
| --- | --- |
| **Ready** | `usable >= min_usable_events` |
| **Fixable** | not Ready, but would be Ready if every *cleaning* fix (section 8) were accepted |
| **Needs new data** | neither; includes scenarios with no events at all |

The report shows "usable now" and "usable if suggested fixes are accepted" side by side.

## 8. Fixes (`mro_completeness/fixes.py`)

Fixes are grouped so one fix is one decision for the user, e.g. "map asset name 'Lift 3' to `CL-03`"
covers every work order with that text.

| Kind | Category | What we suggest | Evidence shown |
| --- | --- | --- | --- |
| `map_asset_ref` | cleaning | an `asset_id` for a free-text `asset_ref` | the normalized text match, plus parts issued for that asset on the same day if any |
| `link_parts_issue` | cleaning | a `work_order_id` for an unlinked parts issue | same asset family part, issued within 24 h of the work order |
| `infer_failure_mode` | cleaning | a `failure_mode` from `symptom_text` | the keyword rule that matched (from `failure_modes.toml`) |
| `fill_from_records` | cleaning | no value; someone must look up the missing labor hours, technician, completion time or symptom text (e.g. timesheets) | which events are missing it |
| `check_conflicting_times` | cleaning | no value; someone must check both `reported_at` and `completed_at`, without assuming which is wrong | which events were completed before being reported |
| `collect_source` | collecting | start collecting a missing source for an asset type (e.g. snowcat sensors) | scenarios blocked |
| `collect_examples` | collecting | more examples of a failure mode that has too few usable events for a task, or waiting when open follow-up windows alone would be enough | per blocked task: usable events if fixes are accepted vs `min_usable_events`, what the other events fail, and how many are not yet observable |

**Candidates.** A candidate is one possible value for the thing that is missing or unlinked that passes
the fix's matching rule: an asset for a free-text `asset_ref`, a work order for an unlinked parts issue,
a failure mode for a work order with none. Each candidate is checked against a fixed list of evidence
checks, and the report shows which pass ("for") and which fail ("against"), e.g.:

| Evidence check | Applies to |
| --- | --- |
| Normalized text match (name or number) | `map_asset_ref` |
| A part for this asset was issued within 24 h | `map_asset_ref`, `link_parts_issue` |
| Sensor readings for this asset look abnormal near `reported_at` | `map_asset_ref` |
| Symptom keywords fit this asset type's failure modes | `map_asset_ref`, `infer_failure_mode` |
| Part number belongs to this asset type | `link_parts_issue` |

- **One candidate:** a normal suggestion.
- **Several candidates:** an **ambiguous** fix. All candidates are shown with their evidence for and
  against, in a fixed order (asset ID or work order ID), never ranked as a recommendation. The user picks.
  Ambiguous fixes are not counted in "usable if suggested fixes are accepted", because we can't know
  which candidate the user will pick. Their gain is shown as a range across candidates.
- **No candidates:** listed as unmatched, with the raw value, so someone can look it up.

**Ranking (cleaning fixes):** greedy, by marginal gain. Repeatedly pick the fix that moves the most
scenarios to Ready (ties: most events made usable), apply it to a copy of the data, recompute, repeat.
The result is an ordered plan, and it accounts for fixes that only pay off together. The greedy plan
uses single-candidate fixes only; ambiguous fixes follow it in a "needs your choice" list, ranked by the
top of their gain range.
**Collecting items** are a separate list, ranked by number of scenarios they block.

## 9. Assessment output (what the report and tests consume)

`assess(dataset, tasks_file=None, failure_modes_file=None) -> Assessment` (`mro_completeness/assess.py`; the
defaults are the packaged `tasks.toml` and `failure_modes.toml`), a plain dataclass tree that can also be written as JSON:

```
Assessment
  data_observed_until, settings (window, follow-up, min_usable_events)
  scenarios: [ScenarioResult(task, asset_type, failure_mode, status, usable_now,
               usable_if_fixed, events_total, unmet: {requirement_id: count},
               fixes_needed: [fix_id])]          # Fixable only: cleaning fixes that together are enough
  unplaced_events: [work_order_id, reason]
  not_yet_observable: count per scenario
  cleaning_plan: [Fix(fix_id, kind, title, why_it_matters, affected_work_orders,
                  candidates: [Candidate(value, evidence_for: [str], evidence_against: [str])],
                  ambiguous: bool, scenarios_moved_to_ready, events_made_usable,
                  gain_range: (min, max) | None,      # gain_range only for ambiguous fixes
                  scenarios_helped: [scenario])]      # closes a gap there, even if the event still needs
                                                      # something else; empty for ambiguous fixes
  unmatched: [(kind, raw_value, affected_work_orders)]
  collecting: [CollectItem(kind, title, why_it_matters, scenarios_blocked)]
  anomalies: [Anomaly]
```

## 10. Package layout

```
mro_completeness/        the tool (no knowledge of ski resorts outside failure_modes.toml)
  model.py  connectors/  linking.py  requirements.py  tasks.toml  failure_modes.toml
  domain.py (loads failure_modes.toml)  scoring.py  fixes.py  assess.py (the whole pipeline)
  report/  cli.py  __main__.py
generator/               the synthetic Powder Ridge data, separate from the tool
tests/
data/powder_ridge/       generated, committed so the demo needs no generation step
```

Commands (to be confirmed by the sessions):
- `python -m generator --out data/powder_ridge`
- `python -m mro_completeness data/powder_ridge --out out/report.html`

## 11. Planted gaps (generator) and how tests use them

The generator also writes `data/powder_ridge/_planted.json`, a record of every gap it planted. The tool
never reads it; only tests do, to check each planted gap is found and counted correctly.

| Planted gap | Roughly |
| --- | --- |
| Free-text `asset_ref` | 30% of work orders, a few recurring variants per asset |
| Missing `failure_mode`, symptom text has a matching keyword | 20% |
| Parts issue with empty `work_order_id` | 12% |
| Missing `labor_hours` or `technician` | 8%, most of it from two technicians |
| No sensor data for snowcats at all | missing source |
| Rare failure modes (e.g. `haul_rope_wear`, `track_damage`) | 1 to 3 events each |
| Anomalies: `completed_at` before `reported_at` (either one may be the wrong one), a duplicate ID, unparseable values | a handful |
| A future date, implausible labor hours, blank work types, a double entry, a possible double entry, parts booked to unknown work orders | 1 or 2 each |
| A sensor writing an error code, a sensor stuck on one value | one each, 3 and 10 days |

The generator takes an optional `--seed`. Without one it is random, and the tests must pass for any
seed, so nothing depends on a lucky draw.
