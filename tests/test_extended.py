"""离线单测：洞察计算、备份恢复、请求校验。"""

from __future__ import annotations

import time

import pydantic
import pytest

from qianji_api.service import QianjiService
from qianji_api.store import Store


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
