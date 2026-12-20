"""One sentinel run.

The engine is stateless: every run recomputes the whole session from the bars,
then keeps the events that became known inside this run's window
(previous scheduled run, now]. A failed run is covered by passing --since.
"""
from __future__ import annotations

import datetime as dt

from .data import Level, merge_levels
from .scan import Ctx, contract_estimate, failed_levels, scan_15m, scan_swing
from .series import prepare
from .stats import baseline, forward, summarize, w1_state
from .timeutil import ET, Calendar, et_dt, hm

GRADE_ORDER = {"A": 0, "B": 1, "C": 2, None: 3}


def schedule_slots(cfg: dict, day: dt.date) -> list[dt.datetime]:
    times = list(cfg["schedule_et"]) + [cfg["prebell_et"], cfg["eod_et"]]
    return sorted(et_dt(day, hm(t)) for t in times)


def pick_mode(cfg: dict, cal: Calendar, now: dt.datetime) -> str:
    day = now.astimezone(ET).date()
    _, close = cal.session(day)
    if now >= close + dt.timedelta(minutes=5):
        return "eod"
    pre = et_dt(day, hm(cfg["prebell_et"]))
    if close < et_dt(day, cal.close_t):  # early close day
        pre = close - dt.timedelta(minutes=10)
    return "prebell" if now >= pre else "hourly"


def default_since(cfg: dict, cal: Calendar, now: dt.datetime) -> dt.datetime:
    day = now.astimezone(ET).date()
    o, _ = cal.session(day)
    prev = [s for s in schedule_slots(cfg, day) if s < now - dt.timedelta(minutes=1)]
    return max(prev) if prev else o


def _plan_note(cfg: dict, sym: str, day: dt.date) -> str:
    for ov in cfg.get("plan_overrides", []):
        try:
            a, b = dt.date.fromisoformat(ov["from"]), dt.date.fromisoformat(ov["to"])
        except (KeyError, ValueError):
            continue
        if a <= day <= b and sym in ov.get("symbols", {}):
            return ov["symbols"][sym]
    return ""


def _next_levels(levels: list[Level], price: float, S, i: int) -> tuple[tuple, tuple]:
    """Rule #9 next resistance / support; rule #36 chart-derived when none."""
    above = [L for L in levels if L.p > price]
    below = [L for L in levels if L.p < price]
    res = (min(above, key=lambda x: x.p).p, min(above, key=lambda x: x.p).name, "desk") if above else None
    sup = (max(below, key=lambda x: x.p).p, max(below, key=lambda x: x.p).name, "desk") if below else None
    if res is None or sup is None:
        day = S.bars[i].t.astimezone(ET).date()
        k = S.days.index(day)
        refs = []
        for span, tag in ((1, "هاي/لو اليوم"), (5, "أسبوع"), (20, "شهر")):
            ds = S.days[max(0, k - span + 1):k + 1] if span > 1 else [day]
            idx = [j for dd in ds for j in range(*S.day_index[dd]) if j <= i]
            if idx:
                refs.append((max(S.bars[j].h for j in idx), f"هاي {tag}"))
                refs.append((min(S.bars[j].l for j in idx), f"لو {tag}"))
        if res is None:
            c = [r for r in refs if r[0] > price]
            res = (min(c)[0], min(c)[1], "chart") if c else None
        if sup is None:
            c = [r for r in refs if r[0] < price]
            sup = (max(c)[0], max(c)[1], "chart") if c else None
    return res, sup


