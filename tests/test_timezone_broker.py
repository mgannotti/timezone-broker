"""Tests for timezone-broker.

The cases that matter are the ones a per-person free/busy grid hides: that no
single time is humane for everyone, that the same region absorbs the unsociable
hour every time, and that an offset was never invented from a name. The input is
a roster of people, not a calendar, so the evidence rules bite differently — a
missing offset is refused rather than guessed.
"""

from __future__ import annotations

import json

import pytest

from scoutkit.io import EvidenceError
from scoutkit.render import render_html, render_markdown
from timezone_broker import analyze

FRIDAY = "2026-08-07"
WINDOW_START = "2026-08-06"
WINDOW_END = "2026-08-10"


class Args:
    def __init__(self, **kw):
        self.input = kw.pop("input")
        self.me = kw.pop("me", "")
        self.duration = kw.pop("duration", 60)
        self.window_start = kw.pop("window_start", WINDOW_START)
        self.window_end = kw.pop("window_end", WINDOW_END)
        self.civil_start = kw.pop("civil_start", 8.0)
        self.civil_end = kw.pop("civil_end", 18.0)
        self.civil_grace = kw.pop("civil_grace", 60)
        self.max_suggestions = kw.pop("max_suggestions", 5)
        self.anonymize = kw.pop("anonymize", False)
        self.zone_offset = kw.pop("zone_offset", [])
        for k, v in kw.items():
            setattr(self, k, v)


def roster(write, attendees, busy=None, name="roster.json"):
    payload = {"attendees": attendees}
    if busy is not None:
        payload["busy"] = busy
    return str(write(name, json.dumps(payload)))


def who(name, offset, day_start=None, day_end=None, email=None):
    entry = {"name": name, "email": email or f"{name.lower()}@example.test",
             "utc_offset_minutes": offset}
    if day_start is not None:
        entry["day_start"] = day_start
    if day_end is not None:
        entry["day_end"] = day_end
    return entry


def codes(report):
    return {f.code for f in report.findings}


def by_code(report, code):
    return next(f for f in report.findings if f.code == code)


# --- the evidence rule: an offset is never guessed --------------------------

def test_a_missing_offset_is_refused_by_name(write):
    path = roster(write, [
        {"name": "Dana", "email": "dana@example.test", "utc_offset_minutes": -300},
        {"name": "Ravi", "email": "ravi@example.test"},          # no offset
    ])
    with pytest.raises(EvidenceError) as exc:
        analyze(Args(input=path))
    assert "Ravi" in str(exc.value)
    assert "utc_offset_minutes" in str(exc.value)


def test_a_non_integer_offset_is_refused(write):
    path = roster(write, [{"name": "Dana", "email": "d@example.test",
                           "utc_offset_minutes": "east"}])
    with pytest.raises(EvidenceError):
        analyze(Args(input=path))


def test_a_calendar_export_is_not_a_roster(write):
    path = str(write("cal.json", json.dumps({"events": [{"subject": "x"}]})))
    with pytest.raises(EvidenceError):
        analyze(Args(input=path))


def test_an_empty_roster_is_refused(write):
    path = roster(write, [])
    with pytest.raises(EvidenceError):
        analyze(Args(input=path))


def test_a_bad_civil_window_is_refused(write):
    path = roster(write, [who("Dana", -300)])
    with pytest.raises(EvidenceError):
        analyze(Args(input=path, civil_start=18.0, civil_end=8.0))


def test_a_bad_attendee_day_is_refused(write):
    path = roster(write, [{"name": "Dana", "email": "d@example.test",
                           "utc_offset_minutes": 0, "day_start": 17, "day_end": 9}])
    with pytest.raises(EvidenceError):
        analyze(Args(input=path))


def test_a_non_positive_duration_is_refused(write):
    path = roster(write, [who("Dana", 0)])
    with pytest.raises(EvidenceError):
        analyze(Args(input=path, duration=0))


# --- the humane-window rule -------------------------------------------------

def test_close_offsets_have_a_humane_slot(write):
    path = roster(write, [who("Ana", 0), who("Ben", 60)])
    report = analyze(Args(input=path))
    assert "TB001" not in codes(report)
    assert report.summary["all_civil_possible"] is True


def test_no_humane_slot_is_reported(write):
    path = roster(write, [who("Dana", -300), who("Mei", 480)])
    report = analyze(Args(input=path))
    assert "TB001" in codes(report)
    assert by_code(report, "TB001").severity == "high"
    assert report.summary["all_civil_possible"] is False


def test_the_same_region_pays_in_every_suggestion(write):
    """Three attendees cluster; a fourth far east is outside every best slot."""
    path = roster(write, [who("Ana", 0), who("Ben", 30), who("Cal", 60), who("Far", 720)])
    report = analyze(Args(input=path))
    assert "TB002" in codes(report)
    assert "Far" in by_code(report, "TB002").detail


def test_the_best_slot_can_miss_someone_beyond_the_grace(write):
    path = roster(write, [who("Ana", 0), who("Far", 660)])
    report = analyze(Args(input=path, civil_grace=60))
    assert "TB003" in codes(report)


def test_a_wide_spread_proposes_a_rotation(write):
    path = roster(write, [who("Dana", -300), who("Ravi", 330), who("Mei", 480)])
    report = analyze(Args(input=path))
    assert "TB004" in codes(report)
    assert len(report.sections["rotation"]) >= 2
    occurrences = [r["occurrence"] for r in report.sections["rotation"]]
    assert occurrences == sorted(occurrences)


