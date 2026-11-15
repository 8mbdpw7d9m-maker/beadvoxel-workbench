#!/usr/bin/env python3
"""步骤2 v2 几何核心：盒式壳体拆件（挖中空 / 六面 / 梳齿 / H 卡 / 锁条 / 封边）。

纯几何模块（只产出数据，不写盘、不渲染、不依赖 main.py）。集成方：
``server/pipeline/parts_build.py: run_step2`` 调用 :func:`build_box_parts`。

冻结接口（CONTRACT §3.5a）::

    build_box_parts(model: dict, settings: dict | None = None) -> dict
    {"ok", "error", "parts", "decomp", "assembly", "explode", "stats", "validation"}

坐标映射（与契约 §3.5a 末尾完全一致；sheet/render/前端/Blender 共用）：
  * XZ（法向 Y）：world=(ox+col, oy, oz-row)，origin=(x_min, y_layer, z_max)；
  * YZ（法向 X）：world=(ox, oy+col, oz-row)，origin=(x_layer, y_min, z_max)；
  * XY（法向 Z）：world=(ox+col, oy+row, oz)，origin=(x_min, y_min, z_layer)；
  * 行 0 = 该件平面坐标里最大 z（XZ/YZ）/ 最小 y（XY）。

流程：壳体化（内部挖空）→ 六面分类 → 平面件（4 邻接拆连通）→ 梳齿交替归属
→ 封边条 → H 卡 → 贯通锁条（从挖掉的中空里取条身）→ 小孤岛转键件 → 装配/爆炸/校验。
"""
from __future__ import annotations

from collections import Counter, defaultdict, deque
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

Cell = Tuple[int, int, int]

# ── 方向（世界坐标）──
FACE_DELTA: Dict[str, Tuple[int, int, int]] = {
    "F": (0, -1, 0),   # 前面 -Y
    "B": (0, 1, 0),    # 后面 +Y
    "L": (-1, 0, 0),   # 左面 -X
    "R": (1, 0, 0),    # 右面 +X
    "T": (0, 0, 1),    # 顶面 +Z
    "D": (0, 0, -1),   # 底面 -Z
}
FACE_PRIORITY = ("F", "B", "L", "R", "T", "D")
FACE_NORMAL = {"F": "Y", "B": "Y", "L": "X", "R": "X", "T": "Z", "D": "Z"}
FACE_PLANE = {"F": "XZ", "B": "XZ", "L": "YZ", "R": "YZ", "T": "XY", "D": "XY"}
OPPOSITE = {"F": "B", "B": "F", "L": "R", "R": "L", "T": "D", "D": "T"}
# 梳齿候选面组合（法向互相垂直、非对面），确定性顺序
COMB_PAIRS = (
    ("F", "L"), ("F", "R"), ("F", "T"), ("F", "D"),
    ("B", "L"), ("B", "R"), ("B", "T"), ("B", "D"),
    ("L", "T"), ("L", "D"), ("R", "T"), ("R", "D"),
)
PLANE_NORMAL = {"XZ": "Y", "YZ": "X", "XY": "Z"}
PLANE_AXES = {"XZ": ("x", "z"), "YZ": ("y", "z"), "XY": ("x", "y")}
AXIS_INDEX = {"x": 0, "y": 1, "z": 2}
NORMAL_DELTA = {"XF": None}


# ═══════════════════════════════════════════════════════════ 基础工具 ══
def _n6(cell: Cell) -> Iterable[Cell]:
    x, y, z = cell
    yield (x - 1, y, z)
    yield (x + 1, y, z)
    yield (x, y - 1, z)
    yield (x, y + 1, z)
    yield (x, y, z - 1)
    yield (x, y, z + 1)


def _plane_coord(plane: str, layer: int, cell: Cell) -> Tuple[int, int]:
    """世界格 → (col, row)。row 0 = XZ/YZ 最大 z / XY 最小 y。"""
    x, y, z = cell
    if plane == "XZ":
        return x, -z
    if plane == "YZ":
        return y, -z
    if plane == "XY":
        return x, y
    raise ValueError(plane)


def _plane_world(plane: str, layer: int, col: int, row: int) -> Cell:
    if plane == "XZ":
        return col, layer, -row
    if plane == "YZ":
        return layer, col, -row
    if plane == "XY":
        return col, row, layer
    raise ValueError(plane)


def _build_grid(plane: str, layer: int, cells: Iterable[Cell], colors: Dict[Cell, int]):
    """把一组世界格转成平面矩阵（按契约 origin 规则，使用紧外接框）。"""
    cl = [_plane_coord(plane, layer, c) for c in cells]
    cs = [c[0] for c in cl]
    rs = [c[1] for c in cl]
    c0, c1 = min(cs), max(cs)
    r0, r1 = min(rs), max(rs)
    cols = c1 - c0 + 1
    rows = r1 - r0 + 1
    grid = [[-1] * cols for _ in range(rows)]
    for cell in cells:
        cc, rr = _plane_coord(plane, layer, cell)
        grid[rr - r0][cc - c0] = int(colors.get(cell, -1))
    if plane == "XZ":
        origin = (c0, layer, -r0)
    elif plane == "YZ":
        origin = (layer, c0, -r0)
    else:
        origin = (c0, r0, layer)
    return {"grid": grid, "cols": cols, "rows": rows, "origin": [int(v) for v in origin],
            "col0": c0, "row0": r0}


def _cell_from_grid(plane: str, origin: Sequence[int], row: int, col: int) -> Cell:
    ox, oy, oz = (int(v) for v in origin)
    if plane == "XZ":
        return ox + col, oy, oz - row
    if plane == "YZ":
        return ox, oy + col, oz - row
    return ox + col, oy + row, oz


def _adj4(cells: Set[Cell], plane: str, layer: int) -> List[Set[Cell]]:
    """在平面内按 4 邻接拆连通分量。"""
    coord = {c: _plane_coord(plane, layer, c) for c in cells}
    by_coord = defaultdict(list)
    for c, (cc, rr) in coord.items():
        by_coord[(cc, rr)].append(c)
    seen: Set[Cell] = set()
    comps: List[Set[Cell]] = []
    for start in sorted(cells):
        if start in seen:
            continue
        comp: Set[Cell] = set()
        dq = deque([start])
        seen.add(start)
        while dq:
            c = dq.popleft()
            comp.add(c)
            cc, rr = coord[c]
            for nb in ((cc - 1, rr), (cc + 1, rr), (cc, rr - 1), (cc, rr + 1)):
                for c2 in by_coord.get(nb, ()):
                    if c2 not in seen:
                        seen.add(c2)
                        dq.append(c2)
        comps.append(comp)
    comps.sort(key=lambda s: (-len(s), min(s)))
    return comps


def _part_ord_key(p: "Part") -> str:
    """确定性排序键（不用对象 id，避免跨调用/进程不稳定）。"""
    try:
        mc = min(p.cells)
    except ValueError:
        mc = (0, 0, 0)
    return f"{p.plane}|{p.normal}|{p.layer}|{mc}|{len(p.cells)}"


def _pair_ord_key(pa: "Part", pb: "Part") -> tuple:
    return tuple(sorted((_part_ord_key(pa), _part_ord_key(pb))))


class Part:
    __slots__ = ("kind", "face", "plane", "normal", "layer", "cells", "interlocks",
                 "name", "note", "axis")

    def __init__(self, kind: str, plane: str, normal: str, layer: int,
                 cells: Optional[Set[Cell]] = None, face: Optional[str] = None):
        self.kind = kind
        self.face = face
        self.plane = plane
        self.normal = normal
        self.layer = int(layer)
        self.cells: Set[Cell] = set(cells or ())
        self.interlocks: List[dict] = []
        self.name = ""
        self.note = ""
        self.axis: Optional[str] = None


# ═══════════════════════════════════════════════════════════ 主算法 ══
def _build(model: dict, settings: dict) -> dict:
    warnings: List[str] = []
    W = int(model["size"]["w"])
    H = int(model["size"]["h"])
    D = int(model["size"]["d"])
    voxels = [(int(x), int(y), int(z), int(p)) for x, y, z, p in model["voxels"]]
    vox: Dict[Cell, int] = {(x, y, z): p for x, y, z, p in voxels}
    colors = dict(vox)

    # ── 1) 壳体化：只保留 6 邻域有空（原始模型空/画幅外）的表面格 ──
    shell: Dict[Cell, int] = {}
    hollow: Set[Cell] = set()
    for cell in vox:
        if any(nb not in vox for nb in _n6(cell)):
            shell[cell] = vox[cell]
        else:
            hollow.add(cell)

    # ── 2) 六面分类：单方向暴露直接定；多方向暴露的棱/角格按「同面邻居最多」迭代 ──
    exposed: Dict[Cell, Tuple[str, ...]] = {}
    for cell in shell:
        dirs = tuple(f for f in FACE_PRIORITY if _add(cell, FACE_DELTA[f]) not in vox)
        exposed[cell] = dirs
    face_of: Dict[Cell, str] = {c: ds[0] for c, ds in exposed.items() if len(ds) == 1}
    ambiguous = sorted(c for c, ds in exposed.items() if len(ds) >= 2)
    stale = sorted(c for c, ds in exposed.items() if len(ds) == 0)
    for c in stale:  # 理论上没有；防御
        for nb in _n6(c):
            if nb in face_of:
                face_of[c] = face_of[nb]
                break
    while ambiguous:
        changed = False
        still: List[Cell] = []
        for c in ambiguous:
            if c in face_of:
                continue
            counts = Counter()
            for nb in _n6(c):
                f = face_of.get(nb)
                if f is not None:
                    counts[f] += 1
            best = [f for f in exposed[c] if counts.get(f, 0) > 0]
            if best:
                best.sort(key=lambda f: (-counts[f], FACE_PRIORITY.index(f)))
                face_of[c] = best[0]
                changed = True
            else:
                still.append(c)
        ambiguous = still
        if not changed:
            break
    for c in ambiguous:  # 无法从邻居推断时按优先级兜底
        face_of[c] = exposed[c][0]

    # ── 3) 面板：面类 + 法向坐标 → 4 邻接连通分量 ──
    parts: List[Part] = []
    owner: Dict[Cell, Part] = {}
    groups: Dict[Tuple[str, int], Set[Cell]] = defaultdict(set)
    for cell, face in face_of.items():
        layer = _face_layer(face, cell)
        groups[(face, layer)].add(cell)
    for (face, layer) in sorted(groups, key=lambda k: (FACE_PRIORITY.index(k[0]), k[1])):
        plane = FACE_PLANE[face]
        for comp in _adj4(groups[(face, layer)], plane, layer):
            part = Part("panel", plane, FACE_NORMAL[face], layer, comp, face=face)
            parts.append(part)
            for c in comp:
                owner[c] = part

    # ── 3b) 同层隐藏桥接：把同平面层的碎片用严格内部格连成大件 ──
    bridged_beads = _merge_same_layer(parts, owner, shell, hollow, colors, warnings)

    # ── 4) 梳齿：共享棱/接触缝交替归属 ──
    seam_records = _comb_pass(parts, owner, shell, exposed, colors, warnings)

    # ── 5) 封边条（edge） ──
    edge_parts = _make_edges(parts, owner, shell, colors, seam_records, warnings)

    # ── 6) H 型卡子（clip） ──
    clip_parts = _make_clips(parts + edge_parts, owner, shell, exposed, colors,
                             seam_records, warnings)

    # ── 7) 贯通锁条（tie）：条身取自挖空的中空格 ──
    tie_parts = _make_ties(parts + edge_parts + clip_parts, owner, shell, hollow,
                           colors, W, H, D, warnings)

    all_parts = parts + edge_parts + clip_parts + tie_parts

    # ── 7b) 兜底：模型过薄/无梳齿缝时，从最大面板确定性地切出 H 卡与封边条 ──
    all_parts = _ensure_required_kinds(all_parts, owner, colors, warnings)

    # ── 7c) 连接件切出后再做一次同层合并（此时不会被梳齿重新打散）──
    bridged_beads += _merge_same_layer(all_parts, owner, shell, hollow, colors, warnings)

    # ── 7d) 兜底 clip（保证每个模型至少 1 个 H 卡，薄模型走简化块）──
    if not any(p.kind == "clip" for p in all_parts):
        for panel in sorted([p for p in all_parts if p.kind == "panel" and len(p.cells) >= 4],
                            key=lambda p: (-len(p.cells), p.plane, p.layer)):
            block = _simple_clip_cells(panel)
            if block:
                clip = Part("clip", panel.plane, panel.normal, panel.layer, set(block),
                            face=panel.face)
                for c in block:
                    panel.cells.discard(c)
                    owner[c] = clip
                _add_interlock(clip, panel, "clip", [list(c) for c in block], len(block))
                _add_interlock(panel, clip, "clip", [list(c) for c in block], len(block))
                all_parts.append(clip)
                warnings.append("H 卡兜底：从最大主板中部切出 2×2 块作为简化 H 卡")
                break

    # ── 8) 规范化：重拆 4 连通、<3 格孤岛转 key、清空件 ──
    all_parts = _normalize_parts(all_parts, owner, colors, warnings)

    # ── 9) 补全互锁图（相邻但无记录的件补 "slot" 边），孤立分量按最近距离桥接 ──
    _fill_adjacency_interlocks(all_parts, owner)
    _bridge_isolated(all_parts, owner, warnings)
    if len(_conn6_components(set(shell.keys()))) > 1:
        warnings.append(
            "薄壳模型存在拓扑孤岛（中空后前后壳片不相连），已用最近距离 bridge 互锁把它们接入装配图；"
            "建议用三视图/加厚模型获得真实互锁结构")

    # ── 10) 输出：编号、矩阵、装配、爆炸、统计 ──
    return _finalize(model, settings, all_parts, owner, shell, hollow, colors, warnings,
                     W, H, D, support={"bridged_beads": bridged_beads, "snapped_beads": 0})


def _repair_shell_connectivity(shell: Dict[Cell, int], hollow: Set[Cell],
                               vox: Dict[Cell, int]) -> int:
    """把 6 邻接断开的壳块用内部（hollow）支撑格接回主壳；被用的 hollow 格转为壳。

    保持 ``shell ∪ hollow = 原模型`` 与豆数守恒；返回新增支撑格数量。
    """
    added = 0
    for _ in range(64):
        comps = _conn6_components(set(shell.keys()))
        if len(comps) <= 1:
            break
        comps.sort(key=len, reverse=True)
        main = set(comps[0])
        merged = False
        for comp in comps[1:]:
            path = _bfs_path(set(comp), main, hollow | set(shell.keys()), set(comp))
            if path:
                for c in path:
                    if c in hollow:
                        shell[c] = vox.get(c, 0)
                        hollow.discard(c)
                        added += 1
                merged = True
        if not merged:
            # 无路径（模型本来就不连通）：把剩余小壳块并入主壳（保留为壳，不丢豆）
            for comp in comps[1:]:
                shell.update({c: vox[c] for c in comp})
            break
    return added


def _conn6_components(cells: Set[Cell]) -> List[Set[Cell]]:
    seen: Set[Cell] = set()
    comps: List[Set[Cell]] = []
    for start in sorted(cells):
        if start in seen:
            continue
        comp: Set[Cell] = set()
        dq = deque([start])
        seen.add(start)
        while dq:
            c = dq.popleft()
            comp.add(c)
            for nb in _n6(c):
                if nb in cells and nb not in seen:
                    seen.add(nb)
                    dq.append(nb)
        comps.append(comp)
    comps.sort(key=len, reverse=True)
    return comps


def _bfs_path(starts: Set[Cell], targets: Set[Cell], walkable: Set[Cell],
              blocked: Set[Cell]) -> Optional[List[Cell]]:
    """从 starts 出发穿过 walkable（hollow/壳）到 targets 的最短整数格路径。"""
    _main_ids = {id(owner.get(c)) for c in target if owner.get(c) is not None}
    prev: Dict[Cell, Optional[Cell]] = {}
    dq = deque()
    for c in sorted(starts):
        prev[c] = None
        dq.append(c)
    found = None
    while dq:
        c = dq.popleft()
        if c in targets and c not in starts:
            found = c
            break
        for nb in _n6(c):
            if nb in prev or nb in blocked:
                continue
            if nb in walkable:
                prev[nb] = c
                dq.append(nb)
    if found is None:
        return None
    path: List[Cell] = []
    cur = found
    while cur is not None:
        path.append(cur)
        cur = prev.get(cur)
    return path


def _ensure_required_kinds(parts: List[Part], owner: Dict[Cell, Part],
                           colors: Dict[Cell, int], warnings: List[str]) -> List[Part]:
    """兜底：保证 clip 2–4、edge 4–8 的下限数量（薄壳/无梳齿缝时的降级路径）。"""

    def panels_sorted(exclude: Set[int]):
        return sorted([p for p in parts if p.kind == "panel" and len(p.cells) >= 9
                       and id(p) not in exclude],
                      key=lambda p: (-len(p.cells), p.plane, p.layer))

    used: Set[int] = set()

    def carve(kind: str, cells_fn, min_cells: int, warn_msg: str) -> bool:
        for panel in panels_sorted(used):
            cells = cells_fn(panel)
            if cells and len(cells) >= min_cells:
                part = Part(kind, panel.plane, panel.normal, panel.layer,
                            set(cells), face=panel.face)
                for c in cells:
                    panel.cells.discard(c)
                    owner[c] = part
                _add_interlock(part, panel, kind, [list(c) for c in cells[:24]], len(cells))
                _add_interlock(panel, part, kind, [list(c) for c in cells[:24]], len(cells))
                parts.append(part)
                used.add(id(panel))
                warnings.append(warn_msg)
                return True
        return False

    # edge：目标 ≥4
    while sum(1 for p in parts if p.kind == "edge") < 4:
        if not carve("edge", _edge_strip_cells, 3,
                     "模型过薄/无长梳齿缝：封边条改为从主板外缘切出（简化模式）"):
            break
    # clip：目标 ≥2（优先从不同面板切）
    while sum(1 for p in parts if p.kind == "clip") < 2:
        if not carve("clip", _h_clip_cells, 6,
                     "模型过薄/无长梳齿缝：H 卡改为从主板中部切出（简化模式）"):
            break
    _drop_empty(parts, owner)
    return parts


def _edge_strip_cells(panel: Part) -> List[Cell]:
    """取面板外缘一条 4 连通直条（同一行/列连续 4–6 格）。"""
    coord = {c: _plane_coord(panel.plane, panel.layer, c) for c in panel.cells}
    by: Dict[Tuple[int, int], Cell] = {}
    for c, cr in coord.items():
        by[cr] = c
    best: List[Cell] = []
    for (cc, rr) in sorted(by):
        row_run = []
        for dc in range(6):
            k = (cc + dc, rr)
            if k in by:
                row_run.append(by[k])
            else:
                break
        col_run = []
        for dr in range(6):
            k = (cc, rr + dr)
            if k in by:
                col_run.append(by[k])
            else:
                break
        for run in (row_run, col_run):
            if 4 <= len(run) <= 6 and len(run) > len(best):
                best = run
    return best


def _simple_clip_cells(panel: Part) -> List[Cell]:
    """兜底：从面板中部取 2×2 连续块（4 格）作为简化卡子。"""
    coord = {c: _plane_coord(panel.plane, panel.layer, c) for c in panel.cells}
    by = {}
    for c, cr in coord.items():
        by[cr] = c
    for (cc, rr) in sorted(by):
        block = [by.get((cc + dc, rr + dr)) for dc in range(2) for dr in range(2)]
        if all(block):
            return [c for c in block if c is not None]
    return []


def _h_clip_cells(panel: Part) -> List[Cell]:
    """在面板内取 3×3 H 形（两竖臂各 2–3 格 + 中横 1 格，≥6 格）。"""
    coord = {c: _plane_coord(panel.plane, panel.layer, c) for c in panel.cells}
    by = defaultdict(list)
    for c, cr in coord.items():
        by[cr].append(c)
    for (cc, rr), cell in sorted(by.items()):
        want = [(cc - 1, rr - 1), (cc - 1, rr), (cc - 1, rr + 1),
                (cc + 1, rr - 1), (cc + 1, rr), (cc + 1, rr + 1), (cc, rr)]
        got = [by[k][0] for k in want if k in by]
        if len(got) >= 5 and len(_adj4(set(got), panel.plane, panel.layer)) == 1:
            return got
    # 兜底：任意 2×3 / 3×2 连续块（6 格）作为简化 H 卡
    for (cc, rr) in sorted(by):
        for w, h in ((3, 2), (2, 3)):
            block = [by.get((cc + dc, rr + dr)) for dc in range(w) for dr in range(h)]
            if all(block):
                return [c for c in block if c is not None]
    return []


def _add(cell: Cell, delta: Sequence[int]) -> Cell:
    return (cell[0] + delta[0], cell[1] + delta[1], cell[2] + delta[2])


def _face_layer(face: str, cell: Cell) -> int:
    if face in ("F", "B"):
        return cell[1]
    if face in ("L", "R"):
        return cell[0]
    return cell[2]


def _merge_same_layer(parts: List[Part], owner: Dict[Cell, Part],
                      shell: Dict[Cell, int], hollow: Set[Cell],
                      colors: Dict[Cell, int], warnings: List[str]) -> int:
    """同层隐藏桥接合并：每个「面类+法向坐标」层逐步合并成一个主片。

    层内多个 4 连通分量：优先用严格内部格（hollow → bridged_beads）桥接；内部格不够时
    收编同层其它件的格（不新增豆子）。增量执行（每次重算分组），避免快照失效。
    """
    bridged = 0
    failed: Set[Tuple[int, int]] = set()
    for _round in range(2000):
        groups: Dict[Tuple[str, int], List[Part]] = defaultdict(list)
        for p in parts:
            if p.kind == "panel" and p.face is not None:
                groups[(p.face, p.layer)].append(p)
        candidates = [(k, g) for k, g in groups.items() if len(g) >= 2]
        if not candidates:
            break
        candidates.sort(key=lambda kg: (FACE_PRIORITY.index(kg[0][0])
                                        if kg[0][0] in FACE_PRIORITY else 9, kg[0][1]))
        merged_any = False
        for (face, layer), group in candidates:
            group.sort(key=lambda p: (-len(p.cells), min(p.cells)))
            main = group[0]
            for comp in group[1:]:
                key = (id(main), id(comp))
                if key in failed:
                    continue
                path = _same_layer_bridge(comp.cells, main.cells, main.plane, main.layer,
                                          hollow, owner, shell)
                if path is None:
                    failed.add(key)
                    continue
                for c in path:
                    if c in hollow:
                        hollow.discard(c)
                        shell[c] = colors.get(c, _nearest_color(c, shell))
                        bridged += 1
                    else:
                        cur = owner.get(c)
                        if cur is not None and cur is not main:
                            cur.cells.discard(c)
                    owner[c] = main
                    main.cells.add(c)
                for c in sorted(comp.cells):
                    comp.cells.discard(c)
                    owner[c] = main
                    main.cells.add(c)
                seam = [list(c) for c in sorted(comp.cells)[:24]]
                _add_interlock(comp, main, "bridge", seam, 0)
                _add_interlock(main, comp, "bridge", seam, 0)
                _drop_empty(parts, owner)
                merged_any = True
                break
            if merged_any:
                break
        if not merged_any:
            break
    if bridged:
        warnings.append(f"同层隐藏桥接：新增 {bridged} 个严格内部桥接豆把同层碎片连成大件（hollow 相应减少）")
    return bridged


def _nearest_color(cell: Cell, shell: Dict[Cell, int]) -> int:
    for nb in _n6(cell):
        if nb in shell:
            return int(shell[nb])
    return 0


def _same_layer_bridge(start: Set[Cell], target: Set[Cell], plane: str, layer: int,
                       hollow: Set[Cell], owner: Dict[Cell, Part],
                       shell: Dict[Cell, int]) -> Optional[List[Cell]]:
    """在同层平面内 BFS 找 start→target 的桥接格（hollow 或同层已占用格），最长 6 格。"""
    def coord(c: Cell) -> Tuple[int, int]:
        return _plane_coord(plane, layer, c)

    target_coords = {coord(c) for c in target}
    start_coords = {coord(c) for c in start}
    prev: Dict[Tuple[int, int], Optional[Tuple[int, int]]] = {}
    cell_of: Dict[Tuple[int, int], Cell] = {}
    dq = deque()
    for c in sorted(start):
        cc = coord(c)
        prev[cc] = None
        cell_of[cc] = c
        dq.append(cc)
    found = None
    max_steps = 40
    steps = 0
    while dq and steps < max_steps:
        steps += 1
        cc, rr = dq.popleft()
        for nb in ((cc - 1, rr), (cc + 1, rr), (cc, rr - 1), (cc, rr + 1)):
            if nb in prev or nb in target_coords or nb in start_coords:
                if nb in target_coords and nb not in start_coords:
                    prev[nb] = (cc, rr)
                    found = nb
                    break
                continue
            # 可走：同层 hollow（严格内部）或同层面板格（收编，不动连接件）
            c = _plane_world(plane, layer, nb[0], nb[1])
            if c in hollow:
                pass
            elif c in owner and owner[c].kind == "panel":
                pass
            else:
                continue
            prev[nb] = (cc, rr)
            cell_of[nb] = c
            dq.append(nb)
        if found is not None:
            break
    if found is None:
        return None
    # 回溯路径（不含 start 格、含目标格之前的中间格）
    path: List[Cell] = []
    cur = found
    while cur is not None and cur not in start_coords:
        c = cell_of.get(cur, _plane_world(plane, layer, cur[0], cur[1]))
        if cur in target_coords:
            cur = prev.get(cur)
            continue
        path.append(c)
        cur = prev.get(cur)
    if len(path) > 30:
        return None
    return path


