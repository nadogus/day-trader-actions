"""Shadow test, short arm (.github/automation/shadow_short.py): the mirror of the long rules.

SYNTHETIC five-minute bars (not market data), 2026-10-19. Opening range high 102, low 100, midpoint 101
unless a test says otherwise. A short's stop is ABOVE the entry, its target below.
"""

import contextlib
import csv
import io
import json
import os
import shutil
import tempfile
import unittest

from _load import load, ROOT
from test_shadow import make_chart, flat_bar, OPEN_TS, DAY, OR as LONG_OR

shadow = load(os.path.join(".github", "automation"), "shadow")
ss = load(os.path.join(".github", "automation"), "shadow_short")
em = shadow.load_entry_module()
xm = ss.load_exit_module()
sc = ss.load_scan_module()

# range 9:30-9:45: high 102.0, low 100.0 -> mid 101.0
OR = [(101.0, 102.0, 100.5, 101.0), (101.0, 101.5, 100.0, 100.5), (100.5, 101.0, 100.2, 100.8)]


def bars_for(or_bars, rest, back=100.5):
    out = list(or_bars)
    for i in range(3, 78):
        out.append(rest.get(i, flat_bar(back)))
    return out


def fill(rest, start, price, end=78):
    for i in range(start, end):
        rest.setdefault(i, flat_bar(price))
    return rest


class ShortBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="shadow-short-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.charts = os.path.join(self.tmp, "charts")
        os.makedirs(self.charts)
        self.data = os.path.join(self.tmp, "data")
        os.makedirs(os.path.join(self.data, "trader"))

    def write_charts(self, charts):
        for sym, bars in charts.items():
            with open(os.path.join(self.charts, sym + ".json"), "w", encoding="utf-8") as fh:
                json.dump(make_chart(bars, sym), fh)

    def write_lists(self, long_syms, short_syms):
        with open(os.path.join(self.data, "trader", "watchlist.json"), "w", encoding="utf-8") as fh:
            json.dump({"mode": "orb", "as_of": DAY + " 10:15", "hits": [{"symbol": s} for s in long_syms]}, fh)
        p = os.path.join(self.tmp, "short.json")
        with open(p, "w", encoding="utf-8") as fh:
            json.dump({"mode": "orb_short", "as_of": DAY + " 10:15 ET", "hits": [{"symbol": s} for s in short_syms]}, fh)
        return p

    def run_main(self, extra=(), data=None):
        data = data or self.data
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            code = shadow.main(["--data", data, "--offline", self.charts, "--date", DAY] + list(extra))
        self.assertEqual(code, 0)
        return buf.getvalue()

    def read(self, name, data=None):
        with open(os.path.join(data or self.data, "shadow", name), encoding="utf-8", newline="") as fh:
            return fh.read()

    def short_rows(self, charts):
        self.write_charts(charts)
        p = self.write_lists([], list(charts))
        self.run_main(["--short", "--short-watchlist", p])
        with open(os.path.join(self.data, "shadow", "trades_short.csv"), encoding="utf-8", newline="") as fh:
            return {r["symbol"]: r for r in csv.DictReader(fh)}


