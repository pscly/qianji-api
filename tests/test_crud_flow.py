"""端到端：新增 / 删除 / 恢复账单。

全程打假上游，不碰真实账号。假上游实现了和真实上游一致的关键行为：
- 不存在的 id + status=2 → 新建，回 new_ids
- dellist → 删除，回 del_ids
- status 不是 2 → 静默忽略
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
APP_PORT = 50080
MOCK_PORT = 5061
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

    def post(self, p, b=None):
        return self._call("POST", p, b)

    def patch(self, p, b=None):
        return self._call("PATCH", p, b)

    def delete(self, p):
        return self._call("DELETE", p)


def mock_state() -> dict:
    with urllib.request.urlopen(f"http://127.0.0.1:{MOCK_PORT}/_mock/state", timeout=10) as r:
        return json.loads(r.read())


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="qj-crud-")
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
        print("=== 准备 ===")
        api.post("/api/v1/auth/login", {"email": "test@example.com", "password": "password"})
        api.post("/api/v1/sync")
        st, meta = api.get("/api/v1/meta")
        cate = next((c["id"] for c in meta["categories"] if c.get("type") == 0), None)
        asset = meta["assets"][0]["id"]
        check(cate is not None, "拿到分类 ID", str(cate))

        print("\n=== 1) 新增预览（dry_run 不写上游）===")
        before_total = api.get("/api/v1/bills?limit=1")[1]["total"]
        st, r = api.post("/api/v1/bills?dry_run=true", {
            "money": 12.34, "cateid": cate, "assetid": asset, "remark": "新增预览测试",
        })
        check(st == 200 and r.get("dry_run") is True, "预览返回 dry_run", str(st))
        wc = r.get("would_create") or {}
        check(wc.get("money") == 12.34, "预览金额正确", str(wc.get("money")))
        check(wc.get("status") == 1, "预览展示的是已同步状态")
        after_total = api.get("/api/v1/bills?limit=1")[1]["total"]
        check(before_total == after_total, "预览没有真的创建", f"{before_total} -> {after_total}")

        print("\n=== 2) 真正新增 ===")
        st, r = api.post("/api/v1/bills", {
            "money": 12.34, "cateid": cate, "assetid": asset,
            "remark": "E2E新增", "tags": ["测试标签"],
        })
        check(st == 201, "返回 201", str(st))
        new_id = r.get("id")
        check(bool(new_id), "返回新账单 ID", str(new_id))
        check(len(str(new_id)) == 19, "ID 是 19 位", str(new_id))
        check(r.get("created") is True, "created=true")
        check(bool(r.get("audit_id")), "记录了创建审计")

        st2, state = api.get("/api/v1/bills?limit=1")
        check(st2 == 200 and state["total"] == before_total + 1, "列表条数 +1", str(state["total"]))

        st, d = api.get(f"/api/v1/bills/{new_id}")
        item = d.get("item") or {}
        check(item.get("remark") == "E2E新增", "回读备注正确", str(item.get("remark")))
        check(float(item.get("money")) == 12.34, "回读金额正确", str(item.get("money")))
        check(item.get("status") == 1, "上游存储后 status=1", str(item.get("status")))

        ms = mock_state()
        check(str(new_id) in (ms.get("last_syncall_new") or []), "上游确认是新建", str(ms.get("last_syncall_new")))
        check(all(str(s) == "2" for s in (ms.get("last_syncall_status") or [])),
              "提交时 status=2", str(ms.get("last_syncall_status")))

        print("\n=== 3) 必填校验 ===")
        st, r = api.post("/api/v1/bills", {"cateid": cate, "assetid": asset})
        check(st == 422, "缺 money → 422", str(st))
        st, r = api.post("/api/v1/bills", {"money": 1, "assetid": asset})
        check(st == 422, "缺 cateid → 422", str(st))
        st, r = api.post("/api/v1/bills", {"money": 1, "cateid": cate})
        check(st == 422, "缺 assetid → 422", str(st))
        st, r = api.post("/api/v1/bills", {"money": -5, "cateid": cate, "assetid": asset})
        check(st == 422, "负金额 → 422", str(st))
        st, r = api.post("/api/v1/bills", {"money": 1, "cateid": cate, "assetid": asset, "unknown": 1})
        check(st == 422, "未知字段 → 422", str(st))

        print("\n=== 4) 批量新增 ===")
        st, r = api.post("/api/v1/bills/batch-create?dry_run=true", {
            "items": [
                {"money": 1, "cateid": cate, "assetid": asset, "remark": "批1"},
                {"money": 2, "cateid": cate, "assetid": asset, "remark": "批2"},
            ]
        })
        check(st == 200 and r.get("dry_run") is True and r.get("count") == 2, "批量预览 2 条", str(st))

        st, r = api.post("/api/v1/bills/batch-create", {
            "items": [
                {"money": 1, "cateid": cate, "assetid": asset, "remark": "批1"},
                {"money": 2, "cateid": cate, "assetid": asset, "remark": "批2"},
            ]
        })
        check(st == 200 and r.get("created_count") == 2, "批量创建 2 条", json.dumps(r)[:120])
        batch_ids = [x["id"] for x in r.get("created") or []]
        check(len(batch_ids) == 2, "拿到 2 个新 ID")

        print("\n=== 5) 删除预览与删除 ===")
        st, r = api.delete(f"/api/v1/bills/{new_id}?dry_run=true")
        check(st == 200 and r.get("dry_run") is True, "删除预览", str(st))
        check((r.get("would_delete") or {}).get("remark") == "E2E新增", "预览显示要删的内容")
        st, d = api.get(f"/api/v1/bills/{new_id}")
        check(st == 200, "预览后账单仍在", str(st))

        st, r = api.delete(f"/api/v1/bills/{new_id}")
        check(st == 200 and r.get("deleted") is True, "删除成功", json.dumps(r)[:120])
        ms = mock_state()
        check(str(new_id) in (ms.get("last_syncall_del") or []), "上游确认删除", str(ms.get("last_syncall_del")))
        st, d = api.get(f"/api/v1/bills/{new_id}")
        check(st == 404, "删除后查不到", str(st))

        print("\n=== 6) 批量删除 ===")
        st, r = api.post("/api/v1/bills/batch-delete?dry_run=true", {"ids": batch_ids})
        check(st == 200 and r.get("matched") == 2, "批量删除预览", json.dumps(r)[:100])
        st, r = api.post("/api/v1/bills/batch-delete", {"ids": batch_ids})
        check(st == 200 and r.get("deleted") == 2, "批量删除成功", json.dumps(r)[:120])
        for bid in batch_ids:
            st, _ = api.get(f"/api/v1/bills/{bid}")
            check(st == 404, f"{bid} 已删除", str(st))

        print("\n=== 7) 恢复被删除的账单 ===")
        st, r = api.post(f"/api/v1/bills/{new_id}/restore?dry_run=true")
        check(st == 200 and r.get("dry_run") is True, "恢复预览", str(st))
        st, r = api.post(f"/api/v1/bills/{new_id}/restore")
        check(st == 200 and r.get("restored") is True, "恢复成功", json.dumps(r)[:120])
        st, d = api.get(f"/api/v1/bills/{new_id}")
        check(st == 200 and d["item"].get("remark") == "E2E新增", "恢复后内容一致", str(st))

        print("\n=== 8) 审计记录 ===")
        st, r = api.get("/api/v1/audit?limit=50")
        actions = [x.get("action") for x in (r.get("items") or [])]
        check("create" in actions, "有 create 审计", str(set(actions)))
        check("delete" in actions, "有 delete 审计")
        check("restore" in actions, "有 restore 审计")

        print("\n=== 9) 不存在/非法 ID ===")
        st, r = api.delete("/api/v1/bills/999999999999999999")
        check(st == 404, "删除不存在的账单 → 404", str(st))
        st, r = api.post("/api/v1/bills/999999999999999999/restore")
        check(st == 404, "恢复没有删除记录的账单 → 404", str(st))
        st, r = api.post("/api/v1/bills/batch-delete", {"ids": ["999999999999999999"]})
        check(st == 200 and r.get("matched") == 0, "批量删不存在的返回 matched=0", json.dumps(r)[:100])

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
