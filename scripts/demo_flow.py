#!/usr/bin/env python3
"""对运行中的服务做端到端关键流程自测（仅用标准库）。

前置：服务已通过 Docker Compose 或 uvicorn 启动，例如
    docker compose up --build
    # 或本地：DARKROOM_DB=/tmp/darkroom.db \
    #   HOME=/tmp/pyhome python3 -m uvicorn app.main:app --port 8000
运行：
    python scripts/demo_flow.py [BASE_URL]
退出码 0 = 全部关键流程符合预期。
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.example import (  # noqa: E402
    CONFLICT_SCAN,
    DEMO_REQUEST,
    EXPECTED_RESULT,
    demo_request_with_conflict,
)

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
CHECKS = 0
FAILS = 0


def request(method: str, path: str, body: Optional[Dict[str, Any]] = None,
            expect_status: Optional[int] = None) -> tuple[int, Any]:
    url = BASE + path
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
            status = resp.status
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8")
        status = e.code
    try:
        parsed = json.loads(raw) if raw else None
    except json.JSONDecodeError:
        parsed = raw
    if expect_status is not None and status != expect_status:
        raise AssertionError(f"{method} {path} 期望 {expect_status}，实际 {status}: {raw[:500]}")
    return status, parsed


def check(name: str, cond: bool, detail: str = "") -> None:
    global CHECKS, FAILS
    CHECKS += 1
    if cond:
        print(f"  ✅ {name}")
    else:
        FAILS += 1
        print(f"  ❌ {name} {detail}")


def wait_health() -> None:
    for i in range(60):
        try:
            status, body = request("GET", "/health")
            if status == 200 and body.get("status") == "ok":
                print(f"服务就绪: {body}")
                return
        except Exception:
            pass
        time.sleep(1)
    raise RuntimeError(f"服务 {BASE} 在 60s 内未就绪")


def main() -> int:
    print(f"== 端到端自测目标: {BASE} ==")
    wait_health()

    # 0. /docs 可访问
    with urllib.request.urlopen(BASE + "/docs", timeout=10) as r:
        docs_html = r.read().decode("utf-8", errors="replace")
    check("GET /docs 返回 Swagger 页面", r.status == 200 and "swagger" in docs_html.lower())

    # 1. 无状态分析
    print("\n[1] POST /api/analyze 内置演示场景")
    status, rev = request("POST", "/api/analyze", DEMO_REQUEST, expect_status=200)
    check("最少粒数=10", rev["minimum_particle_count"] == 10, str(rev["minimum_particle_count"]))
    check("确定有灰=A/B/C", rev["certain_film_cells"] == EXPECTED_RESULT["certain_film_cells"],
          str(rev["certain_film_cells"]))
    check("仍可能有灰=Q 四格", rev["possible_film_cells"] == EXPECTED_RESULT["possible_film_cells"],
          str(rev["possible_film_cells"]))
    check("clean=X/Z/Y", rev["clean_film_cells"] == EXPECTED_RESULT["clean_film_cells"])
    print("    确定格:", rev["certain_film_cells"], " 可能格:", rev["possible_film_cells"])

    # 2. 矛盾场景（无状态）
    print("\n[2] 矛盾整案 -> 409")
    status, err = request("POST", "/api/analyze", demo_request_with_conflict())
    check("返回 409", status == 409, str(status))
    detail = err["detail"]
    check("错误码 SCAN_CONTRADICTION", detail["code"] == "SCAN_CONTRADICTION", str(detail.get("code")))
    check("冲突定位 (0,0) 第6图",
          detail["conflicts"][0]["cell"] == [0, 0]
          and detail["conflicts"][0]["scan_index"] == 6,
          str(detail.get("conflicts")))

    # 3. 状态化案件 e2e：几何 -> 擦拭 -> 5 张图（S4 为迟到擦前）
    cid = "e2e"
    print(f"\n[3] 状态化案件 {cid}：几何/擦拭/增量扫图")
    request("DELETE", f"/api/cases/{cid}")  # 幂等清理
    status, cfg = request("PUT", f"/api/cases/{cid}", {
        "cell_size": 10, "center": [30, 30], "grid_cols": 6, "grid_rows": 6,
    }, expect_status=200)
    check("PUT 案件几何", cfg["cell_size"] == 10)

    status, w = request("POST", f"/api/cases/{cid}/wipe", {
        "cells": [[0, 5], [0, 4], [0, 3]], "note": "E2E 擦拭",
    }, expect_status=200)
    check("POST 擦拭记录", w["wipe"]["cells"] == [[0, 3], [0, 4], [0, 5]], str(w))

    for i, s in enumerate(DEMO_REQUEST["scans"], start=1):
        status, resp = request("POST", f"/api/cases/{cid}/scans", s)
        check(f"追加扫图 S{i} ({s['phase']}/{s['rotation']}°) 接受",
              status == 200 and resp["scan"]["seq"] == i,
              f"status={status} body={str(resp)[:300]}")

    status, scans = request("GET", f"/api/cases/{cid}/scans", expect_status=200)
    check("库中扫图 5 张", len(scans) == 5, str(len(scans)))

    status, rev = request("GET", f"/api/cases/{cid}/review", expect_status=200)
    check("增量流程结论=期望",
          rev["certain_film_cells"] == EXPECTED_RESULT["certain_film_cells"]
          and rev["possible_film_cells"] == EXPECTED_RESULT["possible_film_cells"],
          f"{rev.get('certain_film_cells')} / {rev.get('possible_film_cells')}")

    # 4. 矛盾扫图退回，原结论/擦拭保留
    print("\n[4] 矛盾扫图退回与保留")
    status, err = request("POST", f"/api/cases/{cid}/scans", CONFLICT_SCAN)
    check("矛盾扫图 409", status == 409, str(status))
    preserved = err["detail"].get("preserved_review")
    check("响应携带原结论快照",
          preserved is not None and preserved["certain_film_cells"] == EXPECTED_RESULT["certain_film_cells"],
          str(err["detail"].get("preserved_review") is not None))
    status, rev2 = request("GET", f"/api/cases/{cid}/review", expect_status=200)
    check("GET review 原结论不变",
          rev2["minimum_particle_count"] == 10
          and rev2["possible_film_cells"] == EXPECTED_RESULT["possible_film_cells"])
    status, scans = request("GET", f"/api/cases/{cid}/scans", expect_status=200)
    check("矛盾图未入库（仍 5 张）", len(scans) == 5)
    status, wipe = request("GET", f"/api/cases/{cid}/wipe", expect_status=200)
    check("擦拭记录保留", wipe["cells"] == [[0, 3], [0, 4], [0, 5]])

    # 5. default 整案提交 + 矛盾整案不覆盖
    print("\n[5] default 案件整案提交 /api/review")
    status, rev = request("POST", "/api/review", DEMO_REQUEST, expect_status=200)
    check("整案提交结论正确", rev["case_id"] == "default"
          and rev["minimum_particle_count"] == 10)
    status, rev = request("GET", "/api/review", expect_status=200)
    check("GET /api/review 读回一致", rev["certain_film_cells"] == EXPECTED_RESULT["certain_film_cells"])
    status, err = request("POST", "/api/review", demo_request_with_conflict())
    check("矛盾整案 409 且带保留结论",
          status == 409 and err["detail"]["preserved_review"]["minimum_particle_count"] == 10)
    status, rev = request("GET", "/api/review", expect_status=200)
    check("default 原结论未被矛盾整案覆盖", rev["minimum_particle_count"] == 10)
    status, scans = request("GET", "/api/scans", expect_status=200)
    check("default 仍为 5 张扫图", len(scans) == 5)

    # 6. 一键演示案件
    print("\n[6] POST /api/demo/seed")
    status, rev = request("POST", "/api/demo/seed", expect_status=200)
    check("demo 案件播种成功", rev["case_id"] == "demo"
          and rev["possible_film_cells"] == EXPECTED_RESULT["possible_film_cells"])

    print("\n" + "=" * 64)
    print(f"E2E RESULT: {CHECKS - FAILS}/{CHECKS} checks passed")
    if FAILS:
        print(f"{FAILS} CHECK(S) FAILED")
        return 1
    print("ALL END-TO-END CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
