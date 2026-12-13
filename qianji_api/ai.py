"""AI 助手：把本地账单库 + 上游用量变成可以对话的财务分析。

设计要点：
- 模型走 OpenAI 兼容协议（默认复用本机 sub.svpai.net 中转站），密钥只存在服务端。
- 工具调用（function calling）直连本地账单库，模型自己决定查什么，不用前端拼参数。
- 每次对话先注入一份「知识库摘要」（月度收支、分类 Top、资产、预算），
  常见问题不必调用工具，冷启动也快；摘要带 TTL，同步/修改后会重建。
- 上游 /v1/usage 用来回答「我最近花了多少」，同时本地另记一份 token 账。
- 流式输出优先：content / reasoning_content 分开推给前端，工具调用过程也可见。
"""

from __future__ import annotations

import calendar
import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator

import requests

logger = logging.getLogger(__name__)

CN_TZ = timezone(timedelta(hours=8))

DEFAULT_BASE_URL = os.environ.get("QIANJI_AI_BASE_URL", "https://sub.svpai.net/v1").rstrip("/")
DEFAULT_MODEL = os.environ.get("QIANJI_AI_MODEL", "deepseek-v4.1-flash")

# 前端下拉里展示的模型；不在列表里的 id 也允许直接传（网关支持就通）
MODEL_CHOICES = [
    {"id": "deepseek-v4.1-flash", "label": "DeepSeek V4.1 Flash", "note": "默认 · 更快更省，工具调用稳"},
    {"id": "deepseek-v4-pro", "label": "DeepSeek V4 Pro", "note": "推理更细，深度分析用"},
    {"id": "glm-5.3", "label": "GLM 5.3", "note": "轻快，短问题响应好"},
    {"id": "gpt-6.2-sol", "label": "GPT-6.2 Sol", "note": "最强推理，适合深度分析"},
    {"id": "claude-sonnet-5-5", "label": "Claude Sonnet 5.5", "note": "文字与建议更细腻"},
    {"id": "qwen3.8-max", "label": "Qwen3.8 Max", "note": "中文财务口径友好"},
]

MAX_TOOL_ROUNDS = 5
TOOL_RESULT_LIMIT = 14000
KNOWLEDGE_TTL = 600

SYSTEM_PROMPT = """你是「钱迹账单台」里的 AI 财务助手，使用者是账单主人本人。

工作方式：
1. 先给结论，再给依据。结论用一句话说清，依据给出具体金额、月份、分类。
2. 任何数字都要有来源：要么来自下面的「知识库摘要」，要么来自工具返回结果。绝不编造。
3. 需要明细时调用工具（query_bills / stats_by_category / stats_trend / budget / insights / upstream_usage 等）。
   一次问多件事时可以连续调用多个工具。
4. 金额单位一律是人民币元（资产里的美元等外币会单独标注）。保留两位小数。
5. 不确定的就直说「数据里没有」，并说明可以怎么查。
6. 建议要具体可执行（例如「外卖从每月 1200 降到 800，先砍工作日午餐」），不要空话。
7. 涉及新增/修改/删除账单：只做分析并给出字段建议，提醒用户在「账单」页操作；不要假装已经写入。
8. 中文回答。可以用短标题、列表、表格，但不要臃肿。涉及对比时给出变化量和百分比。
9. 调工具时日期一律写 YYYY-MM-DD（如 2026-12-01、2026-12-31），不要写 2026-12 这种月份格式。

「花费」有两种口径，别混淆：
- 记账花费：账单里的支出（工具 query_bills / overview 查）。
- AI 订阅花费：中转站 sub.svpai.net 的余额与每日消耗（工具 upstream_usage 查）。
用户问「我最近花了多少钱」默认指记账花费；问「额度/余额/token 花了多少」才指中转站。
"""


def _now() -> datetime:
    return datetime.now(CN_TZ)


def _as_float(v: Any) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _norm_time(value: Any, *, end: bool = False) -> Any:
    """模型常把时间写成 2026-12，这里补成该月首/末日，避免工具直接报错。"""
    if not isinstance(value, str):
        return value
    text = value.strip()
    m = re.fullmatch(r"(\d{4})[-/](\d{1,2})", text)
    if not m:
        return value
    year, month = int(m.group(1)), int(m.group(2))
    if not 1 <= month <= 12:
        return value
    day = calendar.monthrange(year, month)[1] if end else 1
    return f"{year:04d}-{month:02d}-{day:02d}"


