#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ctrader_exec.py — طبقة تنفيذ على cTrader Open API. ديمو فقط.

ده مش بديل للمحرّك ولا موصول بيه: engine/engine.py بيفضل على MODE = "paper"
لحد ما المستخدم يختار الطريق. الملف ده بيبعت أوامر حقيقية للوسيط لما يتنادى.

الحماية اللي جواه:
- بيرفض أي حساب مش ديمو (ProtoOACtidTraderAccount.isLive) ومش بيكمّل.
- مفيش أي مفتاح أو توكن مكتوب في الملف: كله من متغيرات البيئة.
- مفيش تشغيل تلقائي: كل أمر بيتنادى من سطر الأوامر أو من المحرّك بعد ما نوصّله.

المتغيرات المطلوبة:
    CTRADER_CLIENT_ID        رقم التطبيق من بوابة Open API
    CTRADER_CLIENT_SECRET    سر التطبيق
    CTRADER_ACCESS_TOKEN     توكن الوصول (بيتجدد بالـ refresh)
    CTRADER_REFRESH_TOKEN    توكن التجديد (مش بينتهي)
    CTRADER_ACCOUNT_ID       ctidTraderAccountId بتاع حساب الديمو
    CTRADER_REDIRECT_URI     نفس الـ redirect المسجل في التطبيق
    CTRADER_ENV              demo (افتراضي) أو live — live مرفوض بالكود

الاستخدام:
    python engine/ctrader_exec.py --authorize-url
    python engine/ctrader_exec.py --exchange CODE --out tokens.json
    python engine/ctrader_exec.py --refresh --out tokens.json
    python engine/ctrader_exec.py --selftest
    python engine/ctrader_exec.py --positions
    python engine/ctrader_exec.py --order EURUSD buy --lots 0.01 --stop-pips 100
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

try:
    from ctrader_open_api import Client, EndPoints, Protobuf, TcpProtocol
    from ctrader_open_api.messages.OpenApiCommonMessages_pb2 import ProtoHeartbeatEvent
    from ctrader_open_api.messages.OpenApiMessages_pb2 import (
        ProtoOAAccountAuthReq,
        ProtoOAAccountAuthRes,
        ProtoOAApplicationAuthReq,
        ProtoOAApplicationAuthRes,
        ProtoOAErrorRes,
        ProtoOAExecutionEvent,
        ProtoOAGetAccountListByAccessTokenReq,
        ProtoOAGetAccountListByAccessTokenRes,
        ProtoOANewOrderReq,
        ProtoOAOrderErrorEvent,
        ProtoOAReconcileReq,
        ProtoOAReconcileRes,
        ProtoOASpotEvent,
        ProtoOASubscribeSpotsReq,
        ProtoOASymbolsListReq,
        ProtoOASymbolsListRes,
        ProtoOATraderReq,
        ProtoOATraderRes,
    )
    from ctrader_open_api.messages.OpenApiModelMessages_pb2 import (
        ProtoOAOrderType,
        ProtoOATradeSide,
    )
except ImportError:  # pragma: no cover
    print("محتاج المكتبة: pip install ctrader-open-api", file=sys.stderr)
    raise SystemExit(2)

from twisted.internet import reactor

# نفس قواعد المحرّك: تلات أزواج، وقف ١٠٠ نقطة، مفيش هدف.
PAIRS = ("EURUSD", "GBPUSD", "USDJPY")
STOP_PIPS = 100
COMMENT = "instinct-breakout"
AUTH_URL = "https://id.ctrader.com/my/settings/openapi/grantingaccess/"
TOKEN_URL = "https://openapi.ctrader.com/apps/token"


# ------------------------------------------------------------------ helpers ---
def env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def pip_size(symbol) -> float:
    """١ نقطة = 10^-pipPosition (EURUSD 0.0001، USDJPY 0.01)."""
    return 10.0 ** (-int(symbol.pipPosition))


def stop_distance(symbol, stop_pips: int = STOP_PIPS) -> float:
    return pip_size(symbol) * float(stop_pips)


def volume_for_lots(symbol, lots: float) -> int:
    """cTrader بياخد الحجم بوحدات ١/١٠٠ من الأصول، و lotSize هو اللوت بالوحدات دي."""
    lot_size = int(getattr(symbol, "lotSize", 0) or 0)
    if lot_size <= 0:
        raise ValueError("symbol.lotSize مش موجود")
    return int(round(float(lots) * lot_size))


