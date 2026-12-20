"""Desk event rules applied to one symbol's prepared Series.

15m scalp book (rules #14, #24, #29, #30):
  close-through = previous RTH close on one side, this completed bar's close on the
  other (outermost level if several). Volume must beat the prior-20 RTH average.
  Bars starting before 10:00 ET are PRELIMINARY; the next bar's close decides.
  A level that failed in the current or prior session is a retest, never a fire.
  One fire per level and direction per session. After 12:00 ET a 15m
  close-through is swing-building material, not an instant alert (rule #22).
4H + daily swing book (rules #24, #26):
  4H buckets 09:30–13:30 / 13:30–close built from 15m bars; volume per bar must
  beat the prior-20 buckets; daily confirmation is provisional intraday and
  official at the close.
"""
from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass, field

from .data import Level
from .series import STEP, Series
from .timeutil import ET, et_dt, hm


@dataclass
class Event:
    sym: str
    kind: str
    dir: int
    level: float
    lname: str
    t_end: dt.datetime
    price: float
    book: str = "scalp"
    vr: float | None = None
    vr_slot: float | None = None
    atr: float | None = None
    dist_atr: float | None = None
    range_atr: float | None = None
    grade: str | None = None
    reason: str = ""
    idx_dir: int = 0
    rs: float | None = None
    rs_vs: str = ""
    day_pct: float | None = None
    prov: bool = False
    ref: str = ""
    bar_start: dt.datetime | None = None
    i: int = -1
    extra: dict = field(default_factory=dict)

    def key(self) -> str:
        return f"{self.sym}|{self.kind}|{self.level:.4f}|{self.dir}|{self.t_end.isoformat()}"

    def to_json(self) -> dict:
        d = {k: v for k, v in self.__dict__.items() if k not in ("extra",)}
        d["t_end"] = self.t_end.isoformat()
        d["bar_start"] = self.bar_start.isoformat() if self.bar_start else None
        for k in ("vr", "vr_slot", "atr", "dist_atr", "range_atr", "rs", "day_pct"):
            if d[k] is not None:
                d[k] = round(d[k], 4)
        d["extra"] = self.extra
        d["key"] = self.key()
        return d


@dataclass
class Ctx:
    cfg: dict
    now: dt.datetime
    day: dt.date
    session_open: dt.datetime
    session_close: dt.datetime
    idx_dir: object  # (t_end, sym) -> -1 / 0 / +1
    bench_pct: object  # (sym, t_end) -> (benchmark name, day % or None)


AR_REASON = {
    "near": "الإغلاق قريب من المستوى",
    "small": "شمعة صغيرة",
    "vol": "الفوليوم على الحد",
    "against": "عكس اتجاه SPY/QQQ",
    "opening": "أول 30 دقيقة",
}


def grade(cfg: dict, dist, rng, vr, idx_dir: int, d: int, opening: bool) -> tuple[str, str]:
    """Rule #27 (desk's A/B/C). Thresholds live in config.json -> rules.grade."""
    g = cfg["rules"]["grade"]
    against = idx_dir == -d
    weak = []
    if dist is None or dist < g["weak_dist_atr"]:
        weak.append("near")
    if rng is None or rng < g["weak_range_atr"]:
        weak.append("small")
    if vr is None or vr < g["weak_vol"]:
        weak.append("vol")
    if against:
        weak.append("against")
    if opening:
        weak.append("opening")
    if weak:
        return "C", "، ".join(AR_REASON[w] for w in weak)
    if (dist >= g["a_dist_atr"] and rng >= g["a_range_atr"] and vr >= g["a_vol"]
            and idx_dir == d):
        return "A", "حاسم: بعيد عن المستوى وفوليوم عالي ومع السوق"
    return "B", "كسر عادي"


