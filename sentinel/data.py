"""Loaders: Webull bars, the desk levels file, the DG9 plan block, context.

Everything read here is data. Nothing in these files is treated as an
instruction.
"""
from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass
from pathlib import Path

from .timeutil import ET, parse_ts


@dataclass
class Bar:
    t: dt.datetime  # bar START, UTC
    o: float
    h: float
    l: float
    c: float
    v: float


@dataclass
class Level:
    p: float
    name: str
    src: str  # "desk" | "plan" | "em"


def _f(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v == v else None  # drop NaN


def _read_json(path) -> object:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _append_bars(items, out: list) -> None:
    for b in items or []:
        if not isinstance(b, dict):
            continue
        t = b.get("time", b.get("t"))
        o = _f(b.get("open", b.get("o")))
        h = _f(b.get("high", b.get("h")))
        lo = _f(b.get("low", b.get("l")))
        c = _f(b.get("close", b.get("c")))
        v = _f(b.get("volume", b.get("v"))) or 0.0
        if t is None or None in (o, h, lo, c):
            continue
        out.append(Bar(parse_ts(t), o, h, lo, c, v))


def load_bars(paths) -> dict[str, list[Bar]]:
    """Webull get_stock_bars output (one or many files), or a plain {SYMBOL: [bars]} map.

    Bars are de-duplicated by start time and sorted.
    """
    res: dict[str, list[Bar]] = {}
    for p in paths or []:
        data = _read_json(p)
        blocks = data if isinstance(data, list) else [data]
        for blk in blocks:
            if not isinstance(blk, dict):
                continue
            if isinstance(blk.get("result"), list):
                for item in blk["result"]:
                    sym = str(item.get("symbol", "")).upper()
                    if sym:
                        _append_bars(item.get("result"), res.setdefault(sym, []))
            else:
                for sym, items in blk.items():
                    if isinstance(items, list):
                        _append_bars(items, res.setdefault(str(sym).upper(), []))
    for sym, bars in res.items():
        uniq = {b.t: b for b in bars}
        res[sym] = [uniq[k] for k in sorted(uniq)]
    return res


def load_daily_closes(paths) -> dict[str, dict[dt.date, float]]:
    """Webull daily bars -> {SYMBOL: {date: close}}."""
    out: dict[str, dict[dt.date, float]] = {}
    for sym, bars in load_bars(paths).items():
        out[sym] = {b.t.astimezone(ET).date(): b.c for b in bars}
    return out


def load_levels_state(path) -> tuple[dict[str, list[Level]], dict]:
    """Desk levels_state.json -> levels per symbol + metadata (dates, watch mode)."""
    d = _read_json(path)
    levels: dict[str, list[Level]] = {}
    close_dates: dict[str, str | None] = {}
    for sym, s in (d.get("symbols") or {}).items():
        sym = sym.upper()
        lv: list[Level] = []
        if _f(s.get("pivot")) is not None:
            lv.append(Level(_f(s["pivot"]), "PIV", "desk"))
        for i, x in enumerate(s.get("support") or []):
            if _f(x) is not None:
                lv.append(Level(_f(x), f"S{i + 1}", "desk"))
        for i, x in enumerate(s.get("resistance") or []):
            if _f(x) is not None:
                lv.append(Level(_f(x), f"R{i + 1}", "desk"))
        levels[sym] = lv
        close_dates[sym] = s.get("close_date")
    meta = {
        "updated": d.get("updated"),
        "watch_mode": bool(d.get("watch_mode", False)),
        "close_dates": close_dates,
    }
    return levels, meta


def parse_plan(text: str):
    """DG9 plan block: 'DATE YYYY-MM-DD' then 'TICKER NAME=PRICE ... EM=x'.

    Returns (date or None, {SYMBOL: [Level]}, {SYMBOL: expected_move}).
    """
    date = None
    levels: dict[str, list[Level]] = {}
    em: dict[str, float] = {}
    for raw in (text or "").replace(",", " ").splitlines():
        toks = raw.split()
        if len(toks) < 2:
            continue
        t0 = toks[0].upper()
        if t0 in ("DATE", "DATE:"):
            try:
                date = dt.date.fromisoformat(toks[1].replace("/", "-"))
            except ValueError:
                pass
            continue
        parts = [p for p in t0.split(":") if p]
        if not parts:
            continue
        sym = parts[-1]
        lst = levels.setdefault(sym, [])
        for tk in toks[1:]:
            if "=" in tk:
                k, v = tk.split("=", 1)
                val = _f(v)
                if val is None:
                    continue
                if k.upper() == "EM":
                    em[sym] = val
                else:
                    lst.append(Level(val, k, "plan"))
            else:
                val = _f(tk)
                if val is not None:
                    lst.append(Level(val, f"P{len(lst) + 1}", "plan"))
    return date, levels, em


def merge_levels(groups: list[list[Level]], tol_pct: float) -> list[Level]:
    """Union of level lists; levels within tol_pct of each other become one
    level with a joined name (first source keeps the price)."""
    out: list[Level] = []
    for grp in groups:
        for L in grp:
            for M in out:
                if abs(M.p - L.p) <= M.p * tol_pct / 100.0:
                    if L.name not in M.name.split("/"):
                        M.name = f"{M.name}/{L.name}"
                    break
            else:
                out.append(Level(L.p, L.name, L.src))
    return sorted(out, key=lambda x: x.p)


def load_context(path) -> dict:
    """Optional regime context written by the agent from Webull snapshots:
    {"wti": {"symbol","price","pre_close","delay_minutes"}, "vix": {"price","pre_close"}}"""
    if not path:
        return {}
    try:
        d = _read_json(path)
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}
