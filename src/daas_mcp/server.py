"""老王数据 MCP Server —— 把 4 个真实数据集包装成 agent 可直接调用的工具。

设计取舍：
- 只读。写接口（ingest / 上报）一律不暴露，避免 agent 误写生产数据。
- 每个工具都做"人话 → 接口参数"的翻译，模型不需要知道 330200 是宁波。
- 返回的是结构化对象，不是序列化后的字符串：交给框架统一编码，避免外面再包
  一层 {"result": "..."} 造成二次序列化。
- 超出长度预算时按"条目"裁切，保证输出永远是合法 JSON，并在 truncated 字段说明裁了什么。
"""

from __future__ import annotations

import functools
import json
from datetime import date, timedelta
from typing import Any

from mcp.server.fastmcp import FastMCP

from . import catalog
from .client import ApiError, Client

mcp = FastMCP(
    name="softrr-data",
    instructions=(
        "老王数据（softrr.cn）的公开数据接口，四类真实数据："
        "浙江工程建设招投标（38.8 万条公告 / 11.3 万个项目，每日 9 点更新）、"
        "杭州宁波温州二手房（1.4 万小区 / 29 万套房源）、A 股行情（5579 只标的，1991 年至今）、165 种货币汇率。"
        "不确定参数怎么填就先调 data_overview 看一下数据规模和编码。"
        "所有数据来自公开渠道采集，转述结论时必须保留免责口径，不得作为投资或投标建议。"
    ),
)

_client: Client | None = None


def client() -> Client:
    global _client
    if _client is None:
        _client = Client()
    return _client


# ---------------- 返回结构归一 ----------------
#
# 这套后端的查询接口有三套形状，统一在这里吃掉：
#   jyxxgk：{"status","message","data":{count,results,...}}
#   housing：{"status","count","results":[...]}
#   market ：{"status","count","data":[...]} 或 {"status","items":[...]}


def _payload(body: Any) -> Any:
    if isinstance(body, dict):
        inner = body.get("data")
        if isinstance(inner, (dict, list)):
            return inner
    return body


def _field(body: Any, key: str, default: Any = None) -> Any:
    """先在内层 data 里找，再回落到外层，保证 count / disclaimer 不丢。"""
    inner = _payload(body)
    if isinstance(inner, dict) and key in inner:
        return inner[key]
    if isinstance(body, dict) and key in body:
        return body[key]
    return default


def _rows(body: Any) -> list[dict]:
    inner = _payload(body)
    if isinstance(inner, list):
        return inner
    if isinstance(inner, dict):
        for key in ("items", "results", "list"):
            value = inner.get(key)
            if isinstance(value, list):
                return value
    return []


# ---------------- 通用工具 ----------------


def safe(fn):
    """把异常收敛成模型能读懂的错误对象，而不是让整个调用栈炸掉。"""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ApiError as exc:
            payload: dict[str, Any] = {"ok": False, "error": exc.message}
            if exc.hint:
                payload["hint"] = exc.hint
            return _dump(payload)
        except Exception as exc:  # noqa: BLE001 - 兜底，不能让 agent 只看到 traceback
            return _dump({"ok": False, "error": f"{type(exc).__name__}: {exc}"})

    return wrapper


# 返回体积预算（字符数，序列化后计）。超了就按条目裁，不按字符切。
CHAR_BUDGET = 8000


