"""Tests for the shared library.

The cases that matter are the three rules the whole pack turns on: an
out-of-office block that swallows a day is not the same as one that swallows an
afternoon; an unaccepted meeting is neither free nor busy; and a time zone is
never guessed. A defect in any of those is a defect in eight skills at once, and
the visible symptom is a tool that proposes something rude.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import pytest

from scoutkit import (
    Attendee,
    EvidenceError,
    Interval,
    WorkingHours,
    busy_intervals,
    covers_working_day,
    free_gaps,
    load_events,
    merge_intervals,
    parse_availability_view,
    parse_zone_offsets,
    pseudonym,
    redact_identities,
    to_utc,
    working_day_bounds,
)

UTC = timezone.utc
MONDAY = date(2026, 8, 3)
HOURS = WorkingHours(start_hour=9.0, end_hour=17.0, utc_offset_minutes=0)


def at(hour: float, day: date = MONDAY) -> datetime:
    return datetime.combine(day, datetime.min.time(), tzinfo=UTC) + timedelta(hours=hour)


def span(start: float, end: float, day: date = MONDAY) -> Interval:
    return Interval(at(start, day), at(end, day))


# --- time zones: never guessed ---------------------------------------------

def test_an_iso_offset_is_exact():
    assert to_utc("2026-08-03T09:00:00-04:00") == datetime(2026, 8, 3, 13, 0, tzinfo=UTC)


def test_a_utc_graph_pair_is_exact():
    assert to_utc({"dateTime": "2026-08-03T09:00:00", "timeZone": "UTC"}) == at(9)


@pytest.mark.parametrize("zone", ["Eastern Standard Time", "America/New_York", "Romance Standard Time"])
def test_a_named_zone_without_an_offset_is_refused(zone):
    """Guessing would move every event by hours, and by a different number across a DST boundary."""
    with pytest.raises(EvidenceError) as exc:
        to_utc({"dateTime": "2026-08-03T09:00:00", "timeZone": zone})
    assert "--zone-offset" in str(exc.value), "the refusal must say how to fix it"


def test_a_named_zone_with_a_supplied_offset_is_accepted():
    got = to_utc({"dateTime": "2026-08-03T09:00:00", "timeZone": "Eastern Standard Time"},
                 zone_offsets={"Eastern Standard Time": -240})
    assert got == datetime(2026, 8, 3, 13, 0, tzinfo=UTC)


def test_zone_offset_arguments_parse():
    assert parse_zone_offsets(["Eastern Standard Time=-240", "India=330"]) == {
        "Eastern Standard Time": -240, "India": 330}


@pytest.mark.parametrize("bad", ["no-equals-sign", "Zone=abc"])
def test_a_malformed_zone_offset_is_refused(bad):
    with pytest.raises(EvidenceError):
        parse_zone_offsets([bad])


def test_a_missing_time_is_an_evidence_error():
    with pytest.raises(EvidenceError):
        to_utc(None)


# --- out of office: the whole-day distinction ------------------------------

def test_an_all_day_event_covers_the_working_day(event):
    e = load_events_from([event("Vacation", all_day=True, start=0, end=24, show_as="oof")])[0]
    assert e.is_out_of_office
    assert covers_working_day(e, MONDAY, HOURS)


def test_an_afternoon_block_does_not_cover_the_working_day(event):
    e = load_events_from([event("Dentist", start=14, end=16, show_as="oof")])[0]
    assert e.is_out_of_office
    assert not covers_working_day(e, MONDAY, HOURS)


def test_a_block_spanning_the_whole_window_covers_it(event):
    e = load_events_from([event("Offsite", start=8, end=18, show_as="oof")])[0]
    assert covers_working_day(e, MONDAY, HOURS)


def test_working_day_bounds_respect_the_offset():
    eastern = WorkingHours(start_hour=9.0, end_hour=17.0, utc_offset_minutes=-240)
    window = working_day_bounds(MONDAY, eastern)
    assert window.start == datetime(2026, 8, 3, 13, 0, tzinfo=UTC)
    assert window.end == datetime(2026, 8, 3, 21, 0, tzinfo=UTC)


# --- tentative and unresolved ----------------------------------------------

def test_an_unaccepted_invitation_is_unresolved(event):
    e = load_events_from([event("Maybe", response="notResponded")])[0]
    assert e.is_unresolved


def test_a_tentatively_accepted_invitation_is_unresolved(event):
    e = load_events_from([event("Maybe", response="tentativelyAccepted")])[0]
    assert e.is_unresolved and e.is_tentative


def test_an_accepted_invitation_is_resolved(event):
    assert not load_events_from([event("Yes", response="accepted")])[0].is_unresolved


def test_the_organizer_is_never_unresolved(event):
    e = load_events_from([event("Mine", is_organizer=True, response="organizer")])[0]
    assert not e.is_unresolved


def test_a_declined_event_does_not_block_time(event):
    assert not load_events_from([event("No", response="declined")])[0].blocks_time


def test_a_cancelled_event_does_not_block_time(event):
    assert not load_events_from([event("Gone", cancelled=True)])[0].blocks_time


def test_a_free_event_does_not_block_time(event):
    assert not load_events_from([event("FYI", show_as="free")])[0].blocks_time


def test_tentative_time_is_excluded_unless_asked_for(event):
    events = load_events_from([
        event("Firm", start=9, end=10),
        event("Maybe", start=11, end=12, show_as="tentative"),
    ])
    assert sum(i.minutes for i in busy_intervals(events)) == 60
    assert sum(i.minutes for i in busy_intervals(events, include_tentative=True)) == 120


# --- intervals --------------------------------------------------------------

def test_merge_joins_overlapping_and_touching_spans():
    merged = merge_intervals([span(9, 10), span(10, 11), span(13, 14)])
    assert [(i.start.hour, i.end.hour) for i in merged] == [(9, 11), (13, 14)]


def test_merge_is_order_independent():
    a = merge_intervals([span(13, 14), span(9, 10), span(9.5, 11)])
    b = merge_intervals([span(9.5, 11), span(9, 10), span(13, 14)])
    assert a == b


def test_free_gaps_finds_the_unclaimed_time():
    gaps = free_gaps(span(9, 17), [span(10, 11), span(14, 15)])
    assert [(g.start.hour, g.end.hour) for g in gaps] == [(9, 10), (11, 14), (15, 17)]


def test_free_gaps_with_nothing_booked_is_the_whole_window():
    assert [g.minutes for g in free_gaps(span(9, 17), [])] == [480]


def test_free_gaps_with_a_full_day_booked_is_empty():
    assert free_gaps(span(9, 17), [span(8, 18)]) == []


def test_a_span_outside_the_window_is_ignored():
    gaps = free_gaps(span(9, 17), [span(18, 19)])
    assert [g.minutes for g in gaps] == [480]


def test_overlap_minutes():
    assert span(9, 11).overlap_minutes(span(10, 12)) == 60
    assert span(9, 10).overlap_minutes(span(11, 12)) == 0


# --- availabilityView -------------------------------------------------------

def test_availability_view_expands_with_the_documented_legend():
    spans = parse_availability_view("0123", at(9), 30)
    assert [label for _, label in spans] == ["free", "tentative", "busy", "outOfOffice"]
    assert spans[0][0].start == at(9)
    assert spans[3][0].end == at(11)


def test_an_unknown_availability_state_is_refused():
    with pytest.raises(EvidenceError):
        parse_availability_view("09", at(9), 30)


# --- loading ----------------------------------------------------------------

def test_events_load_sorted_by_start(event, calendar):
    events = load_events(calendar([
        event("Late", start=15, end=16),
        event("Early", start=9, end=10),
    ]))
    assert [e.subject for e in events] == ["Early", "Late"]


def test_attendee_kinds_and_responses_are_read(event, calendar):
    events = load_events(calendar([event("Sync", attendees=[
        {"email": "a@example.test", "kind": "required", "response": "accepted"},
        {"email": "b@example.test", "kind": "optional", "response": "none"},
        {"email": "room@example.test", "kind": "resource", "response": "accepted"},
    ])]))
    a, b, room = events[0].attendees
    assert (a.kind, a.resolved) == ("required", True)
    assert (b.kind, b.resolved) == ("optional", False)
    assert room.kind == "resource"
    assert len(events[0].required_attendees) == 1


def test_a_two_person_meeting_is_one_to_one(event, calendar):
    events = load_events(calendar([event("1:1", attendees=[
        "me@example.test", "them@example.test", {"email": "room@example.test", "kind": "resource"},
    ])]))
    assert events[0].is_one_to_one


def test_an_empty_export_is_an_evidence_error(write):
    with pytest.raises(EvidenceError):
        load_events(str(write("cal.json", json.dumps({"events": []}))))


def test_a_non_list_export_is_an_evidence_error(write):
    with pytest.raises(EvidenceError):
        load_events(str(write("cal.json", json.dumps({"events": "nope"}))))


def test_a_non_object_event_is_an_evidence_error(write):
    with pytest.raises(EvidenceError):
        load_events(str(write("cal.json", json.dumps({"events": ["a string"]}))))


def test_a_bare_list_export_loads(write, event):
    path = write("cal.json", json.dumps([event("Solo")]))
    assert len(load_events(str(path))) == 1


def test_a_graph_value_wrapper_loads(write, event):
    path = write("cal.json", json.dumps({"value": [event("Solo")]}))
    assert len(load_events(str(path))) == 1


# --- identity pseudonyms ----------------------------------------------------

def test_a_pseudonym_is_stable():
    assert pseudonym("alex@example.test") == pseudonym("ALEX@example.test")


def test_different_people_get_different_pseudonyms():
    assert pseudonym("alex@example.test") != pseudonym("dana@example.test")


def test_a_pseudonym_does_not_contain_the_address():
    label = pseudonym("alex@example.test")
    assert "alex" not in label.lower() and "@" not in label


def test_redacting_identities_keeps_the_sentence_readable():
    text = "alex@example.test declined; dana@example.test accepted"
    cleaned = redact_identities(text)
    assert "@example.test" not in cleaned
    assert "declined" in cleaned and "accepted" in cleaned


def test_redacting_identities_is_consistent_within_a_report():
    text = "alex@example.test met alex@example.test again"
    cleaned = redact_identities(text)
    labels = {w for w in cleaned.split() if w.startswith("Person-")}
    assert len(labels) == 1, "the same person must get one label"


# --- helper -----------------------------------------------------------------

def load_events_from(items):
    """Load built events without touching disk, via a temp file the fixture wrote."""
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "cal.json"
        path.write_text(json.dumps({"events": items}), encoding="utf-8")
        return load_events(str(path))


def test_a_busy_event_you_never_accepted_is_not_counted_as_firm(event):
    """Unresolved is not busy. Counting it as firm hides time you may have."""
    events = load_events_from([event("Invited", start=9, end=10, response="notResponded")])
    assert sum(i.minutes for i in busy_intervals(events)) == 0
    assert sum(i.minutes for i in busy_intervals(events, include_tentative=True)) == 60


def test_a_declined_event_is_free_in_both_readings(event):
    events = load_events_from([event("No thanks", start=9, end=10, response="declined")])
    assert busy_intervals(events) == []
    assert busy_intervals(events, include_tentative=True) == []


def test_out_of_office_counts_as_busy(event):
    events = load_events_from([event("Vacation", start=9, end=17, show_as="oof")])
    assert sum(i.minutes for i in busy_intervals(events)) == 480


# --- attendee commitment ----------------------------------------------------
#
# Found because two engines independently wrote the same workaround: the
# organizer's own seat is reported by Graph with response "organizer", and
# treating that as undecided undercounts every head count in the pack.

def test_the_organizer_seat_counts_as_a_firm_head(event, calendar):
    events = load_events(calendar([event("Review", attendees=[
        {"email": "boss@example.test", "response": "organizer"},
        {"email": "me@example.test", "response": "accepted"},
        {"email": "maybe@example.test", "response": "notResponded"},
        {"email": "no@example.test", "response": "declined"},
    ])]))
    by_email = {a.email: a for a in events[0].attendees}
    assert by_email["boss@example.test"].resolved is True
    assert by_email["boss@example.test"].attending is True


@pytest.mark.parametrize("response,resolved,attending", [
    ("accepted", True, True),
    ("organizer", True, True),
    ("declined", True, False),
    ("tentativelyAccepted", False, False),
    ("notResponded", False, False),
    ("none", False, False),
])
def test_attendee_commitment_states(event, calendar, response, resolved, attending):
    events = load_events(calendar([event("X", attendees=[
        {"email": "a@example.test", "response": response}])]))
    attendee = events[0].attendees[0]
    assert attendee.resolved is resolved
    assert attendee.attending is attending


# --- multi-day events -------------------------------------------------------
#
# The most damaging thing a calendar tool can get wrong. A week's leave is ONE
# event spanning five days; bucketing events by their start date marked only
# Monday and left Tuesday to Friday reading as available. Every day-based engine
# in the pack had inherited the pattern from the reference engine.

from datetime import timedelta  # noqa: E402

from scoutkit import events_by_local_day, local_dates  # noqa: E402


def _vacation(event, days: int = 5):
    return event("Annual leave", day="2026-08-03", start=0, end=24 * days,
                 all_day=True, show_as="oof")


def test_local_dates_covers_every_day_a_multi_day_event_touches(event, calendar):
    events = load_events(calendar([_vacation(event, days=5)]))
    got = local_dates(events[0], HOURS)
    assert [d.isoformat() for d in got] == [
        "2026-08-03", "2026-08-04", "2026-08-05", "2026-08-06", "2026-08-07"]


def test_an_all_day_event_ending_at_midnight_is_one_day(event, calendar):
    """Graph's end is exclusive: 3 Aug 00:00 to 4 Aug 00:00 is one day."""
    events = load_events(calendar([event("Day off", day="2026-08-03", start=0, end=24,
                                         all_day=True, show_as="oof")]))
    assert [d.isoformat() for d in local_dates(events[0], HOURS)] == ["2026-08-03"]


