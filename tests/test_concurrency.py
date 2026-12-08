"""并发与事务回归测试：多进程共用 SQLite、原子写入、快照一致读。

覆盖题目要求的三类保证：
1. 同机多个服务进程共用 SQLite 时，每笔提交都按**生效时**的案件资料复核：
   可一起解释的两笔都入库；无法同时解释时保留先生效者、后笔按原规则 409。
2. 一次写入涉及的几何/扫图/擦拭/结论快照在**同一事务**生效；写到一半出错
   整体回滚，旧一整套资料保留。
3. 一次查询在同一份已生效快照内完成全部读取。
"""

from __future__ import annotations

import copy
import multiprocessing as mp
import os
import sqlite3
import sys
import traceback
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import db, service  # noqa: E402
from app.errors import ApiError  # noqa: E402
from app.example import DEMO_REQUEST  # noqa: E402

GEO = {"cell_size": 10, "center": [30, 30], "grid_cols": 6, "grid_rows": 6}
# (1,1)->R90->(4,1)、(4,2)->R90->(3,4)，两颗底片灰即可同时解释
BASELINE_SCAN = {**GEO, "phase": "pre", "rotation": 0,
                 "points": [[15, 15], [45, 25]]}
COMPAT_POST_SCAN = {**GEO, "phase": "post", "rotation": 90,
                    "points": [[45, 15], [35, 45]]}
CONFLICT_SCAN = {**GEO, "phase": "pre", "rotation": 0,
                 "points": [[25, 45], [55, 55]]}


def _worker(db_path: str, case_id: str, body: dict, q: mp.Queue) -> None:
    os.environ["DARKROOM_DB"] = db_path
    try:
        out = service.add_scan(case_id, service.ScanIngest(**body))
        q.put(("ok", out["scan"]["seq"]))
    except ApiError as exc:
        q.put(("api_error", exc.status_code, exc.code))
    except Exception:  # noqa: BLE001
        q.put(("crash", traceback.format_exc()))


def _raw_rows(db_path: str, case_id: str):
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute(
            "SELECT seq, phase, rotation FROM scans WHERE case_id=? ORDER BY seq",
            (case_id,),
        ).fetchall()
    finally:
        conn.close()


@pytest.fixture()
def db_file(tmp_path, monkeypatch):
    path = tmp_path / "concurrency.db"
    monkeypatch.setenv("DARKROOM_DB", str(path))
    db.init_db()
    return str(path)


def test_two_processes_compatible_scans_both_commit(db_file):
    """两笔可同时解释的并发上报：都 200、seq 为 1/2、无崩溃。"""
    q: mp.Queue = mp.Queue()
    p1 = mp.Process(target=_worker, args=(db_file, "case_a", BASELINE_SCAN, q))
    p2 = mp.Process(target=_worker, args=(db_file, "case_a", COMPAT_POST_SCAN, q))
    p1.start()
    p2.start()
    results = [q.get(), q.get()]
    p1.join(60)
    p2.join(60)

    assert [r[0] for r in results].count("ok") == 2, results
    assert sorted(r[1] for r in results) == [1, 2]
    assert [r[0] for r in _raw_rows(db_file, "case_a")] == [1, 2]


def test_two_processes_contradictory_keeps_first_only(db_file):
    """互斥两笔：先生效者保留，后生效者 409 退回，库内仅一笔且无崩溃。"""
    q: mp.Queue = mp.Queue()
    p1 = mp.Process(target=_worker, args=(db_file, "case_b", BASELINE_SCAN, q))
    p2 = mp.Process(target=_worker, args=(db_file, "case_b", CONFLICT_SCAN, q))
    p1.start()
    p2.start()
    results = [q.get(), q.get()]
    p1.join(60)
    p2.join(60)

    assert not any(r[0] == "crash" for r in results), results
    statuses = sorted(r[0] for r in results)
    assert statuses == ["api_error", "ok"]
    conflict = next(r for r in results if r[0] == "api_error")
    assert conflict[1] == 409 and conflict[2] == "SCAN_CONTRADICTION"

    rows = _raw_rows(db_file, "case_b")
    assert len(rows) == 1 and rows[0][0] == 1
    # 退回后案件仍可正常复核
    review = service.get_review("case_b")
    assert review["minimum_particle_count"] == 2


def test_repeated_concurrent_pairs_never_collide(db_file):
    """连续多组并发上报，seq 始终唯一且无 500（压测跨进程互斥）。"""
    for k in range(6):
        q: mp.Queue = mp.Queue()
        cid = f"pair_{k}"
        p1 = mp.Process(target=_worker, args=(db_file, cid, BASELINE_SCAN, q))
        p2 = mp.Process(target=_worker, args=(db_file, cid, COMPAT_POST_SCAN, q))
        p1.start()
        p2.start()
        results = [q.get(), q.get()]
        p1.join(60)
        p2.join(60)
        assert all(r[0] == "ok" for r in results), (k, results)
        assert [r[0] for r in _raw_rows(db_file, cid)] == [1, 2]


