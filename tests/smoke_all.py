"""全工具冒烟：每个工具真打一次上游，确认改造后 7 个都还能用。

    .venv\\Scripts\\python tests\\smoke_all.py

判定标准：不抛异常、返回是合法 JSON、没有 ok=False。只打印结构不打印全量内容，
避免刷屏，也避免把上游数据落到日志里。
"""

from __future__ import annotations

import asyncio
import json
import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

CASES: list[tuple[str, dict]] = [
    ("data_overview", {}),
    ("bid_search", {"keyword": "空调", "page_size": 5}),
    ("bid_project", {"keyword": "空调"}),
    ("bid_brand", {"brand": "海康"}),
    ("housing_price", {"city": "宁波"}),
    ("stock_query", {"query": "600519"}),
    ("forex_convert", {"from_currency": "USD", "to_currency": "CNY"}),
]


async def main() -> int:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "daas_mcp"],
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    bad = 0

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            for name, args in CASES:
                try:
                    res = await session.call_tool(name, args)
                except Exception as exc:  # noqa: BLE001
                    bad += 1
                    print(f"[ERR] {name:16s} 调用异常 {type(exc).__name__}: {exc}")
                    continue

                text = res.content[0].text if res.content else ""
                try:
                    data = json.loads(text)
                except Exception:  # noqa: BLE001
                    bad += 1
                    print(f"[ERR] {name:16s} 返回不是合法 JSON，前 120 字：{text[:120]}")
                    continue

                is_err = bool(res.isError) or (isinstance(data, dict) and data.get("ok") is False)
                if is_err:
                    bad += 1
                    print(f"[ERR] {name:16s} {str(data)[:160]}")
                    continue

                keys = list(data)[:7] if isinstance(data, dict) else type(data).__name__
                print(f"[ok ] {name:16s} {len(text):5d} 字符  字段={keys}")

    print("\n" + ("✅ 7 个工具全部可用" if bad == 0 else f"❌ {bad} 个工具失败"))
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))