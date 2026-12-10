"""离线单测：图片 URL 构造、导出渲染、CLI 参数解析。"""

from __future__ import annotations

import json
import time

import pytest

from qianji_api import images
from qianji_api.cli import build_parser, _filter_params, _type_name, _ts
from qianji_api.server import _export_payload
from qianji_api.service import QianjiService

# ---------------- 图片 ----------------


def test_style_alias_normalization():
    assert images.normalize_style("small") == ("small", "webpsmall240")
    assert images.normalize_style("medium") == ("medium", "webpmd640")
    assert images.normalize_style("origin") == ("origin", "webporigin")
    # 别名
    assert images.normalize_style("thumb") == ("small", "webpsmall240")
    assert images.normalize_style("md") == ("medium", "webpmd640")
    assert images.normalize_style("full") == ("origin", "webporigin")
    assert images.normalize_style(None) == ("small", "webpsmall240")


def test_style_rejects_unknown():
    with pytest.raises(ValueError):
        images.normalize_style("huge")


def test_build_url_appends_style():
    """裸 key 会 401，必须带 !样式 后缀——这是本项目最关键的图片知识。"""
    url = images.build_url("_abc", "origin")
    assert url == "http://billimg.qianjiapp.com/_abc!webporigin"
    assert url.endswith("!webporigin")


def test_build_url_keeps_existing_style():
    url = images.build_url("_abc!webporigin", "small")
    assert url.count("!") == 1
    assert url.endswith("!webporigin")


def test_build_url_rejects_empty_key():
    with pytest.raises(ValueError):
        images.build_url("")


def test_images_for_expands_all_styles():
    bill = {"images": ["_a", "_b"]}
    items = images.images_for(bill)
    assert len(items) == 2
    assert items[0]["key"] == "_a"
    for alias in ("small", "medium", "origin"):
        assert f"!{images.STYLES[alias]}" in items[0][alias]


def test_images_for_handles_missing_or_bad():
    assert images.images_for({}) == []
    assert images.images_for({"images": None}) == []
    assert images.images_for({"images": ["", None]}) == []


def test_image_cache_roundtrip(tmp_path):
    cache = images.ImageCache(tmp_path / "c")
    assert cache.get("_k", "small") is None
    cache.put("_k", "small", b"RIFFxxxxWEBP")
    got = cache.get("_k", "small")
    assert got is not None and got[0] == b"RIFFxxxxWEBP"
    assert cache.stats()["files"] == 1
    assert cache.purge() == 1
    assert cache.get("_k", "small") is None


def test_image_cache_evicts_when_over_limit(tmp_path):
    """缓存必须有上限，否则长期运行会把磁盘塞满。"""
    cache = images.ImageCache(tmp_path / "c", max_files=3)
    for i in range(6):
        cache.put(f"_k{i}", "small", b"x" * 10)
        time.sleep(0.01)
    assert cache.stats()["files"] <= 3
    # 最新的应该还在
    assert cache.get("_k5", "small") is not None


# ---------------- key 校验 ----------------


def test_validate_key_accepts_normal_key():
    assert images.validate_key("_6805f110a9204e9cabe5cbb32c4ac3b7") == "_6805f110a9204e9cabe5cbb32c4ac3b7"
    assert images.validate_key("_a-b.c!webporigin") == "_a-b.c!webporigin"


@pytest.mark.parametrize(
    "bad",
    ["", "   ", "../etc/passwd", "http://evil.com/a", "a?token=1", "a/b", "a b", "a%2Fb", "x" * 201],
)
def test_validate_key_rejects_bad(bad):
    with pytest.raises(ValueError):
        images.validate_key(bad)


def test_build_url_rejects_bad_key():
    with pytest.raises(ValueError):
        images.build_url("../../etc/passwd")


def test_images_for_skips_invalid_keys():
    bill = {"images": ["_good", "../bad", None, "", "_also_good"]}
    items = images.images_for(bill)
    assert [i["key"] for i in items] == ["_good", "_also_good"]


def test_image_error_carries_status():
    err = images.ImageError("boom", status=404)
    assert err.status == 404
    assert isinstance(err, RuntimeError)


# ---------------- 访问密钥（Cookie 通道） ----------------


def test_require_key_accepts_header_and_cookie(monkeypatch):
    from fastapi import HTTPException

    from qianji_api import server

    monkeypatch.setattr(server, "API_KEY", "secret")
    # 请求头
    server.require_key(x_api_key="secret", authorization=None, qj_key=None)
    # Cookie（浏览器 <img> 唯一能带的方式）
    server.require_key(x_api_key=None, authorization=None, qj_key="secret")
    # Bearer
    server.require_key(x_api_key=None, authorization="Bearer secret", qj_key=None)

    with pytest.raises(HTTPException):
        server.require_key(x_api_key=None, authorization=None, qj_key="wrong")
    with pytest.raises(HTTPException):
        server.require_key(x_api_key=None, authorization=None, qj_key=None)


def test_require_key_off_when_no_key_configured(monkeypatch):
    from qianji_api import server

    monkeypatch.setattr(server, "API_KEY", "")
    server.require_key(x_api_key=None, authorization=None, qj_key=None)  # 不抛


# ---------------- 导出截断 ----------------


def _row(i: int) -> dict:
    return {"date": "2026-12-01 10:00:00", "type_name": "支出", "money": 1.0, "category": "c",
            "asset": "a", "remark": "", "book": "b", "tags": [], "images": [], "id": str(i), "type": 0}


