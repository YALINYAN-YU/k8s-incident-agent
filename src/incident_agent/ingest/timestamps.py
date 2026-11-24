"""Tolerant timestamp parsing for the mixed formats found in raw log lines.

Zone-less formats (`slash`, `naive`) are assumed to be UTC. Returns tz-aware UTC datetimes,
or None when no known format is found.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta, timezone

_ISO = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)")
_DMY = re.compile(r"(\d\d)/([A-Z][a-z]{2})/(\d{4}):(\d\d):(\d\d):(\d\d) ([+-])(\d\d)(\d\d)")
_SLASH = re.compile(r"^(\d{4})/(\d\d)/(\d\d) (\d\d):(\d\d):(\d\d)")
_EPOCH = re.compile(r"^(\d{9,11})\s")
_NAIVE = re.compile(r"\[(\d{4})-(\d\d)-(\d\d) (\d\d):(\d\d):(\d\d)\]")
_MONTHS = {m: i for i, m in enumerate(
    ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), 1)}


def parse_timestamp(raw: str) -> datetime | None:
    if m := _ISO.search(raw):
        return datetime.fromisoformat(m.group(0)).astimezone(UTC)
    if m := _DMY.search(raw):
        d, mon, y, hh, mm, ss, sign, oh, om = m.groups()
        if mon not in _MONTHS:
            return None
        offset = timedelta(hours=int(oh), minutes=int(om))
        tz = timezone(offset if sign == "+" else -offset)
        dt = datetime(int(y), _MONTHS[mon], int(d), int(hh), int(mm), int(ss), tzinfo=tz)
        return dt.astimezone(UTC)
    if m := _SLASH.match(raw):
        return datetime(*map(int, m.groups()), tzinfo=UTC)
    if m := _EPOCH.match(raw):
        return datetime.fromtimestamp(int(m.group(1)), tz=UTC)
    if m := _NAIVE.search(raw):
        return datetime(*map(int, m.groups()), tzinfo=UTC)
    return None
