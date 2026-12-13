"""服务层：把 client + store 组装成「永远拿到最新账单」的入口。

职责：
- 首次用账号密码登录，并把 devid / utoken / pwd_hash 持久化。
- 每次取数前保证会话有效：ttl 内直接用缓存，过期先增量同步。
- token 失效(ec=8888) 自动 refresh，再失败就用 pwd_hash 重新登录。
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .analytics import (
    TYPE_LABELS_CN,
    daily_series,
    group_by_asset,
    group_by_category,
    group_by_tag,
    monthly_series,
    summarize,
    weekday_profile,
)
from . import images
from .balance import summarize_assets
from .budget import month_bounds as budget_month_bounds
from .budget import parse_typeinfo as budget_parse_typeinfo
from .budget import summarize as budget_summarize
from .client import AuthError, QianjiClient, QianjiError
from .sign import hash_password
from .store import Store
from .sync import ensure_fresh, sync_bills

try:  # requests 是必装依赖；这里只为了网络异常降级，不引入新依赖
    from requests import RequestException
except Exception:  # pragma: no cover - 理论上不会发生
    class RequestException(Exception):  # type: ignore[no-redef]
        pass

logger = logging.getLogger(__name__)

CN_TZ = timezone(timedelta(hours=8))

# 元数据缓存结构版本：加字段时递增，旧缓存自动失效
META_SCHEMA = 3

BILL_TYPE_NAMES = {
    0: "expense",
    1: "income",
    2: "transfer",
    3: "not_counted",
    4: "loan_collection",
    6: "debt_principal",
    7: "loan_principal",
    9: "debt_repayment",
    10: "debt_interest",
    11: "loan_interest",
}


class QianjiService:
    def __init__(
        self,
        db_path: str = "qianji.db",
        *,
        email: str | None = None,
        password: str | None = None,
        cache_ttl: int = 300,
        base_url: str | None = None,
        backup_dir: str | None = None,
    ):
        self.store = Store(db_path)
        self.email = email
        self.password = password
        self.cache_ttl = cache_ttl
        self.base_url = base_url
        self.backup_dir = backup_dir or str(Path(db_path).parent / "backups")
        self.image_cache = images.ImageCache(Path(db_path).parent / "image_cache")
        self._client: QianjiClient | None = None
        # 服务是多线程的：同步/元数据都要串行化，避免重复拉取与写冲突
        self._meta_lock = threading.Lock()
        self._sync_lock = threading.Lock()
        # 新增账单时生成 19 位 ID 用
        self._id_lock = threading.Lock()
        self._last_id_ms = 0
        self._id_seq = 0

    # ---------- 客户端与凭据 ----------

    @property
    def client(self) -> QianjiClient:
        cred = self.store.get_credential()
        devid = (cred or {}).get("devid") or str(uuid.uuid4())
        devname = (cred or {}).get("devname") or "qianji-api"
        if self._client is None or self._client.devid != devid or self._client.devname != devname:
            kwargs: dict[str, Any] = {"devid": devid, "devname": devname}
            if self.base_url:
                kwargs["base_url"] = self.base_url
            self._client = QianjiClient(**kwargs)
        return self._client

    def login(self, email: str | None = None, password: str | None = None) -> dict[str, Any]:
        cred = self.store.get_credential() or {}
        # 凭据来源优先级：显式入参 > 环境变量/构造参数 > 库里已存
        email = email or self.email or cred.get("email")
        password = password or self.password
        if not email:
            raise ValueError("缺少钱迹登录邮箱")
        if password:
            pwd_hash = hash_password(password)
        elif cred.get("pwd_hash") and cred.get("email") == email:
            pwd_hash = cred["pwd_hash"]
        else:
            raise ValueError("缺少钱迹登录密码")

        data = self.client.login(email, pwd_hash)
        token = data.get("token")
        user = data.get("user") or {}
        if not token or not user.get("id"):
            raise QianjiError(-1, f"登录响应缺少 token/user: {data}")

        self.store.save_credential(
            email=email,
            pwd_hash=pwd_hash,
            uid=str(user["id"]),
            user_name=str(user.get("name") or ""),
            utoken=token,
            books=data.get("books") or [],
            login_at=time.time(),
        )
        logger.info("钱迹登录成功: %s (uid=%s)", email, user.get("id"))
        # 登录成功即解除「主动登出」标记
        self.store.kv_set("logged_out", "")
        return {"uid": str(user["id"]), "user_name": user.get("name"), "books": data.get("books") or []}

    def logout(self, *, full: bool = True) -> dict[str, Any]:
        """登出。

        full=True 会清空 email / pwd_hash / utoken / uid，并清掉本地账单与
        元数据缓存，服务回到「全新未登录」状态；否则换账号登录会先读到
        上一个账号的缓存。devid 保留以便复用设备标识。
        """
        cred = self.store.get_credential() or {}
        purged: dict[str, int] = {}
        if full:
            purged = self.store.purge_account_data()
            self.store.save_credential(
                email="",
                pwd_hash="",
                utoken="",
                uid="",
                user_name="",
                books=[],
                devname=cred.get("devname") or "qianji-api",
            )
            # 标记「用户主动登出」：即使部署时配了 QIANJI_EMAIL/PASSWORD 环境变量，
            # 也不要偷偷自动登回去，否则用户点了登出却马上又变回已登录。
            self.store.kv_set("logged_out", "1")
        else:
            self.store.save_credential(utoken="")
        logger.info("已登出（full=%s）", full)
        return {"logged_in": False, "cleared": "all" if full else "token_only", "purged": purged}

    def is_logged_out(self) -> bool:
        return self.store.kv_get("logged_out") == "1"

    # ---------- 会话 ----------

    def _credential_or_login(self) -> dict[str, Any]:
        cred = self.store.get_credential()
        if cred and cred.get("utoken") and cred.get("uid"):
            return cred
        if self.is_logged_out():
            # 主动登出后不再用环境变量偷偷登回去，等用户在网页上登录
            raise ValueError("尚未登录，请先登录钱迹账号")
        self.login()
        cred = self.store.get_credential()
        if not cred or not cred.get("utoken"):
            raise AuthError(-1, "登录后仍未取得 token")
        return cred

    def _recover(self) -> dict[str, Any]:
        cred = self.store.get_credential() or {}
        if cred.get("utoken") and cred.get("uid"):
            new_token = self.client.refresh_token(utoken=cred["utoken"], uid=cred["uid"])
            if new_token:
                self.store.set_token(new_token)
                logger.info("token 已刷新")
                return self.store.get_credential() or {}
        self.login()
        return self.store.get_credential() or {}

    def call(self, ctrl: str, act: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """带自动续期的通用上游调用。"""
        cred = self._credential_or_login()
        try:
            return self.client.request_raw(ctrl, act, params, utoken=cred["utoken"], uid=cred["uid"])
        except AuthError:
            cred = self._recover()
            return self.client.request_raw(ctrl, act, params, utoken=cred["utoken"], uid=cred["uid"])

    def sync(self, full: bool = False) -> dict[str, Any]:
        cred = self._credential_or_login()
        try:
            return sync_bills(self.client, self.store, utoken=cred["utoken"], uid=cred["uid"], full=full)
        except AuthError:
            cred = self._recover()
            return sync_bills(self.client, self.store, utoken=cred["utoken"], uid=cred["uid"], full=full)

    def has_online_credential(self) -> bool:
        """有可用在线凭据（现存 token，或能凭 pwd_hash / 环境变量密码登录）。"""
        if self.is_logged_out():
            # 用户主动登出过：即使环境变量里配了密码，也要等他自己在网页上登录
            return False
        cred = self.store.get_credential() or {}
        if cred.get("utoken") and cred.get("uid"):
            return True
        if cred.get("pwd_hash") and cred.get("email"):
            return True
        return bool(self.email and self.password)

    def refresh_if_stale(self, force: bool = False) -> dict[str, Any] | None:
        # 离线模式：没有任何在线凭据时，只用本地缓存（比如从客户端库导入的历史数据）
        if not self.has_online_credential():
            return None
        with self._sync_lock:
            cred = self._credential_or_login()
            try:
                return ensure_fresh(
                    self.client,
                    self.store,
                    utoken=cred["utoken"],
                    uid=cred["uid"],
                    ttl=self.cache_ttl,
                    force=force,
                )
            except AuthError:
                cred = self._recover()
                return ensure_fresh(
                    self.client,
                    self.store,
                    utoken=cred["utoken"],
                    uid=cred["uid"],
                    ttl=self.cache_ttl,
                    force=True,
                )
            except (QianjiError, RequestException) as exc:
                # 网络抖动 / 上游 5xx 不该让整个页面 500：退回本地缓存，页面照常能看
                logger.warning("增量同步失败，改用本地缓存：%s", exc)
                return None

    # ---------- 查询 ----------

    def _sync_then_query(self, refresh: bool, **query: Any) -> list[dict[str, Any]]:
        self.refresh_if_stale(force=refresh)
        return self.store.query_bills(**query)

    def bills(
        self,
        *,
        since: str | None = None,
        until: str | None = None,
        book_id: int | None = None,
        limit: int = 50,
        offset: int = 0,
        refresh: bool = False,
        order: str = "desc",
    ) -> list[dict[str, Any]]:
        return self._sync_then_query(
            refresh,
            since=_parse_ts(since),
            until=_parse_ts(until),
            book_id=book_id,
            limit=limit,
            offset=offset,
            order=order,
        )

    def latest(self, limit: int = 20, refresh: bool = False) -> list[dict[str, Any]]:
        return self._sync_then_query(refresh, limit=limit)

    def summary(self, month: str | None = None, refresh: bool = False) -> dict[str, Any]:
        if month:
            start = datetime.strptime(month, "%Y-%m").replace(tzinfo=CN_TZ)
            end = (start.replace(day=1) + timedelta(days=32)).replace(day=1) - timedelta(seconds=1)
            since, until = int(start.timestamp()), int(end.timestamp())
        else:
            now = datetime.now(CN_TZ)
            start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            since, until = int(start.timestamp()), int(now.timestamp())

        rows = self._sync_then_query(refresh, since=since, until=until, limit=100000)
        expense = income = 0.0
        by_type: dict[str, float] = {}
        for b in rows:
            money = _as_float(b.get("money"))
            tcode = _as_int(b.get("type"))
            name = BILL_TYPE_NAMES.get(tcode, f"type_{tcode}")
            by_type[name] = by_type.get(name, 0.0) + money
            if tcode == 0:
                expense += money
            elif tcode == 1:
                income += money
        return {
            "month": month or start.strftime("%Y-%m"),
            "since": since,
            "until": until,
            "count": len(rows),
            "expense": round(expense, 2),
            "income": round(income, 2),
            "net": round(income - expense, 2),
            "by_type": {k: round(v, 2) for k, v in by_type.items()},
        }

    def bill(self, bill_id: str) -> dict[str, Any] | None:
        for b in self.store.query_bills(limit=1, offset=0):
            if str(b.get("id")) == str(bill_id):
                return b
        rows = self.store.conn.execute("SELECT raw FROM bill WHERE id = ?", (str(bill_id),)).fetchone()
        import json

        return json.loads(rows["raw"]) if rows else None

    def options(self, book_id: int | None = None) -> dict[str, Any]:
        """新增账单时可选的分类与资产，按账本组织好。

        给 AI 用：不用先拉 meta 再自己按 bookid/type 过滤，直接看这里。
        """
        meta = self.meta()
        books = meta.get("books") or []
        target = str(book_id if book_id is not None else -1)

        def shape(cats: list[dict[str, Any]]) -> list[dict[str, Any]]:
            return [
                {"id": c.get("id"), "name": c.get("name"), "type": c.get("type")}
                for c in sorted(cats, key=lambda x: (x.get("sort") or 0, x.get("id") or 0))
            ]

        cats = meta.get("categories") or []
        mine = [c for c in cats if str(c.get("bookid")) == target]
        expense = shape([c for c in mine if _as_int(c.get("type")) == 0])
        income = shape([c for c in mine if _as_int(c.get("type")) == 1])

        balance = summarize_assets(meta.get("assets") or [])
        assets = [
            {
                "id": a["id"],
                "name": a["name"],
                "kind": a["kind"],
                "stype_name": a["stype_name"],
                "money": a["money"],
            }
            for a in (balance["funds"] + balance["credits"])
        ]

        book_label = next((b.get("name") for b in books if str(b.get("bookid")) == target), None)
        return {
            "book_id": int(target) if target.lstrip("-").isdigit() else target,
            "book_name": book_label,
            "books": [{"book_id": b.get("bookid"), "name": b.get("name")} for b in books],
            "expense_categories": expense,
            "income_categories": income,
            "assets": assets,
            "hint": (
                "新增账单时 cateid 用本账本的分类，assetid 用 assets 里的 id；"
                "两者都可以直接传名称，服务会按账本解析。"
            ),
        }

    def balance(self) -> dict[str, Any]:
        """资产负债表：资产 / 负债 / 净资产拆分。"""
        return summarize_assets(self.meta().get("assets") or [])

    def assets(self) -> list[dict[str, Any]]:
        # 上游 asset/list 必须带 status；返回体在 data.list
        data = self.call("asset", "list", {"status": 0}).get("data") or {}
        return data.get("list") or data.get("assets") or []

    def books(self) -> list[dict[str, Any]]:
        cred = self.store.get_credential() or {}
        if cred.get("books"):
            return cred["books"]
        data = self.call("book", "list").get("data") or {}
        return data.get("books") or data.get("list") or []

    def categories(self, book_id: int | str | None = None) -> list[dict[str, Any]]:
        # 分类按账本隔离：不传 bookid 只返回默认账本的分类
        params: dict[str, Any] = {}
        if book_id is not None:
            params["bookid"] = str(book_id)
        data = self.call("category", "list", params).get("data") or {}
        return data.get("list") or data.get("categories") or data.get("cates") or []

    # ---------- 元数据 ----------

    def meta(self, refresh: bool = False) -> dict[str, Any]:
        """账本 / 资产 / 分类 / 类型枚举，带 10 分钟本地缓存。

        分类必须按账本逐个拉取再合并：不传 bookid 时上游只返回默认账本的分类，
        自定义账本（如「小共享账户」）的分类 ID 完全不同。
        """
        cached = self.store.kv_get("meta_cache")
        cached_at = float(self.store.kv_get("meta_cache_at") or 0)
        if cached and not refresh and (time.time() - cached_at) < 600:
            try:
                data = json.loads(cached)
                # 结构升级后旧缓存自动失效，避免缺字段
                if data.get("schema") == META_SCHEMA:
                    return data
            except json.JSONDecodeError:
                pass

        with self._meta_lock:
            # 双重检查：并发请求只让第一个真正去拉
            cached = self.store.kv_get("meta_cache")
            cached_at = float(self.store.kv_get("meta_cache_at") or 0)
            if cached and not refresh and (time.time() - cached_at) < 600:
                try:
                    data = json.loads(cached)
                    if data.get("schema") == META_SCHEMA:
                        return data
                except json.JSONDecodeError:
                    pass
            return self._build_meta()

    def offline_ready(self) -> bool:
        """有没有可浏览的本地数据（导过客户端库、但没登录账号）。"""
        if self.has_online_credential() or self.is_logged_out():
            return False
        try:
            return self.store.count_bills() > 0
        except sqlite3.Error:
            return False

    def _offline_meta(self) -> dict[str, Any]:
        """没有在线登录时用本地数据拼一份 meta，别让仪表盘/导出/摘要直接 400。

        名称尽量沿用旧缓存里的映射；确实没有的地方用 ID 占位。
        """
        old_names_cat: dict[str, Any] = {}
        old_names_asset: dict[str, Any] = {}
        try:
            stale = json.loads(self.store.kv_get("meta_cache") or "{}")
            old_names_cat = stale.get("category_names") or {}
            old_names_asset = stale.get("asset_names") or {}
        except (json.JSONDecodeError, TypeError):
            pass

        dims = self.store.dimension_summary()
        books = [
            {"bookid": b.get("bookid"), "name": b.get("name") or "账本"}
            for b in dims.get("books") or []
        ]
        if not books:
            books = [{"bookid": -1, "name": "默认账本"}]

        categories = [
            {"id": c, "name": old_names_cat.get(str(c)) or f"分类{c}"}
            for c in dims.get("categories") or []
            if c is not None
        ]
        assets = [
            {"id": a, "name": old_names_asset.get(str(a)) or f"资产{a}"}
            for a in dims.get("assets") or []
            if a is not None
        ]

        data = {
            "schema": META_SCHEMA,
            "books": books,
            "assets": assets,
            "categories": categories,
            "types": [{"code": k, "name": v} for k, v in TYPE_LABELS_CN.items()],
            "category_names": {str(c["id"]): c["name"] for c in categories},
            "asset_names": {str(a["id"]): a["name"] for a in assets},
            "base_currency": "CNY",
            "bill_image_host": images.DEFAULT_HOST,
            "bill_image_template": "{host}{key}!{style}",
            "bill_image_styles": dict(images.STYLES),
            "offline": True,
            "offline_note": "尚未登录钱迹账号，账本/分类/资产名称来自本地快照或占位",
            "cached_total": self.store.count_bills(),
        }
        return data

    def _build_meta(self) -> dict[str, Any]:
        # 离线兜底只用在「导过本地数据、且没主动登出」的场景：
        # 空库或主动登出后仍然报错，页面据此弹登录卡片，避免跨账号看到残留数据
        if (
            not self.has_online_credential()
            and not self.is_logged_out()
            and not self.store.kv_get("meta_cache")
            and self.store.count_bills() > 0
        ):
            return self._offline_meta()

        books = self.books()
        assets = self.assets()

        categories: list[dict[str, Any]] = []
        seen: set[str] = set()
        book_ids: list[Any] = [b.get("bookid") for b in books if b.get("bookid") is not None] or [-1]
        for bid in book_ids:
            try:
                for cate in self.categories(bid):
                    key = str(cate.get("id"))
                    if key not in seen:
                        seen.add(key)
                        categories.append(cate)
            except QianjiError as exc:
                logger.warning("拉取账本 %s 的分类失败: %s", bid, exc)

        data = {
            "schema": META_SCHEMA,
            "books": books,
            "assets": assets,
            "categories": categories,
            "types": [{"code": code, "name": name} for code, name in TYPE_LABELS_CN.items()],
            "category_names": {str(c.get("id")): c.get("name") for c in categories},
            "asset_names": {str(a.get("id")): a.get("name") for a in assets},
            "base_currency": "CNY",
            # 账单图片：七牛私有空间，裸 key 会 401；必须带图片样式后缀才能公开访问。
            # 三个样式名来自客户端 app.so 常量（见 images.py 顶部说明）。
            "bill_image_host": images.DEFAULT_HOST,
            "bill_image_template": "{host}{key}!{style}",
            "bill_image_styles": dict(images.STYLES),
            "cached_total": self.store.count_bills(),
        }
        self.store.kv_set("meta_cache", json.dumps(data, ensure_ascii=False))
        self.store.kv_set("meta_cache_at", str(time.time()))
        return data

    def tags(self) -> list[dict[str, Any]]:
        counter: dict[str, int] = {}
        for b in self.store.all_filtered():
            extra = b.get("extra")
            if isinstance(extra, dict) and isinstance(extra.get("tags"), list):
                for tag in extra["tags"]:
                    key = str(tag)
                    counter[key] = counter.get(key, 0) + 1
        return [{"tag": k, "count": v} for k, v in sorted(counter.items(), key=lambda kv: -kv[1])]

    # ---------- 明细查询 ----------

    def list_bills(self, **filters: Any) -> dict[str, Any]:
        """统一筛选入口，返回 items + total + 分页信息。"""
        refresh = bool(filters.pop("refresh", False))
        limit = int(filters.pop("limit", 50))
        offset = int(filters.pop("offset", 0))
        order = str(filters.pop("order", "time_desc") or "time_desc")
        limit = max(1, min(limit, 1000))
        offset = max(0, offset)

        for key in ("since", "until"):
            if filters.get(key) is not None:
                filters[key] = _parse_ts(filters[key], end_of_day=(key == "until"))

        self.refresh_if_stale(force=refresh)

        items = self.store.query_bills(**filters, limit=limit, offset=offset, order=order)
        total = self.store.count_filtered(**filters)
        return {
            "items": items,
            "total": total,
            "limit": limit,
            "offset": offset,
            "has_more": offset + len(items) < total,
        }

    def _range_rows(
        self, since: Any = None, until: Any = None, book_id: int | None = None,
        refresh: bool = False, with_raw: bool = False,
    ):
        """聚合用的行。默认走精简查询（不解析整条 raw），5 万行快 3 倍左右。"""
        self.refresh_if_stale(force=refresh)
        return self.store.lean_rows(
            with_raw=with_raw,
            since=_parse_ts(since) if since is not None else None,
            until=_parse_ts(until, end_of_day=True) if until is not None else None,
            book_id=book_id,
        )

    # ---------- 统计 ----------

    def stats_overview(self, refresh: bool = False, book_id: int | None = None) -> dict[str, Any]:
        now = datetime.now(CN_TZ)
        month_start = int(now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp())
        year_start = int(now.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0).timestamp())
        rows = self._range_rows(None, None, book_id, refresh)
        month_rows = [b for b in rows if _as_int(b.get("time") or b.get("createtime")) >= month_start]
        year_rows = [b for b in rows if _as_int(b.get("time") or b.get("createtime")) >= year_start]

        asset_total = 0.0
        balance: dict[str, Any] = {}
        try:
            # 走 meta 缓存（10 分钟），避免每次 overview 都打上游资产接口
            balance = summarize_assets(self.meta().get("assets") or [])
            asset_total = balance.get("assets_total", 0.0)
        except QianjiError:
            asset_total = 0.0

        return {
            "month": now.strftime("%Y-%m"),
            "all_time": summarize(rows),
            "this_month": summarize(month_rows),
            "this_year": summarize(year_rows),
            "assets_total": round(asset_total, 2),
            "debt_total": balance.get("debt_total", 0.0),
            "net_worth": balance.get("net_worth", 0.0),
            "cached_bills": len(rows),
            "last_sync_at": self.store.latest_synced_at(),
        }

    def stats_monthly(self, month: str | None = None, refresh: bool = False) -> dict[str, Any]:
        if month:
            start = datetime.strptime(month, "%Y-%m").replace(tzinfo=CN_TZ)
        else:
            start = datetime.now(CN_TZ).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        end = (start.replace(day=1) + timedelta(days=32)).replace(day=1) - timedelta(seconds=1)
        rows = self._range_rows(int(start.timestamp()), int(end.timestamp()), refresh=refresh)
        meta = self.meta()
        names = {int(k): v for k, v in (meta.get("category_names") or {}).items() if str(k).lstrip("-").isdigit()}
        result = summarize(rows)
        result.update(
            {
                "month": start.strftime("%Y-%m"),
                "since": int(start.timestamp()),
                "until": int(end.timestamp()),
                "by_category": group_by_category(rows, names),
                "daily": daily_series(rows),
            }
        )
        return result

    def stats_by_category(
        self, since: Any = None, until: Any = None, book_id: int | None = None, refresh: bool = False
    ) -> dict[str, Any]:
        rows = self._range_rows(since, until, book_id, refresh)
        meta = self.meta()
        names = {int(k): v for k, v in (meta.get("category_names") or {}).items() if str(k).lstrip("-").isdigit()}
        items = group_by_category(rows, names)
        return {"total": round(sum(i["amount"] for i in items), 2), "items": items}

    def stats_by_asset(
        self, since: Any = None, until: Any = None, book_id: int | None = None, refresh: bool = False
    ) -> dict[str, Any]:
        rows = self._range_rows(since, until, book_id, refresh)
        meta = self.meta()
        names = {int(k): v for k, v in (meta.get("asset_names") or {}).items() if str(k).lstrip("-").isdigit()}
        return {"items": group_by_asset(rows, names)}

    def stats_by_tag(
        self, since: Any = None, until: Any = None, book_id: int | None = None, refresh: bool = False
    ) -> dict[str, Any]:
        rows = self._range_rows(since, until, book_id, refresh, with_raw=True)
        return {"items": group_by_tag(rows)}

    def stats_daily(
        self, since: Any = None, until: Any = None, book_id: int | None = None, refresh: bool = False
    ) -> dict[str, Any]:
        rows = self._range_rows(since, until, book_id, refresh)
        return {"items": daily_series(rows)}

    def stats_trend(
        self, months: int = 12, refresh: bool = False, book_id: int | None = None
    ) -> dict[str, Any]:
        rows = self._range_rows(None, None, book_id, refresh)
        return {"items": monthly_series(rows, months=months)}

    def stats_weekday(self, refresh: bool = False, book_id: int | None = None) -> dict[str, Any]:
        rows = self._range_rows(None, None, book_id, refresh)
        return {"items": weekday_profile(rows)}

    def stats_insights(self, refresh: bool = False, book_id: int | None = None) -> dict[str, Any]:
        """记账习惯洞察：连续天数、环比、日均、最大单笔、异常支出。"""
        now = datetime.now(CN_TZ)
        rows = self._range_rows(None, None, book_id, refresh)
        month_start = int(now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp())
        prev_month_day = (now.replace(day=1) - timedelta(days=1)).replace(day=1)
        prev_start = int(prev_month_day.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())

        def ts_of(b: dict[str, Any]) -> int:
            return _as_int(b.get("time") or b.get("createtime"))

        month_expenses = [b for b in rows if _as_int(b.get("type")) == 0 and ts_of(b) >= month_start]
        prev_expenses = [b for b in rows if _as_int(b.get("type")) == 0 and prev_start <= ts_of(b) < month_start]

        month_total = sum(_as_float(b.get("money")) for b in month_expenses)
        prev_total = sum(_as_float(b.get("money")) for b in prev_expenses)
        mom_pct = round((month_total - prev_total) / prev_total * 100, 1) if prev_total else None

        # 连续记账天数：从今天（或昨天）往前数连续有记录的天
        day_set = {
            datetime.fromtimestamp(ts_of(b), CN_TZ).date()
            for b in rows
            if ts_of(b) > 0
        }
        streak = 0
        cursor = now.date()
        if cursor not in day_set and (cursor - timedelta(days=1)) in day_set:
            cursor = cursor - timedelta(days=1)
        while cursor in day_set:
            streak += 1
            cursor -= timedelta(days=1)

        # 最大单笔支出（本月 / 全时段）
        def biggest(items: list[dict[str, Any]]) -> dict[str, Any] | None:
            if not items:
                return None
            top = max(items, key=lambda b: _as_float(b.get("money")))
            return {
                "id": str(top.get("id")),
                "money": _as_float(top.get("money")),
                "remark": top.get("remark") or "",
                "time": ts_of(top),
                "cateid": top.get("cateid"),
            }

        # 异常支出：本月单笔超过本月均值 3 倍且大于 100
        anomalies: list[dict[str, Any]] = []
        if len(month_expenses) >= 5:
            avg = month_total / len(month_expenses)
            for b in month_expenses:
                if _as_float(b.get("money")) > avg * 3 and _as_float(b.get("money")) > 100:
                    anomalies.append(
                        {
                            "id": str(b.get("id")),
                            "money": _as_float(b.get("money")),
                            "remark": b.get("remark") or "",
                            "time": ts_of(b),
                            "cateid": b.get("cateid"),
                            "ratio": round(_as_float(b.get("money")) / avg, 1) if avg else None,
                        }
                    )
            anomalies.sort(key=lambda x: x["money"], reverse=True)

        meta = self.meta()
        names = {int(k): v for k, v in (meta.get("category_names") or {}).items() if str(k).lstrip("-").isdigit()}
        top_cate = group_by_category(rows, names)[:1]

        days_of_month = now.day
        return {
            "month": now.strftime("%Y-%m"),
            "streak_days": streak,
            "record_days": len(day_set),
            "total_bills": len(rows),
            "month_expense": round(month_total, 2),
            "prev_month_expense": round(prev_total, 2),
            "mom_change_pct": mom_pct,
            "month_daily_avg": round(month_total / days_of_month, 2) if days_of_month else 0.0,
            "biggest_expense": biggest([b for b in rows if _as_int(b.get("type")) == 0]),
            "biggest_month_expense": biggest(month_expenses),
            "anomalies": anomalies[:5],
            "top_category": top_cate[0] if top_cate else None,
        }

    # ---------- 新增 ----------

    NEW_BILL_DEFAULTS = {
        "type": 0,
        "platform": 0,
        "images": [],
    }

    def _next_bill_id(self) -> str:
        """生成 19 位账单 ID。

        上游接受任意唯一 ID（实测 new_ids 会原样返回），但保持和现有数据同样的
        19 位形态，避免下游脚本对长度有假设。用「毫秒 * 1e6 + 微秒内计数」，
        同毫秒内多次创建也不会撞。
        """
        with self._id_lock:
            now_ms = int(time.time() * 1000)
            if now_ms <= self._last_id_ms:
                now_ms = self._last_id_ms + 1
            self._last_id_ms = now_ms
            candidate = str(now_ms * 1000000 + (self._id_seq % 1000000))
            self._id_seq += 1
            return candidate

    def resolve_category(self, name_or_id: Any, book_id: int | None = None) -> int:
        """把分类名或 ID 解析成该账本下的 cateid。

        钱迹每个账本各有一套分类，同名但 ID 不同（三餐 41793735@日常 vs
        118735307@小共享）。调用方只给名字时，必须知道要落到哪个账本。
        """
        meta = self.meta()
        cats = meta.get("categories") or []
        target_book = str(book_id if book_id is not None else -1)

        # 纯数字按 ID 处理，但要校验归属
        s = str(name_or_id).strip()
        if s.isdigit():
            cid = int(s)
            hit = next((c for c in cats if int(c.get("id") or 0) == cid), None)
            if hit is None:
                raise ValueError(f"分类 {cid} 不存在")
            if str(hit.get("bookid")) != target_book:
                raise ValueError(
                    f"分类 {cid}（{hit.get('name')}）属于账本 {hit.get('bookid')}，"
                    f"不是目标账本 {target_book}；同名分类在不同账本是不同 ID"
                )
            return cid

        # 按名字找，限定账本
        matches = [c for c in cats if str(c.get("name")) == s and str(c.get("bookid")) == target_book]
        if not matches:
            same_name = [c for c in cats if str(c.get("name")) == s]
            if same_name:
                ids = ", ".join(f"{c['id']}@账本{c.get('bookid')}" for c in same_name)
                raise ValueError(f"分类「{s}」在目标账本 {target_book} 下不存在；其他账本有：{ids}")
            raise ValueError(f"分类「{s}」不存在")
        return int(matches[0]["id"])

    def resolve_asset(self, name_or_id: Any) -> int:
        """把资产名或 ID 解析成 assetid。"""
        meta = self.meta()
        assets = meta.get("assets") or []
        s = str(name_or_id).strip()
        if s.isdigit():
            aid = int(s)
            if not any(int(a.get("id") or 0) == aid for a in assets):
                raise ValueError(f"资产 {aid} 不存在")
            return aid
        hit = next((a for a in assets if str(a.get("name")) == s), None)
        if hit is None:
            names = "、".join(str(a.get("name")) for a in assets[:10])
            raise ValueError(f"资产「{s}」不存在；现有：{names}")
        return int(hit["id"])

    def create_bill(
        self, data: dict[str, Any], *, dry_run: bool = False, source: str = "api-create",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """新增一笔账单。

        必填：money / cateid / assetid；可选 type / book_id / bill_time / remark / tags。
        与修改一致，提交时 `status` 必须是 2，否则上游返回 200 但静默忽略。

        `idempotency_key` 给定时，同 key 在有效期内只会真正创建一次——
        网络重试或用户连点都不会造出重复账单。
        """
        # 幂等：同 key 直接回上次结果
        if idempotency_key and not dry_run:
            cached = self.store.idem_get(idempotency_key)
            if cached is not None:
                return {**cached, "idempotent_replay": True}

        money = data.get("money")
        if money is None:
            raise ValueError("缺少 money")
        try:
            money_val = float(money)
        except (TypeError, ValueError):
            raise ValueError("money 必须是数字") from None
        if money_val <= 0:
            raise ValueError("money 必须大于 0")

        for key in ("cateid", "assetid"):
            if data.get(key) is None:
                raise ValueError(f"缺少 {key}")

        cred = self._credential_or_login()
        now = int(time.time())
        bill_time = _parse_ts(data.get("bill_time")) or now
        book_id = data.get("book_id")
        if book_id is None:
            book_id = -1

        # 校验 cateid 确实属于目标账本：钱迹每个账本各有一套分类，
        # 同名但 ID 不同，用错 ID 会把账记到另一个账本去
        try:
            cateid = self.resolve_category(data["cateid"], book_id=int(book_id))
        except ValueError:
            raise
        assetid = self.resolve_asset(data["assetid"])

        bill: dict[str, Any] = {
            **self.NEW_BILL_DEFAULTS,
            "id": str(data.get("id") or self._next_bill_id()),
            "userid": cred.get("uid"),
            "type": int(data.get("type") or 0),
            "time": bill_time,
            "createtime": now,
            "updatetime": now,
            "money": money_val,
            "cateid": cateid,
            "assetid": assetid,
            "bookid": int(book_id),
            "remark": str(data.get("remark") or "")[:500],
            "status": 2,
        }
        if data.get("images"):
            bill["images"] = [str(x) for x in data["images"] if x]
        tags = data.get("tags")
        if tags:
            bill["extra"] = {"tags": [str(t) for t in tags][:20]}

        if dry_run:
            return {
                "dry_run": True,
                "would_create": {**bill, "status": 1},
                "note": "dry_run=true 只展示将要提交的内容，没有写入上游",
            }

        v = {"bills": {"changelist": json.dumps([bill], ensure_ascii=False)}}
        result = self.call("bill", "syncall", {"v": json.dumps(v, ensure_ascii=False)})
        new_ids = ((result.get("data") or {}).get("sync_result") or {}).get("bill", {}).get("new_ids") or []
        if not new_ids:
            raise QianjiError(
                -1,
                f"上游未返回 new_ids，创建可能被忽略：{json.dumps(result.get('data'), ensure_ascii=False)[:200]}",
            )

        stored = {**bill, "status": 1}
        self.store.upsert_bills([stored])
        audit_id = self.store.add_audit(str(bill["id"]), "create", None, stored, source)
        payload = {
            "id": str(bill["id"]),
            "created": True,
            "bill": stored,
            "audit_id": audit_id,
            "result": result,
        }
        if idempotency_key:
            self.store.idem_put(idempotency_key, payload)
        return payload

    def batch_create(
        self, items: list[dict[str, Any]], *, dry_run: bool = False, source: str = "api-create-batch"
    ) -> dict[str, Any]:
        """批量新增。逐条提交，失败的单独列出，不影响其他条。"""
        if not items:
            raise ValueError("items 为空")
        if len(items) > 200:
            raise ValueError("单次最多 200 条")

        if dry_run:
            previews = []
            for it in items:
                try:
                    previews.append(self.create_bill(it, dry_run=True))
                except ValueError as exc:
                    previews.append({"error": str(exc), "input": it})
            return {"dry_run": True, "count": len(previews), "items": previews}

        created: list[dict[str, Any]] = []
        failed: list[dict[str, Any]] = []
        for idx, it in enumerate(items):
            try:
                r = self.create_bill(it, source=source)
                created.append({"index": idx, "id": r["id"]})
            except (ValueError, LookupError, QianjiError) as exc:
                failed.append({"index": idx, "error": str(exc)[:200]})
        return {
            "created_count": len(created),
            "failed_count": len(failed),
            "created": created,
            "failed": failed,
        }

    # ---------- 删除 ----------

    def delete_bill(
        self, bill_id: str, *, dry_run: bool = False, source: str = "api-delete"
    ) -> dict[str, Any]:
        """删除一笔账单。

        上游的删除通道是 `bill/syncall` 里的 `dellist`（不是 changelist 改 status）。
        实测 `del_ids` 会回传被删 ID，同步后本地也随之消失。
        """
        raw = self.store.get_raw(bill_id)
        if raw is None:
            self.refresh_if_stale()
            raw = self.store.get_raw(bill_id)
        if raw is None:
            raise LookupError(f"账单 {bill_id} 在本地与上游都不存在")

        if dry_run:
            return {
                "id": str(bill_id),
                "dry_run": True,
                "would_delete": raw,
                "note": "dry_run=true 没有真正删除",
            }

        v = {"bills": {"changelist": "[]", "dellist": json.dumps([str(bill_id)])}}
        result = self.call("bill", "syncall", {"v": json.dumps(v, ensure_ascii=False)})
        del_ids = ((result.get("data") or {}).get("sync_result") or {}).get("bill", {}).get("del_ids") or []
        if not del_ids:
            raise QianjiError(
                -1,
                f"上游未返回 del_ids，删除可能被忽略：{json.dumps(result.get('data'), ensure_ascii=False)[:200]}",
            )

        self.store.delete_bills([str(bill_id)])
        audit_id = self.store.add_audit(str(bill_id), "delete", raw, None, source)
        return {
            "id": str(bill_id),
            "deleted": True,
            "before": raw,
            "audit_id": audit_id,
            "result": result,
        }

    def batch_delete(
        self, ids: list[str], *, dry_run: bool = False, source: str = "api-delete-batch"
    ) -> dict[str, Any]:
        """批量删除。一次 dellist 提交，全部成功才落审计。"""
        if not ids:
            raise ValueError("ids 为空")
        if len(ids) > 200:
            raise ValueError("单次最多 200 条")

        befores: dict[str, Any] = {}
        missing: list[str] = []
        for bid in ids:
            raw = self.store.get_raw(str(bid))
            if raw is None:
                missing.append(str(bid))
            else:
                befores[str(bid)] = raw

        target = [str(i) for i in ids if str(i) in befores]
        if not target:
            return {"matched": 0, "deleted": 0, "missing": missing, "note": "本地找不到这些账单"}

        if dry_run:
            return {
                "dry_run": True,
                "matched": len(target),
                "would_delete": [befores[i] for i in target],
                "missing": missing,
            }

        v = {"bills": {"changelist": "[]", "dellist": json.dumps(target)}}
        result = self.call("bill", "syncall", {"v": json.dumps(v, ensure_ascii=False)})
        del_ids = ((result.get("data") or {}).get("sync_result") or {}).get("bill", {}).get("del_ids") or []
        if not del_ids:
            raise QianjiError(
                -1,
                f"上游未返回 del_ids，删除可能被忽略：{json.dumps(result.get('data'), ensure_ascii=False)[:200]}",
            )

        gone = [str(i) for i in del_ids]
        self.store.delete_bills(gone)
        for bid in gone:
            self.store.add_audit(bid, "delete", befores.get(bid), None, source)
        return {
            "matched": len(target),
            "deleted": len(gone),
            "deleted_ids": gone,
            "missing": missing,
            "result": result,
        }

    # ---------- 撤销删除 ----------

    def undo_delete(self, bill_id: str, *, dry_run: bool = False) -> dict[str, Any]:
        """把删掉的账单恢复回来（重新创建同样的内容）。"""
        rec = self.store.latest_audit(str(bill_id), actions=("delete",))
        if not rec or not rec.get("before"):
            raise LookupError(f"账单 {bill_id} 没有可恢复的删除记录")
        before = dict(rec["before"])

        if dry_run:
            return {"id": str(bill_id), "dry_run": True, "would_restore": before}

        restored = {**before, "status": 2, "updatetime": int(time.time())}
        v = {"bills": {"changelist": json.dumps([restored], ensure_ascii=False)}}
        result = self.call("bill", "syncall", {"v": json.dumps(v, ensure_ascii=False)})
        new_ids = ((result.get("data") or {}).get("sync_result") or {}).get("bill", {}).get("new_ids") or []
        if not new_ids:
            raise QianjiError(-1, "上游未返回 new_ids，恢复可能被忽略")

        stored = {**restored, "status": 1}
        self.store.upsert_bills([stored])
        audit_id = self.store.add_audit(str(bill_id), "restore", None, stored, "undo-delete")
        return {"id": str(bill_id), "restored": True, "after": stored, "audit_id": audit_id, "result": result}

    # ---------- 修改 ----------

    def update_bill(
        self, bill_id: str, patch: dict[str, Any], *, dry_run: bool = False, source: str = "api"
    ) -> dict[str, Any]:
        """修改单笔账单。

        dry_run=True 只返回「改完会变成什么」，不提交上游、不写缓存、不记审计。
        """
        if not patch:
            raise ValueError("patch 为空，没有要修改的字段")
        if dry_run:
            raw = self.store.get_raw(bill_id)
            if raw is None:
                self.refresh_if_stale()
                raw = self.store.get_raw(bill_id)
            if raw is None:
                raise LookupError(f"账单 {bill_id} 在本地不存在")
            projected = apply_bill_patch(raw, patch)
            projected["updatetime"] = int(time.time())
            return {
                "id": str(bill_id),
                "dry_run": True,
                "before": raw,
                "after": projected,
                "diff": _diff_fields(raw, projected),
            }

        self.refresh_if_stale()
        raw = self.store.get_raw(bill_id)
        if raw is None:
            self.sync(full=True)
            raw = self.store.get_raw(bill_id)
        if raw is None:
            raise LookupError(f"账单 {bill_id} 在本地与上游都不存在")

        updated = apply_bill_patch(raw, patch)
        updated["updatetime"] = int(time.time())
        # 上游约定：只有 status=2（待同步）的变更才会被处理；
        # 用 status=1 提交会返回 ec=200 但 update_ids 为空、静默忽略。
        updated["status"] = 2

        v = {"bills": {"changelist": json.dumps([updated], ensure_ascii=False)}}
        result = self.call("bill", "syncall", {"v": json.dumps(v, ensure_ascii=False)})

        # 上游成功才回写本地缓存（缓存里按已同步 status=1 存）并记审计
        self.store.upsert_bills([{**updated, "status": 1}])
        audit_id = self.store.add_audit(bill_id, "update", raw, {**updated, "status": 1}, source)
        return {
            "id": str(bill_id),
            "before": raw,
            "after": {**updated, "status": 1},
            "diff": _diff_fields(raw, updated),
            "audit_id": audit_id,
            "result": result,
        }

    def batch_update(
        self, ids: list[str], patch: dict[str, Any], *, dry_run: bool = False, source: str = "api-batch"
    ) -> dict[str, Any]:
        if not ids:
            raise ValueError("ids 为空")
        if not patch:
            raise ValueError("patch 为空，没有要修改的字段")
        if len(ids) > 200:
            raise ValueError(f"单次批量修改最多 200 条，收到 {len(ids)} 条")

        self.refresh_if_stale()
        now = int(time.time())
        changed: list[dict[str, Any]] = []
        befores: list[dict[str, Any]] = []
        missing: list[str] = []

        for bid in ids:
            raw = self.store.get_raw(bid)
            if raw is None:
                missing.append(str(bid))
                continue
            updated = apply_bill_patch(raw, patch)
            updated["updatetime"] = now
            updated["status"] = 2  # 同上：不带 2 会被上游静默忽略
            changed.append(updated)
            befores.append(raw)

        if not changed:
            raise LookupError(f"没有任何账单体能在本地找到（缺失 {len(missing)} 条）")

        if dry_run:
            return {
                "dry_run": True,
                "matched": len(changed),
                "missing": missing,
                "preview": [
                    {"id": str(c["id"]), "diff": _diff_fields(b, c)} for b, c in zip(befores, changed, strict=False)
                ],
            }

        v = {"bills": {"changelist": json.dumps(changed, ensure_ascii=False)}}
        result = self.call("bill", "syncall", {"v": json.dumps(v, ensure_ascii=False)})
        self.store.upsert_bills([{**b, "status": 1} for b in changed])
        for before, after in zip(befores, changed, strict=False):
            self.store.add_audit(str(after["id"]), "update", before, {**after, "status": 1}, source)

        return {"updated": len(changed), "missing": missing, "result": result}

    def undo_bill(self, bill_id: str, *, dry_run: bool = False) -> dict[str, Any]:
        """把账单回滚到它最后一次修改之前的状态。"""
        rec = self.store.latest_audit(bill_id, actions=("update",))
        if not rec or not rec.get("before"):
            raise LookupError(f"账单 {bill_id} 没有可回滚的修改记录")

        target = dict(rec["before"])
        target["updatetime"] = int(time.time())
        current = self.store.get_raw(bill_id)

        if dry_run:
            return {"id": str(bill_id), "dry_run": True, "before": current, "after": target,
                    "diff": _diff_fields(current or {}, target)}

        target["status"] = 2
        v = {"bills": {"changelist": json.dumps([target], ensure_ascii=False)}}
        result = self.call("bill", "syncall", {"v": json.dumps(v, ensure_ascii=False)})
        self.store.upsert_bills([{**target, "status": 1}])
        self.store.add_audit(bill_id, "undo", current, {**target, "status": 1}, "undo")
        return {"id": str(bill_id), "restored": True, "after": {**target, "status": 1}, "result": result}

    def audit_log(self, limit: int = 50, offset: int = 0, bill_id: str | None = None) -> dict[str, Any]:
        return {
            "total": self.store.count_audit(),
            "items": self.store.list_audit(limit=limit, offset=offset, bill_id=bill_id),
        }

    def filtered_summary(self, **filters: Any) -> dict[str, Any]:
        """当前筛选条件下的收支小结（首页顶部实时显示）。"""
        refresh = bool(filters.pop("refresh", False))
        for key in ("since", "until"):
            if filters.get(key) is not None:
                filters[key] = _parse_ts(filters[key], end_of_day=(key == "until"))
        self.refresh_if_stale(force=refresh)
        rows = self.store.all_filtered(**filters)
        result = summarize(rows)
        result["count"] = len(rows)
        meta = self.meta()
        names = {int(k): v for k, v in (meta.get("category_names") or {}).items() if str(k).lstrip("-").isdigit()}
        top = group_by_category(rows, names)[:5]
        result["top_categories"] = top
        return result

    # ---------- 离线导入 ----------

    def import_local(self, client_db: str | None = None) -> dict[str, Any]:
        """从本机钱迹客户端的 sqlite 导入账单（没有在线登录时的兜底）。

        只读到「客户端上次同步的快照」，要最新数据仍要走在线同步。
        顺便把账本/资产/分类的名称也读过来并写进 meta 缓存，否则仪表盘满屏 ID。
        """
        from .importer import (
            DEFAULT_QIANJI_DB,
            import_budgets_from_client_db,
            import_from_client_db,
            import_meta_from_client_db,
        )

        path = client_db or os.environ.get("QIANJI_CLIENT_DB") or str(DEFAULT_QIANJI_DB)
        result = import_from_client_db(path, store=self.store)

        # 预算也一起导（上游 budget/list 参数没逆出来，本地库最可靠）
        budget_rows = import_budgets_from_client_db(path)
        budget_written = self.store.upsert_budgets(budget_rows) if budget_rows else 0
        result["budgets_imported"] = budget_written

        meta_written = False
        try:
            offline_meta = import_meta_from_client_db(path)
            if offline_meta.get("categories") or offline_meta.get("books"):
                offline_meta["schema"] = META_SCHEMA  # 否则 meta() 会当成旧结构丢弃
                offline_meta["cached_total"] = self.store.count_bills()
                self.store.kv_set("meta_cache", json.dumps(offline_meta, ensure_ascii=False))
                self.store.kv_set("meta_cache_at", str(time.time()))
                meta_written = True
        except (FileNotFoundError, RuntimeError, sqlite3.Error):
            # 名称导入失败不影响账单导入本身
            meta_written = False

        result["meta_imported"] = meta_written
        result["note"] = "这是客户端上次同步的快照；要最新数据请先登录再做一次同步"
        return result

    # ---------- 图片 ----------

    def bill_images(self, bill_id: str, style: str = "small") -> dict[str, Any]:
        """某条账单的图片清单（含三种尺寸的直链）。"""
        alias, _ = images.normalize_style(style)
        raw = self.store.get_raw(bill_id)
        if raw is None:
            self.refresh_if_stale()
            raw = self.store.get_raw(bill_id)
        if raw is None:
            raise LookupError(f"账单 {bill_id} 不存在")

        items = images.images_for(raw, self.meta().get("bill_image_host") or images.DEFAULT_HOST)
        return {
            "bill_id": str(bill_id),
            "count": len(items),
            "style": alias,
            "items": items,
            "note": "裸 key 会 401；直链必须带 !样式 后缀，本服务已替你拼好"
            if items
            else "这条账单没有图片",
        }

    def image_bytes(self, key: str, style: str = "small") -> tuple[bytes, str]:
        """取图片字节。优先本地缓存，未命中才回源，成功后写缓存。"""
        alias, _ = images.normalize_style(style)
        safe_key = images.validate_key(key)
        cached = self.image_cache.get(safe_key, alias)
        if cached:
            return cached[0], "cache"
        url = images.build_url(safe_key, alias)
        data = images.fetch(url)
        if data:
            self.image_cache.put(safe_key, alias, data)
        return data, "network"

    def image_cache_stats(self) -> dict[str, Any]:
        return self.image_cache.stats()

    def purge_image_cache(self) -> dict[str, Any]:
        return {"purged": self.image_cache.purge()}

    # ---------- 导出 ----------

    EXPORT_FIELDS = (
        "time", "date", "type", "type_name", "money", "category", "asset", "book",
        "remark", "tags", "images", "id", "cateid", "assetid", "bookid",
    )

    def export_rows(self, **filters: Any) -> list[dict[str, Any]]:
        """把账单转成适合导出/喂给 AI 的扁平结构（ID 换成名字、时间带可读格式）。"""
        refresh = bool(filters.pop("refresh", False))
        limit = int(filters.pop("limit", 5000))
        offset = int(filters.pop("offset", 0))
        order = str(filters.pop("order", "time_desc") or "time_desc")
        for k in ("since", "until"):
            if filters.get(k) is not None:
                filters[k] = _parse_ts(filters[k], end_of_day=(k == "until"))

        self.refresh_if_stale(force=refresh)
        rows = self.store.query_bills(**filters, limit=limit, offset=offset, order=order)

        meta = self.meta()
        cat_names = meta.get("category_names") or {}
        asset_names = meta.get("asset_names") or {}
        book_names = {str(b.get("bookid")): b.get("name") for b in meta.get("books") or []}

        out: list[dict[str, Any]] = []
        for b in rows:
            ts = _as_int(b.get("time") or b.get("createtime"))
            extra = b.get("extra") if isinstance(b.get("extra"), dict) else {}
            tag_list = extra.get("tags") if isinstance(extra.get("tags"), list) else []
            imgs = b.get("images") if isinstance(b.get("images"), list) else []
            tcode = _as_int(b.get("type"))
            out.append(
                {
                    "id": str(b.get("id")),
                    "time": ts,
                    "date": datetime.fromtimestamp(ts, CN_TZ).strftime("%Y-%m-%d %H:%M:%S"),
                    "type": tcode,
                    "type_name": TYPE_LABELS_CN.get(tcode, f"类型{tcode}"),
                    "money": _as_float(b.get("money")),
                    "category": cat_names.get(str(b.get("cateid")), str(b.get("cateid"))),
                    "asset": asset_names.get(str(b.get("assetid")), str(b.get("assetid"))),
                    "book": book_names.get(str(b.get("bookid")), str(b.get("bookid"))),
                    "remark": b.get("remark") or "",
                    "tags": [str(t) for t in tag_list],
                    "images": [str(i) for i in imgs],
                    "cateid": _as_int(b.get("cateid")),
                    "assetid": _as_int(b.get("assetid")),
                    "bookid": _as_int(b.get("bookid")),
                }
            )
        return out

    def digest(self, **filters: Any) -> dict[str, Any]:
        """给 AI 用的一页摘要：汇总 + 环比 + 分类 Top + 最大单笔 + 最近的账单。

        环比需要上一段等长的区间，所以内部会用同一组筛选条件再查一次，
        避免调用方（尤其是模型）自己算时间窗口算错。
        """
        refresh = bool(filters.pop("refresh", False))
        limit = int(filters.pop("limit", 10))
        raw_since = filters.get("since")
        raw_until = filters.get("until")
        for k in ("since", "until"):
            if filters.get(k) is not None:
                filters[k] = _parse_ts(filters[k], end_of_day=(k == "until"))

        self.refresh_if_stale(force=refresh)
        rows = self.store.all_filtered(**filters)
        summary = summarize(rows)
        meta = self.meta()
        names = {int(k): v for k, v in (meta.get("category_names") or {}).items() if str(k).lstrip("-").isdigit()}
        top = group_by_category(rows, names)[:8]
        recent = sorted(rows, key=lambda b: _as_int(b.get("time") or 0), reverse=True)[:limit]

        cat_names = meta.get("category_names") or {}
        asset_names = meta.get("asset_names") or {}
        brief = []
        for b in recent:
            ts = _as_int(b.get("time") or b.get("createtime"))
            brief.append(
                {
                    "date": datetime.fromtimestamp(ts, CN_TZ).strftime("%Y-%m-%d %H:%M"),
                    "type": TYPE_LABELS_CN.get(_as_int(b.get("type")), "其他"),
                    "money": _as_float(b.get("money")),
                    "category": cat_names.get(str(b.get("cateid")), ""),
                    "asset": asset_names.get(str(b.get("assetid")), ""),
                    "remark": b.get("remark") or "",
                }
            )

        # 最大单笔（模型做「找异常」时常用）
        expenses = [b for b in rows if _as_int(b.get("type")) == 0]
        biggest = None
        if expenses:
            b = max(expenses, key=lambda x: _as_float(x.get("money")))
            ts = _as_int(b.get("time") or b.get("createtime"))
            biggest = {
                "money": _as_float(b.get("money")),
                "date": datetime.fromtimestamp(ts, CN_TZ).strftime("%Y-%m-%d"),
                "category": cat_names.get(str(b.get("cateid")), ""),
                "remark": b.get("remark") or "",
            }

        out: dict[str, Any] = {
            "summary": summary,
            "top_categories": top,
            "biggest_expense": biggest,
            "recent": brief,
        }

        # 环比：只在给了明确区间时算，否则「上一段」没有意义
        prev = self._previous_period(raw_since, raw_until, filters.get("book_id"))
        if prev:
            out["previous"] = prev

        return out

    def _previous_period(self, since: Any, until: Any, book_id: int | None) -> dict[str, Any] | None:
        """同一组条件、紧邻的上一段区间，用于环比。"""
        start = _parse_ts(since) if since is not None else None
        end = _parse_ts(until, end_of_day=True) if until is not None else None
        if start is None and end is None:
            return None
        if end is None:
            end = int(time.time())
        if start is None:
            # 只有 until 时按 30 天往回推
            start = end - 30 * 86400
        span = max(end - start, 1)
        prev_end = start - 1
        prev_start = prev_end - span
        rows = self.store.lean_rows(since=prev_start, until=prev_end, book_id=book_id)
        s = summarize(rows)
        return {
            "since": datetime.fromtimestamp(prev_start, CN_TZ).strftime("%Y-%m-%d"),
            "until": datetime.fromtimestamp(prev_end, CN_TZ).strftime("%Y-%m-%d"),
            "summary": s,
        }

    def compare(self, since: Any, until: Any, book_id: int | None = None) -> dict[str, Any]:
        """本期 vs 上期对比，给出变化量与百分比。"""
        start = _parse_ts(since) if since is not None else None
        end = _parse_ts(until, end_of_day=True) if until is not None else None
        if start is None or end is None:
            raise ValueError("compare 需要同时给出 since 和 until")

        self.refresh_if_stale()
        cur_rows = self.store.lean_rows(since=start, until=end, book_id=book_id)
        cur = summarize(cur_rows)

        span = max(end - start, 1)
        prev_end = start - 1
        prev_start = prev_end - span
        prev_rows = self.store.lean_rows(since=prev_start, until=prev_end, book_id=book_id)
        prev = summarize(prev_rows)

        def delta(a: float, b: float) -> dict[str, Any]:
            diff = round(a - b, 2)
            pct = round((diff / b * 100), 1) if b else None
            return {"current": round(a, 2), "previous": round(b, 2), "diff": diff, "pct": pct}

        return {
            "current_range": {
                "since": datetime.fromtimestamp(start, CN_TZ).strftime("%Y-%m-%d"),
                "until": datetime.fromtimestamp(end, CN_TZ).strftime("%Y-%m-%d"),
            },
            "previous_range": {
                "since": datetime.fromtimestamp(prev_start, CN_TZ).strftime("%Y-%m-%d"),
                "until": datetime.fromtimestamp(prev_end, CN_TZ).strftime("%Y-%m-%d"),
            },
            "expense": delta(cur["expense"], prev["expense"]),
            "income": delta(cur["income"], prev["income"]),
            "count": delta(cur["count"], prev["count"]),
            "net": delta(cur["net"], prev["net"]),
        }

    def budgets(self, year: int | None = None, month: int | None = None,
                book_id: int | None = None) -> dict[str, Any]:
        """预算执行情况：预算额度 vs 当月实际支出。

        数据来自客户端库导入的 budget 表；已用金额用本地账单实时算。
        实测与客户端显示一致（小共享 2026-12：预算 3500，已用 1576.62）。
        """
        now = datetime.now(CN_TZ)
        y = int(year or now.year)
        m = int(month or now.month)
        if not (1 <= m <= 12):
            raise ValueError("month 必须是 1–12")

        rows = self.store.all_budgets()
        if not rows:
            return {
                "year": y, "month": m, "count": 0,
                "total_budget": 0.0, "total_used": 0.0, "total_remaining": 0.0,
                "total_used_pct": None, "items": [],
                "hint": "还没有预算数据；用 import-local 从本机客户端库导入，"
                        "或直接在钱迹 App 里设置预算后再导一次",
            }

        since, until = budget_month_bounds(y, m)
        spent = self.store.month_spend_by_book(since, until)
        result = budget_summarize(rows, spent, y, m)

        if book_id is not None:
            keep = [i for i in result["items"] if str(i["book_id"]) == str(book_id)]
            tb = sum(i["budget"] for i in keep)
            tu = sum(i["used"] for i in keep if "used" in i)
            result["items"] = keep
            result["count"] = len(keep)
            result["total_budget"] = round(tb, 2)
            result["total_used"] = round(tu, 2)
            result["total_remaining"] = round(tb - tu, 2)
            result["total_used_pct"] = round(tu / tb * 100, 1) if tb > 0 else None
        return result

    def budget_months(self) -> dict[str, Any]:
        """有哪些月份设过预算，按时间升序（方便前端做月份切换）。"""
        rows = self.store.all_budgets()
        keys: list[tuple[int, int]] = []
        for r in rows:
            if str(r.get("type")) != "1":
                continue
            parsed = budget_parse_typeinfo(r.get("typeinfo"))
            if parsed:
                keys.append(parsed)
        uniq = sorted(set(keys))
        return {
            # "2026-03" 形式，前端可直接当 option value
            "months": [f"{y:04d}-{m:02d}" for y, m in uniq],
            "raw": [f"{y},{m}" for y, m in uniq],
            "count": len(uniq),
        }

    # ---------- 备份 ----------

    def backup_now(self) -> dict[str, Any]:
        path = self.store.backup(self.backup_dir)
        self.store.kv_set("last_backup_at", str(time.time()))
        logger.info("账单库已备份: %s", path)
        return {"path": path, "at": time.time()}

    def ensure_daily_backup(self, interval_hours: float = 24.0) -> dict[str, Any] | None:
        last = float(self.store.kv_get("last_backup_at") or 0)
        if time.time() - last < interval_hours * 3600:
            return None
        return self.backup_now()

    def backups(self) -> dict[str, Any]:
        return {
            "backup_dir": self.backup_dir,
            "last_backup_at": float(self.store.kv_get("last_backup_at") or 0) or None,
            "items": self.store.backups(self.backup_dir),
        }

    def restore_backup(self, name: str) -> dict[str, Any]:
        """从备份恢复账单库。恢复前会先给当前库做一份安全副本，避免回滚不可逆。"""
        safe = Path(name).name
        if not safe.startswith("qianji-") or not safe.endswith(".db"):
            raise ValueError("备份名不合法（只接受 backups 目录下的 qianji-*.db）")
        src_path = Path(self.backup_dir) / safe
        if not src_path.exists():
            raise LookupError(f"备份不存在: {safe}")

        safety = self.backup_now()
        with self._sync_lock:
            restored_count = self.store.restore_from(src_path)
        self.store.kv_set("last_restore_at", str(time.time()))
        self.store.kv_set("meta_cache", "")  # 元数据可能随库变化，强制重拉
        logger.warning("账单库已从备份恢复: %s（恢复前副本 %s）", safe, safety["path"])
        return {
            "restored": safe,
            "safety_copy": safety["path"],
            "at": time.time(),
            "cached_bills": restored_count,
        }


def apply_bill_patch(bill: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """把补丁应用到完整账单字典上，返回新的完整字典（不改原对象）。

    上游 `bill/syncall` 要求提交整条账单，所以这里必须保留未修改的字段
    （images / descinfo / extra 里的报销信息等），只覆盖显式指定的项。
    """
    updated = json.loads(json.dumps(bill, ensure_ascii=False))

    if "money" in patch:
        updated["money"] = float(patch["money"])
    if "type" in patch:
        updated["type"] = int(patch["type"])
    if "cateid" in patch:
        updated["cateid"] = int(patch["cateid"])
    if "assetid" in patch:
        updated["assetid"] = int(patch["assetid"])
    if "remark" in patch:
        updated["remark"] = str(patch["remark"])
    if "book_id" in patch:
        updated["bookid"] = int(patch["book_id"])
    if "bill_time" in patch:
        updated["time"] = _parse_ts(patch["bill_time"])

    # 转账要维护 fromid/targetid，其它类型统一清掉
    bill_type = _as_int(updated.get("type"))
    if bill_type == 2:
        updated["fromid"] = updated.get("assetid", -1)
        if "target_asset_id" in patch:
            updated["targetid"] = int(patch["target_asset_id"])
    else:
        updated["fromid"] = -1
        updated["targetid"] = -1

    if "tags" in patch:
        extra = updated.get("extra")
        extra = dict(extra) if isinstance(extra, dict) else {}
        extra["tags"] = list(patch["tags"] or [])
        updated["extra"] = extra

    return updated


DIFF_KEYS = ("money", "type", "cateid", "assetid", "fromid", "targetid", "remark", "bookid", "time", "extra", "images")


def _diff_fields(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """只返回真正变了的字段，方便调用方展示/核对。

    fromid/targetid 在非转账账单上是「未设置」语义，null 与 -1 等价，
    这种差异不算改动，否则每次预览都会冒出噪音。
    """
    out: dict[str, Any] = {}
    for key in DIFF_KEYS:
        b, a = before.get(key), after.get(key)
        if b == a:
            continue
        if key in ("fromid", "targetid") and b in (None, -1) and a in (None, -1):
            continue
        out[key] = {"before": b, "after": a}
    return out


def _parse_ts(value: Any, *, end_of_day: bool = False) -> int | None:
    """时间入参解析。

    end_of_day=True 时，纯日期（YYYY-MM-DD）按当天 23:59:59 处理——
    否则 until=2026-12-04 会把 12-04 当天的账单全部漏掉。
    """
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)

    import re

    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        day = datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=CN_TZ)
        if end_of_day:
            day = day + timedelta(days=1) - timedelta(seconds=1)
        return int(day.timestamp())

    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y/%m/%d", "%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            return int(datetime.strptime(text, fmt).replace(tzinfo=CN_TZ).timestamp())
        except ValueError:
            continue
    raise ValueError(f"无法解析时间: {value}")


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _as_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0