class ShortTrades(ShortBase):
    def test_a_trigger_after_the_list_target_hit(self):
        rest = {12: (100.4, 100.5, 99.3, 99.4), 20: (99.4, 99.5, 96.1, 96.5)}
        fill(rest, 21, 96.5)
        r = self.short_rows({"AAA": bars_for(OR, rest)})["AAA"]
        self.assertEqual(r["status"], "traded")
        self.assertEqual(r["trigger_time"], "10:35 AM")
        self.assertEqual(r["entry_time"], "10:35")
        self.assertEqual(r["entry"], "99.4000")
        self.assertEqual(r["stop"], "101.0000")
        self.assertEqual(r["risk"], "1.6000")
        self.assertEqual(r["target"], "96.2000")
        self.assertEqual(r["outcome"], "target")
        self.assertEqual(r["exit_price"], "96.2000")
        self.assertEqual(r["r_gross"], "2.000")
        self.assertAlmostEqual(float(r["r_net"]), (3.2 - 0.0005 * (99.4 + 96.2)) / 1.6, places=3)
        self.assertNotIn("late entry", r["note"])

    def test_b_early_trigger_is_sold_at_the_1015_open(self):
        rest = {4: (100.4, 100.5, 99.3, 99.5), 9: (98.5, 98.6, 98.4, 98.5), 20: (98.5, 98.6, 93.0, 93.2)}
        fill(rest, 10, 98.5)
        r = self.short_rows({"BBB": bars_for(OR, rest)})["BBB"]
        self.assertEqual(r["status"], "traded")
        self.assertEqual(r["entry_time"], "10:15")
        self.assertEqual(r["entry"], "98.5000")
        self.assertEqual(r["stop"], "101.0000")
        self.assertEqual(r["target"], "93.5000")
        self.assertTrue(r["outcome"].startswith("target"))
        self.assertAlmostEqual(float(r["r_gross"]), 2.0, places=2)
        self.assertIn("late entry", r["note"])

    def test_c_early_trigger_already_at_the_stop_is_stale(self):
        rest = {4: (100.4, 100.5, 99.3, 99.5), 9: (101.2, 101.3, 101.1, 101.2)}
        fill(rest, 10, 101.2)
        r = self.short_rows({"CCC": bars_for(OR, rest)})["CCC"]
        self.assertEqual(r["status"], "stale")
        self.assertEqual(r["r_net"], "")

    def test_d_stop_and_target_in_one_bar_is_the_stop(self):
        rest = {12: (100.4, 100.5, 99.3, 99.4), 13: (99.4, 101.5, 96.0, 99.0)}
        fill(rest, 14, 99.0)
        r = self.short_rows({"DDD": bars_for(OR, rest)})["DDD"]
        self.assertEqual(r["outcome"], "stop (same bar as target)")
        self.assertEqual(r["exit_price"], "101.0000")
        self.assertEqual(r["r_gross"], "-1.000")

    def test_e_gap_above_the_stop_fills_at_the_open(self):
        rest = {12: (100.4, 100.5, 99.3, 99.4), 13: (101.5, 101.8, 101.4, 101.6)}
        fill(rest, 14, 101.6)
        r = self.short_rows({"EEE": bars_for(OR, rest)})["EEE"]
        self.assertEqual(r["outcome"], "stop (gap)")
        self.assertEqual(r["exit_price"], "101.5000")
        self.assertAlmostEqual(float(r["r_gross"]), (99.4 - 101.5) / 1.6, places=2)

    def test_f_risk_below_round_trip_cost_is_no_risk(self):
        narrow = [(100.05, 100.1, 100.0, 100.05)] * 3
        rest = {12: (100.0, 100.0, 99.9, 99.98)}
        r = self.short_rows({"FFF": bars_for(narrow, rest, back=100.05)})["FFF"]
        self.assertEqual(r["status"], "no risk")
        self.assertEqual(r["r_net"], "")
        self.assertIn("below the minimum", r["note"])

    def test_g_no_move_is_flat_at_1555(self):
        rest = {12: (100.4, 100.5, 99.3, 99.4)}
        fill(rest, 13, 100.5)
        r = self.short_rows({"GGG": bars_for(OR, rest)})["GGG"]
        self.assertEqual(r["outcome"], "flat")
        self.assertEqual(r["exit_time"], "15:55")
        self.assertEqual(r["exit_price"], "100.5000")
        self.assertAlmostEqual(float(r["r_gross"]), (99.4 - 100.5) / 1.6, places=2)

    def test_h_stop_rounds_up_to_the_cent(self):
        import datetime
        plan, why = ss.short_plan(99.4, 102.00, 100.01, "10:35", datetime.date(2026, 10, 19), xm)
        self.assertIsNone(why)
        self.assertEqual(plan["stop"], 101.01)
        self.assertAlmostEqual(plan["risk"], 1.61)
        self.assertAlmostEqual(plan["target"], 96.18)
        self.assertEqual(plan["flat_by"], "15:55")

    def test_plan_refusals(self):
        import datetime
        d = datetime.date(2026, 10, 19)
        self.assertIsNotNone(ss.short_plan(101.5, 102.0, 100.0, "10:35", d, xm)[1])      # stop at/below entry
        self.assertIsNotNone(ss.short_plan(100.99, 102.0, 100.0, "10:35", d, xm)[1])     # risk under 0.05 %
        self.assertIsNotNone(ss.short_plan(0.0, 102.0, 100.0, "10:35", d, xm)[1])        # price not above 0
        self.assertIsNotNone(ss.short_plan(30.0, 40.0, 102.0, "10:35", d, xm)[1])        # high below low
        self.assertIsNotNone(ss.short_plan(1.0, 5.0, 3.0, "10:35", d, xm)[1])            # target 1 - 2*3 <= 0
        self.assertIsNotNone(ss.short_plan(99.4, 102.0, 100.0, "15:55", d, xm)[1])       # no time left to hold