def authorize_url(client_id: str, redirect_uri: str, scope: str = "trading") -> str:
    q = urllib.parse.urlencode(
        {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "scope": scope,
            "product": "web",
        }
    )
    return "%s?%s" % (AUTH_URL, q)


def _token_request(fields: dict) -> dict:
    data = urllib.parse.urlencode(fields).encode()
    req = urllib.request.Request(TOKEN_URL, data=data, method="POST")
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode())


def exchange_code(code: str) -> dict:
    return _token_request(
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": env("CTRADER_REDIRECT_URI"),
            "client_id": env("CTRADER_CLIENT_ID"),
            "client_secret": env("CTRADER_CLIENT_SECRET"),
        }
    )


def refresh_access_token(refresh_token: str) -> dict:
    return _token_request(
        {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": env("CTRADER_CLIENT_ID"),
            "client_secret": env("CTRADER_CLIENT_SECRET"),
        }
    )


def save_tokens(payload: dict, out_path: str) -> str:
    """التوكنات بتتكتب في ملف ٦٠٠ ومبتتطبعش على الشاشة."""
    path = Path(out_path).expanduser().resolve()
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    path.chmod(0o600)
    return str(path)


def public_view(payload: dict) -> dict:
    """نسخة آمنة للطبع: من غير توكنات."""
    return {
        k: v
        for k, v in payload.items()
        if k.lower() not in ("accesstoken", "refreshtoken", "access_token", "refresh_token")
    }