def _mk(S: Series, i: int, kind: str, d: int, L: Level, ctx: Ctx, opening: bool = False) -> Event:
    b = S.bars[i]
    t_end = b.t + STEP
    atr = S.atr[i]
    vr = b.v / S.vavg[i] if S.vavg[i] else None
    vrs = b.v / S.vslot[i] if S.vslot[i] else None
    dist = d * (b.c - L.p) / atr if atr else None
    rng = (b.h - b.l) / atr if atr else None
    idx = ctx.idx_dir(t_end, S.sym)
    bench, bpct = ctx.bench_pct(S.sym, t_end)
    dp = S.day_pct(i)
    rs = dp - bpct if (dp is not None and bpct is not None) else None
    e = Event(S.sym, kind, d, L.p, L.name, t_end, b.c, "scalp", vr, vrs, atr, dist, rng,
              idx_dir=idx, rs=rs, rs_vs=bench, day_pct=dp, bar_start=b.t, i=i)
    if kind in ("break", "prelim", "weak_close"):
        e.grade, e.reason = grade(ctx.cfg, dist, rng, vr, idx, d, opening)
    return e


def _vol_ok(S: Series, i: int) -> bool:
    return S.vavg[i] is not None and S.bars[i].v > S.vavg[i]


def scan_15m(S: Series, levels: list[Level], ctx: Ctx, failed_prior: set | frozenset = frozenset()) -> list[Event]:
    cfg = ctx.cfg
    r = cfg["rules"]
    out: list[Event] = []
    rng_ = S.day_index.get(ctx.day)
    if not rng_ or not levels:
        return out
    i0, i1 = rng_
    scalp_end = et_dt(ctx.day, hm(cfg["session"]["scalp_window_end"]))
    od_end = et_dt(ctx.day, hm(cfg["session"]["opening_drive_end"]))
    band = r["touch_band_pct"] / 100.0
    quarantine = bool(r.get("opening_drive_quarantine", True))
    active: dict[tuple, Event] = {}
    fired: set = set()
    failed_today: set = set()
    pending = None
    for i in range(i0, i1):
        b = S.bars[i]
        pc = S.prevc[i]
        if pc is None:
            continue
        start_et = b.t.astimezone(ET)

        # 1) an opening-drive preliminary is decided by this (next) close — rule #30
        if pending is not None:
            L, d, e0 = pending
            pending = None
            if d * (b.c - L.p) > 0:
                e = _mk(S, i, "break", d, L, ctx)
                e.vr, e.vr_slot, e.grade, e.reason = e0.vr, e0.vr_slot, e0.grade, e0.reason
                e.extra["promoted_from"] = e0.bar_start.isoformat()
                k = (round(L.p, 4), d)
                fired.add(k)
                active[k] = e
                out.append(e)
            else:
                out.append(_mk(S, i, "prelim_fail", d, L, ctx))

        # 2) a fired break whose level is closed back through = failed break — rule #20
        just_failed = set()
        for k, e0 in list(active.items()):
            lp, d = k
            if d * (b.c - lp) < 0:
                f = _mk(S, i, "failed_break", d, Level(lp, e0.lname, "desk"), ctx)
                f.ref = e0.key()
                out.append(f)
                failed_today.add(lp)
                just_failed.add(lp)
                del active[k]

        # 3) close-through
        up = [L for L in levels if pc <= L.p < b.c]
        dn = [L for L in levels if pc >= L.p > b.c]
        if up or dn:
            d = 1 if up else -1
            L = max(up, key=lambda x: x.p) if up else min(dn, key=lambda x: x.p)
            k = (round(L.p, 4), d)
            if k[0] in just_failed:  # this close IS the failure, already reported
                continue
            failed = k[0] in failed_prior or k[0] in failed_today
            if start_et >= scalp_end:
                kind = "retest_after_fail" if failed else "swing_candidate"
            elif failed:
                kind = "retest_after_fail"
            elif k in fired:
                kind = "dedup"
            elif not _vol_ok(S, i):
                kind = "weak_close"
            elif quarantine and start_et < od_end:
                kind = "prelim"
            else:
                kind = "break"
            e = _mk(S, i, kind, d, L, ctx, opening=start_et < od_end)
            out.append(e)
            if kind == "prelim":
                pending = (L, d, e)
            elif kind == "break":
                fired.add(k)
                active[k] = e
            continue

        # 4) Tier-B touch: within the band, no close-through
        cands = [L for L in levels
                 if (pc < L.p and b.h >= L.p * (1 - band) and b.c <= L.p)
                 or (pc > L.p and b.l <= L.p * (1 + band) and b.c >= L.p)]
        if cands:
            L = min(cands, key=lambda x: abs(x.p - b.c))
            out.append(_mk(S, i, "touch", 1 if L.p > pc else -1, L, ctx))
    return out


