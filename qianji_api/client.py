"""请求层：把签名、设备头、表单编码、错误码统一封装。

服务端返回体统一是 {"ec": int, "em": str, "data": {...}}：
  ec=200    成功
  ec=400404 签名校验失败
  ec=8888   鉴权失败（token 过期 / 设备不符）
  其它      业务错误
"""

from __future__ import annotations

import json
from typing import Any

import requests

from .sign import generate_sign

BASE_URL = "https://api.qianjiapp.com"

# 客户端身份头。钱迹各平台签名常量相同，这里沿用 Android 客户端取值，
# 服务端只按 os 分支选择校验策略，不改签名公式。
HEADER_IDENTITY: dict[str, str] = {
    "mk": "qianji",
    "vsn": "4.3.7",
    "vs": "1170",
    "pkg": "com.mutangtech.qianji",
    "os": "1",
    "devbrand": "Windows",
    "clang": "zh",
    "cregion": "CN",
    "timezoneoffset": "28800",
}

EC_OK = 200
EC_SIGNATURE = 400404
EC_AUTH = 8888


class QianjiError(Exception):
    def __init__(self, ec: int, em: str, data: Any = None):
        super().__init__(f"[{ec}] {em}")
        self.ec = ec
        self.em = em
        self.data = data


class AuthError(QianjiError):
    """token 失效或设备指纹不符，需要重新登录。"""


class SignatureError(QianjiError):
    """签名算法/请求头不对，属于代码问题。"""


class QianjiClient:
    def __init__(
        self,
        devid: str,
        devname: str,
        base_url: str = BASE_URL,
        timeout: float = 30.0,
        session: requests.Session | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.devid = devid
        self.devname = devname
        self.timeout = timeout
        self.http = session or requests.Session()

    # ---------- 底层请求 ----------

    def request_raw(
        self,
        ctrl: str,
        act: str,
        params: dict[str, Any] | None = None,
        *,
        utoken: str = "",
        uid: str = "",
    ) -> dict[str, Any]:
        reqidv2, tok = generate_sign(ctrl, act)
        headers = {
            "ctrl": ctrl,
            "act": act,
            "utoken": utoken,
            "tok": tok,
            "reqidv2": reqidv2,
            "devid": self.devid,
            "devname": self.devname,
            "accept": "application/json",
            "content-type": "application/x-www-form-urlencoded",
            **HEADER_IDENTITY,
        }

        body: dict[str, str] = {}
        for key, value in (params or {}).items():
            if isinstance(value, (dict, list)):
                body[key] = json.dumps(value, ensure_ascii=False)
            elif isinstance(value, bool):
                body[key] = "1" if value else "0"
            elif value is None:
                continue
            else:
                body[key] = str(value)

        # 已登录请求要带上身份回执字段
        if utoken and uid:
            body.setdefault("uid", uid)
            body.setdefault("fr", uid)

        resp = self.http.post(
            f"{self.base_url}/{ctrl}/{act}",
            data=body,
            headers=headers,
            timeout=self.timeout,
        )
        resp.raise_for_status()
        payload = resp.json()

        ec = payload.get("ec", -1)
        em = payload.get("em", "")
        if ec == EC_SIGNATURE:
            raise SignatureError(ec, em, payload.get("data"))
        if ec == EC_AUTH:
            raise AuthError(ec, em, payload.get("data"))
        if ec != EC_OK:
            raise QianjiError(ec, em, payload.get("data"))
        return payload

    # ---------- 业务接口 ----------

    def login(self, email: str, pwd_hash: str) -> dict[str, Any]:
        """pwd_hash 是 MD5(明文密码)。未登录态调用，不携带 utoken。"""
        result = self.request_raw("account", "login", {"v": email, "pwd": pwd_hash})
        return result.get("data", {})

    def sync_pull(
        self,
        *,
        utoken: str,
        uid: str,
        book_id: int = -1,
        last_times: dict[str, int] | None = None,
        page_offset: int = 0,
        page_sign: str = "",
    ) -> dict[str, Any]:
        times = last_times if last_times is not None else {str(book_id): 0}
        result = self.request_raw(
            "syncv2",
            "pull",
            {
                "bookid": str(book_id),
                "lasttimes": json.dumps(times, separators=(",", ":")),
                "pageoffset": str(page_offset),
                "pagesign": page_sign,
            },
            utoken=utoken,
            uid=uid,
        )
        return result.get("data", {})

    def refresh_token(self, *, utoken: str, uid: str) -> str | None:
        try:
            result = self.request_raw("account", "refreshtoken", {"uid": uid}, utoken=utoken, uid=uid)
        except QianjiError:
            return None
        return (result.get("data") or {}).get("token")
