"""Unit tests on synthetic bars. Run: python3 -m unittest discover -s tests -v"""
import datetime as dt
import json
import re
import unittest
from pathlib import Path

from sentinel.analyze import default_since, pick_mode, run
from sentinel.data import Bar, Level, merge_levels, parse_plan
from sentinel.message import compose
from sentinel.scan import Ctx, contract_estimate, grade, scan_15m, scan_swing
from sentinel.series import prepare
from sentinel.stats import forward, wilder_rsi
from sentinel.timeutil import ET, UTC, Calendar, bob_time, et_dt, parse_ts

CFG = json.loads((Path(__file__).resolve().parents[1] / "config.json").read_text(encoding="utf-8"))
CAL = Calendar(CFG)
D0 = dt.date(2026, 12, 16)  # Wed
D1 = dt.date(2026, 12, 17)  # Thu
D2 = dt.date(2026, 12, 18)  # Fri


def day_bars(day, closes, vols=None, start=100.0, spread=0.05):
    """15m RTH bars from 09:30 ET: open = previous close, high/low = +-spread around."""
    out, prev = [], start
    vols = vols or [1000.0] * len(closes)
    for k, (c, v) in enumerate(zip(closes, vols)):
        t = et_dt(day, dt.time(9, 30)) + dt.timedelta(minutes=15 * k)
        o = prev
        out.append(Bar(t.astimezone(UTC), o, max(o, c) + spread, min(o, c) - spread, c, v))
        prev = c
    return out


def flat_day(day, price, n=26, vol=1000.0):
    return day_bars(day, [price] * n, [vol] * n, start=price)


def ctx_for(day, now, cfg=CFG):
    o, c = CAL.session(day)
    return Ctx(cfg, now, day, o, c, lambda t, s: 0, lambda s, t: ("QQQ", None))


def series(bars, now):
    return prepare("TST", bars, CAL, CFG, now)


class TimeTests(unittest.TestCase):
    def test_parse_formats(self):
        a = parse_ts("2026-12-18T20:45:00.000+0000")
        self.assertEqual(a, dt.datetime(2026, 12, 18, 20, 45, tzinfo=UTC))
        self.assertEqual(parse_ts("2026-12-18T20:45:00Z"), a)
        self.assertEqual(parse_ts(int(a.timestamp() * 1000)), a)

    def test_bob_time(self):
        self.assertEqual(bob_time(dt.datetime(2026, 12, 18, 15, 5, tzinfo=UTC)), "5:05 م")
        self.assertEqual(bob_time(dt.datetime(2026, 12, 18, 6, 30, tzinfo=UTC)), "8:30 ص")

    def test_calendar(self):
        self.assertFalse(CAL.is_trading_day(dt.date(2026, 12, 25)))
        self.assertEqual(CAL.close_time(dt.date(2026, 12, 24)), dt.time(13, 0))
        self.assertEqual(CAL.prev_trading_day(dt.date(2026, 12, 21)), D2)

    def test_modes_and_windows(self):
        t = et_dt(D2, dt.time(11, 5))
        self.assertEqual(pick_mode(CFG, CAL, t), "hourly")
        self.assertEqual(default_since(CFG, CAL, t), et_dt(D2, dt.time(10, 5)))
        self.assertEqual(default_since(CFG, CAL, et_dt(D2, dt.time(10, 5))), et_dt(D2, dt.time(9, 30)))
        self.assertEqual(pick_mode(CFG, CAL, et_dt(D2, dt.time(15, 50))), "prebell")
        self.assertEqual(pick_mode(CFG, CAL, et_dt(D2, dt.time(16, 20))), "eod")
        half = dt.date(2026, 12, 24)
        self.assertEqual(pick_mode(CFG, CAL, et_dt(half, dt.time(13, 5))), "eod")


