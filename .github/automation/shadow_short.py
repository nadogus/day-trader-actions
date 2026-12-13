#!/usr/bin/env python3
"""Gölge takip, satış (short) kolu: the mirror image of the long shadow test.

No broker, no orders, no money, standard library only. The original tools
(trader-scanner, trader-entry, trader-exit) are long-only and stay untouched;
this file mirrors their rules for the short side:

  list   : first completed 5-minute bar (up to 10:15) that CLOSES below the opening-range low
  entry  : trader-entry's own evaluate() on the NEGATED chart (prices x -1), mapped back
  plan   : stop = opening-range midpoint rounded UP to the cent, target = entry - 2R
  walk   : shadow.walk() on the negated bars (stop first on a tie, gaps fill at the open)

shadow.py calls run_short() when it is started with --short. Short selling
frictions (no shares to borrow, borrow fees, the SSR uptick rule, hard-to-borrow
lists) are NOT modelled: the real result could be worse.
"""

import datetime
import importlib.util
import json
import os
import time
from decimal import Decimal, ROUND_CEILING

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _load(folder, fname, name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, folder, fname))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_scan_module():
    return _load("trader-scanner", "scan.py", "trader_scan")


def load_exit_module():
    return _load("trader-exit", "exit.py", "trader_exit")


# ---------------------------------------------------------------- the mirror

def negate_chart(ch):
    """Prices x -1 (o, c -> -o, -c; h -> -l; l -> -h). Time, volume, meta unchanged."""
    bars = []
    for b in ch["bars"]:
        nb = dict(b)
        nb["o"], nb["c"] = -b["o"], -b["c"]
        nb["h"], nb["l"] = -b["l"], -b["h"]
        bars.append(nb)
    out = dict(ch)
    out["bars"] = bars
    return out


def negate_bars(bars):
    return negate_chart({"bars": bars})["bars"]


# ---------------------------------------------------------------- stage 1 + 2: the short list

def orb_candidate_short(bars, n_range):
    """Closes only: some completed bar after the range closed at or below the lowest close of the range."""
    bottom = min(b["c"] for b in bars[:n_range])
    return any(b["c"] <= bottom for b in bars[n_range:])


def orb_hit_short(sc, bars, n_range):
    """Real highs and lows: the first completed bar to CLOSE below the range low."""
    rng = bars[:n_range]
    if any(b["h"] is None or b["l"] is None for b in rng):
        return None
    oh = max(b["h"] for b in rng)
    ol = min(b["l"] for b in rng)
    for k in range(n_range, len(bars)):
        b = bars[k]
        if b["c"] < ol:
            closes_at = b["start"] + datetime.timedelta(minutes=sc.BAR_MIN)
            return {"price": round(b["c"], 2), "at": sc.clock_label(closes_at),
                    "bar_start": b["start"].strftime("%H:%M"), "bar_index": k,
                    "or_high": round(oh, 2), "or_low": round(ol, 2),
                    "pct_under": round((1 - b["c"] / ol) * 100, 2), "_t": closes_at}
    return None


def scan_orb_short(sc, stage1, symbols, day, cutoff, or_minutes, min_price=0.0, min_volume=0, confirm=None,
                   max_confirm=None):
    """Line-by-line mirror of scan.scan_orb for breakdowns. Same usable(), same floors,
    same top-max_confirm cap by price x volume. Returns (hits, counts, failed)."""
    n_range = or_minutes // sc.BAR_MIN
    counts = {"requested": len(symbols), "fetched": 0, "unusable": 0, "illiquid": 0, "scanned": 0,
              "candidates": 0, "confirmed": 0, "unconfirmed": 0}
    hits, failed, cands = [], {}, []
    for sym in symbols:
        s = stage1.get(sym)
        if not s:
            continue
        counts["fetched"] += 1
        bars = sc.session_bars(s, day, cutoff)
        if not sc.usable(bars, day, cutoff, n_range):
            counts["unusable"] += 1
            continue
        vol = sum(b["v"] for b in bars) if s.get("v") else (s.get("meta") or {}).get("regularMarketVolume") or 0
        if bars[-1]["c"] < min_price or vol < min_volume:
            counts["illiquid"] += 1
            continue
        counts["scanned"] += 1
        if orb_candidate_short(bars, n_range):
            cands.append((sym, bars, bars[-1]["c"] * vol))
    counts["candidates"] = len(cands)
    if confirm is not None and max_confirm and len(cands) > max_confirm:
        cands.sort(key=lambda x: -x[2])
        counts["unconfirmed"] = len(cands) - max_confirm
        cands = cands[:max_confirm]
    for sym, bars, _ in cands:
        full = bars
        if confirm is not None:
            try:
                s2 = confirm(sym)
            except sc.ScanError as e:
                failed[sym] = str(e)
                continue
            full = sc.session_bars(s2, day, cutoff)
            if not sc.usable(full, day, cutoff, n_range):
                failed[sym] = "the v8 chart has a missing bar"
                continue
        counts["confirmed"] += 1
        h = orb_hit_short(sc, full, n_range)
        if h:
            hits.append(dict({"symbol": sym, "setups": ["orb_short"]}, **h))
    hits.sort(key=lambda x: (x["_t"], x["symbol"]))
    for h in hits:
        del h["_t"]
    counts["hits"] = len(hits)
    return hits, counts, failed