def run(cfg: dict, bars: dict, desk_levels: dict, levels_meta: dict, plan: tuple, now: dt.datetime,
        mode: str = "auto", since: dt.datetime | None = None, context: dict | None = None,
        verify_bars: dict | None = None, daily: dict | None = None, logged: list[dict] | None = None) -> dict:
    cal = Calendar(cfg)
    r = cfg["rules"]
    day = now.astimezone(ET).date()
    result: dict = {"now": now.isoformat(), "day": day.isoformat(), "deliver": False,
                    "warnings": [], "items": [], "events": [], "new_events": []}
    if not cal.is_trading_day(day):
        result.update(mode="closed", reason="market closed today")
        return result
    s_open, s_close = cal.session(day)
    if now < s_open + dt.timedelta(minutes=15):
        result.update(mode="closed", reason="before the first completed bar")
        return result
    if mode == "auto":
        mode = pick_mode(cfg, cal, now)
    since = since or default_since(cfg, cal, now)
    result.update(mode=mode, since=since.isoformat())
    if mode == "eod" and since >= s_close:
        result["reason"] = "closing summary already sent"
        return result
    if not cal.knows(day):
        result["warnings"].append("أجندة البورصة في config.json مش مغطية السنة دي")

    series = {s: prepare(s, b, cal, cfg, now) for s, b in bars.items()}
    vseries = {s: prepare(s, b, cal, cfg, now) for s, b in (verify_bars or {}).items()}

    def pct_at(S, t):
        if S is None:
            return None
        i = S.index_at(t)
        if i is None or S.bars[i].t.astimezone(ET).date() != day:
            return None
        return S.day_pct(i)

    def idx_dir(t, sym):
        vals = [pct_at(series.get(n), t) for n in ("SPY", "QQQ") if n != sym]
        vals = [v for v in vals if v is not None]
        if not vals:
            return 0
        if all(v > 0 for v in vals):
            return 1
        if all(v < 0 for v in vals):
            return -1
        return 0

    def bench_pct(sym, t):
        b = cfg["rs_benchmark"].get(sym, cfg["rs_benchmark"]["default"])
        return b, pct_at(series.get(b), t)

    pdate, plan_levels, plan_em = plan if plan else (None, {}, {})
    plan_ok = pdate is None or pdate == day
    if plan_levels and pdate and pdate != day:
        result["warnings"].append(f"بلوك الخطة بتاريخ {pdate.isoformat()} مش النهارده، مستوياته مش محسوبة")

    ctx = Ctx(cfg, now, day, s_open, s_close, idx_dir, bench_pct)
    prev_day = cal.prev_trading_day(day)
    p_open, p_close = cal.session(prev_day)
    ctx_prev = Ctx(cfg, p_close, prev_day, p_open, p_close, idx_dir, bench_pct)

    all_events, maps = [], {}
    for sym, S in series.items():
        desk = desk_levels.get(sym, [])
        pl = plan_levels.get(sym, []) if plan_ok else []
        base = merge_levels([pl, desk], r["merge_tol_pct"])
        em_lv = []
        if plan_ok and sym in plan_em and S.prev_session_close(day):
            pdc = S.prev_session_close(day)
            em_lv = [Level(pdc + plan_em[sym], "EM+", "em"), Level(pdc - plan_em[sym], "EM-", "em")]
        full = merge_levels([pl, desk, em_lv], r["merge_tol_pct"])
        ev_levels = full if r.get("events_on_em", False) else base
        maps[sym] = full
        if not ev_levels:
            continue
        prev_ev = scan_15m(S, ev_levels, ctx_prev) + scan_swing(S, base, ctx_prev, "eod")
        memory = failed_levels(prev_ev) | {round(e.level, 4) for e in prev_ev if e.kind == "swing_daily_fail"}
        all_events += scan_15m(S, ev_levels, ctx, memory)
        all_events += scan_swing(S, base, ctx, mode, memory)

    all_events.sort(key=lambda e: (e.t_end, e.sym))
    new = [e for e in all_events if since < e.t_end <= now]
    result["events"] = [e.to_json() for e in all_events]
    result["new_events"] = [e.to_json() for e in new]

    # ---- data health ------------------------------------------------------
    universe = [s for grp in cfg["symbols"].values() for s in grp]
    missing, lagging = [], []
    for sym in universe:
        S = series.get(sym)
        if S is None or day not in S.day_index:
            missing.append(sym)
            continue
        last_end = S.end(S.day_index[day][1] - 1)
        if now < s_close and (now - last_end) > dt.timedelta(minutes=20):
            lagging.append(sym)
    def names(lst):
        return "، ".join(lst) if len(lst) <= 5 else f"{len(lst)} رمز"
    if missing:
        result["warnings"].append("مفيش بيانات النهارده لـ: " + names(missing))
    if lagging:
        result["warnings"].append("بيانات متأخرة لـ: " + names(lagging))
    cds = [v for v in (levels_meta or {}).get("close_dates", {}).values() if v]
    stale = sorted({c for c in cds if c < prev_day.isoformat()})
    if stale:
        result["warnings"].append(f"مستويات بعض الأسماء من قفل {stale[0]}، مش من قفل {prev_day.isoformat()}")
    result["health"] = {"missing": missing, "lagging": lagging, "stale_level_dates": stale}
    # rule #32: "quiet" must never look like "blind"
    result["blind"] = bool(universe) and now < s_close and (len(missing) + len(lagging)) >= 0.5 * len(universe)
    watch = bool((levels_meta or {}).get("watch_mode", False))

    # ---- what goes to Bob now --------------------------------------------
    deliver_kinds = {"break", "swing_confirmed", "swing_prebell"}
    picks = [e for e in new if e.kind in deliver_kinds]
    by_sym: dict = {}
    for e in picks:
        by_sym.setdefault(e.sym, []).append(e)
    items = []
    for sym, evs in by_sym.items():
        evs.sort(key=lambda e: (e.book != "swing", e.t_end))
        main = evs[-1] if evs[0].book != "swing" else evs[0]
        S = series[sym]
        res, sup = _next_levels(maps.get(sym, []), main.price, S, main.i)
        it = {"event": main.to_json(), "also": [f"{x.lname} {x.level:g}" for x in evs if x is not main],
              "next_res": res, "next_sup": sup, "plan_note": _plan_note(cfg, sym, day)}
        if main.book == "swing":
            it["contract"] = contract_estimate(sym, main.price, main.dir, day, cal)
        if main.book == "scalp":
            it["verify"] = _verify(vseries.get(sym), main)
        items.append(it)
    items.sort(key=lambda it: (it["event"]["book"] != "swing", GRADE_ORDER.get(it["event"]["grade"], 3),
                               -abs(it["event"]["rs"] or 0)))
    ups = [it["event"]["sym"] for it in items if it["event"]["dir"] > 0 and it["event"]["book"] == "scalp"]
    dns = [it["event"]["sym"] for it in items if it["event"]["dir"] < 0 and it["event"]["book"] == "scalp"]
    cluster = None
    big = max(len(ups), len(dns))
    if big >= int(r["cluster_min"]) and big >= float(r.get("cluster_share", 0.7)) * (len(ups) + len(dns)):
        cluster = {"dir": 1 if len(ups) >= len(dns) else -1, "n": big}
    result["cluster"] = cluster
    result["items"] = items[: int(r["max_items"])]
    result["more"] = [it["event"]["sym"] for it in items[int(r["max_items"]):]]
    fired_keys = {e.key() for e in all_events if e.kind == "break"}
    result["failed_notices"] = [e.to_json() for e in new if e.kind == "failed_break" and e.ref in fired_keys]
    result["digest"] = {k: sum(1 for e in new if e.kind == k) for k in
                        ("touch", "weak_close", "swing_candidate", "retest_after_fail", "prelim",
                         "prelim_fail", "dedup", "swing_weak", "swing_retest_after_fail")}
    result["prelim_pending"] = [f"{e.sym} {e.lname}" for e in new if e.kind == "prelim"
                                and e.i == series[e.sym].day_index[day][1] - 1]

    # ---- boards, W1, regime ----------------------------------------------
    def board(after_et: str):
        t = et_dt(day, hm(after_et))
        if not (since < t <= now) or watch:
            return None
        rows = []
        for sym, S in series.items():
            i = S.index_at(now)
            if i is None or S.bars[i].t.astimezone(ET).date() != day:
                continue
            p = S.day_pct(i)
            if p is not None and abs(p) >= float(r["movers_pct"]):
                rows.append((sym, round(p, 2)))
        return sorted(rows, key=lambda x: -x[1])
    result["movers_morning"] = board(r["movers_morning_et"]) if mode != "eod" else None
    result["movers_midday"] = board(r["movers_midday_et"]) if mode != "eod" else None

    w1 = {}
    if daily and now >= et_dt(day, hm(cfg["session"]["scalp_window_end"])):
        for sym in ("SPY", "QQQ"):
            S = series.get(sym)
            if sym in daily and S:
                i = S.index_at(now)
                prov = S.bars[i].c if i is not None and S.bars[i].t.astimezone(ET).date() == day else None
                st = w1_state(daily[sym], day, prov, cfg)
                if st:
                    st["official"] = now >= s_close
                    w1[sym] = st
    result["w1"] = w1

    result["regime"] = _regime(cfg, context or {}, now, day, logged or [])

    # ---- outcomes of today's alerts --------------------------------------
    outcomes = []
    for e in all_events:
        if e.kind in ("break", "swing_confirmed"):
            S = series[e.sym]
            f = forward(S, e.i, e.dir, e.price, S.atr[e.i])
            close_i = S.day_index[day][1] - 1
            held = e.dir * (S.bars[close_i].c - e.level) > 0
            outcomes.append({"key": e.key(), "sym": e.sym, "book": e.book, "level": e.level,
                             "dir": e.dir, "held_last": held, **f})
    result["outcomes"] = outcomes
    if mode == "eod":
        scal = [o for o in outcomes if o["book"] == "scalp"]
        result["eod"] = {
            "breaks": len(scal),
            "held": sum(1 for o in scal if o["held_last"]),
            "failed_intraday": sum(1 for e in all_events if e.kind == "failed_break"),
            "alerts": summarize(scal),
            "baseline": baseline(series, day, et_dt(day, hm(cfg["session"]["scalp_window_end"]))),
            "swing_prov": sum(1 for e in all_events if e.kind == "swing_confirmed" and e.prov),
            "swing_ok": sum(1 for e in all_events if e.kind == "swing_official_ok"),
            "swing_fail": sum(1 for e in all_events if e.kind == "swing_daily_fail"),
            "swing_close": [e.to_json() for e in all_events if e.kind == "swing_confirmed" and not e.prov],
        }

    if watch:
        result["warnings"].append("وضع المراقبة شغال: الكسرات المؤكدة بس بتتبعت")
    result["deliver"] = bool(result["blind"] or result["items"] or result["failed_notices"] or result["movers_morning"]
                             or result["movers_midday"] or mode == "eod"
                             or any(g.get("alert") for g in result["regime"].get("gauges", []))
                             or (mode == "prebell" and any(st.get("signal") for st in w1.values())))
    return result


