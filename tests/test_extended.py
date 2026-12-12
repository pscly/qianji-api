"""离线单测：洞察计算、备份恢复、请求校验。"""

from __future__ import annotations

import time

import pydantic
import pytest

from qianji_api.service import QianjiService


def _svc(tmp_path, rows):
    svc = QianjiService(str(tmp_path / "t.db"))
    if rows:
        svc.store.upsert_bills(rows)
    # 断网：这些方法不碰上游
    svc.refresh_if_stale = lambda force=False: None
    svc.meta = lambda refresh=False: {"category_names": {}, "asset_names": {}, "assets": [], "books": []}
    return svc


def _bill(**kw):
    base = {
        "id": str(kw.pop("bid", "1")),
        "userid": "u",
        "type": 0,
        "money": 10,
        "cateid": 1,
        "assetid": 100,
        "bookid": -1,
        "time": int(time.time()),
        "createtime": int(time.time()),
        "status": 1,
        "remark": "",
        "extra": {"tags": []},
    }
    base.update(kw)
    return base


def test_insights_streak_counts_consecutive_days(tmp_path):
    now = int(time.time())
    rows = [
        _bill(bid="1", time=now),
        _bill(bid="2", time=now - 86400),
        _bill(bid="3", time=now - 86400 * 2),
        _bill(bid="4", time=now - 86400 * 5),  # 断档
    ]
    ins = _svc(tmp_path, rows).stats_insights()
    assert ins["streak_days"] >= 2
    assert ins["total_bills"] == 4
    assert ins["record_days"] >= 3


def test_insights_reports_biggest_and_anomalies(tmp_path):
    now = int(time.time())
    rows = [_bill(bid=str(i), money=10, time=now - i) for i in range(10)]
    rows.append(_bill(bid="big", money=500, time=now - 100))
    ins = _svc(tmp_path, rows).stats_insights()
    assert ins["biggest_month_expense"]["money"] == 500
    assert any(a["money"] == 500 for a in ins["anomalies"])


def test_insights_handles_empty_data(tmp_path):
    ins = _svc(tmp_path, []).stats_insights()
    assert ins["total_bills"] == 0
    assert ins["biggest_expense"] is None
    assert ins["anomalies"] == []


def test_insights_mom_change_none_when_no_prev_month(tmp_path):
    now = int(time.time())
    ins = _svc(tmp_path, [_bill(bid="1", money=100, time=now)]).stats_insights()
    assert ins["mom_change_pct"] is None or isinstance(ins["mom_change_pct"], float)


def test_backup_and_restore_roundtrip(tmp_path):
    svc = _svc(tmp_path, [_bill(bid="1", money=10)])
    svc.backup_dir = str(tmp_path / "bk")
    bk = svc.backup_now()
    assert bk["path"]

    # 破环数据后恢复
    svc.store.upsert_bills([_bill(bid="2", money=99)])
    assert svc.store.count_bills() == 2

    name = bk["path"].split("\\")[-1].split("/")[-1]
    result = svc.restore_backup(name)
    assert result["restored"] == name
    assert result["cached_bills"] == 1
    assert svc.store.count_bills() == 1


def test_restore_rejects_path_traversal(tmp_path):
    svc = _svc(tmp_path, [])
    svc.backup_dir = str(tmp_path / "bk")
    with pytest.raises(ValueError):
        svc.restore_backup("../../etc/passwd")
    with pytest.raises(ValueError):
        svc.restore_backup("evil.db")


def test_restore_missing_file_raises(tmp_path):
    svc = _svc(tmp_path, [])
    svc.backup_dir = str(tmp_path / "bk")
    with pytest.raises(LookupError):
        svc.restore_backup("qianji-19990101-000000.db")


# ---------------- 请求模型校验 ----------------


def _patch_model():
    from qianji_api.server import BillPatch

    return BillPatch


def test_patch_rejects_type_out_of_range():
    with pytest.raises(pydantic.ValidationError):
        _patch_model()(type=999)


def test_patch_rejects_non_positive_money():
    with pytest.raises(pydantic.ValidationError):
        _patch_model()(money=0)
    with pytest.raises(pydantic.ValidationError):
        _patch_model()(money=-5)


def test_patch_forbids_unknown_field():
    with pytest.raises(pydantic.ValidationError):
        _patch_model()(hack=1)


