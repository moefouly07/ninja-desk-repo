"""Time and calendar helpers.

Every time inside the engine is an aware datetime. Bars arrive in UTC from
Webull; desk rules are written in New York time; Bob reads Cairo time.
"""
from __future__ import annotations

import datetime as dt
import re
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
CAIRO = ZoneInfo("Africa/Cairo")
UTC = dt.timezone.utc

_OFFSET = re.compile(r"([+-]\d{2})(\d{2})$")


def parse_ts(value) -> dt.datetime:
    """Webull time ('2026-12-18T20:45:00.000+0000'), ISO text or epoch ms -> aware UTC."""
    if isinstance(value, (int, float)):
        return dt.datetime.fromtimestamp(value / 1000.0, tz=UTC)
    s = str(value).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    s = _OFFSET.sub(r"\1:\2", s)
    t = dt.datetime.fromisoformat(s)
    if t.tzinfo is None:
        t = t.replace(tzinfo=ET)
    return t.astimezone(UTC)


def hm(text: str) -> dt.time:
    h, m = text.split(":")
    return dt.time(int(h), int(m))


def et_dt(day: dt.date, t: dt.time) -> dt.datetime:
    return dt.datetime.combine(day, t, tzinfo=ET)


def bob_time(t: dt.datetime) -> str:
    """Cairo 12-hour clock with ص/م, English digits (desk house style)."""
    c = t.astimezone(CAIRO)
    h = c.hour % 12 or 12
    return f"{h}:{c.minute:02d} {'ص' if c.hour < 12 else 'م'}"


def et_label(t: dt.datetime) -> str:
    e = t.astimezone(ET)
    return f"{e.hour:02d}:{e.minute:02d} ET"


class Calendar:
    """NYSE trading days, from the holiday / early-close lists in config.json."""

    def __init__(self, cfg: dict):
        cal = cfg.get("calendar", {})
        self.holidays = {dt.date.fromisoformat(x) for x in cal.get("holidays", [])}
        self.early = {dt.date.fromisoformat(x) for x in cal.get("early_close_13", [])}
        s = cfg["session"]
        self.open_t = hm(s["open"])
        self.close_t = hm(s["close"])
        self.early_t = hm(s.get("early_close", "13:00"))
        self.covered_years = {d.year for d in self.holidays}

    def is_trading_day(self, d: dt.date) -> bool:
        return d.weekday() < 5 and d not in self.holidays

    def close_time(self, d: dt.date) -> dt.time:
        return self.early_t if d in self.early else self.close_t

    def session(self, d: dt.date) -> tuple[dt.datetime, dt.datetime]:
        return et_dt(d, self.open_t), et_dt(d, self.close_time(d))

    def prev_trading_day(self, d: dt.date) -> dt.date:
        x = d - dt.timedelta(days=1)
        while not self.is_trading_day(x):
            x -= dt.timedelta(days=1)
        return x

    def next_trading_day(self, d: dt.date) -> dt.date:
        x = d + dt.timedelta(days=1)
        while not self.is_trading_day(x):
            x += dt.timedelta(days=1)
        return x

    def knows(self, d: dt.date) -> bool:
        """False when the holiday list does not cover this year (update config)."""
        return d.year in self.covered_years
