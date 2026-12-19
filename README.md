# MRO data completeness

Before an autonomous maintenance agent can be trusted, someone has to know whether the records behind it are
good enough. This tool reads an organization's maintenance data and answers three questions for a **site lead**:

1. Which situations does the data support today?
2. Which gaps can be closed by cleaning up existing records, and in what order?
3. What has to be collected, or waited for, because cleaning can't supply it?

The demo data is a made-up ski resort, Powder Ridge. Of its 33 scenarios, **11 are Ready, 12 are Fixable and
10 need more data**. The top suggested fix, recognizing "Base Camp Quad" as chairlift `CL-01` on two work
orders, would make 4 more scenarios Ready.

## How to run

You need Python 3.12. The tool has no other dependencies.

```
python3.12 -m mro_completeness data/powder_ridge --out out/report.html
```

On Windows, use `py -3.12` instead of `python3.12`. Then open `out/report.html` in a browser. The terminal
shows a short summary that starts with:

```
Scenarios: 33 (11 Ready, 12 Fixable, 10 Needs data)
```

| Option | What it does |
| --- | --- |
| `--json out/assessment.json` | Also writes the full result as JSON |
| `--failure-modes file.toml` | Uses another organization's asset types and failure modes |
| `--tasks file.toml` | Uses different agent tasks, requirements or settings |

To run the tests on macOS or Linux:

```
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m pytest
```

On Windows, create the environment with `py -3.12 -m venv .venv` and activate it with
`.\.venv\Scripts\Activate.ps1`.

The demo data is already in the repo. `python3.12 -m generator --out out/another` makes a new random set.

## What "complete" means here

Data is complete **for a particular situation**, not in general. A single percentage would hide which
situations are missing, so the unit is a **scenario**: agent task x asset type x failure mode.

| Agent task | What a past repair must show to be a usable example |
| --- | --- |
| Diagnose | The asset, the failure mode, the symptom, believable times and sensor readings from before the failure |
| Plan a repair | The asset, the failure mode, the parts used, the labor hours and the technician |
| Check a fix held | The asset, the failure mode, the completion time and 90 days of history afterwards |

Each scenario gets one of three statuses, from fixed rules:

- **Ready:** at least 5 usable examples today.
- **Fixable:** it would reach 5 if the suggested cleaning fixes were accepted.
- **Needs data:** cleaning isn't enough. The report says what to collect, or that waiting will do.

**Example.** Planning a chairlift bullwheel bearing repair is Fixable. Five such repairs are on record, but one
has no parts linked, so only 4 are usable. A sixth work order says the asset is "chair 5", which matches no
asset ID. Accepting that "chair 5" is `CL-05` makes it the fifth usable example.

## How gaps are prioritized

Fixes are ranked by how many scenarios they make Ready, then by how many examples they make usable. The best
fix is applied, the rest are scored again, and so on, so each step shows what it adds to the ones before it.

A fix is always a suggestion. It shows the evidence for and against each possible value. When several values
fit, all of them are shown and none is recommended. The tool never changes the data.

## Assumptions

- **The agent tasks** are a reasonable starting set, not one given by Uptime or taken from a standard.
- **Five examples** is a placeholder. Industry experience and real data should set it, and it may differ by task
  or by how critical the asset is.
- **The user is a site lead** who knows the equipment and can judge a suggested fix.
- **"Complete" is about past records:** whether they can teach and test an agent.
- **The demo data is invented.** It shows the kinds of problems to expect, not how often they happen. It was
  also tuned: the first version had so few fixable gaps that there was little to rank, so gaps were made more
  common and failures less common. The result says nothing about real organizations.

## Tradeoffs and what was left out

| Choice | Why | Cost |
| --- | --- | --- |
| Fixed rules, no LLM | Every result can be explained and repeated | Free-text notes are only matched by keyword |
| Exact links only; anything fuzzy is a suggestion | A wrong link is worse than a missing one | More for a person to review |
| Every scenario counts the same | Any cost or safety weights would have been invented | A brake fault ranks no higher than a clogged nozzle |
| Fixes are picked one at a time | Simple to follow and explain | A pair that only works together can rank low |
| A static report | Nothing to install or host | Fixes can't be accepted in the tool |

Also left out: what an agent needs to act today (parts in stock, manuals, safety procedures), real system
integrations, and the effort or owner of each fix. Weighting by cost and safety would be my next step.

## Limitations

- **It checks that data is recorded, not that it is right.** It catches some impossible values, but a wrong yet
  valid failure mode still counts as usable, and one sensor reading in the 72 hours before a failure is enough
  to pass. Ready means "enough is recorded", not "the records are correct".
- **It doesn't catch everything.** It was tried on 29 realistic data problems, nearly all of kinds that hadn't been
  planted: it caught 15, showed the effect but not the cause of 2, missed 9 and stopped with an error on 3. Checks
  added afterwards bring that to 26, but they were built from the same list, so 15 is the fairer number. Still
  missed: a wrong but valid failure mode, and vague notes on a job that has one.
- **One suggestion isn't proof.** On one randomly generated dataset, the only suggestion for an unlinked part was
  the wrong work order.
- **Likely double entries still count twice** until someone checks them. Only jobs identical in everything but
  the ID are counted once, and parts booked to the second entry aren't moved to the first.
- **Some limits are judgment calls:** matching a part to work orders within 24 hours, treating more than 200 labor
  hours as a mistake, and calling 14 identical sensor readings in a row a stuck sensor.

## Adding a data source or an organization

| To add | What it takes |
| --- | --- |
| Another organization | Its CSV files in the same format, and its own failure modes file. `tests/test_another_organization.py` does this for a small factory |
| The same kind of data from another system | A new connector that returns the same records, and an edit to `load_dataset` |
| A new kind of data, such as inspections | Also a record type, and changes to the linking, requirements and fixes |

The code runs in one direction: `connectors/` read each source, `linking.py` builds events, `requirements.py` and
`scoring.py` judge them, `fixes.py` suggests and ranks, and `report/` shows the result. The shared design is in
[docs/model.md](docs/model.md).

## How I worked with Claude

I used Claude to move quickly, and kept the judgment calls for myself.

- **Understand first, then build.** This industry is new to me, so I spent the early time on the problem: what
  "complete" means, who the user is and what to leave out. I didn't approve code until I could explain the idea
  back.
- **One chat to plan, separate chats to build.** A planning chat held the decisions and the order of work. Data,
  scoring and the report each had their own chat and Git branch, built against a shared design document, and each
  chat was responsible for its own part.
- **Claude proposes, I decide.** I asked for one recommendation with its tradeoff, and for reasons I could
  challenge.
- **Check the work.** I had Claude test each change on its own and again once combined, and I reviewed the report
  myself. We also tried realistic problems we hadn't planned for, and some got past the tool.
- **Keep a record.** [AI_NOTES.md](AI_NOTES.md) logs what was suggested, what I decided and why, including
  Claude's mistakes.

Claude wrote the code and tests and proposed much of the design, including the three agent tasks. I questioned it,
changed what I disagreed with, and made the final calls.
