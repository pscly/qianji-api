"""端到端：账单修改链路（dry-run → 提交 → 撤销 → 审计 → 批量）。

全程打假上游，不碰真实账号。假上游会把 syncall 提交的账单落库并回读，
所以这里验证的是「改了到底有没有生效」，而不只是接口有没有返回 200。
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
APP_PORT = 50085
MOCK_PORT = 5059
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


class Api:
    def __init__(self, base: str):
        self.base = base

    def _call(self, method: str, path: str, body=None):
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

    def get(self, path):
        return self._call("GET", path)

    def post(self, path, body=None):
        return self._call("POST", path, body)

    def patch(self, path, body=None):
        return self._call("PATCH", path, body)


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="qj-mod-")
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

    api = Api(base)
    try:
        print("=== 登录并取一条账单 ===")
        api.post("/api/v1/auth/login", {"email": "test@example.com", "password": "password"})
        api.post("/api/v1/sync")
        _, bills = api.get("/api/v1/bills?limit=5")
        items = bills.get("items") or []
        check(len(items) >= 1, "拿到账单", str(len(items)))
        if not items:
            return 1
        bid = str(items[0]["id"])
        origin_remark = items[0].get("remark")

        print("\n=== dry-run 预览 ===")
        st, r = api.patch(f"/api/v1/bills/{bid}", {"remark": "改过的备注", "dry_run": True})
        check(st == 200 and r.get("ok"), "dry-run 返回 200", json.dumps(r)[:120])
        changes = r.get("diff") or {}
        check(changes.get("remark", {}).get("after") == "改过的备注", "预览给出 remark 变更", str(changes.get("remark")))
        check(r.get("dry_run") is True, "预览标记 dry_run=true", str(r.get("dry_run")))

        _, detail = api.get(f"/api/v1/bills/{bid}")
        check(detail["item"].get("remark") == origin_remark, "预览后数据未变", str(detail["item"].get("remark")))

        print("\n=== 真实提交 ===")
        st, r = api.patch(f"/api/v1/bills/{bid}", {"remark": "改过的备注"})
        check(st == 200 and r.get("audit_id"), "提交成功并生成审计", json.dumps(r)[:160])

        _, detail = api.get(f"/api/v1/bills/{bid}")
        check(detail["item"].get("remark") == "改过的备注", "上游回读已生效", str(detail["item"].get("remark")))

        # 关键坑：提交时 status 必须是 2，否则上游返回 200 但静默忽略
        mock_state = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{MOCK_PORT}/_mock/state", timeout=10).read())
        statuses = mock_state.get("last_syncall_status") or []
        check(statuses and all(str(s) == "2" for s in statuses),
              "提交时 status=2（否则上游静默忽略）", str(statuses))
        check(bid in (mock_state.get("last_syncall_updated") or []), "上游确认这条被更新", str(mock_state.get("last_syncall_updated")))

        print("\n=== 撤销 ===")
        st, r = api.post(f"/api/v1/bills/{bid}/undo")
        check(st == 200, "撤销返回 200", json.dumps(r)[:120])
        _, detail = api.get(f"/api/v1/bills/{bid}")
        check(detail["item"].get("remark") == origin_remark, "撤销后备注回到原值", str(detail["item"].get("remark")))

        print("\n=== 审计日志 ===")
        st, r = api.get("/api/v1/audit")
        logs = r.get("items") or []
        check(st == 200 and len(logs) >= 2, "有审计记录（改 + 撤销）", str(len(logs)))
        actions = {l.get("action") for l in logs}
        check("update" in actions, "记录含 update", str(actions))

        print("\n=== 批量修改 ===")
        ids = [str(b["id"]) for b in items[:2]]
        st, r = api.post("/api/v1/bills/batch", {"ids": ids, "patch": {"remark": "批量改"}, "dry_run": True})
        check(st == 200 and r.get("ok"), "批量 dry-run 可用", json.dumps(r)[:140])
        st, r = api.post("/api/v1/bills/batch", {"ids": ids, "patch": {"remark": "批量改"}})
        check(st == 200, "批量提交返回 200", json.dumps(r)[:140])
        changed = 0
        for i in ids:
            _, d = api.get(f"/api/v1/bills/{i}")
            if d["item"].get("remark") == "批量改":
                changed += 1
        check(changed == len(ids), f"{len(ids)} 条都改了", f"{changed}/{len(ids)}")

        print("\n=== 字段校验 ===")
        st, r = api.patch(f"/api/v1/bills/{bid}", {"money": -5})
        check(st == 422, "负金额被拒（422）", str(st))
        st, r = api.patch(f"/api/v1/bills/{bid}", {"not_a_field": 1})
        check(st == 422, "未知字段被拒（422）", str(st))
        st, r = api.patch(f"/api/v1/bills/{bid}", {"type": 99})
        check(st == 422, "非法 type 被拒（422）", str(st))

        print("\n=== 不存在的账单 ===")
        st, r = api.patch("/api/v1/bills/999999999999999999", {"remark": "x"})
        check(st in (404, 400), "不存在的账单返回 404/400", str(st))

        print("\n=== 备份 ===")
        st, r = api.post("/api/v1/backup")
        check(st == 200 and r.get("ok"), "备份成功", json.dumps(r)[:120])
        st, r = api.get("/api/v1/backup")
        check(st == 200 and len(r.get("items") or []) >= 1, "备份列表可查", str(len(r.get("items") or [])))

        print("\n=== 离线导入端点 ===")
        st, r = api.post("/api/v1/import/local?path=/nonexistent/x.db")
        check(st == 404, "路径不存在返回 404", str(st))

        print("\n=== 浏览器：编辑 → 预览 → 保存 → 撤销 ===")
        node = subprocess.run(
            ["node", os.path.join(ROOT, "tests", "ui_edit.js")],
            env={**os.environ, "QJ_BASE": base},
            capture_output=True, text=True, encoding="utf-8", timeout=300,
        )
        out = (node.stdout or "") + (node.stderr or "")
        for line in out.strip().splitlines():
            if line.strip():
                print("  " + line)
        check(node.returncode == 0, "浏览器写入链路全通过", f"rc={node.returncode}")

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





