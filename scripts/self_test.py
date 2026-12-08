#!/usr/bin/env python3
"""关键功能自测（仅依赖标准库 + app 核心模块，容器内可直接运行）。

用法：
    python scripts/self_test.py
退出码 0 表示全部通过。

内容：
1. 几何旋转映射（图像 y-down / 数学 y-up）；
2. 内置演示场景的确定/可能格与最少粒数；
3. 纯确定性子场景（3 底片灰 + 固定/被擦玻璃灰）；
4. 中心格歧义：不擦 -> 仍可能；擦除且擦后可见 -> 确定；
5. 矛盾扫图被识别；
6. 随机小场景上，把求解器的逐格判定与“枚举全部候选子集”的暴力
   最优解统计逐一对照。
"""

from __future__ import annotations

import itertools
import random
import sys
from pathlib import Path
from typing import Dict, List, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.example import (  # noqa: E402
    DEMO_REQUEST,
    EXPECTED_RESULT,
    S1_CELLS,
    S2_CELLS,
    S3_CELLS,
    S4_CELLS,
    S5_CELLS,
    WIPE_CELLS,
    center_point,
    points,
)
from app.geometry import Geometry  # noqa: E402
from app.solver import (  # noqa: E402
    Candidate,
    ScanData,
    Scenario,
    build_candidates,
    solve_scenario,
)

