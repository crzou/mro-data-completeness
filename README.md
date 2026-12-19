# MRO data completeness

Work in progress.

## How to run
_TBD_

## What "complete" means here
_TBD_

## Assumptions
_TBD_

## Tradeoffs and what was left out
_TBD_

## Limitations
- A scenario (agent task x asset type x failure mode) counts as Ready with at least 5 usable examples.
  That number is a placeholder setting, not a researched figure. Industry expertise and real-world data
  should decide how many examples are enough, and it may differ by task or by how critical the asset is.
- The tool mostly trusts the data that is there. It checks that a value is recorded, not that it is right,
  apart from a few obvious errors (unreadable dates, a completion before the report, duplicate IDs). A
  wrong failure mode still counts as usable, and one sensor reading in the 72 hours before a failure is
  enough to pass the sensor check. So Ready means "enough data is recorded", not "the data is correct".
- An unlinked part is matched to work orders open within 24 hours of when it was issued. That number is
  also a judgment call (`PART_MATCH_WINDOW` in `fixes.py`); more data or expertise should tune it.

## AI and tools
_TBD, drawn from `AI_NOTES.md`_
