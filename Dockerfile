# Runs the Zeta API MCP server over stdio. Used by MCP directories to inspect the server;
# most people install it with `uvx zetaapi-mcp` or `pip install zetaapi-mcp` instead.
#
#   docker build -t zetaapi-mcp .
#   docker run -i --rm -e ZETA_API_KEY=zk_... zetaapi-mcp
FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir .

# Trading stays off unless ZETA_MCP_TRADING is set to demo or live.
ENV ZETA_MCP_TRADING=off
ENTRYPOINT ["zetaapi-mcp"]
