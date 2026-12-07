"""从本机钱迹客户端数据库导入历史账单（离线兜底通道）。

用途：在没有在线 token/密码时，也能立刻通过 HTTP 查到历史账单。
数据源是钱迹 Flutter 客户端自己的 sqlite（user_bill 表），字段与上游
syncv2/pull 的 changes 基本一致，这里做一次归一化。

注意：这只是「上次客户端同步时的快照」，要最新数据仍走在线同步。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

DEFAULT_QIANJI_DB = Path.home() / "AppData/Roaming/com.mutangtech.qianji.win/qianji_flutter/qianjiapp.db"

# 客户端列 -> 上游字段名（保持与 syncv2/pull 的 changes 一致）
COLUMN_MAP = {
    "id": "id",
    "userid": "userid",
    "type": "type",
    "remark": "remark",
    "money": "money",
    "status": "status",
    "cateid": "cateid",
    "time": "time",
    "createtime": "createtime",
    "updatetime": "updatetime",
    "assetid": "assetid",
    "fromid": "fromid",
    "targetid": "targetid",
    "descinfo": "descinfo",
    "fromact": "fromact",
    "targetact": "targetact",
    "packid": "packid",
    "bookid": "bookid",
    "images": "images",
    "platform": "platform",
    "username": "username",
    "bookname": "bookname",
}


def import_from_client_db(
    client_db: str | Path = DEFAULT_QIANJI_DB,
    *,
    store: Any,
    only_userid: str | None = None,
) -> dict[str, Any]:
    src = Path(client_db)
    if not src.exists():
        raise FileNotFoundError(f"找不到钱迹客户端数据库: {src}")

    conn = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    cols = [r["name"] for r in conn.execute("PRAGMA table_info(user_bill)").fetchall()]
    if not cols:
        raise RuntimeError("user_bill 表不存在，客户端版本可能已改结构")

    select_cols = [c for c in COLUMN_MAP if c in cols]
    if "extra" in cols:
        select_cols.append("extra")
    if "tags" in cols:
        select_cols.append("tags")

    sql = f'SELECT {", ".join(select_cols)} FROM user_bill'
    params: list[Any] = []
    if only_userid and "userid" in cols:
        sql += " WHERE userid = ?"
        params.append(only_userid)

    bills: list[dict[str, Any]] = []
    for row in conn.execute(sql, params).fetchall():
        item: dict[str, Any] = {}
        for col in select_cols:
            if col in ("extra", "tags", "images", "descinfo"):
                raw = row[col]
                if raw in (None, "", "null"):
                    item[col] = None
                    continue
                try:
                    item[col] = json.loads(raw)
                except (json.JSONDecodeError, TypeError):
                    item[col] = raw
                continue
            item[COLUMN_MAP.get(col, col)] = row[col]
        if item.get("id") is not None:
            bills.append(item)
    conn.close()

    written = store.upsert_bills(bills)
    return {"source": str(src), "read": len(bills), "written": written}
