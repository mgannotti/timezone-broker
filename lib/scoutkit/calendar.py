"""Calendar-domain primitives shared by every analyzer in the pack.

Reading an exported calendar, and answering the questions that need care:
what is genuinely busy, what is only tentatively busy, and what a day actually
looks like once the gaps between meetings are too short to use.

Three rules are encoded here rather than left to each engine, because getting
them wrong is how a scheduling tool proposes something rude:

*Out of office is not busy.* An all-day OOF event, or one that covers the whole
working day, makes the entire day unavailable — not just the hours it spans.
A two-hour OOF block in the afternoon makes only the afternoon unavailable.

*Tentative is not free, and it is not busy either.* An event you have not
accepted, or that is marked tentative, is an open question. Reporting it as
free double-books you; reporting it as busy hides time you may actually have.
It is surfaced as a decision, never silently resolved.

*Time zones come from the evidence.* Nothing here guesses an offset — see
:func:`to_utc`.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Iterable, Sequence

from .io import EvidenceError, read_json

__all__ = [
    "Attendee",
    "Event",
    "Interval",
    "WorkingHours",
    "AVAILABILITY_LEGEND",
    "busy_intervals",
    "covers_working_day",
    "events_by_local_day",
    "free_gaps",
    "load_events",
    "local_dates",
    "merge_intervals",
    "attendee_response_coverage",
    "parse_availability_view",
    "response_coverage",
    "to_utc",
    "working_day_bounds",
]

# Graph's availabilityView is a digit string; each digit is one interval.
AVAILABILITY_LEGEND = {
    "0": "free", "1": "tentative", "2": "busy", "3": "outOfOffice", "4": "workingElsewhere",
}

# `showAs` values that mean the time is not available.
BUSY_STATES = frozenset({"busy", "oof", "outofoffice", "workingelsewhere"})
OOF_STATES = frozenset({"oof", "outofoffice"})
TENTATIVE_STATES = frozenset({"tentative"})

# An attendee response that has not resolved into a commitment.
#
# `organizer` is deliberately NOT here. Graph reports the organizer's own seat
# with that response, and an organizer is a guaranteed attendee — counting them
# as undecided undercounts every head-count and cost figure in the pack. Two
# engines independently worked around this before it was fixed here, which is
# the signal that it belonged in the library rather than in each of them.
UNRESOLVED_RESPONSES = frozenset({"none", "notresponded", "tentativelyaccepted"})
ATTENDING_RESPONSES = frozenset({"accepted", "organizer"})
DECLINED_RESPONSES = frozenset({"declined"})

_ISO_OFFSET = re.compile(r"(?:Z|[+-]\d{2}:?\d{2})$")


def _norm(value: Any) -> str:
    return str(value or "").strip().lower().replace(" ", "")


def to_utc(value: Any, *, zone_offsets: dict[str, int] | None = None,
           default_zone: str = "", field_name: str = "time") -> datetime:
    """Parse a calendar time into an aware UTC datetime, or refuse.

    Accepts three shapes:

    * an ISO string carrying an offset — ``2026-08-03T09:00:00-04:00`` — which
      is unambiguous;
    * a Graph ``{"dateTime": ..., "timeZone": "UTC"}`` pair;
    * a Graph pair, or a bare naive string plus ``default_zone``, naming some
      other zone — **only** when ``zone_offsets`` supplies that zone's offset in
      minutes.

    ``default_zone`` exists because a real export does not always nest the zone
    inside the time. `workiq_list_events` returns a naive ``start`` string and a
    sibling ``timeZone`` field, and a loader that only looked inside ``start``
    would find no zone, assume UTC, and shift every event by the offset —
    silently, and by a different amount either side of a daylight-saving change.

    It never falls back to the local machine's zone. Python's :mod:`zoneinfo`
    needs the IANA database, which is absent from a stock Windows install, and
    Graph reports Windows zone names anyway.
    """
    zone_name = default_zone or ""
    text = value
    if isinstance(value, dict):
        text = value.get("dateTime") or value.get("date") or value.get("value")
        zone_name = str(value.get("timeZone") or value.get("timezone") or default_zone or "").strip()
    if not isinstance(text, str) or not text.strip():
        raise EvidenceError(f"{field_name} is missing or unusable: {value!r}")
    raw = text.strip()

    if _ISO_OFFSET.search(raw):
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc)

    try:
        naive = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise EvidenceError(f"{field_name} is not an ISO 8601 time: {raw!r}") from exc
    if naive.tzinfo is not None:
        return naive.astimezone(timezone.utc)

    key = _norm(zone_name)
    if key in ("utc", "z", "gmt", "greenwichstandardtime", ""):
        return naive.replace(tzinfo=timezone.utc)

    offsets = {_norm(k): v for k, v in (zone_offsets or {}).items()}
    if key in offsets:
        return (naive - timedelta(minutes=offsets[key])).replace(tzinfo=timezone.utc)

    raise EvidenceError(
        f"{field_name} is given in '{zone_name}', which cannot be resolved without a "
        f"time zone database. Re-export the calendar in UTC, or supply the offset "
        f"with --zone-offset \"{zone_name}=-240\" (minutes east of UTC)."
    )


@dataclass(frozen=True, slots=True)
class Interval:
    """A half-open span of time, always in UTC."""

    start: datetime
    end: datetime

    @property
    def minutes(self) -> int:
        return max(0, int((self.end - self.start).total_seconds() // 60))

    def overlaps(self, other: "Interval") -> bool:
        return self.start < other.end and other.start < self.end

    def overlap_minutes(self, other: "Interval") -> int:
        if not self.overlaps(other):
            return 0
        return max(0, int((min(self.end, other.end) - max(self.start, other.start))
                          .total_seconds() // 60))


@dataclass(frozen=True, slots=True)
class Attendee:
    name: str = ""
    email: str = ""
    kind: str = "required"          # required | optional | resource
    response: str = "none"

    @property
    def resolved(self) -> bool:
        """True when this attendee has actually committed either way."""
        return _norm(self.response) not in UNRESOLVED_RESPONSES

    @property
    def attending(self) -> bool:
        """True when this attendee is a firm head — accepted, or the organizer.

        The head count a cost or attendance figure should use. Tentative and
        unanswered seats belong in the ceiling, not the floor.
        """
        return _norm(self.response) in ATTENDING_RESPONSES

    @property
    def declined(self) -> bool:
        return _norm(self.response) in DECLINED_RESPONSES

    @property
    def label(self) -> str:
        return self.name or self.email or "(unnamed)"


@dataclass
class Event:
    """One calendar event, normalized. Times are always UTC."""

    subject: str = ""
    start: datetime | None = None
    end: datetime | None = None
    is_all_day: bool = False
    show_as: str = "busy"
    sensitivity: str = "normal"
    is_cancelled: bool = False
    organizer: str = ""
    is_organizer: bool = False
    my_response: str = "none"
    attendees: list[Attendee] = field(default_factory=list)
    location: str = ""
    is_online: bool = False
    series_id: str = ""
    is_recurring: bool = False
    recurrence: dict[str, Any] = field(default_factory=dict)
    categories: list[str] = field(default_factory=list)
    event_id: str = ""
    raw_time_zone: str = ""
    body_preview: str = ""
    body_field_present: bool = False

    @property
    def has_agenda(self) -> bool:
        """True when the event body says anything about what it is for."""
        return bool(self.body_preview.strip())

    # --- classification -----------------------------------------------------

    @property
    def interval(self) -> Interval | None:
        if self.start is None or self.end is None:
            return None
        return Interval(self.start, self.end)

    @property
    def minutes(self) -> int:
        span = self.interval
        return span.minutes if span else 0

    @property
    def is_out_of_office(self) -> bool:
        return _norm(self.show_as) in OOF_STATES

    @property
    def is_tentative(self) -> bool:
        """Tentative by its own status, or by an attendee response that never landed."""
        return (_norm(self.show_as) in TENTATIVE_STATES
                or _norm(self.my_response) in {"tentativelyaccepted"})

    @property
    def response_known(self) -> bool:
        """False when the export carried no response information for this event."""
        return _norm(self.my_response) != RESPONSE_UNKNOWN

    @property
    def is_unresolved(self) -> bool:
        """Not accepted, not declined — an open question, not free time.

        An export with no response data at all yields ``unknown``, which is not
        the same as ``notResponded`` and must not be reported as one. Engines
        should check :attr:`response_known` and say the analysis was unavailable.
        """
        if self.is_organizer or not self.response_known:
            return False
        return _norm(self.my_response) in {"none", "notresponded", "tentativelyaccepted"}

    @property
    def is_declined(self) -> bool:
        return _norm(self.my_response) in DECLINED_RESPONSES

    @property
    def blocks_time(self) -> bool:
        """Definitely occupies time — no open question about it.

        An invitation you have not answered does not qualify, even when it is
        marked busy. Treating `notResponded` as firm hides time you may actually
        have; treating it as free double-books you. It belongs in
        :attr:`may_block_time`, where a caller has to decide about it.
        """
        return (not self.is_cancelled
                and not self.is_declined
                and _norm(self.show_as) in BUSY_STATES
                and not self.is_tentative
                and not self.is_unresolved)

    @property
    def may_block_time(self) -> bool:
        """Occupies time, or would if the open question resolved that way.

        Kept separate from :attr:`blocks_time` because collapsing the two is how
        a scheduler either double-books you or hides time you actually have.
        """
        if self.is_cancelled or self.is_declined:
            return False
        return _norm(self.show_as) in (BUSY_STATES | TENTATIVE_STATES) or self.is_unresolved

    @property
    def required_attendees(self) -> list[Attendee]:
        return [a for a in self.attendees if a.kind == "required"]

    @property
    def is_one_to_one(self) -> bool:
        return len([a for a in self.attendees if a.kind != "resource"]) == 2

    def to_dict(self) -> dict[str, Any]:
        return {
            "all_day": self.is_all_day,
            "attendees": len(self.attendees),
            "cancelled": self.is_cancelled,
            "end": self.end.isoformat() if self.end else None,
            "id": self.event_id,
            "location": self.location,
            "minutes": self.minutes,
            "online": self.is_online,
            "organizer": self.organizer,
            "recurring": self.is_recurring,
            "response": self.my_response,
            "series_id": self.series_id,
            "show_as": self.show_as,
            "start": self.start.isoformat() if self.start else None,
            "subject": self.subject,
        }


@dataclass(frozen=True, slots=True)
class WorkingHours:
    """The window a day is measured against. Offsets are minutes east of UTC."""

    start_hour: float = 9.0
    end_hour: float = 17.0
    utc_offset_minutes: int = 0
    workdays: tuple[int, ...] = (0, 1, 2, 3, 4)      # Monday = 0

    @property
    def minutes_per_day(self) -> int:
        return max(0, int((self.end_hour - self.start_hour) * 60))

    def local_date(self, moment: datetime) -> date:
        return (moment + timedelta(minutes=self.utc_offset_minutes)).date()

    def is_workday(self, day: date) -> bool:
        return day.weekday() in self.workdays


def working_day_bounds(day: date, hours: WorkingHours) -> Interval:
    """The working window for one local date, expressed in UTC."""
    base = datetime.combine(day, time(0, 0), tzinfo=timezone.utc) - timedelta(
        minutes=hours.utc_offset_minutes)
    return Interval(base + timedelta(hours=hours.start_hour),
                    base + timedelta(hours=hours.end_hour))


def covers_working_day(event: Event, day: date, hours: WorkingHours) -> bool:
    """True when an event swallows the whole working day.

    The distinction the scheduling rules turn on: an all-day or day-spanning
    out-of-office makes the *entire* day unavailable, while a two-hour block
    makes only those two hours unavailable.
    """
    if event.is_all_day:
        return True
    span = event.interval
    if span is None:
        return False
    window = working_day_bounds(day, hours)
    return span.start <= window.start and span.end >= window.end


def local_dates(event: Event, hours: WorkingHours, *, limit: int = 366) -> list[date]:
    """Every local date an event touches, not merely the one it starts on.

    A week's holiday is *one* event spanning five days. Grouping events by their
    start date puts it on Monday alone and leaves Tuesday through Friday reading
    as available — which is the single most damaging thing a calendar tool can
    get wrong, because the output is a confident invitation to schedule over
    someone's leave.

    The end is treated as exclusive, matching how Graph represents an all-day
    event: 3 August 00:00 to 4 August 00:00 is one day, not two.
    """
    if event.start is None or event.end is None:
        return []
    first = hours.local_date(event.start)
    last_moment = max(event.end - timedelta(microseconds=1), event.start)
    last = hours.local_date(last_moment)
    days: list[date] = []
    cursor = first
    while cursor <= last and len(days) < limit:
        days.append(cursor)
        cursor += timedelta(days=1)
    return days


def events_by_local_day(events: Iterable[Event], hours: WorkingHours,
                        *, limit: int = 366) -> dict[date, list[Event]]:
    """Group events under every local date they touch.

    Use this rather than bucketing by ``local_date(event.start)``. Sorted values,
    so a report built from it is reproducible.
    """
    grouped: dict[date, list[Event]] = defaultdict(list)
    for event in events:
        for day in local_dates(event, hours, limit=limit):
            grouped[day].append(event)
    return {day: sorted(items, key=lambda e: (e.start or datetime.max.replace(tzinfo=timezone.utc),
                                              e.subject, e.event_id))
            for day, items in sorted(grouped.items())}


def merge_intervals(intervals: Iterable[Interval]) -> list[Interval]:
    """Union of overlapping or touching spans, in order."""
    ordered = sorted(intervals, key=lambda i: (i.start, i.end))
    merged: list[Interval] = []
    for span in ordered:
        if merged and span.start <= merged[-1].end:
            if span.end > merged[-1].end:
                merged[-1] = Interval(merged[-1].start, span.end)
        else:
            merged.append(span)
    return merged


def busy_intervals(events: Sequence[Event], *, include_tentative: bool = False) -> list[Interval]:
    """Merged spans where the calendar is not available.

    ``include_tentative`` is a caller decision on purpose: an unresolved event is
    an open question, and a library that silently answered it either way would be
    making a scheduling judgment on someone's behalf.
    """
    spans = []
    for event in events:
        if include_tentative:
            if not event.may_block_time:
                continue
        elif not event.blocks_time:
            continue
        span = event.interval
        if span and span.minutes > 0:
            spans.append(span)
    return merge_intervals(spans)


def free_gaps(window: Interval, busy: Sequence[Interval]) -> list[Interval]:
    """The unclaimed spans inside ``window``, given merged busy spans."""
    gaps: list[Interval] = []
    cursor = window.start
    for span in merge_intervals(busy):
        if span.end <= window.start or span.start >= window.end:
            continue
        if span.start > cursor:
            gaps.append(Interval(cursor, min(span.start, window.end)))
        cursor = max(cursor, span.end)
        if cursor >= window.end:
            break
    if cursor < window.end:
        gaps.append(Interval(cursor, window.end))
    return [g for g in gaps if g.minutes > 0]


def parse_availability_view(view: str, start: datetime, interval_minutes: int) -> list[tuple[Interval, str]]:
    """Expand a Graph availabilityView digit string into labelled spans."""
    spans: list[tuple[Interval, str]] = []
    for index, digit in enumerate(str(view or "")):
        label = AVAILABILITY_LEGEND.get(digit)
        if label is None:
            raise EvidenceError(f"availabilityView contains an unknown state {digit!r}")
        begin = start + timedelta(minutes=index * interval_minutes)
        spans.append((Interval(begin, begin + timedelta(minutes=interval_minutes)), label))
    return spans


# --- loading ---------------------------------------------------------------

RESPONSE_UNKNOWN = "unknown"

_ATTENDEE_KIND = {"required": "required", "optional": "optional", "resource": "resource"}


def _attendees(raw: Any) -> list[Attendee]:
    """Read attendees from either the Graph shape or the flatter export shape.

    Graph nests an ``emailAddress`` object and a ``status`` object. A
    `workiq_list_events` export flattens them to ``{email, name, status}``.
    """
    out: list[Attendee] = []
    if not isinstance(raw, list):
        return out
    for item in raw:
        if isinstance(item, str):
            out.append(Attendee(email=item.strip().lower(), response=RESPONSE_UNKNOWN))
            continue
        if not isinstance(item, dict):
            continue
        address = item.get("emailAddress") if isinstance(item.get("emailAddress"), dict) else {}
        status = item.get("status") if isinstance(item.get("status"), dict) else {}
        response = (status.get("response")
                    or (item.get("status") if isinstance(item.get("status"), str) else None)
                    or item.get("response"))
        out.append(Attendee(
            name=str(address.get("name") or item.get("name") or "").strip(),
            email=str(address.get("address") or item.get("email") or "").strip().lower(),
            kind=_ATTENDEE_KIND.get(_norm(item.get("type")), "required"),
            response=str(response or RESPONSE_UNKNOWN).strip() or RESPONSE_UNKNOWN,
        ))
    return out


def _organizer(raw: Any) -> str:
    """The organizer, as an address when there is one and a name when there is not."""
    if isinstance(raw, dict):
        address = raw.get("emailAddress") if isinstance(raw.get("emailAddress"), dict) else {}
        return str(address.get("address") or address.get("name")
                   or raw.get("email") or raw.get("name") or "").strip().lower()
    if isinstance(raw, str):
        return raw.strip().lower()
    return ""


def _body_preview(item: dict[str, Any]) -> str:
    """Whatever the event says about itself, from any of the export shapes.

    Graph calls it ``bodyPreview``; a `workiq_list_events` export calls it
    ``preview``. Reading only the first made every meeting in a real export look
    as though it had no agenda, which fired the agenda findings on all of them.
    """
    for key in ("bodyPreview", "preview", "body_preview"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    body = item.get("body")
    if isinstance(body, dict):
        content = body.get("content")
        if isinstance(content, str):
            return re.sub(r"<[^>]+>", " ", content).strip()
    if isinstance(body, str):
        return body.strip()
    return ""


def response_coverage(events: Iterable[Event]) -> float:
    """Share of events whose own response is actually recorded, 0.0 to 1.0.

    An export can omit response data entirely — `workiq_list_events` does. Every
    finding that reasons about who accepted then has nothing to reason from, and
    an engine that does not check this will either report every meeting as
    unanswered or report every attendee as passive. Both are artefacts of the
    export, not facts about the calendar.
    """
    events = list(events)
    if not events:
        return 0.0
    return sum(1 for e in events if e.response_known) / len(events)


def attendee_response_coverage(events: Iterable[Event]) -> float:
    """Share of attendees across all events whose response is recorded."""
    total = known = 0
    for event in events:
        for attendee in event.attendees:
            total += 1
            if _norm(attendee.response) != RESPONSE_UNKNOWN:
                known += 1
    return (known / total) if total else 0.0


def _event_from_graph(item: dict[str, Any], *, me: str, zone_offsets: dict[str, int] | None,
                      default_zone: str = "") -> Event:
    organizer = _organizer(item.get("organizer"))

    location = ""
    loc = item.get("location")
    if isinstance(loc, dict):
        location = str(loc.get("displayName") or "").strip()
    elif isinstance(loc, str):
        location = loc.strip()

    # An export that carries no response information at all is not the same as
    # one saying you never answered. Defaulting to "none" would mark every event
    # unresolved, which reads as "you have not answered a single invitation" and
    # simultaneously empties the busy calendar. Unknown stays unknown.
    response = item.get("responseStatus")
    if isinstance(response, dict):
        my_response = str(response.get("response") or RESPONSE_UNKNOWN).strip() or RESPONSE_UNKNOWN
    elif isinstance(response, str) and response.strip():
        my_response = response.strip()
    else:
        my_response = RESPONSE_UNKNOWN

    recurrence = item.get("recurrence") if isinstance(item.get("recurrence"), dict) else {}
    start_raw, end_raw = item.get("start"), item.get("end")

    # The zone may be nested in the time, or a sibling of it. Both are real.
    zone = str(item.get("timeZone") or item.get("timezone") or default_zone or "").strip()
    if isinstance(start_raw, dict):
        zone = str(start_raw.get("timeZone") or zone).strip()

    is_all_day = bool(item.get("isAllDay"))
    event = Event(
        subject=str(item.get("subject") or "").strip(),
        start=to_utc(start_raw, zone_offsets=zone_offsets, default_zone=zone,
                     field_name="event start"),
        end=to_utc(end_raw, zone_offsets=zone_offsets, default_zone=zone,
                   field_name="event end"),
        is_all_day=is_all_day,
        show_as=str(item.get("showAs") or ("oof" if is_all_day else "busy")).strip() or "busy",
        sensitivity=str(item.get("sensitivity") or "normal").strip() or "normal",
        is_cancelled=bool(item.get("isCancelled")),
        organizer=organizer,
        is_organizer=bool(item.get("isOrganizer")) or (bool(me) and organizer == me.lower()),
        my_response=my_response,
        attendees=_attendees(item.get("attendees")),
        location=location,
        is_online=bool(item.get("isOnlineMeeting")),
        series_id=str(item.get("seriesMasterId") or "").strip(),
        is_recurring=bool(recurrence) or bool(item.get("seriesMasterId")),
        recurrence=recurrence,
        categories=[str(c) for c in item.get("categories", []) if isinstance(c, str)],
        event_id=str(item.get("id") or "").strip(),
        raw_time_zone=zone,
        body_preview=_body_preview(item),
        # Whether the export carried a body field at all. An empty body means
        # "no agenda"; an absent field means "this export does not tell you",
        # and the two must not produce the same finding.
        body_field_present=any(k in item for k in
                               ("bodyPreview", "preview", "body", "body_preview")),
    )
    return event


def load_events(path: str, *, me: str = "", zone_offsets: dict[str, int] | None = None) -> list[Event]:
    """Read an exported calendar into normalized events, sorted by start.

    Accepts a bare list, or an object wrapping one under ``events``/``value``/
    ``items`` — which covers what ``workiq_list_events`` returns and what a
    Graph response looks like when pasted whole. A ``timeZone`` on the wrapper
    applies to every event that does not carry its own.
    """
    payload = read_json(path)
    default_zone = ""
    if isinstance(payload, dict):
        default_zone = str(payload.get("timeZone") or payload.get("timezone") or "").strip()
        for key in ("events", "value", "items", "calendarView"):
            if isinstance(payload.get(key), list):
                payload = payload[key]
                break
        else:
            payload = [payload]
    if not isinstance(payload, list):
        raise EvidenceError("the calendar export must be a list of events")

    events: list[Event] = []
    for index, item in enumerate(payload, start=1):
        if not isinstance(item, dict):
            raise EvidenceError(f"event {index} is not a JSON object")
        events.append(_event_from_graph(item, me=me, zone_offsets=zone_offsets,
                                        default_zone=default_zone))
    if not events:
        raise EvidenceError(f"no events found in {path}")
    events.sort(key=lambda e: (e.start or datetime.max.replace(tzinfo=timezone.utc),
                               e.subject, e.event_id))
    return events


def parse_zone_offsets(values: Iterable[str] | None) -> dict[str, int]:
    """Parse ``--zone-offset "Eastern Standard Time=-240"`` arguments."""
    offsets: dict[str, int] = {}
    for entry in values or []:
        name, sep, minutes = str(entry).rpartition("=")
        if not sep or not name.strip():
            raise EvidenceError(f"--zone-offset must look like \"Zone Name=-240\", got {entry!r}")
        try:
            offsets[name.strip()] = int(minutes)
        except ValueError as exc:
            raise EvidenceError(f"--zone-offset minutes must be a whole number: {entry!r}") from exc
    return offsets
