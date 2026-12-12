"""保证 docs/AI接入指南.md 与真实接口一致，防止文档过期。

文档里写了端点名、参数名、CLI 命令，这些改名后文档不会自动更新，
所以用测试把它们钉住。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DOC = ROOT / "docs" / "AI接入指南.md"
AI_HTML = ROOT / "qianji_api" / "static" / "ai.html"


@pytest.fixture(scope="module")
def doc() -> str:
    assert DOC.exists(), "docs/AI接入指南.md 不见了"
    return DOC.read_text(encoding="utf-8")


def test_doc_mentions_all_core_endpoints(doc: str):
    """文档必须覆盖增删改查、备份、导出这几个核心能力。"""
    required = [
        "/api/v1/options",
        "/api/v1/bills",
        "/api/v1/bills/batch-create",
        "/api/v1/bills/batch-delete",
        "/api/v1/backup",
        "/api/v1/export",
        "/api/v1/digest",
        "/api/v1/balance",
    ]
    missing = [p for p in required if p not in doc]
    assert not missing, f"文档缺少端点: {missing}"


def test_doc_warns_about_book_isolation(doc: str):
    """分类按账本隔离是最大的坑，文档必须讲清楚。"""
    assert "按账本隔离" in doc or "独立的一套分类" in doc
    assert "同名" in doc
    # 必须给出「直接用名称」这个解法
    assert "传名字" in doc or "传中文名" in doc or "直接传分类名" in doc


def test_doc_mentions_dry_run(doc: str):
    """写操作要先预览，这个约定必须写。"""
    assert "dry_run" in doc
    assert doc.count("dry_run") >= 3, "至少新增/修改两处都要提"


def test_doc_mentions_type_semantics(doc: str):
    """金额正数 + type 定方向，容易搞错。"""
    assert "正数" in doc
    for t in ("0", "1", "2", "3"):
        assert f"`{t}`" in doc or f"type={t}" in doc or "`type`" in doc


def test_doc_lists_cli_commands(doc: str):
    for cmd in ("add", "delete", "options", "bills", "export"):
        assert f"qianji {cmd}" in doc, f"文档缺少 CLI 命令 {cmd}"


def test_doc_has_prompt_template(doc: str):
    """给模型的提示词模板必须存在，这是接入的关键交付物。"""
    assert "提示词" in doc
    assert "Base URL" in doc


def test_doc_code_blocks_are_balanced(doc: str):
    fences = doc.count("```")
    assert fences % 2 == 0, "代码围栏没有成对"


def test_ai_html_is_generated_from_doc(doc: str):
    """ai.html 应由 md 生成；改了 md 忘记重新生成时这里会失败。"""
    assert AI_HTML.exists(), "ai.html 不存在，先跑 scripts/build_ai_doc.py"
    html = AI_HTML.read_text(encoding="utf-8")
    # 取 md 的第一个二级标题，生成的 html 里应该也有
    m = re.search(r"^## (.+)$", doc, re.M)
    assert m, "文档没有二级标题"
    title = m.group(1).strip()
    assert title in html, f"ai.html 里找不到章节「{title}」，可能忘了重新生成"


def test_ai_html_has_no_raw_markdown():
    html = AI_HTML.read_text(encoding="utf-8")
    body = html.split("<body>", 1)[-1]
    assert "```" not in body, "渲染后不应残留代码围栏"
    assert "**" not in body, "渲染后不应残留加粗标记"