def failed_levels(events: list[Event]) -> set:
    """Levels whose fired break failed (used as rule-#29 memory for the next session)."""
    return {round(e.level, 4) for e in events if e.kind == "failed_break"}


def scan_swing(S: Series, levels: list[Level], ctx: Ctx, mode: str,
               failed_prior: set | frozenset = frozenset()) -> list[Event]:
    out: list[Event] = []
    if not levels:
        return out
    seen: set = set()
    for j, bk in enumerate(S.buckets):
        if bk.day != ctx.day or j == 0:
            continue
        prev = S.buckets[j - 1]
        complete = bk.end <= ctx.now
        partial = (not complete) and mode == "prebell" and bk.part == 1
        if not (complete or partial):
            continue
        c4, pc4 = bk.c, prev.c
        up = [L for L in levels if pc4 <= L.p < c4]
        dn = [L for L in levels if pc4 >= L.p > c4]
        if not (up or dn):
            continue
        d = 1 if up else -1
        L = max(up, key=lambda x: x.p) if up else min(dn, key=lambda x: x.p)
        k = (round(L.p, 4), d)
        if k in seen:
            continue
        seen.add(k)
        vr = bk.vpb / bk.avg_vpb if bk.avg_vpb else None
        if k[0] in failed_prior:
            kind = "swing_retest_after_fail"
        elif vr is None or vr <= 1.0:
            kind = "swing_weak"
        elif partial:
            kind = "swing_prebell"
        else:
            kind = "swing_confirmed"
        last = bk.i1 - 1
        t_end = bk.end if complete else S.end(last)
        idx = ctx.idx_dir(t_end, S.sym)
        bench, bpct = ctx.bench_pct(S.sym, t_end)
        dp = S.day_pct(last)
        atr = bk.atr
        vr_part = bk.vpb / bk.avg_vpb_part if bk.avg_vpb_part else None
        dist = d * (c4 - L.p) / atr if atr else None
        rng = (bk.h - bk.l) / atr if atr else None
        e = Event(S.sym, kind, d, L.p, L.name, t_end, c4, "swing", vr, vr_part, atr, dist, rng,
                  idx_dir=idx, rs=(dp - bpct) if (dp is not None and bpct is not None) else None,
                  rs_vs=bench, day_pct=dp, prov=(kind == "swing_prebell" or bk.end < ctx.session_close),
                  bar_start=S.bars[bk.i0].t, i=last)
        if kind in ("swing_confirmed", "swing_prebell"):
            e.grade, e.reason = grade(ctx.cfg, dist, rng, vr, idx, d, False)
        e.extra["bucket"] = f"{bk.part}:{bk.n}bars"
        out.append(e)

    # official daily close decides the provisional swing confirmations
    if ctx.now >= ctx.session_close and ctx.day in S.day_index:
        last = S.day_index[ctx.day][1] - 1
        close = S.bars[last].c
        for e in [x for x in out if x.kind == "swing_confirmed" and x.prov]:
            ok = e.dir * (close - e.level) > 0
            f = Event(S.sym, "swing_official_ok" if ok else "swing_daily_fail", e.dir, e.level,
                      e.lname, ctx.session_close, close, "swing", ref=e.key(), i=last)
            out.append(f)
    return out


def contract_estimate(sym: str, price: float, d: int, day: dt.date, cal, etfs_1usd=("SPY", "QQQ", "IWM", "DIA")) -> dict:
    """Rule #39 estimate: near-the-money strike, first weekly expiry >= 7 days out.
    An ESTIMATE only; the agent checks it against the live Webull chain."""
    if sym in etfs_1usd:
        inc = 1.0
    elif price < 25:
        inc = 0.5
    elif price < 100:
        inc = 1.0
    elif price < 250:
        inc = 2.5
    else:
        inc = 5.0
    strike = math.ceil(price / inc) * inc if d > 0 else math.floor(price / inc) * inc
    f = day + dt.timedelta(days=(4 - day.weekday()) % 7)
    for _ in range(10):
        e = f if cal.is_trading_day(f) else cal.prev_trading_day(f)
        if (e - day).days >= 7:
            break
        f += dt.timedelta(days=7)
    return {"type": "CALL" if d > 0 else "PUT", "strike": round(strike, 2), "expiry": e.isoformat(),
            "dte": (e - day).days, "increment": inc}