class SeriesTests(unittest.TestCase):
    def test_volume_average_excludes_current_bar(self):
        bars = flat_day(D1, 100.0) + day_bars(D2, [100.0, 100.0], [1000.0, 3000.0], start=100.0)
        S = series(bars, et_dt(D2, dt.time(16, 0)))
        i = S.day_index[D2][0] + 1
        self.assertAlmostEqual(S.vavg[i], 1000.0)
        self.assertAlmostEqual(S.bars[i].v / S.vavg[i], 3.0)

    def test_incomplete_and_premarket_bars_dropped(self):
        pre = Bar(et_dt(D2, dt.time(9, 0)).astimezone(UTC), 1, 1, 1, 1, 5)
        bars = [pre] + day_bars(D2, [100.0] * 4)
        S = series(bars, et_dt(D2, dt.time(10, 5)))  # 10:00 bar not complete yet
        self.assertEqual(len(S.bars), 2)

    def test_four_hour_anchors(self):
        S = series(flat_day(D1, 100.0), et_dt(D1, dt.time(16, 30)))
        b0, b1 = S.buckets
        self.assertEqual((b0.n, b1.n), (16, 10))
        self.assertEqual(b0.end, et_dt(D1, dt.time(13, 30)))
        self.assertEqual(b1.end, et_dt(D1, dt.time(16, 0)))
        half = dt.date(2026, 11, 27)
        S2 = series(flat_day(half, 100.0, n=14), et_dt(half, dt.time(14, 0)))
        self.assertEqual(len(S2.buckets), 1)
        self.assertEqual(S2.buckets[0].end, et_dt(half, dt.time(13, 0)))


class ScanTests(unittest.TestCase):
    LV = [Level(101.0, "R1", "desk")]

    def _today(self, closes, vols, prev=None):
        prev = prev if prev is not None else flat_day(D1, 100.0)
        return prev + day_bars(D2, closes, vols, start=100.0)

    def test_break_with_volume_after_opening_drive(self):
        closes = [100.0, 100.2, 100.4, 101.5, 101.6]
        vols = [1000, 1000, 1000, 3000, 1000]
        now = et_dt(D2, dt.time(11, 0))
        ev = scan_15m(series(self._today(closes, vols), now), self.LV, ctx_for(D2, now))
        kinds = [e.kind for e in ev if e.kind not in ("touch",)]
        self.assertEqual(kinds, ["break"])

    def test_close_through_without_volume_is_weak(self):
        closes = [100.0, 100.2, 100.4, 101.5]
        vols = [1000, 1000, 1000, 900]
        now = et_dt(D2, dt.time(11, 0))
        ev = scan_15m(series(self._today(closes, vols), now), self.LV, ctx_for(D2, now))
        self.assertIn("weak_close", [e.kind for e in ev])
        self.assertNotIn("break", [e.kind for e in ev])

    def test_opening_drive_promoted_and_failed(self):
        now = et_dt(D2, dt.time(11, 0))
        ok = scan_15m(series(self._today([101.5, 101.8], [3000, 1000]), now), self.LV, ctx_for(D2, now))
        self.assertEqual([e.kind for e in ok], ["prelim", "break"])
        self.assertIn("promoted_from", ok[1].extra)
        self.assertEqual(ok[1].grade, "C")  # opening-drive cap
        bad = scan_15m(series(self._today([101.5, 100.5], [3000, 1000]), now), self.LV, ctx_for(D2, now))
        self.assertEqual([e.kind for e in bad][:2], ["prelim", "prelim_fail"])

    def test_failed_break_then_retest(self):
        closes = [100.0, 100.2, 100.4, 101.5, 100.5, 101.6]
        vols = [1000, 1000, 1000, 3000, 1000, 3000]
        now = et_dt(D2, dt.time(11, 30))
        ev = [e.kind for e in scan_15m(series(self._today(closes, vols), now), self.LV, ctx_for(D2, now))
              if e.kind != "touch"]
        self.assertEqual(ev, ["break", "failed_break", "retest_after_fail"])

    def test_prior_session_failure_blocks_fire(self):
        closes = [100.0, 100.2, 100.4, 101.5]
        vols = [1000, 1000, 1000, 3000]
        now = et_dt(D2, dt.time(11, 0))
        ev = scan_15m(series(self._today(closes, vols), now), self.LV, ctx_for(D2, now), failed_prior={101.0})
        self.assertIn("retest_after_fail", [e.kind for e in ev])
        self.assertNotIn("break", [e.kind for e in ev])

    def test_after_scalp_window_is_swing_candidate(self):
        closes = [100.0] * 10 + [101.5]  # 11th bar starts 12:00 ET
        vols = [1000] * 10 + [3000]
        now = et_dt(D2, dt.time(12, 30))
        ev = scan_15m(series(self._today(closes, vols), now), self.LV, ctx_for(D2, now))
        self.assertEqual([e.kind for e in ev if e.kind != "touch"], ["swing_candidate"])

    def test_touch(self):
        bars = self._today([100.0, 100.2, 100.4], [1000] * 3)
        b = bars[-1]
        bars[-1] = Bar(b.t, b.o, 100.95, b.l, 100.6, b.v)
        now = et_dt(D2, dt.time(10, 30))
        ev = scan_15m(series(bars, now), self.LV, ctx_for(D2, now))
        self.assertEqual([e.kind for e in ev], ["touch"])

    def test_swing_4h_then_official_close(self):
        prev, d = [], D2
        for _ in range(11):  # 11 prior sessions = 22 complete 4H buckets of history
            d = CAL.prev_trading_day(d)
            prev = flat_day(d, 100.0) + prev
        closes = [100.0] * 15 + [101.5] + [101.6] * 10
        vols = [1000] * 15 + [9000] + [1000] * 10
        bars = prev + day_bars(D2, closes, vols, start=100.0)
        mid = et_dt(D2, dt.time(13, 35))
        sw = scan_swing(prepare("TST", bars, CAL, CFG, mid), self.LV, ctx_for(D2, mid), "hourly")
        self.assertEqual([(e.kind, e.prov) for e in sw], [("swing_confirmed", True)])
        end = et_dt(D2, dt.time(16, 20))
        sw2 = scan_swing(prepare("TST", bars, CAL, CFG, end), self.LV, ctx_for(D2, end), "eod")
        self.assertIn("swing_official_ok", [e.kind for e in sw2])

    def test_grade(self):
        self.assertEqual(grade(CFG, 0.6, 0.8, 1.6, 1, 1, False)[0], "A")
        self.assertEqual(grade(CFG, 0.6, 0.8, 1.6, 1, 1, True)[0], "C")
        self.assertEqual(grade(CFG, 0.3, 0.8, 1.3, 0, 1, False)[0], "B")
        self.assertEqual(grade(CFG, 0.6, 0.8, 1.6, -1, 1, False)[0], "C")


