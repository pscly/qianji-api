"""保证仓库里不会混进个人 / 部署环境信息。

这些值一旦提交就进了历史，事后很难彻底清掉（要改写历史 + 强推）。
与其每次靠人眼扫，不如让测试拦住。
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

# 真实敏感片段（只放特征，不放完整值）
FORBIDDEN = [
    r"pscly@outlook\.com",          # 个人邮箱
    r"cly12345",                    # 明文密码样本
    r"220219386210d4f861bfd",       # 真实 userid
    r"493228c3-51a3-4245-8527",     # 真实 devid
    r"192\.168\.4\.11",             # 本机部署地址
]

# 允许出现的文件（示例文件里的占位符）
SKIP_DIRS = {".git", "data", "node_modules", "__pycache__", ".venv", "backups", "image_cache"}
# 本文件自身会列出这些模式，必须排除，否则自己命中自己
SKIP_FILES = {"test_secrets.py"}
SCAN_SUFFIX = {".py", ".html", ".md", ".js", ".yml", ".yaml", ".json", ".example", ".txt", ".css"}


def iter_files() -> list[Path]:
    out: list[Path] = []
    for p in ROOT.rglob("*"):
        if not p.is_file():
            continue
        if p.name in SKIP_FILES:
            continue
        if any(part in SKIP_DIRS for part in p.parts):
            continue
        if p.suffix.lower() in SCAN_SUFFIX or p.name in (".env.example", ".gitignore"):
            out.append(p)
    return out


@pytest.mark.parametrize("pattern", FORBIDDEN)
def test_working_tree_has_no_secrets(pattern: str):
    hits: list[str] = []
    for f in iter_files():
        try:
            text = f.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for m in re.finditer(pattern, text):
            line = text[: m.start()].count("\n") + 1
            hits.append(f"{f.relative_to(ROOT)}:{line}")
    assert not hits, f"发现疑似敏感信息 {pattern}：{hits[:5]}"


def test_git_tracked_files_have_no_secrets():
    """已经提交的内容也要干净——历史里的泄漏同样会公开。"""
    try:
        files = subprocess.run(
            ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, timeout=30
        ).stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        pytest.skip("拿不到 git 文件列表")

    bad: list[str] = []
    for rel in files:
        if Path(rel).name in SKIP_FILES:
            continue
        p = ROOT / rel
        if not p.is_file() or p.suffix.lower() not in SCAN_SUFFIX:
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for pat in FORBIDDEN:
            if re.search(pat, text):
                bad.append(f"{rel} ~ {pat}")
    assert not bad, f"已提交文件里有敏感信息：{bad[:5]}"


def test_env_example_uses_placeholders():
    """示例配置必须是占位符，不能有真实值。"""
    env = ROOT / ".env.example"
    assert env.exists(), ".env.example 不见了"
    text = env.read_text(encoding="utf-8")
    assert "you@example.com" in text
    # 密码与密钥字段必须留空
    for key in ("QIANJI_PASSWORD=", "QIANJI_API_KEY="):
        assert key in text
        line = next(ln for ln in text.splitlines() if ln.startswith(key))
        assert line.strip() == key.rstrip(), f"{key} 不该有默认值：{line}"