def test_batch_submit_is_atomic_on_mid_write_failure(db_file, monkeypatch):
    """整案提交中途抛错：几何/扫图/擦拭/快照整体回滚，旧套完整可读。"""
    req = service.AnalyzeRequest(**copy.deepcopy(DEMO_REQUEST))
    service.submit_batch(req, case_id="atom")

    before_conn = sqlite3.connect(db_file)
    before = {
        "scans": before_conn.execute("SELECT count(*) FROM scans").fetchone()[0],
        "wipes": before_conn.execute("SELECT count(*) FROM wipes").fetchone()[0],
        "snaps": before_conn.execute("SELECT count(*) FROM review_snapshots").fetchone()[0],
    }
    before_conn.close()
    assert before == {"scans": 5, "wipes": 1, "snaps": 1}

    orig_insert = db.insert_scan
    calls = {"n": 0}

    def flaky_insert(conn, case_id, **kwargs):
        calls["n"] += 1
        row = orig_insert(conn, case_id, **kwargs)
        if calls["n"] == 3:
            raise RuntimeError("SIMULATED POWER LOSS AFTER 3RD SCAN")
        return row

    monkeypatch.setattr(db, "insert_scan", flaky_insert)
    with pytest.raises(RuntimeError):
        service.submit_batch(
            service.AnalyzeRequest(**copy.deepcopy(DEMO_REQUEST)), "atom")

    after_conn = sqlite3.connect(db_file)
    after = {
        "scans": after_conn.execute("SELECT count(*) FROM scans").fetchone()[0],
        "wipes": after_conn.execute("SELECT count(*) FROM wipes").fetchone()[0],
        "snaps": after_conn.execute("SELECT count(*) FROM review_snapshots").fetchone()[0],
    }
    after_conn.close()
    assert after == before  # 没有半写残留

    review = service.get_review("atom")
    assert review["minimum_particle_count"] == 10
    assert len(review["scan_summaries"]) == 5
    assert review["snapshot_id"] == 1


def test_incremental_scan_and_snapshot_commit_together(db_file):
    """追加扫图与结论快照同事务：失败时两者都不落库。"""
    service.add_scan("inc", service.ScanIngest(**BASELINE_SCAN))

    orig_add_snapshot = db.add_snapshot

    def failing_snapshot(conn, case_id, payload):
        raise RuntimeError("SIMULATED SNAPSHOT WRITE FAILURE")

    import app.service as svc
    monkeypatch_target = svc.db.add_snapshot
    svc.db.add_snapshot = failing_snapshot
    try:
        with pytest.raises(RuntimeError):
            service.add_scan("inc", service.ScanIngest(**COMPAT_POST_SCAN))
    finally:
        svc.db.add_snapshot = orig_add_snapshot

    rows = _raw_rows(db_file, "inc")
    assert [r[0] for r in rows] == [1]  # 第二张扫图随快照一起回滚
    review = service.get_review("inc")
    assert len(review["scan_summaries"]) == 1


def test_read_transaction_uses_single_snapshot(db_file):
    """一次查询的全部读取落在同一快照：读事务进行中外部提交不影响其视图。"""
    service.add_scan("snap", service.ScanIngest(**BASELINE_SCAN))

    with db.read_tx() as conn:
        # 第一条 SELECT 建立本事务的读快照
        assert len(db.list_scans(conn, "snap")) == 1
        # 读事务已建立快照；另起连接提交一笔新写入
        other = db.connect()
        try:
            other.execute("BEGIN IMMEDIATE")
            other.execute(
                "INSERT INTO scans(case_id, seq, phase, rotation, label, client_id, "
                "points_json, cells_json, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                ("snap", 2, "post", 90, None, None, "[]", "[]", db.now_iso()),
            )
            other.commit()
        finally:
            other.close()
        # 同一读事务内仍只看到快照建立时的 1 张
        seen = db.list_scans(conn, "snap")
        assert len(seen) == 1

    # 事务结束后新查询能看到新数据
    assert len(service.list_case_scans("snap")) == 2


def _hard_kill_child(db_path: str) -> None:
    os.environ["DARKROOM_DB"] = db_path
    from app import db as _db
    from app import service as _service

    _db.init_db()
    _service.submit_batch(
        _service.AnalyzeRequest(**copy.deepcopy(DEMO_REQUEST)), "killcase")

    def kill_in_snapshot(conn, case_id, payload):  # 模拟写到一半断电
        os._exit(2)

    _db.add_snapshot = kill_in_snapshot
    _service.submit_batch(
        _service.AnalyzeRequest(**copy.deepcopy(DEMO_REQUEST)), "killcase")


def test_process_killed_mid_transaction_keeps_old_snapshot(db_file):
    """进程在多表写入中途被强杀：未提交事务整体回滚，旧套完整、库不损坏。"""
    p = mp.Process(target=_hard_kill_child, args=(db_file,))
    p.start()
    p.join(60)
    assert p.exitcode == 2

    conn = sqlite3.connect(db_file)
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        counts = {
            "cases": conn.execute(
                "SELECT count(*) FROM cases WHERE case_id='killcase'").fetchone()[0],
            "scans": conn.execute(
                "SELECT count(*) FROM scans WHERE case_id='killcase'").fetchone()[0],
            "wipes": conn.execute(
                "SELECT count(*) FROM wipes WHERE case_id='killcase'").fetchone()[0],
            "snaps": conn.execute(
                "SELECT count(*) FROM review_snapshots WHERE case_id='killcase'").fetchone()[0],
        }
    finally:
        conn.close()
    assert counts == {"cases": 1, "scans": 5, "wipes": 1, "snaps": 1}

    # 重启视角：新连接复核旧案，结论仍是旧套
    review = service.get_review("killcase")
    assert review["minimum_particle_count"] == 10
    assert len(review["scan_summaries"]) == 5
    assert review["snapshot_id"] == 1
