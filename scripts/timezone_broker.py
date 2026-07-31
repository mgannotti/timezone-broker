#!/usr/bin/env python3
"""timezone-broker — meeting windows that are humane everywhere, and who pays.

A grid of everyone's free/busy answers "when is a slot open". It does not answer
the question a distributed team is actually arguing about: whose evening does the
recurring time keep landing on. A single wall-clock hour that suits headquarters
is 6am for one region and 9pm for another, forever, and the calendar never says
so because each person only sees their own row.

This reads a roster of attendees — each with an explicit UTC offset — and finds
the times that sit inside everyone's civil hours. When no such time exists it
says which regions collide and by how much, names the attendee who bears the
unsociable hour in every suggestion, and proposes a rotation so the cost moves
instead of always falling on the same place.

An offset is never guessed from a name or a country. It is required evidence.

Offline. Read-only. It cannot invite, accept, decline, move, or book anything.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))

from scoutkit import (  # noqa: E402
    Finding,
    Interval,
    Report,
    Severity,
    merge_intervals,
    parse_zone_offsets,
    pseudonym,
    to_utc,
    truncate,
)
from scoutkit.cli import run, utc_now  # noqa: E402
from scoutkit.io import EvidenceError, read_json  # noqa: E402

SKILL = "timezone-broker"
TITLE = "Timezone Broker — humane windows, and who keeps paying"

# One candidate every half hour is fine enough to find a humane window and
# coarse enough that the scan stays trivial.
SLOT_STEP_MINUTES = 30
# Suggestions are spaced at least this far apart so the list is a set of real
# alternatives rather than the same good hour sliced into adjacent slots.
SUGGESTION_SPACING_MINUTES = 90
DEFAULT_DURATION = 60
DEFAULT_CIVIL_START = 8.0
DEFAULT_CIVIL_END = 18.0
DEFAULT_CIVIL_GRACE = 60
DEFAULT_MAX_SUGGESTIONS = 5
DEFAULT_WINDOW_DAYS = 6

# A civil window this much narrower than the widest is what dominates the search.
NARROW_WINDOW_HOURS = 6.0
NARROW_WINDOW_RATIO = 0.6
MINUTES_PER_DAY = 1440


@dataclass(frozen=True, slots=True)
class Party:
    """One attendee, with the offset that had to be supplied for them."""

    name: str
    email: str
    offset: int                 # minutes east of UTC
    civil_start: float
    civil_end: float

    @property
    def key(self) -> str:
        return self.email or self.name

    @property
    def width(self) -> float:
        return self.civil_end - self.civil_start

    def label(self, anonymize: bool) -> str:
        if anonymize:
            return pseudonym(self.key or "unknown")
        return self.name or self.email or "(unnamed)"

    def region(self, anonymize: bool) -> str:
        """A stable, human-readable name for this offset band."""
        sign = "+" if self.offset >= 0 else "-"
        hours, mins = divmod(abs(self.offset), 60)
        return f"UTC{sign}{hours:02d}:{mins:02d}"


def _clock_date() -> date:
    return datetime.fromisoformat(utc_now().replace("Z", "+00:00")).date()


def _parse_date(value: str, field_name: str) -> date:
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError as exc:
        raise EvidenceError(f"{field_name} must be an ISO date (YYYY-MM-DD): {value!r}") from exc


def _load_roster(
    args: argparse.Namespace,
    *,
    civil_start: float,
    civil_end: float,
    zone_offsets: dict[str, int],
) -> tuple[list[Party], dict[str, list[Interval]]]:
    payload = read_json(args.input)
    if not isinstance(payload, dict) or not isinstance(payload.get("attendees"), list):
        raise EvidenceError(
            "the roster must be a JSON object with an \"attendees\" list; "
            "this skill reads people, not a calendar export"
        )
    raw_attendees = payload["attendees"]
    if not raw_attendees:
        raise EvidenceError("the roster has no attendees")

    parties: list[Party] = []
    for index, item in enumerate(raw_attendees, start=1):
        if not isinstance(item, dict):
            raise EvidenceError(f"attendee #{index} is not a JSON object")
        name = str(item.get("name") or "").strip()
        email = str(item.get("email") or "").strip().lower()
        who = name or email or f"attendee #{index}"
        if "utc_offset_minutes" not in item or item.get("utc_offset_minutes") is None:
            raise EvidenceError(
                f"{who} has no utc_offset_minutes. An offset is required evidence — this skill "
                f"never infers one from a name or a country. Add \"utc_offset_minutes\" (minutes "
                f"east of UTC, e.g. -300 for US Eastern standard time)."
            )
        try:
            offset = int(item["utc_offset_minutes"])
        except (TypeError, ValueError) as exc:
            raise EvidenceError(f"{who}'s utc_offset_minutes must be a whole number of minutes") from exc
        start = float(item.get("day_start", civil_start))
        end = float(item.get("day_end", civil_end))
        if end <= start:
            raise EvidenceError(f"{who}'s day_end must be later than day_start")
        parties.append(Party(name=name, email=email, offset=offset, civil_start=start, civil_end=end))

    busy_by_email: dict[str, list[Interval]] = {}
    raw_busy = payload.get("busy")
    if raw_busy is not None and not isinstance(raw_busy, list):
        raise EvidenceError("\"busy\" must be a list of {email, start, end} entries when present")
    for index, item in enumerate(raw_busy or [], start=1):
        if not isinstance(item, dict):
            raise EvidenceError(f"busy entry #{index} is not a JSON object")
        email = str(item.get("email") or "").strip().lower()
        if not email:
            raise EvidenceError(f"busy entry #{index} has no email to attribute it to")
        start = to_utc(item.get("start"), zone_offsets=zone_offsets, field_name=f"busy entry #{index} start")
        end = to_utc(item.get("end"), zone_offsets=zone_offsets, field_name=f"busy entry #{index} end")
        if end > start:
            busy_by_email.setdefault(email, []).append(Interval(start, end))
    for email in list(busy_by_email):
        busy_by_email[email] = merge_intervals(busy_by_email[email])
    return parties, busy_by_email


def _deviation(party: Party, minute_of_day: int, duration_h: float) -> int:
    """How far outside this party's civil window the slot sits, in minutes (0 = inside)."""
    local = ((minute_of_day + party.offset) % MINUTES_PER_DAY) / 60.0
    early = max(0.0, party.civil_start - local)
    late = max(0.0, (local + duration_h) - party.civil_end)
    return int(round(max(early, late) * 60))


