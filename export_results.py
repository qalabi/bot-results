#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MT5 demo  ->  results page JSON  +  Arabic daily/monthly report.

Runs on the same Windows PC as MetaTrader 5, with the terminal open and logged in
on the DEMO account. It reads closed trades from the terminal's history and writes
the JSON that index.html reads. Nothing secret is stored and no order is placed.

  python export_results.py --out data/live.json
  python export_results.py --report daily
  python export_results.py --report monthly

Refuses to run on a live account (same guard as the bridge).
"""
import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone

try:
    import MetaTrader5 as mt5
except ImportError:                      # lets --help work without the package
    mt5 = None

SCHEMA = 1
REASON = {}


def _reason_map():
    """Deal reason constants -> page vocabulary (0 when MT5 is absent)."""
    g = lambda n: getattr(mt5, n, None)
    return {
        g("DEAL_REASON_SL"): "stop",
        g("DEAL_REASON_TP"): "take_profit",
        g("DEAL_REASON_SO"): "stop_out",
        g("DEAL_REASON_EXPERT"): "bot",
    }


def normalize_symbol(name):
    """Broker suffixes (XAUUSD.a, EURUSDm) -> the plain code the page shows."""
    if not name:
        return ""
    up = str(name).upper()
    for base in ("XAUUSD", "XAGUSD", "EURUSD", "GBPUSD", "USDJPY", "USDCHF",
                 "USDCAD", "AUDUSD", "NZDUSD", "EURGBP", "EURJPY", "GBPJPY"):
        if up.startswith(base):
            return base
    return up


def connect():
    if mt5 is None:
        sys.exit("MetaTrader5 package missing:  pip install MetaTrader5")
    if not mt5.initialize():
        sys.exit("Could not reach MetaTrader 5. Open the terminal and log in first. "
                 "Error: %s" % (mt5.last_error(),))
    info = mt5.account_info()
    if info is None:
        sys.exit("Terminal is running but not logged in to any account.")
    demo = getattr(mt5, "ACCOUNT_TRADE_MODE_DEMO", 1)
    if info.trade_mode != demo:
        mt5.shutdown()
        sys.exit("REFUSED: account %s is not a demo account (trade_mode=%s). "
                 "This tool only reads demo accounts." % (info.login, info.trade_mode))
    return info


def closed_trades(since):
    """One row per closed position, oldest first."""
    REASON.clear()
    REASON.update(_reason_map())
    deals = mt5.history_deals_get(since, datetime.now() + timedelta(days=1)) or ()
    by_pos = {}
    for d in deals:
        if getattr(d, "type", None) not in (0, 1):        # DEAL_TYPE_BUY / SELL only
            continue
        by_pos.setdefault(d.position_id, []).append(d)

    rows = []
    for pos_id, ds in by_pos.items():
        ds.sort(key=lambda x: (x.time, x.ticket))
        entry = next((x for x in ds if x.entry == 0), None)          # DEAL_ENTRY_IN
        exits = [x for x in ds if x.entry in (1, 3)]                 # OUT / OUT_BY
        if entry is None or not exits:
            continue                                                 # still open
        last = exits[-1]
        gross = sum(x.profit for x in ds)
        comm = sum(x.commission for x in ds)
        swap = sum(x.swap for x in ds)
        fee = sum(getattr(x, "fee", 0.0) for x in ds)
        why = REASON.get(getattr(last, "reason", None), "other")
        cmt = (last.comment or "").lower()
        if "session" in cmt or "close all" in cmt or "23:30" in cmt:
            why = "session_close"
        rows.append({
            "id": pos_id,
            "symbol": normalize_symbol(entry.symbol),
            "broker_symbol": entry.symbol,
            "direction": "buy" if entry.type == 0 else "sell",
            "volume": round(sum(x.volume for x in ds if x.entry == 0), 2),
            "open_time": datetime.fromtimestamp(entry.time, timezone.utc)
                                 .strftime("%Y-%m-%dT%H:%M:%SZ"),
            "close_time": datetime.fromtimestamp(last.time, timezone.utc)
                                  .strftime("%Y-%m-%dT%H:%M:%SZ"),
            "open_price": entry.price,
            "close_price": last.price,
            "sl": getattr(entry, "sl", 0.0) or 0.0,
            "tp": getattr(entry, "tp", 0.0) or 0.0,
            "gross_usd": round(gross, 2),
            "commission_usd": round(comm, 2),
            "swap_usd": round(swap, 2),
            "net_usd": round(gross + comm + swap + fee, 2),
            "close_reason": why,
        })
    rows.sort(key=lambda r: r["close_time"])
    return rows


def totals(rows):
    if not rows:
        return {"closed_trades": 0, "wins": 0, "losses": 0, "win_rate": 0.0,
                "net_usd": 0.0, "gross_profit_usd": 0.0, "gross_loss_usd": 0.0,
                "max_drawdown_usd": 0.0, "best_trade_usd": 0.0,
                "worst_trade_usd": 0.0, "avg_trade_usd": 0.0}
    net = sum(r["net_usd"] for r in rows)
    wins = [r for r in rows if r["net_usd"] > 0]
    losses = [r for r in rows if r["net_usd"] < 0]
    run = peak = dd = 0.0
    for r in rows:
        run += r["net_usd"]
        peak = max(peak, run)
        dd = min(dd, run - peak)
    return {
        "closed_trades": len(rows),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(100.0 * len(wins) / len(rows), 1),
        "net_usd": round(net, 2),
        "gross_profit_usd": round(sum(r["net_usd"] for r in wins), 2),
        "gross_loss_usd": round(sum(r["net_usd"] for r in losses), 2),
        "max_drawdown_usd": round(dd, 2),
        "best_trade_usd": round(max(r["net_usd"] for r in rows), 2),
        "worst_trade_usd": round(min(r["net_usd"] for r in rows), 2),
        "avg_trade_usd": round(net / len(rows), 2),
    }


def equity_curve(rows, start):
    run = float(start or 0.0)
    out = [{"t": rows[0]["open_time"], "balance": round(run, 2)}] if rows else []
    for r in rows:
        run += r["net_usd"]
        out.append({"t": r["close_time"], "balance": round(run, 2)})
    return out


def days(rows, start):
    run = float(start or 0.0)
    out = []
    for r in rows:
        day = r["close_time"][:10]
        if out and out[-1]["date"] == day:
            out[-1]["trades"] += 1
            out[-1]["net_usd"] = round(out[-1]["net_usd"] + r["net_usd"], 2)
        else:
            out.append({"date": day, "trades": 1, "net_usd": r["net_usd"]})
        run += r["net_usd"]
        out[-1]["balance"] = round(run, 2)
    return out


def build(info, since):
    rows = closed_trades(since)
    bal = info.balance
    net_all = totals(rows)["net_usd"]
    start = round(bal - net_all, 2)
    positions = mt5.positions_get() or ()
    return {
        "schema": SCHEMA,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "mode": "demo",
        "account": {
            "type": "demo",
            "broker": info.company,
            "currency": info.currency,
            "leverage": "1:%d" % info.leverage,
            "starting_balance": start,
            "balance": round(bal, 2),
            "equity": round(info.equity, 2),
            "open_positions": len(positions),
        },
        "totals": totals(rows),
        "trades": rows,
        "equity_curve": equity_curve(rows, start),
        "days": days(rows, start),
        "notes": "Demo account. Virtual money, real market prices.",
    }


def write_json(path, payload):
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)
    print("wrote %s  (%d trades, net %+.2f)" %
          (path, len(payload["trades"]), payload["totals"]["net_usd"]))


# ---------------------------------------------------------------- reports
def money(v):
    return ("%+.2f" % v) if v else "0.00"


def _local_day(iso):
    """Deal time is stored in UTC; a day means the machine's local day."""
    d = datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return d.astimezone().date()


