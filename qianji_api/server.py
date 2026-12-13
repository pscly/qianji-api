"""钱迹账单服务：查询 / 统计 / 修改 + 人类可读页面 + API 文档页。"""

from __future__ import annotations

import csv
import io
import json
import logging
import os
import threading
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi import Cookie, Depends, FastAPI, Header, HTTPException, Query
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from .ai import AiError, AiService
from .client import QianjiError
from .images import ImageError
from .service import QianjiService

CN_TZ = timezone(timedelta(hours=8))

logger = logging.getLogger(__name__)

DB_PATH = os.environ.get("QIANJI_DB_PATH", "qianji.db")
API_KEY = os.environ.get("QIANJI_API_KEY", "").strip()
CACHE_TTL = int(os.environ.get("QIANJI_CACHE_TTL", "300"))
STATIC_DIR = Path(__file__).parent / "static"

_service: QianjiService | None = None
_ai: AiService | None = None


def get_service() -> QianjiService:
    global _service
    if _service is None:
        _service = QianjiService(
            DB_PATH,
            email=os.environ.get("QIANJI_EMAIL"),
            password=os.environ.get("QIANJI_PASSWORD"),
            cache_ttl=CACHE_TTL,
            base_url=os.environ.get("QIANJI_BASE_URL") or None,
        )
    return _service


def get_ai() -> AiService:
    """AI 编排层是单例：知识库与用量缓存要跨请求复用。"""
    global _ai
    if _ai is None:
        _ai = AiService(get_service())
    return _ai


def _invalidate_ai() -> None:
    """账单变了，AI 的知识库快照跟着失效。"""
    if _ai is not None:
        _ai.invalidate_knowledge()


def require_key(
    x_api_key: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
    qj_key: str | None = Cookie(default=None),
):
    """校验访问密钥。

    除了请求头，也接受 Cookie：浏览器的 <img src> 无法携带自定义头，
    没有 Cookie 通道的话，设了 QIANJI_API_KEY 后详情里的凭证图片会全部 401。
    """
    if not API_KEY:
        return
    supplied = x_api_key or qj_key
    if not supplied and authorization and authorization.lower().startswith("bearer "):
        supplied = authorization[7:].strip()
    if supplied != API_KEY:
        raise HTTPException(status_code=401, detail="invalid api key")


def _backup_worker(svc: QianjiService) -> None:
    """每小时检查一次，跨天就备份一份账单库。"""
    import time as _time

    while True:
        try:
            svc.ensure_daily_backup()
        except Exception:  # noqa: BLE001 - 后台线程不能因为一次失败退出
            logger.exception("自动备份失败")
        _time.sleep(3600)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    try:
        svc = get_service()
        svc.ensure_daily_backup()
    except Exception:  # noqa: BLE001
        logger.exception("启动时备份失败")
    threading.Thread(target=_backup_worker, args=(get_service(),), daemon=True).start()
    yield


app = FastAPI(
    title="钱迹账单接口",
    description="钱迹 App 同步协议逆向实现：账单查询、统计聚合、账单修改（支持预览与撤销）。",
    version="4.6.7",
    lifespan=lifespan,
)

@app.middleware("http")
async def _ai_knowledge_invalidator(request, call_next):
    """账单被写操作改动后让 AI 知识库快照失效（只清缓存，不阻塞请求）。"""
    response = await call_next(request)
    path = request.url.path
    if (
        request.method in ("POST", "PUT", "PATCH", "DELETE")
        and path.startswith("/api/v1")
        and not path.startswith("/api/v1/ai")
        and response.status_code < 400
    ):
        _invalidate_ai()
    return response



Auth = Depends(require_key)

# 跨域：默认关闭。需要别的网页直接调时，设 QIANJI_CORS_ORIGINS（逗号分隔，* 表示任意）
_CORS = (os.environ.get("QIANJI_CORS_ORIGINS") or "").strip()
if _CORS:
    from fastapi.middleware.cors import CORSMiddleware

    _origins = ["*"] if _CORS == "*" else [o.strip() for o in _CORS.split(",") if o.strip()]
    if API_KEY and "*" in _origins:
        # 带 Cookie 的跨域不允许通配来源，否则浏览器会拒绝，且等于把密钥敞开
        logger.warning("QIANJI_CORS_ORIGINS=* 与 QIANJI_API_KEY 同时设置无效，请写明具体来源")
        _origins = []
    if _origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=_origins,
            allow_credentials=bool(API_KEY),
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["*"],
            expose_headers=["X-Total-Count", "X-Result-Truncated", "X-Image-Source"],
        )


# ---------------- 模型 ----------------


# 允许通过 fields= 裁剪的账单字段（未知字段直接报错，不静默返回 null）
BILL_FIELD_KEYS = {
    "id", "userid", "type", "money", "remark", "status", "cateid", "time", "createtime",
    "updatetime", "assetid", "fromid", "targetid", "descinfo", "fromact", "targetact",
    "packid", "bookid", "bookname", "images", "platform", "username", "tags", "extra",
}


class LoginBody(BaseModel):
    email: str = Field(..., description="钱迹登录邮箱")
    password: str = Field(..., description="钱迹登录密码明文，仅用于换取 token")


class BillPatch(BaseModel):
    """只允许改这些字段；写错字段名会直接 422，值越界也会被拦下。"""

    model_config = ConfigDict(extra="forbid")

    money: float | None = Field(None, gt=0, description="金额，必须大于 0")
    type: int | None = Field(None, ge=0, le=11, description="0支出 1收入 2转账 3不计入 4/6/7/9/10/11 借贷")
    cateid: int | None = Field(None, description="分类 ID")
    assetid: int | None = Field(None, description="资产 ID")
    target_asset_id: int | None = Field(None, description="转账目标资产 ID")
    remark: str | None = Field(None, max_length=500, description="备注，最长 500 字")
    book_id: int | None = Field(None, description="账本 ID")
    bill_time: str | int | None = Field(None, description="账单时间：YYYY-MM-DD / YYYY-MM-DD HH:MM:SS / 秒级时间戳")
    tags: list[str] | None = Field(None, max_length=20, description="标签名称列表（最多 20 个），传 [] 清空")
    # 也允许放在 body 里（和批量接口一致），会被单独拎出来，不会当成账单字段
    dry_run: bool | None = Field(None, description="true 只预览不提交；等价于 ?dry_run=true")


