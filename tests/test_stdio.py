"""用官方 MCP 客户端跑一次 stdio 握手，确认能被 Claude Code 这类客户端正常加载。

只验证协议层：initialize → tools/list → tools/call。
运行：.venv\\Scripts\\python tests\\test_stdio.py
"""

from __future__ import annotations

import asyncio
import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main() -> int:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "daas_mcp"],
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            print("server:", init.serverInfo.name, init.serverInfo.version)

            tools = await session.list_tools()
            names = [t.name for t in tools.tools]
            print(f"tools({len(names)}):", ", ".join(names))

            expected = {"bid_search", "bid_project", "bid_brand", "housing_price", "stock_query", "forex_convert", "data_overview"}
            missing = expected - set(names)
            if missing:
                print("MISSING:", missing)
                return 1

            for name, args in [
                ("forex_convert", {"from_currency": "USD", "to_currency": "CNY", "amount": 100}),
                ("housing_price", {"city": "宁波", "district": "鄞州区"}),
            ]:
                result = await session.call_tool(name, args)
                text = result.content[0].text if result.content else ""
                print(f"\n[{name}] {'ERROR' if result.isError else 'ok'}")
                print("  " + text.replace("\n", " ")[:180])

    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))