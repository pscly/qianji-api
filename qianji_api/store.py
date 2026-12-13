"""本地持久化：凭据、账单缓存、增量水印。

设计取舍：
- 账单整条以 raw JSON 原文保存，同时把常用字段抽成列用于索引/筛选，
  这样上游加字段不会导致解析失败。
- 增量水印按账本(bookid)分别保存，直接采用服务端回传的 lasttimes，
  不在本地自增。
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any

ORDER_SQL = {
    "time_desc": "bill_time DESC, id DESC",
    "time_asc": "bill_time ASC, id ASC",
    "amount_desc": "ABS(money) DESC, bill_time DESC",
    "amount_asc": "ABS(money) ASC, bill_time DESC",
    "updated_desc": "updatetime DESC, bill_time DESC",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS credential (
    id         INTEGER PRIMARY KEY CHECK (id = 1),
    email      TEXT NOT NULL,
    pwd_hash   TEXT NOT NULL,
    uid        TEXT,
    user_name  TEXT,
    utoken     TEXT,
    devid      TEXT NOT NULL,
    devname    TEXT NOT NULL,
    books      TEXT,
    login_at   REAL
);

CREATE TABLE IF NOT EXISTS bill (
    id          TEXT PRIMARY KEY,
    bookid      INTEGER,
    bill_time   INTEGER,
    money       REAL,
    type        INTEGER,
    cateid      INTEGER,
    assetid     INTEGER,
    fromid      INTEGER,
    targetid    INTEGER,
    remark      TEXT,
    status      INTEGER,
    updatetime  INTEGER,
    raw         TEXT NOT NULL,
    synced_at   REAL
);
CREATE INDEX IF NOT EXISTS idx_bill_time ON bill(bill_time DESC);
CREATE INDEX IF NOT EXISTS idx_bill_book ON bill(bookid, bill_time DESC);

CREATE TABLE IF NOT EXISTS sync_state (
    bookid      INTEGER PRIMARY KEY,
    last_time   INTEGER NOT NULL,
    updated_at  REAL
);

CREATE TABLE IF NOT EXISTS kv (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS audit (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    bill_id     TEXT NOT NULL,
    action      TEXT NOT NULL,
    before_json TEXT,
    after_json  TEXT,
    source      TEXT,
    created_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_bill ON audit(bill_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_audit_time ON audit(created_at DESC);

CREATE TABLE IF NOT EXISTS budget (
    budget_id   INTEGER PRIMARY KEY,
    userid      TEXT,
    bookid      INTEGER,
    type        INTEGER,
    typeinfo    TEXT,
    flag        INTEGER,
    cateid      INTEGER,
    money       REAL,
    createtime  INTEGER,
    sort        INTEGER
);
CREATE INDEX IF NOT EXISTS idx_budget_month ON budget(typeinfo);

CREATE TABLE IF NOT EXISTS ai_message (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL,
    role            TEXT NOT NULL,
    content         TEXT,
    meta            TEXT,
    created_at      REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ai_message_conv ON ai_message(conversation_id, id);

CREATE TABLE IF NOT EXISTS ai_ledger (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    model           TEXT,
    prompt_tokens   INTEGER DEFAULT 0,
    completion_tokens INTEGER DEFAULT 0,
    total_tokens    INTEGER DEFAULT 0,
    elapsed         REAL,
    conversation_id TEXT,
    created_at      REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ai_ledger_time ON ai_ledger(created_at DESC);
"""