class BatchBody(BaseModel):
    """批量修改体。

    extra="forbid"：写错字段名要报错，不能被静默忽略——
    否则 {"ids": […], "patch": {…}, "dry_run": true} 这种写法会直接真改数据。
    """

    model_config = ConfigDict(extra="forbid")

    ids: list[str] = Field(..., description="账单 ID 列表，字符串形式，最多 200 条")
    patch: BillPatch
    dry_run: bool | None = Field(None, description="true 只预览不提交；等价于 ?dry_run=true")


class RawBody(BaseModel):
    params: dict[str, Any] = Field(default_factory=dict)


class BillCreate(BaseModel):
    """新增账单。

    cateid / assetid 既可以传 ID，也可以传名称（按名字自动在该账本内解析），
    这样 AI 不用先去 meta 里翻 ID。
    """

    model_config = ConfigDict(extra="forbid")

    money: float = Field(..., gt=0, description="金额，必须大于 0")
    cateid: str | int = Field(..., description="分类 ID 或名称（会自动校验属于目标账本）")
    assetid: str | int = Field(..., description="资产 ID 或名称")
    type: int = Field(0, ge=0, le=11, description="0支出 1收入 2转账 3不计入")
    book_id: int | None = Field(None, description="账本 ID，默认 -1（日常账本）")
    bill_time: str | int | None = Field(None, description="账单时间，默认现在")
    remark: str = Field("", max_length=500, description="备注，最长 500 字")
    tags: list[str] | None = Field(None, max_length=20, description="标签名列表")
    images: list[str] | None = Field(None, description="凭证图片 key 列表")
    id: str | None = Field(None, description="指定账单 ID；不填自动生成 19 位")
    dry_run: bool | None = Field(None, description="true 只预览；等价于 ?dry_run=true")


class BatchCreateBody(BaseModel):
    """批量新增。extra=forbid，字段写错直接 422。"""

    model_config = ConfigDict(extra="forbid")

    items: list[BillCreate] = Field(..., description="账单列表，最多 200 条")
    dry_run: bool | None = Field(None, description="true 只预览")


class BatchDeleteBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ids: list[str] = Field(..., description="要删除的账单 ID 列表，最多 200 条")
    dry_run: bool | None = Field(None, description="true 只预览")


class AiMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: str = Field(..., description="user / assistant")
    content: str = Field(..., max_length=8000)


class AiModelBody(BaseModel):
    """切换默认模型：记到服务端，下次任何设备打开都沿用。"""

    model_config = ConfigDict(extra="forbid")

    model: str = Field(..., min_length=1, max_length=64, description="模型 id，如 deepseek-v4.1-flash")


class AiChatBody(BaseModel):
    """AI 对话请求体。

    messages 只传「user / assistant」两类，system 由服务端拼（含知识库摘要）。
    """

    model_config = ConfigDict(extra="forbid")

    messages: list[AiMessage] = Field(..., description="按时间正序的对话历史，最后一条是用户")
    model: str | None = Field(None, description="模型 id，默认服务端配置")
    conversation_id: str | None = Field(None, max_length=64, description="会话 id，不传则自动生成")
    persist: bool = Field(True, description="是否写入本地会话历史")


# ---------------- 异常 ----------------


@app.exception_handler(QianjiError)
def _qianji_error_handler(_request, exc: QianjiError):
    status = 401 if exc.ec == 8888 else (500 if exc.ec == 400404 else 502)
    return JSONResponse(status_code=status, content={"ok": False, "ec": exc.ec, "em": exc.em, "data": exc.data})


@app.exception_handler(Exception)
def _unhandled_handler(_request, exc: Exception):
    logger.exception("未处理异常: %s", exc)
    return JSONResponse(status_code=500, content={"ok": False, "error": f"服务内部错误: {exc}"})


@app.exception_handler(StarletteHTTPException)
def _http_handler(_request, exc: StarletteHTTPException):
    # 统一错误外形：所有错误都带 ok/error，detail 保留原始信息
    return JSONResponse(
        status_code=exc.status_code,
        content={"ok": False, "error": exc.detail, "detail": exc.detail},
    )


@app.exception_handler(RequestValidationError)
def _validation_handler(_request, exc: RequestValidationError):
    first = exc.errors()[0] if exc.errors() else {}
    msg = first.get("msg", "参数校验失败")
    loc = ".".join(str(x) for x in first.get("loc", []) if x != "body")
    return JSONResponse(
        status_code=422,
        content={"ok": False, "error": f"{loc}: {msg}" if loc else msg, "detail": exc.errors()},
    )


@app.exception_handler(LookupError)
def _lookup_handler(_request, exc: LookupError):
    return JSONResponse(status_code=404, content={"ok": False, "error": str(exc)})


@app.exception_handler(ValueError)
def _value_handler(_request, exc: ValueError):
    return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})


# ---------------- 页面 ----------------

_NO_CACHE = {"Cache-Control": "no-store"}


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC_DIR / "index.html", headers=_NO_CACHE)


@app.get("/ai", include_in_schema=False)
def ai_guide():
    """给 AI / Agent 的接入指南（由 docs/AI接入指南.md 生成）。"""
    return FileResponse(STATIC_DIR / "ai.html", headers=_NO_CACHE)


@app.get("/api", include_in_schema=False)
def api_docs():
    return FileResponse(STATIC_DIR / "api.html", headers=_NO_CACHE)


@app.get("/ui", include_in_schema=False)
def ui_alias():
    return FileResponse(STATIC_DIR / "index.html", headers=_NO_CACHE)


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return Response(status_code=204)


@app.get("/livez", include_in_schema=False)
def livez():
    """容器存活性探针：不要求认证，也不依赖上游，只证明进程还能响应。"""
    return {"ok": True, "service": "qianji-api", "version": app.version}


# ---------------- v1: 基础 ----------------

V1 = "/api/v1"