class MiscTests(unittest.TestCase):
    def test_contract_estimate_skips_holiday_short_expiry(self):
        c = contract_estimate("SPY", 727.39, 1, D2, CAL)
        self.assertEqual((c["type"], c["strike"], c["expiry"], c["dte"]), ("CALL", 728.0, "2026-12-31", 13))
        p = contract_estimate("MU", 806.37, -1, D2, CAL)
        self.assertEqual((p["type"], p["strike"]), ("PUT", 805.0))

    def test_plan_and_merge(self):
        date, lv, em = parse_plan("DATE 2026-12-21\nSPY PIV=725.29 R1=727.64, 719.24 EM=5.2\nNASDAQ:QQQ 676.49")
        self.assertEqual(date, dt.date(2026, 12, 21))
        self.assertEqual([(x.name, x.p) for x in lv["SPY"]], [("PIV", 725.29), ("R1", 727.64), ("P3", 719.24)])
        self.assertEqual(em["SPY"], 5.2)
        self.assertIn("QQQ", lv)
        m = merge_levels([lv["SPY"], [Level(725.30, "S1", "desk")]], 0.02)
        self.assertEqual([x.name for x in m if abs(x.p - 725.29) < 0.1], ["PIV/S1"])

    def test_rsi_and_forward(self):
        self.assertEqual(wilder_rsi([1, 2, 3, 4], 2), 100.0)
        bars = flat_day(D1, 100.0) + day_bars(D2, [100.0, 101.0, 102.0, 101.5], start=100.0)
        S = series(bars, et_dt(D2, dt.time(16, 30)))
        i = S.day_index[D2][0]
        f = forward(S, i, 1, 100.0, 1.0)
        self.assertEqual(f["h2"]["mfe"], 2.05)
        self.assertEqual(f["first"], "fav")


