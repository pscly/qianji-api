"""AI 助手离线单测：知识库、工具调度、SSE 解析、工具循环。

全部不联网：上游请求用假的 response 对象替换。
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from qianji_api.ai import AiService, TOOLS
from qianji_api.store import Store


class FakeResponse:
    """模拟 requests.Response 的上下文管理器 + 行迭代。"""

    def __init__(self, lines: list[bytes], status: int = 200):
        self._lines = lines
        self.status_code = status
        self.text = ""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_lines(self, decode_unicode: bool = False):
        for line in self._lines:
            yield line


def sse(*chunks: dict[str, Any]) -> list[bytes]:
    out = []
    for c in chunks:
        out.append(("data: " + json.dumps(c, ensure_ascii=False)).encode())
        out.append(b"")
    out.append(b"data: [DONE]")
    out.append(b"")
    return out


class FakeService:
    """只提供 AiService 需要的那几个方法。"""

    def __init__(self, store: Store):
        self.store = store

    def meta(self):
        return {
            "category_names": {"1001": "三餐", "1002": "交通", "3001": "三餐"},
            "asset_names": {"2001": "现金"},
            "books": [{"bookid": -1, "name": "日常账本"}],
            "categories": [
                {"id": 1001, "name": "三餐", "bookid": -1},
                {"id": 3001, "name": "三餐", "bookid": 99},
                {"id": 1002, "name": "交通", "bookid": -1},
            ],
        }

    def stats_overview(self):
        return {"this_month": {"expense": 123.45}, "all_time": {"expense": 999}}

    def list_bills(self, **filters):
        cid = filters.get("cateid")
        rows = [
            {"id": "1", "time": 1796000000, "money": 25.5, "type": 0, "cateid": 1001,
             "assetid": 2001, "remark": "午饭", "extra": {"tags": ["测试"]}},
            {"id": "2", "time": 1796100000, "money": 3000.0, "type": 1, "cateid": 3001,
             "assetid": 2001, "remark": "工资", "extra": {}},
        ]
        if cid is not None:
            rows = [r for r in rows if r["cateid"] == cid]
        return {"items": rows, "total": len(rows), "limit": 30, "offset": 0, "has_more": False}

    def stats_by_category(self, since=None, until=None, book_id=None):
        return {"total": 0, "items": []}

    def stats_trend(self, months=12, book_id=None):
        return {"items": []}

    def stats_daily(self, since=None, until=None, book_id=None):
        return {"items": []}

    def stats_insights(self):
        return {"streak_days": 3}

    def budgets(self, year=None, month=None, book_id=None):
        return {"items": []}

    def balance(self):
        return {"assets_total": 5000, "debt_total": 1000, "net_worth": 4000, "funds": []}

    def books(self):
        return [{"bookid": -1, "name": "日常账本"}]

    def resolve_category(self, name, book_id=None):
        raise ValueError("not found")


@pytest.fixture()
def store(tmp_path):
    st = Store(tmp_path / "t.db")
    st.upsert_bills([
        {
            "id": "1", "time": 1796000000, "money": 25.5, "type": 0,
            "cateid": 1001, "assetid": 2001, "bookid": -1,
            "remark": "午饭", "raw": "{}",
        },
        {
            "id": "2", "time": 1796100000, "money": 3000.0, "type": 1,
            "cateid": 1002, "assetid": 2001, "bookid": -1,
            "remark": "工资", "raw": "{}",
        },
    ])
    return st


def test_default_model_is_deepseek_flash(store, monkeypatch):
    monkeypatch.delenv("QIANJI_AI_MODEL", raising=False)
    ai = AiService(FakeService(store), api_key="x")
    cfg = ai.config()
    assert cfg["default_model"] == "deepseek-v4.1-flash"
    assert cfg["models"][0]["id"] == "deepseek-v4.1-flash"
    assert cfg["last_model"] is None


def test_preferred_model_persists_and_wins(store):
    ai = AiService(FakeService(store), api_key="x")
    ai.set_preferred_model("deepseek-v4-pro")
    assert ai.config()["last_model"] == "deepseek-v4-pro"
    # 换一个实例（模拟服务重启/换设备）仍然读到
    again = AiService(FakeService(store), api_key="x")
    assert again.config()["last_model"] == "deepseek-v4-pro"
    with pytest.raises(ValueError):
        ai.set_preferred_model("")


def test_knowledge_aggregates_months_and_categories(store):
    ai = AiService(FakeService(store), api_key="x")
    k = ai.knowledge()
    assert k["available"] is True
    assert k["bill_count"] == 2
    assert round(sum(m["expense"] for m in k["months"]), 2) == 25.5
    assert round(sum(m["income"] for m in k["months"]), 2) == 3000.0
    assert k["top_categories"][0]["category"] == "三餐"
    assert k["assets"]["net_worth"] == 4000


def test_knowledge_cached_until_invalidated(store):
    ai = AiService(FakeService(store), api_key="x")
    first = ai.knowledge()
    second = ai.knowledge()
    assert first is second
    ai.invalidate_knowledge()
    assert ai.knowledge() is not first


def test_tool_registry_shape():
    names = {t["function"]["name"] for t in TOOLS}
    assert {"overview", "query_bills", "upstream_usage", "budget", "knowledge"} <= names
    for t in TOOLS:
        assert t["type"] == "function"
        assert t["function"]["parameters"]["type"] == "object"


def test_run_tool_unknown_returns_error(store):
    ai = AiService(FakeService(store), api_key="x")
    out = ai.run_tool("nope", {})
    assert "error" in out


def test_query_bills_by_category_across_books(store):
    ai = AiService(FakeService(store), api_key="x")
    out = ai.run_tool("query_bills", {"category": "三餐"})
    # 同名分类在两个账本里各有一笔，必须都命中
    assert out["total"] == 2
    assert {i["remark"] for i in out["items"]} == {"午饭", "工资"}


def test_run_tool_category_not_found_is_reported(store):
    ai = AiService(FakeService(store), api_key="x")
    out = ai.run_tool("query_bills", {"category": "不存在"})
    assert "error" in out and "不存在" in out["error"]


def test_upstream_usage_without_key(store):
    ai = AiService(FakeService(store), api_key="")
    out = ai.upstream_usage()
    assert out["ok"] is False


def test_stream_once_parses_content_reasoning_and_usage(store, monkeypatch):
    ai = AiService(FakeService(store), api_key="x")
    lines = sse(
        {"choices": [{"delta": {"reasoning_content": "想"}}]},
        {"choices": [{"delta": {"content": "你好"}}]},
        {"choices": [{"delta": {"content": "，世界"}}], "usage": {"total_tokens": 9}},
        {"choices": [{"delta": {}, "finish_reason": "stop"}]},
    )
    monkeypatch.setattr(ai, "_post", lambda *a, **kw: FakeResponse(lines))
    events = list(ai._stream_once("glm-5.3", [{"role": "user", "content": "hi"}]))
    result = events[-1]
    assert result["type"] == "result"
    assert result["content"] == "你好，世界"
    assert result["reasoning"] == "想"
    assert result["usage"]["total_tokens"] == 9


def test_stream_once_accumulates_tool_calls(store, monkeypatch):
    ai = AiService(FakeService(store), api_key="x")
    lines = sse(
        {"choices": [{"delta": {"tool_calls": [
            {"index": 0, "id": "c1", "function": {"name": "overview", "arguments": ""}}
        ]}}]},
        {"choices": [{"delta": {"tool_calls": [
            {"index": 0, "function": {"arguments": "{\"a\": "}}
        ]}}]},
        {"choices": [{"delta": {"tool_calls": [
            {"index": 0, "function": {"arguments": "1}"}}
        ]}}]},
        {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
    )
    monkeypatch.setattr(ai, "_post", lambda *a, **kw: FakeResponse(lines))
    result = list(ai._stream_once("m", []))[-1]
    calls = result["tool_calls"]
    assert len(calls) == 1
    assert calls[0]["function"]["name"] == "overview"
    assert calls[0]["_parsed"] == {"a": 1}


def test_chat_stream_runs_tool_then_answers(store, monkeypatch):
    ai = AiService(FakeService(store), api_key="x")
    rounds = []

    def fake_post(model, messages, stream=True):
        rounds.append(list(messages))
        if len(rounds) == 1:
            return FakeResponse(sse(
                {"choices": [{"delta": {"tool_calls": [
                    {"index": 0, "id": "c1", "function": {"name": "overview", "arguments": "{}"}}
                ]}}]},
                {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
            ))
        return FakeResponse(sse(
            {"choices": [{"delta": {"content": "本月支出 123.45 元"}}]},
            {"choices": [{"delta": {}, "finish_reason": "stop"}],
             "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}},
        ))

    monkeypatch.setattr(ai, "_post", fake_post)
    events = list(ai.chat_stream([{"role": "user", "content": "本月花了多少"}], model="m"))
    kinds = [e["type"] for e in events]
    assert "tool_call" in kinds and "tool_result" in kinds
    assert kinds[-1] == "done"
    assert events[-1]["text"] == "本月支出 123.45 元"
    # 第二轮请求里必须带上 tool 结果
    assert any(m.get("role") == "tool" for m in rounds[1])


def test_chat_stream_surfaces_upstream_error(store, monkeypatch):
    ai = AiService(FakeService(store), api_key="x")
    monkeypatch.setattr(ai, "_post", lambda *a, **kw: FakeResponse([], status=500))
    bad = FakeResponse([], status=500)
    bad.text = "boom"
    monkeypatch.setattr(ai, "_post", lambda *a, **kw: bad)
    events = list(ai.chat_stream([{"role": "user", "content": "hi"}], model="m"))
    assert events[-1]["type"] == "error"
    assert "500" in events[-1]["message"]


def test_chat_stream_without_key(store):
    ai = AiService(FakeService(store), api_key="")
    events = list(ai.chat_stream([{"role": "user", "content": "hi"}], model="m"))
    assert events[-1]["type"] == "error"


def test_usage_ledger_and_conversation_persist(store):
    store.ai_append_message("conv1", "user", "你好")
    store.ai_append_message("conv1", "assistant", "在")
    store.ai_log_usage("glm-5.3", {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}, 1.2, "conv1")
    assert [m["role"] for m in store.ai_messages("conv1")] == ["user", "assistant"]
    convs = store.ai_conversations()
    assert convs[0]["conversation_id"] == "conv1"
    assert convs[0]["title"] == "你好"
    summary = store.ai_usage_summary()
    assert summary["calls"] == 1 and summary["total_tokens"] == 5
    assert store.ai_delete_conversation("conv1") == 2
    assert store.ai_messages("conv1") == []
