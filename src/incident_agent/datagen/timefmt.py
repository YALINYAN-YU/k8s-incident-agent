"""Mixed timestamp formats, per source. All inputs are tz-aware datetimes.

Formats without sub-second precision truncate; `naive` is UTC with no zone marker and
`iso_offset` is rendered in a fixed -08:00 zone, so a parser has to cope with both.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_LOCAL = timezone(timedelta(hours=-8))


def _iso_z(d: datetime) -> str:
    u = d.astimezone(UTC)
    return u.strftime("%Y-%m-%dT%H:%M:%S.") + f"{u.microsecond // 1000:03d}Z"


def _iso_offset(d: datetime) -> str:
    return d.astimezone(_LOCAL).isoformat(timespec="milliseconds")


def _slash(d: datetime) -> str:
    return d.astimezone(UTC).strftime("%Y/%m/%d %H:%M:%S")


def _epoch_s(d: datetime) -> str:
    return str(int(d.timestamp()))


def _dmy_mon(d: datetime) -> str:
    u = d.astimezone(UTC)
    return f"{u:%d}/{_MONTHS[u.month - 1]}/{u:%Y}:{u:%H:%M:%S} +0000"


def _naive(d: datetime) -> str:
    return d.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S")


FORMATS: dict[str, Callable[[datetime], str]] = {
    "iso_z": _iso_z,
    "iso_offset": _iso_offset,
    "slash": _slash,
    "epoch_s": _epoch_s,
    "dmy_mon": _dmy_mon,
    "naive": _naive,
}

# (primary, secondary) per log source
SOURCE_FORMATS: dict[str, tuple[str, str]] = {
    "autoscaler": ("iso_z", "iso_offset"),
    "job_template": ("slash", "epoch_s"),
    "temporal": ("iso_z", "iso_offset"),
    "status_sync": ("dmy_mon", "naive"),
}


def format_ts(d: datetime, fmt: str) -> str:
    return FORMATS[fmt](d)
