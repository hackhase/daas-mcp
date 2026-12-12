"""对线上接口实跑一遍，确认每个工具都能拿到真实数据。

不是单元测试（不打桩），是"这玩意儿到底通不通"的检查。
运行：.venv\\Scripts\\python tests\\smoke_live.py
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from daas_mcp import server  # noqa: E402

CASES = [
    ("data_overview", lambda: server.data_overview()),
    ("bid_search 宁波+医院", lambda: server.bid_search(city="宁波", keyword="医院", page_size=3)),
    ("bid_search 中标+鄞州区", lambda: server.bid_search(district="鄞州区", stage="中标", page_size=3)),
    ("bid_search 房建+时间窗", lambda: server.bid_search(industry="房屋建筑", date_from="2026-12-01", page_size=3)),
    ("bid_project 关键词", lambda: server.bid_project(keyword="银行")),
    ("bid_brand 海康", lambda: server.bid_brand("海康", limit=5)),
    ("housing_price 宁波", lambda: server.housing_price(city="宁波")),
    ("housing_price 宁波鄞州", lambda: server.housing_price(city="宁波", district="鄞州区")),
    ("housing_price 小区走势", lambda: server.housing_price(city="杭州", community="绿城", months=6)),
    ("stock_query 茅台", lambda: server.stock_query("贵州茅台", history_days=5)),
    ("stock_query 多只", lambda: server.stock_query("600519,000001")),
    ("forex_convert", lambda: server.forex_convert("USD", "CNY", 100)),
    ("错误路径 城市", lambda: server.bid_search(city="上海")),
    ("错误路径 行业", lambda: server.bid_search(industry="造火箭")),
]


def main() -> int:
    failed = 0
    for name, fn in CASES:
        started = time.time()
        out = fn()
        cost = time.time() - started

        # 工具现在返回结构对象（0.1.2 起），不再是 json 字符串
        payload = out if isinstance(out, dict) else None
        ok = isinstance(payload, dict) and payload.get("ok") is not False
        head = json.dumps(payload, ensure_ascii=False)[:220] if payload is not None else str(out)[:220]
        print(f"[{'PASS' if ok else 'CHECK'}] {name}  {cost:.1f}s")
        print(f"    {head}")
        if not ok and "错误路径" not in name:
            failed += 1
        print()

    print(f"失败 {failed} 项 / 共 {len(CASES)} 项")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())