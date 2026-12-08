"""FastAPI 层端到端测试（使用 TestClient + 临时 SQLite）。"""

from __future__ import annotations

import copy
import os

import pytest
from fastapi.testclient import TestClient

from app.example import DEMO_REQUEST, EXPECTED_RESULT, CONFLICT_SCAN
from app.main import app


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_file = tmp_path / "api_test.db"
    monkeypatch.setenv("DARKROOM_DB", str(db_file))
    # 确保应用内模块读到新路径（db.db_path 每次调用实时读环境变量）
    with TestClient(app) as c:
        yield c


def demo_body(**overrides):
    body = copy.deepcopy(DEMO_REQUEST)
    body.update(overrides)
    return body


def test_health_docs_and_openapi(client):
    r = client.get("/health")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "ok"
    assert r.json()["db_path"].endswith("api_test.db")

    r = client.get("/docs")
    assert r.status_code == 200 and "swagger" in r.text.lower()

    r = client.get("/openapi.json")
    assert r.status_code == 200
    paths = r.json()["paths"]
    for p in ["/api/analyze", "/api/review", "/api/cases/{case_id}/scans",
              "/api/cases/{case_id}/wipe", "/api/cases/{case_id}/review",
              "/api/demo/seed"]:
        assert p in paths, p


def test_analyze_demo_expected(client):
    r = client.post("/api/analyze", json=demo_body())
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["feasible"] is True
    assert data["minimum_particle_count"] == EXPECTED_RESULT["minimum_particle_count"] == 10
    assert data["certain_film_cells"] == EXPECTED_RESULT["certain_film_cells"]
    assert data["possible_film_cells"] == EXPECTED_RESULT["possible_film_cells"]
    assert data["clean_film_cells"] == EXPECTED_RESULT["clean_film_cells"]
    assert data["certain_cells"] == data["certain_film_cells"]
    assert data["possible_cells"] == data["possible_film_cells"]
    # 格心坐标与输入同单位
    assert data["certain_film_coordinates"] == [[15.0, 15.0], [25.0, 45.0], [45.0, 25.0]]
    # 代表性布置含 10 颗原始灰粒
    assert data["arrangement"]["particle_count"] == 10
    types = sorted(p["type"] for p in data["arrangement"]["particles"])
    assert types.count("film") == 7 and types.count("glass") == 3


def test_analyze_alias_and_redoc(client):
    r = client.post("/api/solve", json=demo_body())
    assert r.status_code == 200 and r.json()["minimum_particle_count"] == 10
    r = client.get("/redoc")
    assert r.status_code == 200


def test_analyze_contradiction_returns_409_with_conflicts(client):
    body = demo_body()
    body["scans"].append(copy.deepcopy(CONFLICT_SCAN))
    r = client.post("/api/analyze", json=body)
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert detail["code"] == "SCAN_CONTRADICTION"
    assert detail["conflicts"][0]["cell"] == [0, 0]
    assert detail["conflicts"][0]["scan_index"] == 6


def test_validation_errors(client):
    # 缺少擦前 0° 首扫
    body = demo_body()
    body["scans"] = [s for s in body["scans"] if not (s["phase"] == "pre" and s["rotation"] == 0)]
    r = client.post("/api/analyze", json=body)
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "BASELINE_REQUIRED"

    # 首扫超过 12 点
    body = demo_body()
    body["scans"][0]["points"] = [[float(i), 0.0] for i in range(13)]
    r = client.post("/api/analyze", json=body)
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "BASELINE_TOO_MANY_POINTS"

    # 同一扫图两个点量化到同一格
    body = demo_body()
    body["scans"][0]["points"] = [[1.0, 1.0], [1.9, 1.9]]  # 都落在 (0,0)（s=10）
    r = client.post("/api/analyze", json=body)
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "DUPLICATE_CELL_IN_SCAN"

    # 非法角度由 Pydantic 拦截
    body = demo_body()
    body["scans"][0]["rotation"] = 45
    r = client.post("/api/analyze", json=body)
    assert r.status_code == 422


