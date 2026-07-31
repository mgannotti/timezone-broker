---
name: timezone-broker
description: >-
  Find meeting times that are humane in every region and show who keeps paying
  for the ones that are not. Reads a roster of attendees, each with an explicit
  UTC offset, and reports when no time suits everyone, which region absorbs the
  early or late hour every occurrence, and a fairer rotation. Trigger with
  "find a fair meeting time across time zones", "who always gets the bad hour",
  "humane slot for a distributed team", "rotate our global standup", or
  "timezone broker". Offline, read-only, proposal-only — it never sends or books.
---

# Timezone Broker

A per-person free/busy grid answers "when is everyone open". It cannot answer the
question a distributed team actually argues about: whose evening does the fixed
weekly time keep landing on. One wall-clock hour that suits headquarters is 6am
in one region and 9pm in another, on every occurrence, forever — and nobody sees
it because each person only reads their own row.

This reads a roster of attendees with explicit UTC offsets, finds the times that
sit inside everyone's civil hours, and — when none exists — says which regions
collide and by how much, names the attendee who bears the unsociable hour in
every suggestion, and proposes a rotation so the cost moves instead of always
falling on the same place. An offset is required evidence: it is never inferred
from a name, a language, or a country.

## Inputs

- `--input` is a **roster JSON object**, not a calendar export:
  ```json
  {
    "attendees": [
      {"name": "Dana", "email": "dana@example.test", "utc_offset_minutes": -300, "day_start": 9, "day_end": 17}
    ],
    "busy": [
      {"email": "dana@example.test", "start": "2026-08-06T13:00:00Z", "end": "2026-08-06T14:00:00Z"}
    ]
  }
  ```
- `utc_offset_minutes` is **required per attendee** (minutes east of UTC; `-300`
  is US Eastern standard time). A missing offset is refused, naming the person —
  the skill never guesses one.
- `day_start` / `day_end` are optional local working hours; they default to
  `--civil-start` / `--civil-end` (8 and 18). They are treated as that person's
  civil window.
- `busy` is optional. Those entries are a free/busy export — assembled from
  `workiq_get_schedule` or `workiq_list_events` and **written to disk first**.
  The engine reads that file; it never reaches a tenant itself.

## How to run it

```
python scripts/timezone_broker.py --input attendees.json \
  --duration 60 --window-start 2026-08-10 --window-end 2026-08-14 \
  --civil-start 8 --civil-end 18 --max-suggestions 5 \
  --outdir out --format json md html
```

Useful flags: `--civil-grace` (minutes past civil hours tolerated before TB003,
default 60), `--zone-offset "Eastern Standard Time=-240"` (resolve a named zone
in busy times), `--anonymize`, `--me`.

## What it detects

- **TB001 (high)** — no slot is inside everyone's civil hours; names the binding
  pair of regions and the gap between their windows.
- **TB002 (high)** — the same attendee is outside civil hours in every suggestion.
- **TB003 (medium)** — the best slot is still outside someone's hours by more
  than the grace.
- **TB004 (medium)** — the offset spread makes any single recurring time unfair;
  proposes a concrete rotation.
- **TB005 (medium)** — one attendee's civil window is so narrow it drives the
  whole search.
- **TB006 (low)** — a suggestion falls on the weekend for someone whose local
  date has already rolled over.
- **TB007 (medium)** — busy data was supplied for some attendees but not others,
  so availability is only partly known; names who is missing.

## Limits — state these when you report

- Offsets are fixed numbers from the roster. This skill has **no time zone
  database** and applies no daylight-saving transitions: if a region changes its
  offset during the window, re-run with the new `utc_offset_minutes`.
- "Humane" means the whole meeting fits inside an attendee's civil hours. A slot
  that starts inside them but runs past the end is counted as outside.
- Without a `busy` list, suggestions assume everyone is free. With a partial
  list, they avoid only the conflicts that could be seen (TB007).
- Suggestions and rotations are proposals. Nothing is invited, accepted,
  declined, or booked.

## Guardrails

- **Offline and read-only.** No network, no third-party packages, standard
  library only. It cannot send an invitation or move a meeting.
- **No inferred offsets.** Every offset comes from the roster or a `--zone-offset`
  flag; none is derived from a name or country.
- **Privacy first.** A roster is a list of people. Pass `--anonymize` to replace
  names and addresses with stable pseudonyms before sharing; the regions and the
  fairness picture survive, the guest list does not.
- **Reproducible.** Identical input yields byte-identical JSON.
