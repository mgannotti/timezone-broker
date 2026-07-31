"""scoutkit — shared primitives for the Scout Calendar Ops Kit skill pack.

Every skill in this pack is a deterministic, offline analyzer: it reads an
exported calendar from disk, produces findings, and renders canonical JSON plus
human-reviewable Markdown/HTML.

Nothing here reaches a tenant, moves a meeting, sends an invitation, declines
anything, or writes to a calendar. A skill in this pack cannot change the
schedule it is describing — which is what makes it safe to run against a week
you have not read yet.
"""

from .calendar import (
    AVAILABILITY_LEGEND,
    Attendee,
    Event,
    Interval,
    WorkingHours,
    busy_intervals,
    covers_working_day,
    events_by_local_day,
    free_gaps,
    load_events,
    local_dates,
    merge_intervals,
    attendee_response_coverage,
    parse_availability_view,
    parse_zone_offsets,
    response_coverage,
    to_utc,
    working_day_bounds,
)
from .findings import Finding, Report, Severity
from .hashing import chain_digest, sha256_bytes, sha256_file, sha256_text
from .io import (
    RESULT_SCHEMA_VERSION,
    EvidenceError,
    append_jsonl,
    iter_text_files,
    read_json,
    read_jsonl,
    read_text,
    relative_label,
    write_json,
    write_text,
)
from .redaction import (
    charset_of,
    credential_spans,
    fingerprint,
    looks_like_placeholder,
    mask,
    pseudonym,
    redact_identities,
    redact_text,
    shannon_entropy,
)
from .render import render_html, render_markdown
from .text import jaccard, significant_tokens, title_case_words, truncate

__all__ = [
    "AVAILABILITY_LEGEND",
    "Attendee",
    "EvidenceError",
    "Event",
    "Finding",
    "Interval",
    "RESULT_SCHEMA_VERSION",
    "Report",
    "Severity",
    "WorkingHours",
    "append_jsonl",
    "attendee_response_coverage",
    "busy_intervals",
    "chain_digest",
    "charset_of",
    "covers_working_day",
    "credential_spans",
    "events_by_local_day",
    "fingerprint",
    "free_gaps",
    "iter_text_files",
    "jaccard",
    "load_events",
    "local_dates",
    "looks_like_placeholder",
    "mask",
    "merge_intervals",
    "parse_availability_view",
    "parse_zone_offsets",
    "pseudonym",
    "read_json",
    "response_coverage",
    "read_jsonl",
    "read_text",
    "redact_identities",
    "redact_text",
    "relative_label",
    "render_html",
    "render_markdown",
    "sha256_bytes",
    "sha256_file",
    "sha256_text",
    "shannon_entropy",
    "significant_tokens",
    "title_case_words",
    "to_utc",
    "truncate",
    "working_day_bounds",
    "write_json",
    "write_text",
]

__version__ = "1.0.0"