@app.get(f"{V1}/health", tags=["基础"], summary="健康检查与登录态", dependencies=[Auth])
def health():
    svc = get_service()
    cred = svc.store.get_credential() or {}
    return {
        "ok": True,
        "logged_in": bool(cred.get("utoken")),
        "email": cred.get("email"),
        "uid": cred.get("uid"),
        "devid": cred.get("devid"),
        "cached_bills": svc.store.count_bills(),
        "last_sync_at": svc.store.latest_synced_at(),
        "cache_ttl": svc.cache_ttl,
        "offline_ready": svc.offline_ready(),
    }


@app.get(f"{V1}/meta", tags=["基础"], summary="账本/资产/分类/类型枚举", dependencies=[Auth])
def meta(refresh: bool = Query(False, description="true 绕过 10 分钟缓存重新拉取")):
    data = get_service().meta(refresh=refresh)
    return {"ok": True, **data}


@app.post(f"{V1}/sync", tags=["基础"], summary="同步账单", dependencies=[Auth])
def sync_v1(full: bool = Query(False, description="true 清空水印做全量")):
    return {"ok": True, **get_service().sync(full=full)}


@app.post(f"{V1}/auth/login", tags=["基础"], summary="账号密码登录换取 token", dependencies=[Auth])
def login_v1(body: LoginBody):
    return {"ok": True, **get_service().login(body.email, body.password)}


@app.post(f"{V1}/auth/logout", tags=["基础"], summary="登出并清空本地凭据", dependencies=[Auth])
def logout_v1(full: bool = Query(True, description="true 清空全部凭据（回到未登录）；false 只清 token")):
    return {"ok": True, **get_service().logout(full=full)}


@app.post(f"{V1}/auth/session", tags=["基础"], summary="用访问密钥换取浏览器 Cookie", dependencies=[Auth])
def create_session(response: Response):
    """把访问密钥写进 HttpOnly Cookie。

    浏览器的 <img> / 下载链接带不上自定义请求头，靠这个 Cookie 才能正常取图。
    """
    if not API_KEY:
        return {"ok": True, "cookie": False, "note": "服务未设置 QIANJI_API_KEY，无需 Cookie"}
    response.set_cookie(
        key="qj_key",
        value=API_KEY,
        max_age=7 * 86400,
        httponly=True,
        samesite="lax",
        path="/",
    )
    return {"ok": True, "cookie": True, "expires_in": 7 * 86400}


@app.delete(f"{V1}/auth/session", tags=["基础"], summary="清除访问密钥 Cookie", dependencies=[Auth])
def delete_session(response: Response):
    response.delete_cookie("qj_key", path="/")
    return {"ok": True, "cleared": True}


# ---------------- v1: 账单查询 ----------------



def _parse_ids(raw: str | None) -> list[int] | None:
    """把 "1,2,3" 解析成 [1,2,3]；空值返回 None。"""
    if not raw:
        return None
    out: list[int] = []
    for part in str(raw).replace(" ", "").split(","):
        if not part:
            continue
        try:
            out.append(int(part))
        except ValueError:
            raise HTTPException(status_code=400, detail=f"cateids 里有非数字：{part}") from None
    return out or None


