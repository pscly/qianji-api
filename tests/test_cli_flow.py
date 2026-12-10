"""端到端：CLI 通过 HTTP 打真实服务（假上游，不碰真实账号）。

覆盖 status / bills / search / stats / digest / export / images / sync 与错误路径。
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
APP_PORT = 50094
MOCK_PORT = 5056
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


def cli(*args: str, base: str) -> tuple[int, str, str]:
    p = subprocess.run(
        [PY, "-m", "qianji_api", *args, "--base", base],
        cwd=ROOT,
        env={**os.environ, "PYTHONPATH": ROOT, "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=180,
    )
    return p.returncode, p.stdout or "", p.stderr or ""


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="qj-cli-")
    db = os.path.join(tmp, "qianji.db")
    base = f"http://127.0.0.1:{APP_PORT}"

    print("=== 启动假上游 ===")
    mock = subprocess.Popen(
        [PY, os.path.join(ROOT, "tests", "mock_upstream.py"), str(MOCK_PORT)],
        cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    time.sleep(2.5)

    print("=== 启动服务 ===")
    env = dict(os.environ)
    env.update({
        "PYTHONPATH": ROOT,
        "QIANJI_DB_PATH": db,
        "QIANJI_BASE_URL": f"http://127.0.0.1:{MOCK_PORT}",
    })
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
    if not wait_http(f"{base}/livez"):
        print("服务没起来")
        app.kill(); mock.kill()
        return 1

    try:
        print("\n=== 1) 未登录时的 CLI 行为 ===")
        rc, out, err = cli("status", base=base)
        check(rc == 0 and "未登录" in out, "status 显示未登录", out[:80])

        rc, out, err = cli("bills", base=base)
        check(rc != 0 and "登录" in (out + err), "未登录时 bills 给出可读提示", (out + err)[:100])

        print("\n=== 2) CLI 登录 ===")
        rc, out, err = cli("login", "--email", "test@example.com", "--password", "password", base=base)
        check(rc == 0, "login 成功", (out + err)[:100])

        print("\n=== 3) status / sync ===")
        rc, out, err = cli("status", base=base)
        check("已登录" in out, "status 显示已登录", out[:80])
        rc, out, err = cli("sync", base=base)
        check(rc == 0 and '"ok": true' in out, "sync 成功", out[:80])

        print("\n=== 4) bills ===")
        rc, out, err = cli("bills", "--limit", "5", base=base)
        check(rc == 0 and "测试午餐" in out, "bills 输出包含账单备注", out[:120])
        check("支出" in out, "bills 显示中文类型名")

        rc, out, err = cli("bills", "--limit", "2", "--json", base=base)
        data = json.loads(out)
        check(data.get("total", 0) >= 1 and "items" in data, "bills --json 可解析", out[:80])

        print("\n=== 5) search ===")
        rc, out, err = cli("search", "午餐", base=base)
        check(rc == 0 and "测试午餐" in out, "search 命中", out[:120])

        print("\n=== 6) stats ===")
        for what in ("overview", "monthly", "insights", "categories", "trend", "weekday"):
            rc, out, err = cli("stats", what, base=base)
            good = rc == 0 and out.strip().startswith("{")
            check(good, f"stats {what} 输出 JSON", out[:60])
        rc, out, err = cli("stats", "overview", base=base)
        check(json.loads(out).get("ok") is True, "stats overview 结果 ok")

        print("\n=== 7) digest ===")
        rc, out, err = cli("digest", base=base)
        check(rc == 0 and "# 钱迹账单摘要" in out, "digest 输出 Markdown 摘要", out[:60])
        check("支出" in out and "分类 Top" in out, "digest 含汇总与分类")

        print("\n=== 8) export 四种格式 ===")
        for fmt, marker in (("csv", "时间"), ("json", '"items"'), ("jsonl", '"id"'), ("md", "| 时间 |")):
            rc, out, err = cli("export", "--format", fmt, "--limit", "5", base=base)
            check(rc == 0 and marker in out, f"export {fmt} 正常", (out or err)[:80])

        rc, out, err = cli("export", "--format", "md", "--limit", "2", "--json", base=base)
        check(rc == 0, "export 与 --json 同时用不报错")

        # 写文件
        outfile = os.path.join(tmp, "out.csv")
        rc, out, err = cli("export", "--format", "csv", "-o", outfile, base=base)
        check(rc == 0 and os.path.exists(outfile) and os.path.getsize(outfile) > 0,
              "export -o 落盘成功", err[:80])

        print("\n=== 9) images ===")
        rc, out, err = cli("bills", "--limit", "5", "--json", base=base)
        bills = json.loads(out).get("items") or []
        with_img = next((b for b in bills if b.get("images")), None)
        check(with_img is not None, "假上游返回的账单带图片 key")

        if with_img:
            bid = str(with_img["id"])
            rc, out, err = cli("images", bid, "--style", "origin", base=base)
            check(rc == 0 and "!webporigin" in out, "images 列出原图直链", out[:120])
            rc, out, err = cli("images", bid, "--json", base=base)
            data = json.loads(out)
            check(data.get("count", 0) >= 1, "images --json 结构正确")

        print("\n=== 10) 错误路径 ===")
        rc, out, err = cli("bills", base="http://127.0.0.1:59999")
        check(rc != 0 and "没在运行" in (out + err), "连不上服务时给出可读提示", (out + err)[:100])

        rc, out, err = cli("images", "does-not-exist", base=base)
        check(rc != 0, "不存在的账单图片返回非零", (out + err)[:80])

        print("\n=== 11) 登出 ===")
        rc, out, err = cli("logout", base=base)
        check(rc == 0, "logout 成功", (out + err)[:80])
        rc, out, err = cli("status", base=base)
        check("未登录" in out, "登出后 status 未登录", out[:80])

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
