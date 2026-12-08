"""暗房灰点复核服务（FastAPI）。

启动：``uvicorn app.main:app --host 0.0.0.0 --port 8000``
容器/Docker Compose 见仓库根目录。交互式文档：/docs（Swagger UI）、/redoc。
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import Any, Dict

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse

from . import db, service
from .errors import ApiError
from .example import DEMO_REQUEST, EXPECTED_RESULT
from .schemas import (
    AnalyzeRequest,
    CaseConfigPut,
    ScanIngest,
    ReviewResponse,
    WipeIngest,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("darkroom")


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    logger.info("SQLite ready at %s", db.db_path())
    yield


app = FastAPI(
    title="暗房灰点复核 API / Darkroom Dust Review",
    version="1.0.0",
    description=(
        "擦过扫描玻璃后，依据全部扫图（擦前/擦后、0/90/180/270°）与一次玻璃擦拭记录，"
        "在『符合全部扫图且原始灰粒最少』的布置下，按底片 0° 坐标列出**确定有灰**与"
        "**仍可能有灰**的格。\n\n"
        "核心约定：\n"
        "- 点坐标与 `cell_size` 同单位，按半开方格量化为格号；默认图像坐标 y 向下、"
        "顺时针按肉眼方向；旋转中心可用 `center` 或 `grid_cols/grid_rows` 指定。\n"
        "- 擦前 0° 首扫（≤12 点）定义底片坐标；底片灰随片旋转，玻璃灰固定；同格只显一点。\n"
        "- 擦过的玻璃格在擦后图中不再出现玻璃灰；扫图 `phase` 为准，迟到的擦前图照样计入。\n"
        "- 矛盾扫图返回 **409 SCAN_CONTRADICTION** 且不入库，原结论快照与擦拭记录保留。\n\n"
        "推荐演示路径：先 `GET /api/examples/demo` 取完整载荷，再 `POST /api/analyze` "
        "（无状态）或 `POST /api/review`（整案写入 SQLite 的 default 案件）；"
        "也可用 `POST /api/demo/seed` 一键载入内置演示案件 `demo`。"
    ),
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(ApiError)
async def api_error_handler(request, exc: ApiError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.to_detail()})


@app.exception_handler(Exception)
async def unhandled_handler(request, exc: Exception) -> JSONResponse:
    logger.exception("unhandled error: %s", exc)
    return JSONResponse(
        status_code=500,
        content={"detail": {"code": "INTERNAL_ERROR", "message": f"服务内部错误: {exc}"}},
    )


# ----------------------------------------------------------------- meta

@app.get("/health", tags=["meta"], summary="健康检查")
def health() -> Dict[str, Any]:
    db.init_db()
    conn = db.connect()
    try:
        conn.execute("SELECT 1").fetchone()
        db_ok = True
    finally:
        conn.close()
    return {"status": "ok" if db_ok else "degraded", "service": "darkroom-dust-review",
            "db_path": str(db.db_path())}


@app.get("/healthz", tags=["meta"], include_in_schema=True, summary="健康检查（别名）")
def healthz() -> Dict[str, Any]:
    return health()


@app.get("/", tags=["meta"], include_in_schema=False)
def index() -> HTMLResponse:
    html = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>暗房灰点复核 API</title>
<style>
 body{font-family:-apple-system,"Segoe UI","Noto Sans CJK SC",sans-serif;max-width:860px;
   margin:40px auto;padding:0 20px;color:#1f2937;line-height:1.7}
 h1{border-bottom:3px solid #0f766e;padding-bottom:10px}
 a{color:#0f766e} code{background:#f3f4f6;padding:2px 6px;border-radius:4px}
 .card{border:1px solid #d1d5db;border-radius:10px;padding:16px 20px;margin:16px 0}
 .btn{display:inline-block;background:#0f766e;color:#fff;padding:8px 16px;border-radius:8px;
   text-decoration:none;margin-right:10px}
</style></head><body>
<h1>暗房灰点复核服务</h1>
<p>FastAPI + SQLite + 精确约束求解：区分随片转动的底片灰与不动的玻璃灰，
输出最少灰粒布置下<b>确定有灰</b>与<b>仍可能有灰</b>的底片格。</p>
<p>
 <a class="btn" href="/docs">打开 /docs 交互演示 (Swagger)</a>
 <a class="btn" href="/redoc">/redoc 文档</a>
 <a class="btn" href="/health">/health</a>
</p>
<div class="card">
<h3>最快演示</h3>
<ol>
 <li>打开 <a href="/docs#/stateless/post_api_analyze_analyze">POST /api/analyze</a>，
     点 <b>Try it out</b>；</li>
 <li>用 <a href="/api/examples/demo">GET /api/examples/demo</a> 的内置场景
     （6×6 格、5 张扫图、一次擦拭）作为请求体；</li>
 <li>执行后查看 <code>certain_film_cells</code> 与 <code>possible_film_cells</code>；</li>
 <li>或直接 <b>POST /api/demo/seed</b> 一键落库演示案件，再 GET /api/cases/demo/review。</li>
</ol>
</div>
<div class="card">
<h3>命令行端到端自测</h3>
<pre>docker compose up --build
python scripts/demo_flow.py            # 对 http://localhost:8000 走完整流程+矛盾退回
python scripts/self_test.py            # 纯求解器关键功能 + 暴力枚举交叉核对</pre>
</div>
<p>接口与模型约定详见 <a href="/docs">/docs</a> 与仓库 <code>README.md</code>。</p>
</body></html>"""
    return HTMLResponse(html)


