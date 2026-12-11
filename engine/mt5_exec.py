#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
mt5_exec.py — طبقة تنفيذ على MetaTrader 5 (ويندوز). ديمو فقط.

مش موصولة بالمحرّك: engine.py بيفضل على MODE = "paper" لحد ما نوصّلهم على السيرفر.
الملف ده بيعمل اللي المحرّك محتاجه: يدخل صفقة بوقف، يقرأ المفتوح، يقفل صفقة،
ويقرأ نتيجة القفل من الوسيط نفسه (deal ticket) مش من حساب نظري.

الحمايات:
- بيرفض أي حساب مش ديمو (trade_mode != ACCOUNT_TRADE_MODE_DEMO).
- الأزواج المسموحة: EURUSD, GBPUSD, USDJPY بس. المعادن مرفوضة.
- الباسورد من متغير بيئة أو ملف JSON، ومش بيتطبع ولا بيتكتب في اللوج.
- وقف ١٠٠ نقطة افتراضي، مفيش هدف.

الاستخدام:
    python engine/mt5_exec.py --selftest
    python engine/mt5_exec.py --positions
    python engine/mt5_exec.py --order EURUSD buy --lots 0.01 --stop-pips 100
    python engine/mt5_exec.py --close 123456789
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

try:  # كوسول ويندوز cp1252 مش بيعرف يطبع العربي — نضمن إن رسالة الخطأ تطلع JSON سليم
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

try:
    import MetaTrader5 as mt5
except ImportError:  # لينكس / ماك
    mt5 = None

PAIRS = ("EURUSD", "GBPUSD", "USDJPY")
METAL_MARKS = ("XAU", "XAG", "XPT", "XPD", "GOLD", "SILVER")
STOP_PIPS = 100
MAGIC = 770077
COMMENT = "instinct-breakout"
DEVIATION = 30


class NotDemo(RuntimeError):
    pass


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_creds() -> dict:
    """بيانات الدخول: من الملف اللي السيرفر بيحطه (0600) أو من متغيرات البيئة."""
    path = os.environ.get("MT5_CREDS_FILE")
    if path and Path(path).exists():
        return json.loads(Path(path).read_text(encoding="utf-8"))
    return {
        "login": int(os.environ.get("MT5_LOGIN") or 0),
        "password": os.environ.get("MT5_PASSWORD") or "",
        "server": os.environ.get("MT5_SERVER") or "",
    }


def pip_size(info) -> float:
    """نقطة الفوركس: 10 * point للأزواج ٣/٥ خانات، وإلا point."""
    point = float(info.point)
    return point * 10.0 if int(info.digits) in (3, 5) else point


DEFAULT_TERMINAL = r"C:\Program Files\MetaTrader 5\terminal64.exe"


