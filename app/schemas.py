"""FastAPI 请求/响应模型。

接口对输入形式尽量宽容：灰点用 ``[x, y]`` 坐标对；擦拭格既可以直接给
整数格号 ``wipe.cells``，也可以给坐标 ``wipe.points``（按 cell_size 量化）。
"""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Phase = Literal["pre", "post"]
Angle = Literal[0, 90, 180, 270]
YAxis = Literal["down", "up"]
PointUnit = Literal["units", "cells"]


def _validate_points(points: list[list[float]]) -> list[list[float]]:
    for p in points:
        if len(p) != 2:
            raise ValueError(f"每个灰点必须是 [x, y] 两个数，收到 {p!r}")
        if not all(isinstance(v, (int, float)) for v in p):
            raise ValueError(f"灰点坐标必须是数字，收到 {p!r}")
    return points


class GeometryFields(BaseModel):
    """方格与坐标约定。"""

    cell_size: float = Field(..., gt=0, description="方格边长（与点坐标同单位）")
    point_unit: PointUnit = Field(
        "units",
        description="点坐标单位：units=与 cell_size 同单位的长度坐标（默认）；cells=数值本身即格号",
    )
    y_axis: YAxis = Field(
        "down",
        description="坐标轴方向：down=图像坐标 y 向下（默认，顺时针按肉眼）；up=数学坐标 y 向上",
    )
    center: Optional[list[float]] = Field(
        None, description="旋转中心 [cx, cy]，与点坐标同单位；缺省时按 grid 或原点",
    )
    grid_cols: Optional[int] = Field(None, ge=1, description="网格列数（可选，用于推导中心）")
    grid_rows: Optional[int] = Field(None, ge=1, description="网格行数（可选，用于推导中心）")

    @model_validator(mode="after")
    def _check_geometry(self) -> "GeometryFields":
        if self.center is not None and len(self.center) != 2:
            raise ValueError("center 必须是 [cx, cy]")
        if (self.grid_cols is None) != (self.grid_rows is None):
            raise ValueError("grid_cols 与 grid_rows 必须同时提供")
        return self


class OptionalGeometryFields(BaseModel):
    """增量写入时几何字段可缺省（首次写入自动建案时再要求 cell_size）。"""

    cell_size: Optional[float] = Field(None, gt=0)
    point_unit: PointUnit = "units"
    y_axis: YAxis = "down"
    center: Optional[list[float]] = None
    grid_cols: Optional[int] = Field(None, ge=1)
    grid_rows: Optional[int] = Field(None, ge=1)

    @model_validator(mode="after")
    def _check_geometry(self) -> "OptionalGeometryFields":
        if self.center is not None and len(self.center) != 2:
            raise ValueError("center 必须是 [cx, cy]")
        if (self.grid_cols is None) != (self.grid_rows is None):
            raise ValueError("grid_cols 与 grid_rows 必须同时提供")
        return self


class ScanInput(BaseModel):
    """一张扫图（扫图记录）。"""

    phase: Phase = Field(..., description="擦前 pre / 擦后 post")
    rotation: Angle = Field(..., description="底片相对玻璃绕中心顺时针转角（度）")
    points: list[list[float]] = Field(
        default_factory=list, description="本次扫到的全部灰点坐标 [[x,y], ...]"
    )
    coords: Optional[list[list[float]]] = Field(
        None, description="points 的常见别名"
    )
    coordinates: Optional[list[list[float]]] = Field(
        None, description="points 的常见别名"
    )
    label: Optional[str] = Field(None, description="可读标签，如 '首扫' / '复扫2'")
    id: Optional[str] = Field(None, description="调用方给的扫图标识（可选）")

    @field_validator("points", "coords", "coordinates")
    @classmethod
    def _check_points(cls, v: Optional[list[list[float]]]) -> Optional[list[list[float]]]:
        if v is not None:
            return _validate_points(v)
        return v

    @model_validator(mode="after")
    def _merge_aliases(self) -> "ScanInput":
        if not self.points:
            merged = list(self.coords or []) + list(self.coordinates or [])
            if merged:
                self.points = merged
        return self


class ScanIngest(ScanInput, OptionalGeometryFields):
    """状态化接口追加一张扫图，可携带几何约定。"""