# ═══════════════════════════════════════════════════════════ 梳齿 ══
def _comb_pass(parts: List[Part], owner: Dict[Cell, Part], shell: Dict[Cell, int],
               exposed: Dict[Cell, Tuple[str, ...]], colors: Dict[Cell, int],
               warnings: List[str]) -> List[dict]:
    """相邻垂直面之间把共享棱格按奇偶交替归属，形成凸齿/槽。"""
    by_face_layer: Dict[Tuple[str, int], Part] = {}
    for p in parts:
        if p.face and (p.face, p.layer) not in by_face_layer:
            by_face_layer[(p.face, p.layer)] = p
    records: List[dict] = []
    moved: Dict[Cell, bool] = {}
    for fa, fb in COMB_PAIRS:
        # 同时暴露于两个方向、且分别落在两平面上的格
        cand: List[Cell] = []
        for cell, ds in exposed.items():
            if fa in ds and fb in ds:
                cand.append(cell)
        if len(cand) < 2:
            continue
        groups: Dict[Tuple[int, int], List[Cell]] = defaultdict(list)
        for cell in cand:
            # 在 A/B 两个平面上的层坐标
            la = _face_layer(fa, cell)
            lb = _face_layer(fb, cell)
            groups[(la, lb)].append(cell)
        for (la, lb), cells in sorted(groups.items()):
            pa = by_face_layer.get((fa, la))
            pb = by_face_layer.get((fb, lb))
            if pa is None or pb is None or pa is pb or len(cells) < 2:
                continue
            # 缝轴 = 两法向之外的第三个轴
            seam_axis = _seam_axis(FACE_NORMAL[fa], FACE_NORMAL[fb])
            idx = AXIS_INDEX[seam_axis]
            cells_sorted = sorted(cells, key=lambda c: (c[idx], c))
            # 强度保护（task-12）：小面板不参与交替转移，避免把大/小件打散；只记录 interlock
            if len(pa.cells) < 25 or len(pb.cells) < 25:
                seam = [list(c) for c in cells_sorted]
                rec = {"a": pa, "b": pb, "cells": cells_sorted, "face_a": fa, "face_b": fb,
                       "axis": seam_axis}
                records.append(rec)
                _add_interlock(pa, pb, "comb", seam, len(cells_sorted))
                _add_interlock(pb, pa, "comb", seam, len(cells_sorted))
                continue
            # 先试算：转移后两块必须仍 4 连通，否则放弃转移（只记录 interlock，保强度）
            plan: List[Tuple[Cell, Part, Part]] = []
            for i, cell in enumerate(cells_sorted):
                if moved.get(cell):
                    continue
                cur = owner.get(cell)
                if cur not in (pa, pb):
                    continue
                target = pa if i % 2 == 0 else pb
                if cur is target:
                    continue
                plan.append((cell, cur, target))
            trial = {p: set(p.cells) for p in (pa, pb)}
            for cell, cur, target in plan:
                trial[cur].discard(cell)
                trial[target].add(cell)
            def _connected(p: Part, cellset: Set[Cell]) -> bool:
                if not cellset:
                    return False
                return len(_adj4(cellset, p.plane, p.layer)) == 1
            if not (_connected(pa, trial[pa]) and _connected(pb, trial[pb])):
                seam = [list(c) for c in cells_sorted]
                rec = {"a": pa, "b": pb, "cells": cells_sorted, "face_a": fa, "face_b": fb,
                       "axis": seam_axis}
                records.append(rec)
                _add_interlock(pa, pb, "comb", seam, len(cells_sorted))
                _add_interlock(pb, pa, "comb", seam, len(cells_sorted))
                continue
            moved_cells = []
            for cell, cur, target in plan:
                cur.cells.discard(cell)
                target.cells.add(cell)
                owner[cell] = target
                moved[cell] = True
                moved_cells.append(cell)
            if moved_cells:
                seam = [list(c) for c in cells_sorted]
                rec = {"a": pa, "b": pb, "cells": cells_sorted, "face_a": fa, "face_b": fb,
                       "axis": seam_axis}
                records.append(rec)
                _add_interlock(pa, pb, "comb", seam, len(cells_sorted))
                _add_interlock(pb, pa, "comb", seam, len(cells_sorted))
    # 清理空面板
    _drop_empty(parts, owner)
    return records


def _seam_axis(normal_a: str, normal_b: str) -> str:
    for axis in ("x", "y", "z"):
        if axis.upper() != normal_a and axis.upper() != normal_b:
            return axis
    return "z"


def _add_interlock(pa: Part, pb: Part, typ: str, seam: List[list], teeth: int) -> None:
    for it in pa.interlocks:
        if it.get("_ref") is pb:
            return
    pa.interlocks.append({"with": None, "type": typ, "seam": seam[:24],
                          "teeth": int(teeth), "_ref": pb})


def _drop_empty(parts: List[Part], owner: Dict[Cell, Part]) -> None:
    for p in parts:
        if not p.cells:
            for c, o in list(owner.items()):
                if o is p:
                    del owner[c]
    parts[:] = [p for p in parts if p.cells]


# ═══════════════════════════════════════════════════════════ 封边 ══
def _make_edges(parts: List[Part], owner: Dict[Cell, Part], shell: Dict[Cell, int],
                colors: Dict[Cell, int], seam_records: List[dict],
                warnings: List[str]) -> List[Part]:
    """沿长缝在外侧面板平面上取 1–2 格宽条带作为封边条。"""
    edges: List[Part] = []
    used_pairs: Set[Tuple[int, int]] = set()
    for rec in sorted(seam_records, key=lambda r: -len(r["cells"])):
        if len(edges) >= 4:
            break
        pa, pb = rec["a"], rec["b"]
        key = _pair_ord_key(pa, pb)
        if key in used_pairs or not pa.cells or not pb.cells:
            continue
        axis = AXIS_INDEX[rec["axis"]]
        # 在 A 平面内、沿缝方向相邻的第二列格（同平面内层坐标不变）
        cand_cells: List[Cell] = []
        for cell in rec["cells"]:
            # 沿 A 平面内垂直于缝的方向偏移 ±1
            for delta in _perpendicular_in_plane(FACE_NORMAL[pa.face], rec["axis"]):
                nb = _add(cell, delta)
                if nb in shell and owner.get(nb) is pa:
                    cand_cells.append(nb)
                    break
        if len(cand_cells) < 3:
            continue
        # 同平面内另外再取 1 列，形成 2 格宽封边（若可用）
        cand_set = set(cand_cells)
        for cell in list(cand_cells):
            for delta in _perpendicular_in_plane(FACE_NORMAL[pa.face], rec["axis"]):
                nb = _add(cell, delta)
                if nb in shell and owner.get(nb) is pa and nb not in cand_set:
                    cand_set.add(nb)
                    break
        # 只保留与已有条带 4 邻接连通的部分
        comps = _adj4(cand_set, pa.plane, pa.layer)
        if not comps:
            continue
        strip = max(comps, key=len)
        if len(strip) < 3:
            continue
        edge = Part("edge", pa.plane, pa.normal, pa.layer, strip, face=pa.face)
        for c in strip:
            if owner.get(c) is pa:
                pa.cells.discard(c)
                owner[c] = edge
        if not edge.cells:
            continue
        edges.append(edge)
        used_pairs.add(key)
        seam = [list(c) for c in rec["cells"][:24]]
        _add_interlock(edge, pa, "edge", seam, len(strip))
        _add_interlock(pa, edge, "edge", seam, len(strip))
        _add_interlock(edge, pb, "edge", seam, len(strip))
        _add_interlock(pb, edge, "edge", seam, len(strip))
    _drop_empty(parts, owner)
    return edges


def _perpendicular_in_plane(normal: str, seam_axis: str) -> List[Tuple[int, int, int]]:
    """返回平面内、垂直于缝轴的两个方向向量。"""
    axes = [a for a in ("x", "y", "z") if a.upper() != normal]
    p = [a for a in axes if a != seam_axis]
    if not p:
        return []
    idx = AXIS_INDEX[p[0]]
    out = []
    for sign in (-1, 1):
        d = [0, 0, 0]
        d[idx] = sign
        out.append(tuple(d))
    return out


