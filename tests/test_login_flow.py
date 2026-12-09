"""端到端验证「新用户开箱即用」：空库 → 打开网页 → 登录 → 看到数据 → 登出。

上游用 tests/mock_upstream.py 模拟，不触碰真实钱迹账号。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = r"D:\1codes\1nixiang\qianji-api"
APP_PORT = 50096
MOCK_PORT = 5055
PY = r"D:\1codes\1nixiang\.venv\Scripts\python.exe"


def wait_http(url: str, timeout: float = 40) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            urllib.request.urlopen(url, timeout=3)
            return True
        except urllib.error.HTTPError:
            return True  # 401 也算活着
        except Exception:
            time.sleep(0.6)
    return False


def call(path: str, method: str = "GET", body: dict | None = None) -> tuple[int, dict]:
    req = urllib.request.Request(
        f"http://127.0.0.1:{APP_PORT}{path}",
        method=method,
        data=json.dumps(body).encode() if body else None,
        headers={"Content-Type": "application/json"},
    )
    try:
        r = urllib.request.urlopen(req, timeout=40)
        return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except Exception:
            return e.code, {}


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="qj-e2e-")
    db = os.path.join(tmp, "qianji.db")

    print("=== 启动假上游 ===")
    mock = subprocess.Popen([PY, os.path.join(ROOT, "tests", "mock_upstream.py")],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if not wait_http(f"http://127.0.0.1:{MOCK_PORT}/"):
        print("  ✗ 假上游未起来")
        mock.kill()
        return 1
    print("  ✓ 假上游就绪")

    print("=== 启动服务（空库，指向假上游）===")
    env = dict(os.environ)
    env["PYTHONPATH"] = ROOT
    env["QIANJI_DB_PATH"] = db
    env["QIANJI_BASE_URL"] = f"http://127.0.0.1:{MOCK_PORT}"
    env.pop("QIANJI_EMAIL", None)
    env.pop("QIANJI_PASSWORD", None)
    code = (
        "import os,sys,uvicorn;"
        f"sys.path.insert(0, r'{ROOT}');"
        "from qianji_api.server import app;"
        f"uvicorn.run(app, host='127.0.0.1', port={APP_PORT}, log_level='warning')"
    )
    app = subprocess.Popen([PY, "-c", code], env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if not wait_http(f"http://127.0.0.1:{APP_PORT}/livez"):
        print("  ✗ 服务未起来")
        out = app.stdout.read() if app.stdout else ""
        print(out[-800:])
        app.kill(); mock.kill()
        return 1
    print("  ✓ 服务就绪")

    ok = 0
    fail = 0

    def check(cond: bool, name: str, extra: str = "") -> None:
        nonlocal ok, fail
        if cond:
            ok += 1
            print(f"  ✓ {name}")
        else:
            fail += 1
            print(f"  ✗ {name} {extra}")

    print("\n=== 1) 未登录状态 ===")
    st, h = call("/api/v1/health")
    check(st == 200 and h.get("logged_in") is False, "health 显示未登录", str(h))
    st, m = call("/api/v1/meta")
    check(st == 400, "未登录时 meta 返回 400（页面会据此弹登录）", f"{st} {m}")

    print("\n=== 2) 错误密码 ===")
    st, r = call("/api/v1/auth/login", "POST", {"email": "test@example.com", "password": "wrong"})
    check(st >= 400, "错误密码被拒绝", f"{st} {str(r)[:80]}")
    st, h2 = call("/api/v1/health")
    check(h2.get("logged_in") is False, "错误密码后仍未登录")

    print("\n=== 3) 正确密码登录 ===")
    st, r = call("/api/v1/auth/login", "POST", {"email": "test@example.com", "password": "password"})
    check(st == 200 and r.get("ok"), "登录成功", str(r)[:120])
    st, h3 = call("/api/v1/health")
    check(h3.get("logged_in") is True, "health 变为已登录", str(h3))
    check(h3.get("email") == "test@example.com", "health 返回登录邮箱", str(h3.get("email")))

    print("\n=== 4) 登录后能取数据 ===")
    st, meta = call("/api/v1/meta")
    check(st == 200 and len(meta.get("categories") or []) > 0, "meta 可用", f"{st}")
    st, bills = call("/api/v1/sync", "POST")
    check(st == 200, "同步成功", str(bills)[:100])
    st, lst = call("/api/v1/bills")
    check(st == 200 and lst.get("total", 0) >= 1, "能查到账单", f"total={lst.get('total')}")
    st, ov = call("/api/v1/stats/overview")
    check(st == 200 and "this_month" in ov, "统计可用")

    print("\n=== 5) 登出后回到未登录 ===")
    st, r = call("/api/v1/auth/logout", "POST")
    check(st == 200, "登出成功", str(r)[:80])
    st, h4 = call("/api/v1/health")
    check(h4.get("logged_in") is False, "登出后未登录", str(h4))
    st, m2 = call("/api/v1/meta")
    check(st == 400, "登出后 meta 需要重新登录", str(st))

    # 重新登录，供浏览器端测试继续用
    call("/api/v1/auth/login", "POST", {"email": "test@example.com", "password": "password"})
    call("/api/v1/auth/logout", "POST")
    call("/api/v1/auth/login", "POST", {"email": "test@example.com", "password": "password"})
    call("/api/v1/sync", "POST")
    call("/api/v1/auth/logout", "POST")

    print("\n=== 6) 浏览器端登录流程（playwright）===")
    node = subprocess.run(
        ["node", os.path.join(ROOT, "tests", "ui_auth.js")],
        env={**os.environ, "QJ_BASE": f"http://127.0.0.1:{APP_PORT}"},
        capture_output=True, text=True, timeout=240,
    )
    tail = (node.stdout or "").strip().splitlines()
    for line in tail[-16:]:
        print("  " + line)
    if node.returncode != 0:
        print("  ✗ 浏览器端登录流程失败")
        if node.stderr:
            print("   ", node.stderr.strip()[:600])
        fail += 1
    else:
        ok += 1

    app.terminate(); mock.terminate()
    try:
        app.wait(5); mock.wait(5)
    except Exception:
        app.kill(); mock.kill()

    print(f"\n结果：{ok} 通过，{fail} 失败")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
