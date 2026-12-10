"""端到端：离线模式（导过本地数据、但不登录钱迹账号）。

用一份合成的客户端 sqlite 当数据源，不依赖本机是否装了钱迹，也不碰真实账号。
验证：登录门 → 离线导入 → 仪表盘可用 → 只读拦截 → 登出后重新收紧。
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = r"D:\1codes\1nixiang\qianji-api"
APP_PORT = 50081
DEAD_UPSTREAM = "http://127.0.0.1:59998"  # 故意指向不存在的上游：离线模式不应该去打它
PY = r"D:\1codes\1nixiang\.venv\Scripts\python.exe"

ok = 0
fail = 0


def check(cond: bool, name: str, extra: str = "") -> None:
    global ok, fail
    if cond:
        ok += 1
        print(f"  ✓ {name}")
    else:
        fail += 1
        print(f"  ✗ {name} {extra}")


def wait_http(url: str, timeout: float = 40) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            urllib.request.urlopen(url, timeout=3)
            return True
        except urllib.error.HTTPError:
            return True
        except Exception:
            time.sleep(0.5)
    return False


def build_client_db(path: str) -> None:
    """造一份和钱迹客户端同结构的库。"""
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE user_bill (
            id TEXT PRIMARY KEY, userid TEXT, type INTEGER, remark TEXT, money REAL,
            status INTEGER, cateid INTEGER, time INTEGER, createtime INTEGER,
            updatetime INTEGER, assetid INTEGER, bookid INTEGER, images TEXT,
            platform INTEGER, bookname TEXT, descinfo TEXT, fromact TEXT
        );
        CREATE TABLE category (id INTEGER, name TEXT, type INTEGER, sort INTEGER,
            icon TEXT, userid TEXT, parentid INTEGER, level INTEGER, editable INTEGER, bookid INTEGER);
        CREATE TABLE user_asset (id INTEGER, userid TEXT, name TEXT, icon TEXT, color TEXT,
            money REAL, incount INTEGER, type INTEGER, stype INTEGER, currency TEXT);
        CREATE TABLE user_book2 (bookid INTEGER, userid TEXT, name TEXT, cover TEXT,
            createtime INTEGER, updatetime INTEGER, status INTEGER, sort INTEGER);
        """
    )
    now = int(time.time())
    con.executemany(
        "INSERT INTO category (id,name,type,sort,userid,parentid,level,editable,bookid) VALUES (?,?,?,?,?,?,?,?,?)",
        [(1001, "三餐", 0, 0, "u1", -1, 1, 1, -1), (1002, "交通", 0, 0, "u1", -1, 1, 1, -1),
         (1003, "工资", 1, 0, "u1", -1, 1, 1, -1)],
    )
    con.executemany(
        "INSERT INTO user_asset (id,userid,name,money,type,stype,currency) VALUES (?,?,?,?,?,?,?)",
        [(2001, "u1", "微信", 100.0, 1, 14, "CNY"), (2002, "u1", "招行卡", 500.0, 1, 11, "CNY")],
    )
    con.executemany(
        "INSERT INTO user_book2 (bookid,userid,name,createtime,updatetime,status,sort) VALUES (?,?,?,?,?,?,?)",
        [(-1, "u1", "日常账本", now, now, 0, 0)],
    )
    rows = []
    for i in range(12):
        rows.append((
            str(1900000000000000000 + i), "u1", 0 if i % 3 else 1, f"离线账单{i}",
            round(10.0 + i, 2), 1, 1001 if i % 2 else 1002, now - i * 86400, now - i * 86400,
            now - i * 86400, 2001 if i % 2 else 2002, -1, "[]", 0, "日常账本", None, None,
        ))
    con.executemany(
        "INSERT INTO user_bill (id,userid,type,remark,money,status,cateid,time,createtime,"
        "updatetime,assetid,bookid,images,platform,bookname,descinfo,fromact) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        rows,
    )
    con.commit()
    con.close()


