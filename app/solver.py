"""灰点复核的约束求解器（纯 Python，无 Web/DB 依赖，便于独立自测）。

模型（与 README 的形式化描述一致）
----------------------------------
* 一张扫图 ``k`` 给出全部灰点，量化到玻璃格后得到观测格集合 ``O_k``；
  同格只显一点，所以每张图按“格集合”约束。
* 首扫为擦前 0°，其观测格集合 ``B`` 同时定义底片坐标域：0° 时底片格与
  玻璃格同号。任何原始灰粒在首扫中都可见，因此候选灰粒的“原格”必在
  ``B`` 中，每个原格至多有两个候选：
    - ``F_h``：底片灰粒，位于底片格 ``h``，在扫图 k 中投影到
      ``R_{theta_k}(h)``（随片转）；
    - ``G_h``：玻璃灰粒，位于玻璃格 ``h``，每张图都在 ``h``；
      但若该格被擦且扫图为擦后，则该灰粒在这张图中不可见。
* 候选若会在某张扫图中投影到未观测格，就会产生“未报告的灰点”，直接
  判为不可行候选。
* 一致性 = 选出的候选在每张图中的投影格并集恰好等于 ``O_k``：
  每个观测 ``(k, c)`` 是一条必须被某个候选覆盖的子句；候选覆盖它在
  各扫图中投到的全部观测子句。
* 目标：候选数（= 原始灰粒数）最少。
* 对每个底片格 ``h``：
    - 若所有最优布置都含 ``F_h`` -> 确定有灰；
    - 若存在最优布置含 ``F_h``（但并非全部）-> 仍可能有灰；
    - 否则 -> 最小布置中该格无灰（clean，仅作附加输出）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from .geometry import Cell, Geometry

CellT = Cell


@dataclass(frozen=True)
class ScanData:
    seq: int
    phase: str                 # "pre" | "post"
    rotation: int              # 0/90/180/270，底片相对玻璃顺时针转角
    cells: frozenset[CellT]
    points: Tuple[Tuple[float, float], ...] = ()
    label: Optional[str] = None
    client_id: Optional[str] = None
    cell_order: Tuple[CellT, ...] = ()  # 按输入点顺序的格号（首扫底片坐标域用）


@dataclass(frozen=True)
class Scenario:
    geom: Geometry
    scans: Tuple[ScanData, ...]
    baseline_index: int
    baseline_cells: Tuple[CellT, ...]   # 有序、去重的首扫格 B（底片坐标域）
    wiped: frozenset = frozenset()      # 擦过的玻璃格


@dataclass(frozen=True)
class Candidate:
    cid: str                 # "F3" / "G0"
    kind: str                # "film" / "glass"
    home: CellT
    home_index: int
    footprints: Tuple[Optional[CellT], ...]  # 每张扫图的投影格；None=擦后不可见
    covers: int              # 覆盖的观测子句位集


@dataclass
class MinCover:
    count: int
    mask: int                # 选中候选的位集（候选下标）
    candidate_order: Tuple[int, ...]


class ConflictError(Exception):
    """整组扫图无法由任何灰粒布置解释。"""

    def __init__(self, conflicts: List[Dict]):
        self.conflicts = conflicts
        super().__init__(f"{len(conflicts)} 个观测无法解释")


# ---------------------------------------------------------------------------
# 最小集合覆盖（带 include/exclude 约束，用于逐格判定）
# ---------------------------------------------------------------------------

def _greedy_cover(
    covers: Sequence[int],
    clause_count: int,
    all_clauses: int,
    allowed: Sequence[int],
    init_covered: int,
    init_count: int,
    init_mask: int,
) -> Optional[MinCover]:
    """贪心构造一个可行覆盖，作为分支限界的初始上界。"""
    covered = init_covered
    count = init_count
    mask = init_mask
    remaining = all_clauses ^ covered if covered & all_clauses == covered else all_clauses & ~covered

    # 贪心构造可行覆盖作为初始上界：把“候选 -> 子句位集”转置为“子句 -> 候选”
    clause_to_cands: List[List[int]] = [[] for _ in range(clause_count)]
    for cand_idx in allowed:
        cmask = covers[cand_idx]
        bits = cmask
        while bits:
            lsb = bits & -bits
            clause = lsb.bit_length() - 1
            clause_to_cands[clause].append(cand_idx)
            bits -= lsb

    while covered != all_clauses:
        rem = all_clauses & ~covered
        # 选覆盖候选数最少的未覆盖子句（MRV）
        target_clause = -1
        options: Optional[List[int]] = None
        b = rem
        while b:
            lsb = b & -b
            ci = lsb.bit_length() - 1
            opts = [c for c in clause_to_cands[ci] if not (mask & (1 << c))]
            if options is None or len(opts) < len(options):
                target_clause = ci
                options = opts
                if not options:
                    return None
            b -= lsb
        assert target_clause >= 0 and options
        # 选新增覆盖最多的候选
        best_cand = max(options, key=lambda c: (covers[c] & ~covered).bit_count())
        covered |= covers[best_cand]
        mask |= 1 << best_cand
        count += 1
    return MinCover(count=count, mask=mask, candidate_order=tuple(
        i for i in range(len(covers)) if mask & (1 << i)
    ))


def minimum_cover(
    candidates: Sequence[Candidate],
    clause_count: int,
    *,
    include: Sequence[int] = (),
    exclude: Sequence[int] = (),
) -> Optional[MinCover]:
    """求最小候选覆盖；可强制包含/排除某些候选（下标为 candidates 下标）。

    返回 ``None`` 表示在约束下无可行覆盖。
    """
    n = len(candidates)
    all_clauses = (1 << clause_count) - 1
    exclude_set = set(exclude)
    include_set = set(include)
    if include_set & exclude_set:
        raise ValueError("同一候选不能同时 include 与 exclude")

    covers = [c.covers for c in candidates]
    allowed = [i for i in range(n) if i not in exclude_set]

    init_covered = 0
    init_mask = 0
    for i in include_set:
        if i in exclude_set:
            return None
        init_covered |= covers[i]
        init_mask |= 1 << i
    init_count = len(include_set)

    greedy = _greedy_cover(
        covers, clause_count, all_clauses, allowed,
        init_covered, init_count, init_mask,
    )
    if greedy is None:
        return None

    best_count = greedy.count
    best_mask = greedy.mask

    # 子句冲突位集：与某子句共享过候选的所有子句（用于装填下界）
    clause_to_cands: List[List[int]] = [[] for _ in range(clause_count)]
    for ci in allowed:
        bits = covers[ci]
        while bits:
            lsb = bits & -bits
            clause = lsb.bit_length() - 1
            clause_to_cands[clause].append(ci)
            bits -= lsb
    share: List[int] = [0] * clause_count
    for cl in range(clause_count):
        sm = 0
        for cand_idx in clause_to_cands[cl]:
            sm |= covers[cand_idx]
        share[cl] = sm

    allowed_set = set(allowed)

    def packing_lb(rem: int) -> int:
        """贪心取一组互斥子句：任何候选至多覆盖其中一个 -> 至少还要这么多候选。"""
        lb = 0
        r = rem
        while r:
            lsb = r & -r
            cl = lsb.bit_length() - 1
            lb += 1
            r &= ~share[cl]
        return lb

    sys_recursion = 0

    def dfs(covered: int, count: int, mask: int) -> None:
        nonlocal best_count, best_mask, sys_recursion
        sys_recursion += 1
        if covered == all_clauses:
            if count < best_count:
                best_count = count
                best_mask = mask
            return
        if count >= best_count:
            return
        rem = all_clauses & ~covered
        lb = packing_lb(rem)
        if count + lb >= best_count:
            return

        # MRV：选可行覆盖候选最少的未覆盖子句
        target_opts: Optional[List[int]] = None
        b = rem
        while b:
            lsb = b & -b
            cl = lsb.bit_length() - 1
            opts = [
                ci for ci in clause_to_cands[cl]
                if ci in allowed_set and not (mask & (1 << ci))
            ]
            if not opts:
                return  # 该子句无法覆盖，此分支死路
            if target_opts is None or len(opts) < len(target_opts):
                target_opts = opts
            b -= lsb
        assert target_opts
        # 分支顺序：新增覆盖多的先试，尽早拿到更优上界
        target_opts.sort(key=lambda ci: -(covers[ci] & ~covered).bit_count())
        for ci in target_opts:
            dfs(covered | covers[ci], count + 1, mask | (1 << ci))

    dfs(init_covered, init_count, init_mask)

    order = tuple(i for i in range(n) if best_mask & (1 << i))
    return MinCover(count=best_count, mask=best_mask, candidate_order=order)


# ---------------------------------------------------------------------------
# 场景建模与求解
# ---------------------------------------------------------------------------

@dataclass
class ReviewResult:
    feasible: bool
    minimum_particle_count: Optional[int] = None
    baseline_cells: Tuple[CellT, ...] = ()
    certain_film_cells: Tuple[CellT, ...] = ()
    possible_film_cells: Tuple[CellT, ...] = ()
    clean_film_cells: Tuple[CellT, ...] = ()
    representative_mask: int = 0
    candidates: Tuple[Candidate, ...] = ()
    conflicts: Tuple[Dict, ...] = ()
    clause_count: int = 0

    def film_status(self, cell: CellT) -> str:
        if cell in self.certain_film_cells:
            return "certain"
        if cell in self.possible_film_cells:
            return "possible"
        return "clean"


def build_candidates(sc: Scenario) -> Tuple[List[Candidate], Dict[Tuple[int, CellT], int], List[Dict]]:
    """构造候选并建立子句索引；返回候选、子句键->下标、矛盾列表。"""
    clause_index: Dict[Tuple[int, CellT], int] = {}
    clause_keys: List[Tuple[int, CellT]] = []
    for ki, scan in enumerate(sc.scans):
        for cell in sorted(scan.cells):
            key = (ki, cell)
            if key not in clause_index:
                clause_index[key] = len(clause_keys)
                clause_keys.append(key)

    candidates: List[Candidate] = []
    for hi, home in enumerate(sc.baseline_cells):
        # 底片候选 F_h
        fps: List[Optional[CellT]] = []
        film_ok = True
        for ki, scan in enumerate(sc.scans):
            proj = sc.geom.film_cell_to_glass_cell(home, scan.rotation)
            fps.append(proj)
            if proj not in scan.cells:
                film_ok = False
        if film_ok:
            covers = 0
            for ki, proj in enumerate(fps):
                covers |= 1 << clause_index[(ki, proj)]
            candidates.append(Candidate(
                cid=f"F{hi}", kind="film", home=home, home_index=hi,
                footprints=tuple(fps), covers=covers,
            ))

        # 玻璃候选 G_h
        gfps: List[Optional[CellT]] = []
        glass_ok = True
        for ki, scan in enumerate(sc.scans):
            if scan.phase == "post" and home in sc.wiped:
                gfps.append(None)  # 已擦，擦后图中无此玻璃灰
            else:
                gfps.append(home)
                if home not in scan.cells:
                    glass_ok = False
        if glass_ok:
            covers = 0
            for ki, fp in enumerate(gfps):
                if fp is not None:
                    covers |= 1 << clause_index[(ki, fp)]
            candidates.append(Candidate(
                cid=f"G{hi}", kind="glass", home=home, home_index=hi,
                footprints=tuple(gfps), covers=covers,
            ))

    # 找没有任何候选能覆盖的观测子句 -> 矛盾
    coverers: List[List[int]] = [[] for _ in clause_keys]
    for ci, cand in enumerate(candidates):
        bits = cand.covers
        while bits:
            lsb = bits & -bits
            clause = lsb.bit_length() - 1
            coverers[clause].append(ci)
            bits -= lsb

    conflicts: List[Dict] = []
    for ci, key in enumerate(clause_keys):
        if not coverers[ci]:
            ki, cell = key
            scan = sc.scans[ki]
            conflicts.append({
                "scan_index": ki + 1,
                "scan_label": scan.label or scan.client_id or f"scan-{ki + 1}",
                "phase": scan.phase,
                "rotation": scan.rotation,
                "cell": [cell[0], cell[1]],
                "reason": "NO_CANDIDATE_COVERS_CELL",
                "message": (
                    f"第 {ki + 1} 张扫图（{scan.phase}，顺时针 {scan.rotation}°）"
                    f"的格 {cell} 无法由任何随片灰或固定玻璃灰解释"
                ),
            })
    return candidates, clause_index, conflicts


def solve_scenario(sc: Scenario) -> ReviewResult:
    candidates, _clause_index, conflicts = build_candidates(sc)
    clause_count = sum(len(s.cells) for s in sc.scans)
    # 注意：子句按 (scan,cell) 去重后数量应等于各图格数之和（同一图内格唯一）
    if conflicts:
        return ReviewResult(
            feasible=False,
            baseline_cells=sc.baseline_cells,
            candidates=tuple(candidates),
            conflicts=tuple(conflicts),
            clause_count=clause_count,
        )

    global_best = minimum_cover(candidates, clause_count)
    if global_best is None:
        # 理论上 conflicts 已覆盖零覆盖子句；这里兜底
        return ReviewResult(
            feasible=False,
            baseline_cells=sc.baseline_cells,
            candidates=tuple(candidates),
            conflicts=({
                "scan_index": 0, "cell": None,
                "reason": "NO_FEASIBLE_COVER", "message": "候选集合无法覆盖全部扫图",
            },),
            clause_count=clause_count,
        )

    best_count = global_best.count

    # 每个底片格对应唯一一个 F_h 候选（若该候选不可行则不存在）
    film_cand_by_home: Dict[CellT, int] = {}
    for ci, cand in enumerate(candidates):
        if cand.kind == "film":
            film_cand_by_home[cand.home] = ci

    certain: List[CellT] = []
    possible: List[CellT] = []
    clean: List[CellT] = []

    for home in sc.baseline_cells:
        fi = film_cand_by_home.get(home)
        if fi is None:
            clean.append(home)
            continue
        without = minimum_cover(candidates, clause_count, exclude=(fi,))
        forced = without is None or without.count > best_count
        with_f = minimum_cover(candidates, clause_count, include=(fi,))
        achievable = with_f is not None and with_f.count == best_count
        if forced:
            certain.append(home)
        elif achievable:
            possible.append(home)
        else:
            clean.append(home)

    return ReviewResult(
        feasible=True,
        minimum_particle_count=best_count,
        baseline_cells=sc.baseline_cells,
        certain_film_cells=tuple(sorted(certain)),
        possible_film_cells=tuple(sorted(possible)),
        clean_film_cells=tuple(sorted(clean)),
        representative_mask=global_best.mask,
        candidates=tuple(candidates),
        clause_count=clause_count,
    )