class Symmetry(unittest.TestCase):
    def test_negate_twice_is_identity_and_swaps_highs_lows(self):
        ch = em.parse_chart(json.dumps(make_chart(bars_for(OR, {12: (100.4, 100.5, 99.3, 99.4)}), "TSLA")), "TSLA")
        neg = ss.negate_chart(ch)
        self.assertEqual(neg["bars"][1]["h"], -ch["bars"][1]["l"])
        self.assertEqual(neg["bars"][1]["l"], -ch["bars"][1]["h"])
        self.assertEqual(neg["bars"][1]["o"], -ch["bars"][1]["o"])
        self.assertEqual(neg["bars"][1]["t"], ch["bars"][1]["t"])
        self.assertEqual(neg["bars"][1]["v"], ch["bars"][1]["v"])
        self.assertEqual(ss.negate_chart(neg)["bars"], ch["bars"])

    def test_short_trigger_is_the_long_rule_on_the_negated_chart(self):
        import datetime
        ch = em.parse_chart(json.dumps(make_chart(bars_for(OR, {12: (100.4, 100.5, 99.3, 99.4)}), "TSLA")), "TSLA")
        now = em.eastern_to_utc(datetime.datetime(2026, 10, 19, 15, 55))
        res = em.evaluate(ss.negate_chart(ch), now)
        t = ss.short_trigger(ch, datetime.date(2026, 10, 19), em)
        self.assertEqual(t["status"], "triggered")
        self.assertEqual(t["trigger"]["price"], -res["trigger"]["price"])
        self.assertEqual(t["trigger"]["time"], res["trigger"]["time"])
        self.assertEqual(t["trigger"]["bar_start"], res["trigger"]["bar_start"])
        self.assertEqual(t["or_high"], -res["opening_range"]["low"])
        self.assertEqual(t["or_low"], -res["opening_range"]["high"])
        self.assertEqual((t["trigger"]["price"], t["or_high"], t["or_low"]), (99.4, 102.0, 100.0))

    def test_no_break_below_the_range_is_no_trigger(self):
        import datetime
        ch = em.parse_chart(json.dumps(make_chart(bars_for(OR, {}), "TSLA")), "TSLA")
        t = ss.short_trigger(ch, datetime.date(2026, 10, 19), em)
        self.assertNotEqual(t["status"], "triggered")
        self.assertIsNone(t["trigger"])

    def test_no_trigger_note_uses_real_positive_prices(self):
        import datetime
        ch = em.parse_chart(json.dumps(make_chart(bars_for(OR, {}), "TSLA")), "TSLA")
        t = ss.short_trigger(ch, datetime.date(2026, 10, 19), em)
        self.assertNotIn("$-", t["reason"])
        self.assertIn("range low $100.00", t["reason"])
        self.assertNotIn("high", t["reason"])

    def test_walk_on_negated_bars_is_the_mirror_walk(self):
        import datetime
        ch = em.parse_chart(json.dumps(make_chart(bars_for(OR, {13: (99.4, 101.5, 96.0, 99.0)}), "TSLA")), "TSLA")
        day = datetime.date(2026, 10, 19)
        nb = ss.negate_bars(ch["bars"])
        t, px, out = shadow.walk(nb, {"stop": -101.0, "target": -96.2, "flat_by": "15:55", "_bar_start": "10:30"}, day, em)
        self.assertEqual((px, out), (-101.0, "stop (same bar as target)"))
        # and the same hand-made check on the real bars: the first bar from 10:35 touches 101.0 first
        self.assertEqual(t, "10:35")


