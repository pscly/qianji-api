"""账单图片：URL 构造与本地代理缓存。

## 关键发现

钱迹的账单图片放在**私有七牛空间** `billimg.qianjiapp.com`。直接请求 `<host>/<key>`
会返回 401 `download token is necessary to access protected bucket`——需要
`AK:sign` 形式的下载签名，而签名密钥不在客户端里，也无法通过接口取得。

但七牛对**图片样式（style）** 的处理结果走的是公开缓存：

    http://billimg.qianjiapp.com/<key>!webpsmall240   -> 200  240x240
    http://billimg.qianjiapp.com/<key>!webpmd640      -> 200  640x640
    http://billimg.qianjiapp.com/<key>!webporigin     -> 200  原图

所以只要拼上样式后缀就能取到图，不需要任何 token。
这三个样式名来自客户端 `app.so` 里的字符串常量。
"""

from __future__ import annotations

import hashlib
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_HOST = "http://billimg.qianjiapp.com/"

# 样式名 -> 用途说明
STYLES: dict[str, str] = {
    "small": "webpsmall240",
    "medium": "webpmd640",
    "origin": "webporigin",
}
STYLE_ALIASES = {
    "thumb": "small",
    "thumbnail": "small",
    "md": "medium",
    "full": "origin",
    "raw": "origin",
    "big": "origin",
}

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) QianjiImageProxy/1.0"


def normalize_style(style: str | None) -> tuple[str, str]:
    """把外部传入的 style 归一化成 (别名, 七牛样式名)。"""
    key = (style or "small").strip().lower()
    key = STYLE_ALIASES.get(key, key)
    if key not in STYLES:
        raise ValueError(f"不支持的图片样式: {style}（可选 small / medium / origin）")
    return key, STYLES[key]


def build_url(key: str, style: str = "small", host: str = DEFAULT_HOST) -> str:
    """拼出可直接访问的图片地址。key 里已经带样式时不重复追加。"""
    k = validate_key(key)
    host = (host or DEFAULT_HOST).rstrip("/") + "/"
    if "!" in k:
        return host + k
    _, qiniu_style = normalize_style(style)
    return f"{host}{k}!{qiniu_style}"


def images_for(bill: dict[str, Any], host: str = DEFAULT_HOST) -> list[dict[str, Any]]:
    """把账单的 images 数组展开成带各种尺寸 URL 的结构。"""
    raw = bill.get("images")
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for key in raw:
        if key is None:
            continue
        try:
            k = validate_key(str(key))
        except ValueError:
            # 脏数据（含非法字符）直接跳过，不让整条账单的图片列表失败
            continue
        item: dict[str, Any] = {"key": k}
        for alias in STYLES:
            item[alias] = build_url(k, alias, host)
        out.append(item)
    return out


class ImageCache:
    """磁盘缓存。成功取到的图片落盘，之后即使上游抖动也能出图。

    带数量上限：超过 max_files 时按最久未访问优先淘汰，避免长期运行把磁盘塞满。
    """

    def __init__(self, cache_dir: str | Path, ttl: int = 7 * 86400, max_files: int = 2000):
        self.dir = Path(cache_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.ttl = ttl
        self.max_files = max_files

    def _path(self, key: str, style: str) -> Path:
        digest = hashlib.sha256(f"{key}|{style}".encode()).hexdigest()[:32]
        return self.dir / f"{digest}.webp"

    def get(self, key: str, style: str) -> tuple[bytes, str] | None:
        p = self._path(key, style)
        if not p.exists():
            return None
        if self.ttl and (time.time() - p.stat().st_mtime) > self.ttl:
            return None
        try:
            data = p.read_bytes()
            # 刷新访问时间，让常用图片不被优先淘汰
            try:
                p.touch()
            except OSError:
                pass
            return data, "cache"
        except OSError:
            return None

    def put(self, key: str, style: str, data: bytes) -> None:
        p = self._path(key, style)
        tmp = p.with_suffix(".tmp")
        try:
            tmp.write_bytes(data)
            tmp.replace(p)
        except OSError:
            # 缓存失败不影响主流程
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            return
        self._evict_if_needed()

    def _evict_if_needed(self) -> None:
        if self.max_files <= 0:
            return
        try:
            files = sorted(self.dir.glob("*.webp"), key=lambda f: f.stat().st_mtime)
        except OSError:
            return
        excess = len(files) - self.max_files
        for f in files[: max(0, excess)]:
            try:
                f.unlink()
            except OSError:
                pass

    def stats(self) -> dict[str, Any]:
        files = list(self.dir.glob("*.webp"))
        return {
            "dir": str(self.dir),
            "files": len(files),
            "bytes": sum(f.stat().st_size for f in files if f.exists()),
            "ttl_seconds": self.ttl,
            "max_files": self.max_files,
        }

    def purge(self) -> int:
        n = 0
        for f in self.dir.glob("*.webp"):
            try:
                f.unlink()
                n += 1
            except OSError:
                pass
        return n


class ImageError(RuntimeError):
    """取图失败，带上游状态码，便于上层映射成 404 / 502。"""

    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


_KEY_RE = re.compile(r"^[A-Za-z0-9_.\-!]{1,200}$")


def validate_key(key: str) -> str:
    """校验图片 key 形态。

    只允许七牛对象名常见的字符，挡住路径穿越、URL 注入这类输入。
    """
    k = (key or "").strip()
    if not k:
        raise ValueError("图片 key 为空")
    if not _KEY_RE.fullmatch(k):
        raise ValueError("图片 key 含非法字符（只允许字母、数字、下划线、点、短横线、感叹号）")
    return k


def fetch(url: str, timeout: float = 20.0) -> bytes:
    """下载一张图。失败时抛出 ImageError，带上游状态码。"""
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://www.qianjiapp.com/"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        body = b""
        try:
            body = e.read()[:200]
        except Exception:
            pass
        raise ImageError(
            f"图片服务器返回 {e.code}: {body.decode('utf-8', 'replace')}", status=e.code
        ) from e
    except urllib.error.URLError as e:
        raise ImageError(f"无法连接图片服务器: {e.reason}", status=0) from e
    except TimeoutError as e:
        raise ImageError("取图超时", status=0) from e