# ---------------------------------------------------------------- executor ---
class Executor:
    """اتصال واحد، خطوات مصادقة متسلسلة، وبعدها الأمر المطلوب."""

    def __init__(self, action: str, **kwargs):
        self.action = action
        self.kwargs = kwargs
        self.client_id = env("CTRADER_CLIENT_ID")
        self.client_secret = env("CTRADER_CLIENT_SECRET")
        self.access_token = env("CTRADER_ACCESS_TOKEN")
        self.account_id = int(env("CTRADER_ACCOUNT_ID") or 0)
        self.host = (
            EndPoints.PROTOBUF_LIVE_HOST
            if env("CTRADER_ENV", "demo") == "live"
            else EndPoints.PROTOBUF_DEMO_HOST
        )
        self.client = None
        self.symbols = {}
        self.spots = {}
        self.account = None
        self.trader = None
        self.result = None
        self.error = None
        self.done = False
        self._handlers = {}
        self._timeout_call = None

    # -- plumbing ----------------------------------------------------------
    def _send(self, request, expect: str, callback):
        self._handlers[expect] = callback
        self.client.send(request)

    def _finish(self, result=None, error=None):
        if self.done:
            return
        self.done = True
        self.result = result
        self.error = error
        if self._timeout_call and self._timeout_call.active():
            self._timeout_call.cancel()
        try:
            reactor.stop()
        except Exception:
            pass

    def _on_timeout(self):
        self._finish(error="انتهى الوقت قبل ما الخطوة تخلص (%s)" % self.action)

    def _on_connected(self, client):
        req = ProtoOAApplicationAuthReq()
        req.clientId = self.client_id
        req.clientSecret = self.client_secret
        self._send(req, "ProtoOAApplicationAuthRes", self._on_app_auth)

    def _on_disconnected(self, client, reason):
        self._finish(error="الاتصال اتقطع: %s" % reason)

    def _on_message(self, client, message):
        try:
            msg = Protobuf.extract(message)
        except Exception:
            return
        if isinstance(msg, ProtoHeartbeatEvent):
            self.client.send(message)
            return
        if isinstance(msg, ProtoOAErrorRes):
            self._finish(error="خطأ من cTrader: %s (%s)" % (msg.description, msg.errorCode))
            return
        if isinstance(msg, ProtoOAOrderErrorEvent):
            self._finish(error="رفض الأمر: %s (%s)" % (msg.description, msg.errorCode))
            return
        if isinstance(msg, ProtoOASpotEvent):
            self.spots[msg.symbolId] = (msg.bid / 100000.0, msg.ask / 100000.0)
            if self.action == "order":
                self._maybe_place_order()
            return
        name = type(msg).__name__
        handler = self._handlers.pop(name, None)
        if handler:
            handler(msg)

    # -- auth chain --------------------------------------------------------
    def _on_app_auth(self, msg):
        req = ProtoOAGetAccountListByAccessTokenReq()
        req.accessToken = self.access_token
        self._send(req, "ProtoOAGetAccountListByAccessTokenRes", self._on_accounts)

    def _on_accounts(self, msg):
        accounts = list(msg.ctidTraderAccount)
        if not accounts:
            self._finish(error="مفيش حسابات مرتبطة بالتوكن ده")
            return
        chosen = None
        for acc in accounts:
            if self.account_id and int(acc.ctidTraderAccountId) == self.account_id:
                chosen = acc
                break
        if chosen is None and len(accounts) == 1:
            chosen = accounts[0]
        if chosen is None:
            self._finish(
                error="اكتب CTRADER_ACCOUNT_ID؛ الحسابات المتاحة: %s"
                % [int(a.ctidTraderAccountId) for a in accounts]
            )
            return
        if bool(chosen.isLive):
            self._finish(error="مرفوض: الحساب ده حقيقي مش ديمو. البوت مش بيشتغل على حساب حقيقي.")
            return
        self.account = chosen
        self.account_id = int(chosen.ctidTraderAccountId)
        req = ProtoOAAccountAuthReq()
        req.ctidTraderAccountId = self.account_id
        req.accessToken = self.access_token
        self._send(req, "ProtoOAAccountAuthRes", self._on_account_auth)

    def _on_account_auth(self, msg):
        req = ProtoOATraderReq()
        req.ctidTraderAccountId = self.account_id
        self._send(req, "ProtoOATraderRes", self._on_trader)

    def _on_trader(self, msg):
        self.trader = msg.trader
        if self.action == "selftest":
            self._finish(
                result={
                    "account_id": self.account_id,
                    "trader_login": int(self.trader.traderLogin),
                    "broker": self.trader.brokerName,
                    "demo": not bool(self.account.isLive),
                    "balance": self.trader.balance / (10 ** int(self.trader.moneyDigits)),
                    "currency_id": int(self.trader.depositAssetId),
                    "server_time": utc_now(),
                }
            )
            return
        req = ProtoOASymbolsListReq()
        req.ctidTraderAccountId = self.account_id
        self._send(req, "ProtoOASymbolsListRes", self._on_symbols)

    def _on_symbols(self, msg):
        wanted = set(PAIRS)
        for sym in msg.symbol:
            self.symbols[sym.symbolId] = sym
        self.by_name = {}
        for sym_id, sym in self.symbols.items():
            name = sym.symbolName.upper()
            if name in wanted:
                self.by_name[name] = sym_id
        if self.action in ("order", "positions"):
            missing = [p for p in PAIRS if p not in self.by_name] if self.action == "order" else []
            if missing:
                self._finish(error="الأزواج دي مش موجودة عند الوسيط: %s" % missing)
                return
        if self.action == "positions":
            req = ProtoOAReconcileReq()
            req.ctidTraderAccountId = self.account_id
            self._send(req, "ProtoOAReconcileRes", self._on_positions)
            return
        if self.action == "order":
            self.symbol_name = self.kwargs["symbol"].upper()
            self.symbol_id = self.by_name[self.symbol_name]
            req = ProtoOASubscribeSpotsReq()
            req.ctidTraderAccountId = self.account_id
            req.symbolId.append(self.symbol_id)
            self.client.send(req)
            return
        self._finish(error="أمر غير معروف: %s" % self.action)

    def _on_positions(self, msg):
        rows = []
        for pos in msg.position:
            data = pos.tradeData
            sym = self.symbols.get(int(data.symbolId))
            rows.append(
                {
                    "position_id": int(pos.positionId),
                    "symbol": getattr(sym, "symbolName", str(int(data.symbolId))),
                    "side": "buy" if int(data.tradeSide) == 1 else "sell",
                    "volume_lots": round(int(data.volume) / float(sym.lotSize), 4) if sym else None,
                    "entry": data.openPrice,
                    "stop_loss": pos.stopLoss,
                }
            )
        self._finish(result={"account_id": self.account_id, "open_positions": rows})

    # -- order -------------------------------------------------------------
    def _maybe_place_order(self):
        if self.done or self.kwargs.get("_sent"):
            return
        spot = self.spots.get(self.symbol_id)
        if not spot:
            return
        bid, ask = spot
        sym = self.symbols[self.symbol_id]
        side = self.kwargs["side"].lower()
        dist = stop_distance(sym, int(self.kwargs["stop_pips"]))
        if side == "buy":
            price, sl = ask, ask - dist
        else:
            price, sl = bid, bid + dist
        req = ProtoOANewOrderReq()
        req.ctidTraderAccountId = self.account_id
        req.symbolId = self.symbol_id
        req.orderType = ProtoOAOrderType.MARKET
        req.tradeSide = ProtoOATradeSide.BUY if side == "buy" else ProtoOATradeSide.SELL
        req.volume = volume_for_lots(sym, float(self.kwargs["lots"]))
        req.stopLoss = round(sl, int(sym.digits))
        req.comment = COMMENT
        self.kwargs["_sent"] = True
        self._sent_price = price
        self._handlers["ProtoOAExecutionEvent"] = self._on_execution
        self.client.send(req)

    def _on_execution(self, msg):
        execution = int(msg.executionType)
        if execution == 7:  # ORDER_REJECTED
            self._finish(error="الأمر اترفض (errorCode=%s)" % int(msg.errorCode))
            return
        if execution not in (2, 3, 11):  # ACCEPTED / FILLED / PARTIAL_FILL
            return
        deal = msg.deal if msg.HasField("deal") else None
        position = msg.position if msg.HasField("position") else None
        if execution != 3 and deal is None:
            return
        result = {
            "account_id": self.account_id,
            "symbol": self.symbol_name,
            "side": self.kwargs["side"].lower(),
            "lots": float(self.kwargs["lots"]),
            "requested_at_price": round(self._sent_price, 5),
            "execution_type": execution,
            "deal_id": int(deal.dealId) if deal else None,
            "deal_price": deal.executionPrice if deal else None,
            "deal_volume": int(deal.volume) if deal else None,
            "position_id": int(position.positionId) if position else None,
            "stop_loss": position.stopLoss if position else None,
            "filled_at": utc_now(),
        }
        self._finish(result=result)

    # -- run ---------------------------------------------------------------
    def run(self, timeout: float = 45.0):
        self.client = Client(self.host, EndPoints.PROTOBUF_PORT, TcpProtocol)
        self.client.setConnectedCallback(self._on_connected)
        self.client.setDisconnectedCallback(self._on_disconnected)
        self.client.setMessageReceivedCallback(self._on_message)
        self.client.startService()
        self._timeout_call = reactor.callLater(timeout, self._on_timeout)
        reactor.run()
        return self.result, self.error