def test_alternative_cell_unit_and_y_axis(client):
    """point_unit=cells + y_axis=up + 5x5 中心歧义：中心格仍可能是底片灰。"""
    d = [2, 2]
    body = {
        "cell_size": 10,
        "point_unit": "cells",
        "y_axis": "up",
        "grid_cols": 5,
        "grid_rows": 5,
        "scans": [
            {"phase": "pre", "rotation": 0, "points": [d]},
            {"phase": "post", "rotation": 90, "points": [d]},
            {"phase": "post", "rotation": 180, "points": [d]},
            {"phase": "post", "rotation": 270, "points": [d]},
        ],
    }
    r = client.post("/api/analyze", json=body)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["minimum_particle_count"] == 1
    assert data["possible_film_cells"] == [[2, 2]]
    assert data["certain_film_cells"] == []


def test_stateful_flow_late_pre_and_contradiction_preserves(client):
    cid = "flow"
    # 1. 初始化几何
    r = client.put(f"/api/cases/{cid}", json={
        "cell_size": 10, "center": [30, 30], "grid_cols": 6, "grid_rows": 6,
    })
    assert r.status_code == 200, r.text

    # 2. 记录一次擦拭
    r = client.post(f"/api/cases/{cid}/wipe", json={
        "cells": [[0, 5], [0, 4], [0, 3]],
        "note": "测试擦拭",
    })
    assert r.status_code == 200, r.text
    assert r.json()["wipe"]["cells"] == [[0, 3], [0, 4], [0, 5]]

    # 3. 按 S1,S2,S3,S4(迟到擦前),S5 顺序追加扫图
    scan_bodies = DEMO_REQUEST["scans"]
    for i, s in enumerate(scan_bodies, start=1):
        r = client.post(f"/api/cases/{cid}/scans", json=s)
        assert r.status_code == 200, f"scan {i}: {r.text}"
        assert r.json()["scan"]["seq"] == i

    r = client.get(f"/api/cases/{cid}/scans")
    assert r.status_code == 200 and len(r.json()) == 5

    # 4. 当前结论与演示期望一致
    r = client.get(f"/api/cases/{cid}/review")
    assert r.status_code == 200, r.text
    review = r.json()
    assert review["minimum_particle_count"] == 10
    assert review["certain_film_cells"] == EXPECTED_RESULT["certain_film_cells"]
    assert review["possible_film_cells"] == EXPECTED_RESULT["possible_film_cells"]

    # 5. 矛盾扫图被退回（409），响应带保留的旧结论
    r = client.post(f"/api/cases/{cid}/scans", json=CONFLICT_SCAN)
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert detail["code"] == "SCAN_CONTRADICTION"
    assert detail["conflicts"][0]["cell"] == [0, 0]
    preserved = detail["preserved_review"]
    assert preserved["certain_film_cells"] == EXPECTED_RESULT["certain_film_cells"]

    # 6. 原结论、扫图、擦拭记录均保留
    r = client.get(f"/api/cases/{cid}/review")
    assert r.status_code == 200
    assert r.json()["certain_film_cells"] == EXPECTED_RESULT["certain_film_cells"]
    r = client.get(f"/api/cases/{cid}/scans")
    assert len(r.json()) == 5  # 矛盾图未入库
    r = client.get(f"/api/cases/{cid}/wipe")
    assert r.status_code == 200 and r.json()["cells"] == [[0, 3], [0, 4], [0, 5]]

    # 7. 快照历史：5 次成功扫图各留一条
    r = client.get(f"/api/cases/{cid}/snapshots")
    assert r.status_code == 200
    assert len(r.json()["snapshots"]) == 5

    # 8. 删除案件
    r = client.delete(f"/api/cases/{cid}")
    assert r.status_code == 200 and r.json()["deleted"] is True
    r = client.get(f"/api/cases/{cid}/review")
    assert r.status_code == 404


