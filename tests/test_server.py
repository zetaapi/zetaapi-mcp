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
TRADING_TOOLS = {"place_order", "close_position", "modify_position", "modify_pending_order", "cancel_pending_order",
                 "create_copy_link", "set_copy_link_status", "delete_copy_link", "set_risk_rules", "reset_risk", "remove_risk_rules"}
ACCOUNT_TOOLS = {"add_account", "remove_account"}


class FakeZeta:
    def __init__(self) -> None:
        self.requests: List[httpx.Request] = []
        self.bodies: List[Any] = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        body = json.loads(req.content) if req.content else None
        self.bodies.append(body)
        p, m = req.url.path, req.method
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
        if p.endswith("/orders") and m == "POST":
            return httpx.Response(201, json={"id": "ord_1", "status": "filled", "symbol": body["symbol"], "volume": body["volume"], "position": 77})
        if p.endswith("/positions/77") and m == "PATCH":
            return httpx.Response(200, json={"id": "ord_2", "status": "done"})
        return httpx.Response(404, json={"error": {"code": "not_found", "message": "no such route", "requestId": "r0"}})

    @staticmethod
    def link() -> Dict[str, Any]:
        return {"id": "lnk_1", "sourceAccountId": LIVE, "targetAccountId": ACC, "status": "active", "statusReason": None,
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
    assert {"whoami", "list_accounts", "get_account_info", "get_quotes", "get_candles", "get_trade", "get_stats", "get_risk",
            "list_copy_links", "get_copy_link"} <= tools
    assert not tools & (TRADING_TOOLS | ACCOUNT_TOOLS)


async def test_opt_in_tools_and_annotations() -> None:
    server = make(FakeZeta(), ZETA_MCP_TRADING="demo", ZETA_MCP_ACCOUNTS="1")
    async with Client(server) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
    assert TRADING_TOOLS | ACCOUNT_TOOLS <= set(tools)
    assert tools["get_positions"].annotations.read_only_hint is True
    assert tools["place_order"].annotations.read_only_hint is False
    assert tools["place_order"].annotations.destructive_hint is True


async def test_reads_send_the_key() -> None:
    fake = FakeZeta()
    async with Client(make(fake)) as c:
        me = data(await c.call_tool("whoami"))
        assert me["tenant"]["name"] == "Test" and me["server"]["trading"] == "off"
        assert data(await c.call_tool("list_accounts"))["data"][0]["id"] == ACC
        assert data(await c.call_tool("get_account_info", {"account_id": ACC}))["data"]["balance"] == 1000.0
        assert data(await c.call_tool("get_quotes", {"account_id": ACC, "symbols": ["EURUSD"]}))["data"][0]["bid"] == 1.1
        assert data(await c.call_tool("wait_until_connected", {"account_id": ACC}))["status"] == "connected"
    assert all(r.headers["authorization"] == "Bearer zk_test_key" for r in fake.requests)
    assert fake.requests[3].url.params["symbols"] == "EURUSD"


async def test_sleep_account_is_always_there_and_not_a_trade() -> None:
    fake = FakeZeta()
    server = make(fake)
    async with Client(server) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        assert tools["sleep_account"].annotations.read_only_hint is False
        assert tools["sleep_account"].annotations.destructive_hint is False
        assert data(await c.call_tool("sleep_account", {"account_id": ACC}))["status"] == "sleeping"
    assert (fake.requests[-1].method, fake.requests[-1].url.path) == ("POST", f"/v1/accounts/{ACC}/sleep")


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


async def test_modify_position_keep_set_remove() -> None:
    fake = FakeZeta()
    async with Client(make(fake, ZETA_MCP_TRADING="demo")) as c:
        data(await c.call_tool("modify_position", {"account_id": ACC, "ticket": 77, "sl": 1.05, "remove_tp": True}))
        data(await c.call_tool("modify_position", {"account_id": ACC, "ticket": 77, "sl": 1.05, "adjust_stops": True}))
        none = error(await c.call_tool("modify_position", {"account_id": ACC, "ticket": 77}))
    assert none["code"] == "nothing_to_change"
    patch = [b for r, b in zip(fake.requests, fake.bodies) if r.method == "PATCH"]
    assert patch == [{"sl": 1.05, "tp": None}, {"sl": 1.05, "adjustStops": True}]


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