def report(payload, kind):
    rows = payload["trades"]
    acc = payload["account"]
    cur = acc.get("currency") or "USD"
    today = datetime.now().date()

    if kind == "daily":
        pick = [r for r in rows if _local_day(r["close_time"]) == today]
        head = "تقرير البوت — %s" % today.strftime("%d/%m/%Y")
    else:
        pick = [r for r in rows
                if (_local_day(r["close_time"]).year, _local_day(r["close_time"]).month)
                == (today.year, today.month)]
        head = "تقرير الشهر — %s" % today.strftime("%m/%Y")

    if not pick:
        return "%s\nمفيش صفقات مقفولة. البوت شغال ومستني." % head

    net = sum(r["net_usd"] for r in pick)
    wins = [r for r in pick if r["net_usd"] > 0]
    best = max(pick, key=lambda r: r["net_usd"])
    worst = min(pick, key=lambda r: r["net_usd"])
    lines = [
        head,
        "صفقات مقفولة: %d" % len(pick),
        "الصافي: %s %s" % (money(net), cur),
        "كسبانة %d · خسرانة %d (%.1f%%)" %
        (len(wins), len(pick) - len(wins), 100.0 * len(wins) / len(pick)),
        "أحسن: %s %s" % (best["symbol"], money(best["net_usd"])),
        "أوحش: %s %s" % (worst["symbol"], money(worst["net_usd"])),
        "الرصيد دلوقتي: %.2f %s" % (acc["balance"], cur),
    ]
    if kind == "monthly":
        per = {}
        for r in pick:
            per.setdefault(r["symbol"], [0, 0.0])
            per[r["symbol"]][0] += 1
            per[r["symbol"]][1] += r["net_usd"]
        lines.append("— لكل زوج —")
        for sym, (n, v) in sorted(per.items(), key=lambda kv: -kv[1][1]):
            lines.append("%s: %d صفقة · %s" % (sym, n, money(v)))
        t = payload["totals"]
        lines.append("أقصى تراجع من بداية الديمو: %s %s" %
                     (money(t["max_drawdown_usd"]), cur))
    lines.append("حساب ديمو — مش فلوس حقيقية.")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description="MT5 demo -> results page JSON")
    ap.add_argument("--out", default="data/live.json", help="JSON path the page reads")
    ap.add_argument("--since", default="2026-11-01", help="history start date YYYY-MM-DD")
    ap.add_argument("--report", choices=["daily", "monthly"], help="print a report instead")
    ap.add_argument("--data", help="read an existing JSON for --report (skips MT5)")
    args = ap.parse_args()

    since = datetime.strptime(args.since, "%Y-%m-%d")

    if args.report and args.data and os.path.exists(args.data):
        payload = json.load(open(args.data, encoding="utf-8"))
    else:
        info = connect()
        payload = build(info, since)
        mt5.shutdown()
        if not args.report:
            write_json(args.out, payload)

    if args.report:
        print(report(payload, args.report))


if __name__ == "__main__":
    main()