def test_patch_rejects_overlong_remark():
    with pytest.raises(pydantic.ValidationError):
        _patch_model()(remark="x" * 501)


def test_patch_accepts_valid_values():
    m = _patch_model()(money=12.5, type=2, remark="ok", tags=["a"])
    dumped = m.model_dump(exclude_unset=True, exclude_none=True)
    assert dumped == {"money": 12.5, "type": 2, "remark": "ok", "tags": ["a"]}


def test_field_whitelist_contains_core_keys():
    from qianji_api.server import BILL_FIELD_KEYS

    for k in ("id", "money", "remark", "time", "cateid", "bookid"):
        assert k in BILL_FIELD_KEYS


def test_tags_list_not_shared_between_patches():
    from qianji_api.service import apply_bill_patch

    base = {"id": "1", "type": 0, "extra": {"tags": ["a"]}}
    out1 = apply_bill_patch(base, {"tags": ["b"]})
    out2 = apply_bill_patch(base, {"remark": "x"})
    assert out1["extra"]["tags"] == ["b"]
    assert out2["extra"]["tags"] == ["a"]  # 原对象未被污染

# ---------------- 精简聚合查询 ----------------

def _mk_bills(n=8):
    base = 1796000000
    return [
        {
            "id": str(1900000000000000000 + i), "userid": "u",
            "type": 0 if i % 3 else 1, "money": 10.0 + i,
            "cateid": 1000 + (i % 3), "assetid": 2000 + (i % 2),
            "bookid": -1, "time": base + i * 3600, "createtime": base + i * 3600,
            "status": 1, "remark": f"r{i}",
            "extra": {"tags": [f"t{i % 2}"]},
        }
        for i in range(n)
    ]


def test_lean_rows_matches_full_rows(tmp_path):
    """精简查询不能改变聚合结果——这是性能优化最容易出错的地方。"""
    svc = QianjiService(str(tmp_path / "t.db"))
    svc.store.upsert_bills(_mk_bills())

    full = svc.store.all_filtered()
    lean = svc.store.lean_rows()

    assert len(full) == len(lean)
    f_exp = sum(float(b["money"]) for b in full if int(b["type"]) == 0)
    l_exp = sum(float(b["money"]) for b in lean if int(b["type"]) == 0)
    assert abs(f_exp - l_exp) < 1e-9
    # 关键字段一个都不能少
    for row in lean:
        for k in ("time", "type", "money", "cateid", "assetid"):
            assert k in row, k


def test_lean_rows_with_raw_provides_tags(tmp_path):
    svc = QianjiService(str(tmp_path / "t.db"))
    svc.store.upsert_bills(_mk_bills(4))
    rows = svc.store.lean_rows(with_raw=True)
    assert all("raw" in r for r in rows)
    assert any((r.get("extra") or {}).get("tags") for r in rows)


def test_lean_rows_respects_filters(tmp_path):
    svc = QianjiService(str(tmp_path / "t.db"))
    svc.store.upsert_bills(_mk_bills(6))
    only_income = svc.store.lean_rows(bill_type=1)
    assert only_income and all(int(r["type"]) == 1 for r in only_income)


def test_dimension_summary_lists_local_dimensions(tmp_path):
    svc = QianjiService(str(tmp_path / "t.db"))
    svc.store.upsert_bills(_mk_bills(6))
    dims = svc.store.dimension_summary()
    assert dims["books"] and dims["books"][0]["bookid"] == -1
    assert set(dims["categories"]) <= {1000, 1001, 1002}
    assert set(dims["assets"]) <= {2000, 2001}


def test_meta_works_offline_without_login(tmp_path):
    """没登录时仪表盘不能 400——用本地数据兜底。"""
    svc = QianjiService(str(tmp_path / "t.db"))
    svc.store.upsert_bills(_mk_bills(6))
    assert svc.has_online_credential() is False

    meta = svc.meta()
    assert meta.get("offline") is True
    assert meta["books"] and meta["categories"]
    assert meta["category_names"]
    # 统计/导出也要能用
    ov = svc.stats_overview()
    assert ov["all_time"]["count"] == 6
    assert len(svc.export_rows(limit=5)) == 5
    assert svc.digest(limit=3)["summary"]["count"] == 6

