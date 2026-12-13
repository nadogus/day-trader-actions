#!/usr/bin/env python3
"""Shadow test (gölge takip): what would today's ORB hits have done?

Runs after the close. No broker, no orders, no money. For every hit in the
10:15 ORB watchlist it uses the ORIGINAL tools, unchanged:

  trader-entry  check SYMBOL --now "<date> 15:55"   -> did the setup trigger, and where
  trader-exit   plan --from <entry.json>            -> the stop and target (defaults: OR midpoint, 2R)

then walks the day's real 5-minute bars after the entry bar:
  - the stop is hit first   -> loss (a gap through the stop fills at the bar's open)
  - the target is hit first -> win  (a gap through the target fills at the bar's open)
  - both inside one bar     -> counted as the STOP (pessimistic: 5-minute bars hide the order)
  - neither by flat_by      -> closed at the 15:50 bar's close (15:55)
A cost per side (default 0.05 %) is taken off every trade for slippage/spread.
A trade whose risk (entry - stop) is below one cent or the round-trip cost is "no risk": not counted.

    python .github/automation/shadow.py --data data                  # today (New York)
    python .github/automation/shadow.py --data data --date 2026-11-10
    python .github/automation/shadow.py --data data --offline DIR --watchlist FILE --date D   # tests

Writes data/shadow/trades.csv (one row per hit, re-running a day replaces that
day) and data/shadow/summary.md.

--short adds the mirror image (satış kolu, see shadow_short.py): breakdowns below
the opening-range low, written to data/shadow/trades_short.csv. It READS the list
data/shadow/short_watchlist.json that orb.yml saves live at 10:15 (never a 16:20 scan:
the day's volume would be lookahead). The long files are written first and do not change.
"""

import argparse
import csv
import datetime
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ONE_CENT = 0.01  # risk floor; see min_risk()
FIELDS = ["date", "symbol", "status", "trigger_time", "entry", "stop", "target", "risk",
          "exit_time", "exit_price", "outcome", "r_gross", "r_net", "pct_net", "note", "entry_time"]


def min_risk(entry, cost):
    """Smallest risk that counts as a trade: one cent AND the round-trip cost (so cost can never exceed 1R)."""
    return max(ONE_CENT, 2.0 * cost * entry)


def no_risk_note(risk, floor):
    return "risk %.4f is below the minimum %.4f (round-trip cost): not counted" % (risk, floor)


def reclassify(rows, cost):
    """Old rows traded with a risk below the minimum become 'no risk' (self-healing of old data)."""
    for r in rows:
        if r.get("status") != "traded":
            continue
        risk, entry = fnum(r.get("risk")), fnum(r.get("entry"))
        if risk is None or entry is None:
            continue
        floor = min_risk(entry, cost)
        if risk < floor - 1e-9:
            r.update(status="no risk", exit_time="", exit_price="", r_gross="", r_net="", pct_net="")
            note = no_risk_note(risk, floor)
            r["note"] = "%s; %s" % (r["note"], note) if r.get("note") else note
    return rows