def test_a_normal_meeting_touches_one_day(event, calendar):
    events = load_events(calendar([event("Sync", start=9, end=10)]))
    assert len(local_dates(events[0], HOURS)) == 1


def test_a_meeting_crossing_midnight_touches_two_days(event, calendar):
    events = load_events(calendar([event("Late call", start=23, end=24.5)]))
    assert [d.isoformat() for d in local_dates(events[0], HOURS)] == ["2026-08-03", "2026-08-04"]


def test_grouping_puts_a_multi_day_event_on_every_day(event, calendar):
    events = load_events(calendar([
        _vacation(event, days=5),
        event("Midweek sync", day="2026-08-05", start=10, end=11),
    ]))
    grouped = events_by_local_day(events, HOURS)
    assert len(grouped) == 5
    wednesday = grouped[date(2026, 8, 5)]
    assert {e.subject for e in wednesday} == {"Annual leave", "Midweek sync"}


def test_every_day_of_a_multi_day_oof_is_covered(event, calendar):
    events = load_events(calendar([_vacation(event, days=5)]))
    leave = events[0]
    grouped = events_by_local_day(events, HOURS)
    assert all(covers_working_day(leave, day, HOURS) for day in grouped)


def test_the_expansion_is_bounded(event, calendar):
    """A mis-entered multi-year event must not expand without limit."""
    events = load_events(calendar([event("Sabbatical", day="2026-08-03", start=0,
                                         end=24 * 900, all_day=True, show_as="oof")]))
    assert len(local_dates(events[0], HOURS, limit=366)) == 366