# ----------------------------------------------------------------- examples / demo

@app.get("/api/examples/demo", tags=["demo"], summary="内置完整演示请求（可直接粘进 /api/analyze）")
def example_demo() -> Dict[str, Any]:
    return DEMO_REQUEST


@app.get("/api/examples/demo/expected", tags=["demo"], summary="内置演示的期望结论（自测对照）")
def example_demo_expected() -> Dict[str, Any]:
    return EXPECTED_RESULT


@app.post("/api/demo/seed", tags=["demo"], response_model=ReviewResponse,
          summary="把内置演示场景写入 demo 案件并返回复核结论")
def demo_seed() -> Dict[str, Any]:
    req = AnalyzeRequest(**DEMO_REQUEST)
    return service.submit_batch(req, case_id="demo")


@app.get("/api/demo", tags=["demo"], summary="演示场景载荷、期望结论与 demo 案件当前结论")
def demo_status() -> Dict[str, Any]:
    review = None
    try:
        review = service.get_review("demo")
    except ApiError:
        review = None
    return {"request": DEMO_REQUEST, "expected": EXPECTED_RESULT, "demo_review": review}


# ----------------------------------------------------------------- stateless review

@app.post("/api/analyze", tags=["review"], response_model=ReviewResponse,
          summary="无状态复核：提交完整场景，返回最少灰粒布置结论（不写库）")
def analyze(req: AnalyzeRequest) -> Dict[str, Any]:
    return service.analyze(req)


@app.post("/api/solve", tags=["review"], response_model=ReviewResponse,
          summary="同 /api/analyze 的别名")
def solve_alias(req: AnalyzeRequest) -> Dict[str, Any]:
    return service.analyze(req)


@app.post("/api/review/analyze", tags=["review"], response_model=ReviewResponse,
          summary="同 /api/analyze 的别名")
def review_analyze_alias(req: AnalyzeRequest) -> Dict[str, Any]:
    return service.analyze(req)


# ----------------------------------------------------------------- default case (SQLite stateful)

@app.post("/api/review", tags=["stateful-default"], response_model=ReviewResponse,
          summary="整案提交到 default 案件并写入 SQLite（矛盾则 409 且保留原结论/擦拭）")
def post_review(req: AnalyzeRequest) -> Dict[str, Any]:
    return service.submit_batch(req, case_id="default")


@app.get("/api/review", tags=["stateful-default"], response_model=ReviewResponse,
          summary="读取 default 案件当前复核结论")
def get_default_review() -> Dict[str, Any]:
    return service.get_review("default")


@app.post("/api/scans", tags=["stateful-default"],
          summary="向 default 案件追加一张扫图（增量校验；矛盾退回不入库）")
def post_default_scan(body: ScanIngest) -> Dict[str, Any]:
    return service.add_scan("default", body)


@app.get("/api/scans", tags=["stateful-default"],
          summary="列出 default 案件全部扫图（按接收顺序）")
def get_default_scans() -> list[Dict[str, Any]]:
    return service.list_case_scans("default")


@app.post("/api/wipe", tags=["stateful-default"],
          summary="记录 default 案件的一次玻璃擦拭（先校验矛盾再落库）")
def post_default_wipe(body: WipeIngest) -> Dict[str, Any]:
    return service.record_wipe("default", body)


@app.get("/api/wipe", tags=["stateful-default"],
          summary="读取 default 案件的擦拭记录")
def get_default_wipe() -> Dict[str, Any]:
    wipe = service.get_case_wipe("default")
    if wipe is None:
        raise ApiError(404, "WIPE_NOT_FOUND", "default 案件尚未记录玻璃擦拭。")
    return wipe


# 不带 /api 前缀的常用别名（同一套 default 案件逻辑，方便不同调用习惯）
@app.post("/analyze", tags=["bare-aliases"], response_model=ReviewResponse,
          summary="无状态复核（同 /api/analyze）")
def bare_analyze(req: AnalyzeRequest) -> Dict[str, Any]:
    return service.analyze(req)


