"""资产负债表：把资产按真实语义拆成「资产 / 负债 / 净资产」。

钱迹的 `asset/list` 每条有两个关键字段：

- `type`：`1` = 资金账户（现金、微信、支付宝、银行卡…），`2` = 信用账户（信用卡、花呗…）
- `incount`：**是否计入总资产**。用户可以把某个账户从总览里排除
- `money`：余额。资金账户通常 ≥ 0；信用账户通常是**负数**（欠款）

以前 `assets_total` 只是把所有 `money` 直接相加，两个问题：
1. 忽略了 `incount=0`——被排除的账户仍然被算进总额
2. 负债和资产混在一起，看不出「我有多少、欠多少」

这里给出拆分口径。**净资产 = 资产 − 负债**，负债取绝对值展示。
"""

from __future__ import annotations

from typing import Any

# type 语义
TYPE_FUND = 1
TYPE_CREDIT = 2

# stype 到中文名（来自客户端常量与实测样本，未知的就显示「其他」）
STYPE_LABELS: dict[int, str] = {
    11: "现金",
    12: "储蓄卡",
    13: "支付宝",
    14: "微信",
    102: "微信零钱通",
    103: "余额宝",
    21: "信用卡",
    22: "花呗",
    23: "白条",
    24: "借呗",
}


def _num(v: Any) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _is_credit(asset: dict[str, Any]) -> bool:
    """信用账户判定：type==2 或有 credit 配置。"""
    try:
        if int(asset.get("type") or 0) == TYPE_CREDIT:
            return True
    except (TypeError, ValueError):
        pass
    credit = asset.get("credit")
    return isinstance(credit, dict) and bool(credit)


def _included(asset: dict[str, Any]) -> bool:
    """incount 缺省视为计入；显式 0 表示用户排除了它。"""
    raw = asset.get("incount")
    if raw is None:
        return True
    try:
        return int(raw) != 0
    except (TypeError, ValueError):
        return True


def summarize_assets(assets: list[dict[str, Any]]) -> dict[str, Any]:
    """把资产列表拆成资产 / 负债 / 排除项三组，并给出净资产。"""
    funds: list[dict[str, Any]] = []
    credits: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []

    for a in assets or []:
        if not isinstance(a, dict):
            continue
        money = _num(a.get("money"))
        is_credit = _is_credit(a)
        credit_cfg = a.get("credit") if isinstance(a.get("credit"), dict) else {}
        stype = a.get("stype")
        try:
            stype_i = int(stype) if stype is not None else 0
        except (TypeError, ValueError):
            stype_i = 0

        item = {
            "id": a.get("id"),
            "name": a.get("name"),
            "money": round(money, 2),
            "kind": "credit" if is_credit else "fund",
            "stype": stype_i,
            "stype_name": STYPE_LABELS.get(stype_i, "其他"),
            "included": _included(a),
            "currency": a.get("currency") or "CNY",
        }
        # 信用卡额度与已用额度（money 为负表示已用）
        limit = credit_cfg.get("limit")
        if is_credit and limit is not None:
            lim = _num(limit)
            used = abs(min(money, 0.0))
            item["credit_limit"] = round(lim, 2)
            item["credit_used"] = round(used, 2)
            item["credit_available"] = round(max(lim - used, 0.0), 2)
            if lim > 0:
                item["credit_usage_pct"] = round(used / lim * 100, 1)

        if not item["included"]:
            excluded.append(item)
        elif is_credit:
            credits.append(item)
        else:
            funds.append(item)

    # 资金账户余额可能为负（透支/记账不完整），如实累加；负债按绝对值展示更符合直觉
    fund_total = sum(i["money"] for i in funds)
    debt_total = sum(abs(min(i["money"], 0.0)) for i in credits)
    # 信用账户若出现正数（多还了），计入资产
    credit_positive = sum(max(i["money"], 0.0) for i in credits)

    # 负余额的资金账户单独列出来：这些通常是「记账不完整」或「透支」，
    # 直接混在资产合计里会让总数看起来是负的，容易误解
    overdraft = [i for i in funds if i["money"] < 0]
    positive = [i for i in funds if i["money"] >= 0]
    positive_total = sum(i["money"] for i in positive)
    overdraft_total = sum(i["money"] for i in overdraft)

    assets_total = fund_total + credit_positive
    net = assets_total - debt_total

    return {
        "assets_total": round(assets_total, 2),
        "debt_total": round(debt_total, 2),
        "net_worth": round(net, 2),
        # 拆开看更清楚：多少是真资产，多少是负余额
        "positive_total": round(positive_total, 2),
        "overdraft_total": round(overdraft_total, 2),
        "overdraft_count": len(overdraft),
        "fund_count": len(funds),
        "credit_count": len(credits),
        "excluded_count": len(excluded),
        "excluded_total": round(sum(i["money"] for i in excluded), 2),
        "funds": funds,
        "credits": credits,
        "excluded": excluded,
        "credit_limit_total": round(sum(i.get("credit_limit") or 0 for i in credits), 2),
        "credit_used_total": round(sum(i.get("credit_used") or 0 for i in credits), 2),
        "note": (
            "assets_total 为资金账户余额之和 + 信用账户正余额；"
            "debt_total 为信用账户欠款（取绝对值）；net_worth = assets_total − debt_total。"
            "负余额的资金账户通常是记账不完整，已在 overdraft_total 单列。"
        ),
    }