def series(closes, highs=None, lows=None, vol=1000, day_open=OPEN_TS):
    n = len(closes)
    return {"t": [day_open + 300 * i for i in range(n)], "c": list(closes), "o": list(closes),
            "h": highs, "l": lows, "v": [vol] * n, "meta": {}}


class ScanShort(unittest.TestCase):
    CUT = None

    def setUp(self):
        import datetime
        self.day = datetime.date(2026, 10, 19)
        self.cut = datetime.datetime(2026, 10, 19, 10, 15)

    def full(self, closes, vol=1000):
        # 9 bars: range 9:30-9:45 closes 100, lows 99.5, highs 100.5; later bars from `closes`
        c = [100.0, 100.0, 100.0] + closes
        h = [100.5] * 3 + [x + 0.1 for x in closes]
        lo = [99.5] * 3 + [x - 0.1 for x in closes]
        return series(c, h, lo, vol), series(c, None, None, vol)

    def scan_run(self, spec, **kw):
        stage1, full = {}, {}
        for sym, (closes, vol) in spec.items():
            full[sym], stage1[sym] = self.full(closes, vol)
        asked = []

        def confirm(sym):
            asked.append(sym)
            return full[sym]
        res = ss.scan_orb_short(sc, stage1, list(spec), self.day, self.cut, 15, kw.get("min_price", 5.0),
                                kw.get("min_volume", 0), confirm, kw.get("max_confirm"))
        return res, asked

    def test_candidate_and_hit(self):
        down = [100.0, 99.0, 99.2, 99.3, 99.4, 99.5]            # bar 4 closes 99.0 < range low 99.5
        near = [100.0, 99.9, 100.0, 100.0, 100.0, 100.0]        # 99.9 <= min range close 100 but not under 99.5
        (hits, counts, failed), asked = self.scan_run({"DOWN": (down, 1000), "NEAR": (near, 1000)})
        self.assertEqual([h["symbol"] for h in hits], ["DOWN"])
        self.assertEqual(counts["candidates"], 2)
        self.assertEqual(counts["confirmed"], 2)
        h = hits[0]
        self.assertEqual((h["price"], h["or_high"], h["or_low"], h["bar_start"]), (99.0, 100.5, 99.5, "09:50"))
        self.assertEqual(h["at"], "9:55 AM")
        self.assertNotIn("_t", h)
        self.assertEqual(h["setups"], ["orb_short"])
        self.assertEqual(failed, {})

    def test_up_move_is_not_a_candidate(self):
        (hits, counts, _), asked = self.scan_run({"UP": ([101.0, 102.0, 103.0, 104.0, 105.0, 106.0], 1000)})
        self.assertEqual(hits, [])
        self.assertEqual(counts["candidates"], 0)
        self.assertEqual(asked, [])

    def test_price_floor(self):
        # a cheap stock: the last close is under min_price 5
        stage1 = {"CHEAP": series([4.0] * 9, None, None, 1000)}
        hits, counts, _ = ss.scan_orb_short(sc, stage1, ["CHEAP"], self.day, self.cut, 15, 5.0, 0, None, None)
        self.assertEqual(counts["illiquid"], 1)
        self.assertEqual(counts["scanned"], 0)

    def test_top_n_cap_by_price_times_volume(self):
        down = [100.0, 99.0, 99.2, 99.3, 99.4, 99.5]
        spec = {"LOW": (down, 100), "MID": (down, 500), "TOP": (down, 900)}
        (hits, counts, _), asked = self.scan_run(spec, max_confirm=2)
        self.assertEqual(asked, ["TOP", "MID"])
        self.assertEqual(counts["unconfirmed"], 1)
        self.assertEqual(counts["candidates"], 3)
        self.assertEqual(sorted(h["symbol"] for h in hits), ["MID", "TOP"])

    def test_symbol_missing_a_bar_is_unusable(self):
        down = [100.0, 99.0, 99.2, 99.3, 99.4, 99.5]
        stage1, _ = self.full(down)[::-1]
        stage1["t"] = stage1["t"][:4] + stage1["t"][5:]
        stage1["c"] = stage1["c"][:4] + stage1["c"][5:]
        stage1["v"] = stage1["v"][:4] + stage1["v"][5:]
        hits, counts, _ = ss.scan_orb_short(sc, {"GAP": stage1}, ["GAP"], self.day, self.cut, 15, 5.0, 0, None, None)
        self.assertEqual(counts["unusable"], 1)
        self.assertEqual(hits, [])

    def test_failed_confirm_is_reported(self):
        down = [100.0, 99.0, 99.2, 99.3, 99.4, 99.5]
        _, s1 = self.full(down)

        def boom(sym):
            raise sc.ScanError("nope")
        hits, counts, failed = ss.scan_orb_short(sc, {"X": s1}, ["X"], self.day, self.cut, 15, 5.0, 0, boom, None)
        self.assertEqual(failed, {"X": "nope"})
        self.assertEqual(hits, [])

    def test_build_short_list_writes_list_and_saves_charts(self):
        import datetime
        tmp = tempfile.mkdtemp(prefix="shadow-short-list-")
        self.addCleanup(shutil.rmtree, tmp, True)
        os.makedirs(os.path.join(tmp, "trader"))
        with open(os.path.join(tmp, "trader", "universe.txt"), "w", encoding="utf-8") as fh:
            fh.write("DWN|Down Inc\nUPP|Up Inc\n")
        _, spark_down0 = self.full([100.0, 99.0, 99.2, 99.3, 99.4, 99.5])
        full_down, _ = self.full([100.0, 99.0, 99.2, 99.3, 99.4, 99.5])
        text = json.dumps({"chart": {"result": [{"meta": {"symbol": "DWN"}, "timestamp": full_down["t"],
                                                  "indicators": {"quote": [{"open": full_down["o"], "high": full_down["h"],
                                                                            "low": full_down["l"], "close": full_down["c"],
                                                                            "volume": full_down["v"]}]}}], "error": None}})
        _, spark_down = self.full([100.0, 99.0, 99.2, 99.3, 99.4, 99.5])
        spark_down = dict(spark_down)
        _, spark_up = self.full([101.0, 102.0, 103.0, 104.0, 105.0, 106.0])
        saved = (sc.fetch_spark, sc.yahoo_get, sc.PAUSE)
        calls = []
        sc.fetch_spark = lambda syms, rng, interval, pause, a=None: (
            calls.append((rng, interval)) or {"DWN": spark_down, "UPP": spark_up}, {})
        sc.yahoo_get = lambda path: text
        sc.PAUSE = 0
        self.addCleanup(lambda: (setattr(sc, "fetch_spark", saved[0]), setattr(sc, "yahoo_get", saved[1]),
                                 setattr(sc, "PAUSE", saved[2])))
        # 5d window (day is not today). The v8 chart (bar 4 closes 99.5, range low 100.0 -> no hit by close) is NOT
        # what decides here: the stub spark/v8 data below is, and the day's later bars are never read.
        wl = {"filters": {"min_price": 5, "min_volume": 0}, "or_minutes": 15}
        today = datetime.date(2026, 10, 20)
        doc = ss.build_short_list(tmp, self.day, today, wl, sc=sc)
        self.assertEqual(calls, [("5d", "5m")])
        self.assertEqual(doc["mode"], "orb_short")
        self.assertEqual(doc["as_of"], "2026-10-19 10:15 ET")
        self.assertEqual([h["symbol"] for h in doc["hits"]], ["DWN"])
        self.assertEqual(doc["date"], "2026-10-19")
        with open(os.path.join(tmp, "shadow", "short_watchlist.json"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["hits"], doc["hits"])
        with self.assertRaises(sc.ScanError):
            ss.build_short_list(tmp, self.day, datetime.date(2026, 10, 30), wl, sc=sc)


class LongUnchanged(ShortBase):
    def long_charts(self):
        base = lambda extra: [(99.0, 100.0, 98.0, 99.5), (99.5, 100.0, 98.5, 99.4), (99.4, 99.9, 98.6, 99.2)]
        early = {3: (99.4, 100.5, 99.3, 100.4), 4: (100.4, 100.7, 100.3, 100.6),
                 9: (101.5, 101.6, 101.4, 101.5), 20: (101.5, 107.0, 101.4, 106.8)}
        dead = {3: (99.4, 100.5, 99.3, 100.4), 4: (100.4, 100.7, 100.3, 100.6), 5: (100.6, 100.6, 98.0, 98.2),
                6: flat_bar(98.2), 7: flat_bar(98.2), 8: flat_bar(98.2), 9: (98.5, 98.6, 98.4, 98.5)}
        for i in range(10, 78):
            dead[i] = flat_bar(98.5)
        late = {12: (100.0, 100.7, 99.9, 100.6)}
        out = {}
        for sym, rest in (("EARLY", early), ("DEAD", dead), ("LATE", late)):
            bars = list(LONG_OR)
            for i in range(3, 78):
                bars.append(rest.get(i, flat_bar(100.0)))
            out[sym] = bars
        return out

    def test_trades_csv_is_byte_identical_with_the_short_arm(self):
        charts = self.long_charts()
        self.write_charts(charts)
        empty = self.write_lists(list(charts), [])
        self.run_main()
        plain = self.read("trades.csv")
        plain_summary = self.read("summary.md")
        data2 = os.path.join(self.tmp, "data2")
        os.makedirs(os.path.join(data2, "trader"))
        shutil.copy(os.path.join(self.data, "trader", "watchlist.json"), os.path.join(data2, "trader", "watchlist.json"))
        self.run_main(["--short", "--short-watchlist", empty], data=data2)
        self.assertEqual(self.read("trades.csv", data2), plain)
        self.assertTrue(plain.count("\n") >= 4)
        with open(os.path.join(data2, "shadow", "trades_short.csv"), encoding="utf-8") as fh:
            self.assertEqual(len(fh.read().strip().splitlines()), 1)      # header only
        # summary: old lines are an exact prefix up to the first new section
        new = self.read("summary.md", data2)
        marker = "\n## Satış (short) kolu - deneme"
        self.assertIn(marker, new)
        old_cut = plain_summary.split("\n1R = giriş")[0]
        self.assertTrue(new.startswith(old_cut))
        self.assertIn("## Karşılaştırma (yalnızca iki kolun da olduğu günler)", new)
        self.assertIn("## Günlük (long / short)", new)
        self.assertIn("Gerçek sonuç daha kötü olabilir.", new)
        self.assertTrue(new.endswith("Bu bir geçmiş kaydıdır, tahmin değildir.\n"))
        today = self.read("today.md", data2)
        self.assertIn("- **Bugün, short kolu:** 0 işlem, toplam +0.0R", today)
        self.assertNotIn("short", self.read("today.md"))

    def test_write_summary_none_is_the_old_output(self):
        rows = [{"date": DAY, "symbol": "A", "status": "traded", "trigger_time": "10:35 AM", "r_net": "1.5"},
                {"date": DAY, "symbol": "B", "status": "stale", "trigger_time": "9:50 AM", "r_net": ""}]
        p = os.path.join(self.tmp, "s.md")
        a = shadow.write_summary(p, rows, 0.0005)
        b = shadow.write_summary(p, rows, 0.0005, None)
        self.assertEqual(a, b)
        self.assertNotIn("short", "\n".join(a))
        c = shadow.write_summary(p, rows, 0.0005, [dict(rows[0], date=DAY, r_net="-0.5")])
        cut = c.index("## Satış (short) kolu - deneme") - 1
        self.assertEqual(c[:cut], a[:cut])
        self.assertEqual(c[-2:], a[-2:])
        text = "\n".join(c)
        self.assertIn("| Alış (long) | 1 |", text)
        self.assertIn("| Satış (short) | 1 |", text)
        self.assertIn("| Birlikte | 2 |", text)
        self.assertIn("| %s | +1.5 | -0.5 | +1.0 |" % DAY, text)

    def second_data(self):
        data2 = os.path.join(self.tmp, "data2")
        os.makedirs(os.path.join(data2, "trader"))
        shutil.copy(os.path.join(self.data, "trader", "watchlist.json"), os.path.join(data2, "trader", "watchlist.json"))
        return data2

    def test_missing_short_list_skips_the_arm_with_a_note(self):
        charts = self.long_charts()
        self.write_charts(charts)
        self.write_lists(list(charts), [])
        self.run_main()
        plain = self.read("trades.csv")
        data2 = self.second_data()
        out = self.run_main(["--short"], data=data2)      # no short_watchlist.json saved at 10:15
        self.assertIn("::warning::", out)
        self.assertEqual(self.read("trades.csv", data2), plain)
        self.assertNotIn("Satış (short)", self.read("summary.md", data2))
        self.assertIn("short listesi 10:15'te alinamadi", self.read("today.md", data2))
        self.assertFalse(os.path.exists(os.path.join(data2, "shadow", "trades_short.csv")))

    def test_short_list_of_another_day_is_not_used(self):
        charts = self.long_charts()
        self.write_charts(charts)
        self.write_lists(list(charts), [])
        data2 = self.second_data()
        os.makedirs(os.path.join(data2, "shadow"))
        with open(os.path.join(data2, "shadow", "short_watchlist.json"), "w", encoding="utf-8") as fh:
            json.dump({"mode": "orb_short", "date": "2026-10-16", "as_of": "2026-10-16 10:15 ET",
                       "hits": [{"symbol": "EARLY"}]}, fh)
        self.run_main(["--short"], data=data2)
        self.assertIn("short listesi 10:15'te alinamadi", self.read("today.md", data2))
        self.assertFalse(os.path.exists(os.path.join(data2, "shadow", "trades_short.csv")))

    def test_saved_short_list_is_read_and_never_scanned(self):
        rest = {12: (100.4, 100.5, 99.3, 99.4)}
        fill(rest, 13, 100.5)
        self.write_charts({"AAA": bars_for(OR, rest)})
        self.write_lists([], [])
        os.makedirs(os.path.join(self.data, "shadow"))
        with open(os.path.join(self.data, "shadow", "short_watchlist.json"), "w", encoding="utf-8") as fh:
            json.dump({"mode": "orb_short", "date": DAY, "as_of": DAY + " 10:15 ET", "hits": [{"symbol": "AAA"}]}, fh)
        self.run_main(["--short"])
        self.assertIn("AAA", self.read("trades_short.csv"))
        self.assertIn("- **Bugün, short kolu:** 1 işlem", self.read("today.md"))

    def test_short_arm_that_trades_leaves_trades_csv_identical(self):
        charts = self.long_charts()
        self.write_charts(charts)
        self.write_lists(list(charts), [])
        self.run_main()
        plain = self.read("trades.csv")
        rest = {12: (100.4, 100.5, 99.3, 99.4), 20: (99.4, 99.5, 96.1, 96.5)}
        fill(rest, 21, 96.5)
        self.write_charts({"SHT": bars_for(OR, rest)})
        p = self.write_lists(list(charts), ["SHT"])
        data2 = self.second_data()
        self.run_main(["--short", "--short-watchlist", p], data=data2)
        self.assertEqual(self.read("trades.csv", data2), plain)
        self.assertIn("SHT,traded", self.read("trades_short.csv", data2))
        summary = self.read("summary.md", data2)
        self.assertIn("Satış (short) kolu - deneme", summary)
        self.assertIn("- **Bugün, short kolu:** 1 işlem, toplam +1.9R", self.read("today.md", data2))

    def test_short_arm_raising_mid_scan_keeps_long_files_and_old_short_section(self):
        charts = self.long_charts()
        self.write_charts(charts)
        self.write_lists(list(charts), [])
        self.run_main()
        plain = self.read("trades.csv")
        plain_today = self.read("today.md")
        data2 = self.second_data()
        # a day of short history is already saved
        os.makedirs(os.path.join(data2, "shadow"))
        row = {k: "" for k in shadow.FIELDS}
        row.update(date="2026-10-16", symbol="OLD", status="traded", trigger_time="10:35 AM", r_net="1.0", risk="1.0",
                   entry="100.0")
        with open(os.path.join(data2, "shadow", "trades_short.csv"), "w", encoding="utf-8", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=shadow.FIELDS)
            w.writeheader()
            w.writerow(row)
        real = shadow.load_short_module

        def boom_module():
            m = real()

            def boom(*a, **k):
                raise RuntimeError("scan died halfway")
            m.run_short = boom
            return m
        shadow.load_short_module = boom_module
        self.addCleanup(setattr, shadow, "load_short_module", real)
        p = self.write_lists(list(charts), ["EARLY"])
        out = self.run_main(["--short", "--short-watchlist", p], data=data2)
        self.assertIn("::warning::short arm failed: scan died halfway", out)
        self.assertEqual(self.read("trades.csv", data2), plain)
        self.assertIn("Satış (short) kolu - deneme", self.read("summary.md", data2))   # fallback to the saved rows
        today = self.read("today.md", data2)
        self.assertTrue(today.startswith(plain_today.split("- **Başlangıçtan")[0]))
        self.assertIn("scan died halfway", today)

    def test_long_files_exist_before_the_short_arm_starts(self):
        charts = self.long_charts()
        self.write_charts(charts)
        p = self.write_lists(list(charts), ["EARLY"])
        real = shadow.load_short_module
        seen = {}

        def spy():
            m = real()
            orig = m.run_short

            def run_short(*a, **k):
                seen["trades"] = os.path.exists(os.path.join(self.data, "shadow", "trades.csv"))
                seen["summary"] = os.path.exists(os.path.join(self.data, "shadow", "summary.md"))
                seen["today"] = os.path.exists(os.path.join(self.data, "shadow", "today.md"))
                return orig(*a, **k)
            m.run_short = run_short
            return m
        shadow.load_short_module = spy
        self.addCleanup(setattr, shadow, "load_short_module", real)
        self.run_main(["--short", "--short-watchlist", p])
        self.assertEqual(seen, {"trades": True, "summary": True, "today": True})

    def test_short_rerun_replaces_the_day(self):
        rest = {12: (100.4, 100.5, 99.3, 99.4)}
        fill(rest, 13, 100.5)
        self.write_charts({"AAA": bars_for(OR, rest)})
        p = self.write_lists([], ["AAA"])
        self.run_main(["--short", "--short-watchlist", p])
        self.run_main(["--short", "--short-watchlist", p])
        rows = list(csv.DictReader(io.StringIO(self.read("trades_short.csv"))))
        self.assertEqual(len(rows), 1)


if __name__ == "__main__":
    unittest.main()
