"""体检：边界值、并发写、性能、错误处理。只读为主，写操作用 dry_run。"""
from __future__ import annotations

import json
import os
import statistics
import time

import requests

BASE = os.environ.get("QJ_BASE", "http://127.0.0.1:50011")


def _any_bill_id() -> str:
    """从服务端现取一个真实账单 ID（不在仓库里硬编码别人的账单号）。"""
    try:
        items = requests.get(BASE + "/api/v1/bills/latest?limit=1", timeout=30).json().get("items") or []
        if items:
            return str(items[0]["id"])
    except Exception:
        pass
    return ""


def get(path, **kw):
    return requests.get(BASE + path, timeout=60, **kw)


def show(label, resp):
    code = resp.status_code
    try:
        body = resp.json()
    except Exception:
        body = resp.text[:160]
    preview = json.dumps(body, ensure_ascii=False)[:220] if not isinstance(body, str) else body
    print(f"  [{code}] {label} -> {preview}")


BID = _any_bill_id()  # 运行时现取，不硬编码账单号

print("=== 1. 边界值 ===")
show("limit=0", get("/api/v1/bills?limit=0"))
show("limit=1001", get("/api/v1/bills?limit=1001"))
show("limit=1000", get("/api/v1/bills?limit=1000"))
show("offset=999999", get("/api/v1/bills?offset=999999"))
show("negative offset", get("/api/v1/bills?offset=-5"))
show("since>until", get("/api/v1/bills?since=2026-12-31&until=2026-01-01"))
show("bad date", get("/api/v1/bills?since=abc"))
show("min>max", get("/api/v1/bills?min_amount=1000&max_amount=1"))
show("tag 不存在", get("/api/v1/bills?tag=不存在的标签"))
show("fields 空串", get("/api/v1/bills?fields="))
show("fields 乱写", get("/api/v1/bills?fields=zzz,yyy&limit=1"))
show("order 非法", get("/api/v1/bills?order=hack"))
show("不存在的账单", get("/api/v1/bills/123"))
show("不存在的账单 undo", requests.post(BASE + "/api/v1/bills/123/undo", timeout=30))
show("undo 无记录", requests.post(BASE + f"/api/v1/bills/{BID}/undo?dry_run=true", timeout=30))

print("\n=== 2. 修改接口的坏输入（都不该改数据）===")
show("patch 未知字段", requests.patch(BASE + f"/api/v1/bills/{BID}", json={"hack": 1}, timeout=30))
show("patch 空对象", requests.patch(BASE + f"/api/v1/bills/{BID}", json={}, timeout=30))
show("patch money 字符串", requests.patch(BASE + f"/api/v1/bills/{BID}?dry_run=true", json={"money": "abc"}, timeout=30))
show("patch type 越界", requests.patch(BASE + f"/api/v1/bills/{BID}?dry_run=true", json={"type": 999}, timeout=30))
show("batch 空 ids", requests.post(BASE + "/api/v1/bills/batch?dry_run=true", json={"ids": [], "patch": {"remark": "x"}}, timeout=30))
show("batch 超 200", requests.post(BASE + "/api/v1/bills/batch?dry_run=true",
                                    json={"ids": [str(i) for i in range(201)], "patch": {"remark": "x"}}, timeout=30))

print("\n=== 3. 并发（只读）===")
import concurrent.futures as cf

paths = ["/api/v1/stats/overview", "/api/v1/stats/trend", "/api/v1/bills?limit=50", "/api/v1/stats/filtered", "/api/v1/meta"]
def hit(p):
    t0 = time.time()
    r = get(p)
    return r.status_code, round((time.time() - t0) * 1000)
with cf.ThreadPoolExecutor(max_workers=16) as ex:
    results = list(ex.map(hit, paths * 8))
codes = {}
for c, _ in results:
    codes[c] = codes.get(c, 0) + 1
print("  40 并发请求状态分布:", codes)

print("\n=== 4. 性能（单接口耗时）===")
for p in ["/api/v1/bills?limit=100", "/api/v1/stats/overview", "/api/v1/stats/monthly",
          "/api/v1/stats/by-category", "/api/v1/stats/trend", "/api/v1/stats/filtered", "/api/v1/stats/weekday"]:
    times = []
    for _ in range(5):
        t0 = time.time()
        r = get(p)
        times.append((time.time() - t0) * 1000)
    print(f"  {p:36s} 中位 {statistics.median(times):6.1f}ms  max {max(times):6.1f}ms")

print("\n=== 5. 数据一致性 ===")
h = get("/api/v1/health").json()
b1 = get("/api/v1/bills?limit=1").json()
print(f"  health.cached_bills={h['cached_bills']}  bills.total={b1['total']}")

print("\n=== 6. 上游故障表现（模拟：把 base_url 打到不可达端口，独立进程）===")
import subprocess, sys
code = """
import os, sys
os.environ['QIANJI_DB_PATH']=r'D:\\\\1codes\\\\1nixiang\\\\qianji-api\\\\data\\\\qianji.db'
sys.path.insert(0, r'D:\\\\1codes\\\\1nixiang\\\\qianji-api')
from qianji_api.service import QianjiService
svc = QianjiService(r'D:\\\\1codes\\\\1nixiang\\\\qianji-api\\\\data\\\\qianji.db', base_url='http://127.0.0.1:1')
try:
    svc.call('asset','list',{'status':0})
except Exception as e:
    print('  上游不可达时异常类型:', type(e).__name__, str(e)[:120])
try:
    print('  离线查询是否仍可用:', len(svc.list_bills(limit=1)['items']), '条')
except Exception as e:
    print('  离线查询失败:', type(e).__name__, str(e)[:120])
"""
print(subprocess.run([sys.executable, "-c", code], capture_output=True, text=True).stdout or "  (无输出)")
