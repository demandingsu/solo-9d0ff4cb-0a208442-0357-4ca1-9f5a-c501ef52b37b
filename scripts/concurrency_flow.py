#!/usr/bin/env python3
"""对运行中的服务做“多终端并发上报 + 中断后查询”HTTP 自测（仅标准库）。

覆盖：
A. 两个并发请求打到同一案件：
   - 可一起解释的两笔（首扫 + 擦后 90°）-> 都 200，seq 1/2；
   - 互斥的两笔（不同点集的两张首扫）-> 一进一退（409 带 preserved_review）。
B. 多轮并发下无 500、seq 不撞车。
C. 中断后查询：服务在整案提交中途失败时旧套保留（通过矛盾整案 409 验证
   “不写入、旧结论保留”这条对外可观察的原子语义），随后 GET 一致可读。

用法：python3 scripts/concurrency_flow.py [BASE_URL]
"""
from __future__ import annotations

import json
import multiprocessing as mp
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Dict, Optional, Tuple

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
CHECKS = 0
FAILS = 0

GEO = {"cell_size": 10, "center": [30, 30], "grid_cols": 6, "grid_rows": 6}
BASELINE_SCAN = {**GEO, "phase": "pre", "rotation": 0,
                 "points": [[15, 15], [45, 25]]}
COMPAT_POST_SCAN = {**GEO, "phase": "post", "rotation": 90,
                    "points": [[45, 15], [35, 45]]}
CONFLICT_SCAN = {**GEO, "phase": "pre", "rotation": 0,
                 "points": [[25, 45], [55, 55]]}


def check(name: str, cond: bool, detail: str = "") -> None:
    global CHECKS, FAILS
    CHECKS += 1
    if cond:
        print(f"  ✅ {name}")
    else:
        FAILS += 1
        print(f"  ❌ {name} {detail}")


def request(method: str, path: str, body: Optional[Dict[str, Any]] = None) -> Tuple[int, Any]:
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def post_worker(case_id: str, body: dict, q: mp.Queue) -> None:
    q.put(request("POST", f"/api/cases/{case_id}/scans", body))


def concurrent_pair(case_id: str, body_a: dict, body_b: dict):
    q: mp.Queue = mp.Queue()
    p1 = mp.Process(target=post_worker, args=(case_id, body_a, q))
    p2 = mp.Process(target=post_worker, args=(case_id, body_b, q))
    p1.start()
    p2.start()
    results = [q.get(), q.get()]
    p1.join(60)
    p2.join(60)
    return results


def wait_health() -> None:
    for _ in range(60):
        try:
            status, body = request("GET", "/health")
            if status == 200 and body.get("status") == "ok":
                return
        except Exception:
            pass
        time.sleep(1)
    raise RuntimeError("service not ready")