class MT5Executor:
    def __init__(self, path: str | None = None):
        if mt5 is None:
            raise RuntimeError("مكتبة MetaTrader5 مش موجودة (ويندوز بس)")
        self.path = (path or os.environ.get("MT5_TERMINAL_PATH")
                     or (DEFAULT_TERMINAL if os.name == "nt" and os.path.exists(DEFAULT_TERMINAL) else None))
        self._connected = False

    # -- connection --------------------------------------------------------
    def connect(self) -> dict:
        if self._connected:
            return self.account()
        try:
            mt5.shutdown()          # اقفل أي اتصال سابق قبل ما نحاول تاني
        except Exception:
            pass
        # الترمينال بيتفتح من برّه بأمر /login /password /server (workflow step).
        # هنا بنوصّل عليه بس — مفيش بيانات دخول في النداء ده، عشان initialize
        # متحاولش تفتح ترمينال تاني وتعمل IPC timeout.
        ok = mt5.initialize(path=self.path)
        if not ok:
            err = mt5.last_error()
            raise RuntimeError(f"فشل الاتصال بميتاتريدر: {err}")
        info = mt5.account_info()
        if info is None:
            raise RuntimeError("مفيش حساب مسجل دخول في الترمينال")
        if int(info.trade_mode) != int(mt5.ACCOUNT_TRADE_MODE_DEMO):
            mt5.shutdown()
            raise NotDemo("الحساب ده مش ديمو (trade_mode=%s) — البوت مش بيشتغل عليه" % info.trade_mode)
        self._connected = True
        return self.account()

    def account(self) -> dict:
        info = mt5.account_info()
        if info is None:
            raise RuntimeError("مفيش بيانات حساب")
        return {
            "login": int(info.login),
            "server": info.server,
            "demo": int(info.trade_mode) == int(mt5.ACCOUNT_TRADE_MODE_DEMO),
            "currency": info.currency,
            "balance": round(float(info.balance), 2),
            "equity": round(float(info.equity), 2),
            "leverage": int(info.leverage),
        }

    # -- symbols -----------------------------------------------------------
    def resolve(self, symbol: str) -> str:
        """الوسيط بيحط لواحق (EURUSD.a). بنجيب الاسم الحقيقي."""
        if mt5.symbol_info(symbol) is not None:
            mt5.symbol_select(symbol, True)
            return symbol
        for sym in mt5.symbols_get() or []:
            name = sym.name.upper()
            if name.startswith(symbol) and not any(m in name for m in METAL_MARKS):
                mt5.symbol_select(sym.name, True)
                return sym.name
        raise RuntimeError("الزوج %s مش موجود عند الوسيط" % symbol)

    # -- orders ------------------------------------------------------------
    def place_market(self, symbol: str, side: str, lots: float, stop_pips: int = STOP_PIPS) -> dict:
        symbol = symbol.upper()
        if symbol not in PAIRS:
            return {"ok": False, "error": "الزوج مرفوض: %s" % symbol}
        if any(m in symbol for m in METAL_MARKS):
            return {"ok": False, "error": "المعادن ممنوعة"}
        try:
            self.connect()
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        real = self.resolve(symbol)
        info = mt5.symbol_info(real)
        tick = mt5.symbol_info_tick(real)
        if info is None or tick is None:
            return {"ok": False, "error": "مفيش سعر لـ %s" % real}
        buy = side.lower() == "buy"
        price = float(tick.ask if buy else tick.bid)
        dist = pip_size(info) * float(stop_pips)
        sl = round(price - dist, int(info.digits)) if buy else round(price + dist, int(info.digits))
        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": real,
            "volume": float(lots),
            "type": mt5.ORDER_TYPE_BUY if buy else mt5.ORDER_TYPE_SELL,
            "price": price,
            "sl": sl,
            "deviation": DEVIATION,
            "magic": MAGIC,
            "comment": COMMENT,
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": mt5.ORDER_FILLING_IOC,
        }
        result = mt5.order_send(request)
        if result is None:
            return {"ok": False, "error": "order_send رجع فاضي: %s" % mt5.last_error()}
        if result.retcode != mt5.TRADE_RETCODE_DONE:
            return {"ok": False, "error": "retcode %s: %s" % (result.retcode, result.comment)}
        return {
            "ok": True,
            "symbol": real,
            "side": "buy" if buy else "sell",
            "lots": float(lots),
            "price": float(result.price),
            "sl": sl,
            "order": int(result.order),
            "deal": int(result.deal),
            "position": int(getattr(result, "position", 0) or 0) or int(result.order),
            "at": utc_now(),
        }

    def positions(self) -> list:
        self.connect()
        rows = []
        for pos in mt5.positions_get() or []:
            if int(pos.magic) not in (0, MAGIC):
                continue
            rows.append({
                "ticket": int(pos.ticket),
                "symbol": pos.symbol,
                "side": "buy" if int(pos.type) == int(mt5.POSITION_TYPE_BUY) else "sell",
                "volume": float(pos.volume),
                "open_price": float(pos.price_open),
                "sl": float(pos.sl),
                "profit": round(float(pos.profit), 2),
            })
        return rows

    def close_position(self, ticket: int) -> dict:
        self.connect()
        found = [p for p in (mt5.positions_get(ticket=int(ticket)) or [])]
        if not found:
            return {"ok": False, "error": "الصفقة %s مش موجودة (يمكن اتقفلت من الوقف)" % ticket}
        pos = found[0]
        tick = mt5.symbol_info_tick(pos.symbol)
        buy = int(pos.type) == int(mt5.POSITION_TYPE_BUY)
        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": pos.symbol,
            "volume": float(pos.volume),
            "type": mt5.ORDER_TYPE_SELL if buy else mt5.ORDER_TYPE_BUY,
            "position": int(ticket),
            "price": float(tick.bid if buy else tick.ask),
            "deviation": DEVIATION,
            "magic": MAGIC,
            "comment": "instinct-close",
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": mt5.ORDER_FILLING_IOC,
        }
        result = mt5.order_send(request)
        if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
            return {"ok": False, "error": "فشل القفل: %s" % (getattr(result, "comment", mt5.last_error()))}
        return {"ok": True, "ticket": int(ticket), "price": float(result.price),
                "deal": int(result.deal), "profit": self.deal_profit(int(ticket)), "at": utc_now()}

    def deal_profit(self, position_ticket: int) -> float:
        """صافي الصفقة من تاريخ الوسيط (بما فيه العمولة والسواب)."""
        deals = mt5.history_deals_get(position=int(position_ticket)) or []
        return round(sum(float(d.profit) + float(d.swap) + float(d.commission) for d in deals), 2)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="MT5 executor (demo only)")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--selftest", action="store_true")
    group.add_argument("--positions", action="store_true")
    group.add_argument("--order", metavar="SYMBOL")
    group.add_argument("--close", metavar="TICKET", type=int)
    parser.add_argument("--side", choices=("buy", "sell"), default="buy")
    parser.add_argument("--lots", type=float, default=0.01)
    parser.add_argument("--stop-pips", type=int, default=STOP_PIPS)
    args = parser.parse_args(argv)

    if mt5 is None:
        print(json.dumps({"ok": False, "error": "MetaTrader5 مش متسطبة (ويندوز بس)"}, ensure_ascii=False))
        return 2
    try:
        ex = MT5Executor()
        if args.selftest:
            print(json.dumps({"ok": True, "result": ex.connect()}, ensure_ascii=False))
        elif args.positions:
            ex.connect()
            print(json.dumps({"ok": True, "result": ex.positions()}, ensure_ascii=False))
        elif args.close:
            print(json.dumps(ex.close_position(int(args.close)), ensure_ascii=False))
        else:
            print(json.dumps(ex.place_market(args.order, args.side, args.lots, args.stop_pips), ensure_ascii=False))
    except NotDemo as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 3
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    finally:
        if mt5 is not None:
            try:
                mt5.shutdown()
            except Exception:
                pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