def test_a_co_located_team_needs_no_rotation(write):
    path = roster(write, [who("Ana", 0), who("Ben", 0), who("Cal", 30)])
    report = analyze(Args(input=path))
    assert "TB001" not in codes(report)
    assert "TB004" not in codes(report)
    assert report.sections["rotation"] == []


def test_a_narrow_civil_window_dominates(write):
    path = roster(write, [who("Wide1", 0), who("Wide2", 60),
                          who("Tight", 30, day_start=10, day_end=12)])
    report = analyze(Args(input=path))
    assert "TB005" in codes(report)
    assert "Tight" in by_code(report, "TB005").locator


def test_matching_windows_are_not_flagged_as_narrow(write):
    path = roster(write, [who("Ana", 0), who("Ben", 60), who("Cal", 120)])
    report = analyze(Args(input=path))
    assert "TB005" not in codes(report)


def test_a_weekend_for_someone_is_reported(write):
    """Two colleagues far east: a Friday-evening UTC slot is already their Saturday."""
    path = roster(write, [
        {"name": "Kaito", "email": "kaito@example.test", "utc_offset_minutes": 720,
         "day_start": 6, "day_end": 10},
        {"name": "Yuki", "email": "yuki@example.test", "utc_offset_minutes": 720,
         "day_start": 6, "day_end": 10},
    ])
    report = analyze(Args(input=path, window_start=FRIDAY, window_end=FRIDAY))
    assert "TB006" in codes(report)


# --- busy data --------------------------------------------------------------

def test_partial_busy_data_is_reported(write):
    path = roster(write,
                  [who("Ana", 0), who("Ben", 60)],
                  busy=[{"email": "ana@example.test",
                         "start": "2026-08-06T09:00:00Z", "end": "2026-08-06T10:00:00Z"}])
    report = analyze(Args(input=path))
    assert "TB007" in codes(report)
    assert "Ben" in by_code(report, "TB007").evidence


def test_no_busy_data_is_not_partial_but_is_noted(write):
    path = roster(write, [who("Ana", 0), who("Ben", 60)])
    report = analyze(Args(input=path))
    assert "TB007" not in codes(report)
    assert any("No busy times" in n for n in report.notes)


def test_full_busy_data_is_not_partial(write):
    path = roster(write,
                  [who("Ana", 0), who("Ben", 60)],
                  busy=[
                      {"email": "ana@example.test",
                       "start": "2026-08-06T09:00:00Z", "end": "2026-08-06T10:00:00Z"},
                      {"email": "ben@example.test",
                       "start": "2026-08-06T09:00:00Z", "end": "2026-08-06T10:00:00Z"},
                  ])
    report = analyze(Args(input=path))
    assert "TB007" not in codes(report)


# --- time zones -------------------------------------------------------------

def test_an_unresolvable_zone_in_busy_is_refused(write):
    path = roster(write,
                  [who("Ana", 0)],
                  busy=[{"email": "ana@example.test",
                         "start": {"dateTime": "2026-08-06T09:00:00", "timeZone": "Eastern Standard Time"},
                         "end": {"dateTime": "2026-08-06T10:00:00", "timeZone": "Eastern Standard Time"}}])
    with pytest.raises(EvidenceError):
        analyze(Args(input=path))


def test_a_supplied_zone_offset_resolves_busy(write):
    path = roster(write,
                  [who("Ana", 0), who("Ben", 60)],
                  busy=[{"email": "ana@example.test",
                         "start": {"dateTime": "2026-08-06T09:00:00", "timeZone": "Eastern Standard Time"},
                         "end": {"dateTime": "2026-08-06T10:00:00", "timeZone": "Eastern Standard Time"}}])
    report = analyze(Args(input=path, zone_offset=["Eastern Standard Time=-240"]))
    assert "TB007" in codes(report)          # busy for Ana only -> partial, and it parsed


# --- privacy ----------------------------------------------------------------

def test_anonymize_removes_names_and_addresses(write):
    path = roster(write, [
        {"name": "Dana Confidential", "email": "dana@secret.example", "utc_offset_minutes": -300},
        {"name": "Mei Private", "email": "mei@secret.example", "utc_offset_minutes": 480},
    ])
    report = analyze(Args(input=path, anonymize=True))
    blob = json.dumps(report.to_dict()) + render_markdown(report, title="t") + render_html(report, title="t")
    assert "Dana Confidential" not in blob
    assert "dana@secret.example" not in blob
    assert "Mei Private" not in blob
    assert report.summary["anonymized"] is True


def test_without_anonymize_the_report_warns_before_sharing(write):
    path = roster(write, [who("Dana", -300), who("Mei", 480)])
    report = analyze(Args(input=path))
    assert any("--anonymize" in n for n in report.notes)


# --- reproducibility and the bundled template -------------------------------

def test_report_is_reproducible(write):
    path = roster(write, [who("Dana", -300), who("Ravi", 330), who("Mei", 480)])
    assert analyze(Args(input=path)).to_dict() == analyze(Args(input=path)).to_dict()


def test_the_bundled_template_runs(template):
    report = analyze(Args(input=str(template("timezone-broker", "attendees.example.json"))))
    present = codes(report)
    assert "TB001" in present
    assert "TB005" in present
    assert report.summary["attendees"] == 4


def test_offset_is_never_inferred_note_is_present(write):
    path = roster(write, [who("Dana", -300), who("Mei", 480)])
    report = analyze(Args(input=path))
    assert any("inferred" in n for n in report.notes)