class Store:
    def __init__(self, db_path: str | Path):
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._all_conns: list[sqlite3.Connection] = []
        self._conn_lock = threading.Lock()

        # journal_mode 是**持久化**的库属性，只需设一次。
        # 每建一个连接都执行 PRAGMA journal_mode=WAL 在多线程并发下会争抢
        # 文件锁，偶发 `unable to open database file`（实测出现过 500）。
        boot = sqlite3.connect(self.path, timeout=15.0)
        try:
            boot.execute("PRAGMA journal_mode=WAL")
            boot.execute("PRAGMA synchronous=NORMAL")
            boot.executescript(SCHEMA)
            boot.commit()
        finally:
            boot.close()

        conn = self.conn
        conn.execute("PRAGMA busy_timeout=15000")

    def _connect(self) -> sqlite3.Connection:
        """新建连接。

        只设与连接相关的参数；journal_mode 在 __init__ 里统一设好，
        这里再设一次会在并发下抢锁。
        """
        conn = sqlite3.connect(self.path, check_same_thread=False, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=15000")
        conn.execute("PRAGMA synchronous=NORMAL")
        with self._conn_lock:
            self._all_conns.append(conn)
        return conn

    @property
    def conn(self) -> sqlite3.Connection:
        """每个线程一个连接。

        FastAPI 的同步端点跑在线程池里，多条线程共用一个 sqlite3 连接会触发
        `bad parameter or other API misuse`（并发误用），所以按线程隔离。
        WAL + busy_timeout 负责跨连接读写协调。
        """
        c = getattr(self._local, "conn", None)
        if c is None:
            c = self._connect()
            self._local.conn = c
        return c

    @conn.setter
    def conn(self, value: sqlite3.Connection) -> None:
        self._local.conn = value

    # ---------- 凭据 ----------

    def get_credential(self) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM credential WHERE id = 1").fetchone()
        if not row:
            return None
        data = dict(row)
        try:
            data["books"] = json.loads(data["books"]) if data.get("books") else []
        except json.JSONDecodeError:
            data["books"] = []
        return data

    def save_credential(self, **fields: Any) -> None:
        cur = self.get_credential() or {}
        merged = {
            "email": fields.get("email", cur.get("email", "")),
            "pwd_hash": fields.get("pwd_hash", cur.get("pwd_hash", "")),
            "uid": fields.get("uid", cur.get("uid", "")),
            "user_name": fields.get("user_name", cur.get("user_name", "")),
            "utoken": fields.get("utoken", cur.get("utoken", "")),
            "devid": fields.get("devid", cur.get("devid") or str(uuid.uuid4())),
            "devname": fields.get("devname", cur.get("devname") or "qianji-api"),
            "books": json.dumps(fields.get("books", cur.get("books") or []), ensure_ascii=False),
            "login_at": fields.get("login_at", time.time()),
        }
        self.conn.execute(
            """INSERT INTO credential (id, email, pwd_hash, uid, user_name, utoken, devid, devname, books, login_at)
               VALUES (1, :email, :pwd_hash, :uid, :user_name, :utoken, :devid, :devname, :books, :login_at)
               ON CONFLICT(id) DO UPDATE SET
                 email=excluded.email, pwd_hash=excluded.pwd_hash, uid=excluded.uid,
                 user_name=excluded.user_name, utoken=excluded.utoken, devid=excluded.devid,
                 devname=excluded.devname, books=excluded.books, login_at=excluded.login_at""",
            merged,
        )
        self.conn.commit()

    def set_token(self, utoken: str) -> None:
        self.conn.execute("UPDATE credential SET utoken = ? WHERE id = 1", (utoken,))
        self.conn.commit()

    # ---------- 同步水印 ----------

    def get_sync_times(self) -> dict[str, int]:
        rows = self.conn.execute("SELECT bookid, last_time FROM sync_state").fetchall()
        return {str(r["bookid"]): int(r["last_time"]) for r in rows}

    def set_sync_time(self, bookid: int, last_time: int) -> None:
        self.conn.execute(
            """INSERT INTO sync_state (bookid, last_time, updated_at) VALUES (?,?,?)
               ON CONFLICT(bookid) DO UPDATE SET last_time=excluded.last_time, updated_at=excluded.updated_at""",
            (bookid, last_time, time.time()),
        )
        self.conn.commit()

    def reset_sync_state(self) -> None:
        self.conn.execute("DELETE FROM sync_state")
        self.conn.commit()

    # ---------- 账单 ----------

    def idem_get(self, key: str, max_age: int = 86400) -> dict[str, Any] | None:
        """取幂等记录。超过 max_age 视为过期。

        kv 表只有 key/value 两列，所以把时间戳一起塞进 value：
        {"at": <ts>, "payload": {...}}
        """
        raw = self.kv_get(f"idem:{key}")
        if not raw:
            return None
        try:
            rec = json.loads(raw)
            at = float(rec.get("at") or 0)
            if time.time() - at > max_age:
                return None
            payload = rec.get("payload")
            return payload if isinstance(payload, dict) else None
        except (json.JSONDecodeError, TypeError, ValueError):
            return None

    def idem_put(self, key: str, payload: dict[str, Any]) -> None:
        """记录一次幂等结果，供重试时原样返回。"""
        self.kv_set(
            f"idem:{key}",
            json.dumps({"at": time.time(), "payload": payload}, ensure_ascii=False),
        )

    def dimension_summary(self) -> dict[str, Any]:
        books: list[dict[str, Any]] = []
        try:
            for bookid, name in self.conn.execute(
                "SELECT bookid, MAX(json_extract(raw,'$.bookname')) FROM bill GROUP BY bookid"
            ).fetchall():
                books.append({"bookid": bookid, "name": name})
        except sqlite3.Error:
            books = [{"bookid": b, "name": None} for (b,) in
                     self.conn.execute("SELECT DISTINCT bookid FROM bill").fetchall()]
        cats = [r[0] for r in self.conn.execute("SELECT DISTINCT cateid FROM bill").fetchall()]
        assets = [r[0] for r in self.conn.execute("SELECT DISTINCT assetid FROM bill").fetchall()]
        return {"books": books, "categories": cats, "assets": assets}

    def upsert_budgets(self, rows: list[dict[str, Any]]) -> int:
        """写入预算行（来自客户端库导入）。"""
        if not rows:
            return 0
        payload = []
        for r in rows:
            payload.append((
                r.get("budgetid"),
                r.get("userid"),
                r.get("bookid"),
                r.get("type"),
                r.get("typeinfo"),
                r.get("flag"),
                r.get("cateid"),
                r.get("money"),
                r.get("createtime"),
                r.get("sort"),
            ))
        self.conn.executemany(
            "INSERT INTO budget (budget_id,userid,bookid,type,typeinfo,flag,cateid,money,createtime,sort) "
            "VALUES (?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(budget_id) DO UPDATE SET "
            "money=excluded.money, typeinfo=excluded.typeinfo, cateid=excluded.cateid, "
            "bookid=excluded.bookid, type=excluded.type, flag=excluded.flag",
            payload,
        )
        self.conn.commit()
        return len(payload)

    def all_budgets(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT budget_id AS budgetid, userid, bookid, type, typeinfo, flag, cateid, money, "
            "createtime, sort FROM budget"
        ).fetchall()
        return [dict(r) for r in rows]

    def month_spend_by_book(self, since: int, until: int) -> dict[str, float]:
        """按账本汇总某段时间的支出（type=0）。"""
        rows = self.conn.execute(
            "SELECT bookid, SUM(money) AS s FROM bill "
            "WHERE type = 0 AND bill_time >= ? AND bill_time < ? GROUP BY bookid",
            (since, until),
        ).fetchall()
        return {str(r["bookid"]): float(r["s"] or 0) for r in rows}

    def upsert_bills(self, bills: list[dict[str, Any]]) -> int:
        now = time.time()
        rows = []
        for b in bills:
            try:
                bid = str(b.get("id"))
                if not bid or bid == "None":
                    continue
                # 19 位账单 ID 超出 JS 安全整数范围，统一以字符串落库/对外输出
                normalized = dict(b)
                normalized["id"] = bid
                rows.append(
                    (
                        bid,
                        _int(b.get("bookid"), -1),
                        _int(b.get("time") or b.get("createtime"), 0),
                        _float(b.get("money")),
                        _int(b.get("type"), 0),
                        _int(b.get("cateid"), 0),
                        _int(b.get("assetid"), 0),
                        _int(b.get("fromid"), 0),
                        _int(b.get("targetid"), 0),
                        str(b.get("remark") or ""),
                        _int(b.get("status"), 1),
                        _int(b.get("updatetime"), 0),
                        json.dumps(normalized, ensure_ascii=False),
                        now,
                    )
                )
            except Exception:
                continue
        if not rows:
            return 0
        self.conn.executemany(
            """INSERT INTO bill (id, bookid, bill_time, money, type, cateid, assetid, fromid, targetid,
                                 remark, status, updatetime, raw, synced_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET
                 bookid=excluded.bookid, bill_time=excluded.bill_time, money=excluded.money,
                 type=excluded.type, cateid=excluded.cateid, assetid=excluded.assetid,
                 fromid=excluded.fromid, targetid=excluded.targetid, remark=excluded.remark,
                 status=excluded.status, updatetime=excluded.updatetime, raw=excluded.raw,
                 synced_at=excluded.synced_at""",
            rows,
        )
        self.conn.commit()
        return len(rows)

    def delete_bills(self, ids: list[Any]) -> int:
        keys = [(str(i),) for i in ids if i is not None]
        if not keys:
            return 0
        self.conn.executemany("DELETE FROM bill WHERE id = ?", keys)
        self.conn.commit()
        return len(keys)

    def query_bills(
        self,
        *,
        q: str | None = None,
        since: int | None = None,
        until: int | None = None,
        book_id: int | None = None,
        bill_type: int | None = None,
        cateid: int | None = None,
        cateids: list[int] | None = None,
        assetid: int | None = None,
        tag: str | None = None,
        min_amount: float | None = None,
        max_amount: float | None = None,
        limit: int = 50,
        offset: int = 0,
        order: str = "time_desc",
    ) -> list[dict[str, Any]]:
        sql, args = self._build_where(
            q=q,
            since=since,
            until=until,
            book_id=book_id,
            bill_type=bill_type,
            cateid=cateid,
            cateids=cateids,
            assetid=assetid,
            tag=tag,
            min_amount=min_amount,
            max_amount=max_amount,
        )
        stmt = "SELECT raw FROM bill" + sql + f" ORDER BY {ORDER_SQL.get(order, ORDER_SQL['time_desc'])} LIMIT ? OFFSET ?"
        rows = self.conn.execute(stmt, [*args, limit, offset]).fetchall()
        return [json.loads(r["raw"]) for r in rows]

    def count_filtered(
        self,
        *,
        q: str | None = None,
        since: int | None = None,
        until: int | None = None,
        book_id: int | None = None,
        bill_type: int | None = None,
        cateid: int | None = None,
        cateids: list[int] | None = None,
        assetid: int | None = None,
        tag: str | None = None,
        min_amount: float | None = None,
        max_amount: float | None = None,
    ) -> int:
        sql, args = self._build_where(
            q=q,
            since=since,
            until=until,
            book_id=book_id,
            bill_type=bill_type,
            cateid=cateid,
            cateids=cateids,
            assetid=assetid,
            tag=tag,
            min_amount=min_amount,
            max_amount=max_amount,
        )
        row = self.conn.execute("SELECT COUNT(*) c FROM bill" + sql, args).fetchone()
        return int(row["c"])

    def _build_where(self, **kw: Any) -> tuple[str, list[Any]]:
        where: list[str] = []
        args: list[Any] = []
        if kw.get("since") is not None:
            where.append("bill_time >= ?")
            args.append(kw["since"])
        if kw.get("until") is not None:
            where.append("bill_time <= ?")
            args.append(kw["until"])
        if kw.get("book_id") is not None:
            where.append("bookid = ?")
            args.append(kw["book_id"])
        if kw.get("bill_type") is not None:
            where.append("type = ?")
            args.append(kw["bill_type"])
        cateids = kw.get("cateids")
        if cateids:
            # 同名分类跨账本：一组 ID 一起命中
            nums = [int(c) for c in cateids]
            where.append("cateid IN (" + ",".join("?" for _ in nums) + ")")
            args.extend(nums)
        elif kw.get("cateid") is not None:
            where.append("cateid = ?")
            args.append(kw["cateid"])
        if kw.get("assetid") is not None:
            where.append("(assetid = ? OR fromid = ? OR targetid = ?)")
            args.extend([kw["assetid"]] * 3)
        if kw.get("q"):
            # 只匹配备注：以前连 raw JSON 一起 LIKE，会把分类名/资产名也算命中，
            # 搜「零食」会返回该分类下的全部账单，跟文档写的「匹配备注」不符。
            where.append("remark LIKE ?")
            args.append(f"%{kw['q']}%")
        if kw.get("tag"):
            # 标签存在 raw JSON 的 extra.tags 里，按 JSON 字符串片段匹配
            where.append("raw LIKE ?")
            args.append(f'%"{kw["tag"]}"%')
        if kw.get("min_amount") is not None:
            where.append("ABS(money) >= ?")
            args.append(kw["min_amount"])
        if kw.get("max_amount") is not None:
            where.append("ABS(money) <= ?")
            args.append(kw["max_amount"])
        return (" WHERE " + " AND ".join(where) if where else ""), args

    def get_raw(self, bill_id: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT raw FROM bill WHERE id = ?", (str(bill_id),)).fetchone()
        return json.loads(row["raw"]) if row else None

    def all_filtered(self, **kw: Any) -> list[dict[str, Any]]:
        """取筛选后的全部行（聚合用）。"""
        limit = kw.pop("limit", 100000)
        offset = kw.pop("offset", 0)
        order = kw.pop("order", "time_desc")
        return self.query_bills(limit=limit, offset=offset, order=order, **kw)

    def lean_rows(self, *, with_raw: bool = False, **kw: Any) -> list[dict[str, Any]]:
        """聚合专用的精简查询：只取需要的列，不解析整条 raw。

        5 万行下 all_filtered 约 230ms，其中 82% 花在 json.loads 上；
        只要 time/type/money/cateid/assetid 的话可以降到 40ms 左右。
        """
        offset = kw.pop("offset", 0)
        order = kw.pop("order", "time_desc")
        limit = kw.pop("limit", 100000)
        sql, args = self._build_where(**kw)
        cols = "COALESCE(bill_time, 0) AS time, type, money, cateid, assetid" + (", raw" if with_raw else "")
        stmt = (
            "SELECT " + cols + " FROM bill" + sql
            + f" ORDER BY {ORDER_SQL.get(order, ORDER_SQL['time_desc'])} LIMIT ? OFFSET ?"
        )
        out: list[dict[str, Any]] = []
        for r in self.conn.execute(stmt, [*args, limit, offset]).fetchall():
            item = {
                "time": r["time"],
                "type": r["type"],
                "money": r["money"],
                "cateid": r["cateid"],
                "assetid": r["assetid"],
            }
            if with_raw:
                try:
                    item["raw"] = json.loads(r["raw"])
                    extra = item["raw"].get("extra")
                    if isinstance(extra, dict):
                        item["extra"] = extra
                except (json.JSONDecodeError, TypeError):
                    item["raw"] = {}
            out.append(item)
        return out


    def count_bills(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) c FROM bill").fetchone()["c"])

    def latest_synced_at(self) -> float | None:
        row = self.conn.execute("SELECT MAX(synced_at) t FROM bill").fetchone()
        return float(row["t"]) if row and row["t"] else None

    # ---------- kv ----------

    def kv_get(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default

    def kv_set(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO kv (key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        self.conn.commit()

    # ---------- 审计 ----------

    def add_audit(
        self,
        bill_id: str,
        action: str,
        before: dict[str, Any] | None,
        after: dict[str, Any] | None,
        source: str = "api",
    ) -> int:
        cur = self.conn.execute(
            "INSERT INTO audit (bill_id, action, before_json, after_json, source, created_at) VALUES (?,?,?,?,?,?)",
            (
                str(bill_id),
                action,
                json.dumps(before, ensure_ascii=False) if before else None,
                json.dumps(after, ensure_ascii=False) if after else None,
                source,
                time.time(),
            ),
        )
        self.conn.commit()
        return int(cur.lastrowid or 0)

    def latest_audit(self, bill_id: str, actions: tuple[str, ...] = ("update",)) -> dict[str, Any] | None:
        marks = ",".join("?" * len(actions))
        row = self.conn.execute(
            f"SELECT * FROM audit WHERE bill_id = ? AND action IN ({marks}) ORDER BY id DESC LIMIT 1",
            (str(bill_id), *actions),
        ).fetchone()
        if not row:
            return None
        item = dict(row)
        item["before"] = json.loads(item["before_json"]) if item.get("before_json") else None
        item["after"] = json.loads(item["after_json"]) if item.get("after_json") else None
        return item

    def list_audit(self, limit: int = 50, offset: int = 0, bill_id: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM audit"
        args: list[Any] = []
        if bill_id:
            sql += " WHERE bill_id = ?"
            args.append(str(bill_id))
        sql += " ORDER BY id DESC LIMIT ? OFFSET ?"
        args.extend([limit, offset])
        rows = self.conn.execute(sql, args).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item["before"] = json.loads(item["before_json"]) if item.get("before_json") else None
            item["after"] = json.loads(item["after_json"]) if item.get("after_json") else None
            out.append(item)
        return out

    def count_audit(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) c FROM audit").fetchone()["c"])

    # ---------- 备份 ----------

    def backup(self, backup_dir: str | Path, keep: int = 14) -> str:
        """用 sqlite 在线备份 API 复制一份，保留最近 keep 份。

        文件名带毫秒并做撞名规避：只到秒的话，同一秒内连续两次备份
        （例如「恢复前自动备份」紧跟着「手动备份」）会互相覆盖，
        恢复时可能拿到被覆盖后的新数据。
        """
        target_dir = Path(backup_dir)
        target_dir.mkdir(parents=True, exist_ok=True)
        now = time.time()
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
        ms = int((now % 1) * 1000)
        target = target_dir / f"qianji-{stamp}-{ms:03d}.db"
        seq = 1
        while target.exists():
            target = target_dir / f"qianji-{stamp}-{ms:03d}-{seq}.db"
            seq += 1

        dst = sqlite3.connect(target)
        try:
            with dst:
                self.conn.backup(dst)
        finally:
            dst.close()
        files = sorted(target_dir.glob("qianji-*.db"))
        for old in files[:-keep] if keep > 0 else []:
            try:
                old.unlink()
            except OSError:
                pass
        return str(target)

    def backups(self, backup_dir: str | Path) -> list[dict[str, Any]]:
        target_dir = Path(backup_dir)
        if not target_dir.exists():
            return []
        out = []
        for f in sorted(target_dir.glob("qianji-*.db"), reverse=True):
            out.append({"name": f.name, "size": f.stat().st_size, "mtime": f.stat().st_mtime})
        return out

    TABLES_FOR_RESTORE = ("credential", "bill", "sync_state", "kv", "audit")

    def restore_from(self, src_path: str | Path) -> int:
        """用备份库的内容整体覆盖当前库（SQL 层，不碰文件）。

        Windows 下 -wal/-shm 常被占用，删文件/换文件会 PermissionError，
        一旦关连接再失败整个服务就瘫了。所以这里用 ATTACH + 逐表覆盖，
        全程在同一个连接里完成，失败也不影响现有连接。
        """
        src = Path(src_path)
        if not src.exists():
            raise FileNotFoundError(src)

        self.conn.execute("ATTACH DATABASE ? AS bk", (str(src),))
        try:
            present = {
                row["name"]
                for row in self.conn.execute("SELECT name FROM bk.sqlite_master WHERE type='table'").fetchall()
            }
            with self.conn:
                for table in self.TABLES_FOR_RESTORE:
                    if table not in present:
                        continue
                    self.conn.execute(f"DELETE FROM main.{table}")
                    self.conn.execute(f"INSERT INTO main.{table} SELECT * FROM bk.{table}")
        finally:
            self.conn.execute("DETACH DATABASE bk")
        return self.count_bills()

    def purge_account_data(self) -> dict[str, int]:
        """清空与账号绑定的本地缓存。

        登出时必须调用：否则换一个账号登录，会先读到上一个账号的
        账本/分类/账单缓存，既错又泄露。
        """
        counts = {}
        for table in ("bill", "sync_state", "audit"):
            row = self.conn.execute(f"SELECT COUNT(*) c FROM {table}").fetchone()
            counts[table] = int(row["c"])
            self.conn.execute(f"DELETE FROM {table}")
        # 元数据与同步水位相关缓存
        self.conn.execute("DELETE FROM kv WHERE key IN ('meta_cache', 'meta_cache_at', 'last_backup_at')")
        self.conn.commit()
        return counts

    # ---------- AI 对话与用量 ----------

    def ai_append_message(self, conversation_id: str, role: str, content: str,
                          meta: dict[str, Any] | None = None) -> int:
        cur = self.conn.execute(
            "INSERT INTO ai_message (conversation_id, role, content, meta, created_at) VALUES (?,?,?,?,?)",
            (conversation_id, role, content or "", json.dumps(meta or {}, ensure_ascii=False), time.time()),
        )
        self.conn.commit()
        return int(cur.lastrowid or 0)

    def ai_messages(self, conversation_id: str, limit: int = 200) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM ai_message WHERE conversation_id = ? ORDER BY id ASC LIMIT ?",
            (conversation_id, limit),
        ).fetchall()
        out = []
        for r in rows:
            try:
                meta = json.loads(r["meta"]) if r["meta"] else {}
            except json.JSONDecodeError:
                meta = {}
            out.append({
                "id": r["id"], "role": r["role"], "content": r["content"],
                "meta": meta, "created_at": r["created_at"],
            })
        return out

    def ai_conversations(self, limit: int = 30) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """SELECT conversation_id,
                      MIN(created_at) AS started_at,
                      MAX(created_at) AS updated_at,
                      COUNT(*)        AS messages
                 FROM ai_message
                GROUP BY conversation_id
                ORDER BY updated_at DESC
                LIMIT ?""",
            (limit,),
        ).fetchall()
        out = []
        for r in rows:
            first = self.conn.execute(
                "SELECT content FROM ai_message WHERE conversation_id = ? AND role='user' ORDER BY id ASC LIMIT 1",
                (r["conversation_id"],),
            ).fetchone()
            title = (first["content"] if first else "")[:60]
            out.append({
                "conversation_id": r["conversation_id"],
                "title": title or "新对话",
                "messages": int(r["messages"]),
                "started_at": r["started_at"],
                "updated_at": r["updated_at"],
            })
        return out

    def ai_delete_conversation(self, conversation_id: str) -> int:
        cur = self.conn.execute("DELETE FROM ai_message WHERE conversation_id = ?", (conversation_id,))
        self.conn.commit()
        return cur.rowcount or 0

    def ai_log_usage(self, model: str, usage: dict[str, Any], elapsed: float,
                     conversation_id: str | None) -> None:
        self.conn.execute(
            """INSERT INTO ai_ledger
               (model, prompt_tokens, completion_tokens, total_tokens, elapsed, conversation_id, created_at)
               VALUES (?,?,?,?,?,?,?)""",
            (
                model,
                _int(usage.get("prompt_tokens")),
                _int(usage.get("completion_tokens")),
                _int(usage.get("total_tokens")),
                float(elapsed or 0),
                conversation_id or "",
                time.time(),
            ),
        )
        self.conn.commit()

    def ai_usage_summary(self) -> dict[str, Any]:
        row = self.conn.execute(
            """SELECT COUNT(*) c,
                      COALESCE(SUM(prompt_tokens),0) p,
                      COALESCE(SUM(completion_tokens),0) o,
                      COALESCE(SUM(total_tokens),0) t
                 FROM ai_ledger"""
        ).fetchone()
        today = self.conn.execute(
            """SELECT COUNT(*) c, COALESCE(SUM(total_tokens),0) t
                 FROM ai_ledger WHERE created_at >= ?""",
            (time.time() - 86400,),
        ).fetchone()
        by_model = self.conn.execute(
            """SELECT model, COUNT(*) c, COALESCE(SUM(total_tokens),0) t
                 FROM ai_ledger GROUP BY model ORDER BY t DESC LIMIT 8"""
        ).fetchall()
        return {
            "calls": int(row["c"]) if row else 0,
            "prompt_tokens": int(row["p"]) if row else 0,
            "completion_tokens": int(row["o"]) if row else 0,
            "total_tokens": int(row["t"]) if row else 0,
            "last_24h_calls": int(today["c"]) if today else 0,
            "last_24h_tokens": int(today["t"]) if today else 0,
            "models": [
                {"model": r["model"] or "unknown", "calls": int(r["c"]), "tokens": int(r["t"])}
                for r in by_model
            ],
        }

    def close(self) -> None:
        """关闭所有线程创建的连接。"""
        with self._conn_lock:
            for c in self._all_conns:
                try:
                    c.close()
                except sqlite3.Error:
                    pass
            self._all_conns.clear()
        self._local = threading.local()


def _int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0