def test_export_json_reports_truncation():
    out = _export_payload("json", [_row(1), _row(2)], {}, "t", total=10)
    data = json.loads(out)
    assert data["count"] == 2
    assert data["total"] == 10
    assert data["truncated"] is True


def test_export_json_not_truncated():
    out = _export_payload("json", [_row(1)], {}, "t", total=1)
    assert json.loads(out)["truncated"] is False


def test_export_md_warns_when_truncated():
    out = _export_payload("md", [_row(1)], {}, "t", total=50)
    assert "只导出前 1 条" in out


def test_export_md_no_warning_when_complete():
    out = _export_payload("md", [_row(1)], {}, "t", total=1)
    assert "只导出前" not in out


# ---------------- 导出 ----------------


def _svc(tmp_path, rows):
    svc = QianjiService(str(tmp_path / "t.db"))
    if rows:
        svc.store.upsert_bills(rows)
    svc.refresh_if_stale = lambda force=False: None
    svc.meta = lambda refresh=False: {
        "category_names": {"1": "三餐"},
        "asset_names": {"100": "微信"},
        "books": [{"bookid": -1, "name": "日常账本"}],
    }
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
        "remark": "午饭",
        "extra": {"tags": ["测试"]},
        "images": ["_img1"],
    }
    base.update(kw)
    return base


def test_export_rows_resolves_names(tmp_path):
    svc = _svc(tmp_path, [_bill(bid="1")])
    rows = svc.export_rows()
    assert rows[0]["category"] == "三餐"
    assert rows[0]["asset"] == "微信"
    assert rows[0]["book"] == "日常账本"
    assert rows[0]["type_name"] == "支出"
    assert rows[0]["images"] == ["_img1"]
    assert len(rows[0]["date"]) == 19


def test_digest_shape(tmp_path):
    svc = _svc(tmp_path, [_bill(bid="1"), _bill(bid="2", money=30)])
    d = svc.digest(limit=5)
    assert d["summary"]["count"] == 2
    assert d["summary"]["expense"] == 40
    assert d["top_categories"][0]["name"] == "三餐"
    assert len(d["recent"]) == 2


def test_export_csv_has_bom_and_header():
    rows = [
        {"date": "2026-12-01 10:00:00", "type_name": "支出", "money": 12.5, "category": "三餐",
         "asset": "微信", "remark": "午饭", "book": "日常", "tags": ["a"], "images": ["_x"], "id": "1"},
    ]
    out = _export_payload("csv", rows, {}, "t")
    assert out.startswith("\ufeff")
    assert "时间" in out and "午饭" in out


def test_export_md_has_summary_and_table():
    rows = [
        {"date": "2026-12-01 10:00:00", "type_name": "支出", "money": 12.5, "category": "三餐",
         "asset": "微信", "remark": "午饭", "book": "日常", "tags": [], "images": [], "id": "1", "type": 0},
        {"date": "2026-12-02 10:00:00", "type_name": "收入", "money": 100, "category": "工资",
         "asset": "银行", "remark": "工资", "book": "日常", "tags": [], "images": [], "id": "2", "type": 1},
    ]
    out = _export_payload("md", rows, {}, "钱迹账单 2026-12")
    assert "# 钱迹账单 2026-12" in out
    assert "支出合计：12.50" in out
    assert "收入合计：100.00" in out
    assert "| 时间 | 类型 |" in out


def test_export_md_escapes_pipe():
    rows = [
        {"date": "d", "type_name": "支出", "money": 1, "category": "c", "asset": "a",
         "remark": "a|b", "book": "bk", "tags": [], "images": [], "id": "1", "type": 0},
    ]
    out = _export_payload("md", rows, {}, "t")
    assert "a\\|b" in out


def test_export_json_is_valid():
    rows = [{"id": "1", "money": 1.5, "date": "d", "type": 0, "type_name": "支出",
             "category": "c", "asset": "a", "remark": "", "book": "b", "tags": [], "images": []}]
    out = _export_payload("json", rows, {}, "t")
    data = json.loads(out)
    assert data["count"] == 1 and data["items"][0]["id"] == "1"


def test_export_jsonl_one_per_line():
    rows = [{"id": "1"}, {"id": "2"}]
    out = _export_payload("jsonl", rows, {}, "t")
    lines = [ln for ln in out.splitlines() if ln.strip()]
    assert len(lines) == 2
    assert json.loads(lines[0])["id"] == "1"


# ---------------- CLI ----------------


def test_cli_parser_accepts_json_after_subcommand():
    args = build_parser().parse_args(["bills", "--limit", "5", "--json"])
    assert args.json is True
    assert args.limit == 5


def test_cli_parser_accepts_json_before_subcommand():
    args = build_parser().parse_args(["--json", "bills", "--limit", "5"])
    assert args.json is True


def test_cli_parser_default_base():
    args = build_parser().parse_args(["status"])
    assert args.base.startswith("http")


def test_cli_month_converts_to_range():
    args = build_parser().parse_args(["bills", "--month", "2026-02"])
    p = _filter_params(args)
    assert p["since"] == "2026-02-01"
    assert p["until"] == "2026-02-28"  # 2026 非闰年


def test_cli_ignores_empty_filters():
    args = build_parser().parse_args(["bills"])
    p = _filter_params(args)
    assert "since" not in p and "tag" not in p


def test_cli_type_names():
    assert _type_name(0) == "支出"
    assert _type_name(1) == "收入"
    assert _type_name(99) == "99"


def test_cli_ts_format():
    assert _ts(1796374529).startswith("2026-")
    assert _ts("bad") == "bad"
