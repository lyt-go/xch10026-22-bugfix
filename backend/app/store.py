"""Durable module records.

一次业务写入只占用一个 SQLite 写事务。跨模块联动（例如停用设备时同时更新
`equipment_calib`、`in_situ_test` 和复查事项）会嵌套调用 ``edit``；嵌套调用复用
外层连接并用 SAVEPOINT 隔离，因此既不会在 ``BEGIN IMMEDIATE`` 上自锁，也能保证
整套联动要么全部落库、要么全部回滚。
"""

from contextlib import contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import sqlite3

from app.seed import SEED_ROWS


class _Frame(dict):
    """当前事务栈里的一层快照。"""

    @property
    def db(self):
        return self["db"]


class Store:
    def __init__(self):
        self.path = Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # isolation_level=None：由本类显式控制 BEGIN / COMMIT / SAVEPOINT。
        self.active: ContextVar[tuple[_Frame, ...] | None] = ContextVar(
            "workbench_transaction", default=None
        )
        self._savepoint_seq = 0
        with self.connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [
                    (name, json.dumps(rows, ensure_ascii=False))
                    for name, rows in SEED_ROWS.items()
                ],
            )

    def connect(self):
        # 写事务带 BEGIN IMMEDIATE，并发请求会排队；30 秒足够覆盖一次联动写入。
        return sqlite3.connect(self.path, timeout=30, isolation_level=None)

    # ------------------------------------------------------------------
    # 事务
    # ------------------------------------------------------------------

    @staticmethod
    def _ensure_module(db: sqlite3.Connection, module: str) -> None:
        db.execute(
            "INSERT OR IGNORE INTO modules(name, records) VALUES (?, ?)",
            (module, "[]"),
        )

    def _next_savepoint(self, depth: int) -> str:
        self._savepoint_seq += 1
        return f"wb_sp_{depth}_{self._savepoint_seq}"

    @contextmanager
    def edit(self, module: str):
        stack = self.active.get()

        if stack:
            db = stack[0].db

            # 同一模块再次进入编辑：直接复用最上层快照，避免同一事务里出现两份副本。
            for frame in reversed(stack):
                if frame["module"] == module:
                    token = self.active.set(
                        stack
                        + (
                            _Frame(
                                db=db,
                                module=module,
                                records=frame["records"],
                                savepoint=None,
                            ),
                        )
                    )
                    try:
                        yield
                    finally:
                        self.active.reset(token)
                    return

            savepoint = self._next_savepoint(len(stack))
            db.execute(f"SAVEPOINT {savepoint}")
            self._ensure_module(db, module)
            records = self.read(db, module)
            token = self.active.set(
                stack
                + (
                    _Frame(
                        db=db,
                        module=module,
                        records=records,
                        savepoint=savepoint,
                    ),
                )
            )
            try:
                yield
                db.execute(
                    "UPDATE modules SET records=? WHERE name=?",
                    (json.dumps(records, ensure_ascii=False), module),
                )
                db.execute(f"RELEASE SAVEPOINT {savepoint}")
            except BaseException:
                db.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
                db.execute(f"RELEASE SAVEPOINT {savepoint}")
                raise
            finally:
                self.active.reset(token)
            return

        db = self.connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            self._ensure_module(db, module)
            records = self.read(db, module)
            token = self.active.set(
                (_Frame(db=db, module=module, records=records, savepoint=None),)
            )
            try:
                yield
                db.execute(
                    "UPDATE modules SET records=? WHERE name=?",
                    (json.dumps(records, ensure_ascii=False), module),
                )
                db.commit()
            except BaseException:
                db.rollback()
                raise
            finally:
                self.active.reset(token)
        finally:
            db.close()

    # ------------------------------------------------------------------
    # 读取
    # ------------------------------------------------------------------

    @staticmethod
    def read(db: sqlite3.Connection, module: str) -> list[dict]:
        row = db.execute(
            "SELECT records FROM modules WHERE name=?", (module,)
        ).fetchone()
        return json.loads(row[0]) if row else []

    def module_names(self) -> list[str]:
        stack = self.active.get()
        if stack:
            db = stack[-1].db
            persisted = {row[0] for row in db.execute("SELECT name FROM modules")}
        else:
            with self.connect() as db:
                persisted = {row[0] for row in db.execute("SELECT name FROM modules")}
        return sorted(set(SEED_ROWS) | persisted)

    def rows(self, module: str) -> list[dict]:
        stack = self.active.get()
        if stack:
            for frame in reversed(stack):
                if frame["module"] == module:
                    return frame["records"]
            # 已提交到当前事务但尚未 COMMIT 的其他模块，可以直接从连接里读到。
            return self.read(stack[-1].db, module)
        with self.connect() as db:
            return self.read(db, module)

    def find(self, module: str, entry_id: int):
        return next((row for row in self.rows(module) if row["id"] == entry_id), None)

    def overview(self):
        with self.connect() as db:
            modules = []
            for key, encoded in db.execute(
                "SELECT name, records FROM modules ORDER BY name"
            ):
                rows = json.loads(encoded)
                modules.append(
                    dict(
                        name=key,
                        created=len(rows),
                        pending=sum(bool(r.get("pending")) for r in rows),
                        abnormal=sum(bool(r.get("abnormal")) for r in rows),
                    )
                )
        cards = [{"label": "业务模块", "value": len(modules)}]
        for field, label in [
            ("created", "记录总数"),
            ("pending", "待处理"),
            ("abnormal", "异常量"),
        ]:
            cards.append({"label": label, "value": sum(row[field] for row in modules)})
        return {"cards": cards, "modules": modules}


store = Store()