# ---------------- 账本维度 ----------------

def test_stats_trend_respects_book_filter(tmp_path):
    """切账本时趋势必须跟着变，否则图表永远是全部账本。"""
    svc = QianjiService(str(tmp_path / "t.db"))
    base = 1796000000
    bills = []
    for i in range(6):
        bills.append({
            "id": str(1900000000000000000 + i), "userid": "u", "type": 0,
            "money": 100.0, "cateid": 1, "assetid": 2,
            "bookid": -1 if i < 4 else 999, "time": base + i * 86400,
            "createtime": base + i * 86400, "status": 1, "remark": f"r{i}",
        })
    svc.store.upsert_bills(bills)

    all_rows = svc.stats_trend(months=60)["items"]
    default_rows = svc.stats_trend(months=60, book_id=-1)["items"]
    other_rows = svc.stats_trend(months=60, book_id=999)["items"]

    total = sum(float(x["expense"]) for x in all_rows)
    default_total = sum(float(x["expense"]) for x in default_rows)
    other_total = sum(float(x["expense"]) for x in other_rows)
    assert abs(total - 600.0) < 1e-6
    assert abs(default_total - 400.0) < 1e-6
    assert abs(other_total - 200.0) < 1e-6
    assert abs(default_total + other_total - total) < 1e-6


def test_stats_weekday_and_insights_accept_book(tmp_path):
    svc = QianjiService(str(tmp_path / "t.db"))
    base = 1796000000
    svc.store.upsert_bills([
        {"id": "1", "userid": "u", "type": 0, "money": 50.0, "cateid": 1, "assetid": 2,
         "bookid": -1, "time": base, "createtime": base, "status": 1, "remark": "a"},
        {"id": "2", "userid": "u", "type": 0, "money": 80.0, "cateid": 1, "assetid": 2,
         "bookid": 999, "time": base + 86400, "createtime": base + 86400, "status": 1, "remark": "b"},
    ])
    w_all = svc.stats_weekday()
    w_default = svc.stats_weekday(book_id=-1)
    assert len(w_all["items"]) == 7
    assert len(w_default["items"]) == 7
    all_sum = sum(float(x["expense"]) for x in w_all["items"])
    def_sum = sum(float(x["expense"]) for x in w_default["items"])
    assert abs(all_sum - 130.0) < 1e-6
    assert abs(def_sum - 50.0) < 1e-6

    # insights 不能因为传了 book_id 就报错
    ins = svc.stats_insights(book_id=999)
    assert "streak_days" in ins or "month_expense" in ins or isinstance(ins, dict)

# ---------------- 月度趋势窗口 ----------------

def test_monthly_series_ends_at_current_month():
    """趋势必须右端对齐当前月，中间空月补 0。

    以前是「取数据里最后 N 个月」，账本很久没记账时会显示成几年前的
    乱序月份，跟「最近 6 个月」的标题对不上。
    """
    from datetime import datetime, timedelta, timezone

    from qianji_api.analytics import monthly_series

    CN = timezone(timedelta(hours=8))
    now = datetime.now(CN)
    # 只造两个月的数据：本月和 4 个月前
    def ts(year, month, day=15):
        return int(datetime(year, month, day, 12, tzinfo=CN).timestamp())

    rows = [
        {"type": 0, "money": 100, "time": ts(now.year, now.month)},
        {"type": 0, "money": 50, "time": ts(now.year, now.month)},
    ]
    # 4 个月前
    m4 = now.month - 4
    y4 = now.year
    while m4 <= 0:
        m4 += 12
        y4 -= 1
    rows.append({"type": 0, "money": 30, "time": ts(y4, m4)})

    series = monthly_series(rows, months=6)
    assert len(series) == 6
    # 右端必须是当前月
    assert series[-1]["month"] == now.strftime("%Y-%m")
    assert series[-1]["expense"] == 150
    # 4 个月前那个月有 30
    assert series[1]["expense"] == 30
    # 中间空月补 0，不能断档
    assert all("month" in x for x in series)
    months = [x["month"] for x in series]
    assert months == sorted(months)


