"""预算模块的单元测试。

预算数据来自客户端库（上游 budget/list 参数没逆出来），已用金额用账单实时算。
关键验证点：算出来的「已用」必须和客户端显示一致。
"""

from __future__ import annotations

import sqlite3

import pytest

from qianji_api.budget import (
    month_bounds,
    parse_typeinfo,
    read_local_budgets,
    summarize,
)

# ---------------- typeinfo 解析 ----------------


def test_parse_typeinfo_normal():
    assert parse_typeinfo("2026,12") == (2026, 12)
    assert parse_typeinfo("2026,3") == (2026, 3)


@pytest.mark.parametrize("bad", ["", "2026", "2026,12,1", "abc,def", None, "2026-" ])
def test_parse_typeinfo_bad(bad):
    assert parse_typeinfo(bad) is None


# ---------------- 月份边界 ----------------


def test_month_bounds_covers_whole_month():
    start, end = month_bounds(2026, 12)
    # 12 月有 31 天，跨度应是 31 天
    assert (end - start) == 31 * 86400


def test_month_bounds_february_leap():
    start, end = month_bounds(2024, 2)   # 闰年
    assert (end - start) == 29 * 86400


def test_month_bounds_february_normal():
    start, end = month_bounds(2026, 2)
    assert (end - start) == 28 * 86400


def test_month_bounds_start_is_first_day():
    from datetime import datetime, timedelta, timezone

    cn = timezone(timedelta(hours=8))
    start, _ = month_bounds(2026, 12)
    dt = datetime.fromtimestamp(start, cn)
    assert (dt.year, dt.month, dt.day, dt.hour, dt.minute) == (2026, 12, 1, 0, 0)


# ---------------- 预算汇总 ----------------


def _budget(bookid, money, typeinfo="2026,12", bid=1, cateid=None, btype=1):
    return {
        "budgetid": bid, "userid": "u", "bookid": bookid, "type": btype,
        "typeinfo": typeinfo, "flag": 1, "cateid": cateid, "money": money,
        "createtime": 1796365422, "sort": 0,
    }


def test_summarize_basic():
    budgets = [_budget(999, 3500)]
    r = summarize(budgets, {"999": 1576.62}, 2026, 12)
    assert r["count"] == 1
    item = r["items"][0]
    assert item["budget"] == 3500
    assert item["used"] == 1576.62
    assert item["remaining"] == 1923.38
    assert item["used_pct"] == 45.0
    assert item["status"] == "ok"
    assert r["total_budget"] == 3500
    assert r["total_used"] == 1576.62


def test_summarize_over_budget():
    r = summarize([_budget(999, 3500)], {"999": 7758.68}, 2026, 12)
    item = r["items"][0]
    assert item["remaining"] < 0
    assert item["status"] == "over"
    assert round(item["used_pct"], 1) == 221.7


def test_summarize_near_limit():
    r = summarize([_budget(999, 1000)], {"999": 850}, 2026, 12)
    assert r["items"][0]["status"] == "near"
    assert r["items"][0]["used_pct"] == 85.0


def test_summarize_filters_by_month():
    budgets = [_budget(999, 3500, "2026,11"), _budget(999, 4000, "2026,12", bid=2)]
    r = summarize(budgets, {"999": 100}, 2026, 12)
    assert r["count"] == 1
    assert r["items"][0]["budget"] == 4000


def test_summarize_ignores_non_month_type():
    budgets = [_budget(999, 3500, btype=2)]
    r = summarize(budgets, {"999": 100}, 2026, 12)
    assert r["count"] == 0


def test_summarize_category_budget_has_no_used():
    """分类预算暂时算不出已用（需要按 cateid 再聚合），先不给 used。"""
    budgets = [_budget(999, 500, cateid=12345)]
    r = summarize(budgets, {"999": 300}, 2026, 12)
    item = r["items"][0]
    assert item["scope"] == "category"
    assert "used" not in item
    # 但预算金额照样算进合计
    assert r["total_budget"] == 500


def test_summarize_zero_budget_no_division_error():
    r = summarize([_budget(999, 0)], {"999": 100}, 2026, 12)
    assert r["items"][0]["used_pct"] is None
    assert r["total_used_pct"] is None


def test_summarize_multiple_books():
    budgets = [_budget(-1, 1000, bid=1), _budget(999, 2000, bid=2)]
    r = summarize(budgets, {"-1": 500, "999": 2500}, 2026, 12)
    assert r["count"] == 2
    assert r["total_budget"] == 3000
    assert r["total_used"] == 3000
    status = {i["book_id"]: i["status"] for i in r["items"]}
    assert status[-1] == "ok"
    assert status[999] == "over"


# ---------------- 读客户端库 ----------------


def test_read_local_budgets(tmp_path):
    db = tmp_path / "client.db"
    con = sqlite3.connect(db)
    con.executescript(
        """
        CREATE TABLE user_budget (
            budgetid INTEGER PRIMARY KEY, userid TEXT, bookid INTEGER, type INTEGER,
            typeinfo TEXT, flag INTEGER, cateid INTEGER, money REAL,
            createtime INTEGER, sort INTEGER
        );
        """
    )
    con.execute(
        "INSERT INTO user_budget VALUES (1,'u',999,1,'2026,12',1,NULL,3500,0,0)"
    )
    con.commit()
    con.close()

    rows = read_local_budgets(db)
    assert len(rows) == 1
    assert rows[0]["money"] == 3500
    assert rows[0]["typeinfo"] == "2026,12"


def test_read_local_budgets_missing_file(tmp_path):
    assert read_local_budgets(tmp_path / "nope.db") == []


def test_read_local_budgets_no_table(tmp_path):
    db = tmp_path / "empty.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE other (x INTEGER)")
    con.commit()
    con.close()
    assert read_local_budgets(db) == []
