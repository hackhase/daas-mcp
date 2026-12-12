"""回归检查：工具必须返回结构对象，超长时必须按条目裁剪而不是把字符串切坏。

这两个点都在 0.1.2 修过，容易被后续改动改回去，所以留成脚本：
    .venv\\Scripts\\python tests\\check_shape.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def show(label: str, value: object) -> None:
    print(f"  {label}: {value}")


async def main() -> int:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "daas_mcp"],
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    failed = 0

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            # ---- 1) 不许出现 {"result": "<json 字符串>"} 这种二次序列化 ----
            print("[1] 返回结构")
            res = await session.call_tool(
                "forex_convert",
                {"from_currency": "USD", "to_currency": "CNY", "amount": 100},
            )
            structured = getattr(res, "structuredContent", None)
            text = res.content[0].text if res.content else ""

            if isinstance(structured, dict) and set(structured) == {"result"} and isinstance(
                structured["result"], str
            ):
                print("  ❌ 仍被包成 {result: <str>}，存在二次序列化")
                failed += 1
            else:
                print("  ✅ 不是 {result: str} 结构")
            show("structuredContent", json.dumps(structured, ensure_ascii=False)[:200] if structured else None)
            show("text 头部", text.replace("\n", " ")[:160])

            # ---- 2) 大结果必须是合法 JSON，且靠裁剪条目而不是切字符 ----
            print("\n[2] 大结果（page_size=50）")
            res2 = await session.call_tool("bid_search", {"keyword": "空调", "page_size": 50})
            text2 = res2.content[0].text if res2.content else ""
            show("返回字符数", len(text2))
            try:
                data = json.loads(text2)
            except Exception as exc:  # noqa: BLE001
                print(f"  ❌ JSON 解析失败：{exc}")
                print("  " + text2[:300].replace("\n", " "))
                return 1
            print("  ✅ 合法 JSON")
            show("total", data.get("total"))
            show("returned", data.get("returned"))
            show("truncated", data.get("truncated"))
            show("truncated_fields", data.get("truncated_fields"))
            if len(text2) > 9000 and not data.get("truncated"):
                print("  ⚠️ 超预算却没标 truncated，检查裁剪逻辑")
                failed += 1

    print("\n结果:", "✅ 全部通过" if failed == 0 else f"❌ {failed} 项待修")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))