def main() -> int:
    wait_health()
    print(f"== 并发/中断 HTTP 自测目标: {BASE} ==")

    # 0. 清理
    request("DELETE", "/api/cases/http_a")
    request("DELETE", "/api/cases/http_b")

    # A1. 已建立首扫基线后，并发追加两张可共存的后续扫图 -> 都 200
    print("\n[A1] 并发追加两张可共存的后续扫图（首扫基线已建立）")
    status, _ = request("POST", "/api/cases/http_a/scans", BASELINE_SCAN)
    check("先建立擦前 0° 首扫", status == 200, str(status))
    # 第二张：擦后 180°，R180(1,1)=(4,4)、R180(4,2)=(1,3)，与 90° 图互不冲突
    compat_180 = {**GEO, "phase": "post", "rotation": 180,
                  "points": [[45, 45], [15, 35]]}
    results = concurrent_pair("http_a", COMPAT_POST_SCAN, compat_180)
    statuses = sorted(s for s, _ in results)
    check("两笔都返回 200", statuses == [200, 200], str([(s, b.get("detail", b.get("scan", {}))) for s, b in results]))
    seqs = sorted(b["scan"]["seq"] for _, b in results)
    check("seq 分配为 2、3（不撞车）", seqs == [2, 3], str(seqs))
    _, scans = request("GET", "/api/cases/http_a/scans")
    check("库内恰有 3 张扫图", len(scans) == 3, str(len(scans)))
    status, review = request("GET", "/api/cases/http_a/review")
    check("复核可整体解释（2 粒）", status == 200 and review["minimum_particle_count"] == 2,
          str(review.get("minimum_particle_count")))

    # A2. 互斥的并发两笔 -> 先生效者保留，后笔 409
    print("\n[A2] 并发：两张不同点集的首扫（无法同时解释）")
    results = concurrent_pair("http_b", BASELINE_SCAN, CONFLICT_SCAN)
    codes = sorted(s for s, _ in results)
    check("一进一退（200 + 409）", codes == [200, 409], str(codes))
    err = next(b for s, b in results if s == 409)
    check("409 错误码 SCAN_CONTRADICTION",
          err["detail"]["code"] == "SCAN_CONTRADICTION", str(err["detail"]))
    check("409 带回 preserved_review",
          err["detail"].get("preserved_review") is not None)
    _, scans = request("GET", "/api/cases/http_b/scans")
    check("库内仅保留先生效的 1 张", len(scans) == 1 and scans[0]["seq"] == 1, str(scans))
    status, review = request("GET", "/api/cases/http_b/review")
    check("退回后查询仍得到先生效结论", status == 200 and review["minimum_particle_count"] == 2)

    # B. 多轮并发无 500（每案先建首扫，再并发追加两张后续图）
    print("\n[B] 连续 6 轮并发可共存上报")
    ok = True
    compat_180 = {**GEO, "phase": "post", "rotation": 180,
                  "points": [[45, 45], [15, 35]]}
    for k in range(6):
        cid = f"http_pair_{k}"
        request("DELETE", f"/api/cases/{cid}")
        status, _ = request("POST", f"/api/cases/{cid}/scans", BASELINE_SCAN)
        if status != 200:
            ok = False
            continue
        results = concurrent_pair(cid, COMPAT_POST_SCAN, compat_180)
        if sorted(s for s, _ in results) != [200, 200]:
            ok = False
            print("    轮次", k, "异常:", [(s, b.get("detail")) for s, b in results])
    check("6 轮并发全部 200、无 500", ok)

    # C. 中断后查询：矛盾整案提交不覆盖旧案（原子语义的对外表现）
    print("\n[C] 矛盾整案退回后的查询一致性")
    sys.path.insert(0, "/workspace")
    from app.example import DEMO_REQUEST, demo_request_with_conflict  # noqa: E402
    request("DELETE", "/api/cases/http_atom")
    status, rev = request("POST", "/api/review", DEMO_REQUEST)
    check("整案提交成功（5 张扫图）", status == 200 and len(rev["scan_summaries"]) == 5, str(status))
    status, err = request("POST", "/api/review", demo_request_with_conflict())
    check("矛盾整案 409", status == 409 and err["detail"]["code"] == "SCAN_CONTRADICTION")
    status, rev = request("GET", "/api/review")
    check("旧结论完整保留（仍 10 粒、5 张图）",
          status == 200 and rev["minimum_particle_count"] == 10
          and len(rev["scan_summaries"]) == 5)
    _, scans = request("GET", "/api/scans")
    check("旧扫图数量不变", len(scans) == 5, str(len(scans)))
    status, snap = request("GET", "/api/cases/default/snapshots")
    check("快照历史可一致读取", status == 200 and len(snap["snapshots"]) >= 1)

    print("\n" + "=" * 60)
    print(f"CONCURRENCY E2E RESULT: {CHECKS - FAILS}/{CHECKS} checks passed")
    if FAILS:
        print(f"{FAILS} CHECK(S) FAILED")
        return 1
    print("ALL CONCURRENCY CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
