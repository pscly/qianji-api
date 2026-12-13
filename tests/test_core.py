"""离线单测：签名、补丁构造、时间解析、聚合、存储与审计。全部不联网。"""

from __future__ import annotations

import hashlib
import sqlite3

import pytest

from qianji_api.analytics import (
    daily_series,
    group_by_asset,
    group_by_category,
    group_by_tag,
    monthly_series,
    summarize,
    weekday_profile,
)
from qianji_api.service import _diff_fields, _parse_ts, apply_bill_patch
from qianji_api.sign import generate_sign, hash_password
from qianji_api.store import Store


# ---------------- 签名 ----------------


def test_sign_matches_documented_formula():
    reqidv2, tok = generate_sign("syncv2", "pull")
    encreqid = hashlib.md5((reqidv2 + "michaeljackson").encode()).hexdigest()
    expected = hashlib.md5((reqidv2 + "1172020" + "syncv2" + encreqid + "pull").encode()).hexdigest()
    assert tok == expected
    assert len(reqidv2) == 32 and len(tok) == 32


def test_sign_is_random_per_call():
    a = generate_sign("bill", "syncall")
    b = generate_sign("bill", "syncall")
    assert a[0] != b[0]
    assert a[1] != b[1]


def test_sign_depends_on_ctrl_and_act():
    seen = set()
    for ctrl, act in [("syncv2", "pull"), ("bill", "syncall"), ("asset", "list")]:
        seen.add(generate_sign(ctrl, act)[1])
    assert len(seen) == 3


def test_password_is_plain_md5():
    assert hash_password("abc123") == hashlib.md5(b"abc123").hexdigest()


# ---------------- 时间解析 ----------------


def test_parse_ts_date_only_as_start():
    """纯日期按 Asia/Shanghai（+08:00）当天 00:00 解析，与运行机器时区无关。"""
    from datetime import datetime, timedelta, timezone

    cn = timezone(timedelta(hours=8))
    ts = _parse_ts("2026-12-04")
    assert datetime.fromtimestamp(ts, cn).strftime("%Y-%m-%d %H:%M:%S") == "2026-12-04 00:00:00"


def test_parse_ts_date_only_end_of_day():
    from datetime import datetime, timedelta, timezone

    cn = timezone(timedelta(hours=8))
    ts = _parse_ts("2026-12-04", end_of_day=True)
    assert datetime.fromtimestamp(ts, cn).strftime("%Y-%m-%d %H:%M:%S") == "2026-12-04 23:59:59"


def test_parse_ts_end_of_day_covers_whole_day():
    start = _parse_ts("2026-12-04")
    end = _parse_ts("2026-12-04", end_of_day=True)
    assert end - start == 86399  # 23:59:59


def test_parse_ts_passthrough_int_and_none():
    assert _parse_ts(None) is None
    assert _parse_ts("") is None
    assert _parse_ts(1796374529) == 1796374529
    assert _parse_ts("1796374529") == 1796374529


def test_parse_ts_invalid_raises():
    with pytest.raises(ValueError):
        _parse_ts("不是时间")


# ---------------- 补丁构造 ----------------

BASE_BILL = {
    "id": "1796000000000000001",
    "userid": "u1",
    "type": 0,
    "money": 20,
    "cateid": 1,
    "assetid": 100,
    "fromid": -1,
    "targetid": -1,
    "remark": "原备注",
    "bookid": -1,
    "time": 1796374529,
    "createtime": 1796374538,
    "status": 1,
    "images": ["_abc"],
    "descinfo": "花呗",
    "extra": {"baoxiaoed": 0, "tags": []},
}


def test_patch_only_touches_given_fields():
    out = apply_bill_patch(BASE_BILL, {"remark": "新备注"})
    assert out["remark"] == "新备注"
    assert out["money"] == 20
    assert out["images"] == ["_abc"]
    assert out["extra"] == {"baoxiaoed": 0, "tags": []}


def test_patch_does_not_mutate_input():
    before = dict(BASE_BILL)
    apply_bill_patch(BASE_BILL, {"money": 99})
    assert BASE_BILL == before


def test_patch_tags_keeps_other_extra_keys():
    out = apply_bill_patch(BASE_BILL, {"tags": ["出差", "报销"]})
    assert out["extra"]["tags"] == ["出差", "报销"]
    assert out["extra"]["baoxiaoed"] == 0


def test_patch_transfer_sets_from_and_target():
    out = apply_bill_patch({**BASE_BILL, "type": 2}, {"target_asset_id": 200})
    assert out["fromid"] == out["assetid"] == 100
    assert out["targetid"] == 200


def test_patch_non_transfer_clears_from_target():
    out = apply_bill_patch({**BASE_BILL, "fromid": 5, "targetid": 6}, {"money": 1})
    assert out["fromid"] == -1 and out["targetid"] == -1


def test_diff_fields_reports_only_changes():
    after = apply_bill_patch(BASE_BILL, {"remark": "新备注"})
    diff = _diff_fields(BASE_BILL, after)
    assert set(diff) == {"remark"}
    assert diff["remark"] == {"before": "原备注", "after": "新备注"}


def test_diff_fields_empty_when_no_change():
    assert _diff_fields(BASE_BILL, dict(BASE_BILL)) == {}


# ---------------- 聚合 ----------------


ROWS = [
    {"type": 0, "money": 10, "cateid": 1, "assetid": 100, "time": 1796371200, "extra": {"tags": ["a"]}},
    {"type": 0, "money": 20, "cateid": 1, "assetid": 100, "time": 1796371200, "extra": {"tags": ["a", "b"]}},
    {"type": 1, "money": 50, "cateid": 2, "assetid": 200, "time": 1796457600, "extra": {}},
    {"type": 2, "money": 30, "cateid": 3, "assetid": 100, "time": 1796457600, "extra": {}},
]


