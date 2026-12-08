"""业务服务层：请求归一化、求解、SQLite 编排与结论序列化。"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import db
from .errors import ApiError, ConflictError, InputError
from .geometry import Geometry, as_cell_pair, resolve_center
from .solver import ReviewResult, ScanData, Scenario, solve_scenario
from .schemas import (
    AnalyzeRequest,
    OptionalGeometryFields,
    ScanIngest,
    ScanInput,
    WipeInput,
    WipeIngest,
)

Cell = Tuple[int, int]


# ---------------------------------------------------------------- geometry

def geometry_from_fields(
    cell_size: float,
    point_unit: str = "units",
    y_axis: str = "down",
    center: Optional[Sequence[float]] = None,
    grid_cols: Optional[int] = None,
    grid_rows: Optional[int] = None,
) -> Geometry:
    c = resolve_center(cell_size, point_unit, center, grid_cols, grid_rows)
    scale = float(cell_size) if point_unit == "units" else 1.0
    return Geometry(
        cell_size=float(cell_size),
        scale=scale,
        center=c,
        y_axis=y_axis,
        point_unit=point_unit,
    )


def geometry_from_case(case: Dict[str, Any]) -> Geometry:
    return geometry_from_fields(
        case["cell_size"], case["point_unit"], case["y_axis"],
        case.get("center"), case.get("grid_cols"), case.get("grid_rows"),
    )


def geometry_from_optional(body: OptionalGeometryFields, fallback: Optional[Dict[str, Any]] = None) -> Geometry:
    if fallback is not None:
        return geometry_from_case(fallback)
    if body.cell_size is None:
        raise InputError(
            "CELL_SIZE_REQUIRED",
            "案件尚未初始化方格尺寸；请先 PUT /api/cases/{case_id} 配置，"
            "或在本次请求中携带 cell_size。",
        )
    return geometry_from_fields(
        body.cell_size, body.point_unit, body.y_axis,
        body.center, body.grid_cols, body.grid_rows,
    )


# ---------------------------------------------------------------- normalization

def normalize_wipe(
    geom: Geometry,
    wipe: Optional[WipeInput],
    top_level_cells: Optional[list[list[float]]] = None,
) -> Tuple[frozenset[Cell], List[List[int]]]:
    """返回 (擦过玻璃格集合, 有序格号列表)。"""
    cells: set[Cell] = set()

    explicit: list[list[float]] = list(top_level_cells or [])
    coord_points: list[list[float]] = []
    if wipe is not None:
        explicit.extend(wipe.explicit_cell_pairs())
        coord_points.extend(wipe.raw_coordinate_points())

    for pair in explicit:
        cells.add(as_cell_pair(pair))
    for p in coord_points:
        cells.add(geom.point_to_cell(p))

    ordered = sorted(cells)
    return frozenset(cells), [[i, j] for i, j in ordered]


def convert_scan(
    seq: int,
    phase: str,
    rotation: int,
    points: Sequence[Sequence[float]],
    geom: Geometry,
    *,
    label: Optional[str] = None,
    client_id: Optional[str] = None,
    first_scan: bool = False,
) -> ScanData:
    if first_scan:
        if phase != "pre" or int(rotation) != 0:
            raise InputError(
                "FIRST_SCAN_NOT_BASELINE",
                "案件的第一张扫图必须是擦前 0° 首扫（phase='pre', rotation=0）。",
            )
        if len(points) > 12:
            raise InputError(
                "BASELINE_TOO_MANY_POINTS",
                f"擦前 0° 首扫最多 12 个灰点，实际收到 {len(points)} 个。",
                extra={"point_count": len(points), "limit": 12},
            )

    cell_list = [geom.point_to_cell(p) for p in points]
    seen: set[Cell] = set()
    for c in cell_list:
        if c in seen:
            raise InputError(
                "DUPLICATE_CELL_IN_SCAN",
                f"同一张扫图中多个灰点量化到同一格 {list(c)}；按‘同格只显一点’，"
                "该扫图坐标与方格尺寸不匹配或输入重复。",
                extra={"duplicate_cell": [c[0], c[1]]},
            )
        seen.add(c)

    return ScanData(
        seq=seq,
        phase=phase,
        rotation=int(rotation),
        cells=frozenset(cell_list),
        points=tuple((float(p[0]), float(p[1])) for p in points),
        label=label,
        client_id=client_id,
        cell_order=tuple(cell_list),
    )


def choose_baseline_index(scans: Sequence[ScanInput]) -> int:
    if scans and scans[0].phase == "pre" and int(scans[0].rotation) == 0:
        return 0
    for i, s in enumerate(scans):
        if s.phase == "pre" and int(s.rotation) == 0:
            return i
    raise InputError(
        "BASELINE_REQUIRED",
        "输入中缺少擦前 0° 首扫：至少需要一张 phase='pre' 且 rotation=0 的扫图。",
    )


def build_scenario_from_request(req: AnalyzeRequest, *, wipe_override: Optional[WipeInput] = None) -> Scenario:
    geom = geometry_from_fields(
        req.cell_size, req.point_unit, req.y_axis,
        req.center, req.grid_cols, req.grid_rows,
    )
    bi = choose_baseline_index(req.scans)
    baseline_input = req.scans[bi]
    if len(baseline_input.points) > 12:
        raise InputError(
            "BASELINE_TOO_MANY_POINTS",
            f"擦前 0° 首扫最多 12 个灰点，实际收到 {len(baseline_input.points)} 个。",
            extra={"point_count": len(baseline_input.points), "limit": 12},
        )

    scan_data: List[ScanData] = []
    for idx, s in enumerate(req.scans):
        scan_data.append(convert_scan(
            idx + 1, s.phase, int(s.rotation), s.points, geom,
            label=s.label, client_id=s.id,
        ))

    baseline_cells = tuple(geom.point_to_cell(p) for p in baseline_input.points)
    wipe_source = wipe_override if wipe_override is not None else req.wipe
    wiped, _ = normalize_wipe(geom, wipe_source, req.top_level_wipe_cells())

    return Scenario(
        geom=geom,
        scans=tuple(scan_data),
        baseline_index=bi,
        baseline_cells=baseline_cells,
        wiped=wiped,
    )


def scenario_from_records(
    case: Dict[str, Any],
    scan_records: Sequence[Dict[str, Any]],
    wipe_cells: Sequence[Sequence[int]],
    *,
    new_scan: Optional[ScanData] = None,
) -> Scenario:
    geom = geometry_from_case(case)
    scans: List[ScanData] = []
    for r in scan_records:
        scans.append(ScanData(
            seq=int(r["seq"]),
            phase=r["phase"],
            rotation=int(r["rotation"]),
            cells=frozenset((int(c[0]), int(c[1])) for c in r["cells"]),
            points=tuple((float(p[0]), float(p[1])) for p in r["points"]),
            label=r.get("label"),
            client_id=r.get("id_client"),
        ))
    if new_scan is not None:
        scans.append(new_scan)

    if not scans:
        raise InputError("NO_SCANS", "案件还没有任何扫图，无法复核。")

    # seq 最小者即擦前 0° 首扫（首图入库时已做规则校验）
    baseline_rec = min(scan_records, key=lambda r: int(r["seq"])) if scan_records else None
    if baseline_rec is not None:
        baseline_cells = tuple((int(c[0]), int(c[1])) for c in baseline_rec["cells"])
    else:
        assert new_scan is not None
        baseline_cells = new_scan.cell_order or tuple(new_scan.cells)

    wiped = frozenset((int(c[0]), int(c[1])) for c in wipe_cells)
    return Scenario(
        geom=geom,
        scans=tuple(scans),
        baseline_index=0,
        baseline_cells=baseline_cells,
        wiped=wiped,
    )


# ---------------------------------------------------------------- serialization

def _r6(x: float) -> float:
    return round(float(x), 6)


def _cell_list(cells: Sequence[Cell]) -> List[List[int]]:
    return [[int(i), int(j)] for i, j in cells]


def _coord_list(geom: Geometry, cells: Sequence[Cell]) -> List[List[float]]:
    return [[_r6(geom.cell_center(c)[0]), _r6(geom.cell_center(c)[1])] for c in cells]


def review_to_dict(
    result: ReviewResult,
    scenario: Scenario,
    *,
    case_id: Optional[str] = None,
    snapshot_id: Optional[int] = None,
    include_arrangement: bool = True,
    message: Optional[str] = None,
) -> Dict[str, Any]:
    geom = scenario.geom
    certain = list(result.certain_film_cells)
    possible = list(result.possible_film_cells)
    clean = list(result.clean_film_cells)

    arrangement: Optional[Dict[str, Any]] = None
    if include_arrangement and result.feasible:
        particles: List[Dict[str, Any]] = []
        for ci in range(len(result.candidates)):
            if not (result.representative_mask & (1 << ci)):
                continue
            cand = result.candidates[ci]
            projections = []
            for ki, fp in enumerate(cand.footprints):
                scan = scenario.scans[ki]
                projections.append({
                    "scan_seq": scan.seq,
                    "label": scan.label or scan.client_id,
                    "phase": scan.phase,
                    "rotation": scan.rotation,
                    "cell": [fp[0], fp[1]] if fp is not None else None,
                    "status": "absent_after_wipe" if fp is None else "observed",
                })
            particles.append({
                "particle_id": cand.cid,
                "type": cand.kind,  # film=底片灰粒；glass=玻璃灰粒
                "home_cell": [cand.home[0], cand.home[1]],
                "center_in_input_units": [_r6(geom.cell_center(cand.home)[0]),
                                          _r6(geom.cell_center(cand.home)[1])],
                "is_wiped_glass": bool(cand.kind == "glass" and cand.home in scenario.wiped),
                "projections": projections,
            })
        arrangement = {
            "particle_count": result.minimum_particle_count,
            "particles": particles,
            "note": "这是达到最少原始灰粒数的一个代表性布置；确定/可能格由全部最优布置的逐格判定得到。",
        }

    baseline_scan = scenario.scans[scenario.baseline_index]
    scan_summaries = [
        {
            "seq": s.seq,
            "label": s.label or s.client_id,
            "phase": s.phase,
            "rotation": s.rotation,
            "point_count": len(s.points),
            "cell_count": len(s.cells),
            "cells": _cell_list(sorted(s.cells)),
            "points": [[_r6(x), _r6(y)] for x, y in s.points],
        }
        for s in scenario.scans
    ]

    return {
        "ok": True,
        "case_id": case_id,
        "feasible": True,
        "message": message,
        "cell_size": geom.cell_size,
        "point_unit": geom.point_unit,
        "y_axis": geom.y_axis,
        "center": [_r6(geom.center[0]), _r6(geom.center[1])],
        "baseline_scan": {
            "seq": baseline_scan.seq,
            "label": baseline_scan.label or baseline_scan.client_id,
            "phase": baseline_scan.phase,
            "rotation": baseline_scan.rotation,
            "point_count": len(baseline_scan.points),
        },
        "minimum_particle_count": result.minimum_particle_count,
        "baseline_cell_count": len(result.baseline_cells),
        "candidate_count": len(result.candidates),
        "clause_count": result.clause_count,
        "certain_film_cells": _cell_list(certain),
        "possible_film_cells": _cell_list(possible),
        "clean_film_cells": _cell_list(clean),
        "certain_cells": _cell_list(certain),
        "possible_cells": _cell_list(possible),
        "certain": _cell_list(certain),
        "possible": _cell_list(possible),
        "certain_film_coordinates": _coord_list(geom, certain),
        "possible_film_coordinates": _coord_list(geom, possible),
        "clean_film_coordinates": _coord_list(geom, clean),
        "wiped_glass_cells": _cell_list(sorted(scenario.wiped)),
        "scan_summaries": scan_summaries,
        "arrangement": arrangement,
        "snapshot_id": snapshot_id,
    }


def solve_or_conflict(scenario: Scenario) -> ReviewResult:
    result = solve_scenario(scenario)
    if not result.feasible:
        raise ConflictError(
            "扫图与全部已知约束矛盾：存在无法由任何最少/任意灰粒布置解释的观测格，整笔扫图退回。",
            conflicts=list(result.conflicts),
        )
    return result


# ---------------------------------------------------------------- stateless

def analyze(req: AnalyzeRequest) -> Dict[str, Any]:
    scenario = build_scenario_from_request(req)
    result = solve_or_conflict(scenario)
    return review_to_dict(result, scenario, include_arrangement=req.include_arrangement)


# ---------------------------------------------------------------- batch submit

def _preserved_review(conn, case_id: str) -> Optional[Dict[str, Any]]:
    snap = db.latest_snapshot(conn, case_id)
    return snap["review"] if snap else None


def submit_batch(req: AnalyzeRequest, case_id: str = "default") -> Dict[str, Any]:
    """整案提交：先求解，矛盾则不改库；成功后用本次扫图集合替换案件记录。"""
    db.init_db()
    with db.DB_LOCK:
        conn = db.connect()
        try:
            existing_case = db.get_case(conn, case_id)
            existing_wipe = db.get_wipe(conn, case_id)

            wipe_override: Optional[WipeInput] = None
            if req.wipe is None and req.wiped_cells is None and existing_wipe is not None:
                # 批量载荷未带擦拭时，保留该案已记录的唯一擦拭
                wipe_override = WipeInput(cells=json.loads(existing_wipe["cells_json"]))

            scenario = build_scenario_from_request(req, wipe_override=wipe_override)
            try:
                result = solve_or_conflict(scenario)
            except ConflictError as exc:
                exc.extra["preserved_review"] = _preserved_review(conn, case_id)
                raise

            db.upsert_case(
                conn, case_id,
                cell_size=req.cell_size, point_unit=req.point_unit, y_axis=req.y_axis,
                center=req.center, grid_cols=req.grid_cols, grid_rows=req.grid_rows,
            )
            db.clear_scans(conn, case_id)
            for s in scenario.scans:
                ordered_cells = []
                # 用点序恢复有序格（ScanData.cells 是 frozenset，这里按 points 重算）
                geom = scenario.geom
                ordered_cells = [list(geom.point_to_cell(p)) for p in s.points]
                db.insert_scan(
                    conn, case_id, phase=s.phase, rotation=s.rotation,
                    points=[[x, y] for x, y in s.points],
                    cells=ordered_cells, label=s.label, client_id=s.client_id,
                )

            if req.wipe is not None or req.top_level_wipe_cells():
                _wiped, wiped_list = normalize_wipe(
                    scenario.geom, req.wipe, req.top_level_wipe_cells(),
                )
                raw = req.model_dump(mode="json")
                db.upsert_wipe(conn, case_id, wiped_list, raw,
                               note=(req.wipe.note if req.wipe else None))
            elif existing_wipe is not None:
                pass  # 保留原擦拭记录

            review = review_to_dict(result, scenario, case_id=case_id,
                                     include_arrangement=req.include_arrangement)
            sid = db.add_snapshot(conn, case_id, review)
            review["snapshot_id"] = sid
            conn.commit()
            return review
        finally:
            conn.close()


# ---------------------------------------------------------------- incremental

def add_scan(case_id: str, body: ScanIngest) -> Dict[str, Any]:
    db.init_db()
    with db.DB_LOCK:
        conn = db.connect()
        try:
            case_row = db.get_case(conn, case_id)
            if case_row is None:
                geom = geometry_from_optional(body)  # 缺 cell_size 会抛 InputError
                db.upsert_case(
                    conn, case_id, cell_size=body.cell_size,
                    point_unit=body.point_unit, y_axis=body.y_axis,
                    center=body.center, grid_cols=body.grid_cols, grid_rows=body.grid_rows,
                )
                case = {
                    "cell_size": body.cell_size, "point_unit": body.point_unit,
                    "y_axis": body.y_axis, "center": body.center,
                    "grid_cols": body.grid_cols, "grid_rows": body.grid_rows,
                }
            else:
                case = db.case_config_dict(case_row)
                if body.cell_size is not None and abs(float(body.cell_size) - case["cell_size"]) > 1e-9:
                    raise InputError(
                        "GEOMETRY_MISMATCH",
                        f"案件已使用 cell_size={case['cell_size']}，本次请求为 {body.cell_size}；"
                        "同一复核案件的方格尺寸必须一致。",
                    )
                geom = geometry_from_case(case)

            wipe_row = db.get_wipe(conn, case_id)
            wipe_cells = json.loads(wipe_row["cells_json"]) if wipe_row else []
            scan_rows = db.list_scans(conn, case_id)
            records = [db.scan_to_dict(r) for r in scan_rows]

            first_scan = len(records) == 0
            new_scan = convert_scan(
                len(records) + 1, body.phase, int(body.rotation), body.points, geom,
                label=body.label, client_id=body.id, first_scan=first_scan,
            )

            scenario = scenario_from_records(
                case, records, wipe_cells, new_scan=new_scan,
            )
            try:
                result = solve_or_conflict(scenario)
            except ConflictError as exc:
                exc.extra["preserved_review"] = _preserved_review(conn, case_id)
                raise

            ordered_cells = [list(geom.point_to_cell(p)) for p in body.points]
            row = db.insert_scan(
                conn, case_id, phase=body.phase, rotation=int(body.rotation),
                points=[[float(x), float(y)] for x, y in body.points],
                cells=ordered_cells, label=body.label, client_id=body.id,
            )
            review = review_to_dict(result, scenario, case_id=case_id)
            sid = db.add_snapshot(conn, case_id, review)
            review["snapshot_id"] = sid
            conn.commit()
            return {"scan": db.scan_to_dict(row), "review": review}
        finally:
            conn.close()


def record_wipe(case_id: str, body: WipeIngest) -> Dict[str, Any]:
    """记录唯一一次玻璃擦拭。

    关键顺序：先用“新擦拭集合 + 全部已存扫图”求解；若矛盾则直接退回，
    不写入擦拭、不动旧擦拭与旧结论。校验通过后才落库并留快照。
    """
    db.init_db()
    with db.DB_LOCK:
        conn = db.connect()
        try:
            case_row = db.get_case(conn, case_id)
            if case_row is None:
                geom = geometry_from_optional(body)  # 缺 cell_size 会抛 InputError
                case = {
                    "cell_size": body.cell_size, "point_unit": body.point_unit,
                    "y_axis": body.y_axis, "center": body.center,
                    "grid_cols": body.grid_cols, "grid_rows": body.grid_rows,
                }
                db.upsert_case(
                    conn, case_id, cell_size=body.cell_size,
                    point_unit=body.point_unit, y_axis=body.y_axis,
                    center=body.center, grid_cols=body.grid_cols, grid_rows=body.grid_rows,
                )
            else:
                case = db.case_config_dict(case_row)
                if body.cell_size is not None and abs(float(body.cell_size) - case["cell_size"]) > 1e-9:
                    raise InputError("GEOMETRY_MISMATCH", "擦拭请求的 cell_size 与案件已有配置不一致。")
                geom = geometry_from_case(case)

            _wiped, wiped_list = normalize_wipe(geom, body, None)
            records = [db.scan_to_dict(r) for r in db.list_scans(conn, case_id)]

            review: Optional[Dict[str, Any]] = None
            if records:
                scenario = scenario_from_records(case, records, wiped_list)
                try:
                    result = solve_or_conflict(scenario)
                except ConflictError as exc:
                    # 矛盾擦拭：尚未写入，旧擦拭与旧结论原样保留
                    exc.extra["preserved_review"] = _preserved_review(conn, case_id)
                    raise
                review = review_to_dict(result, scenario, case_id=case_id)

            # 校验通过后才写入唯一擦拭记录
            raw = body.model_dump(mode="json")
            row = db.upsert_wipe(conn, case_id, wiped_list, raw, body.note)

            if review is not None:
                sid = db.add_snapshot(conn, case_id, review)
                review["snapshot_id"] = sid
            conn.commit()

            return {
                "wipe": {
                    "case_id": case_id,
                    "cells": wiped_list,
                    "note": body.note,
                    "created_at": row["created_at"],
                    "updated_at": row["updated_at"],
                },
                "review": review,
                "message": None if review is not None else "擦拭已记录；案件尚无扫图，等待首扫后复核。",
            }
        finally:
            conn.close()


def get_review(case_id: str = "default") -> Dict[str, Any]:
    db.init_db()
    with db.DB_LOCK:
        conn = db.connect()
        try:
            case_row = db.get_case(conn, case_id)
            if case_row is None:
                raise ApiError(404, "CASE_NOT_FOUND", f"案件 {case_id!r} 不存在，请先提交扫图或初始化。")
            case = db.case_config_dict(case_row)
            records = [db.scan_to_dict(r) for r in db.list_scans(conn, case_id)]
            if not records:
                raise InputError("NO_SCANS", f"案件 {case_id!r} 还没有扫图记录。")
            wipe_row = db.get_wipe(conn, case_id)
            wipe_cells = json.loads(wipe_row["cells_json"]) if wipe_row else []
            scenario = scenario_from_records(case, records, wipe_cells)
            result = solve_or_conflict(scenario)
            snap = db.latest_snapshot(conn, case_id)
            return review_to_dict(
                result, scenario, case_id=case_id,
                snapshot_id=snap["id"] if snap else None,
            )
        finally:
            conn.close()


def list_case_scans(case_id: str) -> List[Dict[str, Any]]:
    db.init_db()
    with db.DB_LOCK:
        conn = db.connect()
        try:
            return [db.scan_to_dict(r) for r in db.list_scans(conn, case_id)]
        finally:
            conn.close()


def get_case_wipe(case_id: str) -> Optional[Dict[str, Any]]:
    db.init_db()
    with db.DB_LOCK:
        conn = db.connect()
        try:
            row = db.get_wipe(conn, case_id)
            if row is None:
                return None
            return {
                "case_id": row["case_id"],
                "cells": json.loads(row["cells_json"]),
                "note": row["note"],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }
        finally:
            conn.close()


def delete_case(case_id: str) -> bool:
    db.init_db()
    with db.DB_LOCK:
        conn = db.connect()
        try:
            return db.delete_case(conn, case_id)
        finally:
            conn.close()


def configure_case(case_id: str, cfg) -> Dict[str, Any]:
    """PUT 案件几何配置；已有扫图时禁止更改几何（避免格号体系漂移）。"""
    db.init_db()
    with db.DB_LOCK:
        conn = db.connect()
        try:
            existing = db.get_case(conn, case_id)
            if existing is not None and db.list_scans(conn, case_id):
                raise InputError(
                    "CASE_LOCKED",
                    "案件已有扫图记录，方格尺寸/坐标约定不能再修改；如需重新开始请 DELETE 案件。",
                )
            row = db.upsert_case(
                conn, case_id,
                cell_size=cfg.cell_size, point_unit=cfg.point_unit, y_axis=cfg.y_axis,
                center=cfg.center, grid_cols=cfg.grid_cols, grid_rows=cfg.grid_rows,
            )
            return db.case_config_dict(row)
        finally:
            conn.close()


def case_summary(case_id: str) -> Optional[Dict[str, Any]]:
    db.init_db()
    with db.DB_LOCK:
        conn = db.connect()
        try:
            row = db.get_case(conn, case_id)
            if row is None:
                return None
            cfg = db.case_config_dict(row)
            cfg["scan_count"] = len(db.list_scans(conn, case_id))
            wipe = db.get_wipe(conn, case_id)
            cfg["wipe_recorded"] = wipe is not None
            cfg["snapshot_count"] = len(db.list_snapshots(conn, case_id))
            return cfg
        finally:
            conn.close()


def list_all_cases() -> List[Dict[str, Any]]:
    db.init_db()
    with db.DB_LOCK:
        conn = db.connect()
        try:
            out = []
            for cid in db.list_case_ids(conn):
                row = db.get_case(conn, cid)
                cfg = db.case_config_dict(row)
                cfg["scan_count"] = len(db.list_scans(conn, cid))
                cfg["wipe_recorded"] = db.get_wipe(conn, cid) is not None
                out.append(cfg)
            return out
        finally:
            conn.close()
