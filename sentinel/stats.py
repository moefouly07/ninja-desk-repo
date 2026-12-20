"""Outcome measurement and small indicators.

Forward excursion replaces the desk's old "held at the close" score as the
measure of whether an alert gave a tradable move:
  MFE = best move in the alert's direction after the alert bar,
  MAE = worst move against it, both in ATR(15m) units,
  first-touch = did +0.5 ATR come before -0.5 ATR inside the next 4 bars (60 min).
The same numbers on ordinary bars give the baseline to compare against.
"""
from __future__ import annotations

import datetime as dt

from .series import Series
from .timeutil import ET


def forward(S: Series, i: int, d: int, price: float, atr: float | None, horizons=(2, 4), touch_atr=0.5) -> dict:
    """Excursion after bar i (same session only). Values in ATR units."""
    if atr is None or atr <= 0 or i < 0:
        return {}
    day = S.bars[i].t.astimezone(ET).date()
    j_end = S.day_index[day][1]  # exclusive
    out: dict = {}
    for h in horizons:
        seg = S.bars[i + 1:min(i + 1 + h, j_end)]
        if len(seg) < h:
            out[f"h{h}"] = None
            continue
        fav = max(0.0, max((b.h - price) if d > 0 else (price - b.l) for b in seg) / atr)
        adv = max(0.0, max((price - b.l) if d > 0 else (b.h - price) for b in seg) / atr)
        out[f"h{h}"] = {"mfe": round(fav, 3), "mae": round(adv, 3),
                        "ret": round(d * (seg[-1].c - price) / atr, 3)}
    seg = S.bars[i + 1:j_end]
    if seg:
        out["to_last"] = round(d * (seg[-1].c - price) / atr, 3)
    first = None
    for b in S.bars[i + 1:min(i + 5, j_end)]:
        fav = ((b.h - price) if d > 0 else (price - b.l)) / atr
        adv = ((price - b.l) if d > 0 else (b.h - price)) / atr
        hit_f, hit_a = fav >= touch_atr, adv >= touch_atr
        if hit_f and hit_a:
            first = "both"
            break
        if hit_f:
            first = "fav"
            break
        if hit_a:
            first = "adv"
            break
    out["first"] = first  # None = neither inside 60 min
    return out


def summarize(rows: list[dict]) -> dict:
    """Mean MFE/MAE at 60 min and the first-touch rate (ambiguous bars count as adverse)."""
    h4 = [r["h4"] for r in rows if r.get("h4")]
    firsts = [r.get("first") for r in rows if "first" in r]
    decided = [f for f in firsts if f is not None]
    res = {"n": len(rows), "n60": len(h4)}
    if h4:
        res["mfe60"] = round(sum(x["mfe"] for x in h4) / len(h4), 3)
        res["mae60"] = round(sum(x["mae"] for x in h4) / len(h4), 3)
        res["ret60"] = round(sum(x["ret"] for x in h4) / len(h4), 3)
    if decided:
        res["first_fav_pct"] = round(100.0 * sum(1 for f in decided if f == "fav") / len(decided), 1)
        res["n_first"] = len(decided)
    return res


def baseline(series: dict, day: dt.date, end_et: dt.datetime) -> dict:
    """Every scalp-window bar of the day, direction = its own close-to-close move."""
    rows = []
    for S in series.values():
        rng = S.day_index.get(day)
        if not rng:
            continue
        for i in range(*rng):
            b = S.bars[i]
            if b.t.astimezone(ET) >= end_et or S.prevc[i] is None:
                continue
            d = 1 if b.c > S.prevc[i] else -1 if b.c < S.prevc[i] else 0
            if d == 0:
                continue
            f = forward(S, i, d, b.c, S.atr[i])
            if f:
                rows.append(f)
    return summarize(rows)


def wilder_rsi(closes: list[float], n: int) -> float | None:
    if len(closes) <= n:
        return None
    gains = [max(closes[k] - closes[k - 1], 0.0) for k in range(1, len(closes))]
    losses = [max(closes[k - 1] - closes[k], 0.0) for k in range(1, len(closes))]
    ag = sum(gains[:n]) / n
    al = sum(losses[:n]) / n
    for g, lo in zip(gains[n:], losses[n:]):
        ag = (ag * (n - 1) + g) / n
        al = (al * (n - 1) + lo) / n
    if al == 0:
        return 100.0
    return 100.0 - 100.0 / (1.0 + ag / al)


def w1_state(daily: dict, day: dt.date, provisional: float | None, cfg: dict) -> dict | None:
    """W1 forward test (Connors RSI(2) pullback): close > SMA200 and RSI(2) < 10."""
    w = cfg["w1"]
    closes = [c for d, c in sorted(daily.items()) if d < day]
    if provisional is not None:
        closes = closes + [provisional]
    if len(closes) < int(w["sma"]):
        return None
    sma = sum(closes[-int(w["sma"]):]) / int(w["sma"])
    rsi = wilder_rsi(closes, int(w["rsi_len"]))
    if rsi is None:
        return None
    return {"close": closes[-1], "sma200": round(sma, 2), "rsi2": round(rsi, 2),
            "signal": closes[-1] > sma and rsi < float(w["rsi_below"])}