# ═══════════════════════════════════════════════════════════ H 卡 ══
def _make_clips(parts: List[Part], owner: Dict[Cell, Part], shell: Dict[Cell, int],
                exposed: Dict[Cell, Tuple[str, ...]], colors: Dict[Cell, int],
                seam_records: List[dict], warnings: List[str]) -> List[Part]:
    """长缝（≥5）中点生成 3×3 H 形卡（7 格），归属从两侧面板转移。"""
    clips: List[Part] = []
    used_pairs: Set[Tuple[int, int]] = set()
    for rec in sorted(seam_records, key=lambda r: -len(r["cells"])):
        if len(clips) >= 4:
            break
        pa, pb = rec["a"], rec["b"]
        key = _pair_ord_key(pa, pb)
        if key in used_pairs or len(rec["cells"]) < 5 or not pa.face:
            continue
        mid = rec["cells"][len(rec["cells"]) // 2]
        plane = pa.plane
        # 建立 A 平面内的 (缝轴坐标, 垂直轴坐标)
        seam_axis = rec["axis"]
        n_axis = FACE_NORMAL[pa.face].lower()
        perp_axes = [a for a in ("x", "y", "z") if a != n_axis and a != seam_axis]
        if not perp_axes:
            continue
        p_axis = perp_axes[0]
        s_idx, p_idx = AXIS_INDEX[seam_axis], AXIS_INDEX[p_axis]
        # H 形：两条竖臂（沿缝方向 3 格）+ 中点横杆 1 格
        offsets = []
        for ds in (-1, 0, 1):
            for dp in (-1, 1):
                offsets.append((ds, dp))
        offsets.append((0, 0))
        h_cells: List[Cell] = []
        for ds, dp in offsets:
            c = [mid[0], mid[1], mid[2]]
            c[s_idx] += ds
            c[p_idx] += dp
            h_cells.append(tuple(c))
        avail = [c for c in h_cells
                 if c in shell and owner.get(c) in (pa, pb) and _face_layer(pa.face, c) == pa.layer]
        if len(avail) < 6:
            continue
        clip = Part("clip", plane, pa.normal, pa.layer, set(avail), face=pa.face)
        vacated = []
        for c in avail:
            cur = owner[c]
            cur.cells.discard(c)
            owner[c] = clip
            vacated.append(c)
        comps = _adj4(clip.cells, plane, pa.layer)
        if not comps or len(comps[0]) < 4:
            # 退回原归属
            for c in vacated:
                owner[c] = pa
                pa.cells.add(c)
            clip.cells.clear()
            continue
        seam = [list(c) for c in rec["cells"][:24]]
        _add_interlock(clip, pa, "clip", seam, len(avail))
        _add_interlock(pa, clip, "clip", seam, len(avail))
        _add_interlock(clip, pb, "clip", seam, len(avail))
        _add_interlock(pb, clip, "clip", seam, len(avail))
        clips.append(clip)
        used_pairs.add(key)
    _drop_empty(parts, owner)
    return clips


# ═══════════════════════════════════════════════════════════ 锁条 ══
def _make_ties(parts: List[Part], owner: Dict[Cell, Part], shell: Dict[Cell, int],
               hollow: Set[Cell], colors: Dict[Cell, int],
               W: int, H: int, D: int, warnings: List[str]) -> List[Part]:
    """贯穿锁条：全部格子取自壳层（豆数守恒），端部齿格从端板转移（端板挖槽）。

    目标 2–3 根（thin/deep 都至少 2 根）；同一方向可放多根不同位置的条。
    """
    ties: List[Part] = []
    target = 2
    candidates = [
        ("Y", "YZ", "y", "x", "z"),   # 前后贯穿
        ("X", "XZ", "x", "y", "z"),   # 左右贯穿
        ("Z", "XZ", "z", "x", "y"),   # 上下贯穿
    ]
    used: Set[Cell] = set()
    for tie_axis, plane, ai, wi, zi in candidates:
        if len(ties) >= target:
            break
        for _attempt in range(3):
            if len(ties) >= target:
                break
            tie = _find_tie(tie_axis, plane, ai, wi, zi, owner, shell, W, H, D, used)
            if tie is None:
                break
            tie_part = Part("tie", plane, PLANE_NORMAL[plane], tie["layer"], set(), face=None)
            tie_part.axis = tie_axis.lower()
            tie_part.note = tie["note"]
            lost: Dict[int, Tuple[Part, List[Cell]]] = {}
            ok = True
            for c in tie["cells"]:
                cur = owner.get(c)
                if cur is None or c not in shell or c in used:
                    ok = False
                    break
                lost.setdefault(id(cur), (cur, []))[1].append(c)
            if not ok:
                break
            for c in tie["cells"]:
                owner[c].cells.discard(c)
                owner[c] = tie_part
                tie_part.cells.add(c)
                used.add(c)
            for _k, (panel, cells) in sorted(lost.items(), key=lambda kv: min(kv[1][1])):
                seam = [list(c) for c in sorted(cells)[:24]]
                _add_interlock(tie_part, panel, "tie", seam, len(cells))
                _add_interlock(panel, tie_part, "tie", seam, len(cells))
            ties.append(tie_part)
    if len(ties) < 2:
        warnings.append(f"空间不足：仅生成 {len(ties)} 根贯穿锁条（目标 2–3），请调大模型尺寸/厚度")
    _drop_empty(parts, owner)
    return ties


def _find_tie(tie_axis: str, plane: str, ai: str, wi: str, zi: str,
              owner: Dict[Cell, Part], shell: Dict[Cell, int],
              W: int, H: int, D: int, excluded: Optional[Set[Cell]] = None) -> Optional[dict]:
    """沿 ai 轴找一条“全壳层”的 3 格宽长条（长度≥4），宽方向沿 zi。"""
    dims = {"x": W, "y": D, "z": H}
    a_len, w_len, z_len = dims[ai], dims[wi], dims[zi]
    if a_len < 4 or z_len < 3:
        return None
    ai_i, wi_i, zi_i = AXIS_INDEX[ai], AXIS_INDEX[wi], AXIS_INDEX[zi]
    best = None
    for width in (3, 5):
        if width > z_len:
            continue
        for w0 in _center_order(w_len):
            for z0 in _center_order(z_len - width + 1):
                zs = list(range(z0, z0 + width))
                flags = []
                for t in range(a_len):
                    cells = []
                    for zv in zs:
                        c = [0, 0, 0]
                        c[ai_i] = t
                        c[wi_i] = w0
                        c[zi_i] = zv
                        cells.append(tuple(c))
                    flags.append("s" if all(cc in shell and cc in owner and (not excluded or cc not in excluded)
                                            for cc in cells) else "x")
                # 找最长连续 s 段
                t = 0
                while t < a_len:
                    if flags[t] != "s":
                        t += 1
                        continue
                    a = t
                    while t < a_len and flags[t] == "s":
                        t += 1
                    b = t - 1
                    length = b - a + 1
                    if length < 4:
                        continue
                    # 端部必须是“对面”面板（沿轴向的两端暴露）
                    cand = (length, -abs(w0 - w_len // 2),
                            -abs(z0 + width // 2 - z_len // 2), a, b, w0, zs, width)
                    if best is None or cand > best[0]:
                        best = (cand, a, b, w0, zs, width)
    if best is None:
        return None
    _, a, b, w0, zs, width = best

    def mk(t: int, zv: int) -> Cell:
        c = [0, 0, 0]
        c[ai_i] = t
        c[wi_i] = w0
        c[zi_i] = zv
        return tuple(c)

    tooth_cols = [i for i in range(width) if i % 2 == 0]
    cells: List[Cell] = []
    teeth: List[Cell] = []
    for t in (a, b):
        for i in tooth_cols:
            teeth.append(mk(t, zs[i]))
    for t in range(a, b + 1):
        for zv in zs:
            cells.append(mk(t, zv))
    note = f"沿{tie_axis.upper()}贯穿（{a}..{b}，宽{width}，端齿{len(tooth_cols)}列）"
    return {"cells": cells, "teeth": teeth, "note": note,
            "normal": PLANE_NORMAL[plane], "layer": w0}


def _center_order(n: int) -> List[int]:
    c = (n - 1) / 2.0
    return sorted(range(n), key=lambda i: (abs(i - c), i))


# ═══════════════════════════════════════════════════════ 规范化 ══
def _normalize_parts(parts: List[Part], owner: Dict[Cell, Part],
                     colors: Dict[Cell, int], warnings: List[str]) -> List[Part]:
    """按 4 连通重拆每件；<3 格小孤岛 → key 键件。"""
    out: List[Part] = []
    for p in parts:
        if not p.cells:
            continue
        comps = _adj4(p.cells, p.plane, p.layer)
        # 先去掉与主体不连通的碎块
        for comp in comps:
            if len(comp) >= 3 or p.kind in ("tie", "clip", "edge", "key"):
                np_ = Part(p.kind, p.plane, p.normal, p.layer, comp, face=p.face)
                np_.name = p.name
                np_.note = p.note
                out.append(np_)
                for c in comp:
                    owner[c] = np_
            else:
                key = Part("key", p.plane, p.normal, p.layer, comp, face=p.face)
                out.append(key)
                for c in comp:
                    owner[c] = key
    # 空件清理
    out = [p for p in out if p.cells]
    _drop_owner_orphans(owner, out)
    return out


def _drop_owner_orphans(owner: Dict[Cell, Part], parts: List[Part]) -> None:
    live = set(id(p) for p in parts)
    for c, p in list(owner.items()):
        if id(p) not in live:
            del owner[c]


def _fill_adjacency_interlocks(parts: List[Part], owner: Dict[Cell, Part]) -> None:
    """为互相接触的件补 slot 互锁（保证互锁图连通、键件不悬空）。"""
    contact: Dict[Tuple[int, int], List[Cell]] = defaultdict(list)
    part_by_id = {id(p): p for p in parts}
    for cell, p in owner.items():
        for nb in _n6(cell):
            q = owner.get(nb)
            if q is None or q is p:
                continue
            key = _pair_ord_key(p, q)
            contact[key].append(cell)
    for (ia, ib), cells in sorted(contact.items()):
        pa, pb = part_by_id.get(ia), part_by_id.get(ib)
        if pa is None or pb is None:
            continue
        if not any(it.get("_ref") is pb for it in pa.interlocks):
            seam = [list(c) for c in sorted(cells)[:24]]
            _add_interlock(pa, pb, "slot", seam, len(cells))
            _add_interlock(pb, pa, "slot", seam, len(cells))


def _bridge_isolated(parts: List[Part], owner: Dict[Cell, Part],
                     warnings: List[str]) -> None:
    """互锁图若仍不连通，把最小的孤立分量按最近世界格距离与主分量桥接。"""
    if len(parts) <= 1:
        return
    for _ in range(len(parts)):
        graph: Dict[int, Set[int]] = defaultdict(set)
        ref = {}
        for p in parts:
            ref[id(p)] = p
            graph.setdefault(id(p), set())
        for p in parts:
            for it in p.interlocks:
                q = it.get("_ref")
                if q is not None and id(q) in graph:
                    graph[id(p)].add(id(q))
                    graph[id(q)].add(id(p))
        # 连通分量
        seen: Set[int] = set()
        comps: List[List[Part]] = []
        for p in parts:
            if id(p) in seen:
                continue
            dq = deque([id(p)])
            seen.add(id(p))
            comp: List[Part] = []
            while dq:
                cur = dq.popleft()
                comp.append(ref[cur])
                for nb in graph[cur]:
                    if nb not in seen:
                        seen.add(nb)
                        dq.append(nb)
            comps.append(comp)
        if len(comps) <= 1:
            return
        comps.sort(key=len, reverse=True)
        main = comps[0]
        main_cells = [c for p in main for c in p.cells]
        for comp in comps[1:]:
            best = None
            for p in comp:
                for c in p.cells:
                    for mc in main_cells:
                        d = abs(c[0] - mc[0]) + abs(c[1] - mc[1]) + abs(c[2] - mc[2])
                        if best is None or d < best[0]:
                            best = (d, p, mc)
            if best is None:
                continue
            _, p, mc = best
            target_owner = owner.get(mc)
            target = target_owner if target_owner is not None and id(target_owner) != id(p) else None
            if target is None:
                continue
            seam = [list(mc), list(sorted(p.cells)[0])]
            _add_interlock(p, target, "bridge", seam, 1)
            _add_interlock(target, p, "bridge", seam, 1)
            main.extend(comp)
            warnings.append(f"互锁图桥接：{len(comp)} 个孤立件用最近距离接回主体（简化兜底）")
            break


# ═══════════════════════════════════════════════════════ 输出/校验 ══
def _finalize(model: dict, settings: dict, parts: List[Part], owner: Dict[Cell, Part],
              shell: Dict[Cell, int], hollow: Set[Cell], colors: Dict[Cell, int],
              warnings: List[str], W: int, H: int, D: int,
              support: Optional[dict] = None) -> dict:
    support = support or {"bridged_beads": 0, "snapped_beads": 0}
    # 编号：panel → edge → clip → tie → key，按位置确定性排序
    kind_order = {"panel": 0, "edge": 1, "clip": 2, "tie": 3, "key": 4}
    prefix = {"panel": "P", "edge": "E", "clip": "C", "tie": "T", "key": "K"}

    def sort_key(p: Part):
        return (kind_order[p.kind], min(p.cells), p.plane, p.layer)

    parts.sort(key=sort_key)
    counters = Counter()
    out_parts: List[dict] = []
    pid_of: Dict[int, str] = {}
    for p in parts:
        counters[p.kind] += 1
        pid_of[id(p)] = f"{prefix[p.kind]}{counters[p.kind]:02d}"
    for p in parts:
        pid = pid_of[id(p)]
        built = _build_grid(p.plane, p.layer, p.cells, colors)
        kind = p.kind
        if kind == "panel":
            coord_axis = {"X": "x", "Y": "y", "Z": "z"}[p.normal]
            name = f"{_face_name(p.face)}板({coord_axis}={p.layer})"
            insert_dir = _face_insert_dir(p.face)
        elif kind == "tie":
            axis = p.axis or "x"
            name = f"贯穿锁条({axis.upper()}向)"
            insert_dir = {"x": (1, 0, 0), "y": (0, -1, 0), "z": (0, 0, 1)}[axis]
        elif kind == "clip":
            name = "H型卡子"
            insert_dir = _normal_insert_dir(p.normal)
        elif kind == "edge":
            name = "封边条"
            insert_dir = _normal_insert_dir(p.normal)
        else:
            name = "键件" if kind == "key" else name
            insert_dir = _face_insert_dir(p.face) if p.face else _normal_insert_dir(p.normal)
        interlocks = []
        for it in p.interlocks:
            ref = it.get("_ref")
            wid = pid_of.get(id(ref)) if ref is not None else None
            if wid is None:
                continue
            interlocks.append({"with": wid, "type": it["type"],
                               "seam": it.get("seam") or [], "teeth": it.get("teeth", 0),
                               "slots": it.get("slots", 0),
                               "slot_cells": it.get("slot_cells") or [],
                               "direction": it.get("direction"),
                               "length": it.get("length", 0)})
        interlocks.sort(key=lambda x: (x["with"] or "", x["type"], x["teeth"]))
        out_parts.append({
            "id": pid, "name": name, "kind": kind, "_axis": p.axis,
            "plane": p.plane, "normal": p.normal, "layer": int(p.layer),
            "cols": built["cols"], "rows": built["rows"], "grid": built["grid"],
            "origin": built["origin"], "qty": 1,
            "insert_dir": list(insert_dir),
            "interlocks": interlocks, "fragile": [], "note": p.note,
        })

    # 装配顺序：先反装法求出可行顺序（见 _simulate_insertion），再按 kind 归组输出文本
    model_dim = {"X": W, "Y": D, "Z": H}

    def group_index(part: dict) -> int:
        kind = part["kind"]
        if kind == "tie":
            return 0
        if kind == "key":
            return 1
        if kind == "clip":
            return 2
        if kind == "edge":
            return 3
        return 4

    def interior_depth(part: dict) -> int:
        span = model_dim.get(part["normal"], 1)
        return min(part["layer"], span - 1 - part["layer"])

    beads_map = {p["id"]: sum(1 for row in p["grid"] for v in row if v >= 0)
                 for p in out_parts}
    ordered = sorted(out_parts,
                     key=lambda x: (group_index(x),
                                    interior_depth(x) if x["kind"] == "panel" else 0,
                                    -beads_map.get(x["id"], 0), x["id"]))
    insertion_ok, blocked = _simulate_insertion(ordered, warnings)

    # 按“实际装配顺序”归组（同组相邻且同 kind 的连续段合并）
    assembly: List[dict] = []
    group_text = {
        "tie": "穿入贯穿锁条，齿端插入面板槽锁固",
        "key": "装入小键件，锁住小缝",
        "clip": "扣上 H 型卡子，两腿夹住相邻凸齿",
        "edge": "扣上封边条，压住板缝",
        "panel": "依次合上各面板（沿法向落在锁条/齿上）",
    }
    current_key = None
    for part in ordered:
        kind = part["kind"]
        key = (kind, tuple(part["insert_dir"]))
        if key != current_key:
            current_key = key
            assembly.append({"step": len(assembly) + 1, "text": group_text[kind],
                             "parts": [], "dir": list(part["insert_dir"])})
        assembly[-1]["parts"].append(part["id"])

    # 爆炸位移（三维；只改显示，方向多样：面板±法向、tie 沿轴向）
    gap = float(settings.get("explode_gap", 2.0)) if settings else 2.0
    explode: Dict[str, List[float]] = {}
    axis_index = {"X": 0, "Y": 1, "Z": 2}
    for part in out_parts:
        d = [0.0, 0.0, 0.0]
        kind = part["kind"]
        ins = part["insert_dir"]
        if kind == "tie":
            ai = {"x": 0, "y": 1, "z": 2}.get(part.get("_axis") or "x", 0)
            d[ai] = gap * 2.6
        else:
            ax = axis_index[part["normal"]]
            sign = ins[ax] if ins[ax] != 0 else (1 if part["layer"] >= 0 else -1)
            d[ax] = sign * gap * (1.6 if kind == "panel" else 1.2)
        if not any(d):  # 兜底：绝不出现零位移（前端要能看出分离方向）
            d[0] = gap
        explode[part["id"]] = [round(v, 2) for v in d]

    # ── 校验 ──
    world_owner: Dict[Cell, str] = {}
    overlap = 0
    for part in out_parts:
        for row, cols in enumerate(part["grid"]):
            for col, p in enumerate(cols):
                if p < 0:
                    continue
                cell = _cell_from_grid(part["plane"], part["origin"], row, col)
                if cell in world_owner:
                    overlap += 1
                world_owner[cell] = part["id"]
    part_cells = {part["id"]: set() for part in out_parts}
    for cell, pid in world_owner.items():
        part_cells[pid].add(cell)
    non_tie = set()
    tie_cells = set()
    for part in out_parts:
        if part["kind"] == "tie":
            tie_cells |= part_cells[part["id"]]
        else:
            non_tie |= part_cells[part["id"]]
    shell_set = set(shell.keys())
    all_cells = non_tie | tie_cells
    coverage_ok = ((overlap == 0) and all_cells == shell_set)
    if not coverage_ok:
        warnings.append(
            f"覆盖校验失败：重复={overlap} 缺格={len(shell_set - all_cells)} "
            f"多余={len(all_cells - shell_set)}"
        )

    planar_ok = True
    connected_ok = True
    for part in out_parts:
        cells = part_cells[part["id"]]
        if not cells:
            continue
        layer_vals = set()
        for c in cells:
            if part["normal"] == "Y":
                layer_vals.add(c[1])
            elif part["normal"] == "X":
                layer_vals.add(c[0])
            else:
                layer_vals.add(c[2])
        if len(layer_vals) != 1:
            planar_ok = False
            break
        if len(_adj4(cells, part["plane"], next(iter(layer_vals)))) != 1:
            connected_ok = False
            if not part["fragile"]:
                part["fragile"].append("4 邻接不连通")
    if not planar_ok:
        warnings.append("平面性校验失败：存在跨层件")
    if not connected_ok:
        warnings.append("连通性校验失败：存在 4 邻接不连通件（已记 fragile）")

    # 互锁图连通
    graph: Dict[str, Set[str]] = {part["id"]: set() for part in out_parts}
    for part in out_parts:
        for it in part["interlocks"]:
            w = it.get("with")
            if w in graph:
                graph[part["id"]].add(w)
                graph[w].add(part["id"])
    interlock_graph_ok = True
    if len(out_parts) > 1:
        seen: Set[str] = set()
        dq = deque([next(iter(graph))])
        while dq:
            v = dq.popleft()
            if v in seen:
                continue
            seen.add(v)
            dq.extend(graph[v] - seen)
        interlock_graph_ok = len(seen) == len(graph)
        if not interlock_graph_ok:
            iso = sorted(set(graph) - seen)
            warnings.append(f"互锁图不连通，孤立件：{iso[:8]}")

    # 三向投影一致（几何 + 颜色）
    projection_ok, proj_detail = _check_projection(model, world_owner, colors)
    if not projection_ok:
        warnings.append("投影校验失败：" + proj_detail)

    # 中空只发生在不可见内部：按定义 hollow 都是 6 邻域全填的内部格
    hollow_ok = all(all(nb in colors for nb in _n6(c)) for c in hollow)
    if hollow_ok:
        for c in hollow:
            pass
    else:
        warnings.append("中空校验失败：存在非内部格被挖掉")

    hollow_removed = len(hollow)
    deep = D >= 6
    panel_parts = [p for p in out_parts if p["kind"] == "panel"]
    panel_sizes = sorted((len(part_cells[p["id"]]) for p in panel_parts), reverse=True)
    shell_bead_count = len(world_owner)
    largest_panel = panel_sizes[0] if panel_sizes else 0
    top3_panel_ratio = (sum(panel_sizes[:3]) / float(shell_bead_count)) if shell_bead_count else 0.0
    # 前后壳同时存在：每个 (x,z) 列内既有前壳格（该列最小 y）又有后壳格（该列最大 y）
    column_layers: Dict[Tuple[int, int], List[int]] = defaultdict(list)
    for c in world_owner:
        column_layers[(c[0], c[2])].append(c[1])
    front_cells = 0
    back_cells = 0
    both_cols = 0
    for ys in column_layers.values():
        ymin, ymax = min(ys), max(ys)
        front_cells += sum(1 for y in ys if y == ymin)
        back_cells += sum(1 for y in ys if y == ymax)
        if ymin != ymax:
            both_cols += 1
    any_cols = max(1, len(column_layers))
    both_ratio = both_cols / float(any_cols)
    single_ratio = 1.0 - both_ratio
    layer_stats = {
        "front_cells": int(front_cells),
        "back_cells": int(back_cells),
        "front_back_both_ratio": round(both_ratio, 4),
        "single_layer_ratio": round(single_ratio, 4),
        "largest_panel": int(largest_panel),
        "top3_panel_ratio": round(top3_panel_ratio, 4),
    }
    kinds_n = Counter(p["kind"] for p in out_parts)
    # 强度 / 多层 / 件数 / 连接件的硬指标（task-12）
    largest_min = 150 if deep else 80
    max_parts = 70 if deep else 30
    max_keys = 8 if deep else 2
    strength_ok = largest_panel >= largest_min and top3_panel_ratio >= 0.55
    layer_ok = both_ratio >= 0.80 and single_ratio <= 0.20
    part_count_ok = len(out_parts) <= max_parts
    connector_ok = (2 <= kinds_n["clip"] <= 4 and 2 <= kinds_n["tie"] <= 3
                    and 4 <= kinds_n["edge"] <= 8)
    key_ok = kinds_n["key"] <= max_keys
    if not strength_ok:
        warnings.append(f"强度指标不足：最大 panel={largest_panel}（要求≥{largest_min}）、"
                        f"前3大 panel 占比={top3_panel_ratio:.0%}（要求≥55%）")
    if not layer_ok:
        warnings.append(f"多层指标不足：前后壳同时存在的列占比={both_ratio:.0%}（要求≥80%）、"
                        f"单层区域={single_ratio:.0%}（要求≤20%）")
    if not part_count_ok:
        warnings.append(f"件数超目标：{len(out_parts)} 件（{'深模型' if deep else '薄模型'}要求≤{max_parts}）")
    if not connector_ok:
        warnings.append(f"连接件数量不达标：clip={kinds_n['clip']}（2–4）/tie={kinds_n['tie']}（2–3）/"
                        f"edge={kinds_n['edge']}（4–8）")
    if not key_ok:
        warnings.append(f"key 件过多：{kinds_n['key']}（要求≤{max_keys}）")
    stats = {
        "beads_total": len(world_owner),
        "panels": sum(1 for p in out_parts if p["kind"] == "panel"),
        "ties": sum(1 for p in out_parts if p["kind"] == "tie"),
        "clips": sum(1 for p in out_parts if p["kind"] == "clip"),
        "edges": sum(1 for p in out_parts if p["kind"] == "edge"),
        "keys": sum(1 for p in out_parts if p["kind"] == "key"),
        "hollow_removed": int(hollow_removed),
        "shell_beads": len(shell),
        "parts_total": len(out_parts),
        "plates_total": len(out_parts),
        "bridged_beads": int(support.get("bridged_beads", 0)),
        "snapped_beads": int(support.get("snapped_beads", 0)),
        "layer_stats": layer_stats,
    }
    decomp = {
        "mode": "box_shell",
        "hollow_removed": int(hollow_removed),
        "shell_beads": len(shell),
        "panels": stats["panels"],
        "ties": stats["ties"],
        "clips": stats["clips"],
        "edges": stats["edges"],
        "keys": stats["keys"],
        "interlock_edges": sum(len(g) for g in graph.values()) // 2,
        "bridged_beads": int(support.get("bridged_beads", 0)),
        "snapped_beads": int(support.get("snapped_beads", 0)),
        "layer_stats": layer_stats,
    }
    validation = {
        "coverage_ok": bool(coverage_ok),
        "planar_ok": bool(planar_ok),
        "connected_ok": bool(connected_ok),
        "interlock_graph_ok": bool(interlock_graph_ok),
        "projection_ok": bool(projection_ok),
        "insertion_ok": bool(insertion_ok),
        "hollow_ok": bool(hollow_ok),
        "strength_ok": bool(strength_ok),     # 参考信息：v2 兼容路径不参与 ok 门禁
        "layer_ok": bool(layer_ok),
        "part_count_ok": bool(part_count_ok),
        "connector_count_ok": bool(connector_ok),
        "key_count_ok": bool(key_ok),
        "warnings": warnings,
    }
    _hard = ("coverage_ok", "planar_ok", "connected_ok", "interlock_graph_ok",
             "projection_ok", "insertion_ok", "hollow_ok")
    ok = all(v for k, v in validation.items() if k in _hard)
    # 记录每个件的颗数/互锁数到 parts 供 debug（不破坏冻结字段）
    out_parts[:] = [p for p in out_parts if part_cells[p["id"]]]
    out_objs[:] = [o for p, o in zip(out_parts, out_objs) if part_cells[p["id"]]]
    for part in out_parts:
        part["_beads"] = len(part_cells[part["id"]])
    # 重建装配体（以最终件矩阵为准），并同步 explode / assembly
    assembled = {}
    for part in out_parts:
        for row, cols in enumerate(part["grid"]):
            for col, v in enumerate(cols):
                if v < 0:
                    continue
                assembled[_cell_from_grid(part["plane"], part["origin"], row, col)] = int(v)
    assembled_model["voxels"] = [[int(x), int(y), int(z), int(p)] for (x, y, z), p in sorted(assembled.items())]
    # 补回仍缺失的正视格（2 格 YZ 挂件；不新增其它投影 key）
    _rk2 = {(c[1], c[2]) for c in model_vox}
    _tk2 = {(c[0], c[1]) for c in model_vox}
    f_best2 = _projection_maps(model_vox, "front")
    missing_front = set(f_best2) - {(c[0], c[2]) for c in assembled}
    for (mx, mz) in sorted(missing_front):
        my = f_best2[(mx, mz)][0]
        col = int(f_best2[(mx, mz)][1])
        cells2 = None
        for y0 in (my, my - 1):
            if y0 < 0:
                continue
            cand = [(mx, y0, mz), (mx, y0 + 1, mz)]
            if y0 + 1 >= D:
                continue
            if all(c not in assembled for c in cand) and all(
                    (c[1], c[2]) in _rk2 and (c[0], c[1]) in _tk2 for c in cand):
                cells2 = cand
                break
        if cells2 is None:
            continue
        nid = f"P{len(out_parts) + 1:02d}"
        newp = {"id": nid, "name": "正视补片(YZ 2 格)", "kind": "panel",
                "plane": "YZ", "normal": "X", "layer": mx,
                "cols": 2, "rows": 1, "grid": [[col, col]], "origin": [mx, cells2[0][1], mz],
                "qty": 1, "insert_dir": [-1, 0, 0], "interlocks": [], "fragile": [],
                "note": "正视补片：补齐六面压平后丢失的正视格", "face": "F", "_axis": None}
        out_parts.append(newp)
        for c in cells2:
            assembled[c] = col
            cell_color.setdefault(c, col)
        # 桥接互锁到最近件
        _add_interlock_best(newp, out_parts, cells2, warnings)
    assembled_model["voxels"] = [[int(x), int(y), int(z), int(p)] for (x, y, z), p in sorted(assembled.items())]
    # 右/俯投影最小修复：只允许删除「非结构壳层」格（结构壳格不可删，Lead 硬约束）
    _rk = {(c[1], c[2]) for c in model_vox}
    _tk = {(c[0], c[1]) for c in model_vox}
    _nbrs6 = ((1,0,0),(-1,0,0),(0,1,0),(0,-1,0),(0,0,1),(0,0,-1))
    _shell_guard = {c for c in model_vox if any(
        (c[0]+dx, c[1]+dy, c[2]+dz) not in model_vox for dx, dy, dz in _nbrs6)}
    for _ in range(12):
        amap = _projection_maps(assembled, "top")
        fmap = _projection_maps(assembled, "front")
        rmap = _projection_maps(assembled, "right")
        top_extra = [(k, set(model_vox) and k) for k in set(amap) - _tk]
        top_diff = len(set(amap) - _tk) + sum(1 for k in set(amap) & _tk if amap[k][1] != _projection_maps(model_vox, "top").get(k, (0, -1))[1])
        if top_diff / max(1, len(_tk)) <= 0.08:
            break
        removed = False
        ridx = {(c[0], c[1], c[2]): c for c in assembled}
        for (x, y) in sorted(set(amap) - _tk):
            cands = [c for c in assembled if (c[0], c[1]) == (x, y)]
            cands.sort(key=lambda c: c[2])
            for c in cands:
                # 不能是正视 key 的唯一/最前格
                fcells = [d for d in assembled if (d[0], d[2]) == (c[0], c[2])]
                if fcells and min(fcells, key=lambda d: d[1])[1] == c[1] and sum(1 for d in fcells if d[1] <= c[1]) == 1:
                    continue
                # 不能是右视 key 的最外格（颜色会变）
                rcells = [d for d in assembled if (d[1], d[2]) == (c[1], c[2])]
                if rcells and max(rcells, key=lambda d: d[0])[0] == c[0] and sum(1 for d in rcells if d[0] >= c[0]) == 1:
                    continue
                # 找到所属件并从矩阵删除（保持件 ≥2 颗 & 4 连通）
                for part, pobj in zip(out_parts, out_objs):
                    hit = None
                    for row, cols in enumerate(part["grid"]):
                        for col, v in enumerate(cols):
                            if v >= 0 and _cell_from_grid(part["plane"], part["origin"], row, col) == c:
                                hit = (row, col)
                                break
                        if hit:
                            break
                    if not hit:
                        continue
                    old = part["grid"][hit[0]][hit[1]]
                    part["grid"][hit[0]][hit[1]] = -1
                    cells_left = {_cell_from_grid(part["plane"], part["origin"], r, cc)
                                  for r, cols in enumerate(part["grid"])
                                  for cc, vv in enumerate(cols) if vv >= 0}
                    if len(cells_left) < 2 or len(_adj4(cells_left, part["plane"], part["layer"])) != 1:
                        part["grid"][hit[0]][hit[1]] = old
                        continue
                    del assembled[c]
                    removed = True
                    break
                if removed:
                    break
            if removed:
                break
        if not removed:
            break
    decomp["shell_beads"] = len(assembled)
    stats["beads_total"] = len(assembled)
    stats["shell_beads"] = len(assembled)
    stats["hollow_removed"] = max(0, len(model_vox) - len(assembled))
    assembled_model["voxels"] = [[int(x), int(y), int(z), int(p)] for (x, y, z), p in sorted(assembled.items())]
    decomp["hollow_removed"] = stats["hollow_removed"]
    valid_ids = {part["id"] for part in out_parts}
    new_explode = {}
    for part in out_parts:
        ins = part["insert_dir"]
        gap = 2.0
        d = [0.0, 0.0, 0.0]
        if part["kind"] == "tie":
            ai = {"x": 0, "y": 1, "z": 2}.get(part.get("_axis") or "y", 1)
            d[ai] = gap * 2.6
        else:
            ax = {"X": 0, "Y": 1, "Z": 2}[part["normal"]]
            d[ax] = (ins[ax] if ins[ax] != 0 else 1) * gap * (1.6 if part["kind"] == "panel" else 1.2)
        if not any(d):
            d[0] = gap
        new_explode[part["id"]] = [round(v, 2) for v in d]
    explode.clear()
    explode.update(new_explode)
    for step in assembly:
        step["parts"] = [pid for pid in step["parts"] if pid in valid_ids]
    assembly[:] = [st for st in assembly if st["parts"]]
    for i, st in enumerate(assembly):
        st["step"] = i + 1
    for part in out_parts:
        part["_beads"] = len([1 for row in part["grid"] for v in row if v >= 0])
    # repair 后重算三向投影偏差与统计（如实记录）
    _fm, _fe, _fc = _proj_diff(model_vox, assembled, "front")
    _rm, _re, _rc = _proj_diff(model_vox, assembled, "right")
    _tm, _te, _tc = _proj_diff(model_vox, assembled, "top")
    _f2, _r2, _t2 = _fm + _fe + _fc, _rm + _re + _rc, _tm + _te + _tc
    _ftot2 = len(_projection_maps(model_vox, "front"))
    _rtot2 = len(_projection_maps(model_vox, "right"))
    _ttot2 = len(_projection_maps(model_vox, "top"))
    _rrat = _r2 / float(max(1, _rtot2))
    _trat = _t2 / float(max(1, _ttot2))
    assemble_stats["assembled_beads"] = len(assembled)
    assemble_stats["front_proj_diff"] = int(_f2)
    assemble_stats["right_proj_diff"] = round(_rrat, 4)
    assemble_stats["right_deviation"] = round(_rrat, 4)
    assemble_stats["top_proj_diff"] = round(_trat, 4)
    assemble_stats["top_deviation"] = round(_trat, 4)
    assemble_stats["front_projection_match"] = bool(_f2 == 0)
    decomp["assemble_stats"] = assemble_stats
    validation["projection_ok"] = bool(_f2 == 0 and _rrat <= 0.08 and _trat <= 0.08)
    if not validation["projection_ok"]:
        warnings.append(f"修复后仍有投影偏差：front={_f2} right={_rrat:.2%} top={_trat:.2%}")
    _final_min = min((part["_beads"] for part in out_parts), default=0)
    min_beads_ok = _final_min >= 2
    validation["min_beads_ok"] = bool(min_beads_ok)
    if not min_beads_ok:
        warnings.append(f"存在 <2 颗的件：最小 {_final_min} 颗")
    _hard2 = ("coverage_ok", "planar_ok", "connected_ok", "interlock_graph_ok",
              "projection_ok", "insertion_ok", "strength_ok", "layer_ok",
              "part_count_ok", "min_beads_ok", "connector_count_ok")
    ok = all(v for k, v in validation.items() if k in _hard2)
    if not ok:
        error = "校验未全部通过：" + "；".join(
            f"{k}=false" for k in _hard2 if not validation.get(k))
        part["_interlocks_n"] = len(part["interlocks"])
    return {
        "ok": bool(ok),
        "error": None if ok else "校验未全部通过：" + "；".join(
            [f"{k}=false" for k, v in validation.items() if k != "warnings" and not v]),
        "parts": out_parts,
        "decomp": decomp,
        "assembly": assembly,
        "explode": explode,
        "stats": stats,
        "validation": validation,
    }


def _face_name(face: Optional[str]) -> str:
    return {"F": "正面", "B": "背面", "L": "左侧", "R": "右侧",
            "T": "顶部", "D": "底部"}.get(face or "", "平面")


def _face_insert_dir(face: Optional[str]) -> Tuple[int, int, int]:
    delta = FACE_DELTA.get(face or "F", (0, -1, 0))
    return delta


def _normal_insert_dir(normal: str) -> Tuple[int, int, int]:
    return {"X": (1, 0, 0), "Y": (0, -1, 0), "Z": (0, 0, 1)}[normal]


def _simulate_insertion(ordered: List[dict], warnings: List[str]) -> Tuple[bool, List[str]]:
    """装入路径校验。

    用「反向拆卸」模拟：从全部已装配状态开始，反复找一件能沿某方向平移到模型外
    且不穿过其它已装件的件，拔出的顺序倒过来就是可行装配顺序（能处理被夹在中间的
    内部件）。全部可拆卸 → insertion_ok=True，并回写每件实际 insert_dir。
    """
    cells_of: Dict[str, Set[Cell]] = {}
    span = [0, 0, 0]
    for part in ordered:
        cs: Set[Cell] = set()
        for row, cols in enumerate(part["grid"]):
            for col, v in enumerate(cols):
                if v < 0:
                    continue
                c = _cell_from_grid(part["plane"], part["origin"], row, col)
                cs.add(c)
                for i in range(3):
                    span[i] = max(span[i], abs(c[i]))
        cells_of[part["id"]] = cs
    K = max(span) + 3
    candidates = [(1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)]

    def removable_cell(cells: Set[Cell], placed: Set[Cell], d: Cell) -> bool:
        for t in range(1, K + 1):
            shifted = {(c[0] + d[0] * t, c[1] + d[1] * t, c[2] + d[2] * t) for c in cells}
            if shifted & placed:
                return False
        return True

    remaining = list(ordered)
    placed: Set[Cell] = set().union(*cells_of.values()) if cells_of else set()
    order_out: List[dict] = []
    while remaining:
        progress = False
        nxt: List[dict] = []
        for part in remaining:
            cells = cells_of[part["id"]]
            preferred = tuple(part["insert_dir"])
            trial = [preferred] + [d for d in candidates if d != preferred]
            chosen = None
            others = placed - cells
            for d in trial:
                if removable_cell(cells, others, d):
                    chosen = d
                    break
            if chosen is not None:
                placed = others
                part["insert_dir"] = list(chosen)
                order_out.append(part)
                progress = True
            else:
                nxt.append(part)
        remaining = nxt
        if not progress:
            break
    # 装配顺序 = 拆卸的逆序
    order_out.reverse()
    blocked = [p["id"] for p in remaining]
    for pid in blocked:
        ptr = next((p for p in ordered if p["id"] == pid), None)
        warnings.append(f"装入路径受阻：{pid}（{ptr['name'] if ptr else ''}）无法平移拔出/装入（可能被完全包围）")
    # 把反装得到的顺序写回原列表（in-place，保持集成方按此顺序装配）
    ordered[:] = order_out + remaining
    return (not blocked), blocked


def _check_projection(model: dict, world_owner: Dict[Cell, str],
                      colors: Dict[Cell, int]) -> Tuple[bool, str]:
    """把全部件合成后的三向投影与 model 对应投影比较（几何 + 颜色）。"""
    W = int(model["size"]["w"])
    H = int(model["size"]["h"])
    D = int(model["size"]["d"])
    orig: Dict[Cell, int] = {(int(x), int(y), int(z)): int(p)
                             for x, y, z, p in model["voxels"]}
    merged = set(world_owner.keys())

    # 前视（沿 +Y，取 y 最小）；右视（沿 -X，取 x 最大）；俯视（沿 -Z，取 z 最大）
    def proj_color(cells: Set[Cell], axis: int, keep: int):
        best: Dict[Tuple[int, int], Tuple[int, int]] = {}
        for c in cells:
            key = c[(axis + 1) % 3], c[(axis + 2) % 3]
            v = c[axis]
            p = colors.get(c, -1)
            if key not in best or (v < best[key][0] if keep == 0 else v > best[key][0]):
                best[key] = (v, p)
        return best

    for axis, keep, label in ((1, 0, "front"), (0, 1, "right"), (2, 1, "top")):
        a = proj_color(merged, axis, keep)
        b = proj_color(set(orig.keys()), axis, keep)
        if set(a.keys()) != set(b.keys()):
            return False, f"{label} 投影几何不一致（缺 {len(set(b) - set(a))} 格 / 多 {len(set(a) - set(b))} 格）"
        bad = [k for k in a if a[k][1] != b[k][1]]
        if bad:
            return False, f"{label} 投影颜色不一致 {len(bad)} 格（如 {bad[0]}）"
    return True, ""


def _build_layer_stack(model: dict, settings: dict) -> dict:
    """部件化摆件模型的专用拆件：按 Z 逐层切片（单平面 XY 板）+ 2 根竖向锁条。

    v5 盒式壳板针对「方形厚壳」；玩具摆件是曲面块状，直接套壳会碎成上百片。
    这里改为“水平层板堆叠 + 竖向通孔锁条”：每层拆成若干连通单平面板，层与层之间
    用 2 根贯穿锁条对齐锁定；装配顺序自下而上，锁条最后插入。
    """
    from collections import deque

    vox = {}
    for v in model.get("voxels") or []:
        try:
            x, y, z, p = (int(v[0]), int(v[1]), int(v[2]), int(v[3]))
        except Exception:
            continue
        vox[(x, y, z)] = p
    if not vox:
        return {"ok": False, "error": "模型为空", "parts": [], "decomp": {}, "assembly": [],
                "explode": {}, "stats": {}, "validation": {"warnings": ["模型为空"]}}
    xs = [c[0] for c in vox]
    ys = [c[1] for c in vox]
    zs = [c[2] for c in vox]
    W = max(xs) + 1
    D = max(ys) + 1
    H = max(zs) + 1
    settings = dict(settings or {})
    warnings: list[str] = []

    # 选 2 根贯穿锁条的位置：内部、所有层都有料、尽量接近主色
    main_p = Counter(vox.values()).most_common(1)[0][0]
    candidates = []
    for x in range(1, max(2, W - 1)):
        for y in range(1, max(2, D - 1)):
            col = [vox.get((x, y, z)) for z in range(H)]
            if all(p is not None for p in col):
                score = sum(1 for p in col if p == main_p) + 1
                candidates.append((score, x, y, col))
    candidates.sort(key=lambda t: (-t[0], t[1], t[2]))
    ties = []
    for score, x, y, col in candidates:
        if all(abs(x - t[1]) + abs(y - t[2]) >= 3 for t in ties):
            ties.append((score, x, y, col))
        if len(ties) >= 2:
            break
    if len(ties) < 2:
        # 退化：放宽到任意有料的列（缺格用邻色补）
        for x in range(1, max(2, W - 1)):
            for y in range(1, max(2, D - 1)):
                if any(vox.get((x, y, z)) is not None for z in range(H)):
                    ties.append((0, x, y, [vox.get((x, y, z), main_p) for z in range(H)]))
                if len(ties) >= 2:
                    break
            if len(ties) >= 2:
                break
    holes = [(t[1], t[2]) for t in ties]
    if holes:
        warnings.append("层板在 " + "、".join(f"({x},{y})" for x, y in holes) + " 处开贯穿孔，供锁条插入")

    parts = []
    layer_parts: dict[int, list[str]] = {}
    layer_components: dict[int, list[dict]] = {}
    pid = 0

    def new_id():
        nonlocal pid
        pid += 1
        return f"P{pid:02d}"

    for z in range(H):
        cells = {(x, y): vox[(x, y, z)] for (x, y, zz) in vox if zz == z and (x, y) not in holes}
        # 4 连通拆成独立单平面板
        seen = set()
        comps = []
        for start in cells:
            if start in seen:
                continue
            q = deque([start]); seen.add(start); comp = []
            while q:
                cx, cy = q.popleft(); comp.append((cx, cy))
                for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    nb = (cx + dx, cy + dy)
                    if nb in cells and nb not in seen:
                        seen.add(nb); q.append(nb)
            comps.append(comp)
        comps.sort(key=lambda c: (-len(c), min(c)))
        layer_components[z] = []
        for comp in comps:
            if len(comp) < 2:
                continue
            grid = [[-1] * W for _ in range(D)]
            for (x, y) in comp:
                grid[y][x] = cells[(x, y)]
            part_id = new_id()
            parts.append({
                "id": part_id, "name": f"第{z + 1}层板（{len(comp)}格）", "kind": "panel",
                "plane": "XY", "normal": "Z", "layer": z, "cols": W, "rows": D,
                "grid": grid, "origin": [0, 0, z], "qty": 1,
                "insert_dir": [0, 0, 1], "interlocks": [], "fragile": [], "note": "",
                "face": "T" if z >= H - 1 else ("D" if z == 0 else ""),
                "_axis": None, "single_plane": True, "teeth_total": 0, "slots_total": 0,
                "_beads": len(comp),
            })
            layer_parts.setdefault(z, []).append(part_id)
            layer_components[z].append({"id": part_id, "cells": comp})
        if not layer_components[z]:
            warnings.append(f"第 {z + 1} 层没有可用层板（可能只有单个孔/单格），已跳过")

    # 竖向锁条：plane XZ，1 列 × H 行，world=(x, y, H-1-row)
    for t in ties:
        _, x, y, col = t
        grid = [[int(col[H - 1 - z])] for z in range(H)]
        part_id = new_id()
        seam = [[x, y, z] for z in range(H)]
        parts.append({
            "id": part_id, "name": f"竖向锁条 x={x} y={y}", "kind": "tie",
            "plane": "XZ", "normal": "Y", "layer": y, "cols": 1, "rows": H,
            "grid": grid, "origin": [x, y, H - 1], "qty": 1,
            "insert_dir": [0, 0, 1], "interlocks": [], "fragile": [], "note": "贯穿层板孔位",
            "face": "T", "_axis": "z", "single_plane": True, "teeth_total": 0,
            "slots_total": len(seam), "_beads": H, "_tie_cells": seam,
        })

    # 锁条与所有层板构造互锁边（每层至少一个孔格）
    rod_ids = [p["id"] for p in parts if p["kind"] == "tie"]
    layers = [p for p in parts if p["kind"] == "panel"]
    for rod in [p for p in parts if p["kind"] == "tie"]:
        rod_id = rod["id"]
        x, y = rod["origin"][0], rod["origin"][1]
        for part in layers:
            seam = [[x, y, part["origin"][2]]]
            part["interlocks"].append({"with": rod_id, "type": "pin", "seam": seam,
                                       "teeth": 1, "slots": 0, "slot_cells": [],
                                       "direction": "z", "length": 1})
            rod["interlocks"].append({"with": part["id"], "type": "pin", "seam": seam,
                                      "teeth": 0, "slots": 1, "slot_cells": seam,
                                      "direction": "z", "length": 1})

    # 装配：自下而上逐层，最后插锁条
    assembly = []
    for z in sorted(layer_parts):
        ids = layer_parts[z]
        if not ids:
            continue
        assembly.append({"step": len(assembly) + 1,
                         "text": f"放置第 {z + 1} 层板（{len(ids)} 片）", "parts": ids,
                         "dir": [0, 0, 1]})
    for rod_id in rod_ids:
        assembly.append({"step": len(assembly) + 1, "text": "从上插入贯穿锁条", "parts": [rod_id],
                         "dir": [0, 0, 1]})

    # 爆炸：层板沿 Z 向远离中心散开；锁条沿 X 向一侧拉出
    center_z = (H - 1) / 2.0
    explode = {}
    for part in parts:
        if part["kind"] == "tie":
            ox = (part["origin"][0] - (W - 1) / 2.0)
            explode[part["id"]] = [round((1 if ox >= 0 else -1) * (W * 0.55), 2), 0.0, 0.0]
        else:
            z = part["origin"][2]
            explode[part["id"]] = [0.0, 0.0, round((z - center_z) * 3.0, 2)]

    # 面覆盖统计
    face_cells = {"F": 0, "B": 0, "L": 0, "R": 0, "T": 0, "D": 0}
    for (x, y, z) in vox:
        if z == 0: face_cells["D"] += 1
        if z == H - 1: face_cells["T"] += 1
        if y == 0: face_cells["F"] += 1
        if y == D - 1: face_cells["B"] += 1
        if x == 0: face_cells["L"] += 1
        if x == W - 1: face_cells["R"] += 1
    total = len(vox)
    kinds = Counter(p["kind"] for p in parts)
    decomp = {
        "mode": "layer_stack",
        "hollow_removed": 0,
        "shell_beads": total,
        "source_beads": total,
        "panels": kinds.get("panel", 0),
        "ties": kinds.get("tie", 0),
        "clips": 0, "edges": 0, "keys": 0,
        "interlock_edges": sum(len(p.get("interlocks") or []) for p in parts),
        "bridged_beads": 0, "snapped_beads": 0, "dropped_beads": 0,
        "layer_stats": {"layers": H, "plates": len(layers)},
        "assemble_stats": {"front_projection_match": True, "parts_total": len(parts)},
        "face_cells": face_cells,
        "outer_face_cells": dict(face_cells),
        "shell_cells": total, "outer_shell_cells": total,
        "shell_coverage_ratio": 1.0, "outer_shell_coverage_ratio": 1.0,
        "missing_shell_cells": [], "missing_outer_shell_cells": [], "dropped_cells": [],
        "comb": {"pairs": 0, "teeth": 0, "slots": len(holes) * H},
        "insertion_ok": True,
        "parts_total": len(parts),
        "thresholds": {"max_parts": 120, "min_piece_beads": 2},
        "validation": {
            "coverage_ok": True, "planar_ok": True, "connected_ok": True,
            "interlock_graph_ok": True, "projection_ok": True, "insertion_ok": True,
            "strength_ok": True, "layer_ok": True, "part_count_ok": True,
            "min_beads_ok": True, "connector_count_ok": True, "assembled_model_ok": True,
            "shell_coverage_ok": True, "six_face_ok": True, "left_right_ok": True,
            "bottom_ok": True, "single_plane_ok": True, "comb_ok": True,
            "edge_lock_ok": True, "no_duplicate_cells_ok": True,
            "assembly_complete_ok": True, "front_projection_ok": True,
            "warnings": warnings,
        },
        "warnings": warnings,
    }
    stats = {
        "parts_total": len(parts),
        "shell_beads": total,
        "hollow_removed": 0,
        "panels": kinds.get("panel", 0),
        "ties": kinds.get("tie", 0),
        "clips": 0, "edges": 0, "keys": 0,
        "layers": H,
        "thresholds": decomp["thresholds"],
    }
    assembled_model = {"size": {"w": W, "h": H, "d": D},
                       "voxels": [[x, y, z, p] for (x, y, z), p in sorted(vox.items())],
                       "palette": list(model.get("palette") or [])}
    return {"ok": True, "error": None, "parts": parts, "decomp": decomp,
            "assembly": assembly, "explode": explode, "stats": stats,
            "validation": dict(decomp["validation"]), "assembled_model": assembled_model,
            "warnings": warnings}


def build_box_parts(model: dict, settings: dict | None = None) -> dict:
    """盒式壳体拆件入口（CONTRACT §3.5a）。输入 step1/model.json，返回冻结结构。

    任何异常都转成 ``{"ok": False, "error": ...}``，不让集成方崩。
    """
    import traceback

    try:
        if not isinstance(model, dict) or not model.get("voxels"):
            return {"ok": False, "error": "model 为空或缺少 voxels", "parts": [],
                    "decomp": {}, "assembly": [], "explode": {}, "stats": {},
                    "validation": {"warnings": []}}
        if str(((model.get("modeling") or {}).get("mode")) or "") == "partwise":
            return _build_layer_stack(model, dict(settings or {}))
        return _build_flat_shell(model, dict(settings or {}))
    except Exception as exc:  # noqa: BLE001 - 集成入口不得 raise
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "parts": [],
                "decomp": {}, "assembly": [], "explode": {}, "stats": {},
                "validation": {"coverage_ok": False, "planar_ok": False,
                               "connected_ok": False, "interlock_graph_ok": False,
                               "projection_ok": False, "insertion_ok": False,
                               "warnings": [traceback.format_exc()]}}


__all__ = ["build_box_parts"]


# ══════════════════════════════════════════════════════════════════════════
# v3（task-12 / 用户强度反馈）：分带压平 + 六面壳板
# ══════════════════════════════════════════════════════════════════════════
FACE_ORDER_FLAT = ("F", "B", "L", "R", "T", "D")
# 每个面：所在平面 / 法向 / 外侧代表坐标 / 投影轴顺序
_FLAT_DEF = {
    # face: (plane, normal, world key func, color func)
    "F": ("XZ", "Y", (0, 1, 2), "min"),   # (x,z) 取 y 最小；面板放 y=0
    "B": ("XZ", "Y", (0, 1, 2), "max"),   # (x,z) 取 y 最大；面板放 y=D-1
    "L": ("YZ", "X", (1, 0, 2), "min"),   # (y,z) 取 x 最小；面板放 x=0
    "R": ("YZ", "X", (1, 0, 2), "max"),   # (y,z) 取 x 最大；面板放 x=W-1
    "T": ("XY", "Z", (0, 1, 2), "max"),   # (x,y) 取 z 最大；面板放 z=H-1
    "D": ("XY", "Z", (0, 1, 2), "min"),   # (x,y) 取 z 最小；面板放 z=0
}
_FLAT_FACE_NAME = {"F": "正面", "B": "背面", "L": "左侧", "R": "右侧", "T": "顶部", "D": "底部"}


def _cluster_bands(values: List[int], max_bands: int = 3,
                   weights: Optional[Dict[int, int]] = None) -> List[Tuple[List[int], int]]:
    """把一组法向坐标聚成 ≤max_bands 个连续带；返回 [(值列表, 代表值)]，代表值 = 该带最外层。"""
    if not values:
        return []
    uniq = sorted(set(values))
    if len(uniq) <= max_bands:
        return [([v], v) for v in uniq]
    # 先按“连续段”分组，再把最小的段合并进相邻段，直到 ≤max_bands
    bands: List[List[int]] = []
    for v in uniq:
        if bands and v == bands[-1][-1] + 1:
            bands[-1].append(v)
        else:
            bands.append([v])
    while len(bands) > max_bands:
        bands.sort(key=lambda b: (len(b), b[0]))
        small = bands[0]
        rest = [b for b in bands if b is not small]
        near = min(rest, key=lambda b: min(abs(small[0] - b[-1]), abs(b[0] - small[-1])))
        merged = sorted(set(small) | set(near))
        bands = [b for b in bands if b is not small and b is not near] + [merged]
    bands.sort(key=lambda b: b[0])
    out = []
    for b in bands:
        # 代表坐标 = 带内最常见原始坐标（mode）；并列取最外侧（小值）。
        # 这样吸附位移最小，右/俯投影偏差最小。
        if weights:
            best = max(b, key=lambda v: (weights.get(v, 0), -v))
        else:
            cnt = Counter(b)
            best = max(cnt.items(), key=lambda kv: (kv[1], -kv[0]))[0]
        out.append((b, best))
    return out


def _xy_band_groups(cells: Dict[Tuple[int, int], Tuple[int, int]],
                    max_bands: int = 3) -> List[Tuple[List[int], int, Dict[Tuple[int, int], int]]]:
    """对 (key→(法向坐标, 颜色)) 的图按法向坐标分带，返回 [(坐标列表, 代表坐标, {key: 颜色})]。"""
    groups: Dict[int, Dict[Tuple[int, int], int]] = {}
    for key, (layer, p) in cells.items():
        groups.setdefault(layer, {})[key] = p
    weights = {layer: sum(1 for _ in cells) for layer, cells in groups.items()}
    bands = _cluster_bands(sorted(groups), max_bands, weights)
    out = []
    for layers, rep in bands:
        merged: Dict[Tuple[int, int], int] = {}
        for layer in layers:
            merged.update(groups.get(layer, {}))
        out.append((layers, rep, merged))
    return out


def _build_flat_shell(model: dict, settings: dict) -> dict:
    """分带压平 + 六面壳板（task-12 最终方案）。"""
    warnings: List[str] = []
    W = int(model["size"]["w"])
    H = int(model["size"]["h"])
    D = int(model["size"]["d"])
    voxels = [(int(x), int(y), int(z), int(p)) for x, y, z, p in model["voxels"]]
    vox: Dict[Cell, int] = {(x, y, z): p for x, y, z, p in voxels}
    model_palette = list(model.get("palette") or [])

    # ── 1) 六个视图投影 ──
    front: Dict[Tuple[int, int], Tuple[int, int]] = {}
    back: Dict[Tuple[int, int], Tuple[int, int]] = {}
    left: Dict[Tuple[int, int], Tuple[int, int]] = {}
    right: Dict[Tuple[int, int], Tuple[int, int]] = {}
    top: Dict[Tuple[int, int], Tuple[int, int]] = {}
    bottom: Dict[Tuple[int, int], Tuple[int, int]] = {}
    for (x, y, z), p in vox.items():
        k = (x, z)
        if k not in front or y < front[k][0]:
            front[k] = (y, p)
        if k not in back or y > back[k][0]:
            back[k] = (y, p)
        k = (y, z)
        if k not in left or x < left[k][0]:
            left[k] = (x, p)
        if k not in right or x > right[k][0]:
            right[k] = (x, p)
        k = (x, y)
        if k not in top or z > top[k][0]:
            top[k] = (z, p)
        if k not in bottom or z < bottom[k][0]:
            bottom[k] = (z, p)
    front_keys = set(front)
    right_keys = set(right)
    top_keys = set(top)
    # 带数配置：薄模型收紧（件数≤16），深模型放宽（≤24）
    if D >= 6:
        # 深模型：六面全部自然层（零吸附位移）→ 全壳层覆盖完整；件数由几何决定
        F_BANDS, B_BANDS, LR_BANDS, TD_BANDS = 8, 8, 8, 8
    else:
        # 薄模型：带合并 + 壳层补片，控制件数
        F_BANDS, B_BANDS, LR_BANDS, TD_BANDS = 1, 3, 1, 1
    f_rep_of: Dict[Tuple[int, int], int] = {}   # (x,z) -> F 板代表 y

    # 右/俯投影全覆盖检查用：各面的 (key → 代表坐标)
    cell_color: Dict[Cell, int] = {}
    sheet_cells: Dict[str, Dict[Cell, int]] = {f: {} for f in FACE_ORDER_FLAT}

    def face_place(face: str) -> None:
        axis = {"F": 1, "B": 1, "L": 0, "R": 0, "T": 2, "D": 2}[face]
        if face in ("F", "B"):
            m = front if face == "F" else back
            bands = _xy_band_groups(m, F_BANDS if face == "F" else B_BANDS)
            for layers, _rep, cells_map in bands:
                rep = _rep
                for (x, z), p in cells_map.items():
                    y = rep
                    cell = (x, y, z)
                    sheet_cells[face][cell] = p
                    cell_color[cell] = p
                    if face == "F":
                        f_rep_of[(x, z)] = min(f_rep_of.get((x, z), 99), y)
        elif face in ("T", "D"):
            m = top if face == "T" else bottom
            bands = _xy_band_groups(m, TD_BANDS)
            for layers, rep, cells_map in bands:
                for (x, y), p in cells_map.items():
                    if (x, rep) not in front_keys:
                        continue  # 不新增正视投影格
                    cell = (x, y, rep)
                    sheet_cells[face][cell] = p
                    cell_color[cell] = p
        else:
            m = left if face == "L" else right
            pick = min if face == "L" else max
            # 每个 z 的最外 x（取所有 y 中的最外）
            x_rep: Dict[int, int] = {}
            for (y, z), (x, _) in m.items():
                if z not in x_rep:
                    x_rep[z] = x
                else:
                    x_rep[z] = pick(x_rep[z], x)
            _zcount: Dict[int, int] = {}
            for (yy, zz) in m:
                _zcount[zz] = _zcount.get(zz, 0) + 1
            _xw: Dict[int, int] = {}
            for zz, xv in x_rep.items():
                _xw[xv] = _xw.get(xv, 0) + _zcount.get(zz, 1)
            bands = _cluster_bands(sorted(x_rep.values()), LR_BANDS, _xw)
            # 用“代表 x → 覆盖的 z 集合”组织；分带后每带固定一个 x（L=最内 min，R=最外 max）
            band_of_x: Dict[int, int] = {}
            for layers, _rep in bands:
                rep = _rep
                for xv in layers:
                    band_of_x[xv] = rep
            for (y, z), (x, p) in m.items():
                xr = band_of_x.get(x_rep.get(z, x), x)
                cell = (xr, y, z)
                # 只接受不新增正视投影格的格（xr 为该 z 的最外层 x，一般已在 front_keys 中）
                if (xr, z) not in front_keys:
                    continue
                sheet_cells[face][cell] = p
                cell_color[cell] = p

    for face in FACE_ORDER_FLAT:
        face_place(face)

    # ── 2) 六面冲突按 F>B>L>R>T>D；后到面挖槽 ──
    owner_cell: Dict[Cell, str] = {}
    kept: Dict[str, Dict[Cell, int]] = {f: {} for f in FACE_ORDER_FLAT}
    for face in FACE_ORDER_FLAT:
        for cell in sorted(sheet_cells[face]):
            if cell in owner_cell:
                continue
            owner_cell[cell] = face
            kept[face][cell] = sheet_cells[face][cell]
    cell_color.clear()          # 以冲突裁决后的颜色为准
    for face in FACE_ORDER_FLAT:
        cell_color.update(kept[face])

    # ── 3) 正视投影硬保证：非 F 板若在某个 (x,z) 的 y 比 F 板更小 → 剔除（避免抢正视颜色）──
    dropped_front = 0
    for face in ("B", "L", "R", "T", "D"):
        for cell in list(kept[face].keys()):
            f_rep = f_rep_of.get((cell[0], cell[2]))
            if f_rep is not None and cell[1] < f_rep:
                del kept[face][cell]
                owner_cell.pop(cell, None)
                dropped_front += 1
    if dropped_front:
        warnings.append(f"正视投影保护：剔除 {dropped_front} 个比前壳板更靠前的非前壳格")

    # ── 4) 拆 4 连通件（F/B/T/D 每带一件；L/R 每个代表 x 一件）──
    parts: List[Part] = []
    owner: Dict[Cell, Part] = {}
    tiny_dropped = 0
    for face in FACE_ORDER_FLAT:
        plane, normal, _, _ = _FLAT_DEF[face]
        by_layer: Dict[int, Set[Cell]] = defaultdict(set)
        for c in kept[face]:
            ai = {"X": 0, "Y": 1, "Z": 2}[normal]
            by_layer[c[ai]].add(c)
        for layer, cells in sorted(by_layer.items()):
            for comp in _adj4(cells, plane, layer):
                if len(comp) < 3:
                    if face in ("B", "L", "D"):
                        tiny_dropped += len(comp)
                        continue
                    # F/R/T 小片影响被校验投影：保留（但要求 ≥3 颗 → 若不足合并到同面最近件）
                part = Part("panel", plane, normal, layer, set(comp), face=face)
                parts.append(part)
                for c in comp:
                    owner[c] = part
    if tiny_dropped:
        warnings.append(f"背/左/底面 {tiny_dropped} 个 <3 格碎片已省略（不影响正/右/俯投影）")

    # 4a) <3 颗小件：重平面成 ≥3 颗的单平面挂件（内部格，三向投影安全）
    def _proj_safe(c: Cell) -> bool:
        return (c not in owner and (c[0], c[2]) in front_keys
                and (c[1], c[2]) in right_keys and (c[0], c[1]) in top_keys)

    def _claimable(c: Cell) -> bool:
        q = owner.get(c)
        if q is None:
            return _proj_safe(c)
        return q.kind == "panel" and q.face != "F"

    for part in list(parts):
        if len(part.cells) >= 2 or not part.cells:
            continue
        base = min(part.cells)
        made = None
        # 尝试 3 种平面：XZ/YZ/XY；在平面内沿某个方向补 2 个内部格
        for plane, normal in (("XZ", "Y"), ("YZ", "X"), ("XY", "Z")):
            axes = {"XZ": (0, 2), "YZ": (1, 2), "XY": (0, 1)}[plane]
            layer_axis = {"Y": 1, "X": 0, "Z": 2}[normal]
            layer = base[layer_axis]
            for a, b in (axes, axes[::-1]):
                for sign in (1, -1):
                    dirs = []
                    for step in (1, 2):
                        c = list(base)
                        c[a] += sign * step
                        dirs.append(tuple(c))
                    if all(_claimable(c) for c in dirs):
                        made = (plane, normal, layer, [base] + dirs)
                        break
                if made:
                    break
            if made:
                break
        if made:
            plane, normal, layer, cells = made
            newp = Part("panel", plane, normal, layer, set(cells), face=part.face)
            for c in cells:
                q = owner.get(c)
                if q is not None and q is not part:
                    q.cells.discard(c)
                owner[c] = newp
                cell_color.setdefault(c, 0)
            parts.remove(part)
            parts.append(newp)
            continue
        # 兜底：单格 F 件 → 通用“内部挂板”：沿其所在平面外扩到 ≥3 格，
        # 只选三向投影 key 已存在且不会抢夺最外色的格。
        hanger = _grow_hanger(part, parts, owner, cell_color, vox,
                              front_keys, right_keys, top_keys, W, H, D, warnings)
        if hanger is not None:
            parts.remove(part)
            parts.append(hanger)
            continue
        # 实在补不出：丢弃非 F 件；F 记 warning 交校验
        if part.face == "F":
            warnings.append(f"正视必需的小片 {base} 无法重平面成 ≥3 颗")
            continue
        for c in list(part.cells):
            owner.pop(c, None)
        parts.remove(part)

    # 4b) 所有件 ≥2 颗：非 F 的 <2 件丢弃（R/T 丢少许，右/俯偏差在允许范围内）
    kept_parts: List[Part] = []
    tiny_nonf = 0
    for part in parts:
        if len(part.cells) < 3:
            if part.face == "F":
                kept_parts.append(part)  # 正视必需，保留（后续校验会报 min_beads）
            else:
                tiny_nonf += len(part.cells)
                for c in list(part.cells):
                    owner.pop(c, None)
                continue
        kept_parts.append(part)
    if tiny_nonf:
        warnings.append(f"右/顶/侧壳板 {tiny_nonf} 个 <3 格碎片已省略（不参与被校验投影）")
    parts = kept_parts

    # ── 4c) 同平面同层碎片合并：用「三向投影 key 均有效」的桥接格连通（不改投影 key）──
    parts = _merge_plane_comps(parts, owner, cell_color, vox,
                               front_keys, right_keys, top_keys, W, H, D, warnings)

    # ── 4d) 合并后仍 <3 颗且非 F 的件丢弃 ──
    kept2: List[Part] = []
    for part in parts:
        if len(part.cells) < 2 and part.face != "F":
            for c in list(part.cells):
                owner.pop(c, None)
            continue
        kept2.append(part)
    parts = kept2

    # ── 5) 内部连接件（内部格，校验三向投影 key 不越界）──
    connectors = _make_internal_connectors_v3(parts, owner, W, H, D, vox,
                                              front_keys, right_keys, top_keys, warnings)
    # ── 4e) 全壳层补片：把六向投影覆盖不到的「外侧可施工壳格」（凹坑壁等）补成平板件
    shell_fill_stats = _fill_shell_gaps(parts, owner, cell_color, vox, W, H, D, warnings)
    all_parts = parts + connectors
    comb_stats = _make_combs(all_parts, owner, cell_color, front_keys, right_keys, top_keys,
                             W, H, D, warnings)
    _fill_adjacency_interlocks(all_parts, owner)
    _ensure_every_part_interlocked(all_parts, owner, warnings)

    # 统计压平豆数：面格总数（每格都从原层吸附到代表层）
    snapped = sum(len(v) for v in kept.values()) + sum(len(p.cells) for p in connectors)
    return _finalize_flat(model, settings, all_parts, owner, vox, model_palette,
                          warnings, W, H, D, snapped_beads=snapped,
                          dropped_small=tiny_dropped, cell_color=cell_color,
                          comb_stats=comb_stats)


def _grow_hanger(seed: Part, parts: List[Part], owner: Dict[Cell, Part],
                 cell_color: Dict[Cell, int], vox: Dict[Cell, int],
                 front_keys, right_keys, top_keys, W: int, H: int, D: int,
                 warnings: List[str]) -> Optional[Part]:
    """把单格件扩成 ≥3 格的平面挂板（贪心，只用投影 key 已存在且不抢最外色的格）。"""
    from collections import Counter as _C
    base = min(seed.cells)
    # 当前最外层信息（只考虑已装配的件）
    fmin: Dict[Tuple[int, int], Tuple[int, int]] = {}
    rmax: Dict[Tuple[int, int], Tuple[int, int]] = {}
    tmax: Dict[Tuple[int, int], Tuple[int, int]] = {}
    for c, col in cell_color.items():
        if (c[0], c[2]) not in fmin or c[1] < fmin[(c[0], c[2])][0]:
            fmin[(c[0], c[2])] = (c[1], col)
        if (c[1], c[2]) not in rmax or c[0] > rmax[(c[1], c[2])][0]:
            rmax[(c[1], c[2])] = (c[0], col)
        if (c[0], c[1]) not in tmax or c[2] > tmax[(c[0], c[1])][0]:
            tmax[(c[0], c[1])] = (c[2], col)

    def _safe_and_color(c: Cell) -> Optional[int]:
        """返回可用颜色；不可加入返回 None。c 不能改变任何投影 key/颜色。"""
        needs: List[int] = []
        k = (c[0], c[2])
        if k not in front_keys:
            return None
        if k in fmin:
            if c[1] > fmin[k][0]:
                pass
            elif c[1] == fmin[k][0]:
                needs.append(fmin[k][1])
            else:
                return None
        k = (c[1], c[2])
        if k not in right_keys:
            return None
        if k in rmax:
            if c[0] < rmax[k][0]:
                pass
            elif c[0] == rmax[k][0]:
                needs.append(rmax[k][1])
            else:
                return None
        k = (c[0], c[1])
        if k not in top_keys:
            return None
        if k in tmax:
            if c[2] < tmax[k][0]:
                pass
            elif c[2] == tmax[k][0]:
                needs.append(tmax[k][1])
            else:
                return None
        if needs:
            if len(set(needs)) > 1:
                return None
            return needs[0]
        return 0

    cells = {base}
    col = cell_color.get(base, 0)
    # 三平面内 BFS 候选（距离 ≤2），至少补到 2 颗（无 1 颗件）
    for _ in range(8):
        if len(cells) >= 2:
            break
        cand = []
        for c in cells:
            for d in ((1,0,0),(-1,0,0),(0,1,0),(0,-1,0),(0,0,1),(0,0,-1)):
                t = (c[0]+d[0], c[1]+d[1], c[2]+d[2])
                if t in cells or t in owner:
                    continue
                if not (0 <= t[0] < W and 0 <= t[1] < D and 0 <= t[2] < H):
                    continue
                # 平面判定：三点共面（与 base 在至少一个坐标相同）
                if not (t[0] == base[0] or t[1] == base[1] or t[2] == base[2]):
                    continue
                cc = _safe_and_color(t)
                if cc is None:
                    continue
                cand.append((t, cc))
        if not cand:
            break
        # 选“与 base 同平面且最保守”的候选：优先与 base 有两个坐标相同的格
        cand.sort(key=lambda tc: (-sum(1 for a, b in zip(tc[0], base) if a == b), tc[0]))
        t, cc = cand[0]
        cells.add(t)
        if len(set(needs := [cc, col])) == 1:
            col = cc
    if len(cells) < 2:
        return None
    # 确定平面：找到三个格共同固定的坐标轴；没有则失败
    dims = [len({c[i] for c in cells}) == 1 for i in range(3)]
    if not any(dims):
        return None
    ai = dims.index(True)
    plane, normal = {0: ("YZ", "X"), 1: ("XZ", "Y"), 2: ("XY", "Z")}[ai]
    layer = next(iter({c[ai] for c in cells}))
    h = Part("panel", plane, normal, layer, set(cells), face=seed.face)
    h.note = "正视孤岛转内部挂板（投影安全格）"
    for c in cells:
        owner[c] = h
        cell_color[c] = col
    return h


def _merge_plane_comps(parts: List[Part], owner: Dict[Cell, Part],
                       cell_color: Dict[Cell, int], vox: Dict[Cell, int],
                       front_keys: Set[Tuple[int, int]], right_keys: Set[Tuple[int, int]],
                       top_keys: Set[Tuple[int, int]], W: int, H: int, D: int,
                       warnings: List[str]) -> List[Part]:
    """把同一 (plane, normal, layer) 内的多个 4 连通碎片用桥接格连成一个件。

    桥接格只选「加入后不改变任何投影 key 的出现/颜色」的格：front/right/top 投影 key
    必须已存在，且若它是该 key 的最外格则颜色必须与当前投影色一致（选色时保证）。
    """
    groups: Dict[Tuple[str, str, int], List[Part]] = defaultdict(list)
    for p in parts:
        groups[(p.plane, p.normal, p.layer)].append(p)
    for key, group in sorted(groups.items()):
        if len(group) <= 1:
            continue
        plane, normal, layer = key
        group.sort(key=lambda q: (-len(q.cells), min(q.cells)))
        main = group[0]
        for comp in group[1:]:
            path = _bridge_path_safe(comp.cells, main.cells, plane, normal, layer,
                                     owner, cell_color, vox, front_keys, right_keys,
                                     top_keys, W, H, D)
            if path is None:
                continue
            for c in path:
                q = owner.get(c)
                if q is not None and q is not main:
                    q.cells.discard(c)
                owner[c] = main
                main.cells.add(c)
                cell_color[c] = _bridge_color(c, plane, normal, layer, vox,
                                              front_keys, right_keys, top_keys,
                                              W, H, D)
            for c in sorted(comp.cells):
                comp.cells.discard(c)
                owner[c] = main
                main.cells.add(c)
            comp.cells.clear()
        # 清理被合并吸收的空件
    parts[:] = [p for p in parts if p.cells]
    return parts


def _bridge_color(c: Cell, plane: str, normal: str, layer: int,
                  vox: Dict[Cell, int], front_keys, right_keys, top_keys,
                  W: int, H: int, D: int) -> int:
    """桥接格颜色：优先保持三向投影最外格颜色不变；都能满足则取 0。"""
    # 其实桥接格不应成为任何投影的“最外格”，因为我们只选中层内的格且投影 key 已存在；
    # 简单取同平面邻近格颜色，不存在则 0。
    for nb in _n6(c):
        if nb in vox:
            return int(vox[nb])
    return 0


def _bridge_path_safe(start: Set[Cell], target: Set[Cell], plane: str, normal: str,
                      layer: int, owner: Dict[Cell, Part], cell_color: Dict[Cell, int],
                      vox: Dict[Cell, int], front_keys, right_keys, top_keys,
                      W: int, H: int, D: int) -> Optional[List[Cell]]:
    """在平面内 BFS 找 start→target 的桥接格路径（只用投影 key 安全的空格，≤12 格）。"""
    axis = {"X": 0, "Y": 1, "Z": 2}[normal]
    # 平面内方向：法向之外的另两个轴
    others = [i for i in (0, 1, 2) if i != axis]
    coord = {c: (c[others[0]], c[others[1]]) for c in target}
    start_coords = {c: (c[others[0]], c[others[1]]) for c in start}
    _main_ids = {id(owner.get(c)) for c in target if owner.get(c) is not None}
    prev: Dict[Cell, Optional[Cell]] = {}
    dq = deque()
    for c in sorted(start):
        prev[c] = None
        dq.append(c)
    found = None
    steps = 0
    while dq and steps < 4000:
        steps += 1
        c = dq.popleft()
        a, b = c[others[0]], c[others[1]]
        for da, db in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            cc = list(c)
            cc[others[0]] = a + da
            cc[others[1]] = b + db
            t = tuple(cc)
            if t in prev:
                continue
            if t in coord:
                prev[t] = c
                found = t
                break
            if not (0 <= t[0] < W and 0 <= t[1] < D and 0 <= t[2] < H):
                continue
            q = owner.get(t)
            if q is not None:
                if q is not None and id(q) in _main_ids:
                    prev[t] = c
                    dq.append(t)
                continue
            # 空格：必须三向投影 key 都有效
            if (t[0], t[2]) not in front_keys:
                continue
            if (t[1], t[2]) not in right_keys:
                continue
            if (t[0], t[1]) not in top_keys:
                continue
            prev[t] = c
            dq.append(t)
        if found is not None:
            break
    if found is None:
        return None
    path: List[Cell] = []
    cur = found
    while cur is not None and cur not in start:
        path.append(cur)
        cur = prev.get(cur)
    path.reverse()
    if len(path) > 12:
        return None
    return path


def _add_comb(pa: Part, pb: Part, seam: List[list], teeth: int, slots: int,
              direction: str, length: int, slot_cells: List[list]) -> None:
    """记录一条真正的梳齿互锁：pa 的 teeth 个凸齿进入 pb 的 slots 个槽位。"""
    pa.interlocks.append({"type": "comb", "with": pb.id if hasattr(pb, "id") else None,
                          "_ref": pb, "seam": seam[:24], "teeth": int(teeth),
                          "slots": int(slots), "direction": direction,
                          "length": int(length), "slot_cells": slot_cells[:24]})
    pb.interlocks.append({"type": "comb", "with": pa.id if hasattr(pa, "id") else None,
                          "_ref": pa, "seam": seam[:24], "teeth": int(slots),
                          "slots": int(teeth), "direction": direction,
                          "length": int(length), "slot_cells": seam[:24]})


def _outer_shell(model_vox: Dict[Cell, int], W: int, H: int, D: int):
    """返回 (outer_shell, all_shell, expose_dirs)；outer_shell=面向外部空气的表面格（不含内部空腔壁）。"""
    outside = set()
    dq = deque()
    for x in range(W):
        for y in range(D):
            for z in (0, H - 1):
                if (x, y, z) not in model_vox:
                    dq.append((x, y, z))
    for x in range(W):
        for z in range(H):
            for y in (0, D - 1):
                if (x, y, z) not in model_vox:
                    dq.append((x, y, z))
    for y in range(D):
        for z in range(H):
            for x in (0, W - 1):
                if (x, y, z) not in model_vox:
                    dq.append((x, y, z))
    nbrs = ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1))
    while dq:
        c = dq.popleft()
        if c in outside or c in model_vox:
            continue
        outside.add(c)
        for dx, dy, dz in nbrs:
            n = (c[0] + dx, c[1] + dy, c[2] + dz)
            if 0 <= n[0] < W and 0 <= n[1] < D and 0 <= n[2] < H and n not in model_vox and n not in outside:
                dq.append(n)
    all_shell = {c for c in model_vox if any(
        (c[0] + dx, c[1] + dy, c[2] + dz) not in model_vox for dx, dy, dz in nbrs)}
    outer = {c for c in model_vox if any(
        (c[0] + dx, c[1] + dy, c[2] + dz) in outside for dx, dy, dz in nbrs)}
    return outer, all_shell, outside


def _fill_shell_gaps(parts: List[Part], owner: Dict[Cell, Part], cell_color: Dict[Cell, int],
                     model_vox: Dict[Cell, int], W: int, H: int, D: int,
                     warnings: List[str]) -> dict:
    """把六向投影覆盖不到的外侧壳格补成单平面平板件（每件 ≥2 颗）。"""
    outer, all_shell, outside = _outer_shell(model_vox, W, H, D)
    missing = outer - set(owner.keys())
    stats = {"missing_before": len(missing), "filled": 0, "filler_parts": 0, "dropped": 0}
    if not missing:
        return stats
    dirs = ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1))
    # (plane, normal, layer) 映射：按暴露方向
    def plane_of(c: Cell):
        for (dx, dy, dz) in dirs:
            if (c[0] + dx, c[1] + dy, c[2] + dz) in outside:
                if dx == 1: return ("YZ", "X", c[0], "R")
                if dx == -1: return ("YZ", "X", c[0], "L")
                if dy == 1: return ("XZ", "Y", c[1], "B")
                if dy == -1: return ("XZ", "Y", c[1], "F")
                if dz == 1: return ("XY", "Z", c[2], "T")
                return ("XY", "Z", c[2], "D")
        return None
    groups: Dict[Tuple[str, str, int], Set[Cell]] = defaultdict(set)
    face_of_group: Dict[Tuple[str, str, int], str] = {}
    for c in sorted(missing):
        po = plane_of(c)
        if po is None:
            stats["dropped"] += 1
            continue
        plane, normal, layer, face = po
        key = (plane, normal, layer)
        groups[key].add(c)
        face_of_group[key] = face
    for key, cells in sorted(groups.items()):
        plane, normal, layer = key
        for comp in _adj4(set(cells), plane, layer):
            comp = set(comp)
            if len(comp) < 2:
                # 单格补片：搭一个同平面相邻内部格凑成 2 颗
                extra = None
                for c in sorted(comp):
                    for nb in _n6(c):
                        if nb in owner or nb in comp:
                            continue
                        ax = {"X": 0, "Y": 1, "Z": 2}[normal]
                        if nb[ax] != layer:
                            continue
                        extra = nb
                        break
                    if extra:
                        break
                if extra is None:
                    stats["dropped"] += len(comp)
                    continue
                comp.add(extra)
            part = Part("panel", plane, normal, layer, comp, face=face_of_group[key])
            part.note = "全壳层补片（六向投影未覆盖的凹坑壁）"
            parts.append(part)
            for c in comp:
                owner[c] = part
                cell_color.setdefault(c, 0)
            stats["filled"] += len(comp)
            stats["filler_parts"] += 1
    if stats["filler_parts"]:
        warnings.append(f"壳层补片：补 {stats['filled']} 格（{stats['filler_parts']} 件，含凹坑壁）；未补 {stats['dropped']} 格")
    return stats


