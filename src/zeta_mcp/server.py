"""The Zeta API MCP server: MetaTrader 4 and 5 accounts as tools for an AI agent.

Reading is always on. Trading and account management are off until the person running the
server turns them on with environment variables (see ``Settings``).
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Literal, Mapping, Optional

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from zeta import AsyncZeta, ZetaError

from . import __version__

Timeframe = Literal["M1", "M5", "M15", "M30", "H1", "H4", "D1", "W1", "MN1"]

INSTRUCTIONS = """\
Zeta API (https://zetaapi.cloud) runs MetaTrader 4 and MetaTrader 5 broker accounts in the cloud.
These tools read those accounts and, when the person running this server has allowed it, trade on them.

- Start with list_accounts to get an account id. Data tools need the account to be "connected".
- A "sleeping" account wakes on the first data call: that call fails with account_not_connected,
  then call wait_until_connected and try again (about 30-45 s).
- Connected time is what the account's owner pays for. When you have finished reading an account
  and will not need it again soon, call sleep_account. Positions and orders stay at the broker.
- Use the usual symbol name (EURUSD, XAUUSD). The broker's own name comes back as brokerSymbol.
- Trading tools exist only when trading is turned on. Place, change or close a trade only when the
  person asked for exactly that trade. Never guess a volume: ask.
- A trade whose status is "sent" or "unknown" is NOT known to have failed. Do not place it again:
  call get_trade with its id until the status settles.
- Never retry after auth_failed, and never ask for a broker password in the conversation.
"""

READ = ToolAnnotations(readOnlyHint=True, openWorldHint=True)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=True)
SLEEP = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True)
DESTRUCTIVE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=True)


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Settings:
    """Read from the environment of the process that runs the server.

    ZETA_API_KEY          required. A Zeta API key (starts with zk_).
    ZETA_BASE_URL         optional. Default https://zetaapi.cloud.
    ZETA_MCP_TRADING      off (default) | demo | live. "demo" trades on demo accounts only.
    ZETA_MCP_MAX_VOLUME   optional. Largest volume (lots) one order may have.
    ZETA_MCP_ACCOUNTS     0 (default) | 1. Allows add_account and remove_account.
    ZETA_MT_PASSWORD      the broker password add_account sends. It is never a tool argument.
    """

    api_key: str
    base_url: str = "https://zetaapi.cloud"
    trading: str = "off"
    max_volume: Optional[float] = None
    manage_accounts: bool = False
    mt_password: Optional[str] = None

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> "Settings":
        e = os.environ if env is None else env
        key = (e.get("ZETA_API_KEY") or "").strip()
        if not key:
            raise ConfigError("ZETA_API_KEY is not set. Create a key at https://zetaapi.cloud/app/keys")
        trading = (e.get("ZETA_MCP_TRADING") or "off").strip().lower()
        if trading not in ("off", "demo", "live"):
            raise ConfigError('ZETA_MCP_TRADING must be "off", "demo" or "live"')
        max_volume: Optional[float] = None
        raw = (e.get("ZETA_MCP_MAX_VOLUME") or "").strip()
        if raw:
            try:
                max_volume = float(raw)
            except ValueError:
                raise ConfigError("ZETA_MCP_MAX_VOLUME must be a number of lots, for example 0.1") from None
            if not max_volume > 0:
                raise ConfigError("ZETA_MCP_MAX_VOLUME must be above 0")
        return cls(
            api_key=key,
            base_url=(e.get("ZETA_BASE_URL") or "https://zetaapi.cloud").strip(),
            trading=trading,
            max_volume=max_volume,
            manage_accounts=(e.get("ZETA_MCP_ACCOUNTS") or "").strip().lower() in ("1", "true", "yes", "on"),
            mt_password=e.get("ZETA_MT_PASSWORD") or None,
        )


class ToolFailure(ToolError):
    """Raised inside a tool: the agent sees the message (JSON) as the tool's error."""


def _fail(err: ZetaError) -> ToolFailure:
    out: Dict[str, Any] = {"code": err.code, "message": err.message}
    if err.status:
        out["status"] = err.status
    if err.details:
        out["details"] = err.details
    if err.request_id:
        out["requestId"] = err.request_id
    if err.code == "account_not_connected":
        out["hint"] = "Call wait_until_connected for this account, then try again."
    elif err.status in (0, 504):
        out["hint"] = ("No answer arrived. If this was a trade, its outcome is not known: do NOT place it again. "
                       "Check get_positions / get_pending_orders first.")
    return ToolFailure(json.dumps(out, default=str))


def build_server(settings: Optional[Settings] = None, *, transport: Optional[httpx.AsyncBaseTransport] = None) -> MCPServer:
    """Builds the server. ``transport`` replaces the network in tests."""
    cfg = settings or Settings.from_env()
    zeta = AsyncZeta(api_key=cfg.api_key, base_url=cfg.base_url, transport=transport)
    mcp = MCPServer("zeta-api", instructions=INSTRUCTIONS, version=__version__, website_url="https://zetaapi.cloud", log_level="WARNING")
    demo_checked: Dict[str, bool] = {}

    async def call(coro: Any) -> Any:
        try:
            return await coro
        except ZetaError as err:
            raise _fail(err) from None

    # ---------------------------------------------------------------- reading

    @mcp.tool(title="Who am I", annotations=READ, structured_output=False)
    async def whoami() -> Dict[str, Any]:
        """Checks the API key and says what this server may do (trading mode, limits)."""
        me = await call(zeta.me())
        return {**me, "server": {"version": __version__, "trading": cfg.trading, "maxVolume": cfg.max_volume,
                                 "manageAccounts": cfg.manage_accounts}}

    @mcp.tool(title="List accounts", annotations=READ, structured_output=False)
    async def list_accounts(limit: int = 50, cursor: Optional[str] = None) -> Dict[str, Any]:
        """Lists the MetaTrader accounts on this Zeta API key: id, platform (mt4/mt5), login, server,
        status, isDemo. Pass nextCursor back as cursor for the next page."""
        return dict(await call(zeta.accounts.list(limit=limit, cursor=cursor)))

    @mcp.tool(title="Get account", annotations=READ, structured_output=False)
    async def get_account(account_id: str) -> Dict[str, Any]:
        """One account's status (connected, sleeping, auth_failed ...). Does not wake a sleeping account."""
        return dict(await call(zeta.accounts.get(account_id)))

    @mcp.tool(title="Wait until connected", annotations=READ, structured_output=False)
    async def wait_until_connected(account_id: str, timeout_seconds: int = 45) -> Dict[str, Any]:
        """Waits (at most timeout_seconds, 5-50) for the account to be "connected" and returns its
        latest status. If it is still not connected, call again. Stops at once on auth_failed or stopped."""
        deadline = time.monotonic() + max(5, min(int(timeout_seconds), 50))
        while True:
            acc = dict(await call(zeta.accounts.get(account_id)))
            if acc.get("status") in ("connected", "auth_failed", "stopped") or time.monotonic() >= deadline:
                return acc
            await asyncio.sleep(3)

    @mcp.tool(title="Put an account to sleep", annotations=SLEEP, structured_output=False)
    async def sleep_account(account_id: str) -> Dict[str, Any]:
        """Puts a connected account to sleep now: its cloud terminal closes and connected time stops
        being charged. Nothing changes at the broker (positions, stop loss, take profit and pending
        orders stay). The next data call wakes it again in about 30-45 s. Use it when you have finished
        with an account. Fails with order_in_progress while an order is still being confirmed."""
        return dict(await call(zeta.accounts.sleep(account_id)))

    @mcp.tool(title="Account balance and equity", annotations=READ, structured_output=False)
    async def get_account_info(account_id: str) -> Dict[str, Any]:
        """Balance, equity, margin, free margin, margin level, floating profit, leverage, currency."""
        return dict(await call(zeta.account(account_id).info()))

    @mcp.tool(title="Open positions", annotations=READ, structured_output=False)
    async def get_positions(account_id: str) -> Dict[str, Any]:
        """Open positions: ticket, symbol, side, volume, openPrice, currentPrice, sl, tp, profit, swap."""
        return dict(await call(zeta.account(account_id).positions()))

    @mcp.tool(title="Pending orders", annotations=READ, structured_output=False)
    async def get_pending_orders(account_id: str) -> Dict[str, Any]:
        """Pending (limit and stop) orders: ticket, symbol, type, volume, price, sl, tp, expiration."""
        return dict(await call(zeta.account(account_id).orders()))

    @mcp.tool(title="Quotes", annotations=READ, structured_output=False)
    async def get_quotes(account_id: str, symbols: List[str]) -> Dict[str, Any]:
        """Current bid, ask and spread for 1-20 symbols, as this account's broker quotes them."""
        return {"data": await call(zeta.account(account_id).quotes(symbols))}

    @mcp.tool(title="Candles", annotations=READ, structured_output=False)
    async def get_candles(account_id: str, symbol: str, timeframe: Timeframe, limit: int = 100,
                          from_time: Optional[str] = None, to_time: Optional[str] = None) -> Dict[str, Any]:
        """Price bars, oldest first: time, open, high, low, close, tickVolume. limit 1-1000.
        from_time / to_time are ISO 8601 (2026-12-01T00:00:00Z). Ask for only as many bars as you need."""
        return dict(await call(zeta.account(account_id).candles(symbol, timeframe, limit=limit, from_=from_time, to=to_time)))

    @mcp.tool(title="Search symbols", annotations=READ, structured_output=False)
    async def search_symbols(account_id: str, search: str, limit: int = 25) -> Dict[str, Any]:
        """Finds symbols on this account's broker by part of the name ("EUR", "XAU"): digits, contract
        size, volumeMin, volumeMax, volumeStep, stopsLevel, tradable. Check volumeMin and volumeStep
        before sizing an order."""
        found = await call(zeta.account(account_id).symbols(search))
        n = max(1, min(int(limit), 200))
        return {"data": found[:n], "total": len(found)}

    @mcp.tool(title="Trade history", annotations=READ, structured_output=False)
    async def get_deals(account_id: str, from_time: Optional[str] = None, to_time: Optional[str] = None,
                        limit: int = 100) -> Dict[str, Any]:
        """Closed deals (trade history) between two ISO 8601 times. limit up to 1000."""
        return dict(await call(zeta.account(account_id).history.deals(from_=from_time, to=to_time, limit=limit)))

    @mcp.tool(title="Trading statistics", annotations=READ, structured_output=False)
    async def get_stats(account_id: str, from_time: Optional[str] = None, to_time: Optional[str] = None) -> Dict[str, Any]:
        """How the account traded in a period (default: the last 30 days; ISO 8601 times): net profit,
        win rate, profit factor, growth, largest drawdown, best and worst trade, per symbol and per day.
        Use this for "how am I doing" questions, not get_deals."""
        return dict(await call(zeta.account(account_id).stats(from_=from_time, to=to_time)))

    @mcp.tool(title="Risk rules and limits", annotations=READ, structured_output=False)
    async def get_risk(account_id: str) -> Dict[str, Any]:
        """The account's risk rules (daily loss limit, maximum drawdown, profit target) and how close
        it is to each: the limit, what is used, what remains and the equity level that breaches it,
        plus any breach and whether new orders are refused. rules and state are null when no rules
        are set. Use this for "how close am I to my limits" questions."""
        return dict(await call(zeta.account(account_id).risk()))

    @mcp.tool(title="Copy trading links", annotations=READ, structured_output=False)
    async def list_copy_links() -> Dict[str, Any]:
        """The copy trading links of this workspace: which master account is copied to which follower,
        the sizing, and whether each link is active, paused or stopped (statusReason says why)."""
        return {"data": await call(zeta.copy.list())}

    @mcp.tool(title="One copy trading link", annotations=READ, structured_output=False)
    async def get_copy_link(link_id: str, events: int = 20) -> Dict[str, Any]:
        """One copy link with the copies open now (positions) and what was copied or skipped lately
        (events, newest first, up to 200). Use this for "did my trade get copied" and "why was it
        skipped" questions."""
        link = dict(await call(zeta.copy.get(link_id)))
        link["events"] = await call(zeta.copy.events(link_id, limit=max(1, min(events, 200))))
        return link

    @mcp.tool(title="Look up a trade", annotations=READ, structured_output=False)
    async def get_trade(account_id: str, trade_id: str) -> Dict[str, Any]:
        """The record of one trading request by the id a trading tool returned. Use it to settle a
        trade whose status was "sent" or "unknown"."""
        return dict(await call(zeta.account(account_id).get_order(trade_id)))

    @mcp.tool(title="List brokers", annotations=READ, structured_output=False)
    async def list_brokers() -> Dict[str, Any]:
        """Brokers Zeta API already knows. Any other MT4/MT5 broker is found the first time an account uses it."""
        return {"data": await call(zeta.brokers())}

    @mcp.tool(title="Usage", annotations=READ, structured_output=False)
    async def get_usage(from_day: Optional[str] = None, to_day: Optional[str] = None) -> Dict[str, Any]:
        """Connected account-hours per UTC day (YYYY-MM-DD; default the last 30 days)."""
        return dict(await call(zeta.usage(from_day, to_day)))

    # ---------------------------------------------------------------- trading

    if cfg.trading in ("demo", "live"):

        async def guard(account_id: str, volume: Optional[float] = None) -> None:
            if volume is not None and cfg.max_volume is not None and volume > cfg.max_volume + 1e-9:
                raise ToolFailure(json.dumps({
                    "code": "mcp_volume_limit",
                    "message": f"This server allows at most {cfg.max_volume:g} lots per order (ZETA_MCP_MAX_VOLUME). "
                               "Nothing was sent.",
                }))
            if cfg.trading == "demo" and not demo_checked.get(account_id):
                acc = await call(zeta.accounts.get(account_id))
                if acc.get("isDemo") is not True:
                    raise ToolFailure(json.dumps({
                        "code": "mcp_demo_only",
                        "message": "This server trades on demo accounts only (ZETA_MCP_TRADING=demo) and this "
                                   "account is not known to be a demo account. Nothing was sent.",
                    }))
                demo_checked[account_id] = True

        @mcp.tool(title="Place an order", annotations=DESTRUCTIVE, structured_output=False)
        async def place_order(account_id: str, symbol: str, side: Literal["buy", "sell"], volume: float,
                              type: Literal["market", "limit", "stop"] = "market", price: Optional[float] = None,
                              sl: Optional[float] = None, tp: Optional[float] = None,
                              comment: Optional[str] = None, adjust_stops: bool = False) -> Dict[str, Any]:
            """Places a market, limit or stop order. This can spend real money: call it only for a trade
            the person asked for, with the volume (lots) they gave. limit and stop need price; market must
            not have one. sl / tp are prices; adjust_stops=True places one that is closer than the broker
            allows at the closest allowed level instead of refusing the order. Returns the trade record; "position" is the ticket to close
            later. Status "sent" or "unknown" means not known yet: poll get_trade, do not place it again."""
            await guard(account_id, volume)
            return dict(await call(zeta.account(account_id).place_order(
                symbol, side, volume, type=type, price=price, sl=sl, tp=tp, comment=comment, adjust_stops=adjust_stops)))

        @mcp.tool(title="Close a position", annotations=DESTRUCTIVE, structured_output=False)
        async def close_position(account_id: str, ticket: int, volume: Optional[float] = None) -> Dict[str, Any]:
            """Closes an open position by ticket: all of it, or only `volume` lots."""
            await guard(account_id)
            return dict(await call(zeta.account(account_id).close_position(ticket, volume=volume)))

        @mcp.tool(title="Change stop loss / take profit", annotations=DESTRUCTIVE, structured_output=False)
        async def modify_position(account_id: str, ticket: int, sl: Optional[float] = None, tp: Optional[float] = None,
                                  remove_sl: bool = False, remove_tp: bool = False,
                                  adjust_stops: bool = False) -> Dict[str, Any]:
            """Sets or removes the stop loss / take profit of an open position. A value not given is kept.
            adjust_stops=True places a level that is closer than the broker allows at the closest allowed one."""
            await guard(account_id)
            kw: Dict[str, Any] = {}
            if remove_sl or sl is not None:
                kw["sl"] = None if remove_sl else sl
            if remove_tp or tp is not None:
                kw["tp"] = None if remove_tp else tp
            if not kw:
                raise ToolFailure(json.dumps({"code": "nothing_to_change", "message": "Give sl, tp, remove_sl or remove_tp."}))
            return dict(await call(zeta.account(account_id).modify_position(ticket, adjust_stops=adjust_stops, **kw)))

        @mcp.tool(title="Change a pending order", annotations=DESTRUCTIVE, structured_output=False)
        async def modify_pending_order(account_id: str, ticket: int, price: Optional[float] = None,
                                       sl: Optional[float] = None, tp: Optional[float] = None,
                                       remove_sl: bool = False, remove_tp: bool = False,
                                       adjust_stops: bool = False) -> Dict[str, Any]:
            """Changes the price, stop loss or take profit of a pending order. A value not given is kept.
            adjust_stops=True places a level that is closer than the broker allows at the closest allowed one."""
            await guard(account_id)
            kw: Dict[str, Any] = {}
            if price is not None:
                kw["price"] = price
            if remove_sl or sl is not None:
                kw["sl"] = None if remove_sl else sl
            if remove_tp or tp is not None:
                kw["tp"] = None if remove_tp else tp
            if not kw:
                raise ToolFailure(json.dumps({"code": "nothing_to_change", "message": "Give price, sl, tp, remove_sl or remove_tp."}))
            return dict(await call(zeta.account(account_id).modify_order(ticket, adjust_stops=adjust_stops, **kw)))

        @mcp.tool(title="Cancel a pending order", annotations=DESTRUCTIVE, structured_output=False)
        async def cancel_pending_order(account_id: str, ticket: int) -> Dict[str, Any]:
            """Cancels a pending order by ticket."""
            await guard(account_id)
            return dict(await call(zeta.account(account_id).cancel_order(ticket)))

        @mcp.tool(title="Start copying an account", annotations=DESTRUCTIVE, structured_output=False)
        async def create_copy_link(master_account_id: str, follower_account_id: str,
                                   sizing_mode: Literal["multiplier", "fixedLot", "balanceRatio"] = "multiplier",
                                   sizing_value: Optional[float] = 1.0, max_volume: Optional[float] = None,
                                   symbols: Optional[List[str]] = None, symbol_map: Optional[Dict[str, str]] = None,
                                   reverse: bool = False, copy_stops: bool = True) -> Dict[str, Any]:
            """Copies every new position of the master account onto the follower from now on (positions
            the master already holds are not copied). The follower places real orders by itself, so
            confirm the two accounts and the sizing with the person first. sizing_mode: multiplier
            (follower volume = master volume x sizing_value), fixedLot (always sizing_value lots) or
            balanceRatio (by the two balances; sizing_value is ignored). max_volume caps each copy.
            symbols limits what is copied; symbol_map renames symbols for the follower's broker.
            Both accounts stay connected while the link is active, and connected hours are billed."""
            cap = max_volume if max_volume is not None else cfg.max_volume
            if cfg.max_volume is not None and cap is not None and cap > cfg.max_volume + 1e-9:
                cap = cfg.max_volume
            await guard(follower_account_id)
            sizing: Dict[str, Any] = {"mode": sizing_mode}
            if sizing_mode != "balanceRatio":
                sizing["value"] = sizing_value
            return dict(await call(zeta.copy.create(
                master_account_id, follower_account_id, sizing=sizing, symbols=symbols, symbol_map=symbol_map,  # type: ignore[arg-type]
                max_volume=cap, reverse=reverse or None, copy_stops=None if copy_stops else False)))

        @mcp.tool(title="Pause or resume copying", annotations=WRITE, structured_output=False)
        async def set_copy_link_status(link_id: str, status: Literal["active", "paused"]) -> Dict[str, Any]:
            """Pauses a copy link (nothing new is copied; copies already open stay open) or starts it
            again. What the master opened while it was paused is not copied afterwards."""
            if status == "active":
                await guard((await call(zeta.copy.get(link_id)))["targetAccountId"])
            return dict(await call(zeta.copy.update(link_id, status=status)))

        @mcp.tool(title="Stop copying an account", annotations=DESTRUCTIVE, structured_output=False)
        async def delete_copy_link(link_id: str) -> Dict[str, Any]:
            """Ends a copy link for good. Positions already copied stay open on the follower: close
            them with close_position if the person wants them closed."""
            await call(zeta.copy.delete(link_id))
            return {"removed": link_id}

        @mcp.tool(title="Set risk rules", annotations=DESTRUCTIVE, structured_output=False)
        async def set_risk_rules(account_id: str, daily_loss_percent: Optional[float] = None,
                                 max_drawdown_percent: Optional[float] = None, profit_target_percent: Optional[float] = None,
                                 trailing_drawdown: bool = False, starting_balance: Optional[float] = None,
                                 action: Literal["notify", "close_all"] = "notify") -> Dict[str, Any]:
            """Sets or replaces the account's risk rules, each as a percent of the starting balance: a
            daily loss limit, a maximum drawdown (fixed, or trailing the highest equity) and a profit
            target. Give at least one. action notify only reports a breach; close_all also closes
            every position, cancels pending orders and refuses new orders until the trading day ends
            or reset_risk is called, so confirm close_all with the person first. An account with rules
            stays connected, and connected hours are billed."""
            await guard(account_id)
            pct = lambda v: None if v is None else {"percent": v}  # noqa: E731
            drawdown = None if max_drawdown_percent is None else {"percent": max_drawdown_percent, "mode": "trailing" if trailing_drawdown else "fixed"}
            return dict(await call(zeta.account(account_id).set_risk(
                daily_loss=pct(daily_loss_percent), max_drawdown=drawdown, profit_target=pct(profit_target_percent),
                starting_balance=starting_balance, action=action)))

        @mcp.tool(title="End a risk breach", annotations=WRITE, structured_output=False)
        async def reset_risk(account_id: str) -> Dict[str, Any]:
            """Ends a risk breach and starts measuring again from the account as it is now: new orders
            are accepted again. Ask the person before calling it."""
            await guard(account_id)
            return dict(await call(zeta.account(account_id).reset_risk()))

        @mcp.tool(title="Remove risk rules", annotations=DESTRUCTIVE, structured_output=False)
        async def remove_risk_rules(account_id: str) -> Dict[str, Any]:
            """Removes the account's risk rules (this also ends a breach). Nothing changes at the broker."""
            await guard(account_id)
            await call(zeta.account(account_id).delete_risk())
            return {"removed": account_id}

    # ------------------------------------------------------- account management

    if cfg.manage_accounts:

        @mcp.tool(title="Add an account", annotations=WRITE, structured_output=False)
        async def add_account(login: int, server: str, platform: Literal["mt5", "mt4"] = "mt5") -> Dict[str, Any]:
            """Adds a MetaTrader account to Zeta API. The broker password is NOT an argument: it is read
            from the ZETA_MT_PASSWORD environment variable of this server, so never ask for it in the
            conversation. `server` is exactly what the broker shows in the MetaTrader login window
            (for example Exness-MT5Trial9). Then call wait_until_connected. Connected hours are billed, at
            least 20 minutes per wake-up."""
            if not cfg.mt_password:
                raise ToolFailure(json.dumps({
                    "code": "mcp_no_password",
                    "message": "ZETA_MT_PASSWORD is not set in this server's environment. Ask the person to set it "
                               "in the MCP server configuration (not in the chat), or to add the account at "
                               "https://zetaapi.cloud/app.",
                }))
            return dict(await call(zeta.accounts.create(login, cfg.mt_password, server, platform=platform)))

        @mcp.tool(title="Remove an account", annotations=DESTRUCTIVE, structured_output=False)
        async def remove_account(account_id: str) -> Dict[str, Any]:
            """Removes an account from Zeta API. Its terminal stops; open positions stay open at the broker."""
            await call(zeta.accounts.delete(account_id))
            return {"removed": account_id}

    return mcp


def main() -> None:
    """Entry point: ``zetaapi-mcp`` talks MCP over stdio."""
    import sys

    try:
        server = build_server()
    except ConfigError as e:
        print(f"zetaapi-mcp: {e}", file=sys.stderr)
        raise SystemExit(2) from None
    server.run("stdio")
