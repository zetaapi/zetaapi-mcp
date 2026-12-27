<p><a href="https://zetaapi.cloud/"><img src="https://zetaapi.cloud/brand/zeta-logo-light-512.png" width="48" height="48" alt="Zeta API logo"></a></p>

# Zeta API MCP server

The official [Model Context Protocol](https://modelcontextprotocol.io) server for
[Zeta API](https://zetaapi.cloud). It gives an AI agent (Claude, Cursor, VS Code, ChatGPT, your
own) tools to read and trade **MetaTrader 4 and MetaTrader 5** accounts at any broker.

Zeta API runs the MetaTrader terminal for you in the cloud, so this server needs **no terminal,
no Windows machine and no Wine**. It runs anywhere Python runs, including macOS and Linux.

```
agent  <- MCP ->  zetaapi-mcp  <- HTTPS ->  Zeta API  <->  your broker's MT4 / MT5 server
```

## Set up

1. Create a Zeta API account at https://zetaapi.cloud, add credits (from $10), add your MetaTrader account, and create an API key at
   https://zetaapi.cloud/app/keys.
2. Add the server to your agent. With [uv](https://docs.astral.sh/uv/) installed, nothing else
   needs installing.

**Claude Code**

```bash
claude mcp add zeta --env ZETA_API_KEY=zk_your_key -- uvx zetaapi-mcp
```

**Claude Desktop, Cursor, Windsurf** (`claude_desktop_config.json`, `.cursor/mcp.json`, ...)

```json
{
  "mcpServers": {
    "zeta": {
      "command": "uvx",
      "args": ["zetaapi-mcp"],
      "env": { "ZETA_API_KEY": "zk_your_key" }
    }
  }
}
```

**VS Code** (`.vscode/mcp.json`)

```json
{
  "servers": {
    "zeta": {
      "command": "uvx",
      "args": ["zetaapi-mcp"],
      "env": { "ZETA_API_KEY": "zk_your_key" }
    }
  }
}
```

Without uv: `pip install zetaapi-mcp`, then use `zetaapi-mcp` as the command.

Then ask: *"What is my balance and what positions do I have open?"*

## It is read-only until you say otherwise

An API key can trade real money, so the server starts with reading tools only. You turn the rest
on in the server's environment, where the agent cannot change it.

For an agent that should never trade, also give it a **read-only API key** (choose "Read only"
when you create the key): Zeta API itself then refuses every trade with `403 read_only_key`,
whatever the settings below say.

| Variable | Values | What it does |
|---|---|---|
| `ZETA_API_KEY` | `zk_...` | Required. |
| `ZETA_MCP_TRADING` | `off` (default), `demo`, `live` | `demo`: trading tools appear and work on demo accounts only. `live`: they work on every account. |
| `ZETA_MCP_MAX_VOLUME` | lots, for example `0.1` | The largest volume one order may have. Larger orders are refused before anything is sent. |
| `ZETA_MCP_ACCOUNTS` | `0` (default), `1` | Adds `add_account` and `remove_account`. |
| `ZETA_MT_PASSWORD` | your broker password | Used by `add_account`. The password is never a tool argument, so it never passes through the conversation. |
| `ZETA_BASE_URL` | URL | Default `https://zetaapi.cloud`. |

Start with `ZETA_MCP_TRADING=demo`. For a live account, set `ZETA_MCP_MAX_VOLUME` and keep your
agent's per-tool approval on for the trading tools. An AI agent can misread a request; these
settings limit what a mistake can cost, they do not remove the risk.

## Tools

Always on (read-only):

| Tool | Gives |
|---|---|
| `whoami` | checks the key; says which mode this server is in |
| `list_accounts`, `get_account` | accounts and their status |
| `wait_until_connected` | waits for a new or sleeping account to connect |
| `sleep_account` | puts an account to sleep when the agent has finished with it (connected time stops; nothing changes at the broker) |
| `get_account_info` | balance, equity, margin, free margin, profit, leverage |
| `get_positions`, `get_pending_orders` | open positions and pending orders |
| `get_quotes` | bid, ask and spread for up to 20 symbols |
| `get_candles` | price bars, `M1` to `MN1`, up to 1000 |
| `search_symbols` | contract size, minimum volume, volume step, stops level |
| `get_deals` | trade history |
| `get_stats` | trading statistics for a period: profit, win rate, profit factor, drawdown, growth |
| `get_risk` | the account's risk rules and how close it is to each limit: daily loss, maximum drawdown, profit target |
| `list_copy_links`, `get_copy_link` | copy trading links, the copies open now, and what was copied or skipped |
| `get_trade` | the record of one trading request |
| `list_brokers`, `get_usage` | known brokers; connected hours per day |

With `ZETA_MCP_TRADING=demo` or `live`:

| Tool | Does |
|---|---|
| `place_order` | market, limit or stop order, with optional stop loss and take profit |
| `close_position` | closes all or part of a position |
| `modify_position` | sets or removes stop loss / take profit |
| `modify_pending_order`, `cancel_pending_order` | changes or cancels a pending order |
| `create_copy_link` | copies a master account's new positions onto a follower (multiplier, fixed lot or balance ratio) |
| `set_copy_link_status`, `delete_copy_link` | pauses, resumes or ends a copy link |
| `set_risk_rules` | daily loss limit, maximum drawdown and profit target; reports a breach or closes everything |
| `reset_risk`, `remove_risk_rules` | ends a breach; removes the rules |

Every trade is sent with an `Idempotency-Key` and retried with the same key, so a dropped
connection cannot place it twice.

With `ZETA_MCP_ACCOUNTS=1`: `add_account`, `remove_account`.

## Good to know

- Accounts sleep after 2 hours without a request, or sooner if you set a shorter idle timeout in
  the dashboard's Settings, or when the agent calls `sleep_account` (sleeping is not billed; each wake-up counts as at least 20 minutes). The first call to a
  sleeping account answers `account_not_connected`; the agent then calls `wait_until_connected`
  (30-45 s) and tries again.
- Use the usual symbol names (`EURUSD`, `XAUUSD`). Zeta API maps them to the broker's own
  (`EURUSDm`) and returns that as `brokerSymbol`.
- Live price streaming is not an MCP tool. Use the Zeta API stream or WebSocket from your own
  code for that: https://zetaapi.cloud/docs.

## Try it on Glama

The server is listed on Glama: https://glama.ai/mcp/servers/zetaapi/zetaapi-mcp. There you can
browse its tools, see its quality score, and test it online with the
[MCP Inspector](https://glama.ai/mcp/inspector).

## Development

```bash
pip install -e ".[dev]"
pytest -q
```

Guide: [MetaTrader MCP server: connect Claude or Cursor to MT4 and MT5](https://zetaapi.cloud/blog/metatrader-mcp-server/). API docs: https://zetaapi.cloud/docs. For coding agents: https://zetaapi.cloud/llms.txt and https://zetaapi.cloud/llms-full.txt.

MIT. Beta. Trading carries risk; nothing here is financial advice. Support: support@zetaapi.cloud
