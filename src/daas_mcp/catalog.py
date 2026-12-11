"""把人类说法翻译成接口参数。

后端接口本身是"参数严格、名字按数据库字段"的：房产的 `city` 只认 6 位行政区划码，
招投标的 `region` 只认 4 位地市前缀，`stage` 只认 0020010xx 这种内部编码。
agent 不会知道这些，所以翻译这一层必须放在 MCP 里——这也是这个壳真正的价值，
不然直接把 URL 丢给模型，它只会猜错参数然后拿到全量数据。
"""

from __future__ import annotations

import re

# ---- 浙江 11 个地市（4 位前缀） ----
CITY_PREFIX = {
    "杭州": "3301",
    "宁波": "3302",
    "温州": "3303",
    "嘉兴": "3304",
    "湖州": "3305",
    "绍兴": "3306",
    "金华": "3307",
    "衢州": "3308",
    "舟山": "3309",
    "台州": "3310",
    "丽水": "3311",
}

# ---- 房产接口用的 6 位城市码 ----
CITY_ID = {
    "杭州": "330100",
    "宁波": "330200",
    "温州": "330300",
}

# ---- 招投标阶段分组 ----
STAGE_GROUP = {
    "立项计划": "plan",
    "立项": "plan",
    "计划": "plan",
    "plan": "plan",
    "招标": "tender",
    "招标公告": "tender",
    "tender": "tender",
    "开评标": "bid",
    "开标": "bid",
    "评标": "bid",
    "bid": "bid",
    "中标": "award",
    "中标结果": "award",
    "award": "award",
    "合同": "contract",
    "合同备案": "contract",
    "contract": "contract",
    "异常": "abnormal",
    "流标": "abnormal",
    "abnormal": "abnormal",
}

# ---- 14 个阶段编码，用于按具体阶段精确筛 ----
STAGE_CODE = {
    "项目登记信息": "002001008",
    "招标计划": "002001013",
    "招标文件公示": "002001011",
    "招标公告": "002001001",
    "资格预审公告": "002001002",
    "资格预审结果信息": "002001007",
    "澄清修改信息": "002001006",
    "开标结果公示": "002001003",
    "中标候选人公示": "002001004",
    "定量评审结果公示": "002001014",
    "中标结果公告": "002001005",
    "合同信息公开": "002001009",
    "合同履行及变更信息": "002001010",
    "招标异常公告": "002001015",
}


def resolve_region(city: str | None) -> str | None:
    """城市名/全称/4 位码 → 4 位地市前缀。"""
    if not city:
        return None
    text = city.strip()
    if re.fullmatch(r"\d{4}", text):
        return text
    if re.fullmatch(r"\d{6}", text):
        return text[:4]
    for name, prefix in CITY_PREFIX.items():
        if name in text:
            return prefix
    return None


def resolve_city_id(city: str | None) -> str | None:
    if not city:
        return None
    text = city.strip()
    if re.fullmatch(r"\d{6}", text):
        return text
    if re.fullmatch(r"\d{4}", text):
        return text + "00"
    for name, cid in CITY_ID.items():
        if name in text:
            return cid
    return None


def resolve_stage(stage: str | None) -> tuple[str | None, str | None]:
    """返回 (stage_code, stage_group)，接口两个参数分开传。"""
    if not stage:
        return None, None
    text = stage.strip()
    if re.fullmatch(r"0020\d{5}", text):
        return text, None
    if text in STAGE_CODE:
        return STAGE_CODE[text], None
    for name, code in STAGE_CODE.items():
        if name in text:
            return code, None
    group = STAGE_GROUP.get(text) or STAGE_GROUP.get(text.lower())
    if group:
        return None, group
    for name, key in STAGE_GROUP.items():
        if name in text:
            return None, key
    return None, None


def resolve_industry(meta: dict, industry: str | None) -> str | None:
    """行业名 → infoa 编码（A01 房屋建筑 这类），依赖 /meta/ 的字典。"""
    if not industry:
        return None
    text = industry.strip()
    if re.fullmatch(r"[A-Z]\d{2}", text):
        return text
    items = meta.get("industries") or []
    for item in items:
        name = item.get("name") or ""
        code = item.get("code") or ""
        if text == name or text == code:
            return code
    for item in items:
        name = item.get("name") or ""
        if text and (text in name or name in text):
            return item.get("code")
    return None