def test_summarize_splits_expense_income_transfer():
    s = summarize(ROWS)
    assert s["expense"] == 30
    assert s["income"] == 50
    assert s["net"] == 20
    assert s["transfer"] == 30
    assert s["count"] == 4


def test_group_by_category_ignores_non_bill_types():
    items = group_by_category(ROWS, {1: "三餐", 2: "工资"})
    names = {i["name"]: i["amount"] for i in items}
    assert names == {"三餐": 30.0, "工资": 50.0}
    assert all(i["count"] >= 1 for i in items)


def test_group_by_asset_nets_per_asset():
    items = {i["assetid"]: i for i in group_by_asset(ROWS, {100: "微信"})}
    assert items[100]["expense"] == 30
    assert items[100]["net"] == -30
    assert items[200]["income"] == 50


def test_group_by_tag_counts_each_tag():
    items = {i["tag"]: i for i in group_by_tag(ROWS)}
    assert items["a"]["amount"] == 30
    assert items["a"]["count"] == 2
    assert items["b"]["amount"] == 20


def test_daily_and_monthly_series_sorted():
    assert [d["date"] for d in daily_series(ROWS)] == sorted({d["date"] for d in daily_series(ROWS)})
    assert len(monthly_series(ROWS, months=12)) >= 1


def test_weekday_profile_has_seven_buckets():
    assert len(weekday_profile(ROWS)) == 7


# ---------------- 存储 / 审计 / 备份 ----------------


@pytest.fixture()
def store(tmp_path):
    s = Store(tmp_path / "t.db")
    yield s
    s.close()


def test_upsert_and_query_bills(store):
    store.upsert_bills([BASE_BILL])
    assert store.count_bills() == 1
    rows = store.query_bills(limit=10)
    assert rows[0]["id"] == BASE_BILL["id"]
    assert isinstance(rows[0]["id"], str)


def test_query_filters(store):
    store.upsert_bills([BASE_BILL, {**BASE_BILL, "id": "2", "type": 1, "money": 500}])
    assert store.count_filtered(bill_type=0) == 1
    assert store.count_filtered(min_amount=100) == 1
    assert store.count_filtered(q="原备注") == 2
    assert len(store.query_bills(book_id=-1, limit=10)) == 2


def test_upsert_is_idempotent(store):
    store.upsert_bills([BASE_BILL])
    store.upsert_bills([{**BASE_BILL, "remark": "改过"}])
    assert store.count_bills() == 1
    assert store.get_raw(BASE_BILL["id"])["remark"] == "改过"


def test_audit_roundtrip(store):
    aid = store.add_audit(BASE_BILL["id"], "update", BASE_BILL, {**BASE_BILL, "remark": "新"}, "api")
    assert aid > 0
    rec = store.latest_audit(BASE_BILL["id"])
    assert rec["action"] == "update"
    assert rec["before"]["remark"] == "原备注"
    assert store.count_audit() == 1


def test_backup_creates_file_and_keeps_window(store, tmp_path):
    store.upsert_bills([BASE_BILL])
    path = store.backup(tmp_path / "bk", keep=2)
    import os

    assert os.path.exists(path)
    conn = sqlite3.connect(path)
    assert conn.execute("SELECT COUNT(*) FROM bill").fetchone()[0] == 1
    conn.close()
    assert len(store.backups(tmp_path / "bk")) >= 1


def test_wal_mode_enabled(store):
    mode = store.conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert str(mode).lower() == "wal"


def test_bill_id_stays_string(store):
    big = "1796000000000000001"
    store.upsert_bills([{**BASE_BILL, "id": big}])
    assert store.query_bills(limit=1)[0]["id"] == big
    assert isinstance(store.query_bills(limit=1)[0]["id"], str)


# ---------------- 分类聚合：跨账本同名合并 ----------------


def test_group_by_category_merges_same_name_across_books():
    """钱迹每个账本有独立分类，同名不同 ID；图表里不能重复出现。"""
    from qianji_api.analytics import group_by_category

    rows = [
        {"type": 0, "money": 10.0, "cateid": 1001},
        {"type": 0, "money": 5.0, "cateid": 2001},
        {"type": 0, "money": 2.0, "cateid": 1002},
        {"type": 1, "money": 300.0, "cateid": 1003},
    ]
    items = group_by_category(rows, {1001: "三餐", 2001: "三餐", 1002: "交通", 1003: "工资"})
    names = [i["name"] for i in items]
    assert names.count("三餐") == 1
    three = next(i for i in items if i["name"] == "三餐")
    assert three["amount"] == 15.0 and three["count"] == 2
    assert sorted(three["cateids"]) == [1001, 2001]
    # 主 cateid 取金额更大的那个，保持单值字段可用
    assert three["cateid"] == 1001
    # 支出/收入同名不算重复（类型不同，语义不同）
    assert {i["type"] for i in items if i["name"] == "三餐"} == {0}


def test_group_by_category_keeps_income_and_expense_separate():
    from qianji_api.analytics import group_by_category

    rows = [
        {"type": 0, "money": 10.0, "cateid": 1},
        {"type": 1, "money": 20.0, "cateid": 2},
    ]
    items = group_by_category(rows, {1: "其它", 2: "其它"})
    assert len(items) == 2
    assert {i["type"] for i in items} == {0, 1}