class RunTests(unittest.TestCase):
    def test_run_window_and_message_style(self):
        prev = flat_day(D1, 100.0)
        closes = [100.0, 100.2, 100.4, 101.5, 101.6, 101.7, 101.8, 101.9]
        vols = [1000, 1000, 1000, 3000, 1000, 1000, 1000, 1000]
        bars = {"TST": prev + day_bars(D2, closes, vols, start=100.0)}
        desk = {"TST": [Level(101.0, "R1", "desk"), Level(103.0, "R2", "desk"), Level(99.0, "S1", "desk")]}
        meta = {"close_dates": {"TST": "2026-12-17"}, "watch_mode": False}
        cfg = dict(CFG, symbols={"US_STOCK": ["TST"]})
        now = et_dt(D2, dt.time(11, 5)).astimezone(UTC)
        res = run(cfg, bars, desk, meta, None, now)
        self.assertTrue(res["deliver"])
        self.assertEqual([e["kind"] for e in res["new_events"] if e["kind"] != "touch"], ["break"])
        msg = compose(res, cfg)
        self.assertNotIn("```", msg)
        self.assertIsNone(re.search(r"[٠-٩]", msg))
        for bad in ("اشتري", "بيع", "buy", "sell"):
            self.assertNotIn(bad, msg.lower())
        self.assertIn("TST فوق 101.00 (R1)", msg)
        self.assertIn("المقاومة الجاية: 103.00 (R2)", msg)
        # the next run's window does not repeat it
        res2 = run(cfg, bars, desk, meta, None, et_dt(D2, dt.time(12, 5)).astimezone(UTC))
        self.assertEqual([e["kind"] for e in res2["new_events"] if e["kind"] == "break"], [])

    def test_second_feed_disagreement_is_flagged(self):
        prev = flat_day(D1, 100.0)
        closes = [100.0, 100.2, 100.4, 101.5, 101.6]
        vols = [1000, 1000, 1000, 3000, 1000]
        main = prev + day_bars(D2, closes, vols, start=100.0)
        second = [Bar(b.t, b.o, b.h, b.l, (100.9 if k == len(main) - 2 else b.c), b.v) for k, b in enumerate(main)]
        desk = {"TST": [Level(101.0, "R1", "desk")]}
        cfg = dict(CFG, symbols={"US_STOCK": ["TST"]})
        res = run(cfg, {"TST": main}, desk, {}, None, et_dt(D2, dt.time(11, 5)).astimezone(UTC),
                  verify_bars={"TST": second})
        self.assertEqual(res["items"][0]["verify"]["status"], "disagree")
        self.assertIn("«الكسر غير مؤكد عبر المصدرين»", compose(res, cfg))

    def test_lines_fit_the_phone(self):
        prev = flat_day(D1, 100.0)
        bars = {"TST": prev + day_bars(D2, [100.0, 100.2, 100.4, 101.5], [1000, 1000, 1000, 3000], start=100.0)}
        cfg = dict(CFG, symbols={"US_STOCK": ["TST"]})
        res = run(cfg, bars, {"TST": [Level(101.0, "R1", "desk")]}, {}, None,
                  et_dt(D2, dt.time(11, 5)).astimezone(UTC))
        for line in compose(res, cfg).splitlines():
            self.assertLessEqual(len(line), 70, line)

    def test_stale_levels_warn_but_still_run(self):
        bars = {"TST": flat_day(D1, 100.0) + day_bars(D2, [100.0, 101.5, 101.6, 101.7, 101.8],
                                                      [1000, 1000, 1000, 3000, 1000], start=100.0)}
        desk = {"TST": [Level(101.0, "R1", "desk")]}
        meta = {"close_dates": {"TST": "2026-12-15"}, "watch_mode": False}
        cfg = dict(CFG, symbols={"US_STOCK": ["TST"]})
        res = run(cfg, bars, desk, meta, None, et_dt(D2, dt.time(11, 5)).astimezone(UTC))
        self.assertTrue(any("2026-12-15" in w for w in res["warnings"]))

    def test_no_data_is_reported_not_silent(self):
        cfg = dict(CFG, symbols={"US_STOCK": ["TST"]})
        res = run(cfg, {}, {"TST": [Level(101.0, "R1", "desk")]}, {}, None,
                  et_dt(D2, dt.time(11, 5)).astimezone(UTC))
        self.assertTrue(res["blind"] and res["deliver"])
        self.assertIn("البيانات مش واصلة", compose(res, cfg))

    def test_closed_day_is_silent(self):
        res = run(CFG, {}, {}, {}, None, et_dt(dt.date(2026, 12, 25), dt.time(11, 5)).astimezone(UTC))
        self.assertFalse(res["deliver"])
        self.assertEqual(res["mode"], "closed")


if __name__ == "__main__":
    unittest.main()
