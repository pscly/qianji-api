"""预算：读取 + 用账单数据算执行情况。

## 数据从哪来

上游的 `budget/list` 参数一直没逆向出来（试过 bookid/type/typeinfo 的各种组合
都是 `ec=9002`），但**客户端本地库里有完整预算表**：

    CREATE TABLE user_budget (
        budgetid  INTEGER PRIMARY KEY,
        userid    TEXT NOT NULL,
        bookid    INTEGER NOT NULL,   -- 属于哪个账本
        type      INTEGER NOT NULL,   -- 1 = 月度预算
        typeinfo  TEXT NOT NULL,      -- "2026,12" 年月
        flag      INTEGER NOT NULL,
        cateid    INTEGER,            -- null = 总预算；有值 = 分类预算
        money     NUMBER NOT NULL,    -- 预算金额
        createtime INTEGER,
        sort      INTEGER
    )

所以走「离线导入」这条路最稳：把 user_budget 一起读进来，用账单数据算已用。

## 已用怎么算

`used` = 该账本该月 type=0（支出）的金额之和。
实测验证：小共享 2026-12 预算 3500，我算出的支出 1576.62，
与客户端内存里上游返回的 `{"money":3500,"used":1576.62}` 完全一致。
"""

from __future__ import annotations

import calendar
import sqlite3
from pathlib import Path
from typing import Any

DEFAULT_QIANJI_DB = Path.home() / "AppData/Roaming/com.mutangtech.qianji.win/qianji_flutter/qianjiapp.db"

BUDGET_TYPE_MONTH = 1


def parse_typeinfo(typeinfo: str) -> tuple[int, int] | None:
    """"2026,12" -> (2026, 12)。解析不了返回 None。"""
    try:
        parts = str(typeinfo).split(",")
        if len(parts) != 2:
            return None
        return int(parts[0]), int(parts[1])
    except (ValueError, TypeError):
        return None


def month_bounds(year: int, month: int) -> tuple[int, int]:
    """返回该月的 [起, 止) 秒级时间戳（按东八区）。"""
    from datetime import datetime, timedelta, timezone

    cn = timezone(timedelta(hours=8))
    start = int(datetime(year, month, 1, tzinfo=cn).timestamp())
    last_day = calendar.monthrange(year, month)[1]
    end = int((datetime(year, month, last_day, 23, 59, 59, tzinfo=cn) + timedelta(seconds=1)).timestamp())
    return start, end


def read_local_budgets(client_db: str | Path = DEFAULT_QIANJI_DB) -> list[dict[str, Any]]:
    """从客户端库读出预算行。读不到就返回空列表（不抛错）。"""
    src = Path(client_db)
    if not src.exists():
        return []
    try:
        conn = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        has = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='user_budget'"
        ).fetchone()
        if not has:
            conn.close()
            return []
        out = [dict(r) for r in conn.execute("SELECT * FROM user_budget").fetchall()]
        conn.close()
        return out
    except sqlite3.Error:
        return []


def summarize(
    budgets: list[dict[str, Any]],
    spent_by_book: dict[str, float],
    year: int,
    month: int,
) -> dict[str, Any]:
    """把预算行与该月实际支出合在一起，给出执行情况。

    spent_by_book: {小写 bookid 字符串: 该月支出合计}
    """
    target = f"{year},{month}"
    items: list[dict[str, Any]] = []

    for b in budgets:
        if str(b.get("type")) != str(BUDGET_TYPE_MONTH):
            continue
        if str(b.get("typeinfo")) != target:
            continue
        money = float(b.get("money") or 0)
        bookid = b.get("bookid")
        cateid = b.get("cateid")
        # 只有总预算（cateid 为空）能直接对上「该账本当月支出」
        spent = spent_by_book.get(str(bookid), 0.0) if cateid is None else None
        item: dict[str, Any] = {
            "budget_id": b.get("budgetid"),
            "book_id": bookid,
            "year": year,
            "month": month,
            "scope": "total" if cateid is None else "category",
            "cateid": cateid,
            "budget": round(money, 2),
        }
        if spent is not None:
            remain = money - spent
            pct = round(spent / money * 100, 1) if money > 0 else None
            item.update({
                "used": round(spent, 2),
                "remaining": round(remain, 2),
                "used_pct": pct,
                # 超支档位：>100% 超支、>=80% 接近上限、其余正常
                "status": "over" if remain < 0 else ("near" if pct is not None and pct >= 80 else "ok"),
            })
        items.append(item)

    items.sort(key=lambda x: (x["scope"] != "total", x["book_id"] or 0))
    # 合计要把分类预算也算进去，否则「预算总额」会漏掉按分类设置的那部分。
    # 但「已用」只统计能算出来的（总预算那几条），避免和分类支出重复计。
    total_budget = sum(i["budget"] for i in items)
    total_used = sum(i["used"] for i in items if "used" in i)
    return {
        "year": year,
        "month": month,
        "count": len(items),
        "total_budget": round(total_budget, 2),
        "total_used": round(total_used, 2),
        "total_remaining": round(total_budget - total_used, 2),
        "total_used_pct": round(total_used / total_budget * 100, 1) if total_budget > 0 else None,
        "items": items,
    }