PASS = 0
FAIL = 0
FAILURES: List[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        FAILURES.append(f"{name} {detail}")
        print(f"  FAIL  {name}  {detail}")


def geom_6() -> Geometry:
    return Geometry(cell_size=10.0, scale=10.0, center=(30.0, 30.0), y_axis="down")


def make_scan(seq: int, phase: str, rotation: int, cells: List[Tuple[int, int]],
              geom: Geometry, label: str | None = None) -> ScanData:
    pts = tuple(center_point(c) for c in cells)
    return ScanData(
        seq=seq, phase=phase, rotation=rotation, cells=frozenset(cells),
        points=pts, label=label, cell_order=tuple(cells),
    )


def scenario_from_cell_lists(
    cell_lists: List[Tuple[str, int, List[Tuple[int, int]]]],
    wipe: List[Tuple[int, int]] | None = None,
    geom: Geometry | None = None,
    baseline_index: int = 0,
) -> Scenario:
    g = geom or geom_6()
    scans = [make_scan(i + 1, phase, rot, cells, g, label=f"s{i+1}")
             for i, (phase, rot, cells) in enumerate(cell_lists)]
    base_cells = tuple(cell_lists[baseline_index][2])
    return Scenario(
        geom=g, scans=tuple(scans), baseline_index=baseline_index,
        baseline_cells=base_cells, wiped=frozenset(wipe or []),
    )


# ---------------------------------------------------------------- tests

def test_geometry() -> None:
    print("[1] 几何旋转映射")
    g = geom_6()  # 6x6, center (30,30), y-down -> R90(i,j)=(5-j,i)
    check("CW90  (1,1)->(4,1)", g.film_cell_to_glass_cell((1, 1), 90) == (4, 1),
          str(g.film_cell_to_glass_cell((1, 1), 90)))
    check("CW180 (1,1)->(4,4)", g.film_cell_to_glass_cell((1, 1), 180) == (4, 4))
    check("CW270 (1,1)->(1,4)", g.film_cell_to_glass_cell((1, 1), 270) == (1, 4))
    check("CW90  (0,1)->(4,0)", g.film_cell_to_glass_cell((0, 1), 90) == (4, 0))
    check("CW90  (5,4)->(1,5)", g.film_cell_to_glass_cell((5, 4), 90) == (1, 5))
    # y-up 约定下 90° 方向相反
    gu = Geometry(10.0, 10.0, (30.0, 30.0), y_axis="up")
    check("y-up CW90 (1,1)->(1,4)", gu.film_cell_to_glass_cell((1, 1), 90) == (1, 4),
          str(gu.film_cell_to_glass_cell((1, 1), 90)))
    # 量化
    check("quantize (15,25) s=10 -> (1,2)", g.point_to_cell((15, 25)) == (1, 2))
    check("cell center (2,4) -> (25,45)", g.cell_center((2, 4)) == (25.0, 45.0))


def test_demo() -> None:
    print("[2] 内置演示场景（与 EXPECTED_RESULT 对照）")
    spec = [
        ("pre", 0, S1_CELLS),
        ("post", 90, S2_CELLS),
        ("post", 180, S3_CELLS),
        ("pre", 270, S4_CELLS),   # 迟到擦前图
        ("post", 0, S5_CELLS),
    ]
    sc = scenario_from_cell_lists(spec, wipe=WIPE_CELLS)
    res = solve_scenario(sc)
    check("feasible", res.feasible, str(res.conflicts))
    check("min particles = 10", res.minimum_particle_count == EXPECTED_RESULT["minimum_particle_count"],
          str(res.minimum_particle_count))
    check("certain", [[c[0], c[1]] for c in res.certain_film_cells] == EXPECTED_RESULT["certain_film_cells"],
          str(res.certain_film_cells))
    check("possible", [[c[0], c[1]] for c in res.possible_film_cells] == EXPECTED_RESULT["possible_film_cells"],
          str(res.possible_film_cells))
    check("clean", [[c[0], c[1]] for c in res.clean_film_cells] == EXPECTED_RESULT["clean_film_cells"],
          str(res.clean_film_cells))
    check("baseline 10 cells (<=12)", len(res.baseline_cells) == 10)


def test_deterministic_subsystem() -> None:
    print("[3] 纯确定性子场景 A/B/C + X/Z/Y")
    A, B, C = (1, 1), (4, 2), (2, 4)
    X, Z, Y = (5, 5), (3, 3), (0, 5)
    spec = [
        ("pre", 0, [A, B, C, X, Z, Y]),
        ("post", 90, [(4, 1), (3, 4), (1, 2), X, Z]),
        ("post", 180, [(4, 4), (1, 3), (3, 1), X, Z]),
        ("pre", 270, [(1, 4), (2, 1), (4, 3), X, Z, Y]),
        ("post", 0, [A, B, C, X, Z]),
    ]
    sc = scenario_from_cell_lists(spec, wipe=[Y, (0, 4), (0, 3)])
    res = solve_scenario(sc)
    check("feasible", res.feasible, str(res.conflicts))
    check("min = 6", res.minimum_particle_count == 6, str(res.minimum_particle_count))
    check("certain = A,B,C",
          [list(c) for c in res.certain_film_cells] == [[1, 1], [2, 4], [4, 2]],
          str(res.certain_film_cells))
    check("possible empty", res.possible_film_cells == (), str(res.possible_film_cells))
    check("clean = X,Y,Z",
          [list(c) for c in res.clean_film_cells] == [[0, 5], [3, 3], [5, 5]],
          str(res.clean_film_cells))


def test_center_ambiguity() -> None:
    print("[4] 中心格歧义与擦拭消解（5x5，中心格 (2,2) 对所有 90° 不变）")
    g5 = Geometry(cell_size=10.0, scale=10.0, center=(25.0, 25.0), y_axis="down")
    d = (2, 2)
    spec = [
        ("pre", 0, [d]),
        ("post", 90, [d]),
        ("post", 180, [d]),
        ("post", 270, [d]),
    ]
    sc = scenario_from_cell_lists(spec, wipe=[], geom=g5)
    res = solve_scenario(sc)
    check("未擦: min=1", res.minimum_particle_count == 1, str(res.minimum_particle_count))
    check("未擦: 中心格仍可能", list(res.possible_film_cells) == [d], str(res.possible_film_cells))
    check("未擦: 无确定格", res.certain_film_cells == (), str(res.certain_film_cells))

    sc_w = scenario_from_cell_lists(spec, wipe=[d], geom=g5)
    res_w = solve_scenario(sc_w)
    check("擦后可见: min=1", res_w.minimum_particle_count == 1, str(res_w.minimum_particle_count))
    check("擦后可见: 中心格确定有底片灰", list(res_w.certain_film_cells) == [d],
          str(res_w.certain_film_cells))
    check("擦后可见: possible 为空", res_w.possible_film_cells == ())


def test_contradiction() -> None:
    print("[5] 矛盾扫图识别")
    spec = [
        ("pre", 0, S1_CELLS),
        ("post", 90, S2_CELLS),
        ("post", 180, S3_CELLS),
        ("pre", 270, S4_CELLS),
        ("post", 0, S5_CELLS + [(0, 0)]),  # 多出无人能解释的 (0,0)
    ]
    sc = scenario_from_cell_lists(spec, wipe=WIPE_CELLS)
    res = solve_scenario(sc)
    check("判定不可行", res.feasible is False)
    check("冲突定位到第 5 张图 (0,0)",
          len(res.conflicts) >= 1 and res.conflicts[0]["cell"] == [0, 0]
          and res.conflicts[0]["scan_index"] == 5,
          str(res.conflicts[:1]))


# ---------------------------------------------------------------- brute force cross-check

def brute_force_review(sc: Scenario) -> Dict[Tuple[int, int], str]:
    """枚举候选子集，求全部最优覆盖，返回每个底片格的状态。"""
    candidates, clause_index, conflicts = build_candidates(sc)
    if conflicts:
        return {home: "infeasible" for home in sc.baseline_cells}
    n_clauses = len(clause_index)
    all_mask = (1 << n_clauses) - 1
    n = len(candidates)
    best = n + 1
    best_masks: List[int] = []
    for sub in range(1 << n):
        covered = 0
        cnt = 0
        for i in range(n):
            if sub & (1 << i):
                covered |= candidates[i].covers
                cnt += 1
        if covered == all_mask:
            if cnt < best:
                best = cnt
                best_masks = [sub]
            elif cnt == best:
                best_masks.append(sub)
    status: Dict[Tuple[int, int], str] = {}
    film_idx_by_home: Dict[Tuple[int, int], int] = {}
    for i, c in enumerate(candidates):
        if c.kind == "film":
            film_idx_by_home[c.home] = i
    for home in sc.baseline_cells:
        fi = film_idx_by_home.get(home)
        if fi is None:
            status[home] = "clean"
            continue
        all_have = all(m & (1 << fi) for m in best_masks)
        any_have = any(m & (1 << fi) for m in best_masks)
        status[home] = "certain" if all_have else ("possible" if any_have else "clean")
    return status


def test_random_crosscheck() -> None:
    print("[6] 随机场景：求解器 vs 暴力枚举")
    rng = random.Random(20261207)
    g = geom_6()
    angles = [0, 90, 180, 270]
    checked = 0
    for trial in range(240):
        m = rng.randint(1, 6)  # 首扫格数 -> 候选 <= 2m <= 12
        # 从 6x6 网格随机抽首扫格
        pool = [(i, j) for i in range(6) for j in range(6)]
        base = rng.sample(pool, m)
        wipe = rng.sample(pool, rng.randint(0, 3)) if rng.random() < 0.5 else []
        n_scans = rng.randint(1, 5)
        spec: List[Tuple[str, int, List[Tuple[int, int]]]] = []
        # 首扫固定 pre/0，观测格就是 base（可能再随机加点？保持 base 即首扫全部）
        spec.append(("pre", 0, list(base)))
        for k in range(n_scans - 1):
            phase = rng.choice(["pre", "post"])
            rot = rng.choice(angles)
            # 随机观测集合：以旋转轨迹/常数为灵感生成随机格，保证结构多样
            cells = rng.sample(pool, rng.randint(1, 8))
            spec.append((phase, rot, cells))
        sc = scenario_from_cell_lists(spec, wipe=wipe, geom=g)
        res = solve_scenario(sc)
        brute_status = brute_force_review(sc)
        if not res.feasible:
            # 暴力也应发现无解（conflicts 路径）
            bf_infeasible = all(v == "infeasible" for v in brute_status.values())
            check(f"random#{trial} 双方均判矛盾", bf_infeasible)
            checked += 1
            continue
        solver_status = {c: "certain" for c in res.certain_film_cells}
        solver_status.update({c: "possible" for c in res.possible_film_cells})
        solver_status.update({c: "clean" for c in res.clean_film_cells})
        mismatch = [h for h in base if solver_status.get(h) != brute_status.get(h)]
        check(f"random#{trial} 分类一致 min={res.minimum_particle_count}",
              not mismatch and res.minimum_particle_count is not None,
              f"mismatch={mismatch} solver={solver_status} brute={brute_status}")
        checked += 1
    print(f"    随机对照场景数: {checked}")


def test_demo_payload_shape() -> None:
    print("[7] 演示载荷可被几何模块解释且点数合规")
    req = DEMO_REQUEST
    assert req["cell_size"] == 10.0
    assert len(req["scans"][0]["points"]) == len(S1_CELLS) == 10 <= 12
    total_points = sum(len(s["points"]) for s in req["scans"])
    print(f"    演示载荷 {len(req['scans'])} 张图，共 {total_points} 个点坐标")
    check("首扫 10 点 <= 12", len(req["scans"][0]["points"]) <= 12)


def main() -> int:
    tests = [
        test_geometry,
        test_demo,
        test_deterministic_subsystem,
        test_center_ambiguity,
        test_contradiction,
        test_random_crosscheck,
        test_demo_payload_shape,
    ]
    for t in tests:
        t()
    print("\n" + "=" * 60)
    print(f"SELF-TEST RESULT: {PASS} passed, {FAIL} failed")
    if FAIL:
        print("FAILURES:")
        for f in FAILURES:
            print(" -", f)
        return 1
    print("ALL KEY FUNCTION TESTS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
