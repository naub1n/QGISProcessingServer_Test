"""Local time of the server (process time zone, `TZ` variable on Linux).

Dates are stored in UTC (`...Z`) so that they stay comparable across DST changes; every date
read from or shown to a client is local time.
"""

from __future__ import annotations

from datetime import datetime, timezone, tzinfo

# None = system time zone. Only overridden by tests.
_ZONE: tzinfo | None = None


def to_local(dt: datetime) -> datetime:
    return dt.astimezone(_ZONE)


def localize(dt: datetime) -> datetime:
    """Makes a date aware; a date without offset is a local wall-clock time."""
    if dt.tzinfo:
        return dt
    # With tzinfo=None, `astimezone` reads the wall-clock time in the system zone. The result is
    # in UTC because skipped/repeated hours never compare equal across zones (PEP 495).
    return dt.replace(tzinfo=_ZONE).astimezone(timezone.utc)


def parse(value: str) -> datetime:
    return localize(datetime.fromisoformat(value.strip().replace("Z", "+00:00")))


def display(stored: str | None) -> str | None:
    """Stored UTC date -> local ISO 8601 date with its offset (2026-12-01T07:00:00+01:00)."""
    return to_local(parse(stored)).isoformat(timespec="seconds") if stored else None
