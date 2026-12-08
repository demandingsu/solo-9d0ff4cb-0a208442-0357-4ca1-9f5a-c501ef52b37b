#!/usr/bin/env python3
"""两个独立服务进程（不同端口）共用同一 SQLite 时的跨进程并发自测。

请求被显式分发到两个端口，确保它们由不同的操作系统进程处理，
threading 锁在这种场景下完全无效——正确性只能依赖 SQLite 的写事务。
用法：python3 scripts/two_process_flow.py [BASE1] [BASE2]
"""
from __future__ import annotations

import json
import multiprocessing as mp
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Dict, Optional, Tuple

BASE1 = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8001"
BASE2 = sys.argv[2] if len(sys.argv) > 2 else "http://127.0.0.1:8002"
CHECKS = 0
FAILS = 0

GEO = {"cell_size": 10, "center": [30, 30], "grid_cols": 6, "grid_rows": 6}
BASELINE_SCAN = {**GEO, "phase": "pre", "rotation": 0,
                 "points": [[15, 15], [45, 25]]}
COMPAT_90 = {**GEO, "phase": "post", "rotation": 90,
             "points": [[45, 15], [35, 45]]}
COMPAT_180 = {**GEO, "phase": "post", "rotation": 180,
              "points": [[45, 45], [15, 35]]}
CONFLICT_SCAN = {**GEO, "phase": "pre", "rotation": 0,
                 "points": [[25, 45], [55, 55]]}


def check(name: str, cond: bool, detail: str = "") -> None:
    global CHECKS, FAILS
    CHECKS += 1
    print(("  ✅ " if cond else "  ❌ ") + name + ("" if cond else " " + detail))
    if not cond:
        FAILS += 1


def request(base: str, method: str, path: str,
            body: Optional[Dict[str, Any]] = None) -> Tuple[int, Any]:
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def worker(base: str, case_id: str, body: dict, q: mp.Queue) -> None:
    q.put(request(base, "POST", f"/api/cases/{case_id}/scans", body))


def cross_pair(case_id: str, body_a: dict, body_b: dict):
    q: mp.Queue = mp.Queue()
    # 显式分到两个不同进程（端口）
    p1 = mp.Process(target=worker, args=(BASE1, case_id, body_a, q))
    p2 = mp.Process(target=worker, args=(BASE2, case_id, body_b, q))
    p1.start()
    p2.start()
    results = [q.get(), q.get()]
    p1.join(60)
    p2.join(60)
    return results


def wait_ready() -> None:
    for base in (BASE1, BASE2):
        for _ in range(60):
            try:
                status, body = request(base, "GET", "/health")
                if status == 200 and body["status"] == "ok":
                    break
            except Exception:
                pass
            time.sleep(1)
        else:
            raise RuntimeError(f"{base} not ready")


def main() -> int:
    wait_ready()
    print(f"== 跨两进程（{BASE1} / {BASE2}）共用同一 SQLite 的并发自测 ==")

    for cid in ("tp_a", "tp_b"):
        request(BASE1, "DELETE", f"/api/cases/{cid}")

    # A. 先经进程 1 建首扫；再让两个进程并发追加可共存的 90°/180° 扫图
    print("\n[A] 跨进程并发追加可共存扫图")
    status, _ = request(BASE1, "POST", "/api/cases/tp_a/scans", BASELINE_SCAN)
    check("进程1 建立首扫", status == 200, str(status))
    results = cross_pair("tp_a", COMPAT_90, COMPAT_180)
    check("两进程的追加都 200", sorted(s for s, _ in results) == [200, 200],
          str([(s, b.get("detail")) for s, b in results]))
    seqs = sorted(b["scan"]["seq"] for _, b in results)
    check("seq 跨进程唯一（2、3）", seqs == [2, 3], str(seqs))
    status, scans = request(BASE2, "GET", "/api/cases/tp_a/scans")
    check("进程2 能读到进程1 与本进程的全部 3 张图", len(scans) == 3, str(len(scans)))
    status, review = request(BASE1, "GET", "/api/cases/tp_a/review")
    check("跨进程合并后复核仍为 2 粒", status == 200 and review["minimum_particle_count"] == 2)

    # B. 两进程并发对新案发互斥首扫：一进一退，无 500
    print("\n[B] 跨进程并发互斥首扫")
    results = cross_pair("tp_b", BASELINE_SCAN, CONFLICT_SCAN)
    codes = sorted(s for s, _ in results)
    check("一进一退（200 + 409），无 500", codes == [200, 409], str(codes))
    err = next(b for s, b in results if s == 409)
    check("退回码 SCAN_CONTRADICTION 且带 preserved_review",
          err["detail"]["code"] == "SCAN_CONTRADICTION"
          and "preserved_review" in err["detail"])
    status, scans = request(BASE1, "GET", "/api/cases/tp_b/scans")
    check("仅保留先生效的 1 张", len(scans) == 1 and scans[0]["seq"] == 1)

    # C. 多轮跨进程并发，持续无崩溃/无 seq 撞车
    print("\n[C] 5 轮跨进程并发压力")
    ok = True
    for k in range(5):
        cid = f"tp_c_{k}"
        request(BASE1, "DELETE", f"/api/cases/{cid}")
        request(BASE1, "POST", f"/api/cases/{cid}/scans", BASELINE_SCAN)
        results = cross_pair(cid, COMPAT_90, COMPAT_180)
        if sorted(s for s, _ in results) != [200, 200]:
            ok = False
            print("   轮次", k, [(s, b.get("detail")) for s, b in results])
    check("5 轮跨进程并发全部 200", ok)

    print("\n" + "=" * 60)
    print(f"TWO-PROCESS RESULT: {CHECKS - FAILS}/{CHECKS} checks passed")
    if FAILS:
        print(f"{FAILS} CHECK(S) FAILED")
        return 1
    print("ALL TWO-PROCESS CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
