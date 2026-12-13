"""命令行：面向脚本与 AI 的入口。

设计原则：
- **默认走 HTTP**，连正在运行的服务（复用已登录状态），也支持远程实例；
- 每条命令都能输出 JSON（`--json`），方便程序/AI 直接解析；
- 输出默认是给人看的表格，管道或 `--json` 时自动变机器可读。

用法示例：
    qianji status
    qianji bills --since 2026-12-01 --limit 20
    qianji bills --month 2026-12 --json
    qianji search 外卖
    qianji stats overview
    qianji stats monthly --month 2026-12
    qianji digest --since 2026-12-01
    qianji export --format md --since 2026-12-01 -o 12月.md
    qianji images <账单ID> --style origin
    qianji sync
    qianji serve --port 50011
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

DEFAULT_BASE = os.environ.get("QIANJI_BASE", "http://127.0.0.1:50011")


class ApiError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(f"[HTTP {status}] {message}")
        self.status = status


class Api:
    """极简 HTTP 客户端，不引第三方依赖（requests 只在服务端需要）。"""

    def __init__(self, base: str, api_key: str | None = None, timeout: float = 60.0):
        self.base = base.rstrip("/")
        self.key = api_key or os.environ.get("QIANJI_API_KEY") or ""
        self.timeout = timeout

    def _headers(self) -> dict[str, str]:
        h = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.key:
            h["X-API-Key"] = self.key
        return h

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        qs = ""
        if params:
            clean = {k: v for k, v in params.items() if v is not None and v != ""}
            if clean:
                qs = "?" + urllib.parse.urlencode(clean)
        req = urllib.request.Request(self.base + path + qs, headers=self._headers())
        return self._send(req)

    def post(self, path: str, body: dict[str, Any] | None = None) -> Any:
        data = json.dumps(body or {}).encode()
        req = urllib.request.Request(self.base + path, data=data, headers=self._headers(), method="POST")
        return self._send(req)

    def delete(self, path: str) -> Any:
        req = urllib.request.Request(self.base + path, headers=self._headers(), method="DELETE")
        return self._send(req)

    def raw_bytes(self, path: str, params: dict[str, Any] | None = None) -> bytes:
        """取二进制内容（图片等），不做文本解码。"""
        qs = ""
        if params:
            clean = {k: v for k, v in params.items() if v is not None and v != ""}
            if clean:
                qs = "?" + urllib.parse.urlencode(clean)
        req = urllib.request.Request(self.base + path + qs, headers=self._headers())
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            raise ApiError(e.code, e.read().decode("utf-8", "replace")[:300]) from e
        except urllib.error.URLError as e:
            raise ApiError(0, f"连不上 {self.base}：{e.reason}") from e

    def raw_text(self, path: str, params: dict[str, Any] | None = None) -> str:
        qs = ""
        if params:
            clean = {k: v for k, v in params.items() if v is not None and v != ""}
            if clean:
                qs = "?" + urllib.parse.urlencode(clean)
        req = urllib.request.Request(self.base + path + qs, headers=self._headers())
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return r.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            raise ApiError(e.code, e.read().decode("utf-8", "replace")[:300]) from e
        except urllib.error.URLError as e:
            raise ApiError(0, f"连不上 {self.base}：{e.reason}") from e

    def stream_post(self, path: str, body: dict[str, Any]):
        """SSE 请求：逐条 yield 解析后的事件 dict。"""
        req = urllib.request.Request(
            self.base + path,
            data=json.dumps(body, ensure_ascii=False).encode(),
            headers={**self._headers(), "Accept": "text/event-stream"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                for raw in r:
                    line = raw.decode("utf-8", "replace").strip()
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if not payload or payload == "[DONE]":
                        continue
                    try:
                        yield json.loads(payload)
                    except json.JSONDecodeError:
                        continue
        except urllib.error.HTTPError as e:
            body_text = e.read().decode("utf-8", "replace")
            raise ApiError(e.code, body_text[:300]) from e
        except urllib.error.URLError as e:
            raise ApiError(0, f"连不上 {self.base}：{e.reason}") from e

    def _send(self, req: urllib.request.Request) -> Any:
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            try:
                msg = json.loads(body).get("error") or body
            except Exception:
                msg = body
            raise ApiError(e.code, str(msg)[:300]) from e
        except urllib.error.URLError as e:
            raise ApiError(0, f"连不上 {self.base}：{e.reason}") from e


# ---------------- 输出 ----------------


def _print_table(rows: list[dict[str, Any]], columns: list[tuple[str, str]]) -> None:
    if not rows:
        print("(没有数据)")
        return
    widths = []
    for key, title in columns:
        w = max([len(title)] + [len(str(r.get(key, ""))) for r in rows])
        widths.append(min(w, 40))
    header = "  ".join(t.ljust(widths[i])[: widths[i]] for i, (_, t) in enumerate(columns))
    print(header)
    print("  ".join("-" * widths[i] for i in range(len(columns))))
    for r in rows:
        print("  ".join(str(r.get(k, "")).ljust(widths[i])[: widths[i]] for i, (k, _) in enumerate(columns)))


def _emit(data: Any, as_json: bool, table=None) -> None:
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    if table and isinstance(data, dict) and isinstance(data.get("items"), list):
        table(data["items"])
        extra = {k: v for k, v in data.items() if k not in ("items", "ok")}
        if extra:
            print()
            for k, v in extra.items():
                print(f"{k}: {v}")
        return
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _money(v: Any) -> str:
    try:
        return f"{float(v):.2f}"
    except (TypeError, ValueError):
        return str(v)


# ---------------- 命令 ----------------


def cmd_status(api: Api, args) -> int:
    h = api.get("/api/v1/health")
    if args.json:
        print(json.dumps(h, ensure_ascii=False, indent=2))
        return 0
    print(f"服务     {api.base}")
    print(f"登录     {'已登录' if h.get('logged_in') else '未登录'}")
    if h.get("email"):
        print(f"账号     {h['email']}")
    print(f"缓存     {h.get('cached_bills')} 条")
    print(f"最近同步 {h.get('last_sync_at')}")
    return 0


def _logged_in(api: Api) -> bool:
    try:
        return bool(api.get("/api/v1/health").get("logged_in"))
    except ApiError:
        return False


def _empty_hint(api: Api, total: int) -> bool:
    """查不到数据且没登录时，给出可操作提示（而不是静默显示 0 条）。"""
    if total > 0:
        return False
    if _logged_in(api):
        return False
    print("查不到数据，而且当前没有登录钱迹账号。", file=sys.stderr)
    print("先登录：qianji login --email 你的邮箱 --password 你的密码", file=sys.stderr)
    return True


def cmd_bills(api: Api, args) -> int:
    params = _filter_params(args)
    params.update({"limit": args.limit, "offset": args.offset, "order": args.order})
    if args.fields:
        params["fields"] = args.fields
    data = api.get("/api/v1/bills", params)

    if not args.json:
        names = _name_maps(api)
        for it in data.get("items", []):
            it["time"] = _ts(it.get("time") or it.get("createtime"))
            it["type"] = _type_name(it.get("type"))
            it["money"] = _money(it.get("money"))
            it["cateid"] = names[0].get(str(it.get("cateid")), it.get("cateid"))
            it["assetid"] = names[1].get(str(it.get("assetid")), it.get("assetid"))

    def table(items):
        _print_table(items, [
            ("time", "时间"), ("type", "类型"), ("money", "金额"),
            ("cateid", "分类"), ("assetid", "资产"), ("remark", "备注"),
        ])

    _emit(data, args.json, table)
    if not args.json:
        print(f"\n共 {data.get('total')} 条，本页 {len(data.get('items', []))} 条")
    if _empty_hint(api, int(data.get("total") or 0)):
        return 1
    return 0


def cmd_search(api: Api, args) -> int:
    params = {"q": args.keyword, "limit": args.limit}
    if args.since:
        params["since"] = args.since
    if args.until:
        params["until"] = args.until
    data = api.get("/api/v1/bills", params)
    if not args.json:
        for it in data.get("items", []):
            it["time"] = _ts(it.get("time") or it.get("createtime"))
            it["type"] = _type_name(it.get("type"))
            it["money"] = _money(it.get("money"))
    _emit(data, args.json, lambda items: _print_table(items, [
        ("time", "时间"), ("type", "类型"), ("money", "金额"), ("remark", "备注"),
    ]))
    return 0


def _name_maps(api: Api) -> tuple[dict[str, Any], dict[str, Any]]:
    """取分类/资产 ID→名称映射，失败时返回空表（不影响主流程）。"""
    try:
        meta = api.get("/api/v1/meta")
        return meta.get("category_names") or {}, meta.get("asset_names") or {}
    except ApiError:
        return {}, {}


def cmd_stats(api: Api, args) -> int:
    mapping = {
        "overview": "/api/v1/stats/overview",
        "monthly": "/api/v1/stats/monthly",
        "insights": "/api/v1/stats/insights",
        "categories": "/api/v1/stats/by-category",
        "assets": "/api/v1/stats/by-asset",
        "tags": "/api/v1/stats/by-tag",
        "daily": "/api/v1/stats/daily",
        "trend": "/api/v1/stats/trend",
        "weekday": "/api/v1/stats/weekday",
    }
    path = mapping.get(args.what)
    if not path:
        print(f"未知统计类型: {args.what}", file=sys.stderr)
        return 2
    params = {}
    if args.what == "monthly":
        params["month"] = args.month
    elif args.what in ("categories", "assets", "tags", "daily"):
        params.update({"since": args.since, "until": args.until, "book_id": args.book_id})
    elif args.what == "trend":
        params["months"] = args.months
    data = api.get(path, params)
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0


def cmd_digest(api: Api, args) -> int:
    params = _filter_params(args)
    params["limit"] = args.limit
    data = api.get("/api/v1/digest", params)
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    s = data.get("summary") or {}
    print("# 钱迹账单摘要\n")
    print(f"- 条数：{s.get('count')}")
    print(f"- 支出：{_money(s.get('expense'))}")
    print(f"- 收入：{_money(s.get('income'))}")
    print(f"- 净额：{_money(s.get('net'))}\n")
    tops = data.get("top_categories") or []
    if tops:
        print("## 分类 Top")
        for t in tops:
            print(f"- {t.get('name')}: {_money(t.get('amount'))} ({t.get('count')} 笔)")
        print()
    recent = data.get("recent") or []
    if recent:
        print("## 最近账单")
        for r in recent:
            print(f"- {r['date']} {r['type']} {_money(r['money'])} {r['category']} {r['remark']}")
    return 0


def cmd_export(api: Api, args) -> int:
    params = _filter_params(args)
    params.update({"format": args.format, "limit": args.limit, "order": args.order})
    text = api.raw_text("/api/v1/export", params)
    if args.output:
        with open(args.output, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        n = text.count("\n")
        print(f"已写入 {args.output}（{args.format}，约 {n} 行）", file=sys.stderr)
    else:
        sys.stdout.write(text)
    return 0


def cmd_images(api: Api, args) -> int:
    data = api.get(f"/api/v1/bills/{args.bill_id}/images", {"style": args.style})
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(f"账单 {data.get('bill_id')}：{data.get('count')} 张图")
        for it in data.get("items", []):
            print(f"  key    {it['key']}")
            print(f"  small  {it['small']}")
            print(f"  medium {it['medium']}")
            print(f"  origin {it['origin']}")
    if args.download:
        outdir = args.output or "qianji-images"
        os.makedirs(outdir, exist_ok=True)
        for it in data.get("items", []):
            raw = api.raw_bytes(f"/api/v1/image/{it['key']}", {"style": args.style})
            path = os.path.join(outdir, f"{it['key'].lstrip('_')}.webp")
            with open(path, "wb") as f:
                f.write(raw)
            print(f"  已保存 {path}（{len(raw)} 字节）", file=sys.stderr)
        print(f"共 {len(data.get('items', []))} 张，目录 {outdir}", file=sys.stderr)
    return 0


def cmd_sync(api: Api, args) -> int:
    data = api.post("/api/v1/sync" + ("?full=true" if args.full else ""))
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0


def cmd_login(api: Api, args) -> int:
    email = args.email or os.environ.get("QIANJI_EMAIL")
    password = args.password or os.environ.get("QIANJI_PASSWORD")
    if not email or not password:
        print("需要 --email 和 --password（或环境变量 QIANJI_EMAIL / QIANJI_PASSWORD）", file=sys.stderr)
        return 2
    data = api.post("/api/v1/auth/login", {"email": email, "password": password})
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0


def cmd_logout(api: Api, args) -> int:
    data = api.post("/api/v1/auth/logout")
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0


def cmd_raw(api: Api, args) -> int:
    params = {}
    for pair in args.params:
        if "=" in pair:
            k, v = pair.split("=", 1)
            params[k] = v
    data = api.post(f"/api/v1/raw/{args.ctrl}/{args.act}", {"params": params})
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0


def cmd_import_local(api: Api, args) -> int:
    """从本机客户端库离线导入。"""
    path = f"?path={urllib.parse.quote(args.path)}" if args.path else ""
    data = api.post("/api/v1/import/local" + path)
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(f"来源  {data.get('source')}")
        print(f"读取  {data.get('read')} 条")
        print(f"写入  {data.get('written')} 条")
        if data.get("note"):
            print(f"\n{data['note']}")
    return 0


def cmd_backup(api: Api, args) -> int:
    if args.restore:
        name = args.restore
        # 恢复会覆盖当前库，先确认
        if not args.yes:
            print(f"将从备份 {name} 恢复，当前库会被覆盖。", file=sys.stderr)
            print("确认请加 --yes", file=sys.stderr)
            return 2
        data = api.post(f"/api/v1/backup/{urllib.parse.quote(name)}/restore?confirm=true")
        if args.json:
            print(json.dumps(data, ensure_ascii=False, indent=2))
        else:
            print(f"已从 {data.get('restored')} 恢复")
            if data.get("safety_copy"):
                print(f"恢复前的副本：{data['safety_copy']}")
            print(f"当前条数：{data.get('cached_bills')}")
        return 0

    if args.list:
        data = api.get("/api/v1/backup")
        if args.json:
            print(json.dumps(data, ensure_ascii=False, indent=2))
        else:
            items = data.get("items") or []
            print(f"备份目录 {data.get('backup_dir')}")
            for it in items:
                print(f"  {it.get('name')}  {it.get('size')} 字节")
            if not items:
                print("(还没有备份)")
        return 0
    data = api.post("/api/v1/backup")
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0


def cmd_add(api: Api, args) -> int:
    """新增一笔账单。"""
    body = {
        "money": args.money,
        "cateid": args.cateid,
        "assetid": args.assetid,
    }
    if args.type is not None:
        body["type"] = args.type
    if args.book_id is not None:
        body["book_id"] = args.book_id
    if args.time:
        body["bill_time"] = args.time
    if args.remark:
        body["remark"] = args.remark
    if args.tags:
        body["tags"] = [t.strip() for t in args.tags.split(",") if t.strip()]

    q = "?dry_run=true" if args.dry_run else ""
    data = api.post("/api/v1/bills" + q, body)
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    if args.dry_run:
        w = data.get("would_create") or {}
        print("【预览】将要新增：")
        print(f"  金额  {_money(w.get('money'))}")
        print(f"  时间  {_ts(w.get('time'))}")
        print(f"  分类  {w.get('cateid')}    资产 {w.get('assetid')}    账本 {w.get('bookid')}")
        print(f"  备注  {w.get('remark') or '—'}")
        print("\n确认无误后去掉 --dry-run 再执行一次")
    else:
        b = data.get("bill") or {}
        print(f"已新增账单 {data.get('id')}")
        print(f"  {_ts(b.get('time'))}  {_type_name(b.get('type'))}  {_money(b.get('money'))}  {b.get('remark') or ''}")
    return 0


def cmd_add_batch(api: Api, args) -> int:
    """从 JSON 文件批量新增。"""
    raw = sys.stdin.read() if args.file == "-" else open(args.file, encoding="utf-8").read()
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(f"JSON 解析失败：{exc}", file=sys.stderr)
        return 2
    items = payload.get("items") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        print("文件内容应是账单数组，或 {\"items\": [...]}", file=sys.stderr)
        return 2
    q = "?dry_run=true" if args.dry_run else ""
    data = api.post("/api/v1/bills/batch-create" + q, {"items": items})
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(f"成功 {data.get('created_count', 0)} 条，失败 {data.get('failed_count', 0)} 条")
        for f in data.get("failed") or []:
            print(f"  第 {f.get('index')} 条：{f.get('error')}")
    return 0


def cmd_delete(api: Api, args) -> int:
    """删除账单。"""
    if args.ids:
        ids = [i.strip() for i in args.ids.split(",") if i.strip()]
        q = "?dry_run=true" if args.dry_run else ""
        data = api.post("/api/v1/bills/batch-delete" + q, {"ids": ids})
        if args.json:
            print(json.dumps(data, ensure_ascii=False, indent=2))
        elif args.dry_run:
            print(f"【预览】将删除 {data.get('matched')} 条，找不到 {len(data.get('missing') or [])} 条")
        else:
            print(f"已删除 {data.get('deleted')} 条")
        return 0

    if not args.bill_id:
        print("需要 --id 或 --ids", file=sys.stderr)
        return 2
    q = "?dry_run=true" if args.dry_run else ""
    data = api.delete(f"/api/v1/bills/{args.bill_id}" + q)
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    elif args.dry_run:
        w = data.get("would_delete") or {}
        print(f"【预览】将删除：{_ts(w.get('time'))} {_money(w.get('money'))} {w.get('remark') or ''}")
    else:
        print(f"已删除 {data.get('id')}")
    return 0


def cmd_restore(api: Api, args) -> int:
    q = "?dry_run=true" if args.dry_run else ""
    data = api.post(f"/api/v1/bills/{args.bill_id}/restore" + q)
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    elif args.dry_run:
        print("【预览】将恢复该账单")
    else:
        print(f"已恢复 {data.get('id')}")
    return 0


def cmd_options(api: Api, args) -> int:
    """列出新增账单时可选的分类与资产。"""
    q = f"?book_id={args.book_id}" if args.book_id is not None else ""
    data = api.get("/api/v1/options" + q)
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    print(f"账本：{data.get('book_name')}（{data.get('book_id')}）\n")
    print("支出分类：")
    for c in data.get("expense_categories") or []:
        print(f"  {c['name']:<12} {c['id']}")
    print("\n收入分类：")
    for c in data.get("income_categories") or []:
        print(f"  {c['name']:<12} {c['id']}")
    print("\n资产：")
    for a in data.get("assets") or []:
        print(f"  {a['name']:<16} {a['id']}  {a['kind'] == 'credit' and '信用' or '资金'}  {a['money']}")
    print("\n新增时可以直接用名称：qianji add --money 25 --cate 三餐 --asset 微信")
    return 0


def cmd_budget(api: Api, args) -> int:
    """预算执行情况。"""
    if args.months:
        data = api.get("/api/v1/budget/months")
        if args.json:
            print(json.dumps(data, ensure_ascii=False, indent=2))
        else:
            print("有预算的月份：" + "、".join(data.get("months") or []) if data.get("months") else "还没有预算数据")
        return 0

    q = {}
    if args.month:
        # 支持 2026-12 或 12
        if "-" in args.month:
            y, m = args.month.split("-")[:2]
            q["year"], q["month"] = int(y), int(m)
        else:
            q["month"] = int(args.month)
    if args.book_id is not None:
        q["book_id"] = args.book_id
    path = "/api/v1/budget" + ("?" + urllib.parse.urlencode(q) if q else "")
    data = api.get(path)
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0

    if not data.get("count"):
        print(data.get("hint") or "这几个月没有预算数据")
        return 0

    y, m = data.get("year"), data.get("month")
    print(f"{y}-{m:02d}  预算 {_money(data.get('total_budget'))}  "
          f"已用 {_money(data.get('total_used'))}  "
          f"剩余 {_money(data.get('total_remaining'))}  "
          f"使用率 {data.get('total_used_pct')}%\n")

    # 账本名从 meta 取，取不到退回 ID
    try:
        meta = api.get("/api/v1/meta")
        book_names = {str(b.get("bookid")): b.get("name") for b in (meta.get("books") or [])}
    except ApiError:
        book_names = {}

    print(f"  {'账本':<18} {'预算':>10} {'已用':>10} {'剩余':>10} {'使用率':>8}  状态")
    print("  " + "-" * 66)
    status_cn = {"ok": "正常", "near": "接近上限", "over": "已超支"}
    for i in data.get("items") or []:
        used = i.get("used")
        pct = i.get("used_pct")
        mark = status_cn.get(i.get("status"), i.get("status") or "")
        bname = book_names.get(str(i.get("book_id"))) or str(i.get("book_id"))
        print(f"  {bname:<18} {_money(i.get('budget')):>10} "
              f"{_money(used) if used is not None else '—':>10} "
              f"{_money(i.get('remaining')) if i.get('remaining') is not None else '—':>10} "
              f"{(str(pct) + '%') if pct is not None else '—':>8}  {mark}")
    return 0


def cmd_ai_usage(api: Api, args) -> int:
    """AI 中转站余额与消耗。"""
    data = api.get("/api/v1/ai/usage", {"refresh": "true" if args.refresh else None})
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    if not data.get("ok"):
        print(f"读取失败：{data.get('error') or '未知错误'}")
        return 1
    unit = data.get("unit") or ""
    print(f"余额 {data.get('balance')} {unit}   （{data.get('plan') or '钱包'}）")
    today = data.get("today") or {}
    total = data.get("total") or {}
    print(f"今日 {today.get('requests', 0)} 次 / {today.get('total_tokens', 0)} tokens / "
          f"约 ${_money(today.get('actual_cost') or today.get('cost'))}")
    print(f"累计 {total.get('requests', 0)} 次 / {total.get('total_tokens', 0)} tokens / "
          f"约 ${_money(total.get('actual_cost') or total.get('cost'))}")
    local = data.get("local") or {}
    print(f"本地对话 {local.get('calls', 0)} 次 / {local.get('total_tokens', 0)} tokens")
    models = data.get("models") or []
    if models:
        print("\n  模型                     请求       tokens        花费")
        print("  " + "-" * 52)
        for m in models[:8]:
            print(f"  {str(m.get('model'))[:22]:<22} {m.get('requests') or 0:>8} {m.get('tokens') or 0:>12} {m.get('cost') or 0:>12}")
    daily = data.get("daily") or []
    if daily and not args.json:
        print("\n最近 7 天：")
        for d in daily[-7:]:
            print(f"  {d.get('date')}  ${_money(d.get('actual_cost') or d.get('cost'))}  {d.get('total_tokens', 0)} tokens")
    return 0


def cmd_ai_knowledge(api: Api, args) -> int:
    """账单知识库快照：给 CLI / Agent 直接当上下文。"""
    data = api.get("/api/v1/ai/knowledge", {"refresh": "true" if args.refresh else None})
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    if not data.get("available"):
        print(data.get("error") or "本地还没有账单缓存，先 sync")
        return 1
    rng = data.get("range") or {}
    print(f"账单 {data.get('bill_count')} 条  {rng.get('first')} → {rng.get('last')}")
    print(f"累计支出 {_money(data.get('all_time_expense'))}  月均 {_money(data.get('avg_month_expense'))}\n")
    print("  月份        支出          收入        净额")
    print("  " + "-" * 44)
    for m in (data.get("months") or [])[-6:]:
        print(f"  {m.get('month')}  {_money(m.get('expense')):>12}  {_money(m.get('income')):>11}  {_money(m.get('net')):>11}")
    print("\n  分类 Top")
    for c in (data.get("top_categories") or [])[:8]:
        print(f"  {str(c.get('category'))[:14]:<14} {_money(c.get('expense')):>12}  {c.get('count', 0)} 笔")
    assets = data.get("assets") or {}
    print(f"\n资产 {_money(assets.get('total'))}  负债 {_money(assets.get('debt'))}  净资产 {_money(assets.get('net_worth'))}")
    return 0


def cmd_ai_chat(api: Api, args) -> int:
    """跟账单 AI 对话（SSE 流式）。"""
    body = {
        "messages": [{"role": "user", "content": " ".join(args.question)}],
        "model": args.model,
        "persist": not args.no_save,
    }
    answer = []
    events = []
    try:
        for ev in api.stream_post("/api/v1/ai/chat", body):
            events.append(ev)
            t = ev.get("type")
            if t == "delta" and not args.json:
                print(ev.get("text") or "", end="", flush=True)
            elif t == "tool_call" and not args.json:
                print(f"\n[工具] {ev.get('name')} {json.dumps(ev.get('arguments') or {}, ensure_ascii=False)}", flush=True)
            elif t == "tool_result" and not args.json:
                print(f"  → {ev.get('summary')}", flush=True)
            elif t == "usage" and not args.json:
                u = ev.get("usage") or {}
                print(f"\n\n[{ev.get('model')} · {u.get('total_tokens', 0)} tokens · {ev.get('elapsed')}s]")
            elif t == "done":
                answer.append(ev.get("text") or "")
            elif t == "error":
                print(f"\n出错：{ev.get('message')}", file=sys.stderr)
                return 1
    except ApiError as exc:
        print(f"请求失败：{exc.message}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps({"answer": "".join(answer[-1:]), "events": events}, ensure_ascii=False, indent=2))
    return 0


def cmd_serve(api: Api | None, args) -> int:
    """起服务（本地模式，不经过 HTTP）。"""
    if args.host:
        os.environ["QIANJI_HOST"] = args.host
    if args.port:
        os.environ["QIANJI_PORT"] = str(args.port)
    from .server import main as serve_main

    serve_main()
    return 0


# ---------------- 辅助 ----------------


def _filter_params(args) -> dict[str, Any]:
    p: dict[str, Any] = {}
    for k in ("since", "until", "book_id", "type", "cateid", "assetid", "tag", "q",
              "min_amount", "max_amount"):
        v = getattr(args, k, None)
        if v is not None and v != "":
            p[k] = v
    month = getattr(args, "month", None)
    if month:
        # month=2026-12 => since/until 覆盖整月
        y, m = month.split("-")
        import calendar

        last = calendar.monthrange(int(y), int(m))[1]
        p["since"] = f"{y}-{m}-01"
        p["until"] = f"{y}-{m}-{last:02d}"
    if getattr(args, "refresh", False):
        p["refresh"] = "true"
    return p


def _ts(v: Any) -> str:
    try:
        from datetime import datetime, timedelta, timezone

        return datetime.fromtimestamp(int(float(v)), timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return str(v)


def _type_name(t: Any) -> str:
    names = {0: "支出", 1: "收入", 2: "转账", 3: "不计入", 4: "收款", 6: "借入",
             7: "借出", 9: "还款", 10: "债务利息", 11: "借款利息"}
    try:
        return names.get(int(float(t)), str(t))
    except Exception:
        return str(t)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="qianji", description="钱迹账单命令行（默认走 HTTP）")

    # 这些选项在主命令和子命令位置都能写（子命令用 SUPPRESS 避免覆盖主命令的值）
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--base", default=argparse.SUPPRESS, help="服务地址")
    common.add_argument("--api-key", default=argparse.SUPPRESS, help="访问密钥")
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="输出 JSON")
    common.add_argument("--timeout", type=float, default=argparse.SUPPRESS)

    p.add_argument("--base", default=DEFAULT_BASE, help=f"服务地址，默认 {DEFAULT_BASE}")
    p.add_argument("--api-key", default=None, help="服务端设置了 QIANJI_API_KEY 时填这里")
    p.add_argument("--json", action="store_true", help="输出 JSON（便于程序/AI 解析）")
    p.add_argument("--timeout", type=float, default=60.0)

    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="服务与登录状态", parents=[common])

    b = sub.add_parser("bills", help="查询账单", parents=[common])
    _add_filters(b)
    b.add_argument("--month", help="整月，如 2026-12")
    b.add_argument("--limit", type=int, default=20)
    b.add_argument("--offset", type=int, default=0)
    b.add_argument("--order", default="time_desc",
                   choices=["time_desc", "time_asc", "amount_desc", "amount_asc", "updated_desc"])
    b.add_argument("--fields", help="只返回这些字段，逗号分隔")

    s = sub.add_parser("search", help="按备注关键词搜索", parents=[common])
    s.add_argument("keyword")
    s.add_argument("--since")
    s.add_argument("--until")
    s.add_argument("--limit", type=int, default=20)

    st = sub.add_parser("stats", help="统计", parents=[common])
    st.add_argument("what", choices=["overview", "monthly", "insights", "categories",
                                     "assets", "tags", "daily", "trend", "weekday"])
    st.add_argument("--month")
    st.add_argument("--since")
    st.add_argument("--until")
    st.add_argument("--book-id", type=int)
    st.add_argument("--months", type=int, default=12)

    d = sub.add_parser("digest", help="给 AI 的一页摘要", parents=[common])
    _add_filters(d)
    d.add_argument("--month")
    d.add_argument("--limit", type=int, default=10)

    e = sub.add_parser("export", help="导出账单", parents=[common])
    _add_filters(e)
    e.add_argument("--month")
    e.add_argument("--format", default="csv", choices=["csv", "json", "jsonl", "md"])
    e.add_argument("--limit", type=int, default=5000)
    e.add_argument("--order", default="time_desc")
    e.add_argument("-o", "--output", help="写入文件，缺省打印到标准输出")

    im = sub.add_parser("images", help="查看/下载账单图片", parents=[common])
    im.add_argument("bill_id")
    im.add_argument("--style", default="small", choices=["small", "medium", "origin"])
    im.add_argument("--download", action="store_true", help="把图片下载到本地")
    im.add_argument("-o", "--output", default="qianji-images", help="下载目录，默认 ./qianji-images")

    sy = sub.add_parser("sync", help="同步最新账单", parents=[common])
    sy.add_argument("--full", action="store_true")

    il = sub.add_parser("import-local", help="从本机客户端库离线导入历史账单", parents=[common])
    il.add_argument("--path", help="客户端 sqlite 路径，缺省自动找")

    bd = sub.add_parser("budget", help="预算执行情况", parents=[common])
    bd.add_argument("--month", help="YYYY-MM 或 月份数字，默认本月")
    bd.add_argument("--book-id", type=int, dest="book_id", help="只看某个账本")
    bd.add_argument("--months", action="store_true", help="列出有预算的月份")

    op = sub.add_parser("options", help="列出新增账单可选的分类与资产", parents=[common])
    op.add_argument("--book-id", type=int, dest="book_id", help="账本 ID，默认日常账本")

    ad = sub.add_parser("add", help="新增一笔账单", parents=[common])
    ad.add_argument("--money", type=float, required=True, help="金额，必须大于 0")
    ad.add_argument("--cate", "--cateid", dest="cateid", required=True,
                    help="分类名称或 ID（自动按账本解析，推荐用名称）")
    ad.add_argument("--asset", "--assetid", dest="assetid", required=True,
                    help="资产名称或 ID（推荐用名称）")
    ad.add_argument("--type", type=int, default=0, choices=[0, 1, 2, 3], help="0支出 1收入 2转账 3不计入")
    ad.add_argument("--book-id", type=int, dest="book_id", help="账本 ID，默认 -1 日常账本")
    ad.add_argument("--time", help="账单时间 YYYY-MM-DD[ HH:MM:SS]，默认现在")
    ad.add_argument("--remark", help="备注")
    ad.add_argument("--tags", help="标签，英文逗号分隔")
    ad.add_argument("--dry-run", action="store_true", dest="dry_run", help="只预览不提交")

    ab = sub.add_parser("add-batch", help="从 JSON 文件批量新增（- 表示读标准输入）", parents=[common])
    ab.add_argument("file", help="JSON 文件路径，或 - 读 stdin")
    ab.add_argument("--dry-run", action="store_true", dest="dry_run")

    dl = sub.add_parser("delete", help="删除账单", parents=[common])
    dl.add_argument("--id", dest="bill_id", help="单个账单 ID")
    dl.add_argument("--ids", help="多个 ID，英文逗号分隔")
    dl.add_argument("--dry-run", action="store_true", dest="dry_run")

    rs = sub.add_parser("restore", help="恢复被删除的账单", parents=[common])
    rs.add_argument("bill_id")
    rs.add_argument("--dry-run", action="store_true", dest="dry_run")

    bk = sub.add_parser("backup", help="立即备份 / 查看列表 / 从备份恢复", parents=[common])
    bk.add_argument("--list", action="store_true", help="只看列表，不新建备份")
    bk.add_argument("--restore", metavar="NAME", help="从指定备份恢复（会覆盖当前库）")
    bk.add_argument("--yes", action="store_true", help="配合 --restore，跳过确认提示")

    lg = sub.add_parser("login", help="登录钱迹账号", parents=[common])
    lg.add_argument("--email")
    lg.add_argument("--password")

    sub.add_parser("logout", help="登出并清空本地凭据", parents=[common])

    r = sub.add_parser("raw", help="透传任意上游接口", parents=[common])
    r.add_argument("ctrl")
    r.add_argument("act")
    r.add_argument("params", nargs="*", help="k=v 形式参数")

    au = sub.add_parser("ai-usage", help="AI 中转站余额与消耗", parents=[common])
    au.add_argument("--refresh", action="store_true", help="绕过 60 秒缓存")

    ak = sub.add_parser("ai-knowledge", help="账单知识库快照（给 Agent 当上下文）", parents=[common])
    ak.add_argument("--refresh", action="store_true")

    ac = sub.add_parser("ai-chat", help="跟账单 AI 对话（流式）", parents=[common])
    ac.add_argument("question", nargs="+", help="要问的问题")
    ac.add_argument("--model", help="模型 id，默认服务端配置")
    ac.add_argument("--no-save", action="store_true", dest="no_save", help="不写入会话历史")

    sv = sub.add_parser("serve", help="启动本地服务")
    sv.add_argument("--host")
    sv.add_argument("--port", type=int)

    return p


def _add_filters(p: argparse.ArgumentParser) -> None:
    p.add_argument("--since", help="起始日期 YYYY-MM-DD")
    p.add_argument("--until", help="结束日期 YYYY-MM-DD")
    p.add_argument("--book-id", type=int, dest="book_id")
    p.add_argument("--type", type=int, help="0支出 1收入 2转账 3不计入")
    p.add_argument("--cateid", type=int)
    p.add_argument("--assetid", type=int)
    p.add_argument("--tag")
    p.add_argument("--q", help="备注关键词")
    p.add_argument("--min-amount", type=float, dest="min_amount")
    p.add_argument("--max-amount", type=float, dest="max_amount")
    p.add_argument("--refresh", action="store_true", help="先同步再查")


HANDLERS = {
    "status": cmd_status,
    "bills": cmd_bills,
    "search": cmd_search,
    "stats": cmd_stats,
    "digest": cmd_digest,
    "export": cmd_export,
    "images": cmd_images,
    "sync": cmd_sync,
    "import-local": cmd_import_local,
    "add": cmd_add,
    "options": cmd_options,
    "budget": cmd_budget,
    "ai-usage": cmd_ai_usage,
    "ai-knowledge": cmd_ai_knowledge,
    "ai-chat": cmd_ai_chat,
    "add-batch": cmd_add_batch,
    "delete": cmd_delete,
    "restore": cmd_restore,
    "backup": cmd_backup,
    "login": cmd_login,
    "logout": cmd_logout,
    "raw": cmd_raw,
    "serve": cmd_serve,
}


def main(argv: list[str] | None = None) -> int:
    # Windows 控制台默认 GBK，中文会乱码；强制 UTF-8 输出
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except Exception:
            pass

    args = build_parser().parse_args(argv)
    api = None if args.cmd == "serve" else Api(args.base, args.api_key, args.timeout)
    handler = HANDLERS[args.cmd]
    try:
        return handler(api, args)
    except ApiError as e:
        print(f"错误：{e}", file=sys.stderr)
        if e.status == 401:
            print("提示：服务需要访问密钥，试试 --api-key；未登录则先 qianji login", file=sys.stderr)
        if e.status == 0:
            print("提示：服务没在运行？先 qianji serve，或用 --base 指向已有实例", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())


