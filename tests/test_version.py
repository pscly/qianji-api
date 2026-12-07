"""版本号一致性：代码、API、前端测试包、镜像标签必须同一版本。

这类不一致最容易在「改了却忘同步」时悄悄漂掉，所以用测试钉住。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

VERSION_RE = re.compile(r'(\d+\.\d+\.\d+)')


def _pkg_version() -> str:
    import qianji_api

    return qianji_api.__version__


def test_server_matches_package_version():
    text = (ROOT / "qianji_api" / "server.py").read_text(encoding="utf-8")
    m = re.search(r'version="([\d.]+)"', text)
    assert m, "server.py 里没找到 FastAPI version"
    assert m.group(1) == _pkg_version()


def test_package_json_matches():
    data = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    assert data["version"] == _pkg_version()


def test_compose_image_tag_matches():
    text = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    m = re.search(r"image:\s*qianji-api:([\d.]+)", text)
    assert m, "docker-compose.yml 里没找到镜像标签"
    assert m.group(1) == _pkg_version()


def test_version_format():
    v = _pkg_version()
    assert re.fullmatch(r"\d+\.\d+\.\d+", v), f"版本号格式不对: {v}"
