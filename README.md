<!-- mcp-name: io.github.hackhase/daas-mcp -->

# 老王数据 MCP Server

[![hackhase/daas-mcp MCP server](https://glama.ai/mcp/servers/hackhase/daas-mcp/badges/score.svg)](https://glama.ai/mcp/servers/hackhase/daas-mcp)

## 项目简介

把 [softrr.cn](https://www.softrr.cn) 的四类真实数据接进 Claude Code、Cursor、Cherry Studio 这类支持 MCP 的客户端。装上之后，直接在对话里问"宁波最近有哪些医院项目在招标""鄞州区二手房均价多少""海康的设备在浙江哪些项目用过"，模型自己去查。

不是 demo 数据，后端每天在跑增量采集：

| 数据集 | 规模 | 更新 |
|---|---|---|
| 浙江工程建设招投标 | 38.8 万条公告 / 11.3 万个项目 / 14 个阶段 / 11 个地市 | 每天 09:00 |
| 杭州·宁波·温州二手房 | 1.4 万小区 / 29 万套在售 / 逐日在售快照 | 每日快照 |
| A 股行情 | 5579 只标的 / 398 万根日线 / 1991 年至今 | 交易日收盘后 |
| 汇率 | 165 种货币 | 每日 |

七个工具，全部只读。所有上报接口（`ingest`）都没有暴露，agent 不可能改到你的数据。

| 工具 | 解决的问题 | 背后接口 |
|---|---|---|
| `bid_search` | 按关键词/地区/阶段/行业/时间检索招投标公告 | `/jyxxgk/notices/` |
| `bid_project` | 一个项目从立项到合同的全流程时间线 | `/jyxxgk/projects/` |
| `bid_brand` | 某品牌在浙江招投标的出现次数、城市与材料分布 | `/jyxxgk/brands/search/` |
| `housing_price` | 城市均价 / 区县均价 / 单个小区历史走势 | `/housing/districts/`、`/housing/communities/` |
| `stock_query` | A 股实时行情 + 指定天数日线 | `/market/quotes`、`/market/history/` |
| `forex_convert` | 165 种货币换算 | `/forex/convert/` |
| `data_overview` | 四类数据的规模与更新状态，模型拿不准时先调它 | 各 `/summary/` |

## 部署指南

需要 Python 3.10+。服务是本地 stdio 模式，不需要单独起服务，客户端会自己拉起。

### 一、安装

推荐用 uvx，不用装、不污染环境：

```bash
uvx daas-mcp
```

国内如果用的是阿里云等 PyPI 镜像，新包可能有几小时到一天的同步延迟，这时会报 `No solution found ... not found in the package registry`。指定一个已同步的源即可：

```bash
uvx --default-index https://pypi.tuna.tsinghua.edu.cn/simple daas-mcp
```

或者装进当前环境：

```bash
pip install daas-mcp

# 国内访问 PyPI 官方源很慢，换镜像
pip install daas-mcp -i https://pypi.tuna.tsinghua.edu.cn/simple
```

也可以从源码装：

```bash
git clone https://github.com/hackhase/daas-mcp.git
cd daas-mcp
python -m venv .venv
.venv\Scripts\python -m pip install -e .    # Windows
.venv/bin/python -m pip install -e .        # macOS / Linux
```

### 二、客户端配置

标准 MCP 配置（Claude Code、Cursor、Cherry Studio、Cline 通用）：

```json
{
  "mcpServers": {
    "daas-mcp": {
      "command": "uvx",
      "args": ["daas-mcp"]
    }
  }
}
```

需要绑定 API Key 就在配置里加一段 `env`：

```json
"env": { "SOFTRR_API_KEY": "你的 key" }
```

Claude Code 一行接入：

```bash
claude mcp add daas-mcp -- uvx daas-mcp
```

从源码装的，把 `command` 换成你机器上的解释器路径、`args` 换成 `["-m", "daas_mcp"]` 即可。

### 三、环境变量

| 变量 | 默认 | 作用 |
|---|---|---|
| `SOFTRR_API_BASE` | `https://api.softrr.cn/api/v1` | 后端地址，本地调试可指向 `127.0.0.1:8000` |
| `SOFTRR_API_KEY` | 空 | 不填只能匿名调用，**每个 IP 每天 30 次**。到 [softrr.cn](https://www.softrr.cn/) 注册拿 key 后按次计费、不限次数 |
| `DAAS_MCP_DAILY_LIMIT` | `500` | 本地每日调用上限，防 agent 在一个长任务里把接口刷爆 |
| `DAAS_MCP_HOME` | `%LOCALAPPDATA%\daas-mcp` | 缓存和用量计数落盘位置 |

### 四、自检

```bash
uvx daas-mcp
```

没有输出是正常的——stdio 服务在等客户端发 `initialize`。从源码装的用 `python -m daas_mcp`。

## 使用示例

装好之后直接在对话里问，模型自己去调工具：

> 宁波最近一个月有哪些医院项目在招标？
> → `bid_search(keyword="医院", city="宁波", days=30)`

> 鄞州区二手房现在什么价？跟海曙差多少？
> → `housing_price(city="宁波", district="鄞州区")`

> 海康在浙江哪些项目中标过？
> → `bid_brand(brand="海康")`

> 贵州茅台最近 30 天的走势
> → `stock_query(symbol="600519", days=30)`

> 100 美元换多少人民币
> → `forex_convert(from="USD", to="CNY", amount=100)`

参数不用背：城市名会自动转成行政区划码，阶段名会转成内部码，模型拿不准时先调 `data_overview` 看有哪些数据集。

## 缓存与配额

- 请求结果落在本地 sqlite（`cache.db`），按路径+参数做 key。招投标 30 分钟、小区 1 小时、行情 2 分钟、字典 24 小时。同一个问题重复问不会重复打接口。
- 只有真正发出去的请求才计入当日配额，命中缓存不计。
- 服务端有两层限制：**匿名每个 IP 每天 30 次**（用完返回 429，客户端会提示去注册拿 key），以及每 IP 每分钟 120 次的突发限流。填了 `SOFTRR_API_KEY` 之后改为按次扣余额，不再受 30 次限制。

## 两个已知的数据口径

- **小区均价在小样本下会失真。** 在售只有两三套的小区，均价会被单价极值带偏。做区域对比请用 `housing_price` 返回的区县均价/中位数。
- **招投标的"项目进度"是按公告发布时间推断的**，不是招标人上报的状态。转述时要保留"以主管部门发布为准"的口径。

所有工具返回值都带 `disclaimer` 字段，转述结论时应一并保留：数据来自公开渠道，不构成投资、投标或交易建议。

## 许可

MIT。数据本身版权归原发布机构，本服务只做公开信息的聚合与检索。