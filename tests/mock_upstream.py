"""假钱迹上游：只实现登录流程需要的端点，用于测试登录门而不触碰真实账号。

启动后把 qianji-api 的 base_url 指向它即可。
"""

from __future__ import annotations

import json
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs

PORT = 5055
TOKEN = "mock-token-" + uuid.uuid4().hex[:16]
now = int(time.time())

# 供测试断言：客户端提交 syncall 时带的 status 与改了哪些
STATE: dict[str, Any] = {}

BOOKS = [{"bookid": -1, "name": "测试账本", "userid": "100000000000000000001", "sort": 0}]
CATEGORIES = [{"id": 1001, "name": "三餐", "type": 0, "bookid": -1, "sort": 0}]
ASSETS = [{"id": 2001, "name": "现金", "money": 123.45, "currency": "CNY", "status": 0}]
BILLS = [
    {
        "id": "1800000000000000001",
        "userid": "100000000000000000001",
        "type": 0,
        "money": 25.5,
        "cateid": 1001,
        "assetid": 2001,
        "bookid": -1,
        "time": now - 3600,
        "createtime": now - 3600,
        "status": 1,
        "remark": "测试午餐",
        "images": ["_mockimage0001"],
        "extra": {"tags": ["测试"]},
    }
]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # 静音
        pass

    def _send(self, payload: dict, code: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):  # noqa: N802
        ctrl = self.headers.get("ctrl", "")
        act = self.headers.get("act", "")
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8", "replace") if length else ""
        params = parse_qs(raw)

        # 任何请求都必须带签名头，否则视为协议错误（和真实上游一致）
        if not self.headers.get("tok") or not self.headers.get("reqidv2"):
            return self._send({"ec": 400404, "em": "verify failed (wrong)", "data": {}})

        route = f"{ctrl}/{act}"

        if route == "account/login":
            email = (params.get("v") or [""])[0]
            pwd = (params.get("pwd") or [""])[0]
            if not email or not pwd:
                return self._send({"ec": 9002, "em": "请求错误", "data": {}})
            # 演示用：密码 MD5 必须是 5f4dcc3b5aa765d61d8327deb882cf99（即 "password"）
            if pwd != "5f4dcc3b5aa765d61d8327deb882cf99":
                return self._send(
                    {"ec": 8888, "em": json.dumps({"msg": "登录失败！账号和密码不匹配"}, ensure_ascii=False), "data": {}}
                )
            return self._send(
                {
                    "ec": 200,
                    "em": "",
                    "data": {
                        "token": TOKEN,
                        "user": {"id": "100000000000000000001", "name": "测试用户", "viptype": 0, "vipend": 0},
                        "books": BOOKS,
                        "userconfigs": {"tagon": 1, "asseton": 1},
                    },
                }
            )

        # 其余端点要求 token 正确
        if self.headers.get("utoken") != TOKEN:
            return self._send({"ec": 8888, "em": json.dumps({"msg": "设备异常，请重新登录"}, ensure_ascii=False), "data": {}})

        if route == "client/init":
            return self._send(
                {
                    "ec": 200,
                    "em": "",
                    "data": {
                        "userinfo": {"id": "100000000000000000001", "name": "测试用户"},
                        "books": BOOKS,
                        "configs": {"version": 98, "api_host": "http://127.0.0.1:5055/"},
                        "userconfigs": {"tagon": 1},
                    },
                }
            )

        if route == "syncv2/pull":
            return self._send(
                {
                    "ec": 200,
                    "em": "",
                    "data": {
                        "changes": BILLS,
                        "deletes": [],
                        "lasttimes": {"-1": now},
                        "hasmore": 0,
                        "bookid": -1,
                        "pageoffset": 0,
                        "pagesign": "",
                    },
                }
            )

        if route == "asset/list":
            return self._send({"ec": 200, "em": "", "data": {"list": ASSETS}})

        if route == "category/list":
            return self._send({"ec": 200, "em": "", "data": {"list": CATEGORIES}})

        if route == "book/list":
            return self._send({"ec": 200, "em": "", "data": {"books": BOOKS}})

        if route == "bill/syncall":
            # 真实上游的关键行为：
            # - changelist 里 status 不是 2 就静默忽略（返回 200 但什么都没改）
            # - 不存在的 id + status=2 会被当成**新建**，回 new_ids
            # - 删除走 dellist，回 del_ids
            raw_v = (params.get("v") or [""])[0]
            try:
                payload = json.loads(raw_v)
                changelist = payload["bills"].get("changelist") or "[]"
                changelist = json.loads(changelist) if isinstance(changelist, str) else changelist
                dellist = payload["bills"].get("dellist") or "[]"
                dellist = json.loads(dellist) if isinstance(dellist, str) else dellist
            except Exception:
                return self._send({"ec": 9002, "em": "请求错误", "data": {}})

            updated_ids: list[str] = []
            new_ids: list[str] = []
            ignored_ids: list[str] = []
            seen_status: list[Any] = []

            for item in changelist:
                bid = str(item.get("id"))
                st = item.get("status")
                seen_status.append(st)
                if str(st) != "2":
                    ignored_ids.append(bid)
                    continue
                target = next((b for b in BILLS if str(b["id"]) == bid), None)
                if target is None:
                    # 新账单
                    stored = {k: v for k, v in item.items() if k != "status"}
                    stored["status"] = 1
                    BILLS.append(stored)
                    new_ids.append(bid)
                    continue
                for k in ("remark", "money", "type", "cateid", "assetid", "bookid", "time"):
                    if k in item:
                        target[k] = item[k]
                updated_ids.append(bid)

            del_ids: list[str] = []
            for raw_id in dellist:
                bid = str(raw_id)
                idx = next((i for i, b in enumerate(BILLS) if str(b["id"]) == bid), None)
                if idx is not None:
                    BILLS.pop(idx)
                    del_ids.append(bid)

            STATE["last_syncall_status"] = seen_status
            STATE["last_syncall_updated"] = updated_ids
            STATE["last_syncall_new"] = new_ids
            STATE["last_syncall_del"] = del_ids
            STATE["last_syncall_ignored"] = ignored_ids
            return self._send(
                {
                    "ec": 200,
                    "em": "",
                    "data": {
                        "sync_result": {
                            "bill": {
                                "update_ids": updated_ids,
                                "new_ids": new_ids,
                                "del_ids": del_ids,
                            }
                        }
                    },
                }
            )

        return self._send({"ec": 5, "em": f"Action '{act}' was not found on handler '{ctrl}'", "data": {}})

    def do_GET(self):  # noqa: N802
        """仅测试用：查看假上游内部状态，验证客户端提交的字段是否合规。"""
        if self.path == "/_mock/state":
            body = json.dumps(
                {"bills": len(BILLS), **STATE}, ensure_ascii=False
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()


if __name__ == "__main__":
    import sys

    port = int(sys.argv[1]) if len(sys.argv) > 1 else PORT
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"mock upstream on http://127.0.0.1:{port}  token={TOKEN[:12]}…", flush=True)
    srv.serve_forever()
