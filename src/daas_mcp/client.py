"""softrr 数据 API 的薄客户端。

三件事：请求、缓存、配额。

为什么需要缓存：这些工具是给 agent 用的，一个"帮我看看宁波最近有哪些医院项目"
可能触发同一批接口被连着调三五次。没有缓存既浪费自己的限流额度（每 IP 120 次/分钟），
也让回答变慢。缓存落在本地 sqlite，跨会话复用。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import sqlite3
import time
from pathlib import Path
from typing import Any

import httpx

# stdio 传输下 stderr 是给用户看日志的通道，httpx 每个请求打一行太吵，压到 WARNING。
logging.getLogger("httpx").setLevel(logging.WARNING)

DEFAULT_BASE = "https://api.softrr.cn/api/v1"
USER_AGENT = "daas-mcp/0.1.2 (+https://www.softrr.cn)"

# 缓存键里带版本号：将来接口返回结构变了，改这个值就能让旧缓存全部失效，
# 不用让用户手动删 cache.db。
CACHE_VERSION = "2"


class ApiError(RuntimeError):
    """所有对外可见的错误都收敛成这一种，带上给用户看的建议。"""

    def __init__(self, message: str, hint: str = "", status: int | None = None):
        super().__init__(message)
        self.message = message
        self.hint = hint
        self.status = status


def _home() -> Path:
    override = os.getenv("DAAS_MCP_HOME")
    if override:
        return Path(override).expanduser()
    base = os.getenv("LOCALAPPDATA") or os.getenv("XDG_CACHE_HOME")
    root = Path(base) if base else Path.home() / ".cache"
    return root / "daas-mcp"


class Client:
    def __init__(
        self,
        base: str | None = None,
        api_key: str | None = None,
        daily_limit: int | None = None,
    ) -> None:
        self.base = (base or os.getenv("SOFTRR_API_BASE") or DEFAULT_BASE).rstrip("/")
        self.api_key = api_key or os.getenv("SOFTRR_API_KEY") or ""
        self.daily_limit = daily_limit or int(os.getenv("DAAS_MCP_DAILY_LIMIT", "500"))
        self.home = _home()
        self.home.mkdir(parents=True, exist_ok=True)
        self.db_path = self.home / "cache.db"
        self._init_db()

    # ---------------- 存储 ----------------

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=5)
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS cache ("
                " key TEXT PRIMARY KEY, body TEXT NOT NULL, created REAL NOT NULL)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS usage ("
                " day TEXT PRIMARY KEY, calls INTEGER NOT NULL DEFAULT 0)"
            )

    @staticmethod
    def _today() -> str:
        return time.strftime("%Y-%m-%d")

    def _cached(self, key: str, ttl: float) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT body, created FROM cache WHERE key = ?", (key,)
            ).fetchone()
        if not row:
            return None
        body, created = row
        if ttl >= 0 and time.time() - created > ttl:
            return None
        try:
            return json.loads(body)
        except json.JSONDecodeError:
            return None

    def _store(self, key: str, body: dict[str, Any]) -> None:
        payload = json.dumps(body, ensure_ascii=False, default=str)
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO cache (key, body, created) VALUES (?, ?, ?)",
                (key, payload, time.time()),
            )

    def _spend_quota(self) -> None:
        """本地日配额。防止 agent 在一个长任务里把接口刷爆。"""
        day = self._today()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO usage (day, calls) VALUES (?, 1) "
                "ON CONFLICT(day) DO UPDATE SET calls = calls + 1",
                (day,),
            )
            used = conn.execute(
                "SELECT calls FROM usage WHERE day = ?", (day,)
            ).fetchone()[0]
        if used > self.daily_limit:
            raise ApiError(
                f"已达本地每日调用上限（{self.daily_limit} 次）",
                hint="调高环境变量 DAAS_MCP_DAILY_LIMIT 可解除；这是本地保护，不是服务端限制。",
            )

    # ---------------- 请求 ----------------

    def get(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        ttl: float = 3600,
    ) -> tuple[Any, bool]:
        """返回 (原始响应体, 是否命中缓存)。

        刻意不解包：这套接口的返回有三套形状——
        jyxxgk 包在 data 里、housing 是平铺的、market/quotes 的 data 直接是数组。
        统一解包会把 disclaimer 和 count 弄丢，所以解包交给 server 层的 _field/_rows。
        """
        clean = {
            k: v
            for k, v in (params or {}).items()
            if v is not None and v != ""
        }
        url = f"{self.base}{path}"
        key = hashlib.sha1(
            (
                CACHE_VERSION
                + "|"
                + url
                + "?"
                + json.dumps(clean, sort_keys=True, ensure_ascii=False)
            ).encode()
        ).hexdigest()

        hit = self._cached(key, ttl)
        if hit is not None:
            return hit, True

        self._spend_quota()
        body = self._request(url, clean)
        self._store(key, body)
        return body, False

    def _request(self, url: str, params: dict[str, Any]) -> dict[str, Any]:
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        }
        if self.api_key:
            headers["X-API-KEY"] = self.api_key

        last_error: Exception | None = None
        for attempt in range(3):
            try:
                with httpx.Client(
                    timeout=httpx.Timeout(25.0, connect=8.0),
                    headers=headers,
                    follow_redirects=True,
                ) as http:
                    resp = http.get(url, params=params)

                if resp.status_code == 404:
                    raise ApiError(
                        "接口或对象不存在", hint="检查 project_code / resblock_id 是否正确。", status=404
                    )
                if resp.status_code == 429:
                    # 429 有两种完全不同的含义，混在一起会让 agent 永远"等 60 秒"：
                    #   1) 闸门的每日免费额度用完 → 等 60 秒没用，得等到明天或填 key
                    #   2) DRF 的每分钟 120 次限流 → 等一会儿就好
                    # 线上闸门（core/query_guard.py）会在 body 里给 code 和 register_url，
                    # 这里必须解析出来，把"去哪拿 key"直接告诉用户，否则转化链路是断的。
                    err: dict[str, Any] = {}
                    try:
                        parsed = resp.json()
                        if isinstance(parsed, dict):
                            err = parsed
                    except ValueError:
                        err = {}
                    data = err.get("data") if isinstance(err.get("data"), dict) else {}

                    if err.get("code") == "QUOTA_EXCEEDED":
                        limit = data.get("limit", 30)
                        site = data.get("register_url") or "https://www.softrr.cn/"
                        raise ApiError(
                            err.get("message") or f"今日免费额度已用完（{limit} 次/天）",
                            hint=(
                                f"免费额度每天 {limit} 次，明天 0 点（北京时间）自动恢复。"
                                f"需要更多：到 {site} 注册后拿到 API Key，"
                                "设置环境变量 SOFTRR_API_KEY 即可不限次数按次计费。"
                            ),
                            status=429,
                        )

                    raise ApiError(
                        "触发服务端限流（单 IP 每分钟 120 次）",
                        hint="等 60 秒再试；agent 连续追问时建议先缩小条件。",
                        status=429,
                    )
                if resp.status_code >= 500:
                    raise ApiError(
                        f"服务端错误 HTTP {resp.status_code}",
                        hint="稍后重试；持续出现说明 api.softrr.cn 有问题。",
                        status=resp.status_code,
                    )
                if resp.status_code >= 400:
                    raise ApiError(
                        f"请求被拒绝 HTTP {resp.status_code}",
                        hint=resp.text[:200],
                        status=resp.status_code,
                    )

                body = resp.json()
                if isinstance(body, dict) and body.get("status") == "error":
                    raise ApiError(
                        body.get("message") or "接口返回错误",
                        hint=body.get("code", ""),
                        status=resp.status_code,
                    )
                return body

            except ApiError:
                raise
            except (httpx.TransportError, httpx.HTTPError) as exc:
                last_error = exc
                if attempt < 2:
                    time.sleep(0.6 * (2**attempt) + random.random() * 0.3)
                    continue
                raise ApiError(
                    "网络请求失败",
                    hint=f"检查能否访问 {self.base}。原始错误：{type(exc).__name__}",
                ) from exc
            except ValueError as exc:  # json 解析失败
                raise ApiError("接口返回的不是合法 JSON", hint=str(exc)[:200]) from exc

        raise ApiError("网络请求失败", hint=str(last_error)[:200])