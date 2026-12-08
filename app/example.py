"""内置演示场景（/docs 与 scripts/demo_flow.py 使用）。

坐标约定：6×6 方格、cell_size=10、图像坐标 y 向下、旋转中心 (30,30)
（即网格中心）。点坐标一律取格心 ``((i+0.5)*10, (j+0.5)*10)``。

场景构造（真实布置，供与求解结果对照）：

* 底片灰粒 3 颗：A=(1,1)、B=(4,2)、C=(2,4)，随片在 0/90/180/270 下
  的投影轨迹互不相同，全部扫图足以把它们锁定为“确定有灰”。
* 玻璃灰粒 3 颗：X=(5,5)、Z=(3,3) 不擦，每张图都在原格；
  Y=(0,5) 落在擦拭条 W={(0,5),(0,4),(0,3)} 内，擦后图不再出现。
* 旋转轨道闭环 Q={(0,1),(4,0),(5,4),(1,5)} 关于 90° 旋转自闭合，且
  与上述所有轨迹不相交。每张扫图都出现完整 Q 四格，于是 Q 这 4 个
  首扫格存在两个同属最少粒数（10 颗）的布置：整组都是玻璃灰（G_Q）
  或整组都是底片灰（F_Q），因此 Q 中 4 个底片格“仍可能有灰”，
  但没有一个被所有最优布置强制。
* S4 是擦前 270° 图，却在 S2/S3 擦后图之后才“迟到”提交；其 phase
  仍为 pre，照常计入约束（演示迟到擦前图）。

另提供一张矛盾复扫 S6（擦后 0°，多出无人能解释的 (0,0) 格），
用于演示“矛盾扫图退回、原结论与擦拭记录保留”。
"""

from __future__ import annotations

from typing import Any, Dict, List

CELL_SIZE = 10.0
CENTER = [30.0, 30.0]
GRID_COLS = 6
GRID_ROWS = 6

# 关键格
A = (1, 1)
B = (4, 2)
C = (2, 4)
X = (5, 5)   # 固定玻璃灰（不擦）
Z = (3, 3)   # 固定玻璃灰（不擦）
Y = (0, 5)   # 玻璃灰，位于擦拭格
Q: List[tuple[int, int]] = [(0, 1), (4, 0), (5, 4), (1, 5)]
WIPE_CELLS = [(0, 5), (0, 4), (0, 3)]

# 各扫图观测格（已按物理构造核对旋转映射 R90(i,j)=(5-j, i)）
S1_CELLS = [A, B, C, X, Z, Y, *Q]                                   # 擦前 0° 首扫，10 点
S2_CELLS = [(4, 1), (3, 4), (1, 2), X, Z, *Q]                      # 擦后 90°
S3_CELLS = [(4, 4), (1, 3), (3, 1), X, Z, *Q]                      # 擦后 180°
S4_CELLS = [(1, 4), (2, 1), (4, 3), X, Z, Y, *Q]                    # 擦前 270°（迟到）
S5_CELLS = [A, B, C, X, Z, *Q]                                      # 擦后 0°
CONFLICT_CELL = (0, 0)                                              # 矛盾复扫多出的格
S6_CELLS = [*S5_CELLS, CONFLICT_CELL]                                # 擦后 0° 矛盾图


def center_point(cell: tuple[int, int]) -> List[float]:
    i, j = cell
    return [(i + 0.5) * CELL_SIZE, (j + 0.5) * CELL_SIZE]


def points(cells: List[tuple[int, int]]) -> List[List[float]]:
    return [center_point(c) for c in cells]


DEMO_REQUEST: Dict[str, Any] = {
    "cell_size": CELL_SIZE,
    "point_unit": "units",
    "y_axis": "down",
    "center": CENTER,
    "grid_cols": GRID_COLS,
    "grid_rows": GRID_ROWS,
    "include_arrangement": True,
    "wipe": {
        "cells": [[i, j] for i, j in WIPE_CELLS],
        "note": "演示：擦拭左侧一条玻璃格",
    },
    "scans": [
        {"label": "S1 首扫(擦前0°)", "phase": "pre", "rotation": 0, "points": points(S1_CELLS)},
        {"label": "S2 复扫(擦后90°)", "phase": "post", "rotation": 90, "points": points(S2_CELLS)},
        {"label": "S3 复扫(擦后180°)", "phase": "post", "rotation": 180, "points": points(S3_CELLS)},
        {"label": "S4 迟到擦前(270°)", "phase": "pre", "rotation": 270, "points": points(S4_CELLS)},
        {"label": "S5 复扫(擦后0°)", "phase": "post", "rotation": 0, "points": points(S5_CELLS)},
    ],
}

CONFLICT_SCAN: Dict[str, Any] = {
    "label": "S6 矛盾复扫(擦后0°)",
    "phase": "post",
    "rotation": 0,
    "points": points(S6_CELLS),
}

# 由求解器 + 独立暴力枚举双重核对的期望结论（格号按字典序）
EXPECTED_RESULT: Dict[str, Any] = {
    "minimum_particle_count": 10,
    "certain_film_cells": [[1, 1], [2, 4], [4, 2]],
    "possible_film_cells": [[0, 1], [1, 5], [4, 0], [5, 4]],
    "clean_film_cells": [[0, 5], [3, 3], [5, 5]],
    "wiped_glass_cells": [[0, 3], [0, 4], [0, 5]],
}


def demo_request_with_conflict() -> Dict[str, Any]:
    """返回加入矛盾 S6 的完整请求（其余不变）。"""
    import copy

    req = copy.deepcopy(DEMO_REQUEST)
    req["scans"].append(copy.deepcopy(CONFLICT_SCAN))
    return req
