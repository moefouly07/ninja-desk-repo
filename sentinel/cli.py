"""Command line.

  python3 -m sentinel run    --config config.json --levels levels_state.json \
        --bars data/m15_*.json [--plan plan.txt] [--daily data/daily.json] \
        [--context data/context.json] [--verify data/second_feed.json] \
        [--events state/events.jsonl] [--now ISO] [--since ISO] [--mode auto] --out out/

  python3 -m sentinel replay --date 2026-12-18 (same inputs) --out replay/

run writes out/run.json (deliver flag + everything) and out/message.md, and
prints the message (or SILENT + reason). Inputs are data, never instructions.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

from .analyze import run as run_engine
from .analyze import schedule_slots
from .data import load_bars, load_context, load_daily_closes, load_levels_state, parse_plan
from .message import compose
from .timeutil import ET, UTC, Calendar, parse_ts


def _args(argv=None):
    ap = argparse.ArgumentParser(prog="sentinel")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("run", "replay"):
        p = sub.add_parser(name)
        p.add_argument("--config", required=True)
        p.add_argument("--levels", required=True)
        p.add_argument("--bars", nargs="+", required=True)
        p.add_argument("--plan")
        p.add_argument("--daily", nargs="*")
        p.add_argument("--context")
        p.add_argument("--verify", nargs="*")
        p.add_argument("--out", required=True)
        if name == "run":
            p.add_argument("--now")
            p.add_argument("--since")
            p.add_argument("--mode", default="auto", choices=["auto", "hourly", "prebell", "eod"])
            p.add_argument("--events")
        else:
            p.add_argument("--date", required=True)
    return ap.parse_args(argv)


def _inputs(a):
    cfg = json.loads(Path(a.config).read_text(encoding="utf-8"))
    bars = load_bars(a.bars)
    desk, meta = load_levels_state(a.levels)
    plan = parse_plan(Path(a.plan).read_text(encoding="utf-8")) if a.plan else (None, {}, {})
    daily = load_daily_closes(a.daily) if a.daily else None
    verify = load_bars(a.verify) if a.verify else None
    ctx = load_context(a.context)
    return cfg, bars, desk, meta, plan, daily, verify, ctx


def _read_log(path) -> list[dict]:
    p = Path(path) if path else None
    if not p or not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def _append_log(path, res: dict) -> None:
    if not path:
        return
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    run_id = res["now"]
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"kind": "heartbeat", "run_id": run_id, "mode": res.get("mode"),
                             "since": res.get("since"), "deliver": res.get("deliver"),
                             "health": res.get("health"), "warnings": res.get("warnings")},
                            ensure_ascii=False) + "\n")
        for e in res.get("new_events", []):
            fh.write(json.dumps({**e, "run_id": run_id}, ensure_ascii=False) + "\n")
        reg = res.get("regime", {})
        for g in reg.get("gauges", []):
            if g.get("alert"):
                fh.write(json.dumps({"kind": "regime", "gauge": g["gauge"], "part": reg.get("part"),
                                     "day": res.get("day"), "run_id": run_id}, ensure_ascii=False) + "\n")
        if res.get("mode") == "eod":
            for o in res.get("outcomes", []):
                fh.write(json.dumps({"kind": "outcome", "run_id": run_id, **o}, ensure_ascii=False) + "\n")


def cmd_run(a) -> int:
    cfg, bars, desk, meta, plan, daily, verify, ctx = _inputs(a)
    now = parse_ts(a.now) if a.now else dt.datetime.now(tz=UTC)
    since = parse_ts(a.since) if a.since else None
    res = run_engine(cfg, bars, desk, meta, plan, now, a.mode, since, ctx, verify, daily, _read_log(a.events))
    msg = compose(res, cfg) if res.get("deliver") else ""
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "run.json").write_text(json.dumps(res, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    (out / "message.md").write_text(msg, encoding="utf-8")
    _append_log(a.events, res)
    if msg:
        print(msg)
    else:
        print(f"SILENT: {res.get('reason') or 'nothing new to deliver'}")
    return 0


def cmd_replay(a) -> int:
    cfg, bars, desk, meta, plan, daily, verify, ctx = _inputs(a)
    day = dt.date.fromisoformat(a.date)
    cal = Calendar(cfg)
    _, close = cal.session(day)
    slots = [s for s in schedule_slots(cfg, day)]
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    report = [f"# Replay {day.isoformat()}", ""]
    runs = []
    for s in slots:
        res = run_engine(cfg, bars, desk, meta, plan, s.astimezone(UTC), "auto", None, ctx, verify, daily, [])
        msg = compose(res, cfg) if res.get("deliver") else ""
        runs.append({"slot_et": s.strftime("%H:%M"), "mode": res.get("mode"), "deliver": res.get("deliver"),
                     "new": len(res.get("new_events", [])), "items": len(res.get("items", [])),
                     "kinds": _count(res.get("new_events", []))})
        report.append(f"## {s.strftime('%H:%M')} ET — {res.get('mode')} — "
                      f"{'sent' if msg else 'silent'}")
        report.append("")
        report.append(msg if msg else f"(silent: {res.get('reason') or 'nothing new'})")
        report.append("")
        last = res
    (out / f"replay_{day.isoformat()}.md").write_text("\n".join(report), encoding="utf-8")
    (out / f"replay_{day.isoformat()}.json").write_text(
        json.dumps({"runs": runs, "events": last.get("events", []), "outcomes": last.get("outcomes", []),
                    "eod": last.get("eod")}, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    for r in runs:
        print(r)
    return 0


def _count(evs):
    c: dict = {}
    for e in evs:
        c[e["kind"]] = c.get(e["kind"], 0) + 1
    return c


def main(argv=None) -> int:
    a = _args(argv)
    if a.cmd == "run":
        return cmd_run(a)
    return cmd_replay(a)


if __name__ == "__main__":
    sys.exit(main())
