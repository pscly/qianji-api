"""聚合统计：纯函数，输入是账单 dict 列表，输出可直接给前端/脚本用的结构。

钱迹的金额都是正数，方向由 type 决定：
  0 支出 / 1 收入 / 2 转账 / 3 不计入收支 / 4,6,7,9,10,11 借贷类
所以收支统计只算 type 0 和 1，转账和借贷单独归类。
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

CN_TZ = timezone(timedelta(hours=8))

TYPE_NAMES = {
    0: "expense",
    1: "income",
    2: "transfer",
    3: "not_counted",
    4: "loan_collection",
    6: "debt_principal",
    7: "loan_principal",
    9: "debt_repayment",
    10: "debt_interest",
    11: "loan_interest",
}

TYPE_LABELS_CN = {
    0: "支出",
    1: "收入",
    2: "转账",
    3: "不计入",
    4: "收款",
    6: "借入",
    7: "借出",
    9: "还款",
    10: "债务利息",
    11: "借款利息",
}


def _f(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _i(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _day(ts: int) -> str:
    return datetime.fromtimestamp(ts, CN_TZ).strftime("%Y-%m-%d")


def _month(ts: int) -> str:
    return datetime.fromtimestamp(ts, CN_TZ).strftime("%Y-%m")


def summarize(rows: Iterable[dict[str, Any]]) -> dict[str, Any]:
    expense = income = transfer = other = 0.0
    count = 0
    by_type: dict[str, float] = defaultdict(float)
    by_type_count: dict[str, int] = defaultdict(int)

    for b in rows:
        count += 1
        money = _f(b.get("money"))
        tcode = _i(b.get("type"))
        name = TYPE_NAMES.get(tcode, f"type_{tcode}")
        by_type[name] += money
        by_type_count[name] += 1
        if tcode == 0:
            expense += money
        elif tcode == 1:
            income += money
        elif tcode == 2:
            transfer += money
        else:
            other += money

    return {
        "count": count,
        "expense": round(expense, 2),
        "income": round(income, 2),
        "net": round(income - expense, 2),
        "transfer": round(transfer, 2),
        "other": round(other, 2),
        "by_type": {k: round(v, 2) for k, v in by_type.items()},
        "by_type_count": dict(by_type_count),
    }


def group_by_category(
    rows: Iterable[dict[str, Any]],
    category_names: dict[int, str] | None = None,
) -> list[dict[str, Any]]:
    """按分类聚合。

    钱迹的每个账本各有一套分类，同名分类在不同账本里 ID 不同（例如「三餐」在
    日常账本是 41793735、在小共享是 118735307）。按 cateid 分组会让同名分类
    在图表里重复出现好几次，所以这里**按 (类型, 名称) 合并**，并把所有来源 ID
    收集到 `cateids`，前端下钻时用整组 ID 过滤，不会漏掉另一个账本的账单。
    """
    names = category_names or {}
    buckets: dict[tuple[int, str], dict[str, Any]] = {}
    for b in rows:
        tcode = _i(b.get("type"))
        if tcode not in (0, 1):
            continue
        cid = _i(b.get("cateid"), -1)
        name = names.get(cid) or f"分类{cid}"
        key = (tcode, name)
        item = buckets.setdefault(
            key,
            {
                "cateid": cid,
                "cateids": [],
                "name": name,
                "type": tcode,
                "type_name": TYPE_NAMES.get(tcode, str(tcode)),
                "amount": 0.0,
                "count": 0,
                "_by_id": {},
            },
        )
        if cid not in item["cateids"]:
            item["cateids"].append(cid)
        item["amount"] = round(item["amount"] + _f(b.get("money")), 2)
        item["count"] += 1
        item["_by_id"][cid] = round(item["_by_id"].get(cid, 0.0) + _f(b.get("money")), 2)

    out = sorted(buckets.values(), key=lambda x: x["amount"], reverse=True)
    for item in out:
        # 主 cateid 取该名称下金额最大的那个，保证单值字段依然可用
        best = max(item["_by_id"].items(), key=lambda kv: kv[1], default=(item["cateid"], 0))
        item["cateid"] = best[0]
        item.pop("_by_id", None)
    return out


def group_by_asset(
    rows: Iterable[dict[str, Any]],
    asset_names: dict[int, str] | None = None,
) -> list[dict[str, Any]]:
    names = asset_names or {}
    buckets: dict[int, dict[str, Any]] = {}
    for b in rows:
        tcode = _i(b.get("type"))
        if tcode not in (0, 1):
            continue
        aid = _i(b.get("assetid"), -1)
        item = buckets.setdefault(
            aid,
            {"assetid": aid, "name": names.get(aid, f"资产{aid}"), "expense": 0.0, "income": 0.0, "net": 0.0, "count": 0},
        )
        money = _f(b.get("money"))
        if tcode == 0:
            item["expense"] = round(item["expense"] + money, 2)
        else:
            item["income"] = round(item["income"] + money, 2)
        item["count"] += 1
    for item in buckets.values():
        item["net"] = round(item["income"] - item["expense"], 2)
    return sorted(buckets.values(), key=lambda x: x["expense"], reverse=True)


def group_by_tag(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[str, dict[str, Any]] = {}
    for b in rows:
        tcode = _i(b.get("type"))
        if tcode not in (0, 1):
            continue
        extra = b.get("extra")
        tags = extra.get("tags") if isinstance(extra, dict) else None
        if not isinstance(tags, list) or not tags:
            continue
        for tag in tags:
            name = str(tag)
            item = buckets.setdefault(name, {"tag": name, "amount": 0.0, "count": 0})
            item["amount"] = round(item["amount"] + _f(b.get("money")), 2)
            item["count"] += 1
    return sorted(buckets.values(), key=lambda x: x["amount"], reverse=True)


def daily_series(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[str, dict[str, Any]] = {}
    for b in rows:
        tcode = _i(b.get("type"))
        if tcode not in (0, 1):
            continue
        day = _day(_i(b.get("time") or b.get("createtime")))
        item = buckets.setdefault(day, {"date": day, "expense": 0.0, "income": 0.0, "count": 0})
        money = _f(b.get("money"))
        if tcode == 0:
            item["expense"] = round(item["expense"] + money, 2)
        else:
            item["income"] = round(item["income"] + money, 2)
        item["count"] += 1
    return [buckets[k] for k in sorted(buckets)]


def monthly_series(rows: Iterable[dict[str, Any]], months: int = 12) -> list[dict[str, Any]]:
    """按月聚合支出/收入。

    以**当前月份**为右端点，往前取 N 个月，中间没有数据的月份补 0。
    早期实现是「取数据里最后 N 个月」，账本很久没记账时会显示成几年前的乱序月份，
    和「最近 6 个月」这个标题对不上。
    """
    buckets: dict[str, dict[str, Any]] = {}
    for b in rows:
        tcode = _i(b.get("type"))
        if tcode not in (0, 1):
            continue
        month = _month(_i(b.get("time") or b.get("createtime")))
        item = buckets.setdefault(month, {"month": month, "expense": 0.0, "income": 0.0, "count": 0})
        money = _f(b.get("money"))
        if tcode == 0:
            item["expense"] = round(item["expense"] + money, 2)
        else:
            item["income"] = round(item["income"] + money, 2)
        item["count"] += 1

    if not months:
        return [buckets[k] for k in sorted(buckets)]

    # 从当前月往前推 N 个月，保证连续、升序、且右端是本月
    now = datetime.now(CN_TZ)
    keys: list[str] = []
    for back in range(months - 1, -1, -1):
        y, m = now.year, now.month - back
        while m <= 0:
            m += 12
            y -= 1
        keys.append(f"{y:04d}-{m:02d}")

    earliest = keys[0]
    out: list[dict[str, Any]] = []
    for k in keys:
        out.append(buckets.get(k) or {"month": k, "expense": 0.0, "income": 0.0, "count": 0})
    # 比窗口更早的数据不显示（保持「最近 N 个月」的语义）
    _ = earliest
    return out


def weekday_profile(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """按星期几看支出分布，用于发现消费节奏。"""
    names = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
    buckets = {i: {"weekday": i, "name": names[i], "expense": 0.0, "count": 0} for i in range(7)}
    for b in rows:
        if _i(b.get("type")) != 0:
            continue
        ts = _i(b.get("time") or b.get("createtime"))
        idx = datetime.fromtimestamp(ts, CN_TZ).weekday()
        buckets[idx]["expense"] = round(buckets[idx]["expense"] + _f(b.get("money")), 2)
        buckets[idx]["count"] += 1
    return [buckets[i] for i in range(7)]
