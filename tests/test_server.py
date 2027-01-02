"""The MCP server against a fake Zeta API (httpx.MockTransport), through a real in-process MCP client."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

import httpx
import pytest
from mcp.client import Client

from zeta_mcp.server import ConfigError, Settings, build_server

ACC = "acc_demo"
LIVE = "acc_live"
TRAILED = "acc_trailed"
GUARDED = "acc_guarded"
TRADING_TOOLS = {"place_order", "close_position", "close_position_by", "close_all_positions", "modify_position", "modify_pending_order", "cancel_pending_order",
                 "create_copy_link", "set_copy_link_status", "delete_copy_link", "set_risk_rules", "reset_risk", "remove_risk_rules",
                 "set_trailing_stop", "remove_trailing_stop"}
ACCOUNT_TOOLS = {"add_account", "remove_account"}
READ_TOOLS = {"whoami", "list_accounts", "get_account", "wait_until_connected", "sleep_account", "get_account_info", "get_positions", "get_pending_orders",
              "get_quotes", "calculate_margin", "get_server_time", "get_candles", "search_symbols", "get_deals", "get_history_orders", "get_stats", "get_risk",
              "get_trailing_stops", "list_copy_links", "get_copy_link", "get_trade", "list_brokers", "get_usage", "get_balance"}


class FakeZeta:
    def __init__(self) -> None:
        self.requests: List[httpx.Request] = []
        self.bodies: List[Any] = []
        self.trailing = True
        self.follower = ACC

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        body = json.loads(req.content) if req.content else None
        self.bodies.append(body)
        p, m = req.url.path, req.method
        if p == "/v1/balance":
            return httpx.Response(200, json={"balanceUsd": 12.5, "low": False, "perAccountHourUsd": 0.01, "awakeAccounts": 2, "hoursLeft": 625.0, "autoTopup": False})
        if p == "/v1/me":
            return httpx.Response(200, json={"tenant": {"id": "t1", "name": "Test"}, "apiKey": {"id": "k1", "prefix": "zk_test"}})
        if p == "/v1/accounts" and m == "GET":
            return httpx.Response(200, json={"data": [self.account(ACC)], "nextCursor": None})
        if p == "/v1/accounts" and m == "POST":
            return httpx.Response(201, json={**self.account("acc_new"), "status": "provisioning"})
        if p == f"/v1/accounts/{ACC}/sleep" and m == "POST":
            return httpx.Response(200, json={**self.account(ACC), "status": "sleeping", "statusReason": "manual"})
        if p in (f"/v1/accounts/{ACC}", f"/v1/accounts/{LIVE}"):
            if m == "DELETE":
                return httpx.Response(204)
            return httpx.Response(200, json=self.account(p.rsplit("/", 1)[1]))
        if p == f"/v1/accounts/{ACC}/info":
            return httpx.Response(200, json={"asOf": "2026-12-05T10:00:00Z", "stale": False, "data": {"balance": 1000.0, "currency": "USD"}})
        if p in (f"/v1/accounts/{ACC}/history/deals", f"/v1/accounts/{ACC}/history/orders", f"/v1/accounts/{ACC}/candles"):
            if req.url.params.get("order") == "404":
                return httpx.Response(400, json={"error": {"code": "not_supported", "message": "The account's terminal cannot do this yet",
                                                           "requestId": "r2"}})
            row = {"ticket": 900, "positionId": 800, "state": "filled"} if p.endswith("/orders") else {"ticket": 700, "positionId": 800}
            return httpx.Response(200, json={"data": [] if p.endswith("/candles") else [row], "truncated": False})
        if p == f"/v1/accounts/{ACC}/margin":
            q = req.url.params
            if q["symbol"] == "OLD":
                return httpx.Response(400, json={"error": {"code": "not_supported", "message": "The account's terminal cannot do this yet",
                                                           "requestId": "r3"}})
            price = float(q.get("price", "1.1002"))
            margin = round(float(q["volume"]) * 220, 2)
            return httpx.Response(200, json={
                "symbol": q["symbol"], "brokerSymbol": q["symbol"] + "m", "side": q["side"], "volume": float(q["volume"]), "price": price,
                "margin": margin, "currency": "USD", "freeMargin": 100.0, "freeMarginAfter": round(100.0 - margin, 2), "enough": margin <= 100.0,
            })
        if p == f"/v1/accounts/{ACC}/server-time":
            return httpx.Response(200, json={"time": "2026-11-03T17:00:00.250Z", "brokerTime": "2026-11-03 19:00:00.250", "offsetSeconds": 7200})
        if p == f"/v1/accounts/{ACC}/quotes":
            return httpx.Response(200, json={"data": [{"symbol": "EURUSD", "bid": 1.1, "ask": 1.1002}]})
        if p == f"/v1/accounts/{ACC}/positions" and m == "GET":
            return httpx.Response(409, json={"error": {"code": "account_not_connected", "message": "Account is waking",
                                                       "requestId": "r1", "details": {"status": "waking"}}})
        if p == "/v1/copy/links" and m == "GET":
            return httpx.Response(200, json={"data": [self.link()]})
        if p == "/v1/copy/links" and m == "POST":
            return httpx.Response(201, json={**self.link(), **body})
        if p == "/v1/copy/links/lnk_1/events":
            return httpx.Response(200, json={"data": [{"type": "opened", "sourceTicket": 5, "symbol": "EURUSD"}]})
        if p == "/v1/copy/links/lnk_1":
            if m == "DELETE":
                return httpx.Response(204)
            return httpx.Response(200, json={**self.link(), **(body or {}), "positions": []})
        if p.endswith("/risk") and m == "PUT":
            return httpx.Response(200, json={"rules": body, "state": {}, "breach": None})
        if p.endswith("/risk/reset") and m == "POST":
            return httpx.Response(200, json={"rules": {}, "state": {}, "breach": None})
        if p.endswith("/risk") and m == "DELETE":
            return httpx.Response(204)
        if p.endswith("/risk") and m == "GET":
            return httpx.Response(200, json={"accountId": ACC, "rules": {"action": "notify"} if p == f"/v1/accounts/{GUARDED}/risk" else None, "state": None})
        if p in (f"/v1/accounts/{ACC}/trailing-stops", f"/v1/accounts/{TRAILED}/trailing-stops") and m == "GET":
            return httpx.Response(200, json={"data": [self.trail()] if self.trailing or p == f"/v1/accounts/{TRAILED}/trailing-stops" else []})
        if p == f"/v1/accounts/{GUARDED}/trailing-stops" and m == "GET":
            return httpx.Response(200, json={"data": []})
        if p in (f"/v1/accounts/{TRAILED}/sleep", f"/v1/accounts/{GUARDED}/sleep") and m == "POST":
            return httpx.Response(200, json={**self.account(TRAILED), "status": "sleeping", "statusReason": "manual"})
        if p == f"/v1/accounts/{ACC}/positions/77/trailing-stop":
            if m == "DELETE":
                return httpx.Response(204)
            return httpx.Response(200, json={**self.trail(), **(body or {})})
        if p.endswith("/orders") and m == "POST":
            return httpx.Response(201, json={"id": "ord_1", "status": "filled", "symbol": body["symbol"], "volume": body["volume"], "position": 77})
        if p.endswith("/positions/77") and m == "PATCH":
            return httpx.Response(200, json={"id": "ord_2", "status": "done"})
        if p.endswith("/orders/88") and m == "PATCH":
            return httpx.Response(200, json={"id": "ord_3", "status": "done"})
        if p.endswith("/positions/77/close-by") and m == "POST":
            return httpx.Response(201, json={"id": "ord_4", "action": "close_by", "status": "filled", "filledVolume": 0.01, "remainingVolume": 0.02})
        if p.endswith("/positions/close") and m == "POST":
            return httpx.Response(200, json={"data": [{"id": "ord_5", "action": "close", "status": "filled"},
                                                      {"id": "ord_6", "action": "close", "status": "rejected", "error": {"code": "market_closed", "message": "Market closed"}}],
                                             "closed": 1, "failed": 1})
        return httpx.Response(404, json={"error": {"code": "not_found", "message": "no such route", "requestId": "r0"}})

    @staticmethod
    def trail() -> Dict[str, Any]:
        return {"accountId": ACC, "ticket": 77, "symbol": "EURUSD", "side": "buy", "distance": 200, "units": "points", "activateAfter": 0,
                "step": 20, "active": True, "bestPrice": 1.1, "stopLoss": None, "moves": 0, "lastError": None}

    def link(self) -> Dict[str, Any]:
        return {"id": "lnk_1", "sourceAccountId": LIVE, "targetAccountId": self.follower, "status": "active", "statusReason": None,
                "sizing": {"mode": "multiplier", "value": 1}}

    @staticmethod
    def account(account_id: str) -> Dict[str, Any]:
        return {"id": account_id, "platform": "mt5", "login": 123, "server": "Demo-Server", "status": "connected",
                "statusReason": None, "isDemo": account_id != LIVE}


def make(fake: FakeZeta, **env: str) -> Any:
    settings = Settings.from_env({"ZETA_API_KEY": "zk_test_key", **env})
    return build_server(settings, transport=httpx.MockTransport(fake.handler))


def data(result: Any) -> Any:
    assert not result.is_error, result.content
    if result.structured_content is not None:
        return result.structured_content
    return json.loads(result.content[0].text)


def error(result: Any) -> Dict[str, Any]:
    assert result.is_error
    text = result.content[0].text
    return json.loads(text[text.index("{"):])


async def names(server: Any) -> set:
    async with Client(server) as c:
        return {t.name for t in (await c.list_tools()).tools}


def test_settings() -> None:
    with pytest.raises(ConfigError):
        Settings.from_env({})
    with pytest.raises(ConfigError):
        Settings.from_env({"ZETA_API_KEY": "zk_x", "ZETA_MCP_TRADING": "yes"})
    with pytest.raises(ConfigError):
        Settings.from_env({"ZETA_API_KEY": "zk_x", "ZETA_MCP_MAX_VOLUME": "0"})
    s = Settings.from_env({"ZETA_API_KEY": " zk_x ", "ZETA_MCP_TRADING": "Demo", "ZETA_MCP_MAX_VOLUME": "0.1", "ZETA_MCP_ACCOUNTS": "1"})
    assert (s.api_key, s.trading, s.max_volume, s.manage_accounts) == ("zk_x", "demo", 0.1, True)


async def test_default_is_read_only() -> None:
    tools = await names(make(FakeZeta()))
    assert {"whoami", "list_accounts", "get_account_info", "get_quotes", "get_candles", "get_deals", "get_history_orders", "get_trade", "get_stats", "get_risk",
            "get_trailing_stops", "list_copy_links", "get_copy_link", "calculate_margin", "get_server_time"} <= tools
    assert not tools & (TRADING_TOOLS | ACCOUNT_TOOLS)
    # Exactly the always-on set: a tool that writes must never slip in outside the trading switch.
    assert tools == READ_TOOLS
    async with Client(make(FakeZeta())) as c:
        writes = {t.name for t in (await c.list_tools()).tools if t.annotations.read_only_hint is not True}
    assert writes == {"sleep_account"}


async def test_opt_in_tools_and_annotations() -> None:
    server = make(FakeZeta(), ZETA_MCP_TRADING="demo", ZETA_MCP_ACCOUNTS="1")
    async with Client(server) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
    assert set(tools) == READ_TOOLS | TRADING_TOOLS | ACCOUNT_TOOLS
    assert tools["get_positions"].annotations.read_only_hint is True
    assert tools["place_order"].annotations.read_only_hint is False
    assert tools["place_order"].annotations.destructive_hint is True


async def test_reads_send_the_key() -> None:
    fake = FakeZeta()
    async with Client(make(fake)) as c:
        me = data(await c.call_tool("whoami"))
        assert me["tenant"]["name"] == "Test" and me["server"]["trading"] == "off"
        assert data(await c.call_tool("list_accounts"))["data"][0]["id"] == ACC
        assert data(await c.call_tool("get_balance"))["hoursLeft"] == 625.0
        assert data(await c.call_tool("get_account_info", {"account_id": ACC}))["data"]["balance"] == 1000.0
        assert data(await c.call_tool("get_quotes", {"account_id": ACC, "symbols": ["EURUSD"]}))["data"][0]["bid"] == 1.1
        assert data(await c.call_tool("wait_until_connected", {"account_id": ACC}))["status"] == "connected"
    assert all(r.headers["authorization"] == "Bearer zk_test_key" for r in fake.requests)
    assert next(r for r in fake.requests if r.url.path.endswith("/quotes")).url.params["symbols"] == "EURUSD"


async def test_sleep_account_is_always_there_and_not_a_trade() -> None:
    fake = FakeZeta()
    server = make(fake)
    async with Client(server) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        assert tools["sleep_account"].annotations.read_only_hint is False
        assert tools["sleep_account"].annotations.destructive_hint is False
        fake.trailing = False
        assert data(await c.call_tool("sleep_account", {"account_id": ACC}))["status"] == "sleeping"
        # A trailing stop or risk rules only work while the account is connected: not put to sleep unasked.
        for protected in (TRAILED, GUARDED):
            before = len(fake.requests)
            assert error(await c.call_tool("sleep_account", {"account_id": protected}))["code"] == "mcp_account_protected"
            assert not [r for r in fake.requests[before:] if r.method == "POST"]
            assert data(await c.call_tool("sleep_account", {"account_id": protected, "even_if_protected": True}))["status"] == "sleeping"
    assert (fake.requests[-1].method, fake.requests[-1].url.path) == ("POST", f"/v1/accounts/{GUARDED}/sleep")
    assert [r.url.path for r in fake.requests if r.method == "POST"][0] == f"/v1/accounts/{ACC}/sleep"


async def test_api_error_reaches_the_agent() -> None:
    async with Client(make(FakeZeta())) as c:
        err = error(await c.call_tool("get_positions", {"account_id": ACC}))
    assert err["code"] == "account_not_connected" and err["status"] == 409 and "wait_until_connected" in err["hint"]


async def test_place_order_sends_an_idempotency_key() -> None:
    fake = FakeZeta()
    async with Client(make(fake, ZETA_MCP_TRADING="demo", ZETA_MCP_MAX_VOLUME="0.1")) as c:
        rec = data(await c.call_tool("place_order", {"account_id": ACC, "symbol": "EURUSD", "side": "buy", "volume": 0.01, "sl": 1.09}))
    assert rec["status"] == "filled" and rec["position"] == 77
    post = next(r for r in fake.requests if r.method == "POST")
    assert len(post.headers["idempotency-key"]) >= 8
    assert json.loads(post.content) == {"symbol": "EURUSD", "side": "buy", "type": "market", "volume": 0.01, "sl": 1.09}


async def test_guards_stop_a_trade_before_any_request() -> None:
    fake = FakeZeta()
    async with Client(make(fake, ZETA_MCP_TRADING="demo", ZETA_MCP_MAX_VOLUME="0.1")) as c:
        big = error(await c.call_tool("place_order", {"account_id": ACC, "symbol": "EURUSD", "side": "buy", "volume": 0.5}))
        live = error(await c.call_tool("place_order", {"account_id": LIVE, "symbol": "EURUSD", "side": "buy", "volume": 0.01}))
        closed = error(await c.call_tool("close_position", {"account_id": LIVE, "ticket": 77}))
    assert big["code"] == "mcp_volume_limit" and live["code"] == "mcp_demo_only" and closed["code"] == "mcp_demo_only"
    assert not [r for r in fake.requests if r.method != "GET"]


async def test_live_mode_trades_a_live_account() -> None:
    fake = FakeZeta()
    async with Client(make(fake, ZETA_MCP_TRADING="live")) as c:
        rec = data(await c.call_tool("place_order", {"account_id": LIVE, "symbol": "XAUUSD", "side": "sell", "volume": 0.01}))
    assert rec["status"] == "filled"
    assert [r.method for r in fake.requests] == ["POST"]


async def test_history_orders_deal_filters_and_timeframes() -> None:
    fake = FakeZeta()
    async with Client(make(fake)) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        assert tools["get_history_orders"].annotations.read_only_hint is True
        assert {"position", "order"} <= set(tools["get_deals"].input_schema["properties"])
        frames = json.dumps(tools["get_candles"].input_schema)
        assert all(f'"{t}"' in frames for t in ("M2", "M3", "M4", "M6", "M10", "M12", "M20", "H2", "H3", "H6", "H8", "H12"))
        got = data(await c.call_tool("get_history_orders", {"account_id": ACC, "position": 800}))
        assert (got["data"][0]["state"], got["truncated"]) == ("filled", False)
        data(await c.call_tool("get_history_orders", {"account_id": ACC, "from_time": "2026-12-01T00:00:00Z", "limit": 5}))
        assert data(await c.call_tool("get_deals", {"account_id": ACC, "order": 900}))["data"][0]["ticket"] == 700
        data(await c.call_tool("get_deals", {"account_id": ACC}))
        data(await c.call_tool("get_candles", {"account_id": ACC, "symbol": "EURUSD", "timeframe": "H8"}))
        assert error(await c.call_tool("get_history_orders", {"account_id": ACC, "order": 404}))["code"] == "not_supported"
    assert [(r.url.path.rsplit("/", 1)[1], dict(r.url.params)) for r in fake.requests] == [
        ("orders", {"limit": "100", "position": "800"}),
        ("orders", {"from": "2026-12-01T00:00:00Z", "limit": "5"}),
        ("deals", {"limit": "100", "order": "900"}),
        ("deals", {"limit": "100"}),
        ("candles", {"symbol": "EURUSD", "timeframe": "H8", "limit": "100"}),
        ("orders", {"limit": "100", "order": "404"}),
    ]


async def test_margin_and_server_time_are_read_only_tools() -> None:
    fake = FakeZeta()
    async with Client(make(fake)) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        assert tools["calculate_margin"].annotations.read_only_hint is True
        assert tools["get_server_time"].annotations.read_only_hint is True
        schema = tools["calculate_margin"].input_schema
        assert set(schema["required"]) == {"account_id", "symbol", "side", "volume"}
        assert schema["properties"]["side"]["enum"] == ["buy", "sell"]
        got = data(await c.call_tool("calculate_margin", {"account_id": ACC, "symbol": "EURUSD", "side": "buy", "volume": 0.1}))
        assert (got["margin"], got["price"], got["freeMarginAfter"], got["enough"]) == (22.0, 1.1002, 78.0, True)
        short = data(await c.call_tool("calculate_margin", {"account_id": ACC, "symbol": "EURUSD", "side": "sell", "volume": 1, "price": 1.25}))
        assert (short["price"], short["freeMarginAfter"], short["enough"]) == (1.25, -120.0, False)
        clock = data(await c.call_tool("get_server_time", {"account_id": ACC}))
        assert clock == {"time": "2026-11-03T17:00:00.250Z", "brokerTime": "2026-11-03 19:00:00.250", "offsetSeconds": 7200}
        assert error(await c.call_tool("calculate_margin", {"account_id": ACC, "symbol": "OLD", "side": "buy", "volume": 0.1}))["code"] == "not_supported"
    assert [(r.method, r.url.path.rsplit("/", 1)[1], dict(r.url.params)) for r in fake.requests] == [
        ("GET", "margin", {"symbol": "EURUSD", "side": "buy", "volume": "0.1"}),
        ("GET", "margin", {"symbol": "EURUSD", "side": "sell", "volume": "1.0", "price": "1.25"}),
        ("GET", "server-time", {}),
        ("GET", "margin", {"symbol": "OLD", "side": "buy", "volume": "0.1"}),
    ]


async def test_modify_position_keep_set_remove() -> None:
    fake = FakeZeta()
    async with Client(make(fake, ZETA_MCP_TRADING="demo")) as c:
        data(await c.call_tool("modify_position", {"account_id": ACC, "ticket": 77, "sl": 1.05, "remove_tp": True}))
        data(await c.call_tool("modify_position", {"account_id": ACC, "ticket": 77, "sl": 1.05, "adjust_stops": True}))
        none = error(await c.call_tool("modify_position", {"account_id": ACC, "ticket": 77}))
    assert none["code"] == "nothing_to_change"
    patch = [b for r, b in zip(fake.requests, fake.bodies) if r.method == "PATCH"]
    assert patch == [{"sl": 1.05, "tp": None}, {"sl": 1.05, "adjustStops": True}]


async def test_stop_limit_order_and_stops_as_a_distance() -> None:
    fake = FakeZeta()
    async with Client(make(fake, ZETA_MCP_TRADING="demo")) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        assert "stop_limit" in json.dumps(tools["place_order"].input_schema) and "balance_percent" in json.dumps(tools["place_order"].input_schema)
        data(await c.call_tool("place_order", {"account_id": ACC, "symbol": "EURUSD", "side": "buy", "volume": 0.01, "type": "stop_limit",
                                               "price": 1.1, "stop_limit_price": 1.099, "sl": 50, "sl_units": "pips", "tp": 1.12}))
        data(await c.call_tool("modify_position", {"account_id": ACC, "ticket": 77, "sl": 25, "sl_units": "money", "remove_tp": True, "tp_units": "pips"}))
        data(await c.call_tool("modify_pending_order", {"account_id": ACC, "ticket": 88, "stop_limit_price": 1.098, "tp": 100, "tp_units": "points"}))
        # Units without a level are not sent: the API would refuse them.
        data(await c.call_tool("modify_pending_order", {"account_id": ACC, "ticket": 88, "price": 1.2, "sl_units": "pips"}))
    sent = [b for r, b in zip(fake.requests, fake.bodies) if r.method in ("POST", "PATCH")]
    assert sent == [
        {"symbol": "EURUSD", "side": "buy", "type": "stop_limit", "volume": 0.01, "price": 1.1, "stopLimitPrice": 1.099, "sl": 50, "tp": 1.12, "slUnits": "pips"},
        {"sl": 25, "tp": None, "slUnits": "money"},
        {"stopLimitPrice": 1.098, "tp": 100, "tpUnits": "points"},
        {"price": 1.2},
    ]


async def test_close_by_and_close_all() -> None:
    fake = FakeZeta()
    async with Client(make(fake, ZETA_MCP_TRADING="demo")) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        assert tools["close_position_by"].annotations.destructive_hint is True
        assert tools["close_all_positions"].annotations.destructive_hint is True
        rec = data(await c.call_tool("close_position_by", {"account_id": ACC, "ticket": 77, "by_ticket": 78}))
        assert (rec["action"], rec["remainingVolume"]) == ("close_by", 0.02)
        res = data(await c.call_tool("close_all_positions", {"account_id": ACC, "symbol": "EURUSD", "side": "buy"}))
        assert (res["closed"], res["failed"], res["data"][1]["error"]["code"]) == (1, 1, "market_closed")
        data(await c.call_tool("close_all_positions", {"account_id": ACC}))
        # Demo mode: an account that is not a demo account is refused before anything is sent.
        before = len(fake.requests)
        assert error(await c.call_tool("close_all_positions", {"account_id": LIVE}))["code"] == "mcp_demo_only"
        assert error(await c.call_tool("close_position_by", {"account_id": LIVE, "ticket": 77, "by_ticket": 78}))["code"] == "mcp_demo_only"
        assert not [r for r in fake.requests[before:] if r.method != "GET"]
    posts = [(r.url.path, b, r.headers.get("idempotency-key")) for r, b in zip(fake.requests, fake.bodies) if r.method == "POST"]
    assert [(p, b) for p, b, _ in posts] == [
        (f"/v1/accounts/{ACC}/positions/77/close-by", {"by": 78}),
        (f"/v1/accounts/{ACC}/positions/close", {"symbol": "EURUSD", "side": "buy"}),
        (f"/v1/accounts/{ACC}/positions/close", {}),
    ]
    assert all(k and len(k) >= 8 for _, _, k in posts)


async def test_add_account_password_comes_from_the_environment() -> None:
    fake = FakeZeta()
    async with Client(make(fake, ZETA_MCP_ACCOUNTS="1")) as c:
        assert error(await c.call_tool("add_account", {"login": 5, "server": "X-Demo"}))["code"] == "mcp_no_password"
    assert not fake.requests
    async with Client(make(fake, ZETA_MCP_ACCOUNTS="1", ZETA_MT_PASSWORD="s3cret")) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        assert "password" not in json.dumps(tools["add_account"].input_schema)
        acc = data(await c.call_tool("add_account", {"login": 5, "server": "X-Demo", "platform": "mt4"}))
        assert data(await c.call_tool("remove_account", {"account_id": ACC})) == {"removed": ACC}
    assert acc["status"] == "provisioning"
    assert fake.bodies[0] == {"login": 5, "password": "s3cret", "server": "X-Demo", "platform": "mt4"}


async def test_copy_links_read_and_write() -> None:
    fake = FakeZeta()
    async with Client(make(fake, ZETA_MCP_TRADING="demo", ZETA_MCP_MAX_VOLUME="0.5")) as c:
        assert data(await c.call_tool("list_copy_links", {}))["data"][0]["id"] == "lnk_1"
        got = data(await c.call_tool("get_copy_link", {"link_id": "lnk_1"}))
        assert got["positions"] == [] and got["events"][0]["type"] == "opened"

        made = data(await c.call_tool("create_copy_link", {"master_account_id": LIVE, "follower_account_id": ACC,
                                                           "sizing_value": 0.5, "max_volume": 3}))
        sent = next(b for r, b in zip(fake.requests, fake.bodies) if r.method == "POST" and r.url.path == "/v1/copy/links")
        # The follower trades, so the server's own volume cap applies to every copy.
        assert sent == {"sourceAccountId": LIVE, "targetAccountId": ACC, "sizing": {"mode": "multiplier", "value": 0.5}, "maxVolume": 0.5}
        assert made["maxVolume"] == 0.5

        # Demo mode: a follower that is not a demo account is refused before anything is sent.
        before = len(fake.requests)
        err = error(await c.call_tool("create_copy_link", {"master_account_id": ACC, "follower_account_id": LIVE}))
        assert err["code"] == "mcp_demo_only"
        assert not [r for r in fake.requests[before:] if r.method == "POST"]

        assert data(await c.call_tool("set_copy_link_status", {"link_id": "lnk_1", "status": "paused"}))["status"] == "paused"
        assert data(await c.call_tool("delete_copy_link", {"link_id": "lnk_1"})) == {"removed": "lnk_1"}

        # A fixed lot is never guessed, and it is held to the server's volume cap like an order.
        assert error(await c.call_tool("create_copy_link", {"master_account_id": LIVE, "follower_account_id": ACC, "sizing_mode": "fixedLot"}))["code"] == "mcp_sizing_value_needed"
        assert error(await c.call_tool("create_copy_link", {"master_account_id": LIVE, "follower_account_id": ACC, "sizing_mode": "fixedLot",
                                                            "sizing_value": 2}))["code"] == "mcp_volume_limit"

        # Demo mode: pausing or ending a link changes what happens on the follower, so a live follower is refused too.
        fake.follower = LIVE
        before = len(fake.requests)
        assert error(await c.call_tool("set_copy_link_status", {"link_id": "lnk_1", "status": "paused"}))["code"] == "mcp_demo_only"
        assert error(await c.call_tool("delete_copy_link", {"link_id": "lnk_1"}))["code"] == "mcp_demo_only"
        assert not [r for r in fake.requests[before:] if r.method in ("PATCH", "DELETE")]


async def test_risk_rules_write() -> None:
    fake = FakeZeta()
    async with Client(make(fake, ZETA_MCP_TRADING="demo")) as c:
        data(await c.call_tool("set_risk_rules", {"account_id": ACC, "daily_loss_percent": 5, "max_drawdown_percent": 10,
                                                  "trailing_drawdown": True, "action": "close_all"}))
        sent = next(b for r, b in zip(fake.requests, fake.bodies) if r.method == "PUT")
        assert sent == {"dailyLoss": {"percent": 5}, "maxDrawdown": {"percent": 10, "mode": "trailing"}, "action": "close_all"}
        data(await c.call_tool("reset_risk", {"account_id": ACC}))
        assert data(await c.call_tool("remove_risk_rules", {"account_id": ACC})) == {"removed": ACC}
        assert error(await c.call_tool("set_risk_rules", {"account_id": LIVE, "daily_loss_percent": 5}))["code"] == "mcp_demo_only"


async def test_trailing_stops_read_is_always_there() -> None:
    fake = FakeZeta()
    async with Client(make(fake)) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        assert tools["get_trailing_stops"].annotations.read_only_hint is True
        assert data(await c.call_tool("get_trailing_stops", {"account_id": ACC}))["data"][0]["ticket"] == 77
        assert data(await c.call_tool("get_trailing_stops", {"account_id": ACC, "ticket": 77}))["bestPrice"] == 1.1
        # A position without one: the API's 404 reaches the agent.
        assert error(await c.call_tool("get_trailing_stops", {"account_id": ACC, "ticket": 78}))["code"] == "not_found"
    assert [(r.method, r.url.path) for r in fake.requests[:2]] == [
        ("GET", f"/v1/accounts/{ACC}/trailing-stops"), ("GET", f"/v1/accounts/{ACC}/positions/77/trailing-stop")]


async def test_trailing_stop_write() -> None:
    fake = FakeZeta()
    async with Client(make(fake, ZETA_MCP_TRADING="demo")) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        assert tools["set_trailing_stop"].annotations.read_only_hint is False
        assert tools["remove_trailing_stop"].annotations.read_only_hint is False
        made = data(await c.call_tool("set_trailing_stop", {"account_id": ACC, "ticket": 77, "distance": 20, "units": "pips",
                                                            "activate_after": 0, "step": 2}))
        assert made["units"] == "pips" and made["ticket"] == 77
        data(await c.call_tool("set_trailing_stop", {"account_id": ACC, "ticket": 77, "distance": 200}))
        puts = [b for r, b in zip(fake.requests, fake.bodies) if r.method == "PUT"]
        assert puts == [{"distance": 20, "units": "pips", "activateAfter": 0, "step": 2}, {"distance": 200, "units": "points"}]
        assert data(await c.call_tool("remove_trailing_stop", {"account_id": ACC, "ticket": 77})) == {"removed": 77}
        assert (fake.requests[-1].method, fake.requests[-1].url.path) == ("DELETE", f"/v1/accounts/{ACC}/positions/77/trailing-stop")
        # Demo mode: an account that is not a demo account is refused before anything is sent.
        before = len(fake.requests)
        assert error(await c.call_tool("set_trailing_stop", {"account_id": LIVE, "ticket": 77, "distance": 200}))["code"] == "mcp_demo_only"
        assert error(await c.call_tool("remove_trailing_stop", {"account_id": LIVE, "ticket": 77}))["code"] == "mcp_demo_only"
        assert not [r for r in fake.requests[before:] if r.method != "GET"]