@app.post("/review", tags=["bare-aliases"], response_model=ReviewResponse,
          summary="整案提交到 default 案件（同 POST /api/review）")
def bare_post_review(req: AnalyzeRequest) -> Dict[str, Any]:
    return service.submit_batch(req, case_id="default")


@app.get("/review", tags=["bare-aliases"], response_model=ReviewResponse,
         summary="读取 default 案件结论（同 GET /api/review）")
def bare_get_review() -> Dict[str, Any]:
    return service.get_review("default")


@app.post("/scans", tags=["bare-aliases"], summary="追加扫图到 default（同 POST /api/scans）")
def bare_post_scan(body: ScanIngest) -> Dict[str, Any]:
    return service.add_scan("default", body)


@app.get("/scans", tags=["bare-aliases"], summary="列出 default 扫图（同 GET /api/scans）")
def bare_get_scans() -> list[Dict[str, Any]]:
    return service.list_case_scans("default")


@app.post("/wipe", tags=["bare-aliases"], summary="记录 default 擦拭（同 POST /api/wipe）")
def bare_post_wipe(body: WipeIngest) -> Dict[str, Any]:
    return service.record_wipe("default", body)


@app.get("/wipe", tags=["bare-aliases"], summary="读取 default 擦拭（同 GET /api/wipe）")
def bare_get_wipe() -> Dict[str, Any]:
    wipe = service.get_case_wipe("default")
    if wipe is None:
        raise ApiError(404, "WIPE_NOT_FOUND", "default 案件尚未记录玻璃擦拭。")
    return wipe


# ----------------------------------------------------------------- case-scoped

@app.get("/api/cases", tags=["cases"], summary="列出全部复核案件")
def list_cases() -> Dict[str, Any]:
    return {"cases": service.list_all_cases()}


@app.put("/api/cases/{case_id}", tags=["cases"], summary="初始化/更新案件方格几何")
def put_case(case_id: str, cfg: CaseConfigPut) -> Dict[str, Any]:
    return service.configure_case(case_id, cfg)


@app.get("/api/cases/{case_id}", tags=["cases"], summary="案件摘要（几何、扫图数、擦拭、快照数）")
def get_case(case_id: str) -> Dict[str, Any]:
    summary = service.case_summary(case_id)
    if summary is None:
        raise ApiError(404, "CASE_NOT_FOUND", f"案件 {case_id!r} 不存在。")
    return summary


@app.delete("/api/cases/{case_id}", tags=["cases"], summary="删除案件及其全部记录（测试/重置用）")
def delete_case(case_id: str) -> Dict[str, Any]:
    deleted = service.delete_case(case_id)
    return {"deleted": deleted, "case_id": case_id}


@app.post("/api/cases/{case_id}/wipe", tags=["cases"],
          summary="记录指定案件的一次玻璃擦拭")
def post_case_wipe(case_id: str, body: WipeIngest) -> Dict[str, Any]:
    return service.record_wipe(case_id, body)


@app.get("/api/cases/{case_id}/wipe", tags=["cases"], summary="读取指定案件的擦拭记录")
def get_case_wipe_route(case_id: str) -> Dict[str, Any]:
    wipe = service.get_case_wipe(case_id)
    if wipe is None:
        raise ApiError(404, "WIPE_NOT_FOUND", f"案件 {case_id!r} 尚未记录玻璃擦拭。")
    return wipe


@app.post("/api/cases/{case_id}/scans", tags=["cases"],
          summary="向指定案件追加一张扫图")
def post_case_scan(case_id: str, body: ScanIngest) -> Dict[str, Any]:
    return service.add_scan(case_id, body)


@app.get("/api/cases/{case_id}/scans", tags=["cases"], summary="列出指定案件扫图")
def get_case_scans(case_id: str) -> list[Dict[str, Any]]:
    if service.case_summary(case_id) is None:
        raise ApiError(404, "CASE_NOT_FOUND", f"案件 {case_id!r} 不存在。")
    return service.list_case_scans(case_id)


@app.get("/api/cases/{case_id}/review", tags=["cases"], response_model=ReviewResponse,
          summary="计算指定案件当前复核结论")
def get_case_review(case_id: str) -> Dict[str, Any]:
    return service.get_review(case_id)


@app.get("/api/cases/{case_id}/snapshots", tags=["cases"],
         summary="查看指定案件的结论快照历史（矛盾退回不产生新快照）")
def get_case_snapshots(case_id: str) -> Dict[str, Any]:
    db.init_db()
    with db.DB_LOCK:
        conn = db.connect()
        try:
            if db.get_case(conn, case_id) is None:
                raise ApiError(404, "CASE_NOT_FOUND", f"案件 {case_id!r} 不存在。")
            return {"case_id": case_id, "snapshots": db.list_snapshots(conn, case_id)}
        finally:
            conn.close()