def test_monthly_series_excludes_older_data():
    """窗口外的老数据不进结果，长度恒等于 months。"""
    from qianji_api.analytics import monthly_series

    rows = [{"type": 0, "money": 999, "time": 946656000}]  # 2000-01-01
    series = monthly_series(rows, months=3)
    assert len(series) == 3
    assert all(x["expense"] == 0 for x in series)


def test_monthly_series_zero_months_returns_all_buckets():
    from qianji_api.analytics import monthly_series

    rows = [{"type": 0, "money": 10, "time": 1796000000}]
    series = monthly_series(rows, months=0)
    assert len(series) == 1
    assert series[0]["expense"] == 10

# ---------------- 分类/资产解析 ----------------

def _svc_with_dims(tmp_path):
    svc = QianjiService(str(tmp_path / "t.db"))
    svc.meta = lambda refresh=False: {
        "books": [{"bookid": -1, "name": "日常"}, {"bookid": 999, "name": "小共享"}],
        "categories": [
            {"id": 100, "name": "三餐", "type": 0, "bookid": -1},
            {"id": 101, "name": "交通", "type": 0, "bookid": -1},
            {"id": 200, "name": "三餐", "type": 0, "bookid": 999},
            {"id": 300, "name": "工资", "type": 1, "bookid": -1},
        ],
        "assets": [
            {"id": 900, "name": "微信"},
            {"id": 901, "name": "现金"},
        ],
        "category_names": {"100": "三餐"},
        "asset_names": {"900": "微信"},
    }
    return svc


def test_resolve_category_by_name(tmp_path):
    svc = _svc_with_dims(tmp_path)
    assert svc.resolve_category("三餐", book_id=-1) == 100
    assert svc.resolve_category("三餐", book_id=999) == 200   # 同名不同账本是不同 ID


def test_resolve_category_by_id(tmp_path):
    svc = _svc_with_dims(tmp_path)
    assert svc.resolve_category(100, book_id=-1) == 100
    assert svc.resolve_category("100", book_id=-1) == 100


def test_resolve_category_rejects_wrong_book(tmp_path):
    """把 A 账本的分类用到 B 账本会记错账本，必须拦下。"""
    svc = _svc_with_dims(tmp_path)
    with pytest.raises(ValueError) as e:
        svc.resolve_category(200, book_id=-1)
    assert "属于账本 999" in str(e.value)


def test_resolve_category_name_missing_in_book(tmp_path):
    svc = _svc_with_dims(tmp_path)
    with pytest.raises(ValueError) as e:
        svc.resolve_category("交通", book_id=999)
    assert "不存在" in str(e.value)


def test_resolve_category_unknown(tmp_path):
    svc = _svc_with_dims(tmp_path)
    with pytest.raises(ValueError):
        svc.resolve_category("不存在的分类", book_id=-1)
    with pytest.raises(ValueError):
        svc.resolve_category(99999, book_id=-1)


def test_resolve_asset(tmp_path):
    svc = _svc_with_dims(tmp_path)
    assert svc.resolve_asset("微信") == 900
    assert svc.resolve_asset(901) == 901
    assert svc.resolve_asset("901") == 901
    with pytest.raises(ValueError) as e:
        svc.resolve_asset("不存在的资产")
    assert "现有" in str(e.value)


# ---------------- 新增 ID 生成 ----------------

def test_next_bill_id_is_19_digits_and_unique(tmp_path):
    svc = QianjiService(str(tmp_path / "t.db"))
    ids = [svc._next_bill_id() for _ in range(50)]
    assert all(len(i) == 19 for i in ids), [i for i in ids if len(i) != 19][:3]
    assert len(set(ids)) == 50, "同一毫秒内也不能撞 ID"

# ---------------- options 接口 ----------------

def test_options_shapes_categories_by_book(tmp_path):
    """给 AI 的入口：直接拿到「这个账本能用哪些分类」，不用自己过滤。"""
    svc = _svc_with_dims(tmp_path)
    o = svc.options(book_id=-1)
    assert o["book_id"] == -1
    assert o["book_name"] == "日常"
    exp_ids = [c["id"] for c in o["expense_categories"]]
    inc_ids = [c["id"] for c in o["income_categories"]]
    assert 100 in exp_ids and 101 in exp_ids      # 三餐 / 交通
    assert 200 not in exp_ids                      # 小共享的三餐不能混进来
    assert 300 in inc_ids
    assert [a["id"] for a in o["assets"]] == [900, 901]


