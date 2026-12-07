"""命令行入口。

用法：
  python -m qianji_api login --email <邮箱> --password <密码>
  python -m qianji_api sync [--full]
  python -m qianji_api bills --limit 20 [--month 2026-12]
  python -m qianji_api summary [--month 2026-12]
  python -m qianji_api serve [--port 50011]
  python -m qianji_api raw <ctrl> <act> [k=v ...]
"""

from __future__ import annotations

import argparse
import json
import os
import sys

from .service import QianjiService


def _service() -> QianjiService:
    return QianjiService(
        os.environ.get("QIANJI_DB_PATH", "qianji.db"),
        email=os.environ.get("QIANJI_EMAIL"),
        password=os.environ.get("QIANJI_PASSWORD"),
        cache_ttl=int(os.environ.get("QIANJI_CACHE_TTL", "300")),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="qianji_api", description="钱迹账单本地接口")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_login = sub.add_parser("login", help="登录并持久化 token")
    p_login.add_argument("--email", default=os.environ.get("QIANJI_EMAIL"))
    p_login.add_argument("--password", default=os.environ.get("QIANJI_PASSWORD"))

    p_sync = sub.add_parser("sync", help="同步账单")
    p_sync.add_argument("--full", action="store_true")

    p_bills = sub.add_parser("bills", help="查询账单")
    p_bills.add_argument("--limit", type=int, default=20)
    p_bills.add_argument("--since")
    p_bills.add_argument("--until")
    p_bills.add_argument("--book-id", type=int)
    p_bills.add_argument("--refresh", action="store_true")
    p_bills.add_argument("--json", action="store_true", help="输出原始 JSON")

    p_sum = sub.add_parser("summary", help="月度汇总")
    p_sum.add_argument("--month")

    p_serve = sub.add_parser("serve", help="启动 HTTP 服务")
    p_serve.add_argument("--host", default=os.environ.get("QIANJI_HOST", "127.0.0.1"))
    p_serve.add_argument("--port", type=int, default=int(os.environ.get("QIANJI_PORT", "50011")))

    p_raw = sub.add_parser("raw", help="透传任意上游接口")
    p_raw.add_argument("ctrl")
    p_raw.add_argument("act")
    p_raw.add_argument("pairs", nargs="*", help="k=v 形式参数")

    args = parser.parse_args(argv)
    svc = _service()

    if args.cmd == "login":
        info = svc.login(args.email, args.password)
        print(json.dumps({"ok": True, **info}, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "sync":
        result = svc.sync(full=args.full)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "bills":
        rows = svc.bills(
            since=args.since,
            until=args.until,
            book_id=args.book_id,
            limit=args.limit,
            refresh=args.refresh,
        )
        if args.json:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
        else:
            for b in rows:
                print(
                    f"{b.get('time')} | id={b.get('id')} | type={b.get('type')} | "
                    f"{b.get('money')} | {b.get('remark')}"
                )
        return 0

    if args.cmd == "summary":
        print(json.dumps(svc.summary(month=args.month), ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "raw":
        params = {}
        for pair in args.pairs:
            if "=" in pair:
                k, v = pair.split("=", 1)
                params[k] = v
        print(json.dumps(svc.call(args.ctrl, args.act, params), ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "serve":
        os.environ["QIANJI_HOST"] = args.host
        os.environ["QIANJI_PORT"] = str(args.port)
        from .server import main as serve_main

        serve_main()
        return 0

    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
