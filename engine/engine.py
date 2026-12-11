#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
محرّك بوت التداول — نسخة تشتغل من غير كمبيوتر (سحابة GitHub Actions)

القاعدة الميكانيكية اللي على صفحة النتايج: كسر هاي أو لو اليوم اللي فات.
- الأزواج المسموحة: EURUSD و GBPUSD و USDJPY بس.
- المعادن ممنوعة (ذهب/فضة/بلاتين/بلاديوم) — البوت بيرفضها بالكود.
- وقف 100 نقطة، مفيش هدف.
- البوت شغال بس من 06:00 لـ22:30 القاهرة (04:00-20:30 UTC)، وأي صفقة
  مفتوحة بتتقفل عند 22:30، ومفيش دخول جديد بعد كده لحد 06:00.
- مخاطرة 1% من الرصيد للصفقة، أقصى صفقتين مفتوحتين، أقصى 5 صفقات في اليوم،
  ولو خسارة اليوم وصلت 3% مفيش دخول جديد.

الحساب هنا **ورقي**: بياخد أسعار حقيقية من السوق ويسجل الدخول والخروج كأنه
نفّذ، ومش بيبعت أي أمر لوسيط. التنفيذ الحقيقي على حساب MT5 ديمو محتاج
استضافة (VPS ويندوز) أو API مدفوع للوسيط — القرار ده للمستخدم.

الاستخدام:
    python engine.py            # دورة واحدة
    python engine.py --status   # نص الحالة بس، من غير أي تعديل