def build_short_list(data, day, today, wl, sc=None, list_time="10:15", max_confirm=None):
    """Scan the universe for breakdowns as the 10:15 ORB scan does for breakouts and write
    data/shadow/short_watchlist.json. Meant to run LIVE at 10:15 (orb.yml): the volume
    fallback (Yahoo's regularMarketVolume) is only free of lookahead at that moment.
    -> the document (dict). Raises sc.ScanError when it cannot be built."""
    sc = sc or load_scan_module()
    if (today - day).days > 6:
        raise sc.ScanError("Yahoo's free 5-minute history is short: %s is too far back for the short list" % day)
    filt = (wl or {}).get("filters") or {}
    min_price = filt.get("min_price", 5.0)
    min_volume = filt.get("min_volume", 0)
    or_minutes = int((wl or {}).get("or_minutes") or 15)
    symbols = []
    for s in sc.symbols_from_file(os.path.join(data, "trader", "universe.txt")):
        if s not in symbols:
            symbols.append(s)
    if not symbols:
        raise sc.ScanError("no symbols in the universe")
    cutoff = datetime.datetime.combine(day, sc.parse_hhmm(list_time))
    rng = "1d" if day == today else "5d"
    stage1, failed1 = sc.fetch_spark(symbols, rng, "%dm" % sc.BAR_MIN, sc.PAUSE)

    def confirm(sym):
        if sc.PAUSE:
            sc.SLEEP(sc.PAUSE)
        return sc.parse_chart(sc.yahoo_get(sc.chart_path(sym, rng, "%dm" % sc.BAR_MIN)), sym)

    hits, counts, failed2 = scan_orb_short(sc, stage1, symbols, day, cutoff, or_minutes, min_price, min_volume,
                                           confirm, sc.MAX_CONFIRM if max_confirm is None else max_confirm)
    nfailed = len(set(failed1) | set(failed2))
    doc = {"created_by": "shadow_short", "mode": "orb_short", "date": day.isoformat(),
           "as_of": "%s %s ET" % (day.isoformat(), list_time),
           "universe": len(symbols), "scanned": counts["scanned"], "failed": nfailed,
           "unconfirmed": counts["unconfirmed"], "source": "yahoo", "or_minutes": or_minutes, "interval": "5m",
           "filters": {"min_price": min_price, "min_volume": min_volume}, "counts": counts, "hits": hits}
    out = os.path.join(data, "shadow")
    os.makedirs(out, exist_ok=True)
    path = os.path.join(out, "short_watchlist.json")
    with open(path + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2)
        fh.write("\n")
    os.replace(path + ".tmp", path)
    return doc


# ---------------------------------------------------------------- entry + plan

def real_reason(res):
    """entry.py's reason for the negated chart talks about negative prices and the range HIGH.
    Rewrite it with the real positive prices and the range low; other reasons carry no prices."""
    lvl, last = res.get("level"), res.get("last")
    if lvl is None or res.get("status") not in ("waiting", "expired"):
        return res.get("reason") or ""
    low = -lvl
    if res["status"] == "expired":
        return "no close below the range low $%.2f by %s, the last time for a new entry" % (
            low, res.get("no_entries_after"))
    if not last:
        return res.get("reason") or ""
    close = -last["close"]
    gap = close - low
    return "last close $%.2f (%s bar), $%.2f %s the range low $%.2f (%+.2f%%)" % (
        close, last["bar_start"], abs(gap), "over" if gap >= 0 else "under", low, 100.0 * (close / low - 1))