def _trim(obj: Any, limit: int = TOOL_RESULT_LIMIT) -> str:
    text = json.dumps(obj, ensure_ascii=False, default=str)
    if len(text) <= limit:
        return text
    return text[:limit] + f'…（已截断，原始长度 {len(text)}）'


TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "overview",
            "description": "总览：本月/本年/累计收支、资产总额、负债、净资产、缓存账单数。问「我总共/这个月花了多少」先调它。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_bills",
            "description": "按条件查账单明细。支持时间范围、关键词、分类名、类型、金额区间、账本、排序。",
            "parameters": {
                "type": "object",
                "properties": {
                    "since": {"type": "string", "description": "开始日期 YYYY-MM-DD；写 YYYY-MM 会自动补成当月 1 日"},
                    "until": {"type": "string", "description": "结束日期 YYYY-MM-DD；写 YYYY-MM 会自动补成当月最后一天"},
                    "keyword": {"type": "string", "description": "备注关键词，如「外卖」「房租」"},
                    "category": {"type": "string", "description": "分类名称，如「餐饮」"},
                    "type": {"type": "string", "enum": ["expense", "income", "transfer", "all"], "description": "账单类型，默认 all"},
                    "min_amount": {"type": "number"},
                    "max_amount": {"type": "number"},
                    "book_id": {"type": "integer", "description": "账本 ID，默认全部"},
                    "limit": {"type": "integer", "description": "返回条数，默认 30，最多 200"},
                    "order": {"type": "string", "enum": ["time_desc", "time_asc", "amount_desc", "amount_asc"]},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "stats_by_category",
            "description": "按分类聚合支出/收入，用于「钱都花哪了」。",
            "parameters": {
                "type": "object",
                "properties": {
                    "since": {"type": "string"},
                    "until": {"type": "string"},
                    "book_id": {"type": "integer"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "stats_trend",
            "description": "最近 N 个月的月度收支趋势。",
            "parameters": {
                "type": "object",
                "properties": {
                    "months": {"type": "integer", "description": "默认 12"},
                    "book_id": {"type": "integer"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "stats_daily",
            "description": "按天聚合，查某段时间每天花了多少。",
            "parameters": {
                "type": "object",
                "properties": {
                    "since": {"type": "string"},
                    "until": {"type": "string"},
                    "book_id": {"type": "integer"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "insights",
            "description": "记账洞察：连续记账天数、本月环比、日均、最大单笔、异常支出。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "budget",
            "description": "预算执行：额度 vs 实际，超支与使用率。",
            "parameters": {
                "type": "object",
                "properties": {
                    "year": {"type": "integer"},
                    "month": {"type": "integer", "description": "1-12"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "balance",
            "description": "资产负债表：各账户余额、资产总额、负债、净资产。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_books",
            "description": "账本列表（名称 + book_id），需要按账本过滤时先查。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "upstream_usage",
            "description": "AI 中转站（sub.svpai.net）的余额、今日消耗、累计消耗、每日用量、各模型花费。用户问额度/token/中转站花费时用。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "knowledge",
            "description": "重新读取完整知识库摘要（月度/分类/资产/预算/大额支出/习惯），问题较大或摘要不够时用。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]


class AiError(RuntimeError):
    pass


class AiService:
    """AI 编排层：工具调度 + 知识库 + 流式对话 + 用量。"""

    def __init__(self, service: Any, *, base_url: str | None = None, api_key: str | None = None,
                 model: str | None = None):
        self.service = service
        self.store = service.store
        self.base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self.api_key = (api_key if api_key is not None else os.environ.get("QIANJI_AI_API_KEY", "")).strip()
        self.default_model = model or DEFAULT_MODEL
        self._usage_cache: tuple[float, dict[str, Any]] | None = None
        self._usage_lock = threading.Lock()
        self._know_cache: tuple[float, dict[str, Any]] | None = None
        self._know_lock = threading.Lock()

    # ---------------- 配置 ----------------

    def config(self) -> dict[str, Any]:
        host = self.base_url.split("://", 1)[-1].split("/", 1)[0]
        last = (self.store.kv_get("ai_last_model") or "").strip()
        return {
            "enabled": bool(self.api_key),
            "base_url": self.base_url,
            "host": host,
            "default_model": self.default_model,
            # 用户上次选过的模型：跨浏览器/设备也跟着走，避免「切完下次又变回去」
            "last_model": last or None,
            "models": MODEL_CHOICES,
            "knowledge_cached_at": (self._know_cache or (0, {}))[0] or None,
        }

    def set_preferred_model(self, model: str) -> str:
        """记住用户选的模型（写进 kv，下次 /ai/config 会带出来）。"""
        name = (model or "").strip()
        if not name or len(name) > 64:
            raise ValueError("model 不能为空且不超过 64 个字符")
        self.store.kv_set("ai_last_model", name)
        return name

    # ---------------- 上游用量 ----------------

    def upstream_usage(self, *, refresh: bool = False) -> dict[str, Any]:
        """中转站用量。带 60 秒缓存，接口挂了也要让页面能开。"""
        if not self.api_key:
            return {"ok": False, "error": "未配置 AI 密钥（QIANJI_AI_API_KEY）"}
        with self._usage_lock:
            if self._usage_cache and not refresh and time.time() - self._usage_cache[0] < 60:
                return self._usage_cache[1]
        url = f"{self.base_url}/usage"
        try:
            r = requests.get(url, headers={"Authorization": f"Bearer {self.api_key}"}, timeout=15)
            if r.status_code != 200:
                raise AiError(f"上游用量接口 {r.status_code}: {r.text[:200]}")
            raw = r.json()
        except (requests.RequestException, ValueError) as exc:
            logger.warning("读取上游用量失败: %s", exc)
            with self._usage_lock:
                if self._usage_cache:
                    return {**self._usage_cache[1], "stale": True}
            return {"ok": False, "error": f"读取上游用量失败: {exc}"}

        daily = raw.get("daily_usage") or []
        models = sorted(raw.get("model_stats") or [], key=lambda m: _as_float(m.get("cost")), reverse=True)
        data = {
            "ok": True,
            "balance": raw.get("balance"),
            "remaining": raw.get("remaining"),
            "unit": raw.get("unit") or "USD",
            "plan": raw.get("planName"),
            "valid": raw.get("isValid"),
            "mode": raw.get("mode"),
            "today": (raw.get("usage") or {}).get("today") or {},
            "total": (raw.get("usage") or {}).get("total") or {},
            "daily": daily[-30:],
            "models": [
                {
                    "model": m.get("model"),
                    "requests": m.get("requests"),
                    "tokens": m.get("total_tokens"),
                    "cost": round(_as_float(m.get("actual_cost") or m.get("cost")), 4),
                }
                for m in models[:8]
            ],
            "local": self.store.ai_usage_summary(),
            "fetched_at": _now().isoformat(timespec="seconds"),
        }
        with self._usage_lock:
            self._usage_cache = (time.time(), data)
        return data

    # ---------------- 知识库 ----------------

    def knowledge(self, *, refresh: bool = False) -> dict[str, Any]:
        """把账单聚合成一份「模型能直接吃」的快照。

        TTL 10 分钟；账单同步 / 修改后由调用方 invalidate_knowledge() 主动失效。
        """
        with self._know_lock:
            if self._know_cache and not refresh and time.time() - self._know_cache[0] < KNOWLEDGE_TTL:
                return self._know_cache[1]
            try:
                data = self._build_knowledge()
            except Exception as exc:  # noqa: BLE001 - 知识库失败不能拖垮对话
                logger.warning("构建知识库失败: %s", exc)
                data = {"available": False, "error": str(exc)[:200]}
            self._know_cache = (time.time(), data)
            return data

    def invalidate_knowledge(self) -> None:
        with self._know_lock:
            self._know_cache = None

    def _build_knowledge(self) -> dict[str, Any]:
        svc = self.service
        rows = self.store.lean_rows()
        meta = svc.meta() if svc.store.count_bills() else {}
        cat_names = {int(k): v for k, v in (meta.get("category_names") or {}).items()
                     if str(k).lstrip("-").isdigit()}
        asset_names = {int(k): v for k, v in (meta.get("asset_names") or {}).items()
                       if str(k).lstrip("-").isdigit()}
        books = meta.get("books") or []

        times = [int(b.get("time") or 0) for b in rows if int(b.get("time") or 0) > 0]
        first = min(times) if times else None
        last = max(times) if times else None

        months: dict[str, dict[str, Any]] = {}
        cate_exp: dict[int, float] = {}
        cate_cnt: dict[int, int] = {}
        for b in rows:
            ts = int(b.get("time") or 0)
            if ts <= 0:
                continue
            key = datetime.fromtimestamp(ts, CN_TZ).strftime("%Y-%m")
            m = months.setdefault(key, {"month": key, "expense": 0.0, "income": 0.0, "count": 0})
            money = _as_float(b.get("money"))
            btype = int(b.get("type") or 0)
            m["count"] += 1
            if btype == 0:
                m["expense"] += money
                cid = int(b.get("cateid") or 0)
                cate_exp[cid] = cate_exp.get(cid, 0.0) + money
                cate_cnt[cid] = cate_cnt.get(cid, 0) + 1
            elif btype == 1:
                m["income"] += money

        month_list = []
        for key in sorted(months)[-14:]:
            m = months[key]
            month_list.append({
                "month": m["month"],
                "expense": round(m["expense"], 2),
                "income": round(m["income"], 2),
                "net": round(m["income"] - m["expense"], 2),
                "count": m["count"],
            })

        top_cats = sorted(cate_exp.items(), key=lambda kv: kv[1], reverse=True)[:20]
        categories = [
            {
                "category": cat_names.get(cid, f"#{cid}"),
                "expense": round(amount, 2),
                "count": cate_cnt.get(cid, 0),
            }
            for cid, amount in top_cats
        ]

        big = sorted(
            [b for b in rows if int(b.get("type") or 0) == 0],
            key=lambda b: _as_float(b.get("money")),
            reverse=True,
        )[:10]
        top_expenses = [
            {
                "date": datetime.fromtimestamp(int(b.get("time") or 0), CN_TZ).strftime("%Y-%m-%d")
                if int(b.get("time") or 0) > 0 else "",
                "money": round(_as_float(b.get("money")), 2),
                "category": cat_names.get(int(b.get("cateid") or 0), ""),
                "asset": asset_names.get(int(b.get("assetid") or 0), ""),
            }
            for b in big
        ]

        balance: dict[str, Any] = {}
        try:
            balance = svc.balance()
        except Exception:  # noqa: BLE001
            balance = {}

        budget: dict[str, Any] = {}
        try:
            budget = svc.budgets()
        except Exception:  # noqa: BLE001
            budget = {}

        total_expense = sum(_as_float(c) for c in cate_exp.values())
        data = {
            "available": bool(rows),
            "generated_at": _now().isoformat(timespec="seconds"),
            "bill_count": len(rows),
            "range": {
                "first": datetime.fromtimestamp(first, CN_TZ).strftime("%Y-%m-%d") if first else None,
                "last": datetime.fromtimestamp(last, CN_TZ).strftime("%Y-%m-%d") if last else None,
            },
            "books": [{"book_id": b.get("bookid"), "name": b.get("name")} for b in books],
            "months": month_list,
            "top_categories": categories,
            "top_expenses": top_expenses,
            "assets": {
                "total": balance.get("assets_total"),
                "debt": balance.get("debt_total"),
                "net_worth": balance.get("net_worth"),
                "funds": [
                    {"name": a.get("name"), "money": a.get("money")}
                    for a in (balance.get("funds") or [])[:12]
                ],
            },
            "budget": {
                "month": budget.get("month") or budget.get("typeinfo"),
                "items": [
                    {
                        "name": i.get("name") or i.get("category"),
                        "budget": i.get("money") or i.get("budget"),
                        "used": i.get("used") or i.get("spent"),
                    }
                    for i in (budget.get("items") or [])[:20]
                ],
            },
            "all_time_expense": round(total_expense, 2),
            "avg_month_expense": round(
                total_expense / max(1, len(month_list)), 2
            ) if month_list else 0,
        }
        return data

    def knowledge_brief(self, limit_chars: int = 4500) -> str:
        k = self.knowledge()
        if not k.get("available"):
            return "（本地还没有账单缓存，先让用户在页面点一次同步，或调用 overview 工具查看。）"
        brief = {
            "账单数": k.get("bill_count"),
            "覆盖": k.get("range"),
            "最近月份": k.get("months", [])[-6:],
            "分类Top": k.get("top_categories", [])[:10],
            "资产": {kk: k.get("assets", {}).get(kk) for kk in ("total", "debt", "net_worth")},
            "大额支出": k.get("top_expenses", [])[:5],
            "累计支出": k.get("all_time_expense"),
            "月均支出": k.get("avg_month_expense"),
        }
        text = json.dumps(brief, ensure_ascii=False, default=str)
        return text if len(text) <= limit_chars else text[:limit_chars] + "…"

    # ---------------- 工具调度 ----------------

    def _resolve_category_id(self, name: str, book_id: int | None) -> int | None:
        try:
            return self.service.resolve_category(name, book_id=book_id if book_id is not None else -1)
        except Exception:  # noqa: BLE001
            return None

    def _category_ids(self, name: str, book_id: int | None) -> list[int]:
        """同名分类在多个账本里 ID 不同；不指定账本时要全部命中。"""
        target = name.strip()
        try:
            meta = self.service.meta()
            cats = meta.get("categories") or []
        except Exception:  # noqa: BLE001
            cats = []
        ids: list[int] = []
        for c in cats:
            if str(c.get("name") or "").strip() != target:
                continue
            if book_id is not None and str(c.get("bookid")) != str(book_id):
                continue
            try:
                ids.append(int(c.get("id")))
            except (TypeError, ValueError):
                continue
        return ids

    def run_tool(self, name: str, args: dict[str, Any]) -> Any:
        svc = self.service
        args = args or {}
        try:
            if name == "overview":
                return svc.stats_overview()
            if name == "query_bills":
                filters: dict[str, Any] = {
                    "q": args.get("keyword") or None,
                    "since": _norm_time(args.get("since")) or None,
                    "until": _norm_time(args.get("until"), end=True) or None,
                    "book_id": args.get("book_id") or None,
                    "min_amount": args.get("min_amount"),
                    "max_amount": args.get("max_amount"),
                    "limit": min(int(args.get("limit") or 30), 200),
                    "order": args.get("order") or "time_desc",
                }
                t = (args.get("type") or "all").lower()
                if t in ("expense", "支出"):
                    filters["bill_type"] = 0
                elif t in ("income", "收入"):
                    filters["bill_type"] = 1
                elif t in ("transfer", "转账"):
                    filters["bill_type"] = 2
                cname = args.get("category")
                cat_ids: list[int] = []
                if cname:
                    cat_ids = self._category_ids(str(cname), filters.get("book_id"))
                    if not cat_ids:
                        cid = self._resolve_category_id(str(cname), filters.get("book_id"))
                        if cid is None:
                            return {"error": f"没有找到分类「{cname}」，可以先用 stats_by_category 看有哪些分类"}
                        cat_ids = [cid]
                if len(cat_ids) == 1:
                    filters["cateid"] = cat_ids[0]
                clean = {k: v for k, v in filters.items() if v is not None}
                if len(cat_ids) > 1:
                    # 同名分类跨账本：逐个查再合并，保证不因账本 ID 不同漏数据
                    merged: list[dict[str, Any]] = []
                    total = 0
                    for cid in cat_ids:
                        r = svc.list_bills(**{**clean, "cateid": cid, "limit": clean.get("limit", 30), "offset": 0})
                        merged.extend(r.get("items") or [])
                        total += int(r.get("total") or 0)
                    merged.sort(key=lambda b: int(b.get("time") or 0), reverse=(clean.get("order", "time_desc") != "time_asc"))
                    result = {"items": merged[: clean.get("limit", 30)], "total": total}
                else:
                    result = svc.list_bills(**clean)
                meta = svc.meta()
                cat_names = meta.get("category_names") or {}
                asset_names = meta.get("asset_names") or {}
                items = []
                for b in result["items"]:
                    ts = int(b.get("time") or 0)
                    items.append({
                        "id": b.get("id"),
                        "date": datetime.fromtimestamp(ts, CN_TZ).strftime("%Y-%m-%d %H:%M") if ts else "",
                        "type": {0: "支出", 1: "收入", 2: "转账"}.get(int(b.get("type") or 0), "其他"),
                        "money": round(_as_float(b.get("money")), 2),
                        "category": cat_names.get(str(b.get("cateid")), ""),
                        "asset": asset_names.get(str(b.get("assetid")), ""),
                        "remark": (b.get("remark") or "")[:80],
                        "tags": ((b.get("extra") or {}).get("tags") if isinstance(b.get("extra"), dict) else None),
                    })
                return {"total": result["total"], "count": len(items), "items": items}
            if name == "stats_by_category":
                return svc.stats_by_category(
                    _norm_time(args.get("since")), _norm_time(args.get("until"), end=True), args.get("book_id")
                )
            if name == "stats_trend":
                return svc.stats_trend(months=int(args.get("months") or 12), book_id=args.get("book_id"))
            if name == "stats_daily":
                return svc.stats_daily(
                    _norm_time(args.get("since")), _norm_time(args.get("until"), end=True), args.get("book_id")
                )
            if name == "insights":
                return svc.stats_insights()
            if name == "budget":
                return svc.budgets(year=args.get("year"), month=args.get("month"))
            if name == "balance":
                return svc.balance()
            if name == "list_books":
                return svc.books()
            if name == "upstream_usage":
                return self.upstream_usage()
            if name == "knowledge":
                return self.knowledge(refresh=True)
            return {"error": f"未知工具 {name}"}
        except Exception as exc:  # noqa: BLE001 - 工具错误回给模型自己修正
            logger.warning("工具 %s 失败: %s", name, exc)
            return {"error": str(exc)[:300]}

    # ---------------- 对话 ----------------

    def _payload(self, model: str, messages: list[dict[str, Any]], *, stream: bool) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": model or self.default_model,
            "messages": messages,
            "tools": TOOLS,
            "tool_choice": "auto",
            "temperature": 0.3,
            "stream": stream,
        }
        if stream:
            body["stream_options"] = {"include_usage": True}
        return body

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        }

    def _post(self, model: str, messages: list[dict[str, Any]], *, stream: bool):
        if not self.api_key:
            raise AiError("未配置 QIANJI_AI_API_KEY，先在环境变量里填中转站密钥")
        url = f"{self.base_url}/chat/completions"
        payload = self._payload(model, messages, stream=stream)
        return requests.post(url, json=payload, headers=self._headers(), stream=stream, timeout=(10, 240))

    def _stream_once(self, model: str, messages: list[dict[str, Any]]) -> Iterator[dict[str, Any]]:
        """跑一轮上游流式请求，边解析边 yield 事件，最后 yield 一个 `result` 事件。"""
        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        calls: dict[int, dict[str, Any]] = {}
        usage: dict[str, Any] = {}
        finish_reason = None

        with self._post(model, messages, stream=True) as resp:
            if resp.status_code != 200:
                text = resp.text[:500]
                raise AiError(f"上游 {resp.status_code}: {text}")
            for raw_line in resp.iter_lines(decode_unicode=False):
                if not raw_line:
                    continue
                # 上游没声明 charset，requests 默认按 ISO-8859-1 解码会变乱码；按 UTF-8 自己解
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                chunk = line[5:].strip()
                if chunk == "[DONE]":
                    break
                try:
                    data = json.loads(chunk)
                except json.JSONDecodeError:
                    continue
                if data.get("usage"):
                    usage = data["usage"]
                for choice in data.get("choices") or []:
                    delta = choice.get("delta") or {}
                    if delta.get("reasoning_content"):
                        piece = delta["reasoning_content"]
                        reasoning_parts.append(piece)
                        yield {"type": "reasoning", "text": piece}
                    if delta.get("content"):
                        piece = delta["content"]
                        content_parts.append(piece)
                        yield {"type": "delta", "text": piece}
                    for tc in delta.get("tool_calls") or []:
                        idx = int(tc.get("index") or 0)
                        slot = calls.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                        if tc.get("id"):
                            slot["id"] = tc["id"]
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            slot["name"] = fn["name"]
                        if fn.get("arguments"):
                            slot["arguments"] += fn["arguments"]
                    if choice.get("finish_reason"):
                        finish_reason = choice["finish_reason"]

        tool_calls = []
        for idx in sorted(calls):
            slot = calls[idx]
            if not slot.get("name"):
                continue
            try:
                parsed = json.loads(slot["arguments"] or "{}")
            except json.JSONDecodeError:
                parsed = {}
            tool_calls.append({
                "id": slot["id"] or f"call_{idx}",
                "type": "function",
                "function": {"name": slot["name"], "arguments": slot["arguments"] or "{}"},
                "_parsed": parsed,
            })

        yield {
            "type": "result",
            "content": "".join(content_parts),
            "reasoning": "".join(reasoning_parts),
            "tool_calls": tool_calls,
            "usage": usage,
            "finish_reason": finish_reason,
        }

    def chat_stream(self, messages: list[dict[str, Any]], *, model: str | None = None,
                    conversation_id: str | None = None) -> Iterator[dict[str, Any]]:
        """完整对话循环：模型 → 工具 → 模型 …… 直到不再要工具。"""
        model = (model or self.default_model).strip() or self.default_model
        now = _now()
        system = (
            SYSTEM_PROMPT
            + f"\n当前时间：{now.strftime('%Y-%m-%d %H:%M')}（周{'一二三四五六日'[now.weekday()]}）\n"
            + f"当前会话使用的模型：{model}（用户问「你用什么模型/默认模型」时照此回答）\n"
            + f"知识库摘要（自动注入，可直接引用）：\n{self.knowledge_brief()}\n"
        )
        history: list[dict[str, Any]] = [{"role": "system", "content": system}, *messages]
        total_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        final_text: list[str] = []
        started = time.time()

        yield {"type": "start", "model": model, "conversation_id": conversation_id}

        for round_no in range(MAX_TOOL_ROUNDS):
            result = None
            try:
                for event in self._stream_once(model, history):
                    if event.get("type") == "result":
                        result = event
                    else:
                        yield event
            except requests.RequestException as exc:
                yield {"type": "error", "message": f"网络错误：{exc}"}
                return
            except AiError as exc:
                yield {"type": "error", "message": str(exc)}
                return
            if result is None:
                yield {"type": "error", "message": "上游没有返回内容"}
                return

            usage = result.get("usage") or {}
            for key in total_usage:
                total_usage[key] += int(usage.get(key) or 0)

            if result.get("content"):
                final_text.append(result["content"])

            calls = result.get("tool_calls") or []
            if not calls or round_no >= MAX_TOOL_ROUNDS - 1:
                break

            assistant_msg: dict[str, Any] = {
                "role": "assistant",
                "content": result.get("content") or "",
                "tool_calls": [
                    {"id": c["id"], "type": "function", "function": c["function"]} for c in calls
                ],
            }
            history.append(assistant_msg)

            for call in calls:
                name = call["function"]["name"]
                args = call.get("_parsed") or {}
                yield {"type": "tool_call", "id": call["id"], "name": name, "arguments": args}
                output = self.run_tool(name, args)
                summary = self._tool_summary(name, output)
                yield {"type": "tool_result", "id": call["id"], "name": name,
                       "summary": summary, "preview": _trim(output, 1200)}
                history.append({
                    "role": "tool",
                    "tool_call_id": call["id"],
                    "content": _trim(output),
                })

        elapsed = round(time.time() - started, 2)
        text = "".join(final_text).strip()
        try:
            self.store.ai_log_usage(model, total_usage, elapsed, conversation_id)
        except Exception:  # noqa: BLE001
            logger.debug("记录 AI 用量失败", exc_info=True)

        yield {"type": "usage", "usage": total_usage, "elapsed": elapsed, "model": model}
        yield {"type": "done", "text": text}

    @staticmethod
    def _tool_summary(name: str, output: Any) -> str:
        if not isinstance(output, dict):
            return str(output)[:120]
        if "error" in output:
            return f"失败：{output['error']}"
        if name == "query_bills":
            return f"命中 {output.get('total', 0)} 条，返回 {output.get('count', 0)} 条"
        if name == "stats_by_category":
            return f"{len(output.get('items') or [])} 个分类，合计 {output.get('total')}"
        if name == "stats_trend":
            return f"{len(output.get('items') or [])} 个月趋势"
        if name == "stats_daily":
            return f"{len(output.get('items') or [])} 天"
        if name == "upstream_usage":
            return f"余额 {output.get('balance')} {output.get('unit') or ''}"
        if name == "budget":
            return f"{len(output.get('items') or [])} 条预算"
        if name == "balance":
            return f"净资产 {output.get('net_worth')}"
        if name == "knowledge":
            return f"{output.get('bill_count', 0)} 条账单的知识库"
        if name == "overview":
            return f"本月支出 {(output.get('this_month') or {}).get('expense')}"
        return "完成"
