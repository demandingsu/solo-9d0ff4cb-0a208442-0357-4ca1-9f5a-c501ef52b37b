"""坐标与方格几何。

约定（可在请求中覆盖，默认与扫描仪图像一致）：

* 输入点坐标 ``(x, y)`` 与 ``cell_size`` 同单位；方格为半开区间
  ``C(i, j) = [i*scale, (i+1)*scale) × [j*scale, (j+1)*scale)``，
  格子编号用 ``floor`` 得到（负坐标也成立）。
* ``y_axis="down"``（默认）表示 x 向右、y 向下的图像坐标，“顺时针”按
  肉眼所见方向定义；``y_axis="up"`` 表示数学坐标（y 向上）。
* 旋转中心 ``center`` 与输入点同单位。未显式给出时，若提供
  ``grid_cols/grid_rows``，中心取网格中心
  ``(cols*scale/2, rows*scale/2)``；否则取原点 ``(0, 0)``
  （即调用方已把坐标平移到以扫描中心为原点）。
* ``point_unit="cells"`` 时输入数值本身就是格号，内部 ``scale=1``。

底片坐标以擦前 0° 首扫为基准：0° 时底片格与玻璃格编号一一对应。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable, Optional, Sequence, Tuple

Cell = Tuple[int, int]
XY = Tuple[float, float]

ANGLES: Tuple[int, ...] = (0, 90, 180, 270)
PHASES: Tuple[str, ...] = ("pre", "post")


def as_cell_pair(value: Sequence[float]) -> Cell:
    """把一对数值规整为整数格号；非整数显式格号直接报错。"""
    if len(value) != 2:
        raise ValueError(f"格号必须是两个数，收到 {value!r}")
    ix, iy = value
    if not (float(ix).is_integer() and float(iy).is_integer()):
        raise ValueError(f"显式格号必须是整数，收到 {value!r}")
    return int(ix), int(iy)


def quantize_point(point: Sequence[float], scale: float, *, eps: float = 0.0) -> Cell:
    """把连续坐标量化为格号。``eps`` 仅用于旋转后格心落点的浮点抵消。"""
    x, y = float(point[0]), float(point[1])
    if scale <= 0:
        raise ValueError("方格尺寸必须为正数")
    return (
        math.floor(x / scale + eps),
        math.floor(y / scale + eps),
    )


def rotate_cw(point: XY, angle_deg: int, center: XY, y_axis: str = "down") -> XY:
    """把点绕 ``center`` 顺时针旋转 ``angle_deg``（仅 90° 倍数）。"""
    angle = int(angle_deg) % 360
    x, y = point
    cx, cy = center
    dx, dy = x - cx, y - cy

    if y_axis == "down":
        # 图像坐标（y 向下）：肉眼顺时针 90° 时 上(0,-r) -> 右(r,0)
        if angle == 0:
            rx, ry = dx, dy
        elif angle == 90:
            rx, ry = -dy, dx
        elif angle == 180:
            rx, ry = -dx, -dy
        else:  # 270
            rx, ry = dy, -dx
    elif y_axis == "up":
        # 数学坐标（y 向上）：肉眼顺时针 90° 时 上(0,r) -> 右(r,0)
        if angle == 0:
            rx, ry = dx, dy
        elif angle == 90:
            rx, ry = dy, -dx
        elif angle == 180:
            rx, ry = -dx, -dy
        else:  # 270
            rx, ry = -dy, dx
    else:
        raise ValueError(f"未知 y_axis={y_axis!r}，只支持 'down'/'up'")

    return cx + rx, cy + ry


@dataclass(frozen=True)
class Geometry:
    cell_size: float          # 题面“方格尺寸”，始终为原始长度单位
    scale: float              # 每个格子在输入坐标数值中的跨度
    center: XY                # 旋转中心（输入坐标单位）
    y_axis: str = "down"
    point_unit: str = "units"

    def point_to_cell(self, point: Sequence[float]) -> Cell:
        return quantize_point(point, self.scale)

    def cell_center(self, cell: Cell) -> XY:
        """格心在输入坐标单位下的位置。"""
        i, j = cell
        return ((i + 0.5) * self.scale, (j + 0.5) * self.scale)

    def cell_bounds(self, cell: Cell) -> Tuple[XY, XY]:
        i, j = cell
        return (
            (i * self.scale, j * self.scale),
            ((i + 1) * self.scale, (j + 1) * self.scale),
        )

    def film_cell_to_glass_cell(self, film_cell: Cell, angle_deg: int) -> Cell:
        """底片格在某旋转角度扫图中对应的玻璃/扫描格号。

        对格心做连续旋转后再量化；90° 倍数且网格与中心对齐时，结果与
        整数格旋转置换完全一致。加 1e-9 的相对容差抵消浮点误差。
        """
        q = self.cell_center(film_cell)
        rq = rotate_cw(q, angle_deg, self.center, self.y_axis)
        return quantize_point(rq, self.scale, eps=1e-9)

    def film_cell_physical_center(self, film_cell: Cell) -> XY:
        """格心在题面长度单位（cell_size 单位）下的坐标。"""
        i, j = film_cell
        return ((i + 0.5) * self.cell_size, (j + 0.5) * self.cell_size)


def resolve_center(
    cell_size: float,
    point_unit: str,
    center: Optional[Sequence[float]],
    grid_cols: Optional[int],
    grid_rows: Optional[int],
) -> XY:
    scale = cell_size if point_unit == "units" else 1.0
    if center is not None:
        if len(center) != 2:
            raise ValueError("center 必须是 [cx, cy]")
        return float(center[0]), float(center[1])
    if grid_cols is not None and grid_rows is not None:
        if grid_cols < 1 or grid_rows < 1:
            raise ValueError("grid_cols/grid_rows 必须为正整数")
        return grid_cols * scale / 2.0, grid_rows * scale / 2.0
    return 0.0, 0.0