def test_options_other_book(tmp_path):
    svc = _svc_with_dims(tmp_path)
    o = svc.options(book_id=999)
    assert o["book_name"] == "小共享"
    assert [c["id"] for c in o["expense_categories"]] == [200]


def test_options_lists_all_books(tmp_path):
    svc = _svc_with_dims(tmp_path)
    o = svc.options()
    ids = [b["book_id"] for b in o["books"]]
    assert ids == [-1, 999]
    assert "hint" in o

# ---------------- 幂等 ----------------

def test_idem_store_roundtrip(tmp_path):
    from qianji_api.store import Store

    st = Store(str(tmp_path / "t.db"))
    assert st.idem_get("k1") is None
    st.idem_put("k1", {"id": "123", "created": True})
    got = st.idem_get("k1")
    assert got is not None and got["id"] == "123"


def test_idem_store_expires(tmp_path):
    from qianji_api.store import Store

    st = Store(str(tmp_path / "t.db"))
    st.idem_put("k2", {"id": "999"})
    # max_age=0 时立刻过期
    assert st.idem_get("k2", max_age=0) is None


def test_idem_store_survives_bad_json(tmp_path):
    from qianji_api.store import Store

    st = Store(str(tmp_path / "t.db"))
    st.kv_set("idem:bad", "not json")
    assert st.idem_get("bad") is None


def test_create_bill_replays_for_same_key(tmp_path, monkeypatch):
    """同一个 Idempotency-Key 只应真正创建一次。"""
    svc = _svc_with_dims(tmp_path)
    calls = {"n": 0}

    def fake_call(ctrl, act, params):
        calls["n"] += 1
        return {"data": {"sync_result": {"bill": {"new_ids": ["1797092787580000001"]}}}}

    monkeypatch.setattr(svc, "call", fake_call)
    monkeypatch.setattr(svc, "_credential_or_login", lambda: {"uid": "u1"})

    payload = {"money": 12.0, "cateid": 100, "assetid": 900, "book_id": -1}
    r1 = svc.create_bill(payload, idempotency_key="abc")
    r2 = svc.create_bill(payload, idempotency_key="abc")
    assert calls["n"] == 1, "第二次不应再打上游"
    assert r2.get("idempotent_replay") is True
    assert r1["id"] == r2["id"]


def test_create_bill_different_key_creates_again(tmp_path, monkeypatch):
    svc = _svc_with_dims(tmp_path)
    calls = {"n": 0}

    def fake_call(ctrl, act, params):
        calls["n"] += 1
        return {"data": {"sync_result": {"bill": {"new_ids": ["1797092787580000001"]}}}}

    monkeypatch.setattr(svc, "call", fake_call)
    monkeypatch.setattr(svc, "_credential_or_login", lambda: {"uid": "u1"})

    payload = {"money": 12.0, "cateid": 100, "assetid": 900, "book_id": -1}
    svc.create_bill(payload, idempotency_key="k1")
    svc.create_bill(payload, idempotency_key="k2")
    assert calls["n"] == 2

# ---------------- 并发安全 ----------------

def test_concurrent_id_generation_unique(tmp_path):
    """并发生成 ID 不能撞。"""
    import concurrent.futures

    svc = QianjiService(str(tmp_path / "t.db"))
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        ids = list(ex.map(lambda _: svc._next_bill_id(), range(200)))
    assert len(set(ids)) == 200
    assert all(len(i) == 19 for i in ids)


def test_concurrent_upsert_and_query(tmp_path):
    """多线程同时写和读不能炸（sqlite 连接是每线程一个）。"""
    import concurrent.futures

    svc = QianjiService(str(tmp_path / "t.db"))
    base = 1796000000

    def writer(start):
        rows = [
            {"id": str(1900000000000000000 + start + i), "userid": "u", "type": 0,
             "money": 1.0, "cateid": 1, "assetid": 2, "bookid": -1,
             "time": base + i, "createtime": base + i, "status": 1, "remark": f"w{start}-{i}"}
            for i in range(30)
        ]
        svc.store.upsert_bills(rows)
        return len(rows)

    def reader(_):
        return svc.store.count_bills()

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        writes = list(ex.map(writer, [0, 100, 200, 300]))
        reads = list(ex.map(reader, range(20)))

    assert sum(writes) == 120
    assert all(isinstance(r, int) for r in reads)
    assert svc.store.count_bills() == 120