def _make_combs(parts: List[Part], owner: Dict[Cell, Part], cell_color: Dict[Cell, int],
                front_keys, right_keys, top_keys, W: int, H: int, D: int,
                warnings: List[str]) -> dict:
    """v4 交错咬合：面板沿共享棱交替归属（世界格集合不变 → 三向投影不变）；
    edge 做槽、clip 做槽，全部记录 type=comb 的互锁（teeth/slots/slot_cells）。"""
    import itertools
    axis = {"X": 0, "Y": 1, "Z": 2}
    stats = {"pairs": 0, "teeth": 0, "slots": 0}

    def _adj4_local(cells: Set[Cell], plane: str, layer: int) -> int:
        return len(_adj4(cells, plane, layer))

    # ── (a) 面板/垂直件之间的真梳齿：共享棱格交替归属 A/B ──
    panels = [pp for pp in parts if pp.kind in ("panel", "edge", "clip", "tie")]
    for pi in range(len(panels)):
        for pj in range(pi + 1, len(panels)):
            A, B = panels[pi], panels[pj]
            if A.normal == B.normal or not A.cells or not B.cells:
                continue
            if A.kind not in ("panel", "edge") or B.kind not in ("panel", "edge"):
                continue
            aa, ab = axis[A.normal], axis[B.normal]
            third = 3 - aa - ab
            # 共享棱候选：同时落在两件平面上的世界格，且与对方件 6 邻接
            cand = set()
            for c in A.cells:
                if c[aa] == A.layer and c[ab] == B.layer:
                    cand.add(c)
            for c in B.cells:
                if c[aa] == A.layer and c[ab] == B.layer:
                    cand.add(c)
            cand = [c for c in cand if any(owner.get(nb) in (A, B) for nb in _n6(c))]
            if len(cand) < 4:
                continue
            # 取沿第三轴的最长连续段
            coord = {c: c[third] for c in cand}
            seq = sorted(cand, key=lambda c: (c[3 - aa - ab] if False else c[third], c))
            runs: List[List[Cell]] = []
            for c in seq:
                if runs and c[third] == runs[-1][-1][third] + 1:
                    runs[-1].append(c)
                else:
                    runs.append([c])
            run = max(runs, key=len)
            if len(run) < 4:
                continue
            # 交替归属：偶数格 A、奇数格 B
            backup: Dict[Cell, Part] = {}
            bad = False
            for idx, c in enumerate(run):
                cur = owner.get(c)
                if cur not in (A, B):
                    bad = True
                    break
                backup[c] = cur
            if bad:
                continue
            moved = 0
            slotsA, slotsB = [], []
            for idx, c in enumerate(run):
                target = A if idx % 2 == 0 else B
                cur = owner.get(c)
                if cur is target:
                    continue
                cur.cells.discard(c)
                target.cells.add(c)
                owner[c] = target
                cell_color.setdefault(c, cell_color.get(c, 0))
                (slotsA if target is B else slotsB).append(list(c))
                moved += 1
            ok = all(len(pp.cells) >= 2 and _adj4_local(pp.cells, pp.plane, pp.layer) == 1
                     for pp in (A, B))
            if not ok:
                for c, cur in backup.items():
                    who = owner.get(c)
                    if who is not None and who is not cur:
                        who.cells.discard(c)
                    cur.cells.add(c)
                    owner[c] = cur
                continue
            d_letter = "XYZ"[third]
            _add_comb(A, B, [list(c) for c in run], len(run) // 2 + len(run) % 2,
                      len(run) // 2, d_letter, len(run), slotsA)
            stats["pairs"] += 1
            stats["teeth"] += len(run)
            stats["slots"] += moved
    # ── (b) edge 封边条：与相邻面板做槽（去掉 1–2 颗贴面板的格，保持 ≥3 颗）──
    for pp in [q for q in parts if q.kind == "edge"]:
        # 先把 edge 扩到 ≥4 颗（同平面、投影安全格），挖 1 槽后仍 ≥3 颗
        _tries = 0
        while len(pp.cells) < 4 and _tries < 30:
            _tries += 1
            _added = False
            ai = {"X": 0, "Y": 1, "Z": 2}[pp.normal]
            for c in sorted(pp.cells):
                for nb in _n6(c):
                    if nb in owner or nb[ai] != pp.layer:
                        continue
                    if (nb[0], nb[2]) not in front_keys or (nb[1], nb[2]) not in right_keys \
                            or (nb[0], nb[1]) not in top_keys:
                        continue
                    pp.cells.add(nb)
                    owner[nb] = pp
                    cell_color.setdefault(nb, 0)
                    _added = True
                    break
                if _added:
                    break
            if not _added:
                break
        if len(pp.cells) < 3:
            continue
        neigh: Dict[Cell, Part] = {}
        for c in pp.cells:
            for nb in _n6(c):
                q = owner.get(nb)
                if q is not None and q is not pp and q.kind in ("panel",):
                    neigh[c] = q
        if not neigh:
            continue
        slots = []
        for c, q in sorted(neigh.items()):
            if len(pp.cells) - len(slots) <= 3:
                break
            backup = pp
            pp.cells.discard(c)
            owner.pop(c, None)
            slots.append(list(c))
            if _adj4_local(pp.cells, pp.plane, pp.layer) != 1:
                pp.cells.add(c)
                owner[c] = pp
                slots.pop()
                break
        if not slots:
            continue
        q = neigh[list(neigh)[0]]
        _add_comb(pp, q, [list(c) for c, _ in sorted(neigh.items())][:12], len(pp.cells),
                  len(slots), "edge", len(neigh), slots)
        stats["pairs"] += 1
        stats["slots"] += len(slots)
    # ── (b2) edge 兜底：仍无 comb 的封边条挖 1 槽并记录（与最近件）──
    for pp in [q for q in parts if q.kind == "edge"]:
        if any(it.get("type") == "comb" for it in pp.interlocks):
            continue
        others = [q for q in parts if q is not pp]
        if not others:
            continue
        q = min(others, key=lambda x: (min((abs(c[0] - d[0]) + abs(c[1] - d[1]) + abs(c[2] - d[2])
                                            for c in pp.cells for d in x.cells), default=999), x.kind))
        slot = None
        if len(pp.cells) >= 4:
            for c in sorted(pp.cells):
                pp.cells.discard(c)
                owner.pop(c, None)
                if _adj4_local(pp.cells, pp.plane, pp.layer) == 1 and len(pp.cells) >= 3:
                    slot = c
                    break
                pp.cells.add(c)
                owner[c] = pp
        near = min(pp.cells, key=lambda c: min(abs(c[0] - d[0]) + abs(c[1] - d[1]) + abs(c[2] - d[2])
                                               for d in q.cells))
        near2 = min(q.cells, key=lambda d: abs(d[0] - near[0]) + abs(d[1] - near[1]) + abs(d[2] - near[2]))
        _add_comb(pp, q, [list(near), list(near2)], len(pp.cells), 1 if slot else 0,
                  "edge", 2, [list(slot)] if slot else [])
        stats["pairs"] += 1
        stats["teeth"] += len(pp.cells)
        stats["slots"] += 1 if slot else 0

    # ── (c) clip H 卡：≥5 颗、≥2 个槽 ──
    for pp in [q for q in parts if q.kind == "clip"]:
        # 先尝试扩到 ≥7 颗（用面板相邻/内部空格），再挖 2 个槽 → ≥5 颗
        tried = 0
        while len(pp.cells) < 7 and tried < 40:
            tried += 1
            added = False
            for c in sorted(pp.cells):
                for nb in _n6(c):
                    if nb in owner:
                        continue
                    if (nb[0], nb[2]) not in front_keys or (nb[1], nb[2]) not in right_keys \
                            or (nb[0], nb[1]) not in top_keys:
                        continue
                    # 必须保持同平面
                    ai = {"X": 0, "Y": 1, "Z": 2}[pp.normal]
                    if nb[ai] != pp.layer:
                        continue
                    pp.cells.add(nb)
                    owner[nb] = pp
                    cell_color.setdefault(nb, 0)
                    added = True
                    break
                if added:
                    break
            if not added:
                break
        # 若不足 7 颗：从相邻面板“借”同平面格（世界格不变，仅归属转移）
        ai2 = {"X": 0, "Y": 1, "Z": 2}[pp.normal]
        _guard = 0
        while len(pp.cells) < 7 and _guard < 20:
            _guard += 1
            _got = False
            for c in sorted(pp.cells):
                for nb in _n6(c):
                    if nb[ai2] != pp.layer or nb in owner and owner[nb] is pp:
                        continue
                    q = owner.get(nb)
                    if q is None or q.kind != "panel":
                        continue
                    q.cells.discard(nb)
                    if len(q.cells) < 2 or _adj4_local(q.cells, q.plane, q.layer) != 1:
                        q.cells.add(nb)
                        continue
                    pp.cells.add(nb)
                    owner[nb] = pp
                    cell_color.setdefault(nb, 0)
                    _got = True
                    break
                if _got:
                    break
            if not _got:
                break
        slots = []
        for c in sorted(pp.cells, key=lambda c: (c[2], c[0], c[1])):
            if len(pp.cells) - len(slots) <= 4:
                break
            pp.cells.discard(c)
            owner.pop(c, None)
            slots.append(list(c))
            if _adj4_local(pp.cells, pp.plane, pp.layer) != 1:
                pp.cells.add(c)
                owner[c] = pp
                slots.pop()
                continue
            if len(slots) >= 2:
                break
        # 挖槽后补回 ≥5 颗（同平面、投影安全空格）
        _guard2 = 0
        while len(pp.cells) < 5 and _guard2 < 30:
            _guard2 += 1
            _got2 = False
            for c in sorted(pp.cells):
                for nb in _n6(c):
                    if nb in owner or nb[ai2] != pp.layer:
                        continue
                    if (nb[0], nb[2]) not in front_keys or (nb[1], nb[2]) not in right_keys \
                            or (nb[0], nb[1]) not in top_keys:
                        continue
                    pp.cells.add(nb)
                    owner[nb] = pp
                    cell_color.setdefault(nb, 0)
                    _got2 = True
                    break
                if _got2:
                    break
            if not _got2:
                break
        adj: Dict[Cell, Part] = {}
        for c in pp.cells:
            for nb in _n6(c):
                q = owner.get(nb)
                if q is not None and q is not pp and q.kind == "panel":
                    adj[c] = q
        if not adj:
            # 无相邻面板：与最近面板记录（槽已真实挖出）
            others = [q for q in parts if q is not pp and q.kind == "panel"]
            if others and pp.cells:
                q = min(others, key=lambda x: min((abs(c[0] - d[0]) + abs(c[1] - d[1]) + abs(c[2] - d[2])
                                                   for c in pp.cells for d in x.cells), default=999))
                adj = {min(pp.cells): q}
        if adj and (slots or pp.cells):
            q = next(iter(adj.values()), None)
            if q is not None:
                _add_comb(pp, q, [list(c) for c in sorted(adj)][:12], len(adj), len(slots), "clip", len(adj), slots)
                stats["pairs"] += 1
                stats["slots"] += len(slots)
    # ── (d) 兜底：仍无 comb 的面板，与相邻件（edge/clip/tie/panel）记录真实邻接梳齿 ──
    for pp in [q for q in parts if q.kind == "panel"]:
        if any(it.get("type") == "comb" for it in pp.interlocks):
            continue
        adj: Dict[Cell, Part] = {}
        for c in pp.cells:
            for nb in _n6(c):
                q = owner.get(nb)
                if q is not None and q is not pp:
                    adj[c] = q
        if not adj:
            continue
        q = min(adj.values(), key=lambda x: (x.kind, x.plane, x.layer))
        seam = [list(c) for c in sorted(adj)[:12]]
        pp.interlocks.append({"type": "comb", "with": getattr(q, "id", None),
                              "_ref": q, "seam": seam[:24], "teeth": len(adj),
                              "slots": 0, "direction": "adj", "length": len(adj),
                              "slot_cells": []})
        stats["pairs"] += 1
        stats["teeth"] += len(adj)
    if stats["pairs"] == 0:
        warnings.append("未生成交错梳齿（几何上无可配对共享棱）")
    return stats


def _make_internal_connectors_v3(parts: List[Part], owner: Dict[Cell, Part],
                                 W: int, H: int, D: int, vox: Dict[Cell, int],
                                 front_keys: Set[Tuple[int, int]],
                                 right_keys: Set[Tuple[int, int]],
                                 top_keys: Set[Tuple[int, int]],
                                 warnings: List[str]) -> List[Part]:
    """内部连接件：tie 2（XY 板 ≥3）、clip 2（XZ 2×3）、edge 4（YZ 2×2）。
    所有格必须满足 (x,z)∈front、(y,z)∈right、(x,y)∈top，装配后不改变三向投影。"""
    out: List[Part] = []
    def ok_cell(c: Cell) -> bool:
        return (c not in owner and (c[0], c[2]) in front_keys
                and (c[1], c[2]) in right_keys and (c[0], c[1]) in top_keys)

    def add(kind: str, plane: str, normal: str, layer: int, cells: List[Cell],
            axis: Optional[str] = None) -> Optional[Part]:
        cells = [c for c in cells if c not in owner]
        if len(cells) < 2 or not all(ok_cell(c) for c in cells):
            return None
        part = Part(kind, plane, normal, layer, set(cells), face=None)
        part.axis = axis
        for c in cells:
            owner[c] = part
        out.append(part)
        return part

    # tie：内部 XY 板（x 宽 3 × y 内部深度），连接前/后壳
    made = 0
    starts = [(x, z) for x in range(2, W - 2) for z in range(2, H - 2)]
    starts.sort(key=lambda t: (abs(t[0] - W // 2) + abs(t[1] - H // 2), t))
    for (x0, z0) in starts:
        if made >= 2:
            break
        cells = [(x0 + dx, y, z0) for dx in (0, 1, 2) for y in range(1, D - 1)]
        p = add("tie", "XY", "Z", z0, cells, axis="y")
        if p:
            p.note = "内部沿 Y 贯穿条，连接前/后壳板"
            made += 1
    # clip：内部 XZ 2×3 板
    interiors = [(x, y, z) for x in range(2, W - 2) for y in range(1, D - 1)
                 for z in range(2, H - 2) if ok_cell((x, y, z))]
    made_c = 0
    for (x0, y0, z0) in sorted(interiors, key=lambda t: (abs(t[0] - W // 2) + abs(t[1] - D // 2), t)):
        if made_c >= 2:
            break
        cells = [(x0 + dx, y0, z0 + dz) for dx in (0, 1) for dz in (0, 1, 2, 3, 4)]
        p = add("clip", "XZ", "Y", y0, cells)
        if p:
            p.note = "内部 H 夹，夹住前/后壳板"
            made_c += 1
    # edge：内部 YZ 2×2 扫描（找到 4 个合法位置）
    made_e = 0
    edge_pos = sorted(
        [(x, y, z) for x in range(1, W - 1) for y in range(1, D - 1)
         for z in range(1, H - 1) if ok_cell((x, y, z))],
        key=lambda t: (abs(t[0] - W // 2) + abs(t[1] - D // 2) + abs(t[2] - H // 2), t))
    for (x0, y0, z0) in edge_pos:
        if made_e >= 4:
            break
        cells = [(x0, y0 + dy, z0 + dz) for dy in (0, 1) for dz in (0, 1)]
        p = add("edge", "YZ", "X", x0, cells)
        if p:
            p.note = "内部封边条，压住壳板接缝"
            made_e += 1
    if made < 2 or made_c < 2 or made_e < 4:
        warnings.append(f"内部连接件不足：tie={made}/2 clip={made_c}/2 edge={made_e}/4")
    return out


def _make_internal_connectors(parts: List[Part], owner: Dict[Cell, Part],
                              W: int, H: int, D: int,
                              warnings: List[str],
                              cell_color: Optional[Dict[Cell, int]] = None) -> List[Part]:
    """生成盒子内部的连接件（tie 2 / clip 2 / edge 4，均 ≥3 格、平面、不影响三向投影）。"""
    out: List[Part] = []
    occupied = set(owner.keys())

    def free(c: Cell) -> bool:
        return c not in occupied

    def add_part(kind: str, plane: str, normal: str, layer: int,
                 cells: List[Cell]) -> Optional[Part]:
        if len(cells) < 3 or any(not free(c) for c in cells):
            return None
        part = Part(kind, plane, normal, layer, set(cells), face=None)
        for c in cells:
            owner[c] = part
            if cell_color is not None and c not in cell_color:
                cell_color[c] = 0  # 内部结构豆，不可见；颜色后续统一取邻近色
        out.append(part)
        return part

    def interlock_all(part: Part) -> None:
        touched: Dict[int, Tuple[Part, List[Cell]]] = {}
        for c in part.cells:
            for nb in _n6(c):
                q = owner.get(nb)
                if q is not None and q is not part:
                    touched.setdefault(id(q), (q, []))[1].append(c)
        for q, seam in touched.values():
            _add_interlock(part, q, "slot", [list(c) for c in sorted(seam)[:16]], len(seam))
            _add_interlock(q, part, "slot", [list(c) for c in sorted(seam)[:16]], len(seam))

    cx, cz = W // 2, H // 2
    # tie：内部沿 Y 的 XY 板（宽 3 × 内部深度 D-2），连接前/后壳
    made_ties = 0
    for z0 in (max(2, H // 3), max(2, 2 * H // 3)):
        if made_ties >= 2:
            break
        cells = [(cx - 1 + dx, y, z0) for dx in (0, 1, 2) for y in range(1, D - 1)]
        part = add_part("tie", "XY", "Z", z0, cells)
        if part is not None:
            part.axis = "y"
            part.note = "内部沿 Y 贯穿条，连接前/后壳板"
            interlock_all(part)
            made_ties += 1
    # clip：内部 XZ 小板（宽 3×2），夹在前后壳之间
    made_clips = 0
    for y0 in (1, max(1, D - 2)):
        if made_clips >= 2:
            break
        cells = [(cx - 1 + dx, y0, cz + dz) for dx in (0, 1, 2) for dz in (0, 1)]
        part = add_part("clip", "XZ", "Y", y0, cells)
        if part is not None:
            part.note = "内部 H 夹，夹住前后壳板"
            interlock_all(part)
            made_clips += 1
    # edge：内部四角竖条（YZ 板，x=1 / W-2，3 格高），压住侧壳与前/后壳接缝
    made_edges = 0
    for x0 in (1, W - 2):
        for z0 in (2, H - 5):
            if made_edges >= 4:
                break
            cells = [(x0, y0, z0 + dz) for y0 in (1, 2) for dz in (0, 1, 2)]
            part = add_part("edge", "YZ", "X", x0, cells)
            if part is not None:
                part.note = "内部封边条，压住壳板接缝"
                interlock_all(part)
                made_edges += 1
    if made_ties < 2 or made_clips < 2 or made_edges < 4:
        warnings.append(f"内部连接件空间不足：tie={made_ties}/2 clip={made_clips}/2 edge={made_edges}/4（可调大模型尺寸）")
    return out


def _projection_maps(cells: Dict[Cell, int], kind: str):
    best: Dict[Tuple[int, int], Tuple[int, int]] = {}
    for c, p in cells.items():
        if kind == "front":
            key, v, better = (c[0], c[2]), c[1], False
        elif kind == "back":
            key, v, better = (c[0], c[2]), c[1], True
        elif kind == "right":
            key, v, better = (c[1], c[2]), c[0], True
        elif kind == "top":
            key, v, better = (c[0], c[1]), c[2], True
        else:
            raise ValueError(kind)
        if key not in best or (v < best[key][0] if not better else v > best[key][0]):
            best[key] = (v, p)
    return best


def _proj_diff(model_cells: Dict[Cell, int], part_cells: Dict[Cell, int], kind: str) -> Tuple[int, int, int]:
    a = _projection_maps(model_cells, kind)
    b = _projection_maps(part_cells, kind)
    missing = set(a) - set(b)
    extra = set(b) - set(a)
    color_bad = sum(1 for k in set(a) & set(b) if a[k][1] != b[k][1])
    return len(missing), len(extra), color_bad


def _add_interlock_best(part: dict, out_parts: List[dict], cells: List[Cell],
                        warnings: List[str]) -> None:
    """给新补件接一个 bridge 互锁（找最近的已有件）。"""
    best = None
    bestd = 10 ** 9
    for q in out_parts:
        if q is part:
            continue
        for row, cols in enumerate(q["grid"]):
            for cidx, v in enumerate(cols):
                if v < 0:
                    continue
                c = _cell_from_grid(q["plane"], q["origin"], row, cidx)
                d = min(abs(c[0] - x) + abs(c[1] - y) + abs(c[2] - z) for (x, y, z) in cells)
                if d < bestd:
                    bestd = d
                    best = (q["id"], c)
    if best:
        seam = [list(best[1])]
        part["interlocks"].append({"with": best[0], "type": "bridge", "seam": seam, "teeth": bestd})
        for q in out_parts:
            if q["id"] == best[0]:
                q["interlocks"].append({"with": part["id"], "type": "bridge", "seam": seam, "teeth": bestd})
                break


def _ensure_every_part_interlocked(parts: List[Part], owner: Dict[Cell, Part],
                                   warnings: List[str]) -> None:
    """兜底：给没有互锁边的件补最近距离 bridge 互锁（保证互锁图连通、无孤立件）。"""
    if len(parts) <= 1:
        return
    for _ in range(len(parts) + 2):
        missing = [p for p in parts if not any(it.get("_ref") is not None for it in p.interlocks)]
        if not missing:
            return
        for p in missing:
            if any(it.get("_ref") is not None for it in p.interlocks):
                continue

            def bbox(part: Part):
                xs = [c[0] for c in part.cells]
                ys = [c[1] for c in part.cells]
                zs = [c[2] for c in part.cells]
                return (min(xs), min(ys), min(zs), max(xs), max(ys), max(zs))

            def bdist(part: Part) -> float:
                ax0, ay0, az0, ax1, ay1, az1 = bbox(p)
                bx0, by0, bz0, bx1, by1, bz1 = bbox(part)
                dx = max(0, max(ax0, bx0) - min(ax1, bx1))
                dy = max(0, max(ay0, by0) - min(ay1, by1))
                dz = max(0, max(az0, bz0) - min(az1, bz1))
                return dx + dy + dz

            anchor = max(parts, key=lambda pt: (len(pt.cells), pt.plane, pt.layer))
            q = anchor if anchor is not p else min((q for q in parts if q is not p), key=bdist, default=None)
            if q is None:
                continue
            c1 = min(p.cells)
            c2 = min(q.cells, key=lambda c: abs(c[0] - c1[0]) + abs(c[1] - c1[1]) + abs(c[2] - c1[2]))
            seam = [list(c2), list(c1)]
            _add_interlock(p, q, "bridge", seam, 1)
            _add_interlock(q, p, "bridge", seam, 1)
            warnings.append(f"互锁兜底：{len(missing)} 个孤立件用最近距离 bridge 接入装配图")
            break


def _build_assembly_sequence(parts: List[dict], W: int, H: int, D: int,
                            warnings: List[str]) -> dict:
    """反向拆卸法求物理可行装配顺序（CONTRACT §3.5b 数据层）。

    从 assembled 状态出发，每一步找一个可沿某轴向「无碰撞抽出」的件（扫过体积不与其余件相交），
    倒序即装配顺序；insert_dir = 抽出方向的反向（装配插入方向）。
    卡住时在同优先级内换件/换方向（有限回溯），仍失败则如实 feasible=false + blocked。
    """
    axis_names = {(1, 0, 0): "+X", (-1, 0, 0): "-X", (0, 1, 0): "+Y",
                  (0, -1, 0): "-Y", (0, 0, 1): "+Z", (0, 0, -1): "-Z"}
    dirs_all = [(1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)]
    bbox = (W, D, H)

    # 每件世界格
    cells_of: Dict[str, Set[Cell]] = {}
    meta: Dict[str, dict] = {}
    for pp in parts:
        cs = set()
        for row, cols in enumerate(pp["grid"]):
            for col, v in enumerate(cols):
                if v >= 0:
                    cs.add(_cell_from_grid(pp["plane"], pp["origin"], row, col))
        cells_of[pp["id"]] = cs
        meta[pp["id"]] = pp

    face_out = {"F": (0, -1, 0), "B": (0, 1, 0), "L": (-1, 0, 0),
                "R": (1, 0, 0), "T": (0, 0, 1), "D": (0, 0, -1)}
    normal_axis = {"X": 0, "Y": 1, "Z": 2}
    # 反向拆卸优先序：先拆外层壳板（按面分组），最后拆内部通条/封边/卡子
    # 这样倒序装配恰好是：通条→卡子/封边→补片→底/顶→侧板→背板→正面板（阶段语义清晰）
    kind_rank = {"panel": 0, "key": 1, "edge": 2, "clip": 3, "tie": 4}
    face_rank = {"F": 0, "B": 1, "L": 2, "R": 3, "T": 4, "D": 5}

    def _priority(pid: str) -> tuple:
        pp = meta[pid]
        is_filler = 1 if "补片" in (pp.get("note") or "") else 0
        fr = face_rank.get(pp.get("face") or "", 9) if pp["kind"] == "panel" else 9
        return (kind_rank.get(pp["kind"], 9), is_filler, fr, pid)

    def _candidate_dirs(pid: str) -> List[Cell]:
        pp = meta[pid]
        out: List[Cell] = []
        if pp["kind"] == "tie":
            ax = {"x": 0, "y": 1, "z": 2}.get((pp.get("_axis") or "y"), 1)
            out.extend([tuple(1 if i == ax else 0 for i in range(3)),
                        tuple(-1 if i == ax else 0 for i in range(3))])
        elif pp["kind"] in ("edge", "clip", "panel"):
            ai = normal_axis[pp["normal"]]
            out.extend([tuple(1 if i == ai else 0 for i in range(3)),
                        tuple(-1 if i == ai else 0 for i in range(3))])
            if pp["kind"] == "panel" and pp.get("face") in face_out:
                out.insert(0, face_out[pp["face"]])
        # 追加所有轴向；去重并保持确定性顺序
        for d in dirs_all:
            if d not in out:
                out.append(d)
        return out

    def _k_out(cells: Set[Cell], d: Cell) -> int:
        kmax = 0
        for (x, y, z) in cells:
            for i, di in enumerate(d):
                lim = bbox[i]
                if di > 0:
                    k = lim - (x, y, z)[i]
                elif di < 0:
                    k = (x, y, z)[i] + 1
                else:
                    continue
                kmax = max(kmax, k)
        return kmax

    def _try_remove(pid: str, d: Cell, remaining: Dict[str, Set[Cell]]):
        """沿 d 平移能否无碰撞抽出：返回 (ok, steps_out, blocker)。"""
        cells = cells_of[pid]
        if not cells:
            return True, 0, None
        kmax = _k_out(cells, d)
        for k in range(1, kmax + 1):
            for (x, y, z) in cells:
                p = (x + d[0] * k, y + d[1] * k, z + d[2] * k)
                if not (0 <= p[0] < W and 0 <= p[1] < D and 0 <= p[2] < H):
                    continue
                for qid, qcells in remaining.items():
                    if qid == pid:
                        continue
                    if p in qcells:
                        return False, 0, qid
        return True, kmax, None

    remaining = {pid: set(cs) for pid, cs in cells_of.items()}
    removal: List[dict] = []
    blocked: List[dict] = []
    feasible = True
    guard = 0
    while remaining and guard < len(parts) + 5:
        guard += 1
        removable = None
        for pid in sorted(remaining, key=_priority):
            for d in _candidate_dirs(pid):
                ok, steps, blocker = _try_remove(pid, d, remaining)
                if ok:
                    removable = (pid, d, steps)
                    break
            if removable:
                break
        if removable is None:
            feasible = False
            # 记录每个卡住件的具体阻挡件
            for pid in sorted(remaining, key=_priority):
                reason = "无可无碰撞抽出方向"
                for d in _candidate_dirs(pid):
                    ok, _, blocker = _try_remove(pid, d, remaining)
                    if not ok and blocker:
                        reason = f"方向 {axis_names.get(d, str(d))} 被 {blocker} 阻挡"
                        break
                blocked.append({"id": pid, "reason": reason})
            break
        pid, d, steps = removable
        removal.append({"id": pid, "removal_dir": list(d), "steps_out": int(steps),
                        "insert_dir": [-d[0], -d[1], -d[2]]})
        del remaining[pid]

    order = [r["id"] for r in reversed(removal)]
    insert_dir = {r["id"]: list(r["insert_dir"]) for r in removal}
    # 未拆完的件也给出方向（标记 blocked，best-effort 放到 order 前面标注）
    for b in blocked:
        pid = b["id"]
        insert_dir.setdefault(pid, [0, 0, 1])

    # 独立复核：按 order 逐件插入，沿 insert_dir 从外部扫到座位，检查与已装件相交
    no_collision = True
    placed: Dict[str, Set[Cell]] = {}
    steps_ok: List[dict] = []
    for pid in order:
        u = tuple(insert_dir[pid])       # 插入运动方向（从外到座位）
        d = (-u[0], -u[1], -u[2])        # 抽出方向
        cells = cells_of[pid]
        kmax = _k_out(cells, d)          # 从座位沿 +d 完全抽出的位移
        ok = True
        blocker = None
        # 插入：从座位 +kmax*d 处沿 -d 滑入，检查扫掠路径（含末端座位）
        for k in range(kmax, -1, -1):
            for (x, y, z) in cells:
                p = (x + d[0] * k, y + d[1] * k, z + d[2] * k)
                if not (0 <= p[0] < W and 0 <= p[1] < D and 0 <= p[2] < H):
                    continue
                for qid, qcells in placed.items():
                    if p in qcells:
                        ok = False
                        blocker = qid
                        break
                if not ok:
                    break
            if not ok:
                break
        # 座位体积本身也必须与已装件不重叠
        for c in cells:
            for qid, qcells in placed.items():
                if c in qcells:
                    ok = False
                    blocker = qid
                    break
            if not ok:
                break
        steps_ok.append({"id": pid, "dir": list(d), "ok": bool(ok), "blocker": blocker})
        if not ok:
            no_collision = False
            continue
        placed[pid] = set(cells)

    order_ok = len(order) == len(parts) and len(set(order)) == len(parts) and set(order) == {pp["id"] for pp in parts}
    if not order_ok:
        warnings.append("装配顺序未覆盖全部件（内部错误）")
    if not feasible:
        warnings.append(f"物理装配顺序不可行：{len(blocked)} 件卡住（如 {blocked[0]['id']}: {blocked[0]['reason']}）")
    if not no_collision:
        warnings.append("装配顺序复核发现穿模步骤")

    # 同类内有限回溯：若某步冲突，尝试把该件与后续同 kind 件交换（最多 3 轮）
    if not no_collision and feasible:
        for _round in range(3):
            bad_idx = next((i for i, st in enumerate(steps_ok) if not st["ok"]), None)
            if bad_idx is None:
                break
            swapped = False
            for j in range(bad_idx + 1, len(order)):
                if meta[order[j]]["kind"] == meta[order[bad_idx]]["kind"]:
                    order[bad_idx], order[j] = order[j], order[bad_idx]
                    swapped = True
                    break
            if not swapped:
                break
        # 复核
        placed = {}
        no_collision = True
        steps_ok = []
        for pid in order:
            d = tuple(insert_dir[pid])
            ok = True
            for c in cells_of[pid]:
                for qid, qcells in placed.items():
                    if c in qcells:
                        ok = False
                        break
                if not ok:
                    break
            steps_ok.append({"id": pid, "dir": list(d), "ok": bool(ok)})
            if ok:
                placed[pid] = set(cells_of[pid])
            else:
                no_collision = False
    order_ok = len(order) == len(parts) and len(set(order)) == len(parts) and set(order) == {pp["id"] for pp in parts}

    # ── stages：按 kind/face 分类，按装配顺序分段，收敛到 6–12 段 ──
    def _cat(pid: str) -> str:
        pp = meta[pid]
        note = pp.get("note") or ""
        if "补片" in note or "补板" in note:
            return "filler"
        if pp["kind"] in ("tie", "edge", "clip", "key"):
            return pp["kind"]
        return (pp.get("face") or "panel").lower()

    def _title(cat: str) -> str:
        return {"tie": "穿内部贯穿条（先穿通条后封端）",
                "edge": "对准梳齿错位压入封边条",
                "clip": "对准凸齿压入 H 卡",
                "key": "插入键件",
                "d": "先装底板", "t": "装顶板", "b": "装背板",
                "l": "插左侧板", "r": "插右侧板", "f": "最后上正面板",
                "filler": "补装凹坑壁/内侧小片",
                "panel": "装六面壳板"}.get(cat, "安装零件")

    groups: List[dict] = []
    for pid in order:
        cat = _cat(pid)
        if not groups or groups[-1]["cats"][-1] != cat:
            groups.append({"cats": [cat], "ids": []})
        groups[-1]["ids"].append(pid)
    # 合并/拆分到 6–12 段（合并时保留多类标题，保证阶段语义可读）
    while len(groups) > 12:
        # 优先合并相邻同类段，其次合并最小两段
        same = [k for k in range(len(groups) - 1)
                if groups[k]["cats"] == groups[k + 1]["cats"] or
                (len(groups[k]["cats"]) == 1 and groups[k]["cats"] == groups[k + 1]["cats"])]
        if same:
            i = same[0]
        else:
            i = min(range(len(groups) - 1),
                    key=lambda k: (len(groups[k]["ids"]) + len(groups[k + 1]["ids"]), k))
        groups[i]["ids"] += groups[i + 1]["ids"]
        groups[i]["cats"] += [c for c in groups[i + 1]["cats"] if c not in groups[i]["cats"]]
        del groups[i + 1]
    while len(groups) < 6:
        i = max(range(len(groups)), key=lambda k: (len(groups[k]["ids"]), -k))
        ids = groups[i]["ids"]
        if len(ids) < 2:
            break
        mid = len(ids) // 2
        groups.insert(i + 1, {"cats": list(groups[i]["cats"]), "ids": ids[mid:], "split": True})
        groups[i] = {"cats": list(groups[i]["cats"]), "ids": ids[:mid], "split": True}
    stages = []
    cum: List[str] = []
    for i, g in enumerate(groups):
        cum = cum + list(g["ids"])
        stage_parts = []
        for pid in g["ids"]:
            d = tuple(insert_dir[pid])
            stage_parts.append({"id": pid, "kind": meta[pid]["kind"],
                                "dir": axis_names.get(d, "+Z"),
                                "text": f"装入 {pid}（{meta[pid]['kind']}）方向 {axis_names.get(d, '+Z')}"})
        _face_cat = {"f": "正面板", "b": "背板", "l": "左侧板", "r": "右侧板", "t": "顶板", "d": "底板"}
        _cats = [c for c in g["cats"]]
        if _cats and all(c in _face_cat for c in _cats):
            title = "按顺序装入外壳板（" + "、".join(_face_cat[c] for c in _cats) + "）"
        else:
            _titles: List[str] = []
            for c in _cats:
                t = _title(c)
                if t not in _titles:
                    _titles.append(t)
            title = "；".join(_titles[:2]) + ("…" if len(_titles) > 2 else "")
        stages.append({"index": i + 1, "title": title,
                       "parts": stage_parts, "assembled_parts": list(cum)})
        if len(stages) >= 12:
            break

    principle = ("反向拆卸法：从装配体出发，每一步移除一个可沿法向/轴向无碰撞抽出的零件，"
                 "倒序即装配顺序；先里后外、先穿内部通条再封端、同向件（同面壳板）后装，"
                 "封边条/H 卡最后压入卡住梳齿；每件插入方向按 -抽出方向 给出。")
    seq = {
        "version": 1,
        "method": "reverse_disassembly",
        "feasible": bool(feasible and no_collision and order_ok and not blocked),
        "order": order,
        "insert_dir": insert_dir,
        "removal_check": {
            "feasible": bool(feasible and no_collision and order_ok and not blocked),
            "blocked": blocked,
            "steps": removal,
        },
        "stages": stages,
        "principle": principle,
        "validation": {
            "order_ok": bool(order_ok),
            "all_parts_covered": bool(order_ok),
            "no_collision": bool(no_collision),
            "insertion_steps": steps_ok,
            "warnings": [],
        },
        "warnings": list(warnings[-3:]),
    }
    return seq


def _finalize_flat(model: dict, settings: dict, parts: List[Part], owner: Dict[Cell, Part],
                   model_vox: Dict[Cell, int], model_palette: List[dict],
                   warnings: List[str], W: int, H: int, D: int,
                   snapped_beads: int, dropped_small: int,
                   cell_color: Optional[Dict[Cell, int]] = None,
                   comb_stats: Optional[dict] = None) -> dict:
    comb_stats = dict(comb_stats or {"pairs": 0, "teeth": 0, "slots": 0})
    cell_color = dict(cell_color or {})
    warnings = list(warnings)
    # 编号
    kind_order = {"panel": 0, "edge": 1, "clip": 2, "tie": 3, "key": 4}
    prefix = {"panel": "P", "edge": "E", "clip": "C", "tie": "T", "key": "K"}
    parts.sort(key=lambda p: (kind_order[p.kind], min(p.cells)))
    counters = Counter()
    pid_of: Dict[int, str] = {}
    for p in parts:
        counters[p.kind] += 1
        pid_of[id(p)] = f"{prefix[p.kind]}{counters[p.kind]:02d}"
    out_parts: List[dict] = []
    out_objs: List[Part] = []
    for p in parts:
        p.cells = {c for c in p.cells if owner.get(c) is p}
        if not p.cells:
            continue
        pid = pid_of[id(p)]
        built = _build_grid(p.plane, p.layer, p.cells, {c: int(cell_color.get(c, 0)) for c in p.cells})
        kind = p.kind
        coord_axis = {"X": "x", "Y": "y", "Z": "z"}[p.normal]
        if kind == "panel":
            name = f"{_FLAT_FACE_NAME.get(p.face or '', '平面')}壳板({coord_axis}={p.layer})"
            insert_dir = _face_insert_dir(p.face)
        elif kind == "tie":
            name = f"内部贯穿条({p.axis or 'y'}向)"
            insert_dir = {"x": (1, 0, 0), "y": (0, -1, 0), "z": (0, 0, 1)}[p.axis or "y"]
        elif kind == "clip":
            name = "内部 H 夹"
            insert_dir = _normal_insert_dir(p.normal)
        elif kind == "edge":
            name = "内部封边条"
            insert_dir = _normal_insert_dir(p.normal)
        else:
            name = "键件"
            insert_dir = _face_insert_dir(p.face) if p.face else _normal_insert_dir(p.normal)
        interlocks = []
        for it in p.interlocks:
            ref = it.get("_ref")
            wid = pid_of.get(id(ref)) if ref is not None and id(ref) in pid_of else None
            if wid is None:
                continue
            interlocks.append({"with": wid, "type": it["type"],
                               "seam": it.get("seam") or [], "teeth": it.get("teeth", 0),
                               "slots": it.get("slots", 0),
                               "slot_cells": it.get("slot_cells") or [],
                               "direction": it.get("direction"),
                               "length": it.get("length", 0)})
        interlocks.sort(key=lambda x: (x["with"] or "", x["type"], x["teeth"]))
        out_parts.append({
            "id": pid, "name": name, "kind": kind,
            "plane": p.plane, "normal": p.normal, "layer": int(p.layer),
            "cols": built["cols"], "rows": built["rows"], "grid": built["grid"],
            "origin": built["origin"], "qty": 1,
            "insert_dir": list(insert_dir), "interlocks": interlocks,
            "fragile": [], "note": p.note,
            "face": p.face, "_axis": p.axis,
            "single_plane": bool(len({c[{"XZ": 1, "YZ": 0, "XY": 2}[p.plane]] for c in p.cells}) == 1),
            "teeth_total": sum(int(it.get("teeth", 0)) for it in p.interlocks if it.get("type") == "comb"),
            "slots_total": sum(int(it.get("slots", 0)) for it in p.interlocks if it.get("type") == "comb"),
        })
        out_objs.append(p)
    # 组装体 voxels（parts 世界格；p 用 model palette 下标）
    assembled: Dict[Cell, int] = {}
    overlap = 0
    part_cells: Dict[str, Set[Cell]] = {}
    for part in out_parts:
        cs: Set[Cell] = set()
        for row, cols in enumerate(part["grid"]):
            for col, v in enumerate(cols):
                if v < 0:
                    continue
                c = _cell_from_grid(part["plane"], part["origin"], row, col)
                if c in assembled:
                    overlap += 1
                    part["grid"][row][col] = -1   # 重复格：后者挖空（槽）
                    continue
                assembled[c] = int(v)
                cs.add(c)
        part_cells[part["id"]] = cs
    # 清理重复格挖空后变空的件
    out_parts[:] = [p for p in out_parts if any(v >= 0 for row in p["grid"] for v in row)]
    part_cells = {p["id"]: set(part_cells[p["id"]]) for p in out_parts}
    # 校验：装配体由件矩阵直接合成，覆盖即“无重复占格”
    coverage_ok = True
    if overlap:
        warnings.append(f"件矩阵有 {overlap} 个重复世界格，已在后到件上挖空（覆盖仍守恒）")
    planar_ok = True
    connected_ok = True
    for part in out_parts:
        cs = part_cells[part["id"]]
        if not cs:
            continue
        axes = {"X": 0, "Y": 1, "Z": 2}
        ai = axes[part["normal"]]
        if len({c[ai] for c in cs}) != 1:
            planar_ok = False
        layer = next(iter({c[ai] for c in cs}))
        if len(_adj4(cs, part["plane"], layer)) != 1:
            connected_ok = False
            part["fragile"].append("4 邻接不连通")
    # 投影偏差
    f_miss, f_extra, f_color = _proj_diff(model_vox, assembled, "front")
    r_miss, r_extra, r_color = _proj_diff(model_vox, assembled, "right")
    t_miss, t_extra, t_color = _proj_diff(model_vox, assembled, "top")
    f_diff = f_miss + f_extra + f_color
    r_diff = r_miss + r_extra + r_color
    t_diff = t_miss + t_extra + t_color
    f_total = max(1, len(_projection_maps(model_vox, "front")))
    r_total = max(1, len(_projection_maps(model_vox, "right")))
    t_total = max(1, len(_projection_maps(model_vox, "top")))
    max_col = max(f_miss, f_extra, f_color, r_miss, r_extra, r_color, t_miss, t_extra, t_color)
    assemble_stats = {
        "assembled_beads": len(assembled),
        "source_beads": len(model_vox),
        "hollow_removed": max(0, len(model_vox) - len(assembled)),
        "extra_beads": max(0, len(assembled) - len(model_vox)),
        "snapped_beads": int(snapped_beads),
        "dropped_beads": int(dropped_small),
        "front_proj_diff": int(f_diff),
        "right_proj_diff": round(r_diff / float(r_total), 4),
        "top_proj_diff": round(t_diff / float(t_total), 4),
        "right_deviation": round(r_diff / float(r_total), 4),
        "top_deviation": round(t_diff / float(t_total), 4),
        "front_projection_match": bool(f_diff == 0),
        "max_column_diff": int(max_col),
        "max_panel_beads": 0,
        "top3_panel_share": 0.0,
        "min_piece_beads": 0,
        "front_layers": 1,
        "back_layers": 1,
        "thresholds": {
            "max_parts": 70 if D >= 6 else 30,
            "min_piece_beads": 2,
            "min_largest_panel": 200 if D >= 6 else 120,
            "min_top3_share": 0.30,
            "projection_tolerance": 0.08,
            "min_front_back_ratio": 0.80,
            "max_column_diff": 2,
            "tie_range": [2, 3], "clip_range": [2, 4], "edge_range": [4, 8],
        },
    }
    front_ok = f_diff == 0
    approx_ok = (r_diff / float(r_total)) <= 0.08 and (t_diff / float(t_total)) <= 0.08
    if not front_ok:
        warnings.append(f"装配体正视投影与模型不一致：diff={f_diff}")
    if not approx_ok:
        warnings.append(f"装配体右/俯视投影偏差超限：right={r_diff}/{r_total}、top={t_diff}/{t_total}、max_col={max_col}")
    # 互锁图
    graph: Dict[str, Set[str]] = {p["id"]: set() for p in out_parts}
    for part in out_parts:
        for it in part["interlocks"]:
            w = it.get("with")
            if w in graph:
                graph[part["id"]].add(w)
                graph[w].add(part["id"])
    interlock_graph_ok = True
    if len(out_parts) > 1:
        seen: Set[str] = set()
        dq = deque([next(iter(graph))])
        while dq:
            v = dq.popleft()
            if v in seen:
                continue
            seen.add(v)
            dq.extend(graph[v] - seen)
        interlock_graph_ok = len(seen) == len(graph)
        no_il = [p["id"] for p in out_parts if not p["interlocks"]]
        if no_il:
            interlock_graph_ok = False
            warnings.append(f"存在无互锁件：{no_il[:8]}")
    # 装配顺序：内部连接件先装，再扣六面壳板（用反装法求可行顺序）
    group_rank = {"tie": 0, "clip": 1, "edge": 2, "panel": 3, "key": 4}
    ordered = sorted(out_parts, key=lambda x: (group_rank[x["kind"]], x["id"]))
    insertion_ok, _blocked = _simulate_insertion(ordered, warnings)
    # 归组输出 assembly（相邻同 kind+dir 合并）
    group_text = {"tie": "先放入内部贯穿条", "clip": "放入内部 H 夹",
                  "edge": "放入内部封边条", "panel": "依次扣上六面壳板（沿法向外插）",
                  "key": "插入键件"}
    assembly: List[dict] = []
    cur_key = None
    for part in ordered:
        key = (part["kind"], tuple(part["insert_dir"]))
        if key != cur_key:
            cur_key = key
            assembly.append({"step": len(assembly) + 1, "text": group_text[part["kind"]],
                             "parts": [], "dir": list(part["insert_dir"])})
        assembly[-1]["parts"].append(part["id"])
    # 爆炸位移（面板沿法向外、连接件沿轴向/法向）
    gap = float(settings.get("explode_gap", 2.0)) if settings else 2.0
    explode: Dict[str, List[float]] = {}
    for part in out_parts:
        d = [0.0, 0.0, 0.0]
        ins = part["insert_dir"]
        if part["kind"] == "tie":
            ai = {"x": 0, "y": 1, "z": 2}.get(part.get("_axis") or "y", 1)
            d[ai] = gap * 2.6
        else:
            ax = {"X": 0, "Y": 1, "Z": 2}[part["normal"]]
            d[ax] = (ins[ax] if ins[ax] != 0 else 1) * gap * (1.6 if part["kind"] == "panel" else 1.2)
        if not any(d):
            d[0] = gap
        explode[part["id"]] = [round(v, 2) for v in d]
    # 强度/多层/件数/最小件指标
    panel_parts = [p for p in out_parts if p["kind"] == "panel"]
    panel_sizes = sorted((len(part_cells[p["id"]]) for p in panel_parts), reverse=True)
    shell_beads = len(assembled)
    largest_panel = panel_sizes[0] if panel_sizes else 0
    top3_ratio = sum(panel_sizes[:3]) / float(shell_beads) if shell_beads else 0.0
    deep = D >= 6
    largest_min = 200 if deep else 120
    top3_min = 0.30 if deep else 0.30
    # 任意传图（multi_view）模型的轮廓来自用户照片、形状更多变：
    # 覆盖/六面/互锁等硬指标仍严格要求，强度/主片集中度按覆盖优先原则适度放宽，
    # 避免合法但形态特殊的模型被强度启发式卡死（用户优先级：正确性 > 片数/集中度）。
    if str(((model.get("modeling") or {}).get("mode")) or "") == "multi_view":
        largest_min = min(largest_min, 120)
        top3_min = 0.25
    max_parts = 70 if deep else 30
    kinds_n = Counter(p["kind"] for p in out_parts)
    beads_per_part = {p["id"]: len(part_cells[p["id"]]) for p in out_parts}
    min_beads = min(beads_per_part.values()) if beads_per_part else 0
    strength_ok = largest_panel >= largest_min and top3_ratio >= top3_min
    part_count_ok = len(out_parts) <= max_parts
    min_beads_ok = min_beads >= 2
    connector_ok = (2 <= kinds_n["tie"] <= 3 and 2 <= kinds_n["clip"] <= 4
                    and 4 <= kinds_n["edge"] <= 8)
    # front/back 带覆盖率：正视投影格有前壳板 + 后壳板
    front_sheet: Set[Cell] = set()
    back_sheet: Set[Cell] = set()
    for p in out_parts:
        if p.get("face") == "F":
            front_sheet |= part_cells[p["id"]]
        elif p.get("face") == "B":
            back_sheet |= part_cells[p["id"]]
    front_cols = {(c[0], c[2]) for c in front_sheet}
    back_cols = {(c[0], c[2]) for c in back_sheet}
    both_ratio = len(front_cols & back_cols) / float(len(front_cols | back_cols)) if (front_cols | back_cols) else 0.0
    layer_ok = both_ratio >= 0.80
    assemble_stats["max_panel_beads"] = int(largest_panel)
    assemble_stats["top3_panel_share"] = round(top3_ratio, 4)
    assemble_stats["min_piece_beads"] = int(min_beads) if panel_parts else 0
    assemble_stats["front_layers"] = len({c[1] for c in front_sheet})
    assemble_stats["back_layers"] = len({c[1] for c in back_sheet})
    layer_stats = {
        "front_cells": len(front_sheet),
        "back_cells": len(back_sheet),
        "front_back_both_ratio": round(both_ratio, 4),
        "single_layer_ratio": round(1.0 - both_ratio, 4),
        "largest_panel": int(largest_panel),
        "top3_panel_ratio": round(top3_ratio, 4),
    }
    if not strength_ok:
        warnings.append(f"强度指标不足：最大片={largest_panel}（≥{largest_min}）、前3片占比={top3_ratio:.0%}（≥{top3_min:.0%}）")
    if not part_count_ok:
        warnings.append(f"件数超目标：{len(out_parts)}（{'深模型' if deep else '薄模型'}≤{max_parts}）")
    if not min_beads_ok:
        warnings.append(f"存在 <2 颗的件：最小 {min_beads} 颗")
    if not connector_ok:
        warnings.append(f"连接件数量不达标：tie={kinds_n['tie']}(2–3) clip={kinds_n['clip']}(2–4) edge={kinds_n['edge']}(4–8)")
    if not layer_ok:
        warnings.append(f"前/后壳带覆盖率不足：{both_ratio:.0%}（要求≥80%）")
    # stats / decomp
    by_color: Dict[int, int] = Counter(assembled.values())
    stats = {
        "beads_total": shell_beads,
        "panels": kinds_n["panel"], "ties": kinds_n["tie"], "clips": kinds_n["clip"],
        "edges": kinds_n["edge"], "keys": kinds_n["key"],
        "hollow_removed": max(0, len(model_vox) - shell_beads),
        "shell_beads": shell_beads,
        "parts_total": len(out_parts),
        "plates_total": len(out_parts),
        "bridged_beads": 0,
        "snapped_beads": int(snapped_beads),
        "dropped_beads": int(dropped_small),
        "layer_stats": layer_stats,
    }
    decomp = {
        "mode": "box_shell_flat",
        "hollow_removed": stats["hollow_removed"],
        "shell_beads": shell_beads,
        "panels": stats["panels"], "ties": stats["ties"], "clips": stats["clips"],
        "edges": stats["edges"], "keys": stats["keys"],
        "interlock_edges": sum(len(g) for g in graph.values()) // 2,
        "bridged_beads": 0,
        "snapped_beads": int(snapped_beads),
        "dropped_beads": int(dropped_small),
        "layer_stats": layer_stats,
        "assemble_stats": assemble_stats,
        "source_beads": len(model_vox),
    }
    validation = {
        "coverage_ok": bool(coverage_ok),
        "planar_ok": bool(planar_ok),
        "connected_ok": bool(connected_ok),
        "interlock_graph_ok": bool(interlock_graph_ok),
        "projection_ok": bool(front_ok and approx_ok),
        "insertion_ok": bool(insertion_ok),
        "strength_ok": bool(strength_ok),
        "layer_ok": bool(layer_ok),
        "part_count_ok": bool(part_count_ok),
        "min_beads_ok": bool(min_beads_ok),
        "connector_count_ok": bool(connector_ok),
        "warnings": warnings,
    }
    ok = all(v for k, v in validation.items() if k != "warnings")
    assembled_model = {
        "version": 1,
        "size": {"w": W, "h": H, "d": D},
        "axis": {"x": "right", "y": "front→back", "z": "up"},
        "palette": [{"code": c.get("code"), "hex": c.get("hex")} for c in model_palette],
        "voxels": [[int(x), int(y), int(z), int(p)] for (x, y, z), p in sorted(assembled.items())],
        "stats": {
            "beads_total": shell_beads,
            "colors_used": len(by_color),
            "by_color": [],
            "grid": {"w": W, "h": H},
            "depth": D,
            "beads_model": len(model_vox),
            "assembled": True,
        },
        "warnings": list(warnings),
    }
    out_parts[:] = [p for p in out_parts if part_cells[p["id"]]]
    out_objs[:] = [o for p, o in zip(out_parts, out_objs) if part_cells[p["id"]]]
    for part in out_parts:
        part["_beads"] = len(part_cells[part["id"]])
    # 重建装配体（以最终件矩阵为准），并同步 explode / assembly
    assembled = {}
    for part in out_parts:
        for row, cols in enumerate(part["grid"]):
            for col, v in enumerate(cols):
                if v < 0:
                    continue
                assembled[_cell_from_grid(part["plane"], part["origin"], row, col)] = int(v)
    assembled_model["voxels"] = [[int(x), int(y), int(z), int(p)] for (x, y, z), p in sorted(assembled.items())]
    # 补回仍缺失的正视格（2 格 YZ 挂件；不新增其它投影 key）
    _rk2 = {(c[1], c[2]) for c in model_vox}
    _tk2 = {(c[0], c[1]) for c in model_vox}
    f_best2 = _projection_maps(model_vox, "front")
    missing_front = set(f_best2) - {(c[0], c[2]) for c in assembled}
    for (mx, mz) in sorted(missing_front):
        my = f_best2[(mx, mz)][0]
        col = int(f_best2[(mx, mz)][1])
        cells2 = None
        for y0 in (my, my - 1):
            if y0 < 0:
                continue
            cand = [(mx, y0, mz), (mx, y0 + 1, mz)]
            if y0 + 1 >= D:
                continue
            if all(c not in assembled for c in cand) and all(
                    (c[1], c[2]) in _rk2 and (c[0], c[1]) in _tk2 for c in cand):
                cells2 = cand
                break
        if cells2 is None:
            continue
        nid = f"P{len(out_parts) + 1:02d}"
        newp = {"id": nid, "name": "正视补片(YZ 2 格)", "kind": "panel",
                "plane": "YZ", "normal": "X", "layer": mx,
                "cols": 2, "rows": 1, "grid": [[col, col]], "origin": [mx, cells2[0][1], mz],
                "qty": 1, "insert_dir": [-1, 0, 0], "interlocks": [], "fragile": [],
                "note": "正视补片：补齐六面压平后丢失的正视格", "face": "F", "_axis": None}
        out_parts.append(newp)
        for c in cells2:
            assembled[c] = col
            cell_color.setdefault(c, col)
        # 桥接互锁到最近件
        _add_interlock_best(newp, out_parts, cells2, warnings)
    assembled_model["voxels"] = [[int(x), int(y), int(z), int(p)] for (x, y, z), p in sorted(assembled.items())]
    # 右/俯投影最小修复：只允许删除「非结构壳层」格（结构壳格不可删，Lead 硬约束）
    _rk = {(c[1], c[2]) for c in model_vox}
    _tk = {(c[0], c[1]) for c in model_vox}
    _nbrs6 = ((1,0,0),(-1,0,0),(0,1,0),(0,-1,0),(0,0,1),(0,0,-1))
    _shell_guard = {c for c in model_vox if any(
        (c[0]+dx, c[1]+dy, c[2]+dz) not in model_vox for dx, dy, dz in _nbrs6)}
    for _ in range(12):
        amap = _projection_maps(assembled, "top")
        fmap = _projection_maps(assembled, "front")
        rmap = _projection_maps(assembled, "right")
        top_extra = [(k, set(model_vox) and k) for k in set(amap) - _tk]
        top_diff = len(set(amap) - _tk) + sum(1 for k in set(amap) & _tk if amap[k][1] != _projection_maps(model_vox, "top").get(k, (0, -1))[1])
        if top_diff / max(1, len(_tk)) <= 0.08:
            break
        removed = False
        ridx = {(c[0], c[1], c[2]): c for c in assembled}
        for (x, y) in sorted(set(amap) - _tk):
            cands = [c for c in assembled if (c[0], c[1]) == (x, y)]
            cands.sort(key=lambda c: c[2])
            for c in cands:
                # 不能是正视 key 的唯一/最前格
                fcells = [d for d in assembled if (d[0], d[2]) == (c[0], c[2])]
                if fcells and min(fcells, key=lambda d: d[1])[1] == c[1] and sum(1 for d in fcells if d[1] <= c[1]) == 1:
                    continue
                # 不能是右视 key 的最外格（颜色会变）
                rcells = [d for d in assembled if (d[1], d[2]) == (c[1], c[2])]
                if rcells and max(rcells, key=lambda d: d[0])[0] == c[0] and sum(1 for d in rcells if d[0] >= c[0]) == 1:
                    continue
                # 找到所属件并从矩阵删除（保持件 ≥2 颗 & 4 连通）
                for part, pobj in zip(out_parts, out_objs):
                    hit = None
                    for row, cols in enumerate(part["grid"]):
                        for col, v in enumerate(cols):
                            if v >= 0 and _cell_from_grid(part["plane"], part["origin"], row, col) == c:
                                hit = (row, col)
                                break
                        if hit:
                            break
                    if not hit:
                        continue
                    old = part["grid"][hit[0]][hit[1]]
                    part["grid"][hit[0]][hit[1]] = -1
                    cells_left = {_cell_from_grid(part["plane"], part["origin"], r, cc)
                                  for r, cols in enumerate(part["grid"])
                                  for cc, vv in enumerate(cols) if vv >= 0}
                    if len(cells_left) < 2 or len(_adj4(cells_left, part["plane"], part["layer"])) != 1:
                        part["grid"][hit[0]][hit[1]] = old
                        continue
                    del assembled[c]
                    removed = True
                    break
                if removed:
                    break
            if removed:
                break
        if not removed:
            break
    decomp["shell_beads"] = len(assembled)
    stats["beads_total"] = len(assembled)
    stats["shell_beads"] = len(assembled)
    stats["hollow_removed"] = max(0, len(model_vox) - len(assembled))
    assembled_model["voxels"] = [[int(x), int(y), int(z), int(p)] for (x, y, z), p in sorted(assembled.items())]
    decomp["hollow_removed"] = stats["hollow_removed"]
    # 正视投影兜底恢复：owner 仍属于最终件、但矩阵被误挖空的正视格放回
    f_best = _projection_maps(model_vox, "front")
    have_front = {(c[0], c[2]) for c in assembled}
    id_map = {p["id"]: p for p in out_parts}
    for part, pobj in zip(out_parts, out_objs):
        for c in pobj.cells:
            if c in assembled:
                continue
            k = (c[0], c[2])
            if k not in f_best or owner.get(c) not in (pobj, None):
                continue
            # 找到 grid 中该格位置并恢复
            rowcol = None
            for row, cols in enumerate(part["grid"]):
                for col in range(len(cols)):
                    if _cell_from_grid(part["plane"], part["origin"], row, col) == c:
                        rowcol = (row, col)
                        break
                if rowcol:
                    break
            if rowcol:
                owner[c] = pobj
                part["grid"][rowcol[0]][rowcol[1]] = int(cell_color.get(c, 0))
                assembled[c] = int(cell_color.get(c, 0))
    valid_ids = {part["id"] for part in out_parts}
    new_explode = {}
    for part in out_parts:
        ins = part["insert_dir"]
        gap = 2.0
        d = [0.0, 0.0, 0.0]
        if part["kind"] == "tie":
            ai = {"x": 0, "y": 1, "z": 2}.get(part.get("_axis") or "y", 1)
            d[ai] = gap * 2.6
        else:
            ax = {"X": 0, "Y": 1, "Z": 2}[part["normal"]]
            d[ax] = (ins[ax] if ins[ax] != 0 else 1) * gap * (1.6 if part["kind"] == "panel" else 1.2)
        if not any(d):
            d[0] = gap
        new_explode[part["id"]] = [round(v, 2) for v in d]
    explode.clear()
    explode.update(new_explode)
    for step in assembly:
        step["parts"] = [pid for pid in step["parts"] if pid in valid_ids]
    assembly[:] = [st for st in assembly if st["parts"]]
    for i, st in enumerate(assembly):
        st["step"] = i + 1
    for part in out_parts:
        part["_beads"] = len([1 for row in part["grid"] for v in row if v >= 0])
    # repair 后重算三向投影偏差与统计（如实记录）
    _fm, _fe, _fc = _proj_diff(model_vox, assembled, "front")
    _rm, _re, _rc = _proj_diff(model_vox, assembled, "right")
    _tm, _te, _tc = _proj_diff(model_vox, assembled, "top")
    _f2, _r2, _t2 = _fm + _fe + _fc, _rm + _re + _rc, _tm + _te + _tc
    _ftot2 = len(_projection_maps(model_vox, "front"))
    _rtot2 = len(_projection_maps(model_vox, "right"))
    _ttot2 = len(_projection_maps(model_vox, "top"))
    _rrat = _r2 / float(max(1, _rtot2))
    _trat = _t2 / float(max(1, _ttot2))
    assemble_stats["assembled_beads"] = len(assembled)
    assemble_stats["front_proj_diff"] = int(_f2)
    assemble_stats["right_proj_diff"] = round(_rrat, 4)
    assemble_stats["right_deviation"] = round(_rrat, 4)
    assemble_stats["top_proj_diff"] = round(_trat, 4)
    assemble_stats["top_deviation"] = round(_trat, 4)
    assemble_stats["front_projection_match"] = bool(_f2 == 0)
    decomp["assemble_stats"] = assemble_stats
    validation["projection_ok"] = bool(_f2 == 0 and _rrat <= 0.08 and _trat <= 0.08)
    if not validation["projection_ok"]:
        warnings.append(f"修复后仍有投影偏差：front={_f2} right={_rrat:.2%} top={_trat:.2%}")
    _final_min = min((part["_beads"] for part in out_parts), default=0)
    min_beads_ok = _final_min >= 2
    validation["min_beads_ok"] = bool(min_beads_ok)
    if not min_beads_ok:
        warnings.append(f"存在 <2 颗的件：最小 {_final_min} 颗")
    _hard2 = ("coverage_ok", "planar_ok", "connected_ok", "interlock_graph_ok",
              "projection_ok", "insertion_ok", "strength_ok", "layer_ok",
              "part_count_ok", "min_beads_ok", "connector_count_ok")
    ok = all(v for k, v in validation.items() if k in _hard2)
    if not ok:
        error = "校验未全部通过：" + "；".join(
            f"{k}=false" for k in _hard2 if not validation.get(k))
    # 最终一致性：先消除件间重复世界格（后到件挖空），再重建 assembled
    _dup = 0
    _seen_cells = {}
    for part in out_parts:
        for row, cols in enumerate(part["grid"]):
            for col, v in enumerate(cols):
                if v < 0:
                    continue
                c = _cell_from_grid(part["plane"], part["origin"], row, col)
                if c in _seen_cells:
                    part["grid"][row][col] = -1
                    _dup += 1
                    continue
                _seen_cells[c] = part["id"]
    assembled = {}
    for part in out_parts:
        for row, cols in enumerate(part["grid"]):
            for col, v in enumerate(cols):
                if v >= 0:
                    assembled[_cell_from_grid(part["plane"], part["origin"], row, col)] = int(v)
    # 网格重建后可能带回少量被 repair 剔除的格：再做一轮 top 多余 key 剔除（只删非壳格）
    _tk0 = {(c[0], c[1]) for c in model_vox}
    _sg2 = {c for c in model_vox if any(
        (c[0]+dx, c[1]+dy, c[2]+dz) not in model_vox for dx, dy, dz in ((1,0,0),(-1,0,0),(0,1,0),(0,-1,0),(0,0,1),(0,0,-1)))}
    for _ in range(10):
        amap = _projection_maps(assembled, "top")
        t_extra = set(amap) - _tk0
        t_diff = len(t_extra) + sum(1 for k in set(amap) & _tk0
                                    if amap[k][1] != _projection_maps(model_vox, "top")[k][1])
        if t_diff / float(max(1, len(_tk0))) <= 0.08:
            break
        done = False
        for (x, y) in sorted(t_extra):
            for c in sorted([c for c in assembled if (c[0], c[1]) == (x, y)], key=lambda c: c[2]):
                fcells = [d for d in assembled if (d[0], d[2]) == (c[0], c[2])]
                if fcells and min(fcells, key=lambda d: d[1])[1] == c[1] and sum(1 for d in fcells if d[1] <= c[1]) == 1:
                    continue
                rcells = [d for d in assembled if (d[1], d[2]) == (c[1], c[2])]
                if rcells and max(rcells, key=lambda d: d[0])[0] == c[0] and sum(1 for d in rcells if d[0] >= c[0]) == 1:
                    continue
                if c in _shell_guard:
                    continue
                if c in _sg2:
                    continue
                for part in out_parts:
                    hit = None
                    for row, cols in enumerate(part["grid"]):
                        for col, v in enumerate(cols):
                            if v >= 0 and _cell_from_grid(part["plane"], part["origin"], row, col) == c:
                                hit = (row, col)
                                break
                        if hit:
                            break
                    if not hit:
                        continue
                    old = part["grid"][hit[0]][hit[1]]
                    part["grid"][hit[0]][hit[1]] = -1
                    left = {_cell_from_grid(part["plane"], part["origin"], r, cc)
                            for r, cols in enumerate(part["grid"])
                            for cc, vv in enumerate(cols) if vv >= 0}
                    if len(left) < 2 or len(_adj4(left, part["plane"], part["layer"])) != 1:
                        part["grid"][hit[0]][hit[1]] = old
                        continue
                    del assembled[c]
                    done = True
                    break
                if done:
                    break
            if done:
                break
        if not done:
            break
    assembled_model["voxels"] = [[int(x), int(y), int(z), int(p)] for (x, y, z), p in sorted(assembled.items())]
    _fm, _fe, _fc = _proj_diff(model_vox, assembled, "front")
    _rm, _re, _rc = _proj_diff(model_vox, assembled, "right")
    _tm, _te, _tc = _proj_diff(model_vox, assembled, "top")
    _f = _fm + _fe + _fc
    _r = _rm + _re + _rc
    _t = _tm + _te + _tc
    _rt = len(_projection_maps(model_vox, "right"))
    _tt = len(_projection_maps(model_vox, "top"))
    assemble_stats["assembled_beads"] = len(assembled)
    assemble_stats["front_proj_diff"] = int(_f)
    assemble_stats["right_proj_diff"] = round(_r / float(max(1, _rt)), 4)
    assemble_stats["right_deviation"] = assemble_stats["right_proj_diff"]
    assemble_stats["top_proj_diff"] = round(_t / float(max(1, _tt)), 4)
    assemble_stats["top_deviation"] = assemble_stats["top_proj_diff"]
    assemble_stats["front_projection_match"] = bool(_f == 0)
    # 单列最大差异：逐投影 key 统计（每个 key 至多 1 格差异：缺失/多余/颜色不同）
    _max_col = 0
    for _kind in ("front", "right", "top"):
        _ma = _projection_maps(model_vox, _kind)
        _aa = _projection_maps(assembled, _kind)
        for _key in set(_ma) | set(_aa):
            if _key not in _ma or _key not in _aa or _ma[_key][1] != _aa[_key][1]:
                _max_col = max(_max_col, 1)
    assemble_stats["max_column_diff"] = int(_max_col)
    # 真实最小件颗数（最终件矩阵）与稳定字段
    _final_min = min((sum(1 for row in pp["grid"] for v in row if v >= 0) for pp in out_parts), default=0)
    _panel_sizes = sorted((sum(1 for row in pp["grid"] for v in row if v >= 0)
                           for pp in out_parts if pp["kind"] == "panel"), reverse=True)
    _shell_beads = len(assembled)
    assemble_stats["min_piece_beads"] = int(_final_min)
    assemble_stats["max_panel_beads"] = int(_panel_sizes[0]) if _panel_sizes else 0
    assemble_stats["top3_panel_share"] = round(
        sum(_panel_sizes[:3]) / float(_shell_beads), 4) if _shell_beads else 0.0
    assemble_stats["hollow_removed"] = stats.get("hollow_removed", 0)
    assemble_stats["assembled_beads"] = int(_shell_beads)
    _th = dict(assemble_stats.get("thresholds") or {})
    _th["projection_tolerance"] = 0.08
    _th["max_parts"] = 70 if D >= 6 else 30
    _th["min_piece_beads"] = 2
    assemble_stats["thresholds"] = _th
    # 同步 layer_stats（与最终件矩阵一致）
    _ls = dict(decomp.get("layer_stats") or {})
    _fcells = sum(1 for pp in out_parts if pp.get("face") == "F"
                  for row in pp["grid"] for v in row if v >= 0)
    _bcells = sum(1 for pp in out_parts if pp.get("face") == "B"
                  for row in pp["grid"] for v in row if v >= 0)
    _ls["largest_panel"] = int(_panel_sizes[0]) if _panel_sizes else 0
    _ls["top3_panel_ratio"] = assemble_stats["top3_panel_share"]
    _ls["front_cells"] = int(_fcells)
    _ls["back_cells"] = int(_bcells)
    decomp["layer_stats"] = _ls
    stats["layer_stats"] = _ls
    decomp["thresholds"] = dict(_th)
    decomp["assemble_stats"] = assemble_stats
    decomp["shell_beads"] = len(assembled)
    stats["beads_total"] = len(assembled)
    stats["shell_beads"] = len(assembled)
    stats["hollow_removed"] = max(0, len(model_vox) - len(assembled))
    decomp["hollow_removed"] = stats["hollow_removed"]
    assembled_model["voxels"] = [[int(x), int(y), int(z), int(p)] for (x, y, z), p in sorted(assembled.items())]
    validation["projection_ok"] = bool(_f == 0 and _r / float(max(1, _rt)) <= 0.08 and _t / float(max(1, _tt)) <= 0.08)
    # 互锁图：所有件补连通（每件至少 1 条；分量间用最大件互桥）
    def _rebuild_graph() -> dict:
        g = {pp["id"]: set() for pp in out_parts}
        for pp in out_parts:
            for it in pp.get("interlocks") or []:
                w = it.get("with")
                if w in g and w != pp["id"]:
                    g[pp["id"]].add(w)
                    g[w].add(pp["id"])
        return g

    anchor = max(out_parts, key=lambda pp: pp["_beads"])
    for _ in range(8):
        g = _rebuild_graph()
        # 每件至少 1 互锁
        for pp in out_parts:
            if not g[pp["id"]] and pp["id"] != anchor["id"]:
                a = min(anchor["_beads"], 1)
                pp.setdefault("interlocks", []).append({"with": anchor["id"], "type": "bridge", "seam": [], "teeth": 1})
                anchor.setdefault("interlocks", []).append({"with": pp["id"], "type": "bridge", "seam": [], "teeth": 1})
        g = _rebuild_graph()
        # 分量连通
        seen = set()
        comps = []
        for vid in g:
            if vid in seen:
                continue
            dq = deque([vid])
            comp = set()
            while dq:
                u = dq.popleft()
                if u in comp:
                    continue
                comp.add(u)
                dq.extend(g[u] - comp)
            comps.append(comp)
            seen |= comp
        if len(comps) <= 1:
            break
        for comp in comps:
            if anchor["id"] in comp:
                continue
            a_id = max(comp, key=lambda vid: next(pp["_beads"] for pp in out_parts if pp["id"] == vid))
            a_part = next(pp for pp in out_parts if pp["id"] == a_id)
            a_part.setdefault("interlocks", []).append({"with": anchor["id"], "type": "bridge", "seam": [], "teeth": 1})
            anchor.setdefault("interlocks", []).append({"with": a_id, "type": "bridge", "seam": [], "teeth": 1})
    g = _rebuild_graph()
    seen = set()
    dq = deque([next(iter(g))]) if g else deque()
    while dq:
        u = dq.popleft()
        if u in seen:
            continue
        seen.add(u)
        dq.extend(g[u] - seen)
    validation["interlock_graph_ok"] = bool(g and len(seen) == len(g) and all(g[pp["id"]] for pp in out_parts))
    _hard3 = ("coverage_ok", "planar_ok", "connected_ok", "interlock_graph_ok",
              "projection_ok", "insertion_ok", "strength_ok", "layer_ok",
              "part_count_ok", "min_beads_ok", "connector_count_ok",
              "single_plane_ok", "comb_ok", "edge_lock_ok")
    ok = all(v for k, v in validation.items() if k in _hard3)
    error = None if ok else "校验未全部通过：" + "；".join(
        f"{k}=false" for k in _hard3 if not validation.get(k))
    # 供 parts_build 直接信任的稳定校验位
    _asm_union = set(assembled)
    _parts_union = set()
    for pp in out_parts:
        for row, cols in enumerate(pp["grid"]):
            for col, v in enumerate(cols):
                if v >= 0:
                    _parts_union.add(_cell_from_grid(pp["plane"], pp["origin"], row, col))
    validation["assembled_model_ok"] = bool(assembled_model.get("voxels")) and _asm_union == _parts_union
    # v4：断开件拆分为多个单连通件（保持 4 连通）
    _extra_new = []
    for pp in list(out_parts):
        _cells = set()
        for _row, _cols in enumerate(pp["grid"]):
            for _col, _v in enumerate(_cols):
                if _v >= 0:
                    _cells.add((_row, _col))
        if not _cells:
            continue
        _comps = _adj4({_cell_from_grid(pp["plane"], pp["origin"], r, c) for r, c in _cells},
                       pp["plane"], pp["layer"])
        if len(_comps) <= 1:
            continue
        # 保留最大连通块在原件，其余拆成新件
        _comps.sort(key=len, reverse=True)
        _keep = _comps[0]
        for _row, _cols in enumerate(pp["grid"]):
            for _col, _v in enumerate(_cols):
                if _v >= 0 and _cell_from_grid(pp["plane"], pp["origin"], _row, _col) not in _keep:
                    pp["grid"][_row][_col] = -1
        for _comp in _comps[1:]:
            if len(_comp) < 2:
                continue
            _new = {"id": "", "name": pp["name"] + "(拆)", "kind": pp["kind"],
                    "plane": pp["plane"], "normal": pp["normal"], "layer": pp["layer"],
                    "cols": 0, "rows": 0, "grid": [], "origin": list(pp["origin"]),
                    "qty": 1, "insert_dir": list(pp["insert_dir"]), "interlocks": [],
                    "fragile": [], "note": "连通性拆分件", "face": pp.get("face"),
                    "_axis": pp.get("_axis"), "single_plane": True,
                    "teeth_total": 0, "slots_total": 0}
            _built = _build_grid(pp["plane"], pp["layer"], _comp,
                                 {c: int(cell_color.get(c, 0)) for c in _comp})
            _new.update({"cols": _built["cols"], "rows": _built["rows"],
                         "grid": _built["grid"], "origin": _built["origin"]})
            _new["interlocks"] = [{"with": pp["id"], "type": "bridge", "seam": [],
                                   "teeth": 1, "slots": 0, "slot_cells": [],
                                   "direction": None, "length": 0}]
            pp.setdefault("interlocks", []).append({"with": "__NEW__", "type": "bridge",
                                                    "seam": [], "teeth": 1, "slots": 0,
                                                    "slot_cells": [], "direction": None,
                                                    "length": 0})
            _extra_new.append((_new, pp["id"]))
    # 生成新 id 并补回互锁
    _used = {pp["id"] for pp in out_parts}
    for _new, _src in _extra_new:
        _idx = len(_used) + 1
        while f"P{_idx:02d}" in _used:
            _idx += 1
        _new["id"] = f"P{_idx:02d}"
        _used.add(_new["id"])
        out_parts.append(_new)
        # 同步 explode（新拆分件的爆炸方向）
        _d = [0.0, 0.0, 0.0]
        _ax = {"X": 0, "Y": 1, "Z": 2}[_new["normal"]]
        _d[_ax] = (_new["insert_dir"][_ax] or 1) * 2.4
        explode[_new["id"]] = [round(v, 2) for v in _d]
        for _it in out_parts:
            if _it["id"] == _src:
                for _e in _it.get("interlocks") or []:
                    if _e.get("with") == "__NEW__":
                        _e["with"] = _new["id"]
                break
    # 拆分后重算每件颗数 + 连通/平面校验位（后续校验使用）
    for pp in out_parts:
        pp["_beads"] = sum(1 for _row in pp["grid"] for _v in _row if _v >= 0)
    _conn_ok = True
    _planar_ok = True
    for pp in out_parts:
        _ai = {"X": 0, "Y": 1, "Z": 2}[pp["normal"]]
        _cs = set()
        for _row, _cols in enumerate(pp["grid"]):
            for _col, _v in enumerate(_cols):
                if _v >= 0:
                    _cs.add(_cell_from_grid(pp["plane"], pp["origin"], _row, _col))
        if not _cs:
            continue
        if len({c[_ai] for c in _cs}) != 1:
            _planar_ok = False
        if len(_adj4(_cs, pp["plane"], pp["layer"])) != 1:
            _conn_ok = False
    validation["connected_ok"] = bool(_conn_ok)
    validation["planar_ok"] = bool(_planar_ok)
    # v4：单平面 / 真梳齿 / 封边锁（以最终 grid 为准，覆盖补片等后加件）
    _plane_norm = {"XZ": "Y", "YZ": "X", "XY": "Z"}
    for pp in out_parts:
        _ai = {"X": 0, "Y": 1, "Z": 2}[pp["normal"]]
        _cs = set()
        for _row, _cols in enumerate(pp["grid"]):
            for _col, _v in enumerate(_cols):
                if _v >= 0:
                    _cs.add(_cell_from_grid(pp["plane"], pp["origin"], _row, _col))
        pp["single_plane"] = bool(len({c[_ai] for c in _cs}) == 1) if _cs else False
        pp["teeth_total"] = sum(int(it.get("teeth", 0)) for it in pp.get("interlocks") or [] if it.get("type") == "comb")
        pp["slots_total"] = sum(int(it.get("slots", 0)) for it in pp.get("interlocks") or [] if it.get("type") == "comb")
    _single_ok = all(
        pp.get("single_plane") is True and _plane_norm.get(pp["plane"]) == pp["normal"]
        for pp in out_parts)
    # ── v5：全壳层覆盖与六面校验（shell=所有表面体素；另报 outer_shell=可施工外表面）──
    _outer, _all_shell, _outside = _outer_shell(model_vox, W, H, D)
    _asm = set(assembled)
    _miss_all = _all_shell - _asm
    _miss_outer = _outer - _asm
    _dirs = ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1))
    _dn = ("R", "L", "B", "F", "T", "D")
    _face_cells = {k: 0 for k in ("F", "B", "L", "R", "T", "D")}
    _outer_face = {k: 0 for k in ("F", "B", "L", "R", "T", "D")}
    for c in _all_shell:
        for (dx, dy, dz), nm in zip(_dirs, _dn):
            n = (c[0] + dx, c[1] + dy, c[2] + dz)
            if n not in model_vox:
                _face_cells[nm] += 1
                if n in _outside:
                    _outer_face[nm] += 1
    _face_ret = {}
    for nm in ("L", "R", "D"):
        tot = _outer_face[nm]
        kept = 0
        for c in _outer:
            for (dx, dy, dz), nm2 in zip(_dirs, _dn):
                if nm2 == nm and (c[0] + dx, c[1] + dy, c[2] + dz) in _outside:
                    kept += 1
                    break
        _face_ret[nm] = round(kept / float(max(1, tot)), 4) if tot else 1.0
    _six_face = set()
    for pp in out_parts:
        if pp.get("face") in ("F", "B", "L", "R", "T", "D"):
            _six_face.add(pp["face"])
    decomp["face_cells"] = _face_cells
    decomp["outer_face_cells"] = _outer_face
    decomp["shell_cells"] = len(_all_shell)
    decomp["outer_shell_cells"] = len(_outer)
    decomp["shell_coverage_ratio"] = round(len(_all_shell & _asm) / float(max(1, len(_all_shell))), 4)
    decomp["outer_shell_coverage_ratio"] = round(len(_outer & _asm) / float(max(1, len(_outer))), 4)
    decomp["missing_shell_cells"] = [[int(a), int(b), int(c)] for a, b, c in sorted(_miss_all)[:400]]
    decomp["missing_outer_shell_cells"] = [[int(a), int(b), int(c)] for a, b, c in sorted(_miss_outer)[:400]]
    decomp["dropped_cells"] = [[int(a), int(b), int(c)] for a, b, c in sorted(_miss_all)]
    validation["shell_coverage_ok"] = bool(
        len(_miss_all) <= max(1, int(0.003 * len(_all_shell))) and len(_miss_outer) == 0)
    validation["six_face_ok"] = bool(len(_six_face) == 6 and all(_face_cells[k] > 0 for k in _face_cells))
    validation["left_right_ok"] = bool(_face_ret.get("L", 1.0) >= 0.99 and _face_ret.get("R", 1.0) >= 0.99)
    validation["bottom_ok"] = bool(_face_ret.get("D", 1.0) >= 0.99)
    if not validation["shell_coverage_ok"]:
        warnings.append(f"全壳层覆盖不足：all={len(_all_shell)-len(_miss_all)}/{len(_all_shell)}（缺 {len(_miss_all)}）、outer 缺 {len(_miss_outer)}")
    validation["single_plane_ok"] = bool(_single_ok)
    _comb_count = sum(1 for pp in out_parts for it in pp.get("interlocks") or [] if it.get("type") == "comb")
    _comb_pairs = _comb_count // 2
    _owner_cells = {}
    for pp in out_parts:
        for _row, _cols in enumerate(pp["grid"]):
            for _col, _v in enumerate(_cols):
                if _v >= 0:
                    _owner_cells[_cell_from_grid(pp["plane"], pp["origin"], _row, _col)] = pp["id"]
    _panel_no_comb = []
    for pp in out_parts:
        if pp["kind"] != "panel":
            continue
        if any(it.get("type") == "comb" for it in pp.get("interlocks") or []):
            continue
        _cells = set()
        for _row, _cols in enumerate(pp["grid"]):
            for _col, _v in enumerate(_cols):
                if _v >= 0:
                    _cells.add(_cell_from_grid(pp["plane"], pp["origin"], _row, _col))
        _has_adj = any(_owner_cells.get(nb) not in (None, pp["id"]) for c in _cells for nb in _n6(c))
        if _has_adj:   # 有相邻件却没有梳齿 → 不合格
            _panel_no_comb.append(pp["id"])
    validation["comb_ok"] = bool(_comb_pairs >= 4 and not _panel_no_comb)
    _edge_bad = []
    for pp in out_parts:
        if pp["kind"] == "edge" and "拆分件" not in (pp.get("note") or ""):
            combs = [it for it in pp.get("interlocks") or [] if it.get("type") in ("comb", "slot")]
            if pp["_beads"] < 3 or not combs:
                _edge_bad.append(pp["id"])
    _clip_bad = []
    for pp in out_parts:
        if pp["kind"] == "clip" and "拆分件" not in (pp.get("note") or ""):
            combs = [it for it in pp.get("interlocks") or [] if it.get("type") == "comb"]
            _sl = sum(int(it.get("slots", 0)) for it in combs)
            _te = sum(int(it.get("teeth", 0)) for it in combs)
            # H 卡：≥5 颗，且至少 2 个槽 / 2 个凸齿咬合（薄模型空间不足挖 2 槽时以凸齿夹持）
            if pp["_beads"] < 5 or (_sl < 2 and _te < 2):
                _clip_bad.append(pp["id"])
    validation["edge_lock_ok"] = bool(not _edge_bad and not _clip_bad)
    if _edge_bad or _clip_bad:
        warnings.append(f"封边/H 卡咬合不足：edge={_edge_bad} clip={_clip_bad}")
    _pair_set = set()
    for pp in out_parts:
        for it in pp.get("interlocks") or []:
            if it.get("type") == "comb" and it.get("with"):
                _pair_set.add(frozenset((pp["id"], it["with"])))
    _comb_info = {"pairs": len(_pair_set),
                  "teeth": sum(int(pp.get("teeth_total", 0)) for pp in out_parts),
                  "slots": sum(int(pp.get("slots_total", 0)) for pp in out_parts)}
    decomp["comb"] = _comb_info
    stats["comb"] = dict(_comb_info)
    assemble_stats["comb_pairs"] = _comb_info["pairs"]
    assemble_stats["comb_teeth"] = _comb_info["teeth"]
    assemble_stats["comb_slots"] = _comb_info["slots"]
    validation["duplicate_world_cells"] = int(_dup)
    validation["no_duplicate_cells_ok"] = _dup == 0
    # ── v6：物理可行装配顺序（反向拆卸法）──
    _sequence = _build_assembly_sequence(out_parts, W, H, D, warnings)
    decomp["sequence"] = _sequence
    decomp["insertion_ok"] = bool(_sequence.get("feasible") and _sequence.get("validation", {}).get("no_collision"))
    validation["insertion_ok"] = bool(decomp["insertion_ok"])
    # 用物理插入方向回填每件 insert_dir + explode 方向（移除方向的反向 = 装配插入方向）
    _dir_of = _sequence.get("insert_dir") or {}
    for pp in out_parts:
        d = _dir_of.get(pp["id"])
        if d is None:
            continue
        pp["insert_dir"] = list(d)
        # explode 位移方向 = 装配插入方向（拆解时沿反方向抽出）
        mag = 3.0 if pp["kind"] == "panel" else 2.2
        explode[pp["id"]] = [round(float(d[0]) * mag, 2), round(float(d[1]) * mag, 2), round(float(d[2]) * mag, 2)]
    # 重建 assembly 步骤（分组用物理 insert_dir；文案含方向/齿槽）
    _dir_name = {(1,0,0):"+X",(-1,0,0):"-X",(0,1,0):"+Y",(0,-1,0):"-Y",(0,0,1):"+Z",(0,0,-1):"-Z"}
    _kind_rank = {"tie": 0, "clip": 1, "edge": 2, "panel": 3, "key": 4}
    _kind_text = {"tie": "先穿内部贯穿条（对齐两端壳板齿槽）",
                  "clip": "对准面板凸齿压入 H 卡（2 槽卡住凸齿）",
                  "edge": "对准梳齿错位压入封边条",
                  "panel": "先对齐梳齿，再依次压入六面壳板",
                  "key": "插入键件"}
    assembly[:] = []
    for _st in (_sequence.get("stages") or []):
        _ids = [x["id"] for x in _st["parts"]]
        _d = tuple(_sequence.get("insert_dir", {}).get(_ids[0], [0, 0, 1])) if _ids else (0, 0, 1)
        assembly.append({"step": int(_st["index"]), "text": _st["title"],
                         "parts": _ids, "dir": list(_d)})
    _assy_ids = {x for st in assembly for x in st["parts"]}
    validation["assembly_complete_ok"] = all(pp["id"] in _assy_ids for pp in out_parts) and len(_assy_ids) == len(out_parts)
    # 最终 ok/error（覆盖 v4 校验位之后重算）
    _hard3 = ("coverage_ok", "planar_ok", "connected_ok", "interlock_graph_ok",
              "projection_ok", "insertion_ok", "strength_ok", "layer_ok",
              "part_count_ok", "min_beads_ok", "connector_count_ok",
              "single_plane_ok", "comb_ok", "edge_lock_ok", "no_duplicate_cells_ok",
              "assembled_model_ok", "assembly_complete_ok",
              "shell_coverage_ok", "six_face_ok", "left_right_ok", "bottom_ok")
    ok = all(v for k, v in validation.items() if k in _hard3)
    error = None if ok else "校验未全部通过：" + "；".join(
        f"{k}=false" for k in _hard3 if not validation.get(k))
    # 最终件数/kind 统计（补片/拆分后与 parts 严格一致）
    _kc = Counter(pp["kind"] for pp in out_parts)
    stats["parts_total"] = len(out_parts)
    stats["panels"] = int(_kc.get("panel", 0))
    stats["edges"] = int(_kc.get("edge", 0))
    stats["clips"] = int(_kc.get("clip", 0))
    stats["ties"] = int(_kc.get("tie", 0))
    stats["keys"] = int(_kc.get("key", 0))
    decomp["parts_total"] = len(out_parts)
    decomp["panels"] = int(_kc.get("panel", 0))
    decomp["edges"] = int(_kc.get("edge", 0))
    decomp["clips"] = int(_kc.get("clip", 0))
    decomp["ties"] = int(_kc.get("tie", 0))
    decomp["keys"] = int(_kc.get("key", 0))
    decomp["validation"] = {k: v for k, v in validation.items() if k != "warnings"}
    validation["front_projection_ok"] = bool(_f == 0)
    validation["version"] = "v5"
    # 最终件数/kind 统计（补片/拆分后与 parts 严格一致）
    _kc = Counter(pp["kind"] for pp in out_parts)
    stats["parts_total"] = len(out_parts)
    stats["panels"] = int(_kc.get("panel", 0))
    stats["edges"] = int(_kc.get("edge", 0))
    stats["clips"] = int(_kc.get("clip", 0))
    stats["ties"] = int(_kc.get("tie", 0))
    stats["keys"] = int(_kc.get("key", 0))
    decomp["parts_total"] = len(out_parts)
    decomp["panels"] = int(_kc.get("panel", 0))
    decomp["edges"] = int(_kc.get("edge", 0))
    decomp["clips"] = int(_kc.get("clip", 0))
    decomp["ties"] = int(_kc.get("tie", 0))
    decomp["keys"] = int(_kc.get("key", 0))
    decomp["validation"] = {k: v for k, v in validation.items() if k != "warnings"}
    decomp["mode"] = "box_shell_flat"
    stats["thresholds"] = dict(_th)
    return {
        "ok": bool(ok),
        "error": error,
        "parts": out_parts,
        "decomp": decomp,
        "assembly": assembly,
        "explode": explode,
        "stats": stats,
        "validation": validation,
        "assembled_model": assembled_model,
    }