class WipeInput(BaseModel):
    """一次玻璃擦拭记录：擦过的玻璃格（格号）或擦过的坐标点。"""

    model_config = ConfigDict(extra="ignore")

    cells: Optional[list[list[float]]] = Field(
        None, description="擦过的玻璃格号 [[i,j], ...]（整数格坐标，玻璃/扫描坐标系）",
    )
    wiped_cells: Optional[list[list[float]]] = Field(None, description="cells 的别名")
    wipe_cells: Optional[list[list[float]]] = Field(None, description="cells 的别名")
    points: Optional[list[list[float]]] = Field(
        None, description="擦过的坐标点 [[x,y], ...]，按 cell_size 量化为玻璃格",
    )
    coordinates: Optional[list[list[float]]] = Field(
        None, description="points 的别名",
    )
    note: Optional[str] = Field(None, description="擦拭备注")

    @field_validator("cells", "wiped_cells", "wipe_cells", "points", "coordinates")
    @classmethod
    def _check_pairs(cls, v: Optional[list[list[float]]]) -> Optional[list[list[float]]]:
        if v is not None:
            _validate_points(v)
        return v

    def explicit_cell_pairs(self) -> list[list[float]]:
        return list(self.cells or []) + list(self.wiped_cells or []) + list(self.wipe_cells or [])

    def raw_coordinate_points(self) -> list[list[float]]:
        return list(self.points or []) + list(self.coordinates or [])


class WipeIngest(WipeInput, OptionalGeometryFields):
    """状态化接口记录擦拭，可携带几何约定。"""


class CaseConfigPut(GeometryFields):
    """初始化/更新一个复核案件的方格几何。"""


class AnalyzeRequest(GeometryFields):
    """无状态复核 / 整案提交的完整输入。"""

    scans: list[ScanInput] = Field(..., min_length=1, description="全部扫图（含擦前 0° 首扫）")
    wipe: Optional[WipeInput] = Field(None, description="一次玻璃擦拭；可省略")
    wiped_cells: Optional[list[list[float]]] = Field(
        None, description="wipe.cells 的顶层快捷别名",
    )
    wipe_cells: Optional[list[list[float]]] = Field(
        None, description="wiped_cells 的别名",
    )
    include_arrangement: bool = Field(
        True, description="是否返回一个达到最少灰粒数的代表性布置明细",
    )

    def top_level_wipe_cells(self) -> list[list[float]]:
        return list(self.wiped_cells or []) + list(self.wipe_cells or [])


class ReviewResponse(BaseModel):
    """复核结论（JSON 安全、字段命名兼顾题意与常见断言）。"""

    ok: bool = True
    case_id: Optional[str] = None
    feasible: bool
    message: Optional[str] = None

    cell_size: float
    point_unit: str
    y_axis: str
    center: list[float]
    baseline_scan: dict[str, Any]

    minimum_particle_count: Optional[int]
    baseline_cell_count: int
    candidate_count: int
    clause_count: int

    # 题面要求的两类底片格（格号 [i,j]，按底片 0° 坐标）
    certain_film_cells: list[list[int]]
    possible_film_cells: list[list[int]]
    clean_film_cells: list[list[int]]

    # 便于不同测试习惯的别名
    certain_cells: list[list[int]]
    possible_cells: list[list[int]]
    certain: list[list[int]] = Field(default_factory=list)
    possible: list[list[int]] = Field(default_factory=list)

    # 与输入同单位的格心坐标
    certain_film_coordinates: list[list[float]]
    possible_film_coordinates: list[list[float]]
    clean_film_coordinates: list[list[float]]

    wiped_glass_cells: list[list[int]]
    scan_summaries: list[dict[str, Any]]
    arrangement: Optional[dict[str, Any]] = None
    snapshot_id: Optional[int] = None


class ScanRecord(BaseModel):
    id: int
    case_id: str
    seq: int
    phase: str
    rotation: int
    label: Optional[str]
    points: list[list[float]]
    cells: list[list[int]]
    created_at: str


class WipeRecord(BaseModel):
    case_id: str
    cells: list[list[int]]
    note: Optional[str]
    created_at: str
    updated_at: Optional[str] = None