def load_entry_module():
    spec = importlib.util.spec_from_file_location("trader_entry", os.path.join(ROOT, "trader-entry", "entry.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_short_module():
    spec = importlib.util.spec_from_file_location("shadow_short", os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                                              "shadow_short.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_json(args):
    p = subprocess.run([sys.executable] + args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    out = p.stdout.decode("utf-8", "replace")
    try:
        return p.returncode, json.loads(out), p.stderr.decode("utf-8", "replace")
    except ValueError:
        return p.returncode, None, (p.stderr.decode("utf-8", "replace") or out).strip()


def clock_minutes(text):
    """"9:50 AM" / "10:00 AM" / "15:55" -> minutes since midnight. Plain string
    sorting is wrong here ("10:00 AM" < "9:50 AM"). Unknown/empty sorts last."""
    text = (text or "").strip()
    for fmt in ("%I:%M %p", "%H:%M"):
        try:
            t = datetime.datetime.strptime(text, fmt)
            return t.hour * 60 + t.minute
        except ValueError:
            pass
    return 24 * 60


def hhmm(entry, ts):
    return entry.to_eastern(entry.utc_of(ts)).strftime("%H:%M")


def walk(bars, plan, day, entry_mod):
    """-> (exit_time, exit_price, outcome)"""
    stop, target = plan["stop"], plan["target"]
    flat = plan.get("flat_by") or "15:55"
    trig_start = plan["_bar_start"]
    last = None
    for b in bars:
        t = entry_mod.to_eastern(entry_mod.utc_of(b["t"]))
        if t.date() != day:
            continue
        start = t.strftime("%H:%M")
        if start <= trig_start:
            continue
        end = (t + datetime.timedelta(minutes=5)).strftime("%H:%M")
        if end > flat:
            break
        if b["o"] <= stop:
            return start, b["o"], "stop (gap)"
        if b["o"] >= target:
            return start, b["o"], "target (gap)"
        hit_stop, hit_target = b["l"] <= stop, b["h"] >= target
        if hit_stop:
            return start, stop, "stop" + (" (same bar as target)" if hit_target else "")
        if hit_target:
            return start, target, "target"
        last = (end, b["c"])
    if last is None:
        return None, None, "no bars after entry"
    flat_bar = (datetime.datetime.strptime(flat, "%H:%M") - datetime.timedelta(minutes=5)).strftime("%H:%M")
    if last[0] < flat_bar:
        return None, None, "data ends at %s, before %s: not counted" % (last[0], flat)
    return last[0], last[1], "flat"


def first_three(day_rows):
    """The day's first 3 signals by real clock time (ties: symbol)."""
    return sorted(day_rows, key=lambda r: (clock_minutes(r["trigger_time"]), r["symbol"]))[:3]


def late_entry(bars, day, entry_mod, at):
    """The list is only known at `at` (10:15). A setup that triggered earlier
    cannot be bought at its trigger price: the first fill you could really get
    is the open of the first 5-minute bar that starts at or after `at`.
    -> (bar_start "HH:MM", open price, previous bar start "HH:MM") or None"""
    cut = clock_minutes(at)
    for b in bars:
        t = entry_mod.to_eastern(entry_mod.utc_of(b["t"]))
        if t.date() != day:
            continue
        if t.hour * 60 + t.minute >= cut:
            prev = t - datetime.timedelta(minutes=5)
            return t.strftime("%H:%M"), float(b["o"]), prev.strftime("%H:%M")
    return None


def read_rows(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def fnum(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def stats(rows):
    rs = [fnum(r["r_net"]) for r in rows if fnum(r["r_net"]) is not None]
    if not rs:
        return None
    wins = [r for r in rs if r > 0]
    losses = [r for r in rs if r <= 0]
    eq = peak = dd = 0.0
    for r in rs:
        eq += r
        peak = max(peak, eq)
        dd = min(dd, eq - peak)
    return {"n": len(rs), "win_rate": 100.0 * len(wins) / len(rs), "avg": sum(rs) / len(rs),
            "total": sum(rs), "avg_win": sum(wins) / len(wins) if wins else 0.0,
            "avg_loss": sum(losses) / len(losses) if losses else 0.0, "max_dd": dd}


def _row_order(r):
    return (r["date"], clock_minutes(r["trigger_time"]), r["symbol"])


def short_summary(lines, block, rows, short_rows):
    """Appends the short arm (deneme): its two blocks, a comparison on the days both arms ran, a daily table."""
    traded_l = [r for r in rows if r["status"] == "traded"]
    traded_s = [r for r in short_rows if r["status"] == "traded"]
    days_s = sorted({r["date"] for r in short_rows})
    first3 = []
    for d in days_s:
        first3 += first_three([r for r in traded_s if r["date"] == d])
    lines += ["", "## Satış (short) kolu - deneme", "",
              "Kural: alışın aynası. 10:15 listesi = açılış aralığının altına kapanan ilk mum; stop = aralık ortası "
              "(yukarı yuvarlanır), hedef = girişin 2R altı, 15:55'te kapanış. Aynı mumda stop ve hedef = stop. Aynı maliyet.", "",
              "Gölge takip açığa satış kısıtlarını yok sayar: ödünç hisse bulunamaması, ödünç ücreti, SSR (%10 düşüşte "
              "uptick kuralı), HTB listeleri. Gerçek sonuç daha kötü olabilir.", ""]
    block("Tüm sinyaller", traded_s, "###")
    block("İlk 3 sinyal", first3, "###")
    both = sorted({r["date"] for r in rows} & set(days_s))
    lines += ["## Karşılaştırma (yalnızca iki kolun da olduğu günler)", ""]
    if not both:
        lines += ["Henüz ortak gün yok.", ""]
    else:
        lg = [r for r in traded_l if r["date"] in both]
        sh_ = [r for r in traded_s if r["date"] in both]
        lines += ["| Kol | İşlem | Kazanma | Ort. R | Toplam R | En kötü düşüş |", "| --- | --- | --- | --- | --- | --- |"]
        for name, rs in (("Alış (long)", lg), ("Satış (short)", sh_),
                         ("Birlikte", sorted(lg + sh_, key=_row_order))):
            s = stats(rs)
            lines.append("| %s | %s |" % (name, ("%d | %%%.0f | %+.2f | %+.1f | %.1f" % (
                s["n"], s["win_rate"], s["avg"], s["total"], s["max_dd"])) if s else "0 | - | - | - | -"))
        lines.append("")
    all_days = sorted({r["date"] for r in rows} | set(days_s))
    lines += ["## Günlük (long / short)", "", "| Gün | Long R | Short R | Toplam |", "| --- | --- | --- | --- |"]
    for d in all_days[-30:]:
        sl = stats([r for r in traded_l if r["date"] == d])
        ss = stats([r for r in traded_s if r["date"] == d])
        tot = (sl["total"] if sl else 0.0) + (ss["total"] if ss else 0.0)
        lines.append("| %s | %s | %s | %s |" % (d, "%+.1f" % sl["total"] if sl else "-",
                                               "%+.1f" % ss["total"] if ss else "-", "%+.1f" % tot if sl or ss else "-"))


def write_summary(path, rows, cost, short_rows=None):
    traded = [r for r in rows if r["status"] == "traded"]
    days = sorted({r["date"] for r in rows})
    first3 = []
    for d in days:
        first3 += first_three([r for r in traded if r["date"] == d])
    lines = ["# Gölge takip özeti (sanal, para yok)", "",
             "Kural: orijinal ORB girişi, orijinal plan (stop = açılış aralığı ortası, hedef = 2R), "
             "15:55'te kapanış. Liste 10:15'te çıktığı için ondan önce tetiklenenler 10:15 mumunun açılışından girilir "
             "(stop aynı, hedef yeni girişe göre 2R; fiyat o an stopun altındaysa işlem yok). Aynı mumda stop ve hedef = stop sayılır. Taraf başı maliyet %%%.2f. Riski gidiş-dönüş maliyetinden (veya 1 sentten) küçük olan işlem sayılmaz." % (cost * 100), "",
             "Gün sayısı: %d. Toplam tarama sonucu: %d, işleme dönüşen: %d." % (len(days), len(rows), len(traded)), ""]

    def block(title, rs, h="##"):
        s = stats(rs)
        lines.append(h + " " + title)
        lines.append("")
        if not s:
            lines.append("Henüz işlem yok.")
        else:
            lines.extend(["| İşlem | Kazanma oranı | Ortalama R | Toplam R | Ort. kazanç R | Ort. kayıp R | En kötü düşüş R |",
                      "| --- | --- | --- | --- | --- | --- | --- |",
                      "| %d | %%%.0f | %+.2f | %+.1f | %+.2f | %+.2f | %.1f |" % (
                          s["n"], s["win_rate"], s["avg"], s["total"], s["avg_win"], s["avg_loss"], s["max_dd"])])
        lines.append("")

    block("Tüm sinyaller", traded)
    block("Her günün ilk 3 sinyali (gerçekçi senaryo)", first3)
    lines += ["## Günlük", "", "| Gün | İşlem | Toplam R |", "| --- | --- | --- |"]
    for d in days[-30:]:
        s = stats([r for r in traded if r["date"] == d])
        lines.append("| %s | %d | %s |" % (d, s["n"] if s else 0, "%+.1f" % s["total"] if s else "-"))
    if short_rows is not None:
        short_summary(lines, block, rows, short_rows)
    lines += ["", "1R = giriş ile stop arasındaki fark. +2R = riske edilenin iki katı kazanç.",
              "Bu bir geçmiş kaydıdır, tahmin değildir."]
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    return lines


class ShortListMissing(Exception):
    pass


class _Self(object):
    """The few shadow functions the short arm reuses (passed in, so shadow_short never imports shadow)."""
    min_risk = staticmethod(min_risk)
    no_risk_note = staticmethod(no_risk_note)
    clock_minutes = staticmethod(clock_minutes)
    late_entry = staticmethod(late_entry)
    walk = staticmethod(walk)


SELF = _Self()


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--date", help="YYYY-MM-DD New York (default today)")
    ap.add_argument("--watchlist", help="default <data>/trader/watchlist.json")
    ap.add_argument("--offline", help="folder of saved Yahoo 5m charts <TICKER>.json (tests)")
    ap.add_argument("--list-time", default="10:15",
                    help="New York time the watchlist exists (default 10:15): setups that triggered earlier "
                         "are entered at the open of the first bar from this time, not at their old trigger")
    ap.add_argument("--cost", type=float, default=0.0005, help="cost per side as a fraction (default 0.0005)")
    ap.add_argument("--short", action="store_true",
                    help="also run the mirror-image short arm (trades_short.csv, short_watchlist.json)")
    ap.add_argument("--short-watchlist", help="a short list file (tests); default <data>/shadow/short_watchlist.json, "
                                              "saved live at 10:15 by shadow_short.py")
    a = ap.parse_args(argv)

    em = load_entry_module()
    data = os.path.abspath(a.data)
    today = em.to_eastern(em.utc_now()).date()
    day = datetime.date.fromisoformat(a.date) if a.date else today
    out_dir = os.path.join(data, "shadow")
    os.makedirs(out_dir, exist_ok=True)
    csv_path = os.path.join(out_dir, "trades.csv")

    stale = os.path.join(out_dir, "today.md")
    if os.path.exists(stale):
        os.remove(stale)  # never re-post an old day's report
    is_open, why = em.trading_day(day)
    if not is_open:
        print("%s is not a trading day (%s): nothing to test." % (day, why))
        return 0

    wl_path = a.watchlist or os.path.join(data, "trader", "watchlist.json")
    try:
        with open(wl_path, encoding="utf-8") as fh:
            wl = json.load(fh)
    except (OSError, ValueError) as e:
        print("::error::no readable watchlist at %s: %s" % (wl_path, e))
        return 1
    if wl.get("mode") != "orb" or not str(wl.get("as_of", "")).startswith(day.isoformat()):
        print("::error::the watchlist is not today's ORB scan (mode=%s, as_of=%s): did orb.yml run?"
              % (wl.get("mode"), wl.get("as_of")))
        return 1
    symbols = []
    for h in wl.get("hits", []):
        s = str(h.get("symbol") or "").upper()
        if s and s not in symbols:
            symbols.append(s)

    now = "%s 15:55" % day.isoformat()
    tmp = tempfile.mkdtemp(prefix="shadow-")
    charts = a.offline or os.path.join(tmp, "charts")
    os.makedirs(charts, exist_ok=True)
    new_rows = []
    for sym in symbols:
        row = {k: "" for k in FIELDS}
        row.update(date=day.isoformat(), symbol=sym)
        try:
            if not a.offline:
                text = em.yahoo_get(em.chart_path(sym, em.chart_range(day, today, "5m"), "5m"))
                with open(os.path.join(charts, em.yahoo_symbol(sym) + ".json"), "w", encoding="utf-8") as fh:
                    fh.write(text)
                time.sleep(0.4)
            chart = em.get_chart(sym, "5m", day=day, offline=charts, today=today)
        except Exception as e:  # one bad ticker must not stop the rest
            row.update(status="error", note="chart: %s" % e)
            new_rows.append(row)
            continue
        ej = os.path.join(tmp, sym + "-entry.json")
        code, res, err = run_json([os.path.join(ROOT, "trader-entry", "entry.py"), "check", sym,
                                   "--now", now, "--offline", charts, "--json", "--write", ej])
        if not res or res.get("status") != "triggered":
            row.update(status="no trigger", note=(res or {}).get("reason") or err[-200:])
            new_rows.append(row)
            continue
        pj = os.path.join(tmp, sym + "-plan.json")
        code, plan, err = run_json([os.path.join(ROOT, "trader-exit", "exit.py"), "plan", "--from", ej,
                                    "--now", now, "--json", "--write", pj])
        if not plan or plan.get("stop") is None or plan.get("target") is None:
            row.update(status="no plan", note=err[-200:])
            new_rows.append(row)
            continue
        plan["_bar_start"] = res["trigger"]["bar_start"]
        notes = list(plan.get("warnings") or [])
        entry_time = res["trigger"]["close_time"]
        if clock_minutes(entry_time) < clock_minutes(a.list_time):
            # triggered before the list existed: enter at the first real fill, same stop, same R multiple
            late = late_entry(chart["bars"], day, em, a.list_time)
            if late is None:
                row.update(status="no entry", trigger_time=res["trigger"]["time"],
                           note="no bar from %s to enter on" % a.list_time)
                new_rows.append(row)
                continue
            bar_start, open_px, prev_start = late
            stop0 = float(plan["stop"])
            if open_px <= stop0 + 1e-9:
                row.update(status="stale", trigger_time=res["trigger"]["time"],
                           note="at %s the price %.2f was already at/below the stop %.2f: setup dead, not bought"
                                % (bar_start, open_px, stop0))
                new_rows.append(row)
                continue
            floor = min_risk(open_px, a.cost)
            if open_px - stop0 < floor - 1e-9:
                row.update(status="no risk", trigger_time=res["trigger"]["time"], entry="%.4f" % open_px,
                           stop="%.4f" % stop0, risk="%.4f" % (open_px - stop0), entry_time=bar_start,
                           note=no_risk_note(open_px - stop0, floor))
                new_rows.append(row)
                continue
            plan = dict(plan)
            plan["entry"] = open_px
            plan["target"] = open_px + float(plan.get("target_r") or 2.0) * (open_px - stop0)
            plan["_bar_start"] = prev_start
            entry_time = bar_start
            notes.append("late entry: triggered %s, bought at the %s open" % (res["trigger"]["time"], bar_start))
        t, px, outcome = walk(chart["bars"], plan, day, em)
        entry, stop = float(plan["entry"]), float(plan["stop"])
        risk = entry - stop
        status = "traded" if px is not None else "no exit"
        floor = min_risk(entry, a.cost)
        if risk < floor - 1e-9:
            status, px = "no risk", None
            notes.append(no_risk_note(risk, floor))
        row.update(status=status, trigger_time=res["trigger"]["time"],
                   entry="%.4f" % entry, stop="%.4f" % stop, target="%.4f" % float(plan["target"]),
                   risk="%.4f" % risk, outcome=outcome, note="; ".join(notes), entry_time=entry_time)
        if px is not None:
            gross = px - entry
            net = gross - a.cost * (entry + px)
            row.update(exit_time=t, exit_price="%.4f" % px, r_gross="%.3f" % (gross / risk),
                       r_net="%.3f" % (net / risk), pct_net="%.3f" % (100.0 * net / entry))
        new_rows.append(row)

    # 1. the long arm is written FIRST, whatever the short arm does afterwards
    old_rows = reclassify([r for r in read_rows(csv_path) if r.get("date") != day.isoformat()], a.cost)
    rows = old_rows + new_rows
    rows.sort(key=lambda r: (r["date"], clock_minutes(r["trigger_time"]), r["symbol"]))
    with open(csv_path, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)
    spath = os.path.join(out_dir, "trades_short.csv")
    # rows the short arm already saved (earlier days): kept in the summary even if the arm fails today
    short_all = read_rows(spath) if a.short and os.path.exists(spath) else None
    short_today = None
    summary = write_summary(os.path.join(out_dir, "summary.md"), rows, a.cost, short_all)

    traded = [r for r in new_rows if r["status"] == "traded"]
    s = stats(traded)
    head = "%s: %d hits, %d traded%s" % (day, len(new_rows), len(traded),
                                        ", total %+.1fR net" % s["total"] if s else "")
    print(head)
    for r in new_rows:
        print("  %-6s %-10s %s %s %s" % (r["symbol"], r["status"], r["trigger_time"], r["outcome"], r["r_net"]))

    def write_today(short_line=None):
        # the daily report posted to the GitHub issue (shadow.yml)
        ts = stats(traded)
        day_first3 = first_three(traded)
        f3 = stats(day_first3)
        allt = stats([r for r in rows if r["status"] == "traded"])
        n_days = len({r["date"] for r in rows})
        rep = ["## %s gölge takip (sanal, para yok)" % day.isoformat(), "",
               "Tarama sonucu: %d hisse, işleme dönüşen: %d." % (len(new_rows), len(traded)), ""]
        if ts:
            wins = sum(1 for r in traded if fnum(r["r_net"]) > 0)
            rep += ["- **Bugün, tüm sinyaller:** %d işlem, %d kazanç / %d kayıp, toplam **%+.1fR**" % (
                        ts["n"], wins, ts["n"] - wins, ts["total"]),
                    "- **Bugün, ilk 3 sinyal:** toplam **%+.1fR** (%s)" % (
                        f3["total"], ", ".join("%s %s" % (r["symbol"], r["r_net"]) for r in day_first3))]
        else:
            rep.append("- Bugün işlem yok.")
        if allt:
            rep += ["- **Başlangıçtan beri (%d gün):** %d işlem, kazanma %%%.0f, ortalama %+.2fR, toplam %+.1fR, en kötü düşüş %.1fR" % (
                        n_days, allt["n"], allt["win_rate"], allt["avg"], allt["total"], allt["max_dd"])]
        if short_line:
            rep.append(short_line)
        rep += ["", "Ayrıntı: `results` dalı, `shadow/summary.md` ve `shadow/trades.csv`.",
                "1R = giriş ile stop arasındaki fark. Tek gün bir şey kanıtlamaz."]
        with open(os.path.join(out_dir, "today.md"), "w", encoding="utf-8") as fh:
            fh.write("\n".join(rep) + "\n")

    write_today()

    # 2. the short arm (deneme): reads the list saved live at 10:15, never scans at 16:20
    if a.short:
        short_line = None
        try:
            ss = load_short_module()
            xm = ss.load_exit_module()
            swl_path = a.short_watchlist or os.path.join(out_dir, "short_watchlist.json")
            try:
                with open(swl_path, encoding="utf-8") as fh:
                    swl = json.load(fh)
                if not isinstance(swl, dict) or swl.get("mode") != "orb_short" \
                        or not str(swl.get("as_of", "")).startswith(day.isoformat()) \
                        or str(swl.get("date") or day.isoformat()) != day.isoformat():
                    raise ValueError("it is not the short list of %s" % day.isoformat())
            except (OSError, ValueError) as e:
                raise ShortListMissing("%s: %s" % (os.path.basename(swl_path), e))
            ssyms = []
            for h in swl.get("hits", []):
                s_ = str(h.get("symbol") or "").upper()
                if s_ and s_ not in ssyms:
                    ssyms.append(s_)
            sdir = charts
            if not a.offline:
                sdir = os.path.join(tmp, "charts_short")
                os.makedirs(sdir, exist_ok=True)
                for sym in ssyms:
                    try:
                        text = em.yahoo_get(em.chart_path(sym, em.chart_range(day, today, "5m"), "5m"))
                        with open(os.path.join(sdir, em.yahoo_symbol(sym) + ".json"), "w", encoding="utf-8") as fh:
                            fh.write(text)
                        time.sleep(0.4)
                    except Exception:
                        pass  # run_short marks the ticker as an error row
            short_today = ss.run_short(ssyms, day, today, sdir, em, xm, SELF, a.cost, a.list_time, FIELDS)
            old_s = reclassify([r for r in read_rows(spath) if r.get("date") != day.isoformat()], a.cost)
            short_all = old_s + short_today
            short_all.sort(key=lambda r: (r["date"], clock_minutes(r["trigger_time"]), r["symbol"]))
            with open(spath, "w", encoding="utf-8", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=FIELDS)
                w.writeheader()
                w.writerows(short_all)
            st = [r for r in short_today if r["status"] == "traded"]
            sst = stats(st)
            short_line = "- **Bugün, short kolu:** %d işlem, toplam %+.1fR" % (len(st), sst["total"] if sst else 0.0)
        except ShortListMissing as e:
            print("::warning::short list missing: %s" % e)
            short_line = "- **Bugün, short kolu:** short listesi 10:15'te alinamadi (%s)" % e
        except Exception as e:  # the short arm is a trial: it must never cost the long outputs
            print("::warning::short arm failed: %s" % e)
            short_line = "- **Bugün, short kolu:** hata verdi, atlandı (%s)" % e
        summary = write_summary(os.path.join(out_dir, "summary.md"), rows, a.cost, short_all)
        write_today(short_line)

    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write("## Bugün: %s\n\n" % head + "\n".join(summary) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