def _verify(VS, e) -> dict:
    """Second feed: does the same 15m bar also close through the level with volume?"""
    if VS is None or e.bar_start is None:
        return {"status": "na"}
    for i, b in enumerate(VS.bars):
        if b.t == e.bar_start:
            close_ok = e.dir * (b.c - e.level) > 0
            vol_ok = VS.vavg[i] is not None and b.v > VS.vavg[i]
            return {"status": "agree" if close_ok else "disagree", "vol_ok": vol_ok, "close": b.c}
    return {"status": "missing"}


def _regime(cfg: dict, ctx: dict, now: dt.datetime, day: dt.date, logged: list[dict]) -> dict:
    g = cfg["regime"]
    part = "morning" if now < et_dt(day, dt.time(12, 0)) else "midday" if now < et_dt(day, dt.time(14, 0)) else "afternoon"
    done = {(x.get("gauge"), x.get("part")) for x in logged
            if x.get("kind") == "regime" and x.get("day") == day.isoformat()}
    out = {"part": part, "gauges": []}
    w = ctx.get("wti") or {}
    if w.get("price") and w.get("pre_close"):
        chg = (float(w["price"]) / float(w["pre_close"]) - 1) * 100
        trig = abs(chg) >= float(g["wti_change_pct"])
        out["wti"] = {"price": float(w["price"]), "chg": round(chg, 2), "symbol": w.get("symbol", "CL"),
                      "delay": w.get("delay_minutes")}
        out["gauges"].append({"gauge": "WTI", "alert": trig and ("WTI", part) not in done, "trig": trig})
    v = ctx.get("vix") or {}
    if v.get("price") and v.get("pre_close"):
        p, pc = float(v["price"]), float(v["pre_close"])
        chg = (p / pc - 1) * 100
        trig = (pc < float(g["vix_level"]) <= p) or abs(chg) >= float(g["vix_change_pct"])
        out["vix"] = {"price": p, "chg": round(chg, 2)}
        out["gauges"].append({"gauge": "VIX", "alert": trig and ("VIX", part) not in done, "trig": trig})
    return out