@app.get(f"{V1}/bills", tags=["账单查询"], summary="账单列表（多条件筛选 + 排序 + 分页）", dependencies=[Auth])
def bills_v1(
    q: str | None = Query(None, description="关键词，匹配备注"),
    since: str | None = Query(None, description="起始时间 YYYY-MM-DD 或秒级时间戳"),
    until: str | None = Query(None, description="结束时间 YYYY-MM-DD 或秒级时间戳"),
    book_id: int | None = Query(None, description="账本 ID，-1 为日常账本"),
    type: int | None = Query(None, alias="type", description="0支出 1收入 2转账 3不计入"),
    cateid: int | None = Query(None, description="分类 ID"),
    cateids: str | None = Query(None, description="分类 ID 列表（逗号分隔）；跨账本同名分类可一次传多个"),
    assetid: int | None = Query(None, description="资产 ID（含转账双方）"),
    tag: str | None = Query(None, description="标签名"),
    min_amount: float | None = Query(None, description="金额下限（按绝对值）"),
    max_amount: float | None = Query(None, description="金额上限（按绝对值）"),
    order: str = Query("time_desc", pattern="^(time_desc|time_asc|amount_desc|amount_asc|updated_desc)$"),
    limit: int = Query(50, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    refresh: bool = Query(False, description="true 先同步再查"),
    fields: str | None = Query(None, description="逗号分隔，只返回这些字段（给 AI 省 token）"),
):
    result = get_service().list_bills(
        q=q,
        since=since,
        until=until,
        book_id=book_id,
        bill_type=type,
        cateid=cateid,
        cateids=_parse_ids(cateids),
        assetid=assetid,
        tag=tag,
        min_amount=min_amount,
        max_amount=max_amount,
        order=order,
        limit=limit,
        offset=offset,
        refresh=refresh,
    )
    if fields:
        keys = [f.strip() for f in fields.split(",") if f.strip()]
        if keys:
            unknown = [k for k in keys if k not in BILL_FIELD_KEYS]
            if unknown:
                raise HTTPException(status_code=400, detail=f"fields 里有未知字段: {unknown}")
            result["items"] = [{k: it.get(k) for k in keys} for it in result["items"]]
            result["fields"] = keys
    return {"ok": True, **result}


@app.get(f"{V1}/bills/latest", tags=["账单查询"], summary="最新账单", dependencies=[Auth])
def bills_latest_v1(limit: int = Query(20, ge=1, le=200), refresh: bool = Query(False)):
    result = get_service().list_bills(limit=limit, offset=0, order="time_desc", refresh=refresh)
    return {"ok": True, "count": len(result["items"]), "items": result["items"]}


@app.get(f"{V1}/bills/{{bill_id}}", tags=["账单查询"], summary="账单详情", dependencies=[Auth])
def bill_detail_v1(bill_id: str):
    svc = get_service()
    svc.refresh_if_stale()
    raw = svc.store.get_raw(bill_id)
    if raw is None:
        svc.sync(full=True)
        raw = svc.store.get_raw(bill_id)
    if raw is None:
        raise HTTPException(status_code=404, detail=f"账单 {bill_id} 不存在")
    return {"ok": True, "item": raw}


# ---------------- 图片 ----------------


@app.get(
    f"{V1}/bills/{{bill_id}}/images",
    tags=["图片"],
    summary="账单图片清单（三种尺寸直链）",
    dependencies=[Auth],
)
def bill_images(bill_id: str, style: str = Query("small", description="small / medium / origin")):
    return {"ok": True, **get_service().bill_images(bill_id, style)}


@app.get(
    f"{V1}/image/{{key}}",
    tags=["图片"],
    summary="图片代理（带本地缓存，可直接放进 img src）",
    dependencies=[Auth],
    response_class=Response,
)
def image_proxy(key: str, style: str = Query("small", description="small / medium / origin")):
    try:
        data, source = get_service().image_bytes(key, style)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ImageError as exc:
        # 上游 404 说明 key 不存在；其余（超时/连接失败/401）才是 502
        code = 404 if exc.status == 404 else 502
        raise HTTPException(status_code=code, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    if not data:
        raise HTTPException(status_code=404, detail="图片为空")
    # 设了访问密钥时不要被共享缓存留存
    cache_control = "private, max-age=86400" if API_KEY else "public, max-age=86400"
    return Response(
        content=data,
        media_type="image/webp",
        headers={
            "Cache-Control": cache_control,
            "X-Image-Source": source,
        },
    )


@app.get(f"{V1}/images/cache", tags=["图片"], summary="图片缓存状态", dependencies=[Auth])
def image_cache_stats():
    return {"ok": True, **get_service().image_cache_stats()}


@app.delete(f"{V1}/images/cache", tags=["图片"], summary="清空图片缓存", dependencies=[Auth])
def image_cache_purge():
    return {"ok": True, **get_service().purge_image_cache()}


@app.get(f"{V1}/digest", tags=["统计"], summary="给 AI 的一页摘要", dependencies=[Auth])
def digest(
    q: str | None = Query(None),
    since: str | None = Query(None),
    until: str | None = Query(None),
    book_id: int | None = Query(None),
    type: int | None = Query(None),
    cateid: int | None = Query(None),
    cateids: str | None = Query(None, description="分类 ID 列表（逗号分隔）"),
    assetid: int | None = Query(None),
    tag: str | None = Query(None),
    min_amount: float | None = Query(None),
    max_amount: float | None = Query(None),
    limit: int = Query(10, ge=1, le=100, description="最近 N 条"),
    refresh: bool = Query(False),
):
    return {
        "ok": True,
        **get_service().digest(
            q=q,
            since=since,
            until=until,
            book_id=book_id,
            bill_type=type,
            cateid=cateid,
            cateids=_parse_ids(cateids),
            assetid=assetid,
            tag=tag,
            min_amount=min_amount,
            max_amount=max_amount,
            limit=limit,
            refresh=refresh,
        ),
    }


@app.get(
    f"{V1}/compare",
    tags=["统计"],
    summary="本期 vs 上期对比（环比）",
    dependencies=[Auth],
)
def compare(
    since: str = Query(..., description="本期开始，YYYY-MM-DD 或时间戳"),
    until: str = Query(..., description="本期结束"),
    book_id: int | None = Query(None, description="只看某个账本"),
):
    """自动取紧邻的等长上一段做对比，省得调用方自己算时间窗口。"""
    try:
        return {"ok": True, **get_service().compare(since, until, book_id=book_id)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ---------------- v1: 统计 ----------------


@app.get(f"{V1}/stats/overview", tags=["统计"], summary="总览：本月/本年/累计 + 资产总额", dependencies=[Auth])
def stats_overview(
    refresh: bool = Query(False),
    book_id: int | None = Query(None, description="只看某个账本（不传=全部）"),
):
    return {"ok": True, **get_service().stats_overview(refresh=refresh, book_id=book_id)}


@app.get(f"{V1}/stats/monthly", tags=["统计"], summary="某月汇总（含分类与每日明细）", dependencies=[Auth])
def stats_monthly(
    month: str | None = Query(None, description="YYYY-MM，默认当月"),
    refresh: bool = Query(False),
):
    return {"ok": True, **get_service().stats_monthly(month=month, refresh=refresh)}


@app.get(f"{V1}/stats/by-category", tags=["统计"], summary="按分类聚合", dependencies=[Auth])
def stats_by_category(
    since: str | None = Query(None),
    until: str | None = Query(None),
    book_id: int | None = Query(None),
    refresh: bool = Query(False),
):
    return {"ok": True, **get_service().stats_by_category(since, until, book_id, refresh)}


@app.get(f"{V1}/stats/by-asset", tags=["统计"], summary="按资产聚合", dependencies=[Auth])
def stats_by_asset(
    since: str | None = Query(None),
    until: str | None = Query(None),
    book_id: int | None = Query(None),
    refresh: bool = Query(False),
):
    return {"ok": True, **get_service().stats_by_asset(since, until, book_id, refresh)}


@app.get(f"{V1}/stats/by-tag", tags=["统计"], summary="按标签聚合", dependencies=[Auth])
def stats_by_tag(
    since: str | None = Query(None),
    until: str | None = Query(None),
    book_id: int | None = Query(None),
    refresh: bool = Query(False),
):
    return {"ok": True, **get_service().stats_by_tag(since, until, book_id, refresh)}


@app.get(f"{V1}/stats/daily", tags=["统计"], summary="按天聚合", dependencies=[Auth])
def stats_daily(
    since: str | None = Query(None),
    until: str | None = Query(None),
    book_id: int | None = Query(None),
    refresh: bool = Query(False),
):
    return {"ok": True, **get_service().stats_daily(since, until, book_id, refresh)}


@app.get(f"{V1}/stats/trend", tags=["统计"], summary="月度趋势", dependencies=[Auth])
def stats_trend(
    months: int = Query(12, ge=1, le=120, description="返回最近几个月"),
    book_id: int | None = Query(None, description="只看某个账本"),
    refresh: bool = Query(False),
):
    return {"ok": True, **get_service().stats_trend(months=months, refresh=refresh, book_id=book_id)}


@app.get(f"{V1}/stats/weekday", tags=["统计"], summary="按星期分布", dependencies=[Auth])
def stats_weekday(
    refresh: bool = Query(False),
    book_id: int | None = Query(None, description="只看某个账本"),
):
    return {"ok": True, **get_service().stats_weekday(refresh=refresh, book_id=book_id)}


@app.get(f"{V1}/stats/insights", tags=["统计"], summary="记账洞察：连续天数/环比/日均/最大单笔/异常支出", dependencies=[Auth])
def stats_insights(
    refresh: bool = Query(False),
    book_id: int | None = Query(None, description="只看某个账本"),
):
    return {"ok": True, **get_service().stats_insights(refresh=refresh, book_id=book_id)}


@app.get(f"{V1}/stats/filtered", tags=["统计"], summary="当前筛选条件下的收支小结", dependencies=[Auth])
def stats_filtered(
    q: str | None = Query(None),
    since: str | None = Query(None),
    until: str | None = Query(None),
    book_id: int | None = Query(None),
    type: int | None = Query(None),
    cateid: int | None = Query(None),
    cateids: str | None = Query(None, description="分类 ID 列表（逗号分隔）"),
    assetid: int | None = Query(None),
    tag: str | None = Query(None),
    min_amount: float | None = Query(None),
    max_amount: float | None = Query(None),
    refresh: bool = Query(False),
):
    return {
        "ok": True,
        **get_service().filtered_summary(
            q=q,
            since=since,
            until=until,
            book_id=book_id,
            bill_type=type,
            cateid=cateid,
            cateids=_parse_ids(cateids),
            assetid=assetid,
            tag=tag,
            min_amount=min_amount,
            max_amount=max_amount,
            refresh=refresh,
        ),
    }


# ---------------- v1: 元数据列表 ----------------


@app.get(f"{V1}/books", tags=["元数据"], summary="账本列表", dependencies=[Auth])
def books_v1():
    return {"ok": True, "items": get_service().books()}


@app.get(f"{V1}/assets", tags=["元数据"], summary="资产列表（含各资产余额）", dependencies=[Auth])
def assets_v1():
    return {"ok": True, "items": get_service().assets()}


@app.get(f"{V1}/budget", tags=["统计"], summary="预算执行情况（额度 vs 实际支出）", dependencies=[Auth])
def budget_v1(
    year: int | None = Query(None, description="年份，默认今年"),
    month: int | None = Query(None, ge=1, le=12, description="月份 1–12，默认本月"),
    book_id: int | None = Query(None, description="只看某个账本"),
):
    """预算额度与实际支出的对比。

    预算数据来自客户端库导入（`import-local` 会一起带上），已用金额用本地账单实时算。
    """
    try:
        return {"ok": True, **get_service().budgets(year=year, month=month, book_id=book_id)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get(f"{V1}/budget/months", tags=["统计"], summary="哪些月份设过预算", dependencies=[Auth])
def budget_months_v1():
    return {"ok": True, **get_service().budget_months()}


@app.get(
    f"{V1}/options",
    tags=["元数据"],
    summary="新增账单的可选项（按账本组织好的分类与资产）",
    dependencies=[Auth],
)
def options_v1(book_id: int | None = Query(None, description="账本 ID，默认 -1 日常账本")):
    """给 AI 用的入口：直接拿到「这个账本能用哪些分类和资产」，不用自己过滤 meta。"""
    return {"ok": True, **get_service().options(book_id=book_id)}


@app.get(f"{V1}/balance", tags=["统计"], summary="资产负债表（资产/负债/净资产）", dependencies=[Auth])
def balance_v1():
    """按 type 区分资金账户与信用账户，并尊重 incount（是否计入总资产）。

    以前 assets_total 只是把 money 直接相加，被排除的账户也算进去、负债和资产混在一起。
    """
    return {"ok": True, **get_service().balance()}


@app.get(f"{V1}/categories", tags=["元数据"], summary="分类列表", dependencies=[Auth])
def categories_v1():
    return {"ok": True, "items": get_service().categories()}


@app.get(f"{V1}/tags", tags=["元数据"], summary="标签列表（从账单里聚合）", dependencies=[Auth])
def tags_v1():
    return {"ok": True, "items": get_service().tags()}


# ---------------- v1: 修改 ----------------


@app.post(f"{V1}/bills", tags=["账单新增"], summary="新增一笔账单", dependencies=[Auth])
def create_bill_v1(
    response: Response,
    body: BillCreate,
    dry_run: bool = Query(False, description="true 只预览将提交的内容，不写上游"),
    idempotency_key: str | None = Header(
        None, alias="Idempotency-Key",
        description="同一 key 24h 内只创建一次；网络重试或连点不会产生重复账单",
    ),
):
    data = body.model_dump(exclude_unset=True, exclude_none=True)
    body_dry = bool(data.pop("dry_run", None))
    use_dry = dry_run or body_dry
    try:
        result = get_service().create_bill(
            data, dry_run=use_dry, idempotency_key=idempotency_key
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    # 预览没有创建资源，不该回 201；幂等重放也没有新建，回 200
    if not use_dry and not result.get("idempotent_replay"):
        response.status_code = 201
    return {"ok": True, **result}


@app.post(f"{V1}/bills/batch-create", tags=["账单新增"], summary="批量新增账单", dependencies=[Auth])
def batch_create_v1(
    body: BatchCreateBody,
    dry_run: bool = Query(False, description="true 只预览"),
):
    items = []
    for it in body.items:
        d = it.model_dump(exclude_unset=True, exclude_none=True)
        d.pop("dry_run", None)
        items.append(d)
    try:
        return {"ok": True, **get_service().batch_create(items, dry_run=dry_run or bool(body.dry_run))}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete(f"{V1}/bills/{{bill_id}}", tags=["账单新增"], summary="删除一笔账单", dependencies=[Auth])
def delete_bill_v1(
    bill_id: str,
    dry_run: bool = Query(False, description="true 只预览要删的内容"),
):
    try:
        return {"ok": True, **get_service().delete_bill(bill_id, dry_run=dry_run)}
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post(f"{V1}/bills/batch-delete", tags=["账单新增"], summary="批量删除账单", dependencies=[Auth])
def batch_delete_v1(
    body: BatchDeleteBody,
    dry_run: bool = Query(False, description="true 只预览"),
):
    try:
        return {"ok": True, **get_service().batch_delete(body.ids, dry_run=dry_run or bool(body.dry_run))}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post(
    f"{V1}/bills/{{bill_id}}/restore",
    tags=["账单新增"],
    summary="恢复被删除的账单（从删除审计重建）",
    dependencies=[Auth],
)
def restore_bill_v1(bill_id: str, dry_run: bool = Query(False)):
    try:
        return {"ok": True, **get_service().undo_delete(bill_id, dry_run=dry_run)}
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.patch(f"{V1}/bills/{{bill_id}}", tags=["账单修改"], summary="修改单笔账单（只传要改的字段）", dependencies=[Auth])
def patch_bill(
    bill_id: str,
    body: BillPatch,
    dry_run: bool = Query(False, description="true 只返回改完会变成什么，不提交上游"),
):
    patch = body.model_dump(exclude_unset=True, exclude_none=True)
    body_dry = bool(patch.pop("dry_run", None))
    if not patch:
        raise HTTPException(status_code=400, detail="没有提供任何可改字段")
    return {"ok": True, **get_service().update_bill(bill_id, patch, dry_run=dry_run or body_dry)}


@app.post(f"{V1}/bills/batch", tags=["账单修改"], summary="批量修改（同一组字段）", dependencies=[Auth])
def batch_patch(
    body: BatchBody,
    dry_run: bool = Query(False, description="true 只预览不提交"),
):
    patch = body.patch.model_dump(exclude_unset=True, exclude_none=True)
    patch_dry = bool(patch.pop("dry_run", None))   # patch 里混进来的 dry_run 不算要改的字段
    if not patch:
        raise HTTPException(status_code=400, detail="没有提供任何可改字段")
    use_dry = dry_run or body.dry_run or patch_dry
    return {"ok": True, **get_service().batch_update(body.ids, patch, dry_run=use_dry)}


@app.post(
    f"{V1}/bills/{{bill_id}}/undo",
    tags=["账单修改"],
    summary="回滚这笔账单的上一次修改",
    dependencies=[Auth],
)
def undo_bill(bill_id: str, dry_run: bool = Query(False, description="true 只预览")):
    return {"ok": True, **get_service().undo_bill(bill_id, dry_run=dry_run)}


@app.get(f"{V1}/audit", tags=["账单修改"], summary="修改审计日志（可回滚依据）", dependencies=[Auth])
def audit_log(
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    bill_id: str | None = Query(None, description="只看某笔账单"),
):
    return {"ok": True, **get_service().audit_log(limit=limit, offset=offset, bill_id=bill_id)}


# ---------------- v1: 运维 ----------------


@app.post(f"{V1}/import/local", tags=["运维"], summary="从本机客户端库离线导入账单", dependencies=[Auth])
def import_local(path: str | None = Query(None, description="客户端 sqlite 路径，缺省用 QIANJI_CLIENT_DB 或系统默认位置")):
    """没有在线登录时也能把历史账单灌进来（只读到客户端上次同步的快照）。"""
    try:
        return {"ok": True, **get_service().import_local(path)}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post(f"{V1}/backup", tags=["运维"], summary="立即备份账单库", dependencies=[Auth])
def backup_now():
    return {"ok": True, **get_service().backup_now()}


@app.get(f"{V1}/backup", tags=["运维"], summary="备份列表", dependencies=[Auth])
def backup_list():
    return {"ok": True, **get_service().backups()}


@app.post(f"{V1}/backup/{{name}}/restore", tags=["运维"], summary="从备份恢复（危险，需 confirm=true）", dependencies=[Auth])
def backup_restore(name: str, confirm: bool = Query(False, description="必须显式传 true")):
    if not confirm:
        raise HTTPException(status_code=400, detail="恢复会覆盖当前账单库，请带 confirm=true 再调用")
    return {"ok": True, **get_service().restore_backup(name)}


# ---------------- v1: 导出与透传 ----------------


EXPORT_FORMATS = {
    "csv": ("text/csv; charset=utf-8", "csv"),
    "json": ("application/json; charset=utf-8", "json"),
    "jsonl": ("application/x-ndjson; charset=utf-8", "jsonl"),
    "md": ("text/markdown; charset=utf-8", "md"),
}


def _export_payload(fmt: str, rows: list[dict[str, Any]], meta: dict[str, Any], title: str, total: int | None = None) -> str:
    """把导出行渲染成指定格式。全部返回文本，便于直接落文件或喂给模型。"""
    truncated = total is not None and total > len(rows)

    if fmt == "json":
        payload: dict[str, Any] = {
            "title": title,
            "exported_at": _now_iso(),
            "count": len(rows),
            "items": rows,
        }
        if total is not None:
            payload["total"] = total
            payload["truncated"] = truncated
        return json.dumps(payload, ensure_ascii=False, indent=2)

    if fmt == "jsonl":
        return "\n".join(json.dumps(r, ensure_ascii=False) for r in rows)

    if fmt == "md":
        buf = io.StringIO()
        buf.write(f"# {title}\n\n")
        buf.write(f"> 导出时间：{_now_iso()}　共 {len(rows)} 条\n\n")
        if truncated:
            buf.write(f"> ⚠️ 共 {total} 条，本次只导出前 {len(rows)} 条（调大 limit 或缩小时间范围）\n\n")
        total_out = sum(r["money"] for r in rows if r["type"] == 0)
        total_in = sum(r["money"] for r in rows if r["type"] == 1)
        buf.write(f"- 支出合计：{total_out:.2f}\n- 收入合计：{total_in:.2f}\n- 净额：{total_in - total_out:.2f}\n\n")
        buf.write("| 时间 | 类型 | 金额 | 分类 | 资产 | 备注 | 标签 |\n")
        buf.write("| --- | --- | ---: | --- | --- | --- | --- |\n")
        for r in rows:
            remark = (r["remark"] or "").replace("|", "\\|").replace("\n", " ")
            buf.write(
                f"| {r['date']} | {r['type_name']} | {r['money']:.2f} | {r['category']} | "
                f"{r['asset']} | {remark} | {' '.join(r['tags'])} |\n"
            )
        return buf.getvalue()

    # csv（默认，带 BOM 让 Excel 正确识别 UTF-8）
    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf)
    writer.writerow(["时间", "类型", "金额", "分类", "资产", "备注", "账本", "标签", "图片数", "账单ID"])
    for r in rows:
        writer.writerow(
            [
                r["date"],
                r["type_name"],
                f"{r['money']:.2f}",
                r["category"],
                r["asset"],
                r["remark"],
                r["book"],
                " ".join(r["tags"]),
                len(r["images"]),
                r["id"],
            ]
        )
    return buf.getvalue()


@app.get(
    f"{V1}/export",
    tags=["导出"],
    summary="按筛选条件导出（csv / json / jsonl / md）",
    dependencies=[Auth],
)
def export_bills(
    format: str = Query("csv", pattern="^(csv|json|jsonl|md)$", description="导出格式"),
    q: str | None = Query(None),
    since: str | None = Query(None),
    until: str | None = Query(None),
    book_id: int | None = Query(None),
    type: int | None = Query(None),
    cateid: int | None = Query(None),
    assetid: int | None = Query(None),
    tag: str | None = Query(None),
    min_amount: float | None = Query(None),
    max_amount: float | None = Query(None),
    order: str = Query("time_desc", pattern="^(time_desc|time_asc|amount_desc|amount_asc|updated_desc)$"),
    limit: int = Query(5000, ge=1, le=50000),
    refresh: bool = Query(False),
    download: bool = Query(False, description="true 时作为附件下载，false 直接返回文本"),
):
    svc = get_service()
    rows = svc.export_rows(
        q=q,
        since=since,
        until=until,
        book_id=book_id,
        bill_type=type,
        cateid=cateid,
        assetid=assetid,
        tag=tag,
        min_amount=min_amount,
        max_amount=max_amount,
        order=order,
        limit=limit,
        refresh=refresh,
    )
    title = _export_title(since, until)
    # 复用 list_bills 的 total，用于判断是否被 limit 截断
    total = svc.list_bills(
        q=q,
        since=since,
        until=until,
        book_id=book_id,
        bill_type=type,
        cateid=cateid,
        assetid=assetid,
        tag=tag,
        min_amount=min_amount,
        max_amount=max_amount,
        limit=1,
        offset=0,
    )["total"]
    body = _export_payload(format, rows, svc.meta(), title, total=total)
    media_type, ext = EXPORT_FORMATS[format]
    headers = {"X-Total-Count": str(total)}
    if total > len(rows):
        # CSV 里没有地方写提示，用响应头告诉调用方被截断了
        headers["X-Result-Truncated"] = "true"
    if download:
        fname = f"qianji-bills-{_stamp()}.{ext}"
        headers["Content-Disposition"] = f'attachment; filename="{fname}"'
    return Response(content=body, media_type=media_type, headers=headers)


@app.get(f"{V1}/export/csv", tags=["导出"], summary="[兼容] 导出 CSV", dependencies=[Auth], deprecated=True)
def export_csv_legacy(
    q: str | None = Query(None),
    since: str | None = Query(None),
    until: str | None = Query(None),
    book_id: int | None = Query(None),
    type: int | None = Query(None),
    cateid: int | None = Query(None),
    assetid: int | None = Query(None),
    tag: str | None = Query(None),
    limit: int = Query(5000, ge=1, le=50000),
):
    rows = get_service().export_rows(
        q=q, since=since, until=until, book_id=book_id, bill_type=type,
        cateid=cateid, cateids=_parse_ids(cateids), assetid=assetid, tag=tag, limit=limit,
    )
    body = _export_payload("csv", rows, get_service().meta(), _export_title(since, until))
    return Response(
        content=body,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="qianji-bills.csv"'},
    )


def _stamp() -> str:
    return datetime.now(CN_TZ).strftime("%Y%m%d-%H%M%S")


def _now_iso() -> str:
    return datetime.now(CN_TZ).strftime("%Y-%m-%d %H:%M:%S%z")


def _export_title(since: Any, until: Any) -> str:
    if since or until:
        return f"钱迹账单 {since or '最早'} ~ {until or '现在'}"
    return "钱迹账单（全部）"


@app.post(f"{V1}/raw/{{ctrl}}/{{act}}", tags=["透传"], summary="调用任意上游接口", dependencies=[Auth])
def raw_call(ctrl: str, act: str, body: RawBody | None = None):
    params = (body.params if body else {}) or {}
    return {"ok": True, "result": get_service().call(ctrl, act, params)}


# ---------------- 兼容旧路径（上一版接口，保留避免破坏已有脚本） ----------------


@app.get("/bills", tags=["兼容"], summary="[旧] 账单列表", dependencies=[Auth], deprecated=True)
def legacy_bills(
    since: str | None = None,
    until: str | None = None,
    book_id: int | None = None,
    limit: int = 50,
    offset: int = 0,
    refresh: bool = False,
    order: str = "time_desc",
):
    if order == "desc":
        order = "time_desc"
    elif order == "asc":
        order = "time_asc"
    result = get_service().list_bills(
        since=since, until=until, book_id=book_id, limit=limit, offset=offset, refresh=refresh, order=order
    )
    return {"ok": True, "count": len(result["items"]), "items": result["items"]}


@app.get("/bills/latest", tags=["兼容"], summary="[旧] 最新账单", dependencies=[Auth], deprecated=True)
def legacy_latest(limit: int = 20, refresh: bool = False):
    return bills_latest_v1(limit=limit, refresh=refresh)


@app.post("/sync", tags=["兼容"], summary="[旧] 同步", dependencies=[Auth], deprecated=True)
def legacy_sync(full: bool = Query(False)):
    return {"ok": True, **get_service().sync(full=full)}


@app.get("/health", tags=["兼容"], summary="[旧] 健康检查", dependencies=[Auth], deprecated=True)
def legacy_health():
    return health()


@app.get("/summary", tags=["兼容"], summary="[旧] 月度汇总", dependencies=[Auth], deprecated=True)
def legacy_summary(month: str | None = None, refresh: bool = False):
    return {"ok": True, **get_service().stats_monthly(month=month, refresh=refresh)}


@app.get("/books", tags=["兼容"], summary="[旧] 账本", dependencies=[Auth], deprecated=True)
def legacy_books():
    return books_v1()


@app.get("/assets", tags=["兼容"], summary="[旧] 资产", dependencies=[Auth], deprecated=True)
def legacy_assets():
    return assets_v1()


@app.get("/categories", tags=["兼容"], summary="[旧] 分类", dependencies=[Auth], deprecated=True)
def legacy_categories():
    return categories_v1()


@app.post("/api/{ctrl}/{act}", include_in_schema=False, dependencies=[Auth])
def legacy_raw(ctrl: str, act: str, body: RawBody | None = None):
    params = (body.params if body else {}) or {}
    return {"ok": True, "result": get_service().call(ctrl, act, params)}


# ---------------- v1: AI ----------------


@app.get(f"{V1}/ai/config", tags=["AI"], summary="AI 配置：模型列表、默认模型、是否配好密钥", dependencies=[Auth])
def ai_config():
    return {"ok": True, **get_ai().config()}


@app.post(f"{V1}/ai/model", tags=["AI"], summary="记住用户选择的模型（跨会话生效）", dependencies=[Auth])
def ai_set_model(body: AiModelBody):
    try:
        model = get_ai().set_preferred_model(body.model)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "model": model, "stored": True}


@app.get(f"{V1}/ai/usage", tags=["AI"], summary="中转站用量与余额（含本地 token 账）", dependencies=[Auth])
def ai_usage(refresh: bool = Query(False)):
    return {"ok": True, **get_ai().upstream_usage(refresh=refresh)}


@app.get(f"{V1}/ai/knowledge", tags=["AI"], summary="账单知识库快照（模型上下文的数据源）", dependencies=[Auth])
def ai_knowledge(refresh: bool = Query(False)):
    return {"ok": True, **get_ai().knowledge(refresh=refresh)}


@app.get(f"{V1}/ai/conversations", tags=["AI"], summary="历史会话列表", dependencies=[Auth])
def ai_conversations(limit: int = Query(30, ge=1, le=100)):
    return {"ok": True, "items": get_service().store.ai_conversations(limit=limit)}


@app.get(f"{V1}/ai/conversations/{{conversation_id}}", tags=["AI"], summary="某个会话的全部消息", dependencies=[Auth])
def ai_conversation(conversation_id: str):
    items = get_service().store.ai_messages(conversation_id)
    if not items:
        raise HTTPException(status_code=404, detail="会话不存在或已删除")
    return {"ok": True, "conversation_id": conversation_id, "items": items}


@app.delete(f"{V1}/ai/conversations/{{conversation_id}}", tags=["AI"], summary="删除一个会话", dependencies=[Auth])
def ai_conversation_delete(conversation_id: str):
    removed = get_service().store.ai_delete_conversation(conversation_id)
    return {"ok": True, "removed": removed}


def _sse(event: dict[str, Any]) -> str:
    kind = event.get("type") or "message"
    return f"event: {kind}\ndata: {json.dumps(event, ensure_ascii=False, default=str)}\n\n"


@app.post(f"{V1}/ai/chat", tags=["AI"], summary="AI 对话（SSE 流式，带工具调用）", dependencies=[Auth])
def ai_chat(body: AiChatBody):
    ai = get_ai()
    store = get_service().store
    conversation_id = body.conversation_id or f"c{uuid.uuid4().hex[:16]}"
    messages = [{"role": m.role, "content": m.content} for m in body.messages if m.content.strip()]
    if not messages:
        raise HTTPException(status_code=400, detail="messages 不能为空")
    last_user = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")

    if body.persist and last_user:
        try:
            store.ai_append_message(conversation_id, "user", last_user)
        except Exception:  # noqa: BLE001 - 历史写失败不影响这次回答
            logger.warning("写入 AI 会话失败", exc_info=True)

    def gen():
        text_parts: list[str] = []
        try:
            for event in ai.chat_stream(messages, model=body.model, conversation_id=conversation_id):
                if event.get("type") == "done":
                    text_parts.append(event.get("text") or "")
                yield _sse(event)
        except AiError as exc:
            yield _sse({"type": "error", "message": str(exc)})
        except Exception as exc:  # noqa: BLE001
            logger.exception("AI 对话异常")
            yield _sse({"type": "error", "message": f"服务内部错误: {exc}"})
        finally:
            text = "".join(text_parts).strip()
            if body.persist and text:
                try:
                    store.ai_append_message(
                        conversation_id,
                        "assistant",
                        text,
                        {"model": body.model or ai.default_model},
                    )
                except Exception:  # noqa: BLE001
                    logger.warning("写入 AI 回答失败", exc_info=True)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


# ---------------- 静态资源 ----------------
# 页面拆成 index.html + /assets/*（css/js），方便维护；旧的单文件页面保留在 /legacy。
_ASSETS = (STATIC_DIR / "assets").resolve()


@app.get("/assets/{path:path}", include_in_schema=False)
def static_asset(path: str):
    target = (_ASSETS / path).resolve()
    if not str(target).startswith(str(_ASSETS)) or not target.is_file():
        raise HTTPException(status_code=404, detail="not found")
    suffix = target.suffix.lower()
    media = {
        ".css": "text/css; charset=utf-8",
        ".js": "application/javascript; charset=utf-8",
        ".svg": "image/svg+xml",
        ".png": "image/png",
        ".webp": "image/webp",
        ".woff2": "font/woff2",
        ".json": "application/json; charset=utf-8",
    }.get(suffix, "application/octet-stream")
    return FileResponse(target, media_type=media, headers={"Cache-Control": "no-cache"})


def main() -> None:
    import uvicorn

    log_dir = Path(DB_PATH).parent / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[
            logging.StreamHandler(),
            logging.FileHandler(log_dir / "app.log", encoding="utf-8"),
        ],
    )
    host = os.environ.get("QIANJI_HOST", "127.0.0.1")
    port = int(os.environ.get("QIANJI_PORT", "50011"))
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()










