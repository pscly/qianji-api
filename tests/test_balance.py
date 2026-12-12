"""资产负债表口径的单元测试。

重点验证两件以前做错的事：
1. `incount=0` 的账户要被排除，不能算进总额
2. 信用账户（type=2）要按负债处理，不能和资金账户混在一起相加
"""

from __future__ import annotations

from qianji_api.balance import summarize_assets


def _fund(id_, name, money, stype=11, incount=1):
    return {"id": id_, "name": name, "money": money, "type": 1, "stype": stype, "incount": incount}


def _credit(id_, name, money, limit=10000, stype=21, incount=1):
    return {
        "id": id_, "name": name, "money": money, "type": 2, "stype": stype,
        "incount": incount, "credit": {"limit": limit, "paydate2": "8"},
    }


def test_splits_funds_and_credits():
    r = summarize_assets([_fund(1, "现金", 500), _credit(2, "信用卡", -1200)])
    assert r["assets_total"] == 500
    assert r["debt_total"] == 1200
    assert r["net_worth"] == -700
    assert r["fund_count"] == 1
    assert r["credit_count"] == 1


def test_excluded_account_not_counted():
    """incount=0 表示用户把它排除在总资产之外。"""
    r = summarize_assets([_fund(1, "现金", 500), _fund(2, "境外卡", 9999, incount=0)])
    assert r["assets_total"] == 500
    assert r["excluded_count"] == 1
    assert r["excluded_total"] == 9999
    assert [i["name"] for i in r["excluded"]] == ["境外卡"]


def test_incount_missing_counts_as_included():
    a = {"id": 1, "name": "现金", "money": 100, "type": 1}
    r = summarize_assets([a])
    assert r["assets_total"] == 100
    assert r["excluded_count"] == 0


def test_credit_detected_by_credit_config():
    """没有 type=2 但有 credit 配置，也按信用账户处理。"""
    a = {"id": 1, "name": "某卡", "money": -500, "credit": {"limit": 5000}}
    r = summarize_assets([a])
    assert r["credit_count"] == 1
    assert r["debt_total"] == 500


def test_credit_limit_and_usage():
    r = summarize_assets([_credit(1, "信用卡", -3000, limit=10000)])
    c = r["credits"][0]
    assert c["credit_limit"] == 10000
    assert c["credit_used"] == 3000
    assert c["credit_available"] == 7000
    assert c["credit_usage_pct"] == 30.0
    assert r["credit_limit_total"] == 10000
    assert r["credit_used_total"] == 3000


def test_overdraft_fund_listed_separately():
    """资金账户为负时单列，不藏在 assets_total 里。"""
    r = summarize_assets([_fund(1, "微信", -29835, stype=14), _fund(2, "现金", 892, incount=0)])
    assert r["assets_total"] == -29835
    assert r["overdraft_count"] == 1
    assert r["overdraft_total"] == -29835
    assert r["positive_total"] == 0


def test_overdrafted_credit_with_positive_balance():
    """多还款导致信用账户为正：计入资产，不算负债。"""
    r = summarize_assets([_credit(1, "信用卡", 300, limit=5000)])
    assert r["debt_total"] == 0
    assert r["assets_total"] == 300
    assert r["net_worth"] == 300


def test_empty_assets():
    r = summarize_assets([])
    assert r["assets_total"] == 0
    assert r["debt_total"] == 0
    assert r["net_worth"] == 0
    assert r["funds"] == [] and r["credits"] == []


def test_ignores_junk_rows():
    r = summarize_assets([None, "x", {}, _fund(1, "现金", 10)])  # type: ignore[list-item]
    assert r["assets_total"] == 10


def test_stype_labels():
    r = summarize_assets([_fund(1, "微信", 10, stype=14), _credit(2, "花呗", -100, stype=22)])
    names = {i["name"]: i["stype_name"] for i in r["funds"] + r["credits"]}
    assert names["微信"] == "微信"
    assert names["花呗"] == "花呗"


def test_unknown_stype_falls_back():
    r = summarize_assets([_fund(1, "某账户", 1, stype=999)])
    assert r["funds"][0]["stype_name"] == "其他"


def test_net_worth_formula():
    """净资产 = 资金账户合计 + 信用正余额 − 信用欠款。"""
    assets = [
        _fund(1, "现金", 1000),
        _fund(2, "微信", -200),
        _credit(3, "信用卡", -3000, limit=10000),
        _credit(4, "多还的卡", 50, limit=1000),
    ]
    r = summarize_assets(assets)
    assert r["assets_total"] == 800 + 50      # 资金 1000-200，加信用正余额 50
    assert r["debt_total"] == 3000
    assert r["net_worth"] == 850 - 3000

