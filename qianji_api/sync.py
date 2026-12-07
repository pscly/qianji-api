"""账单同步：复刻官方客户端的服务端驱动分页。

协议要点（实测 + 与上游一致）：
- 只有 syncv2/pull 一个读取入口，没有账单列表/按 ID 查询接口。
- 首页发 bookid=-1 / pageoffset=0 / pagesign=""，一次遍历所有账本。
- 后续页必须回传服务端返回的 bookid/pageoffset/pagesign，本地不自增。
- 响应里的 lasttimes 是增量水印，按账本分别保存。
"""

from __future__ import annotations

import logging
from typing import Any

from .client import AuthError, QianjiClient, QianjiError
from .store import Store

logger = logging.getLogger(__name__)

MAX_PAGES = 500


def sync_bills(
    client: QianjiClient,
    store: Store,
    *,
    utoken: str,
    uid: str,
    full: bool = False,
    max_pages: int = MAX_PAGES,
) -> dict[str, Any]:
    if full:
        store.reset_sync_state()
    last_times = store.get_sync_times() or {"-1": 0}

    cur_book = -1
    cur_offset = 0
    cur_sign = ""
    total_changed = 0
    total_deleted = 0
    pages = 0
    hasmore = False
    accumulated: dict[str, int] = {}

    for _ in range(max_pages):
        data = client.sync_pull(
            utoken=utoken,
            uid=uid,
            book_id=cur_book,
            last_times=last_times,
            page_offset=cur_offset,
            page_sign=cur_sign,
        )
        pages += 1

        changes = [b for b in (data.get("changes") or []) if isinstance(b, dict)]
        if changes:
            total_changed += store.upsert_bills(changes)
        deletes = data.get("deletes") or []
        if deletes:
            total_deleted += store.delete_bills(deletes)

        resp_times = data.get("lasttimes")
        if isinstance(resp_times, dict):
            for key, value in resp_times.items():
                try:
                    accumulated[str(key)] = int(value)
                except (TypeError, ValueError):
                    continue

        hasmore = bool(data.get("hasmore") or 0)
        if not hasmore:
            break
        cur_book = _as_int(data.get("bookid"), cur_book)
        cur_offset = _as_int(data.get("pageoffset"), cur_offset)
        cur_sign = str(data.get("pagesign") or "")

    truncated = hasmore
    if not truncated:
        for book, last_time in accumulated.items():
            try:
                store.set_sync_time(int(book), last_time)
            except ValueError:
                continue

    return {
        "pages": pages,
        "changed": total_changed,
        "deleted": total_deleted,
        "truncated": truncated,
        "watermarks": accumulated,
        "cached_total": store.count_bills(),
    }


def _as_int(value: Any, default: int) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def ensure_fresh(
    client: QianjiClient,
    store: Store,
    *,
    utoken: str,
    uid: str,
    ttl: int = 300,
    force: bool = False,
) -> dict[str, Any] | None:
    """缓存未过期就跳过；否则做一次增量同步。"""
    import time

    last = store.latest_synced_at()
    if not force and last is not None and (time.time() - last) < ttl:
        return None
    try:
        return sync_bills(client, store, utoken=utoken, uid=uid)
    except AuthError:
        raise
    except QianjiError as exc:
        logger.warning("sync failed: %s", exc)
        raise