# --- pack contract ---------------------------------------------------------
#
# Everything below verifies the pack holds together. `build_standalone.py`
# replaces this last test with a single-repo equivalent when it vendors the
# suite, so keep it last and keep its name stable.

import json as _json  # noqa: E402
import re as _re  # noqa: E402
from pathlib import Path as _Path  # noqa: E402

ROOT = _Path(__file__).resolve().parents[1]

EXPECTED_SKILLS = {
    "calendar-defrag", "day-close-ledger", "focus-shield", "meeting-cost-meter",
    "recurrence-auditor", "timezone-broker", "travel-buffer", "week-ahead-preview",
}


def test_skill_manifest_is_wellformed():
    """This standalone repo declares an engine, a template, and a test file that exist."""
    manifest = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["name"] == ROOT.name or manifest["name"] == MANIFEST_SLUG
    assert manifest["network_required"] is False
    assert manifest["cloud_writes"] is False
    assert manifest["sends_messages"] is False
    for key in ("engine", "template", "tests"):
        assert (ROOT / manifest[key]).is_file(), f"missing {key} -> {manifest[key]}"
    for name in ("SKILL.md", "skill.yaml", "README.md", "setup.md"):
        assert (ROOT / name).is_file(), f"missing {name}"
    assert (ROOT / manifest["schemas"]["output"]).is_file(), "vendored schema is missing"


def test_catalog_preview_assets_exist():
    """The catalog card image and its editable source both ship with the repo."""
    for asset in ("screenshots/preview.png", "screenshots/preview.svg"):
        path = ROOT / asset
        assert path.is_file(), f"missing catalog asset: {asset}"
        assert path.stat().st_size > 0, f"empty catalog asset: {asset}"


def test_vendored_library_is_complete():
    """Every scoutkit module the engines rely on is present in this repo."""
    lib = ROOT / "lib" / "scoutkit"
    for module in ("__init__.py", "cli.py", "findings.py", "hashing.py", "io.py", "render.py"):
        assert (lib / module).is_file(), f"vendored scoutkit is missing {module}"