def test_first_scan_rule_and_auto_init_default(client):
    # 直接向 default 追加第一张图但不是擦前 0° -> 422
    r = client.post("/api/scans", json={
        "cell_size": 10, "phase": "post", "rotation": 90,
        "points": [[15, 15]],
    })
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "FIRST_SCAN_NOT_BASELINE"

    # 携带几何信息自动建案，首扫合规 -> 200
    r = client.post("/api/scans", json={
        "cell_size": 10, "center": [30, 30], "grid_cols": 6, "grid_rows": 6,
        "phase": "pre", "rotation": 0,
        "points": [[15, 15], [45, 25]],
    })
    assert r.status_code == 200, r.text
    assert r.json()["review"]["minimum_particle_count"] == 2
    r = client.get("/api/scans")
    assert len(r.json()) == 1


def test_batch_post_review_persists_and_conflict_keeps_default(client):
    r = client.post("/api/review", json=demo_body())
    assert r.status_code == 200, r.text
    assert r.json()["certain_film_cells"] == EXPECTED_RESULT["certain_film_cells"]

    assert client.get("/api/review").json()["possible_film_cells"] == \
        EXPECTED_RESULT["possible_film_cells"]
    assert len(client.get("/api/scans").json()) == 5
    wipe = client.get("/api/wipe").json()
    assert wipe["cells"] == [[0, 3], [0, 4], [0, 5]]

    # 整案矛盾提交：不覆盖 default 既有结论
    r = client.post("/api/review", json=_conflict_body())
    assert r.status_code == 409
    assert r.json()["detail"]["preserved_review"]["minimum_particle_count"] == 10

    r = client.get("/api/review")
    assert r.status_code == 200
    assert r.json()["minimum_particle_count"] == 10
    assert len(client.get("/api/scans").json()) == 5


def _conflict_body():
    body = copy.deepcopy(DEMO_REQUEST)
    body["scans"].append(copy.deepcopy(CONFLICT_SCAN))
    return body


def test_demo_seed_and_status(client):
    r = client.post("/api/demo/seed")
    assert r.status_code == 200, r.text
    assert r.json()["case_id"] == "demo"
    assert r.json()["possible_film_cells"] == EXPECTED_RESULT["possible_film_cells"]

    r = client.get("/api/demo")
    assert r.status_code == 200
    data = r.json()
    assert len(data["request"]["scans"]) == 5
    assert data["expected"]["minimum_particle_count"] == 10
    assert data["demo_review"]["minimum_particle_count"] == 10

    r = client.get("/api/cases")
    assert r.status_code == 200
    ids = [c["case_id"] for c in r.json()["cases"]]
    assert "demo" in ids


def test_sqlite_file_has_tables(client, tmp_path, monkeypatch):
    # client fixture 已把 DB 指到 tmp_path/api_test.db 并完成初始化
    import sqlite3
    db_path = os.environ["DARKROOM_DB"]
    conn = sqlite3.connect(db_path)
    tables = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    conn.close()
    assert {"cases", "wipes", "scans", "review_snapshots"} <= tables


def test_compatibility_aliases_and_short_keys(client):
    # 裸路径 + coords/coordinates 别名 + 顶层 wipe_cells + certain/possible 短键
    body = {
        "cell_size": 10, "point_unit": "cells", "y_axis": "up",
        "grid_cols": 5, "grid_rows": 5,
        "wipe_cells": [[2, 2]],
        "scans": [
            {"phase": "pre", "rotation": 0, "coords": [[2, 2]]},
            {"phase": "post", "rotation": 90, "coordinates": [[2, 2]]},
            {"phase": "post", "rotation": 180, "points": [[2, 2]]},
            {"phase": "post", "rotation": 270, "points": [[2, 2]]},
        ],
    }
    r = client.post("/analyze", json=body)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["certain"] == [[2, 2]]
    assert data["possible"] == []
    assert data["wiped_glass_cells"] == [[2, 2]]

    r = client.get("/healthz")
    assert r.status_code == 200 and r.json()["status"] == "ok"

    # 裸 /review 写 default 后可经裸 GET 读回
    r = client.post("/review", json=demo_body())
    assert r.status_code == 200 and r.json()["case_id"] == "default"
    r = client.get("/review")
    assert r.status_code == 200 and r.json()["minimum_particle_count"] == 10
    r = client.get("/scans")
    assert r.status_code == 200 and len(r.json()) == 5
    r = client.get("/wipe")
    assert r.status_code == 200 and r.json()["cells"] == [[0, 3], [0, 4], [0, 5]]