def short_trigger(chart, day, em):
    """trader-entry's rule on the negated chart, mapped back to real prices.
    -> {"status", "reason", "trigger", "or_high", "or_low"}; trigger is None unless triggered."""
    now = em.eastern_to_utc(datetime.datetime.combine(day, datetime.time(15, 55)))
    res = em.evaluate(negate_chart(chart), now)
    if res.get("status") != "triggered":
        return {"status": res.get("status"), "reason": real_reason(res), "trigger": None,
                "or_high": None, "or_low": None}
    tr = dict(res["trigger"])
    tr["price"] = -tr["price"] + 0.0
    tr["close"] = -tr["close"]
    orr = res["opening_range"]
    return {"status": "triggered", "reason": res.get("reason"), "trigger": tr,
            "or_high": -orr["low"] + 0.0, "or_low": -orr["high"] + 0.0}


def ceil_cents(x, xm):
    return xm.D(x).quantize(xm.CENT, rounding=ROUND_CEILING)


def short_plan(entry, or_high, or_low, entry_time, day, xm, target_r=2):
    """-> (plan dict, None) or (None, why). The mirror of trader-exit's or_mid / 2R plan:
    stop rounded UP, risk at least 0.05 % of the entry, target = entry - 2R, flat-by 15:55."""
    e = xm.cents(entry)
    if e <= 0:
        return None, "the entry price must be above $0"
    oh, ol = xm.cents(or_high), xm.cents(or_low)
    if oh <= ol:
        return None, "the opening-range high %s must be above its low %s" % (oh, ol)
    stop = ceil_cents((oh + ol) / 2, xm)
    if stop <= e:
        return None, "the stop %s is at or below the entry %s: a short's stop goes above the entry" % (stop, e)
    risk = stop - e
    if risk < e * xm.MIN_RISK_PCT / 100:
        return None, "the stop is %s above the entry, less than 0.05%% of the price: too tight" % risk
    target = xm.cents(e - Decimal(str(target_r)) * risk)
    if target <= 0:
        return None, "the target works out to %s: not a real price" % target
    try:
        flat_by, _ = xm.resolve_flat_by(day, None, {}, xm.parse_clock(entry_time, "the entry time"))
    except xm.PlanError as ex:
        return None, str(ex)
    return {"entry": float(e), "stop": float(stop), "target": float(target), "risk": float(risk),
            "target_r": float(target_r), "flat_by": flat_by, "warnings": []}, None


# ---------------------------------------------------------------- the day

