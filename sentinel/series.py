"""Per-symbol bar series with causal metrics (nothing looks past `now`).

- RTH bars only, on trading days, inside the calendar session.
- vavg[i]  : average volume of the prior N RTH bars (bar i excluded) — desk rule #24.
- vslot[i] : average volume of the same 15m slot over prior sessions (shadow metric).
- atr[i]   : Wilder ATR after bar i.
- 4H buckets are built from the 15m bars: 09:30–13:30 and 13:30–close (New York),
  the same anchors as DG9 on TradingView. Webull's own M240 and Alpaca's 4Hour
  bars use other anchors, so they are not used.
"""
from __future__ import annotations

import datetime as dt
from collections import deque
from dataclasses import dataclass, field

from .data import Bar
from .timeutil import ET, Calendar, et_dt, hm

STEP = dt.timedelta(minutes=15)


@dataclass
class Bucket:
    day: dt.date
    part: int  # 0 = open..split, 1 = split..close
    i0: int
    i1: int  # bars [i0, i1)
    end: dt.datetime  # scheduled end, aware
    o: float
    h: float
    l: float
    c: float
    v: float
    n: int
    avg_vpb: float | None = None  # avg volume-per-bar of the prior N complete buckets
    avg_vpb_part: float | None = None  # same, but only buckets of the same part (time of day)
    atr: float | None = None  # Wilder ATR over 4H buckets, after this bucket

    @property
    def vpb(self) -> float:
        return self.v / self.n if self.n else 0.0


@dataclass
class Series:
    sym: str
    bars: list[Bar]
    days: list[dt.date]
    day_index: dict[dt.date, tuple[int, int]]
    vavg: list
    vslot: list
    atr: list
    prevc: list
    buckets: list[Bucket] = field(default_factory=list)

    def end(self, i: int) -> dt.datetime:
        return self.bars[i].t + STEP

    def last_i(self) -> int:
        return len(self.bars) - 1

    def prev_session_close(self, day: dt.date) -> float | None:
        rng = self.day_index.get(day)
        if not rng:
            return None
        return self.prevc[rng[0]]

    def day_pct(self, i: int) -> float | None:
        day = self.bars[i].t.astimezone(ET).date()
        pc = self.prev_session_close(day)
        if not pc:
            return None
        return (self.bars[i].c / pc - 1.0) * 100.0

    def index_at(self, t: dt.datetime) -> int | None:
        """Index of the last bar that ENDED at or before t."""
        lo, hi, ans = 0, len(self.bars) - 1, None
        while lo <= hi:
            mid = (lo + hi) // 2
            if self.bars[mid].t + STEP <= t:
                ans, lo = mid, mid + 1
            else:
                hi = mid - 1
        return ans


def prepare(sym: str, bars: list[Bar], cal: Calendar, cfg: dict, now: dt.datetime) -> Series:
    r = cfg["rules"]
    n_vol = int(r["volume_lookback_bars"])
    n_atr = int(r["atr_len"])
    n_bk = int(r["swing_vol_lookback_buckets"])
    split_t = hm(cfg["session"]["four_hour_split"])

    keep: list[Bar] = []
    for b in bars:
        if b.t + STEP > now:  # not complete at `now`: never used
            continue
        e = b.t.astimezone(ET)
        d = e.date()
        if not cal.is_trading_day(d):
            continue
        o, c = cal.session(d)
        if o <= e < c:
            keep.append(b)

    days: list[dt.date] = []
    day_index: dict[dt.date, tuple[int, int]] = {}
    for i, b in enumerate(keep):
        d = b.t.astimezone(ET).date()
        if d not in day_index:
            days.append(d)
            day_index[d] = (i, i + 1)
        else:
            day_index[d] = (day_index[d][0], i + 1)

    n = len(keep)
    prevc = [None] * n
    atr = [None] * n
    vavg = [None] * n
    vslot = [None] * n
    trs: list[float] = []
    a = None
    dq: deque = deque(maxlen=n_vol)
    for i, b in enumerate(keep):
        pc = keep[i - 1].c if i else None
        prevc[i] = pc
        tr = b.h - b.l if pc is None else max(b.h - b.l, abs(b.h - pc), abs(b.l - pc))
        if a is None:
            trs.append(tr)
            if len(trs) == n_atr:
                a = sum(trs) / n_atr
        else:
            a = (a * (n_atr - 1) + tr) / n_atr
        atr[i] = a
        if len(dq) == n_vol:
            vavg[i] = sum(dq) / n_vol
        dq.append(b.v)

    # same-slot volume, prior sessions only
    slots: dict[int, deque] = {}
    for d in days:
        i0, i1 = day_index[d]
        o, _ = cal.session(d)
        todays = []
        for i in range(i0, i1):
            k = int((keep[i].t.astimezone(ET) - o).total_seconds() // 900)
            q = slots.get(k)
            if q is not None and len(q) >= 10:
                vslot[i] = sum(q) / len(q)
            todays.append((k, keep[i].v))
        for k, v in todays:
            slots.setdefault(k, deque(maxlen=n_vol)).append(v)

    s = Series(sym, keep, days, day_index, vavg, vslot, atr, prevc)
    s.buckets = _buckets(s, cal, split_t, n_bk)
    trs, a = [], None
    for j, bk in enumerate(s.buckets):  # rule #27 asks for ATR14 on the swing timeframe
        pc = s.buckets[j - 1].c if j else None
        tr = bk.h - bk.l if pc is None else max(bk.h - bk.l, abs(bk.h - pc), abs(bk.l - pc))
        if a is None:
            trs.append(tr)
            if len(trs) == n_atr:
                a = sum(trs) / n_atr
        else:
            a = (a * (n_atr - 1) + tr) / n_atr
        bk.atr = a
    return s


def _buckets(s: Series, cal: Calendar, split_t: dt.time, n_bk: int) -> list[Bucket]:
    out: list[Bucket] = []
    for d in s.days:
        i0, i1 = s.day_index[d]
        _, close = cal.session(d)
        split = et_dt(d, split_t)
        p0 =[i for i in range(i0, i1) if s.bars[i].t.astimezone(ET) < split]
        p1 = [i for i in range(i0, i1) if s.bars[i].t.astimezone(ET) >= split]
        groups = [(0, p0, min(split, close))]
        if close > split:
            groups.append((1, p1, close))
        for part, idx, end in groups:
            if not idx:
                continue
            bs = [s.bars[i] for i in idx]
            out.append(Bucket(d, part, idx[0], idx[-1] + 1, end,
                              bs[0].o, max(b.h for b in bs), min(b.l for b in bs), bs[-1].c,
                              sum(b.v for b in bs), len(bs)))
    # rolling avg of volume-per-bar over prior complete buckets
    dq: deque = deque(maxlen=n_bk)
    by_part: dict[int, deque] = {0: deque(maxlen=n_bk), 1: deque(maxlen=n_bk)}
    for bk in out:
        if len(dq) == n_bk:
            bk.avg_vpb = sum(dq) / n_bk
        q = by_part[bk.part]
        if len(q) >= 10:
            bk.avg_vpb_part = sum(q) / len(q)
        dq.append(bk.vpb)
        q.append(bk.vpb)
    return out