def _size(obj: Any) -> int:
    """按框架实际产出估算体积。

    MCP 把结构转成 text content 时会带缩进，紧凑格式算出来的长度偏小 15% 以上，
    照那个数裁就会稳定超预算。这里用同样的缩进口径算。
    """
    return len(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def _heaviest_list(obj: Any) -> tuple[list[Any] | None, str]:
    """找出最占空间的列表，优先从它开刀。返回 (列表, 路径)。"""
    best: list[Any] | None = None
    best_path = ""
    best_size = -1
    stack: list[tuple[Any, str]] = [(obj, "")]
    while stack:
        node, path = stack.pop()
        if not isinstance(node, dict):
            continue
        for key, value in node.items():
            child = f"{path}.{key}" if path else key
            if isinstance(value, list):
                if not value:
                    continue
                size = _size(value)
                if size > best_size:
                    best, best_path, best_size = value, child, size
                for i, item in enumerate(value):
                    if isinstance(item, dict):
                        stack.append((item, f"{child}[{i}]"))
            elif isinstance(value, dict):
                stack.append((value, child))
    return best, best_path


def _dump(obj: Any, budget: int = CHAR_BUDGET) -> dict[str, Any]:
    """把结果整理成可返回的结构对象。

    两条硬约束：

    1. 返回结构，不返回 json 字符串。返回 str 时框架会按 {"result": "<str>"} 再包一层，
       同一份 JSON 被序列化两次，token 白烧，调用方还得多解析一层。
    2. 超预算时按"条目"裁，绝不按字符切。按字符切会把 JSON 切成语法不完整的片段，
       调用方直接解析失败；宁可少给几条，并在 truncated_fields 里写明裁了哪个字段多少条。
    """
    if not isinstance(obj, dict):
        obj = {"data": obj}

    trimmed: dict[str, int] = {}

    def fit(target: list[Any], path: str) -> int:
        """二分出"能塞进预算的最长前缀"。

        原来是一刀砍半，50 条 → 25 → 12，往往离预算还差一大截就停了。
        二分能找到真正的上限，同样的 8k 预算能多给一倍数据。
        """
        original = list(target)
        lo, hi, best = 1, len(original), 0
        while lo <= hi:
            mid = (lo + hi) // 2
            target[:] = original[:mid]
            if _size(obj) <= budget:
                best = mid
                lo = mid + 1
            else:
                hi = mid - 1
        target[:] = original[:best] if best else original[:1]
        removed = len(original) - len(target)
        if removed:
            trimmed[path] = trimmed.get(path, 0) + removed
        return len(target)

    while _size(obj) > budget:
        target, path = _heaviest_list(obj)
        if target is None or len(target) <= 1:
            break
        before = len(target)
        after = fit(target, path)
        if after >= before:  # 一点都裁不动，再循环也没意义
            break

    if trimmed:
        obj["truncated"] = True
        obj["truncated_fields"] = trimmed
        obj["truncated_note"] = (
            "结果超出单次返回上限，列表已按条目裁剪；缩小 page_size 或加筛选条件可看全。"
        )
        # 补了说明字段后可能又略微越界，再收一轮
        while _size(obj) > budget:
            target, path = _heaviest_list(obj)
            if target is None or len(target) <= 1:
                break
            before = len(target)
            after = fit(target, path)
            if after >= before:
                break

    return obj


def _brief_notice(row: dict) -> dict:
    return {
        "title": row.get("title"),
        "stage": row.get("stage"),
        "region": row.get("region"),
        "industry": row.get("industry"),
        "publish_date": row.get("publish_date") or row.get("publish_time"),
        "project_code": row.get("project_code"),
        "url": row.get("url"),
    }


# ---------------- 招投标 ----------------


@mcp.tool()
@safe
def bid_search(
    keyword: str | None = None,
    city: str | None = None,
    district: str | None = None,
    stage: str | None = None,
    industry: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    page: int = 1,
    page_size: int = 10,
) -> dict[str, Any]:
    """检索浙江省工程建设招投标公告（38.8 万条，2023-11 至今，每天上午 9 点更新）。

    什么时候用：问"某地最近有哪些招标""某关键词/企业有没有中标记录""某行业发了多少标"。
    想看某个项目的完整流程（立项→招标→开标→中标→合同），用 bid_project 更合适。

    参数：
        keyword:  标题关键词，如"医院""学校""安置房""绿化"。支持项目编号前缀。
        city:     城市名，杭州/宁波/温州/嘉兴/湖州/绍兴/金华/衢州/舟山/台州/丽水，也可直接给 4 位码(3302)。
        district: 区县名，如"鄞州区""慈溪市"，必须是全称。
        stage:    阶段。可给中文分组（立项计划/招标/开评标/中标/合同/异常），
                  也可给具体阶段名（招标公告/中标候选人公示/中标结果公告/合同信息公开等）。
        industry: 行业，如"房屋建筑""市政""水利""公路""园林绿化"。
        date_from / date_to: 发布日期，格式 2026-01-01。
        page / page_size: page_size 上限 50，默认 10。

    返回：total 是命中的总条数，notices 是当前页。
    """
    params: dict[str, Any] = {"page": max(page, 1), "page_size": min(max(page_size, 1), 50)}

    if city:
        region = catalog.resolve_region(city)
        if not region:
            return _dump(
                {
                    "ok": False,
                    "error": f"无法识别的城市：{city}",
                    "hint": "支持：" + "、".join(catalog.CITY_PREFIX) + "，或 4 位行政区划码。",
                }
            )
        params["region"] = region

    if district:
        params["district"] = district
    if keyword:
        params["keyword"] = keyword
    if date_from:
        params["from"] = date_from
    if date_to:
        params["to"] = date_to

    if stage:
        code, group = catalog.resolve_stage(stage)
        if not code and not group:
            return _dump(
                {
                    "ok": False,
                    "error": f"无法识别的阶段：{stage}",
                    "hint": "可填：" + "、".join(sorted(set(catalog.STAGE_GROUP))) + "，或具体阶段名如「中标结果公告」。",
                }
            )
        if code:
            params["stage"] = code
        else:
            params["stage_group"] = group

    if industry:
        meta_body, _ = client().get("/jyxxgk/meta/", ttl=86400)
        meta = _payload(meta_body)
        code = catalog.resolve_industry(meta if isinstance(meta, dict) else {}, industry)
        if not code:
            names = [i.get("name") for i in ((meta or {}).get("industries") or [])][:15]
            return _dump(
                {
                    "ok": False,
                    "error": f"无法识别的行业：{industry}",
                    "hint": "可用：" + "、".join([n for n in names if n]),
                }
            )
        params["industry"] = code

    body, cached = client().get("/jyxxgk/notices/", params, ttl=1800)
    rows = _rows(body)
    payload = _dump(
        {
            "total": _field(body, "count"),
            "page": _field(body, "page"),
            "cached": cached,
            "notices": [_brief_notice(r) for r in rows],
            "disclaimer": _field(body, "disclaimer"),
        }
    )
    # 裁剪发生在 _dump 内部，returned 必须等它跑完再算，否则会报出比实际条数多的数字。
    payload["returned"] = len(payload.get("notices") or [])
    return payload


@mcp.tool()
@safe
def bid_project(
    project_code: str | None = None, keyword: str | None = None
) -> dict[str, Any]:
    """查一个招投标项目的全流程时间线，或按关键词找项目。

    两种用法：
    1. 传 project_code（形如 A3300000090008885001001）：返回该项目从立项、招标、
       开标、中标到合同的所有公告，按时间排序，能看到它走到哪一步了。
    2. 只传 keyword：先返回命中的项目列表（带 project_code），你再拿编号调一次看时间线。

    典型问法："这个项目现在什么进度""XX 工程中标价多少""找一下涉及 XX 的所有项目"。
    """
    if not project_code and not keyword:
        return _dump({"ok": False, "error": "project_code 和 keyword 至少给一个"})

    if project_code:
        body, cached = client().get(f"/jyxxgk/projects/{project_code}/", ttl=3600)
        timeline = _field(body, "timeline") or []
        return _dump(
            {
                "project_code": _field(body, "project_code"),
                "title": _field(body, "title") or _field(body, "latest_title"),
                "region": _field(body, "region"),
                "industry": _field(body, "industry"),
                "current_stage": _field(body, "stage"),
                "first_time": _field(body, "first_time"),
                "latest_time": _field(body, "stage_time"),
                "notice_count": _field(body, "notice_count", len(timeline)),
                "timeline": [
                    {
                        "stage": t.get("stage"),
                        "publish_time": t.get("publish_time"),
                        "title": t.get("title"),
                        "url": t.get("url"),
                    }
                    for t in timeline
                ],
                "cached": cached,
                "disclaimer": _field(body, "disclaimer"),
            }
        )

    body, cached = client().get(
        "/jyxxgk/projects/", {"keyword": keyword, "page_size": 5}, ttl=1800
    )
    rows = _rows(body)
    return _dump(
        {
            "total": _field(body, "count"),
            "matched": [
                {
                    "project_code": r.get("project_code"),
                    "title": r.get("title"),
                    "region": r.get("region"),
                    "current_stage": r.get("stage"),
                    "stage_time": r.get("stage_time"),
                    "notice_count": r.get("notice_count"),
                }
                for r in rows
            ],
            "next": "把 project_code 传给 bid_project 可以看到完整时间线",
            "cached": cached,
        }
    )


@mcp.tool()
@safe
def bid_brand(brand: str, limit: int = 8) -> dict[str, Any]:
    """查某个材料/设备品牌在浙江招投标里出现过多少次、出现在哪些项目和哪些材料上。

    数据来源是招标文件公示附件里的品牌清单（不是全网猜的），所以能回答
    "海康的监控设备在浙江有哪些项目用了""某品牌主要集中在哪些城市和材料类别"。
    这类问题在建材、机电、弱电、安防行业的销售场景里最常问。

    参数：
        brand: 品牌名，如"海康""正泰""公牛""东方雨虹"。
        limit: 返回多少个城市/材料（默认 8，上限 20）。
    """
    limit = min(max(limit, 1), 20)
    body, cached = client().get("/jyxxgk/brands/search/", {"brand": brand}, ttl=3600)
    return _dump(
        {
            "brand": _field(body, "brand") or brand,
            "exact_match": _field(body, "matched_exact"),
            "project_count": _field(body, "project_count"),
            "notice_count": _field(body, "notice_count"),
            "item_count": _field(body, "item_count"),
            "top_cities": (_field(body, "cities") or [])[:limit],
            "top_materials": (_field(body, "materials") or [])[:limit],
            "cached": cached,
            "disclaimer": _field(body, "disclaimer"),
        }
    )


# ---------------- 房产 ----------------


@mcp.tool()
@safe
def housing_price(
    city: str = "宁波",
    district: str | None = None,
    community: str | None = None,
    months: int = 12,
) -> dict[str, Any]:
    """查杭州 / 宁波 / 温州的二手房价格，支持城市均价、区县均价、单个小区走势。

    三种粒度，按你给什么参数自动切换：
    - 只给 city：返回该城市各区县均价/中位数/在售套数（最可靠的对比口径）。
    - 给 city + district：只返回该区县的数字。
    - 给 city + community：模糊匹配小区名，返回小区档案（建成年份、物业费、开发商、在售量）
      和历史均价走势。

    参数：
        city:     杭州 / 宁波 / 温州（也只支持这三个）。
        district: 区县全称，如"鄞州区"。
        community: 小区名关键词，如"绿城""春江花月"。
        months:   小区走势取最近几个月，默认 12。

    注意：小区均价在小样本下会失真（只有两三套在售时），做区域对比请用区县均价。
    """
    city_id = catalog.resolve_city_id(city)
    if not city_id:
        return _dump(
            {"ok": False, "error": f"暂无 {city} 的房产数据", "hint": "当前覆盖：杭州、宁波、温州。"}
        )

    if community:
        found, _ = client().get(
            "/housing/communities/",
            {"city": city_id, "keyword": community, "page_size": 5, "sort": "sell_num_desc"},
            ttl=1800,
        )
        rows = _rows(found)
        if not rows:
            return _dump({"ok": False, "error": f"{city}没有匹配「{community}」的小区"})
        target = rows[0]
        rid = target.get("resblock_id")
        detail_body, d_cached = client().get(f"/housing/communities/{rid}/", ttl=3600)
        trend_body, t_cached = client().get(
            f"/housing/communities/{rid}/trend/", {"granularity": "month"}, ttl=3600
        )
        points = (_field(trend_body, "points") or [])[-max(months, 1):]
        return _dump(
            {
                "matched": [
                    {
                        "name": r.get("name"),
                        "district": r.get("district_name"),
                        "avg_price": r.get("avg_price"),
                    }
                    for r in rows
                ],
                "community": {
                    "name": _field(detail_body, "name"),
                    "alias": _field(detail_body, "alias"),
                    "district": _field(detail_body, "district_name"),
                    "bizcircle": _field(detail_body, "bizcircle_name"),
                    "avg_price_yuan_per_sqm": _field(detail_body, "avg_price"),
                    "house_count": _field(detail_body, "house_count"),
                    "sell_num": _field(detail_body, "sell_num"),
                    "building_year": _field(detail_body, "building_year"),
                    "building_types": _field(detail_body, "building_types"),
                    "property_fee": _field(detail_body, "tenement_fee"),
                    "property_company": _field(detail_body, "property_company"),
                    "developer": _field(detail_body, "developer"),
                    "lat": _field(detail_body, "lat"),
                    "lng": _field(detail_body, "lng"),
                },
                "trend": {
                    "granularity": "month",
                    "change": _field(trend_body, "change"),
                    "points": points,
                },
                "cached": d_cached and t_cached,
                "disclaimer": _field(detail_body, "disclaimer") or _field(trend_body, "disclaimer"),
            }
        )

    stats, cached = client().get("/housing/districts/", {"city": city_id}, ttl=3600)
    rows = _rows(stats)
    all_rows = list(rows)
    if district:
        rows = [
            r
            for r in rows
            if district in (r.get("district_name") or "")
            or (r.get("district_name") or "") in district
        ]
        if not rows:
            names = [r.get("district_name") for r in all_rows]
            return _dump(
                {
                    "ok": False,
                    "error": f"{city}没有「{district}」",
                    "hint": "可用：" + "、".join([n for n in names if n]),
                }
            )
    return _dump(
        {
            "city": city,
            "city_id": city_id,
            "districts": [
                {
                    "district": r.get("district_name"),
                    "avg_price": r.get("avg_price"),
                    "median_price": r.get("median_price"),
                    "community_count": r.get("community_count"),
                    "on_sale": r.get("sell_num"),
                }
                for r in rows
            ],
            "unit": "元/平方米",
            "cached": cached,
            "disclaimer": _field(stats, "disclaimer"),
        }
    )


# ---------------- A 股 ----------------


@mcp.tool()
@safe
def stock_query(query: str, history_days: int = 0) -> dict[str, Any]:
    """查 A 股实时行情，或指定天数的历史日线。

    参数：
        query: 股票代码或名称，多个用英文逗号分隔，如 "600519" 或 "贵州茅台,平安银行"。
               名称会自动解析成代码（取最匹配的一只）。
        history_days: 大于 0 时额外返回最近 N 根日线（前复权），默认 0 只给实时。

    说明：行情来自公开渠道，交易日 15:30 后更新，盘中可能延迟；只覆盖沪深 A 股，
    不含港股、美股、基金和指数。
    """
    raw = (query or "").strip()
    if not raw:
        return _dump({"ok": False, "error": "query 不能为空"})

    wanted = [p.strip() for p in raw.replace("，", ",").split(",") if p.strip()]
    symbols: list[str] = []
    names: dict[str, str] = {}

    for token in wanted:
        if token.isdigit() and len(token) == 6:
            symbols.append(token)
            continue
        search, _ = client().get("/market/stocks/", {"keyword": token}, ttl=86400)
        items = _rows(search)
        if not items:
            return _dump({"ok": False, "error": f"没有找到「{token}」对应的股票"})
        best = items[0]
        symbol = best.get("symbol")
        symbols.append(symbol)
        names[symbol] = best.get("name") or ""

    quotes, cached = client().get(
        "/market/quotes", {"symbols": ",".join(symbols[:20])}, ttl=120
    )
    rows = _rows(quotes)
    if isinstance(rows, dict):
        rows = [rows]

    result: dict[str, Any] = {
        "quotes": [
            {
                "symbol": q.get("symbol"),
                "name": q.get("name") or names.get(q.get("symbol")),
                "price": q.get("price"),
                "change_pct": q.get("change_pct"),
                "prev_close": q.get("prev_close"),
                "open": q.get("open"),
                "high": q.get("high"),
                "low": q.get("low"),
                "volume": q.get("volume"),
                "turnover": q.get("amount"),
                "quote_time": q.get("quote_time"),
            }
            for q in rows
        ],
        "cached": cached,
        "disclaimer": _field(quotes, "disclaimer"),
    }

    if history_days > 0 and rows:
        symbol = rows[0].get("symbol")
        start = (date.today() - timedelta(days=max(history_days, 1) * 2)).isoformat()
        history, h_cached = client().get(
            f"/market/history/{symbol}",
            {"start": start, "adjust": "qfq"},
            ttl=3600,
        )
        bars = _rows(history)
        result["history"] = {
            "symbol": symbol,
            "adjust": _field(history, "adjust"),
            "range_change_pct": _field(history, "range_change_pct"),
            "bars": [
                {
                    "date": b.get("trade_date") or b.get("date"),
                    "open": b.get("open"),
                    "high": b.get("high"),
                    "low": b.get("low"),
                    "close": b.get("close"),
                    "volume": b.get("volume"),
                }
                for b in bars[-max(history_days, 1):]
            ],
            "cached": h_cached,
        }

    return _dump(result)


# ---------------- 汇率 ----------------


@mcp.tool()
@safe
def forex_convert(
    from_currency: str = "USD", to_currency: str = "CNY", amount: float = 1.0
) -> dict[str, Any]:
    """货币换算，用当日中间价。覆盖 160+ 种货币（ISO 三字母代码，如 USD/CNY/EUR/JPY）。

    什么时候用：报价折算、跨境结算估算、看某货币今天对人民币多少。
    参数：
        from_currency: 源货币代码，默认 USD。
        to_currency:   目标货币代码，默认 CNY。
        amount:        金额，默认 1。

    说明：中间价，仅供估算，实际结汇以银行挂牌价为准。
    """
    body, cached = client().get(
        "/forex/convert/",
        {"from": from_currency.upper(), "to": to_currency.upper(), "amount": amount},
        ttl=3600,
    )
    return _dump(
        {
            "from": _field(body, "from"),
            "to": _field(body, "to"),
            "amount": _field(body, "amount"),
            "result": _field(body, "result"),
            "rate": _field(body, "rate"),
            "rate_date": _field(body, "rate_date"),
            "source": _field(body, "source"),
            "cached": cached,
            "disclaimer": _field(body, "disclaimer"),
        }
    )


# ---------------- 数据总览 ----------------


@mcp.tool()
@safe
def data_overview() -> dict[str, Any]:
    """四类数据集的规模与更新状态。第一次用这套工具时先调它，能帮你判断问题能不能回答。

    返回：招投标公告/项目数与覆盖区间、房产小区/房源数与最新快照日期、
    A 股标的与 K 线数量、汇率货币条数与日期。
    """
    bid, _ = client().get("/jyxxgk/summary/", ttl=21600)
    house, _ = client().get("/housing/summary/", ttl=21600)
    stock, _ = client().get("/market/summary/", ttl=21600)
    fx, _ = client().get("/forex/currencies/", ttl=21600)

    totals = _field(bid, "totals") or {}
    return _dump(
        {
            "bidding": {
                "notices": totals.get("notices"),
                "projects": totals.get("projects"),
                "stages": totals.get("stages"),
                "cities": totals.get("cities"),
                "coverage": f"{totals.get('first_time')} ~ {totals.get('last_time')}",
                "updated": "每日约 09:00 增量入库",
            },
            "housing": {
                "cities": [c.get("city_name") for c in (_field(house, "cities") or [])],
                "communities": (_field(house, "totals") or {}).get("communities"),
                "listings": (_field(house, "totals") or {}).get("listings"),
                "latest_snapshot": _field(house, "latest_snapshot_date"),
            },
            "a_share": {
                "symbols": _field(stock, "symbols"),
                "bars": _field(stock, "bars"),
                "trade_range": f"{_field(stock, 'first_trade_date')} ~ {_field(stock, 'last_trade_date')}",
            },
            "forex": {
                "currencies": _field(fx, "count"),
                "note": "160+ 种（er-api 主源），另有 Frankfurter/ECB 历史源",
            },
        }
    )


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()