def _local_clock(offset: int, moment: datetime) -> str:
    local = moment + timedelta(minutes=offset)
    return local.strftime("%H:%M")


def _iso_z(moment: datetime) -> str:
    """A clean UTC timestamp ending in Z, with no redundant offset."""
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def analyze(args: argparse.Namespace) -> Report:
    zone_offsets = parse_zone_offsets(getattr(args, "zone_offset", None))
    civil_start = float(getattr(args, "civil_start", DEFAULT_CIVIL_START) or DEFAULT_CIVIL_START)
    civil_end = float(getattr(args, "civil_end", DEFAULT_CIVIL_END) or DEFAULT_CIVIL_END)
    if civil_end <= civil_start:
        raise EvidenceError("--civil-end must be later than --civil-start")

    duration_arg = getattr(args, "duration", DEFAULT_DURATION)
    duration = int(duration_arg) if duration_arg is not None else DEFAULT_DURATION
    if duration <= 0:
        raise EvidenceError("--duration must be a positive number of minutes")
    duration_h = duration / 60.0

    grace = max(0, int(getattr(args, "civil_grace", DEFAULT_CIVIL_GRACE) or 0))
    max_suggestions = max(1, int(getattr(args, "max_suggestions", DEFAULT_MAX_SUGGESTIONS)
                                 or DEFAULT_MAX_SUGGESTIONS))
    anonymize = bool(getattr(args, "anonymize", False))

    parties, busy_by_email = _load_roster(
        args, civil_start=civil_start, civil_end=civil_end, zone_offsets=zone_offsets)

    win_start = (_parse_date(args.window_start, "--window-start")
                 if getattr(args, "window_start", None) else _clock_date())
    win_end = (_parse_date(args.window_end, "--window-end")
               if getattr(args, "window_end", None) else win_start + timedelta(days=DEFAULT_WINDOW_DAYS))
    if win_end < win_start:
        raise EvidenceError("--window-end must not be earlier than --window-start")
    dates = [win_start + timedelta(days=i) for i in range((win_end - win_start).days + 1)]

    report = Report(skill=SKILL, subject=Path(args.input).name)

    def add(code: str, severity: str, title: str, detail: str, locator: str, fix: str,
            evidence: str = "") -> None:
        report.add(Finding(code=code, severity=severity, title=title, detail=detail,
                           locator=locator, evidence=evidence, recommendation=fix))

    n = len(parties)
    offsets = sorted(p.offset for p in parties)
    spread = offsets[-1] - offsets[0]

    # --- score every candidate time-of-day (humaneness is date-independent) ---
    ranked: list[tuple[int, int]] = []          # (minute_of_day, humane_count)
    best_humane = 0
    for minute in range(0, MINUTES_PER_DAY, SLOT_STEP_MINUTES):
        humane_count = sum(1 for p in parties if _deviation(p, minute, duration_h) == 0)
        ranked.append((minute, humane_count))
        best_humane = max(best_humane, humane_count)
    ranked.sort(key=lambda item: (-item[1], item[0]))

    emails_with_busy = {e for e in busy_by_email if e in {p.email for p in parties if p.email}}

    def first_free_date(minute: int) -> date | None:
        """Earliest window date where the slot double-books nobody with busy data."""
        for day in dates:
            base = datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc)
            slot = Interval(base + timedelta(minutes=minute), base + timedelta(minutes=minute + duration))
            if not any(slot.overlaps(b) for p in parties
                       for b in busy_by_email.get(p.email, [])):
                return day
        return None

    def describe(minute: int, day: date) -> dict[str, Any]:
        base = datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc)
        start = base + timedelta(minutes=minute)
        end = start + timedelta(minutes=duration)
        people = []
        disadvantaged: list[str] = []
        weekend_for: list[str] = []
        for p in parties:
            dev = _deviation(p, minute, duration_h)
            local_start = start + timedelta(minutes=p.offset)
            humane = dev == 0
            if not humane:
                disadvantaged.append(p.label(anonymize))
            if local_start.weekday() >= 5 and local_start.date() != day:
                weekend_for.append(p.label(anonymize))
            people.append({
                "attendee": p.label(anonymize),
                "region": p.region(anonymize),
                "local_time": _local_clock(p.offset, start),
                "local_date": local_start.date().isoformat(),
                "humane": humane,
                "minutes_outside": dev,
            })
        return {
            "date": day.isoformat(),
            "utc_start": _iso_z(start),
            "utc_end": _iso_z(end),
            "humane_count": sum(1 for q in people if q["humane"]),
            "disadvantaged": disadvantaged,
            "weekend_for": weekend_for,
            "attendees": people,
        }

    # --- build the suggestions, spaced out and skipping double-bookings -------
    suggestions: list[dict[str, Any]] = []
    chosen_minutes: list[int] = []
    conflicted_only = False
    for minute, _humane in ranked:
        if len(suggestions) >= max_suggestions:
            break
        if any(abs(minute - taken) < SUGGESTION_SPACING_MINUTES for taken in chosen_minutes):
            continue
        day = first_free_date(minute)
        if day is None:
            continue
        suggestions.append(describe(minute, day))
        chosen_minutes.append(minute)
    if not suggestions:
        # Everything collides with busy time; fall back to the humane ranking so
        # there is still something to reason about, and say so.
        conflicted_only = True
        for minute, _humane in ranked[:max_suggestions]:
            if any(abs(minute - taken) < SUGGESTION_SPACING_MINUTES for taken in chosen_minutes):
                continue
            suggestions.append(describe(minute, dates[0]))
            chosen_minutes.append(minute)

    # --- TB001: no slot is humane for everyone --------------------------------
    if best_humane < n and n >= 2:
        worst_pair, worst_gap = _tightest_conflict(parties, duration_h)
        add("TB001", Severity.HIGH, "No time is inside everyone's civil hours",
            f"Across the whole day there is no {duration}-minute slot that falls within civil "
            f"hours for all {n} attendees at once. {worst_pair} are the binding pair: their humane "
            f"windows miss each other by about {worst_gap} minutes, so any time that suits one is "
            f"already outside the other's.",
            "all attendees",
            "Accept that this meeting cannot be humane for everyone at a single time — rotate it "
            "(see TB004) or split into regional sessions.",
            f"best slot is humane for {best_humane} of {n}")

    # --- fairness across the suggestions --------------------------------------
    outside_counts: dict[str, int] = {p.label(anonymize): 0 for p in parties}
    for suggestion in suggestions:
        for who in suggestion["disadvantaged"]:
            outside_counts[who] = outside_counts.get(who, 0) + 1

    always_outside = sorted(who for who, count in outside_counts.items()
                            if suggestions and count == len(suggestions))
    somebody_spared = any(count < len(suggestions) for count in outside_counts.values())
    if always_outside and somebody_spared and len(suggestions) >= 2:
        add("TB002", Severity.HIGH, "The same attendee pays in every suggestion",
            f"{', '.join(always_outside)} sits outside civil hours in all {len(suggestions)} "
            f"suggested slots, while others do not. A recurring meeting on any of these times is a "
            f"standing arrangement that this region absorbs and the rest of the team does not see.",
            ", ".join(always_outside),
            "Rotate the time so the unsociable hour moves between regions, or give this attendee a "
            "recorded async path instead of a permanent early/late slot.",
            "; ".join(f"{who}: outside in {outside_counts[who]}/{len(suggestions)}"
                      for who in always_outside))

    # --- TB003: the best slot misses someone by more than the grace -----------
    if suggestions:
        top = suggestions[0]
        worst = max((p for p in top["attendees"]), key=lambda q: q["minutes_outside"], default=None)
        if worst and worst["minutes_outside"] > grace:
            add("TB003", Severity.MEDIUM, "The best slot is still outside someone's hours",
                f"The top suggestion ({top['utc_start']}) lands at {worst['local_time']} local for "
                f"{worst['attendee']} — {worst['minutes_outside']} minutes outside their civil window, "
                f"past the {grace}-minute grace you allowed.",
                top["utc_start"],
                "Move the slot toward that attendee's daytime, or confirm they accept the hour "
                "before you make it recurring.",
                f"{worst['attendee']} {worst['minutes_outside']}m outside")

    # --- TB004: the spread makes a single recurring time unfair ---------------
    rotation: list[dict[str, Any]] = []
    if best_humane < n and n >= 2 and spread > 0:
        rotation = _build_rotation(parties, duration_h, dates, first_free_date, describe)
        if len(rotation) >= 2:
            hours = spread / 60.0
            add("TB004", Severity.MEDIUM, "No single recurring time is fair to everyone",
                f"The offsets span {hours:.1f} hours, so any one fixed time favours the same "
                f"regions on every occurrence. Rotating across {len(rotation)} times shares the "
                f"unsociable hour instead of assigning it permanently.",
                f"{hours:.1f}h spread",
                "Rotate the recurring slot on the schedule below so each region takes the early or "
                "late hour in turn.",
                "; ".join(f"#{r['occurrence']} {r['utc_start']} costs {', '.join(r['disadvantaged']) or 'no one'}"
                          for r in rotation))

    # --- TB005: a civil window narrow enough to dominate ----------------------
    widths = sorted(p.width for p in parties)
    widest = widths[-1]
    narrow = [p for p in parties
              if p.width <= NARROW_WINDOW_HOURS
              and p.width <= NARROW_WINDOW_RATIO * widest
              and widest - p.width >= 2.0]
    for p in sorted(narrow, key=lambda q: (q.width, q.label(anonymize))):
        add("TB005", Severity.MEDIUM, "One attendee's civil window drives the whole search",
            f"{p.label(anonymize)} keeps only a {p.width:g}-hour civil window "
            f"({p.civil_start:g}:00–{p.civil_end:g}:00 local), far narrower than the "
            f"{widest:g}-hour window others allow. Almost every humane slot is really a slot that "
            f"fits them, so their availability, not the group's, is deciding the meeting.",
            p.label(anonymize),
            "Confirm the narrow window is real; if it can widen even an hour, the humane options "
            "for everyone else open up considerably.",
            f"{p.label(anonymize)} window {p.width:g}h vs {widest:g}h")

    # --- TB006: a suggestion is a weekend for someone whose date differs ------
    weekend_hits = [(s, s["weekend_for"]) for s in suggestions if s["weekend_for"]]
    if weekend_hits:
        first = weekend_hits[0][0]
        who = ", ".join(sorted({name for _s, names in weekend_hits for name in names}))
        add("TB006", Severity.LOW, "A suggestion falls on the weekend for someone",
            f"On {first['date']} the slot is still a weekday where it was booked, but the date has "
            f"already rolled into the weekend for {who}. The offset hides it: their Saturday is "
            f"someone else's Friday afternoon.",
            first["utc_start"],
            "Check the local date for every region before committing, not just the local time.",
            f"weekend for {who}")

    # --- TB007: partial busy data ---------------------------------------------
    party_emails = {p.email for p in parties if p.email}
    missing_busy = sorted(party_emails - emails_with_busy)
    if emails_with_busy and missing_busy:
        shown = [p.label(anonymize) for p in parties if p.email in missing_busy]
        add("TB007", Severity.MEDIUM, "Availability is only half known",
            f"Busy times were supplied for {len(emails_with_busy)} attendee(s) but not for "
            f"{len(missing_busy)} other(s), so a slot that looks free may already be booked for the "
            f"ones with no data. The suggestions avoid the conflicts that could be seen, not the "
            f"ones that could not.",
            f"{len(missing_busy)} without busy data",
            "Collect busy times for everyone, or treat these suggestions as provisional until the "
            "missing calendars are checked.",
            "; ".join(shown[:6]))

    # --- sections and summary -------------------------------------------------
    report.sections = {
        "suggestions": suggestions,
        "attendees": [
            {"attendee": p.label(anonymize), "region": p.region(anonymize),
             "utc_offset_minutes": p.offset,
             "civil_hours": f"{p.civil_start:g}:00-{p.civil_end:g}:00",
             "busy_known": p.email in emails_with_busy}
            for p in sorted(parties, key=lambda q: (q.offset, q.label(anonymize)))
        ],
        "fairness": [
            {"attendee": who, "slots_outside_civil": count, "of": len(suggestions)}
            for who, count in sorted(outside_counts.items(), key=lambda kv: (-kv[1], kv[0]))
        ],
        "rotation": rotation,
    }
    report.summary = {
        "attendees": n,
        "offset_spread_hours": f"{spread / 60.0:.1f}",
        "duration_minutes": duration,
        "window": f"{win_start.isoformat()}..{win_end.isoformat()}",
        "suggestions": len(suggestions),
        "best_humane_of_total": f"{best_humane}/{n}",
        "all_civil_possible": best_humane >= n,
        "anonymized": anonymize,
    }

    report.note("An attendee's UTC offset is taken only from the roster. No offset is ever inferred "
                "from a name, a language, or a country.")
    report.note("A slot is 'humane' only when the whole meeting fits inside that attendee's civil "
                "hours; a slot that starts inside them but runs past the end is counted as outside.")
    if conflicted_only:
        report.note("Every candidate time collided with supplied busy data on every date in the "
                    "window, so the suggestions are ranked by civil hours alone and may double-book "
                    "someone. Widen the window or revisit the busy blocks.")
    if not emails_with_busy:
        report.note("No busy times were supplied, so the suggestions reflect civil hours only and "
                    "assume every attendee is free. Provide a \"busy\" list to rule out conflicts.")
    if anonymize:
        report.note("Attendee names and addresses are replaced with stable pseudonyms. The regions "
                    "and the fairness picture survive; the guest list does not.")
    else:
        report.note("This report names people and their working hours — a roster is a list of "
                    "individuals. Pass --anonymize before sharing it outside the group.")
    report.note("Nothing is invited, accepted, declined, or booked. This proposes times only.")
    report.decide_verdict()
    return report