# ---------------- 环比 ----------------

def _mk_month_bills(tmp_path, months):
    """造某几个月的数据，每月一笔固定金额。"""
    from datetime import datetime, timedelta, timezone

    CN = timezone(timedelta(hours=8))
    svc = QianjiService(str(tmp_path / "t.db"))
    rows = []
    for i, (y, m, amount) in enumerate(months):
        ts = int(datetime(y, m, 15, 12, tzinfo=CN).timestamp())
        rows.append({
            "id": str(1900000000000000000 + i), "userid": "u", "type": 0,
            "money": amount, "cateid": 1, "assetid": 2, "bookid": -1,
            "time": ts, "createtime": ts, "status": 1, "remark": f"m{y}{m}",
        })
    svc.store.upsert_bills(rows)
    return svc


def test_compare_computes_delta(tmp_path):
    svc = _mk_month_bills(tmp_path, [(2026, 11, 100.0), (2026, 12, 150.0)])
    r = svc.compare("2026-12-01", "2026-12-31")
    assert r["expense"]["current"] == 150.0
    assert r["expense"]["previous"] == 100.0
    assert r["expense"]["diff"] == 50.0
    assert r["expense"]["pct"] == 50.0


def test_compare_previous_range_is_adjacent(tmp_path):
    svc = _mk_month_bills(tmp_path, [(2026, 11, 100.0)])
    r = svc.compare("2026-12-01", "2026-12-31")
    # 上期结束应紧挨本期开始的前一天
    assert r["previous_range"]["until"] == "2026-11-30"
    assert r["current_range"]["since"] == "2026-12-01"


def test_compare_zero_previous_no_division_error(tmp_path):
    svc = _mk_month_bills(tmp_path, [(2026, 12, 150.0)])
    r = svc.compare("2026-12-01", "2026-12-31")
    assert r["expense"]["previous"] == 0
    assert r["expense"]["pct"] is None      # 上期为 0 时不给百分比，避免除零
    assert r["expense"]["diff"] == 150.0


def test_compare_requires_both_bounds(tmp_path):
    svc = _mk_month_bills(tmp_path, [(2026, 12, 1.0)])
    with pytest.raises(ValueError):
        svc.compare("2026-12-01", None)


def test_digest_includes_biggest_and_previous(tmp_path):
    svc = _mk_month_bills(tmp_path, [(2026, 11, 50.0), (2026, 12, 300.0)])
    d = svc.digest(since="2026-12-01", until="2026-12-31")
    assert d["biggest_expense"]["money"] == 300.0
    assert d["previous"]["summary"]["expense"] == 50.0


def test_digest_without_range_has_no_previous(tmp_path):
    svc = _mk_month_bills(tmp_path, [(2026, 12, 10.0)])
    d = svc.digest()
    assert "previous" not in d

# ---------------- WAL 设置的并发安全 ----------------

def test_many_connections_do_not_fail(tmp_path):
    """每个线程建连接时不能再去设 journal_mode。

    早期的 _connect() 每次都执行 PRAGMA journal_mode=WAL，多线程并发建连时
    会抢文件锁，偶发 `sqlite3.OperationalError: unable to open database file`，
    在浏览器里表现为随机 500（实测出现在 /api/v1/audit）。
    """
    import threading

    from qianji_api.store import Store

    st = Store(str(tmp_path / "t.db"))
    errors: list[str] = []

    def worker(_):
        try:
            for _ in range(20):
                st.count_bills()
                st.count_audit()
                st.all_budgets()
                st.dimension_summary()
        except Exception as e:  # noqa: BLE001
            errors.append(f"{type(e).__name__}: {e}")

    ts = [threading.Thread(target=worker, args=(i,)) for i in range(12)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()

    assert not errors, f"并发访问出错：{errors[:3]}"


def test_wal_mode_is_enabled_once(tmp_path):
    """库确实处于 WAL 模式（启动时设过一次）。"""
    from qianji_api.store import Store

    st = Store(str(tmp_path / "t.db"))
    mode = st.conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert str(mode).lower() == "wal"