def run_short(symbols, day, today, charts_dir, em, xm, sh, cost, list_time, fields):
    """One row per short-list hit, mirroring the long main loop in shadow.main().
    `sh` is the shadow module (min_risk, late_entry, walk, clock_minutes, no_risk_note)."""
    rows = []
    for sym in symbols:
        row = {k: "" for k in fields}
        row.update(date=day.isoformat(), symbol=sym)
        try:
            chart = em.get_chart(sym, "5m", day=day, offline=charts_dir, today=today)
        except Exception as e:  # one bad ticker must not stop the rest
            row.update(status="error", note="chart: %s" % e)
            rows.append(row)
            continue
        res = short_trigger(chart, day, em)
        if res["status"] != "triggered":
            row.update(status="no trigger", note=res["reason"] or "")
            rows.append(row)
            continue
        tr = res["trigger"]
        plan, why = short_plan(tr["price"], res["or_high"], res["or_low"], tr["close_time"], day, xm)
        if plan is None:
            row.update(status="no plan", note=why or "")
            rows.append(row)
            continue
        nbars = negate_bars(chart["bars"])
        bar_start = tr["bar_start"]
        notes = list(plan["warnings"])
        entry_time = tr["close_time"]
        entry, stop, target = plan["entry"], plan["stop"], plan["target"]
        if sh.clock_minutes(entry_time) < sh.clock_minutes(list_time):
            late = sh.late_entry(nbars, day, em, list_time)
            if late is None:
                row.update(status="no entry", trigger_time=tr["time"],
                           note="no bar from %s to enter on" % list_time)
                rows.append(row)
                continue
            start, neg_open, prev_start = late
            open_px = -neg_open
            stop0 = stop
            if open_px >= stop0 - 1e-9:
                row.update(status="stale", trigger_time=tr["time"],
                           note="at %s the price %.2f was already at/above the stop %.2f: setup dead, not sold short"
                                % (start, open_px, stop0))
                rows.append(row)
                continue
            floor = sh.min_risk(open_px, cost)
            if stop0 - open_px < floor - 1e-9:
                row.update(status="no risk", trigger_time=tr["time"], entry="%.4f" % open_px,
                           stop="%.4f" % stop0, risk="%.4f" % (stop0 - open_px), entry_time=start,
                           note=sh.no_risk_note(stop0 - open_px, floor))
                rows.append(row)
                continue
            entry = open_px
            target = open_px - plan["target_r"] * (stop0 - open_px)
            bar_start = prev_start
            entry_time = start
            notes.append("late entry: triggered %s, sold short at the %s open" % (tr["time"], start))
        t, npx, outcome = sh.walk(nbars, {"stop": -stop, "target": -target, "flat_by": plan["flat_by"],
                                           "_bar_start": bar_start}, day, em)
        px = None if npx is None else -npx
        risk = stop - entry
        status = "traded" if px is not None else "no exit"
        floor = sh.min_risk(entry, cost)
        if risk < floor - 1e-9:
            status, px = "no risk", None
            notes.append(sh.no_risk_note(risk, floor))
        row.update(status=status, trigger_time=tr["time"], entry="%.4f" % entry, stop="%.4f" % stop,
                   target="%.4f" % target, risk="%.4f" % risk, outcome=outcome, note="; ".join(notes),
                   entry_time=entry_time)
        if px is not None:
            gross = entry - px
            net = gross - cost * (entry + px)
            row.update(exit_time=t, exit_price="%.4f" % px, r_gross="%.3f" % (gross / risk),
                       r_net="%.3f" % (net / risk), pct_net="%.3f" % (100.0 * net / entry))
        rows.append(row)
    return rows


def main(argv=None):
    """Live entry point for the 10:15 ORB job: build and save today's short list."""
    import argparse
    ap = argparse.ArgumentParser(description="Save today's short (breakdown) list, run at 10:15 New York.")
    ap.add_argument("--data", required=True)
    ap.add_argument("--date", help="YYYY-MM-DD New York (default today)")
    ap.add_argument("--list-time", default="10:15")
    ap.add_argument("--max-confirm", type=int, default=None,
                    help="v8 charts to confirm, most traded first (default: the scanner's 200; 0 = all)")
    a = ap.parse_args(argv)
    sc = load_scan_module()
    data = os.path.abspath(a.data)
    today = sc.to_eastern(sc.parse_now(None)).date()
    day = datetime.date.fromisoformat(a.date) if a.date else today
    ok, why = sc.trading_day(day)
    if not ok:
        print("%s is not a trading day (%s): no short list." % (day, why))
        return 0
    wl = {}
    try:
        with open(os.path.join(data, "trader", "watchlist.json"), encoding="utf-8") as fh:
            wl = json.load(fh)
    except (OSError, ValueError):
        pass  # same floors as the long scan when its file is missing
    if not isinstance(wl, dict):
        wl = {}
    t0 = time.time()
    try:
        doc = build_short_list(data, day, today, wl, sc, a.list_time, a.max_confirm)
    except sc.ScanError as e:
        print("shadow_short.py: %s" % e)
        return 1
    print("Short list %s %s ET: %d hits, %d candidates, %d confirmed (%.0f s)." % (
        day, a.list_time, len(doc["hits"]), doc["counts"]["candidates"], doc["counts"]["confirmed"], time.time() - t0))
    for h in doc["hits"][:20]:
        print("  %8s  %-6s %10.2f  range %.2f to %.2f  %.2f%% under" % (
            h["at"], h["symbol"], h["price"], h["or_low"], h["or_high"], h["pct_under"]))
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