def _tightest_conflict(parties: list[Party], duration_h: float) -> tuple[str, int]:
    """The pair whose humane UTC windows miss each other by the most, for TB001."""
    def humane_utc_range(p: Party) -> tuple[float, float]:
        # UTC minute-of-day where the meeting fits: local in [civil_start, civil_end-dur].
        lo = (p.civil_start * 60) - p.offset
        hi = ((p.civil_end - duration_h) * 60) - p.offset
        return lo, hi

    worst_gap = -1
    worst_pair = ""
    for i, first in enumerate(parties):
        lo1, hi1 = humane_utc_range(first)
        for second in parties[i + 1:]:
            lo2, hi2 = humane_utc_range(second)
            gap = max(lo1 - hi2, lo2 - hi1)          # positive when the ranges don't overlap
            if gap > worst_gap:
                worst_gap = gap
                worst_pair = f"{first.region(False)} and {second.region(False)}"
    return worst_pair, max(0, int(round(worst_gap)))


def _build_rotation(
    parties: list[Party],
    duration_h: float,
    dates: list[date],
    first_free_date,
    describe,
) -> list[dict[str, Any]]:
    """Rotate across slots that each relieve a different region.

    For every attendee, find the slot that is humane for *them* while suiting as
    many others as possible. Distinct such slots, ordered by time, become the
    rotation: on each occurrence a different region takes the daytime hour and a
    different one absorbs the early or late one.
    """
    minutes: list[int] = []
    for party in sorted(parties, key=lambda p: (p.offset, p.key)):
        champion = _champion_minute(parties, party, duration_h)
        if champion is not None and champion not in minutes:
            minutes.append(champion)
    minutes.sort()

    rotation: list[dict[str, Any]] = []
    seen: set[frozenset[str]] = set()
    for minute in minutes:
        day = first_free_date(minute) or dates[0]
        slot = describe(minute, day)
        key = frozenset(slot["disadvantaged"])
        if key in seen:
            continue
        seen.add(key)
        rotation.append({
            "occurrence": len(rotation) + 1,
            "date": slot["date"],
            "utc_start": slot["utc_start"],
            "humane_count": slot["humane_count"],
            "disadvantaged": slot["disadvantaged"],
        })
    return rotation