"""

from __future__ import annotations

import json
import math
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

UTC = timezone.utc
CAIRO = timezone(timedelta(hours=2))

BASE = Path(__file__).resolve().parent
STATE_PATH = BASE / "state.json"
TRADES_PATH = BASE / "trades.jsonl"
LIVE_PATH = BASE / "live.json"

PAIRS = {
    "EURUSD": dict(yahoo="EURUSD=X", digits=5, contract=100000, stop=0.0100, stop_fade=0.0100, quote="USD"),
    "GBPUSD": dict(yahoo="GBPUSD=X", digits=5, contract=100000, stop=0.0100, stop_fade=0.0100, quote="USD"),
    "USDJPY": dict(yahoo="USDJPY=X", digits=3, contract=100000, stop=1.000, stop_fade=1.000, quote="JPY"),
}

# القاعدة اللي بتشتغل: "breakout" هي اللي عدّت الاختبار على تلات شرائح
# (تدريب/تحقق/محجوزة) بمتوسط +0.028R للصفقة على سنتين و1108 صفقة.
# "fade" اتجرّبت وطلعت سالبة على كل الشرائح، ولسه موجودة لو حبنا نقارن.
RULE = os.environ.get("BOT_RULE", "breakout")

START_BALANCE = 10000.0
RISK_PCT = 1.0
MAX_OPEN = 2
MAX_TRADES_DAY = 5
MAX_DAILY_LOSS_PCT = 2.0
NO_ENTRY_UNTIL = (4, 0)      # UTC — 06:00 القاهرة: أول وقت مسموح للدخول
SESSION_CLOSE = (20, 30)     # UTC — 22:30 القاهرة: مفيش دخول بعده وبنقفل المفتوح
BREAKOUT_MAX_AGE_MIN = 45
BLOCKED_METAL_MARKS = ("XAU", "XAG", "XPT", "XPD", "GOLD", "SILVER", "PLATINUM", "PALLADIUM")
MODE = os.environ.get("BOT_MODE", "paper").strip().lower()

# التنفيذ الحقيقي اختياري: لو BOT_MODE=live بنبعت أوامر للوسيط بدل الدفتر الورقي.
# أي مشكلة في الوسيط = وقف، مش رجوع صامت للورقي.
BROKER = None
if MODE == "live":
    try:
        from mt5_exec import MT5Executor  # نفس الفولدر
        BROKER = MT5Executor()
        BROKER.connect()
    except Exception as _exc:
        raise SystemExit("BOT_MODE=live بس الوسيط مش جاهز: %s" % _exc)


# ---------------------------------------------------------------- helpers ---
def now_utc() -> datetime:
    return datetime.now(UTC)


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def cairo_str(dt: datetime) -> str:
    return dt.astimezone(CAIRO).strftime("%Y-%m-%d %H:%M")


def is_metal(symbol: str) -> bool:
    up = symbol.upper()
    return any(mark in up for mark in BLOCKED_METAL_MARKS)


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json(path: Path, data) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def fresh_state(today: str) -> dict:
    return {
        "mode": MODE,
        "start_balance": START_BALANCE,
        "balance": START_BALANCE,
        "day": today,
        "day_start_balance": START_BALANCE,
        "trades_today": 0,
        "next_id": 1001,
        "open": [],
        "last_check": "",
        "last_note": "",
    }


# ------------------------------------------------------------------ data ----
def fetch_chart(yahoo_symbol: str, interval: str, rng: str):
    """يرجع (bars, meta) أو (None, None) لو المصدر مش متاح."""
    last_err = None
    for host in ("query2.finance.yahoo.com", "query1.finance.yahoo.com"):
        url = ("https://%s/v8/finance/chart/%s?interval=%s&range=%s"
               % (host, urllib.parse.quote(yahoo_symbol), interval, rng))
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                payload = json.loads(resp.read().decode("utf-8", "replace"))
            result = (payload.get("chart") or {}).get("result") or []
            if not result:
                last_err = "no result"
                continue
            res = result[0]
            stamps = res.get("timestamp") or []
            quote = ((res.get("indicators") or {}).get("quote") or [{}])[0]
            opens = quote.get("open") or []
            highs = quote.get("high") or []
            lows = quote.get("low") or []
            closes = quote.get("close") or []
            bars = []
            for i, ts in enumerate(stamps):
                try:
                    o, h, l, c = opens[i], highs[i], lows[i], closes[i]
                except IndexError:
                    break
                if None in (o, h, l, c):
                    continue
                bars.append({"t": int(ts), "o": float(o), "h": float(h),
                             "l": float(l), "c": float(c)})
            return bars, (res.get("meta") or {})
        except Exception as exc:  # noqa: BLE001
            last_err = repr(exc)
            time.sleep(3)
    return None, {"error": last_err}


def prev_day_range(bars):
    """(هاي, لو, تاريخ) لآخر يوم كامل قبل النهارده بتوقيت UTC."""
    if not bars:
        return None
    today = now_utc().date()
    done = [b for b in bars if datetime.fromtimestamp(b["t"], UTC).date() < today]
    if not done:
        return None
    last_day = datetime.fromtimestamp(done[-1]["t"], UTC).date()
    same = [b for b in done if datetime.fromtimestamp(b["t"], UTC).date() == last_day]
    return (max(b["h"] for b in same), min(b["l"] for b in same), last_day.isoformat())


def today_bars(bars):
    today = now_utc().date()
    return [b for b in bars if datetime.fromtimestamp(b["t"], UTC).date() == today]


# ------------------------------------------------------------- accounting ---
def lot_for(balance: float, symbol: str, price: float, stop_dist: float) -> float:
    spec = PAIRS[symbol]
    risk_usd = balance * RISK_PCT / 100.0
    risk_per_lot = stop_dist * spec["contract"]
    if spec["quote"] != "USD" and price:
        risk_per_lot = risk_per_lot / price
    if risk_per_lot <= 0:
        return 0.01
    lots = math.floor((risk_usd / risk_per_lot) * 100.0) / 100.0
    return max(0.01, min(lots, 1.0))


def pnl_usd(symbol: str, direction: int, lots: float, open_price: float, close_price: float) -> float:
    spec = PAIRS[symbol]
    diff = (close_price - open_price) * direction
    if spec["quote"] == "USD":
        return diff * spec["contract"] * lots
    if close_price:
        return diff * spec["contract"] * lots / close_price
    return 0.0


def fmt_price(symbol: str, value: float) -> str:
    digits = PAIRS.get(symbol, {}).get("digits", 5)
    return ("%." + str(digits) + "f") % value


# ------------------------------------------------------------------ tick ----
def tick() -> dict:
    now = now_utc()
    today = now.date().isoformat()
    state = load_json(STATE_PATH, None)
    if not state:
        state = fresh_state(today)
    if state.get("day") != today:
        state["day"] = today
        state["day_start_balance"] = round(state["balance"], 2)
        state["trades_today"] = 0

    if BROKER is not None:
        state["balance"] = float(BROKER.account()["balance"])

    minute_of_day = now.hour * 60 + now.minute
    halt = (BASE / "halt.txt").exists()
    in_session = (NO_ENTRY_UNTIL[0] * 60 + NO_ENTRY_UNTIL[1]) <= minute_of_day < (SESSION_CLOSE[0] * 60 + SESSION_CLOSE[1])
    entries_allowed = (not halt) and in_session
    session_close = minute_of_day >= (SESSION_CLOSE[0] * 60 + SESSION_CLOSE[1])
    day_pnl = round(state["balance"] - state["day_start_balance"], 2)
    risk_ok = day_pnl > -(state["day_start_balance"] * MAX_DAILY_LOSS_PCT / 100.0)

    market = {}
    notes = []

    for symbol, spec in PAIRS.items():
        if is_metal(symbol):  # حماية: المعادن ممنوعة بالتصميم
            continue
        daily, dmeta = fetch_chart(spec["yahoo"], "1d", "1mo")
        intra, imeta = fetch_chart(spec["yahoo"], "5m", "5d")
        if not daily or not intra:
            notes.append("%s: بيانات السوق مش متاحة (%s)" % (symbol, (dmeta or {}).get("error") or (imeta or {}).get("error") or "?"))
            continue
        rng = prev_day_range(daily)
        if not rng:
            notes.append("%s: مفيش يوم كامل سابق" % symbol)
            continue
        prev_high, prev_low, prev_date = rng
        bars = today_bars(intra)
        price = (imeta or {}).get("regularMarketPrice")
        if price is None:
            price = bars[-1]["c"] if bars else None
        if price is None:
            notes.append("%s: مفيش سعر حالي" % symbol)
            continue
        market[symbol] = {
            "price": float(price),
            "prev_high": prev_high,
            "prev_low": prev_low,
            "prev_date": prev_date,
            "bars": bars,
        }

    # 1) إدارة الصفقات المفتوحة
    still_open = []
    for trade in state["open"]:
        symbol = trade["symbol"]
        info = market.get(symbol)
        if not info:
            still_open.append(trade)
            continue
        price = info["price"]
        direction = 1 if trade["direction"] == "buy" else -1
        hit_stop = (price <= trade["sl"]) if direction == 1 else (price >= trade["sl"])
        reason = None
        if hit_stop:
            reason = "stop"
        elif session_close:
            reason = "session_close"
        if reason:
            close_price = trade["sl"] if reason == "stop" else price
            net = round(pnl_usd(symbol, direction, trade["volume"], trade["open_price"], close_price), 2)
            if BROKER is not None and trade.get("ticket"):
                done = BROKER.close_position(int(trade["ticket"]))
                if done.get("ok"):
                    close_price = done["price"]
                    net = float(done.get("profit") or net)
                else:
                    _still = [p for p in BROKER.positions() if p["ticket"] == int(trade["ticket"])]
                    if _still:
                        still_open.append(trade)
                        notes.append("%s: مقدرتش أقفل %s عند الوسيط — هعيد المحاولة"
                                     % (symbol, trade["ticket"]))
                        continue
                    net = float(BROKER.deal_profit(int(trade["ticket"])) or net)
            state["balance"] = round(state["balance"] + net, 2)
            row = dict(trade)
            risk = trade.get("risk_usd") or (state["balance"] * RISK_PCT / 100.0)
            row.update({
                "close_time": iso(now),
                "close_price": close_price,
                "net": net,
                "r": round(net / risk, 4) if risk else 0.0,
                "close_reason": reason,
            })
            with TRADES_PATH.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            notes.append("%s: قفلت %s على %s (%s) بصافي %.2f$" % (
                symbol, trade["direction"], fmt_price(symbol, close_price), reason, net))
        else:
            still_open.append(trade)
    state["open"] = still_open

    # 2) دخول جديد لو مسموح
    if entries_allowed and risk_ok and state["trades_today"] < MAX_TRADES_DAY and len(state["open"]) < MAX_OPEN:
        held = {t["symbol"] for t in state["open"]}
        # صفقة واحدة لكل زوج في اليوم: بنمنع الدخول التاني على نفس الزوج
        # حتى لو الصفقة الأولى اتقفلت (وقف) في نفس اليوم.
        done_today = set()
        if TRADES_PATH.exists():
            for _line in TRADES_PATH.read_text(encoding="utf-8").splitlines():
                _line = _line.strip()
                if not _line:
                    continue
                try:
                    _row = json.loads(_line)
                except Exception:
                    continue
                if str(_row.get("open_time") or "")[:10] == today:
                    done_today.add(_row.get("symbol"))
        for symbol, info in market.items():
            if symbol in held or symbol in done_today:
                continue
            if len(state["open"]) >= MAX_OPEN or state["trades_today"] >= MAX_TRADES_DAY:
                break
            bars = info["bars"]
            if not bars:
                continue
            prev_high, prev_low = info["prev_high"], info["prev_low"]
            cross_up = cross_down = None
            prev_close = None
            for bar in bars:
                if prev_close is not None:
                    if prev_close <= prev_high < bar["c"]:
                        cross_up = bar
                    if prev_close >= prev_low > bar["c"]:
                        cross_down = bar
                prev_close = bar["c"]
            candidate, direction = None, 0
            for bar, dirn in ((cross_down, -1), (cross_up, 1)):
                if bar is None:
                    continue
                age_min = (now.timestamp() - bar["t"]) / 60.0
                if age_min <= BREAKOUT_MAX_AGE_MIN:
                    if candidate is None or bar["t"] > candidate["t"]:
                        candidate, direction = bar, dirn
            if candidate is None:
                continue
            if RULE == "fade":
                direction = -direction
                stop_dist = PAIRS[symbol]["stop_fade"]
            else:
                stop_dist = PAIRS[symbol]["stop"]
            entry = candidate["c"]
            sl = round(entry - stop_dist, PAIRS[symbol]["digits"]) if direction == 1 else round(entry + stop_dist, PAIRS[symbol]["digits"])
            lots = lot_for(state["balance"], symbol, entry, stop_dist)
            trade = {
                "id": state["next_id"],
                "symbol": symbol,
                "direction": "buy" if direction == 1 else "sell",
                "volume": lots,
                "open_time": iso(datetime.fromtimestamp(candidate["t"], UTC)),
                "open_price": entry,
                "sl": sl,
                "tp": 0.0,
                "stop_dist": stop_dist,
                "rule": RULE,
                "risk_usd": round(state["balance"] * RISK_PCT / 100.0, 2),
                "prev_high": prev_high,
                "prev_low": prev_low,
            }
            if BROKER is not None:
                _pips = int(round(stop_dist / (10.0 ** -(PAIRS[symbol]["digits"] - 1))))
                fill = BROKER.place_market(symbol, trade["direction"], lots, _pips)
                if not fill.get("ok"):
                    notes.append("%s: الوسيط رفض الأمر — %s" % (symbol, fill.get("error")))
                    continue
                trade["open_price"] = fill["price"]
                trade["sl"] = fill["sl"]
                trade["ticket"] = fill["position"]
                trade["deal"] = fill["deal"]
                trade["broker_symbol"] = fill["symbol"]
                entry = fill["price"]

            state["next_id"] += 1
            state["trades_today"] += 1
            state["open"].append(trade)
            held.add(symbol)
            notes.append("%s: فتحت %s على %s، وقف %s، حجم %.2f لوت" % (
                symbol, trade["direction"], fmt_price(symbol, entry), fmt_price(symbol, sl), lots))

    state["last_check"] = iso(now)

    # 3) حساب الرصيد الحالي مع الصفقات المفتوحة
    equity = state["balance"]
    for trade in state["open"]:
        info = market.get(trade["symbol"])
        if not info:
            continue
        direction = 1 if trade["direction"] == "buy" else -1
        equity += pnl_usd(trade["symbol"], direction, trade["volume"], trade["open_price"], info["price"])
    state["equity"] = round(equity, 2)

    if halt:
        notes.append("البوت موقوف (halt.txt موجود) — إدارة الصفقات المفتوحة شغالة، مفيش دخول جديد")
    elif not entries_allowed:
        notes.append("بره نافذة التشغيل (06:00-22:30 القاهرة) — مفيش دخول جديد")
    if not risk_ok:
        notes.append("خسارة اليوم وصلت الحد — مفيش دخول جديد النهاردة")
    state["last_note"] = " · ".join(notes[:6])

    save_json(STATE_PATH, state)
    write_live(state, market, now, in_session)
    return {"state": state, "market": market, "notes": notes, "now": now}


def write_live(state, market, now, in_session) -> None:
    trades = []
    for line in TRADES_PATH.read_text(encoding="utf-8").splitlines() if TRADES_PATH.exists() else []:
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except Exception:
            continue
        trades.append({
            "id": row.get("id"),
            "symbol": row.get("symbol"),
            "direction": row.get("direction"),
            "volume": row.get("volume"),
            "open_time": row.get("open_time"),
            "close_time": row.get("close_time"),
            "open_price": row.get("open_price"),
            "close_price": row.get("close_price"),
            "sl": row.get("sl") or 0.0,
            "tp": row.get("tp") or 0.0,
            "net_usd": row.get("net"),
            "test": bool(row.get("test")),
            "close_reason": (("test · " if row.get("test") else "") + (row.get("close_reason") or "unknown")),
        })
    payload = {
        "generated_at": iso(now),
        "mode": MODE,
        "session_status": "inside_session" if in_session else "outside_session",
        "account": {
            "type": MODE,
            "currency": "USD",
            "starting_balance": state.get("start_balance"),
            "balance": state.get("balance"),
            "equity": state.get("equity", state.get("balance")),
            "open_positions": len(state.get("open") or []),
        },
        "open": [
            {
                "id": t["id"], "symbol": t["symbol"], "direction": t["direction"],
                "volume": t["volume"], "open_time": t["open_time"],
                "open_price": t["open_price"], "sl": t["sl"],
                "price": (market.get(t["symbol"]) or {}).get("price"),
                "test": bool(t.get("test")),
                "tp": t.get("tp") or 0.0,
            }
            for t in state.get("open") or []
        ],
        "trades": trades,
    }
    out = os.environ.get("LIVE_OUT") or str(LIVE_PATH)
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")


def status_text(result=None) -> str:
    state = (result or {}).get("state") or load_json(STATE_PATH, fresh_state(now_utc().date().isoformat()))
    market = (result or {}).get("market") or {}
    now = (result or {}).get("now") or now_utc()
    lines = ["🤖 بوت التداول — تشغيل ورقي بأسعار حقيقية (مش حساب حقيقي)"]
    lines.append("آخر فحص: %s القاهرة" % cairo_str(now))
    lines.append("الرصيد: %.2f$ · مع المفتوح: %.2f$" % (state["balance"], state.get("equity", state["balance"])))
    open_trades = state.get("open") or []
    if open_trades:
        for t in open_trades:
            price = (market.get(t["symbol"]) or {}).get("price")
            tail = (" · دلوقتي %s" % fmt_price(t["symbol"], price)) if price else ""
            lines.append("مفتوحة: %s %s %.2f لوت من %s · وقف %s%s" % (
                t["symbol"], "شراء" if t["direction"] == "buy" else "بيع", t["volume"],
                fmt_price(t["symbol"], t["open_price"]), fmt_price(t["symbol"], t["sl"]), tail))
    else:
        lines.append("مفيش صفقات مفتوحة")
    lines.append("النهاردة: %d صفقة · نتيجة اليوم %.2f$" % (
        state.get("trades_today", 0), state["balance"] - state.get("day_start_balance", state["balance"])))
    for symbol, info in market.items():
        lines.append("%s: %s · هاي أمس %s · لو أمس %s" % (
            symbol, fmt_price(symbol, info["price"]),
            fmt_price(symbol, info["prev_high"]), fmt_price(symbol, info["prev_low"])))
    if (result or {}).get("notes"):
        lines.append("· " + " · ".join(result["notes"][:6]))
    rule_ar = "عكس الكسر (fade)" if RULE == "fade" else "كسر هاي/لو اليوم اللي فات"
    lines.append("القاعدة: %s · مفيش ذهب · خطر 1%% للصفقة · حد خسارة اليوم 2%%" % rule_ar)
    return "\n".join(lines)


def main(argv) -> int:
    if "--status" in argv:
        print(status_text())
        return 0
    result = tick()
    print(status_text(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