# -------------------------------------------------------------------- main ---
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="cTrader Open API executor (demo only)")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--authorize-url", action="store_true", help="اطبع لينك الموافقة")
    group.add_argument("--exchange", metavar="CODE", help="بدّل كود الموافقة بتوكنات")
    group.add_argument("--refresh", action="store_true", help="جدّد توكن الوصول")
    group.add_argument("--selftest", action="store_true", help="اتأكد من الحساب والمصادقة")
    group.add_argument("--positions", action="store_true", help="اعرض الصفقات المفتوحة")
    group.add_argument("--order", metavar="SYMBOL", help="ابعت أمر ماركت (مثال EURUSD)")
    parser.add_argument("--side", choices=("buy", "sell"), default="buy")
    parser.add_argument("--lots", type=float, default=0.01)
    parser.add_argument("--stop-pips", type=int, default=STOP_PIPS)
    parser.add_argument("--out", default="tokens.json")
    args = parser.parse_args(argv)

    if args.authorize_url:
        print(authorize_url(env("CTRADER_CLIENT_ID"), env("CTRADER_REDIRECT_URI")))
        return 0
    if args.exchange:
        payload = exchange_code(args.exchange)
        print(json.dumps(public_view(payload), ensure_ascii=False))
        print("التوكنات اتكتبت في: %s" % save_tokens(payload, args.out))
        return 0
    if args.refresh:
        payload = refresh_access_token(env("CTRADER_REFRESH_TOKEN"))
        print(json.dumps(public_view(payload), ensure_ascii=False))
        print("التوكنات اتكتبت في: %s" % save_tokens(payload, args.out))
        return 0

    for key in ("CTRADER_CLIENT_ID", "CTRADER_CLIENT_SECRET", "CTRADER_ACCESS_TOKEN"):
        if not env(key):
            print("ناقص: %s" % key, file=sys.stderr)
            return 2

    if args.selftest:
        result, error = Executor("selftest").run()
    elif args.positions:
        result, error = Executor("positions").run()
    else:
        symbol = args.order.upper()
        if symbol not in PAIRS:
            print("الأزواج المسموحة بس: %s" % ", ".join(PAIRS), file=sys.stderr)
            return 2
        result, error = Executor(
            "order", symbol=symbol, side=args.side, lots=args.lots, stop_pips=args.stop_pips
        ).run()

    if error:
        print(json.dumps({"ok": False, "error": error}, ensure_ascii=False))
        return 1
    print(json.dumps({"ok": True, "result": result}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