def _champion_minute(parties: list[Party], target: Party, duration_h: float) -> int | None:
    """The time-of-day humane for ``target`` that suits the most others, earliest on ties."""
    best_minute: int | None = None
    best_score = -1
    for minute in range(0, MINUTES_PER_DAY, SLOT_STEP_MINUTES):
        if _deviation(target, minute, duration_h) != 0:
            continue
        score = sum(1 for p in parties if _deviation(p, minute, duration_h) == 0)
        if score > best_score:
            best_score = score
            best_minute = minute
    return best_minute


def _extend(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--me", default="", help="your email address, to identify the organizer")
    parser.add_argument("--duration", type=int, default=DEFAULT_DURATION,
                        help=f"meeting length in minutes (default: {DEFAULT_DURATION})")
    parser.add_argument("--window-start", default="",
                        help="first date to search, ISO YYYY-MM-DD (default: today)")
    parser.add_argument("--window-end", default="",
                        help="last date to search, ISO YYYY-MM-DD (default: a week out)")
    parser.add_argument("--civil-start", type=float, default=DEFAULT_CIVIL_START,
                        help=f"earliest humane local hour (default: {DEFAULT_CIVIL_START:g})")
    parser.add_argument("--civil-end", type=float, default=DEFAULT_CIVIL_END,
                        help=f"latest humane local hour (default: {DEFAULT_CIVIL_END:g})")
    parser.add_argument("--civil-grace", type=int, default=DEFAULT_CIVIL_GRACE,
                        help=f"minutes past civil hours tolerated before TB003 (default: {DEFAULT_CIVIL_GRACE})")
    parser.add_argument("--max-suggestions", type=int, default=DEFAULT_MAX_SUGGESTIONS,
                        help=f"how many slots to propose (default: {DEFAULT_MAX_SUGGESTIONS})")
    parser.add_argument("--anonymize", action="store_true",
                        help="replace attendee names and addresses with stable pseudonyms")
    parser.add_argument("--zone-offset", action="append", default=[],
                        help='resolve a named zone in busy times, e.g. "Eastern Standard Time=-240"')


def main(argv: list[str] | None = None) -> int:
    return run(
        argv, skill=SKILL, title=TITLE,
        description="Find meeting windows humane in every region, and show who keeps paying.",
        analyze=analyze, extend=_extend,
    )


if __name__ == "__main__":
    raise SystemExit(main())
