"""端到端：边界条件与错误可读性。

这些是「看起来能用但一出错就抓瞎」的地方。要求：
- 非法输入必须是 400/422，不能是 500
- 错误信息要能直接看懂该改什么
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = r"D:\1codes\1nixiang\qianji-api"
APP_PORT = 50079
MOCK_PORT = 5062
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


def call(base, method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        base + path, data=data, method=method,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read()
            try:
                return r.status, json.loads(raw)
            except json.JSONDecodeError:
                return r.status, {"raw": raw.decode("utf-8", "replace")}
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except json.JSONDecodeError:
            return e.code, {"raw": raw}


def msg_of(r: dict) -> str:
    m = r.get("error") or r.get("detail") or ""
    if isinstance(m, list):
        m = json.dumps(m, ensure_ascii=False)
    return str(m)


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="qj-edge-")
    base = f"http://127.0.0.1:{APP_PORT}"

    mock = subprocess.Popen(
        [PY, os.path.join(ROOT, "tests", "mock_upstream.py"), str(MOCK_PORT)],
        cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    time.sleep(2.5)

    env = dict(os.environ)
    env.update({
        "PYTHONPATH": ROOT,
        "QIANJI_DB_PATH": os.path.join(tmp, "qianji.db"),
        "QIANJI_BASE_URL": f"http://127.0.0.1:{MOCK_PORT}",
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
        app.kill(); mock.kill()
        return 1

    try:
        call(base, "POST", "/api/v1/auth/login",
             {"email": "test@example.com", "password": "password"})
        call(base, "POST", "/api/v1/sync")

        print("=== 1) 查询参数边界 ===")
        for path, label in [
            ("/api/v1/bills?limit=0", "limit=0"),
            ("/api/v1/bills?limit=99999", "limit 超上限"),
            ("/api/v1/bills?offset=-1", "负 offset"),
            ("/api/v1/bills?order=bogus", "非法 order"),
        ]:
            st, r = call(base, "GET", path)
            check(st == 422, f"{label} → 422", f"{st} {msg_of(r)[:60]}")

        st, r = call(base, "GET", "/api/v1/bills?since=notadate")
        check(st == 400 and "无法解析时间" in msg_of(r), "非法日期 → 400 且有说明", f"{st} {msg_of(r)[:60]}")

        st, r = call(base, "GET", "/api/v1/bills?fields=bogus")
        check(st == 400 and "bogus" in msg_of(r), "未知字段 → 400 并指出字段名", msg_of(r)[:60])

        print("\n=== 2) 新增的输入校验 ===")
        st, r = call(base, "POST", "/api/v1/bills",
                     {"money": 0, "cateid": "三餐", "assetid": "现金"})
        check(st == 422, "金额 0 → 422", str(st))
        st, r = call(base, "POST", "/api/v1/bills", {"money": -1, "cateid": "三餐", "assetid": "现金"})
        check(st == 422, "负金额 → 422", str(st))
        st, r = call(base, "POST", "/api/v1/bills", {"money": 1, "assetid": "现金"})
        check(st == 422, "缺 cateid → 422", str(st))
        st, r = call(base, "POST", "/api/v1/bills", {"money": 1, "cateid": "三餐"})
        check(st == 422, "缺 assetid → 422", str(st))
        st, r = call(base, "POST", "/api/v1/bills",
                     {"money": 1, "cateid": "三餐", "assetid": "现金", "nope": 1})
        check(st == 422, "未知字段 → 422", str(st))

        print("\n=== 3) 解析失败的提示要可读 ===")
        st, r = call(base, "POST", "/api/v1/bills",
                     {"money": 1, "cateid": "根本不存在的分类", "assetid": "现金"})
        check(st == 400 and "不存在" in msg_of(r), "错分类名 → 提示不存在", msg_of(r)[:70])

        st, r = call(base, "POST", "/api/v1/bills",
                     {"money": 1, "cateid": "三餐", "assetid": "根本不存在的资产"})
        m = msg_of(r)
        check(st == 400 and "现有" in m, "错资产名 → 列出可选项", m[:80])

        print("\n=== 4) 不存在的资源 ===")
        st, r = call(base, "GET", "/api/v1/bills/999999999999999999")
        check(st == 404, "查不存在的账单 → 404", str(st))
        st, r = call(base, "PATCH", "/api/v1/bills/999999999999999999", {"remark": "x"})
        check(st == 404, "改不存在的账单 → 404", str(st))
        st, r = call(base, "DELETE", "/api/v1/bills/999999999999999999")
        check(st == 404, "删不存在的账单 → 404", str(st))
        st, r = call(base, "POST", "/api/v1/bills/999999999999999999/undo")
        check(st == 404, "撤销无记录的账单 → 404", str(st))
        st, r = call(base, "POST", "/api/v1/bills/999999999999999999/restore")
        check(st == 404, "恢复无记录的账单 → 404", str(st))

        print("\n=== 5) 批量边界 ===")
        st, r = call(base, "POST", "/api/v1/bills/batch-create", {"items": []})
        check(st == 400, "空批量新增 → 400", str(st))
        st, r = call(base, "POST", "/api/v1/bills/batch-delete", {"ids": []})
        check(st == 400, "空批量删除 → 400", str(st))
        st, r = call(base, "POST", "/api/v1/bills/batch", {"ids": [], "patch": {"remark": "x"}})
        check(st == 400, "空批量修改 → 400", str(st))

        print("\n=== 6) 图片路径安全 ===")
        st, r = call(base, "GET", "/api/v1/image/abc?style=huge")
        check(st == 400 and "不支持" in msg_of(r), "非法 style → 400", msg_of(r)[:60])
        st, r = call(base, "GET", "/api/v1/image/" + urllib.parse.quote("a b"))
        check(st == 400, "key 含空格 → 400", str(st))
        st, r = call(base, "GET", "/api/v1/image/" + urllib.parse.quote("a?token=1"))
        check(st == 400, "key 含可疑字符 → 400", str(st))

        print("\n=== 7) 未登录时的行为 ===")
        call(base, "POST", "/api/v1/auth/logout")
        st, r = call(base, "GET", "/api/v1/meta")
        check(st == 400, "登出后 meta → 400（页面据此弹登录）", str(st))
        st, r = call(base, "GET", "/api/v1/health")
        check(st == 200 and r.get("logged_in") is False, "health 仍可访问且显示未登录")

        print("\n=== 8) 不能出现 500 ===")
        targets = [
            ("GET", "/api/v1/bills?limit=1&offset=0"),
            ("GET", "/api/v1/stats/overview"),
            ("GET", "/api/v1/balance"),
            ("GET", "/api/v1/digest?limit=1"),
            ("GET", "/api/v1/options"),
            ("GET", "/api/v1/audit?limit=1"),
            ("GET", "/api/v1/tags"),
        ]
        for method, path in targets:
            st, r = call(base, method, path)
            check(st != 500, f"{path} 不是 500", f"{st} {msg_of(r)[:50]}")

    finally:
        app.terminate()
        mock.terminate()
        try:
            app.wait(5); mock.wait(5)
        except Exception:
            app.kill(); mock.kill()

    print(f"\n结果：{ok} 通过，{fail} 失败")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
