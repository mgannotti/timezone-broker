"""Pytest configuration for Timezone Broker.

Puts the vendored shared library and the engine directory on ``sys.path`` so tests
can import by module name, and pins the clock so artifacts are byte-reproducible.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent
FROZEN_NOW = "2026-01-01T00:00:00Z"

sys.path.insert(0, str(ROOT / "lib"))
sys.path.insert(0, str(ROOT / "scripts"))

os.environ.setdefault("SCOUTKIT_NOW", FROZEN_NOW)


@pytest.fixture(scope="session")
def pack_root() -> Path:
    return ROOT


@pytest.fixture
def template(pack_root: Path):
    """Resolve a bundled example file. The slug argument is accepted and ignored:
    a standalone repo holds exactly one skill, so templates live at ``templates/``."""
    def _resolve(slug: str, filename: str) -> Path:
        path = pack_root / "templates" / filename
        assert path.is_file(), f"missing bundled template: {path}"
        return path
    return _resolve


@pytest.fixture
def write(tmp_path: Path):
    """Write a temp file and return its path."""
    def _write(name: str, content: str) -> Path:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path
    return _write


@pytest.fixture
def repo(tmp_path: Path):
    """Build a throwaway repository tree from a ``{relative path: contents}`` map."""
    def _build(files: dict[str, str], *, name: str = "sample-repo") -> Path:
        root = tmp_path / name
        for rel, content in files.items():
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        root.mkdir(parents=True, exist_ok=True)
        return root
    return _build


# --- calendar builders -----------------------------------------------------

MONDAY = "2026-08-03"          # a Monday, so weekday arithmetic is obvious


def _iso(day: str, hour: float) -> str:
    base = datetime.fromisoformat(f"{day}T00:00:00+00:00")
    return (base + timedelta(hours=hour)).isoformat().replace("+00:00", "Z")


@pytest.fixture
def event():
    """Build one Graph-shaped event. Hours are UTC floats: 9.5 is 09:30."""
    def _build(subject: str, day: str = MONDAY, start: float = 9.0, end: float = 10.0, **kw):
        attendees = []
        for entry in kw.pop("attendees", []):
            if isinstance(entry, str):
                entry = {"email": entry}
            attendees.append({
                "emailAddress": {"address": entry.get("email", ""), "name": entry.get("name", "")},
                "type": entry.get("kind", "required"),
                "status": {"response": entry.get("response", "accepted")},
            })
        item = {
            "id": kw.pop("id", f"evt-{subject.lower().replace(' ', '-')}-{day}-{start}"),
            "subject": subject,
            "start": {"dateTime": _iso(day, start), "timeZone": "UTC"},
            "end": {"dateTime": _iso(day, end), "timeZone": "UTC"},
            "isAllDay": kw.pop("all_day", False),
            "showAs": kw.pop("show_as", "busy"),
            "sensitivity": kw.pop("sensitivity", "normal"),
            "isCancelled": kw.pop("cancelled", False),
            "isOnlineMeeting": kw.pop("online", False),
            "isOrganizer": kw.pop("is_organizer", False),
            "organizer": {"emailAddress": {"address": kw.pop("organizer", "boss@example.test")}},
            "responseStatus": {"response": kw.pop("response", "accepted")},
            "attendees": attendees,
            "location": {"displayName": kw.pop("location", "")},
            "categories": kw.pop("categories", []),
            "bodyPreview": kw.pop("agenda", ""),
        }
        series = kw.pop("series_id", "")
        if series:
            item["seriesMasterId"] = series
        recurrence = kw.pop("recurrence", None)
        if recurrence:
            item["recurrence"] = recurrence
        item.update(kw)
        return item
    return _build


@pytest.fixture
def calendar(write):
    """Write a list of built events to a temp export and return its path."""
    def _build(events: list, name: str = "calendar.json") -> str:
        return str(write(name, json.dumps({"events": events}, indent=2)))
    return _build
