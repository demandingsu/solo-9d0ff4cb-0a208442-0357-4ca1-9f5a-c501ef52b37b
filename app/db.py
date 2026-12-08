"""SQLite 持久层：案件几何、扫图、一次玻璃擦拭、复核结论快照。

每个复核案件（case_id，默认 ``default``）拥有：
* 一条 cases 几何配置；
* 零或多张 scans（按 seq 排序，seq 即接收顺序，首图必须是擦前 0° 首扫）；
* 至多一条 wipes（一次玻璃擦拭，主键 case_id）；
* 若干 review_snapshots（每次成功复核的结论留档，矛盾退回时旧结论原样保留）。

事务约定（本修复的关键）
------------------------
同机可能有**多个服务进程**共用同一个 SQLite 文件，进程内的线程锁无法跨进程
互斥。因此并发正确性以 SQLite 自身的事务锁为准：

* 连接使用 ``isolation_level=None``（autocommit 模式），事务边界全部显式管理；
* 写事务一律 ``BEGIN IMMEDIATE``：进入事务即拿到 RESERVED 锁，保证
  “读当前案件资料 → 按生效资料复核 → 写库”整段对其他进程互斥，后生效的
  提交一定在锁内重新读取先生效者的资料再复核；
* 一次写入涉及的 cases/scans/wipes/review_snapshots 在**同一个事务**内提交，
  任何一步出错或进程中断都整体回滚，只保留原来那一整套资料；
* 读事务用 ``BEGIN``（deferred）开启快照读：同一次查询内的全部 SELECT 都
  落在同一份已生效快照上，不会读到并发写入的中间状态。
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

# 进程内串行化（同一进程多线程时减少锁竞争与无谓重试）；
# 跨进程互斥由 SQLite 的 BEGIN IMMEDIATE 写锁保证。
DB_LOCK = threading.RLock()

_DEFAULT_DB = Path(__file__).resolve().parent.parent / "data" / "darkroom.db"


def db_path() -> Path:
    return Path(os.environ.get("DARKROOM_DB", str(_DEFAULT_DB)))


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect() -> sqlite3.Connection:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # isolation_level=None：关闭模块隐式事务，BEGIN/COMMIT 全部显式控制，
    # 避免“首个 DML 自动开事务 + 仓储函数各自 commit”造成的半写问题。
    conn = sqlite3.connect(str(path), timeout=30, check_same_thread=False,
                           isolation_level=None)
    conn.row_factory = sqlite3.Row
    # WAL 允许读写并发；busy_timeout 让锁等待而不是立刻报错。
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA synchronous=FULL")
    return conn


SCHEMA = """
CREATE TABLE IF NOT EXISTS cases (
    case_id      TEXT PRIMARY KEY,
    cell_size    REAL NOT NULL CHECK (cell_size > 0),
    point_unit   TEXT NOT NULL DEFAULT 'units',
    y_axis       TEXT NOT NULL DEFAULT 'down',
    center_json  TEXT,
    grid_cols    INTEGER,
    grid_rows    INTEGER,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS wipes (
    case_id     TEXT PRIMARY KEY REFERENCES cases(case_id) ON DELETE CASCADE,
    cells_json  TEXT NOT NULL,
    raw_json    TEXT,
    note        TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS scans (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id     TEXT NOT NULL REFERENCES cases(case_id) ON DELETE CASCADE,
    seq         INTEGER NOT NULL,
    phase       TEXT NOT NULL CHECK (phase IN ('pre','post')),
    rotation    INTEGER NOT NULL CHECK (rotation IN (0,90,180,270)),
    label       TEXT,
    client_id   TEXT,
    points_json TEXT NOT NULL,
    cells_json  TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    UNIQUE(case_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_scans_case_seq ON scans(case_id, seq);
CREATE TABLE IF NOT EXISTS review_snapshots (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id     TEXT NOT NULL REFERENCES cases(case_id) ON DELETE CASCADE,
    created_at  TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_snapshots_case ON review_snapshots(case_id, id);
"""


def init_db() -> None:
    with DB_LOCK:
        conn = connect()
        try:
            # DDL 在 autocommit 下逐条立即生效；IF NOT EXISTS 保证幂等。
            conn.executescript(SCHEMA)
        finally:
            conn.close()


@contextmanager
def write_tx() -> Iterator[sqlite3.Connection]:
    """显式写事务：BEGIN IMMEDIATE 拿跨进程写锁，出错整体回滚。

    一次写入涉及的几何/扫图/擦拭/结论快照必须在同一个事务里提交。
    """
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


@contextmanager
def read_tx() -> Iterator[sqlite3.Connection]:
    """显式只读事务：deferred BEGIN 建立快照，整次查询读同一份已生效资料。

    出错直接回滚（释放快照），只读回滚不改变任何数据。
    """
    conn = connect()
    try:
        conn.execute("BEGIN")
        yield conn
        conn.rollback()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


# ---------------------------------------------------------------- cases

def upsert_case(
    conn: sqlite3.Connection,
    case_id: str,
    *,
    cell_size: float,
    point_unit: str,
    y_axis: str,
    center: Optional[List[float]],
    grid_cols: Optional[int],
    grid_rows: Optional[int],
) -> sqlite3.Row:
    ts = now_iso()
    row = conn.execute("SELECT * FROM cases WHERE case_id=?", (case_id,)).fetchone()
    center_json = json.dumps(center) if center is not None else None
    if row is None:
        conn.execute(
            """INSERT INTO cases(case_id, cell_size, point_unit, y_axis, center_json,
                                 grid_cols, grid_rows, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (case_id, cell_size, point_unit, y_axis, center_json,
             grid_cols, grid_rows, ts, ts),
        )
    else:
        conn.execute(
            """UPDATE cases SET cell_size=?, point_unit=?, y_axis=?, center_json=?,
                                grid_cols=?, grid_rows=?, updated_at=?
               WHERE case_id=?""",
            (cell_size, point_unit, y_axis, center_json,
             grid_cols, grid_rows, ts, case_id),
        )
    return conn.execute("SELECT * FROM cases WHERE case_id=?", (case_id,)).fetchone()


def get_case(conn: sqlite3.Connection, case_id: str) -> Optional[sqlite3.Row]:
    return conn.execute("SELECT * FROM cases WHERE case_id=?", (case_id,)).fetchone()


def case_config_dict(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "case_id": row["case_id"],
        "cell_size": float(row["cell_size"]),
        "point_unit": row["point_unit"],
        "y_axis": row["y_axis"],
        "center": json.loads(row["center_json"]) if row["center_json"] else None,
        "grid_cols": row["grid_cols"],
        "grid_rows": row["grid_rows"],
    }


# ---------------------------------------------------------------- wipes

def upsert_wipe(
    conn: sqlite3.Connection,
    case_id: str,
    cells: List[List[int]],
    raw: Dict[str, Any],
    note: Optional[str],
) -> sqlite3.Row:
    ts = now_iso()
    existing = conn.execute("SELECT created_at FROM wipes WHERE case_id=?", (case_id,)).fetchone()
    created_at = existing["created_at"] if existing else ts
    conn.execute(
        """INSERT INTO wipes(case_id, cells_json, raw_json, note, created_at, updated_at)
           VALUES (?,?,?,?,?,?)
           ON CONFLICT(case_id) DO UPDATE SET
             cells_json=excluded.cells_json, raw_json=excluded.raw_json,
             note=excluded.note, updated_at=excluded.updated_at""",
        (case_id, json.dumps(cells), json.dumps(raw, ensure_ascii=False),
         note, created_at, ts),
    )
    return conn.execute("SELECT * FROM wipes WHERE case_id=?", (case_id,)).fetchone()


def get_wipe(conn: sqlite3.Connection, case_id: str) -> Optional[sqlite3.Row]:
    return conn.execute("SELECT * FROM wipes WHERE case_id=?", (case_id,)).fetchone()


# ---------------------------------------------------------------- scans

def next_seq(conn: sqlite3.Connection, case_id: str) -> int:
    row = conn.execute(
        "SELECT COALESCE(MAX(seq), 0) AS m FROM scans WHERE case_id=?", (case_id,)
    ).fetchone()
    return int(row["m"]) + 1


def insert_scan(
    conn: sqlite3.Connection,
    case_id: str,
    *,
    seq: Optional[int] = None,
    phase: str,
    rotation: int,
    points: List[List[float]],
    cells: List[List[int]],
    label: Optional[str],
    client_id: Optional[str],
) -> sqlite3.Row:
    if seq is None:
        seq = next_seq(conn, case_id)
    ts = now_iso()
    cur = conn.execute(
        """INSERT INTO scans(case_id, seq, phase, rotation, label, client_id,
                             points_json, cells_json, created_at)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        (case_id, seq, phase, int(rotation), label, client_id,
         json.dumps(points), json.dumps(cells), ts),
    )
    return conn.execute("SELECT * FROM scans WHERE id=?", (cur.lastrowid,)).fetchone()


def clear_scans(conn: sqlite3.Connection, case_id: str) -> None:
    conn.execute("DELETE FROM scans WHERE case_id=?", (case_id,))


def list_scans(conn: sqlite3.Connection, case_id: str) -> List[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM scans WHERE case_id=? ORDER BY seq ASC, id ASC", (case_id,)
    ).fetchall()


def scan_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "case_id": row["case_id"],
        "seq": row["seq"],
        "phase": row["phase"],
        "rotation": row["rotation"],
        "label": row["label"],
        "id_client": row["client_id"],
        "points": json.loads(row["points_json"]),
        "cells": json.loads(row["cells_json"]),
        "created_at": row["created_at"],
    }


# ---------------------------------------------------------------- snapshots

def add_snapshot(conn: sqlite3.Connection, case_id: str, payload: Dict[str, Any]) -> int:
    cur = conn.execute(
        "INSERT INTO review_snapshots(case_id, created_at, payload_json) VALUES (?,?,?)",
        (case_id, now_iso(), json.dumps(payload, ensure_ascii=False)),
    )
    return int(cur.lastrowid)


def latest_snapshot(conn: sqlite3.Connection, case_id: str) -> Optional[Dict[str, Any]]:
    row = conn.execute(
        "SELECT id, created_at, payload_json FROM review_snapshots "
        "WHERE case_id=? ORDER BY id DESC LIMIT 1",
        (case_id,),
    ).fetchone()
    if row is None:
        return None
    return {"id": row["id"], "created_at": row["created_at"],
            "review": json.loads(row["payload_json"])}


def list_snapshots(conn: sqlite3.Connection, case_id: str) -> List[Dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, created_at, payload_json FROM review_snapshots "
        "WHERE case_id=? ORDER BY id DESC LIMIT 50",
        (case_id,),
    ).fetchall()
    return [{"id": r["id"], "created_at": r["created_at"],
             "review": json.loads(r["payload_json"])} for r in rows]


def delete_case(conn: sqlite3.Connection, case_id: str) -> bool:
    cur = conn.execute("DELETE FROM cases WHERE case_id=?", (case_id,))
    return cur.rowcount > 0


def list_case_ids(conn: sqlite3.Connection) -> List[str]:
    return [r["case_id"] for r in conn.execute("SELECT case_id FROM cases ORDER BY created_at")]