class Api:
    def __init__(self, base):
        self.base = base

    def _call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            self.base + path, data=data, method=method,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            payload = e.read().decode("utf-8", "replace")
            try:
                return e.code, json.loads(payload)
            except Exception:
                return e.code, {"raw": payload}

    def get(self, p):
        return self._call("GET", p)

    def get_text(self, p) -> tuple[int, str]:
        """导出接口返回的是文本（csv/md），不能按 JSON 解。"""
        req = urllib.request.Request(self.base + p, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, r.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")

    def post(self, p, b=None):
        return self._call("POST", p, b)


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="qj-off-")
    client_db = os.path.join(tmp, "qianjiapp.db")
    build_client_db(client_db)
    base = f"http://127.0.0.1:{APP_PORT}"

    env = dict(os.environ)
    env.update({
        "PYTHONPATH": ROOT,
        "QIANJI_DB_PATH": os.path.join(tmp, "qianji.db"),
        "QIANJI_BASE_URL": DEAD_UPSTREAM,
    })
    env.pop("QIANJI_EMAIL", None)
    env.pop("QIANJI_PASSWORD", None)

    code = (
        "import sys,uvicorn;"
        f"sys.path.insert(0, r'{ROOT}');"
        "from qianji_api.server import app;"
        f"uvicorn.run(app, host='127.0.0.1', port={APP_PORT}, log_level='warning')"
    )
    app = subprocess.Popen([PY, "-c", code], env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if not wait_http(f"{base}/livez"):
        print("服务没起来")
        app.kill()
        return 1

    api = Api(base)
    try:
        print("=== 1) 空库、未登录 ===")
        st, h = api.get("/api/v1/health")
        check(st == 200 and h.get("logged_in") is False, "health 显示未登录", str(st))
        check(h.get("offline_ready") is False, "空库时 offline_ready=false", str(h.get("offline_ready")))
        st, _ = api.get("/api/v1/meta")
        check(st == 400, "空库时 meta 返回 400（页面据此弹登录）", str(st))

        print("\n=== 2) 离线导入 ===")
        st, r = api.post(f"/api/v1/import/local?path={urllib.parse.quote(client_db)}")
        check(st == 200 and r.get("written") == 12, "导入 12 条", json.dumps(r)[:120])
        check(r.get("meta_imported") is True, "同时导入了账本/资产/分类名称")

        st, h = api.get("/api/v1/health")
        check(h.get("offline_ready") is True, "导入后 offline_ready=true")
        check(h.get("logged_in") is False, "仍然是未登录状态")

        print("\n=== 3) 仪表盘可用（不打上游）===")
        st, m = api.get("/api/v1/meta")
        check(st == 200 and m.get("offline") is True, "meta 走离线兜底", str(st))
        check(any(b["name"] == "日常账本" for b in m.get("books") or []), "账本名称正确")
        check(any(c["name"] == "三餐" for c in m.get("categories") or []), "分类名称正确")
        check(any(a["name"] == "微信" for a in m.get("assets") or []), "资产名称正确")

        st, ov = api.get("/api/v1/stats/overview")
        check(st == 200 and ov["all_time"]["count"] == 12, "统计可用", str(st))
        st, dg = api.get("/api/v1/digest?limit=3")
        check(st == 200 and dg["summary"]["count"] == 12, "digest 可用", str(st))
        st, ex = api.get_text("/api/v1/export?format=csv&limit=5")
        check(st == 200 and "离线账单" in ex, "导出可用且含数据", ex[:60])

        print("\n=== 4) 写操作应被拒（没有账号身份）===")
        st, r = api.post("/api/v1/sync")
        check(st in (400, 401), "同步被拒", str(st))
        st, r = api._call("PATCH", "/api/v1/bills/1900000000000000000", {"remark": "x"})
        check(st in (400, 401), "修改被拒", str(st))

        print("\n=== 5) 浏览器：离线入口与只读拦截 ===")
        node = subprocess.run(
            ["node", os.path.join(ROOT, "tests", "ui_offline.js")],
            env={**os.environ, "QJ_BASE": base},
            capture_output=True, text=True, encoding="utf-8", timeout=300,
        )
        out = (node.stdout or "") + (node.stderr or "")
        for line in out.strip().splitlines():
            if line.strip():
                print("  " + line)
        check(node.returncode == 0, "浏览器离线流程全通过", f"rc={node.returncode}")

    finally:
        app.terminate()
        try:
            app.wait(5)
        except Exception:
            app.kill()

    print(f"\n结果：{ok} 通过，{fail} 失败")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())

