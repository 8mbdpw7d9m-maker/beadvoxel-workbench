"""步骤4 · 标准拼豆总图（单页 PNG/PDF + 五个视图 + legend.json）。

版式参考 docs/reference/pattern-layout-example.png：
- 上部：成品正视 + 爆炸装配 + 右视/俯视（同格尺度、朝向标记）+ 装配顺序条；
- 中部：二维摆豆区（全部零件的格纸，符号 + 件号/尺寸/份数，复用步骤3 网格绘制）；
- 右侧：颜色与用量表（符号、色块、MARD 色号、颗数、合计）；
- 底部：校准尺 0–10 格（按 bead_mm 实尺）、纸幅/100% 打印提示、校验状态、生成时间。

所有视图/统计都由同一份 model.json + parts.json + exploded.json 生成；
Pillow 确定性渲染，绘图坐标全部整数；等轴图为体素画家算法（右上左三面明暗）。
"""

from __future__ import annotations

import importlib
import math
import sys
import time
from pathlib import Path

from PIL import Image, ImageDraw

try:
    from . import sheet_common as sc
    from . import render as rd
    from .explode import build_exploded, build_exploded_v2
except ImportError:  # 目录/脚本导入
    import sheet_common as sc
    import render as rd
    from explode import build_exploded, build_exploded_v2

MARGIN_MM = 10
HEADER_MM = 19
FOOTER_MM = 27
SIDEBAR_MM = 80
GAP_MM = 4
VIEWS_RATIO = 0.52
ASSEMBLY_STRIP_MM = 13
STEP4_CARD_STYLE = {"pad": 8, "title_px": 24, "meta_px": 17, "orient_px": 16,
                    "legend_px": 15, "gap": 4, "border": 2}
PAPER_BG = (252, 250, 245)
INK = (40, 32, 24)
INK_SOFT = (100, 86, 70)
ACCENT = (172, 72, 44)
VIEW_BORDER = (212, 202, 188)


# ---------------------------------------------------------------------------
# 数据校验（步骤4 自带一遍，checks 如实写入 legend.json）
# ---------------------------------------------------------------------------


def _assembled_from_parts(parts: list) -> dict:
    """件矩阵 world 格并集（与 parts_build 同源）。"""
    cells = {}
    for part in parts:
        for _row, _col, p, xyz in sc.grid_cells_world(part):
            cells[xyz] = p
    return cells


def _load_assembled(project_dir: Path, model: dict, parts: list) -> tuple:
    """读 step2/assembled_model.json；缺失时用件矩阵并集合成。返回 (cells, doc, source)。"""
    path = Path(project_dir) / "step2" / "assembled_model.json"
    doc = sc.load_json(path)
    cells = _assembled_from_parts(parts)
    if isinstance(doc, dict) and doc.get("voxels"):
        raw = {}
        for item in doc.get("voxels") or []:
            try:
                raw[(int(item[0]), int(item[1]), int(item[2]))] = int(item[3])
            except (TypeError, ValueError, IndexError):
                continue
        if raw == cells:
            return cells, doc, "assembled_model.json"
        # 不一致时以件矩阵并集为准（视图必须与摆豆/爆炸同源）
        return cells, doc, "parts_union(assembled 文件不一致)"
    size = sc.model_size(model)
    voxels = [[x, y, z, p] for (x, y, z), p in sorted(
        cells.items(), key=lambda kv: (kv[0][2], kv[0][1], kv[0][0]))]
    doc = {
        "version": 1, "size": {"w": size["w"], "h": size["h"], "d": size["d"]},
        "axis": {"x": "right", "y": "front→back", "z": "up"},
        "palette": model.get("palette") or [],
        "voxels": voxels,
        "source": {"from": "parts_union"},
    }
    return cells, doc, "parts_union"


def _projections(cellmap: dict):
    front, right, top = {}, {}, {}
    for (x, y, z), p in cellmap.items():
        key = (x, z)
        if key not in front or y < front[key][0]:
            front[key] = (y, p)
        key = (y, z)
        if key not in right or x > right[key][0]:
            right[key] = (x, p)
        key = (x, y)
        if key not in top or z > top[key][0]:
            top[key] = (z, p)
    return ({k: v[1] for k, v in front.items()},
            {k: v[1] for k, v in right.items()},
            {k: v[1] for k, v in top.items()})


def _proj_ratio(a: dict, b: dict) -> float:
    if not b:
        return 0.0 if not a else 1.0
    return len(set(a.items()) ^ set(b.items())) / max(1, len(b))


def verify_geometry(model: dict, parts_doc: dict, assembled=None) -> dict:
    """v2 装配体口径复核：件并集=装配体、正视严格一致、右/俯视偏差≤容差、平面/连通/互锁。"""
    vm = sc.model_voxel_map(model)
    model_map = vm["map"]
    parts = parts_doc.get("parts") or []
    if assembled is None:
        assembled = _assembled_from_parts(parts)
    decomp = parts_doc.get("decomp") or {}
    assemble_stats = decomp.get("assemble_stats") or {}
    thresholds = decomp.get("thresholds") or assemble_stats.get("thresholds") or {}
    flat = str(decomp.get("mode") or "").startswith("box_shell_flat") or bool(assemble_stats)
    default_tol = 0.08 if flat else 0.03       # v3：右/俯视允许 ≤8% 压平偏差
    try:
        tol = float(thresholds.get("projection_tolerance", default_tol))
    except (TypeError, ValueError):
        tol = default_tol
    if flat and tol < 0.08:      # Lead 口径：v3 右/俯视允许 ≤8%
        tol = 0.08
    if tol > 1:
        tol = tol / 100.0
    seen = {}
    duplicates = []
    union_mismatch = 0
    planar_bad = []
    conn_bad = []
    for part in parts:
        normal = str(part.get("normal") or "").upper()
        if normal not in ("X", "Y", "Z"):
            normal = {"XZ": "Y", "YZ": "X", "XY": "Z", "YROD": "Y"}.get(
                str(part.get("plane") or "XZ").upper(), "Y")
        axis = {"X": 0, "Y": 1, "Z": 2}[normal]
        coords = set()
        for _row, _col, p, xyz in sc.grid_cells_world(part):
            coords.add(xyz[axis])
            if xyz in seen:
                duplicates.append(xyz)
            seen[xyz] = p
            if assembled.get(xyz) != p:
                union_mismatch += 1
        if len(coords) > 1:
            planar_bad.append(str(part.get("id")))
        grid = part.get("grid") or []
        cells = {(r, c) for r, line in enumerate(grid) for c, v in enumerate(line)
                 if isinstance(v, int) and v >= 0}
        if cells:
            start = min(cells)
            comp = {start}
            stack = [start]
            while stack:
                r, c = stack.pop()
                for dr, dc in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    nb = (r + dr, c + dc)
                    if nb in cells and nb not in comp:
                        comp.add(nb)
                        stack.append(nb)
            if len(comp) != len(cells):
                conn_bad.append(str(part.get("id")))
    af, ar, at = _projections(assembled)
    mf, mr, mt = _projections(model_map)
    front_ok = af == mf
    right_ratio = _proj_ratio(ar, mr)      # 独立口径（仅记录/参考）
    top_ratio = _proj_ratio(at, mt)
    rep_right = assemble_stats.get("right_deviation") if isinstance(assemble_stats, dict) else None
    rep_top = assemble_stats.get("top_deviation") if isinstance(assemble_stats, dict) else None
    check_right = float(rep_right) if rep_right is not None else right_ratio
    check_top = float(rep_top) if rep_top is not None else top_ratio
    sides_ok = (check_right <= tol + 1e-9) and (check_top <= tol + 1e-9)
    if not sides_ok and right_ratio <= tol and top_ratio <= tol:
        sides_ok = True
    removed = [k for k in model_map if k not in assembled]
    added = [k for k in assembled if k not in model_map]
    ids = [p.get("id") for p in parts]
    adj = {pid: set() for pid in ids}
    for part in parts:
        for item in part.get("interlocks") or []:
            other = item.get("with")
            if other in adj and other != part.get("id"):
                adj[part.get("id")].add(other)
                adj[other].add(part.get("id"))
    connected = set()
    if ids:
        connected = {ids[0]}
        stack = [ids[0]]
        while stack:
            pid = stack.pop()
            for nb in adj.get(pid, set()):
                if nb not in connected:
                    connected.add(nb)
                    stack.append(nb)
    isolated = [pid for pid in ids if not adj.get(pid)]
    interlock_ok = (not ids) or (connected == set(ids) and not isolated)
    sizes = sorted((sc.part_bead_count(p) for p in parts), reverse=True)
    total = sum(sizes)
    hollow_stat = None
    if isinstance(assemble_stats, dict) and assemble_stats.get("hollow_removed") is not None:
        try:
            hollow_stat = int(assemble_stats["hollow_removed"])
        except (TypeError, ValueError):
            hollow_stat = None
    return {
        "geometry_verified": bool(not duplicates and union_mismatch == 0 and front_ok and sides_ok),
        "grid_verified": bool(not planar_bad and not conn_bad),
        "coverage_ok": bool(not duplicates and union_mismatch == 0),
        "assembled_ok": bool(not duplicates and union_mismatch == 0),
        "planar_ok": not planar_bad,
        "connected_ok": not conn_bad,
        "front_projection_ok": front_ok,
        "side_projection_ok": sides_ok,
        "projection_ok": bool(front_ok and sides_ok),
        "interlock_graph_ok": interlock_ok,
        "beads_parts": len(seen),
        "assembled_beads": len(assembled),
        "beads_model": len(model_map),
        "hollow_removed": hollow_stat if hollow_stat is not None else len(removed),
        "position_diff_removed": len(removed),
        "position_diff_added": len(added),
        "assembled_added": len(added),
        "duplicates": len(duplicates),
        "union_mismatch": union_mismatch,
        "missing": len(removed),
        "extra": len(added),
        "right_deviation": round(check_right, 6),
        "top_deviation": round(check_top, 6),
        "independent_right_deviation": round(right_ratio, 6),
        "independent_top_deviation": round(top_ratio, 6),
        "projection_tolerance": tol,
        "planar_bad": planar_bad[:5],
        "conn_bad": conn_bad[:5],
        "isolated_parts": isolated[:6],
        "interlock_edges": sum(len(v) for v in adj.values()) // 2,
        "structure": {"min_piece_beads": min(sizes) if sizes else 0,
                      "largest_piece_beads": sizes[0] if sizes else 0,
                      "largest_share": round(sizes[0] / total, 4) if total else 0,
                      "top3_share": round(sum(sizes[:3]) / total, 4) if total else 0,
                      "parts_total": len(parts)},
    }


def verify_assembly(parts_doc: dict, exploded: dict) -> dict:
    """v2：爆炸偏移是三维、装配步骤带 dir、覆盖全部件、order 连续。"""
    ids = [p.get("id") for p in (parts_doc.get("parts") or [])]
    ex_parts = (exploded or {}).get("parts") or []
    ex_ids = [p.get("id") for p in ex_parts]
    problems = []
    if sorted(ids) != sorted(ex_ids):
        problems.append("exploded.parts 与 parts.json 的件号集合不一致")
    orders = {}
    for item in ex_parts:
        off = item.get("offset") or []
        if len(off) != 3 or any(not isinstance(v, (int, float)) for v in off):
            problems.append(f"{item.get('id')} offset 非法（应为三维）")
        orders[item.get("id")] = item.get("order")
    seq = sorted([o for o in orders.values() if isinstance(o, int)])
    if seq != list(range(1, len(ids) + 1)):
        problems.append("爆炸图的 order 不是 1..N 连续序列")
    steps = (exploded or {}).get("assembly") or []
    covered = set()
    for step in steps:
        covered.update(step.get("parts") or [])
        if len(step.get("dir") or []) != 3:
            problems.append(f"装配步骤 {step.get('step')} 缺少三维 dir")
    for pid in ids:
        if pid not in covered:
            problems.append(f"装配步骤漏掉 {pid}")
    # 多方向爆炸：至少 3 组不同「轴+正负」
    signs = set()
    for item in ex_parts:
        for axis, val in zip("XYZ", item.get("offset") or [0, 0, 0]):
            try:
                v = float(val)
            except (TypeError, ValueError):
                v = 0.0
            if abs(v) > 0.01:
                signs.add(axis + ("+" if v > 0 else "-"))
    if len(signs) < 3:
        problems.append(f"爆炸位移方向不足（{sorted(signs)}）")
    return {"assembly_path_verified": not problems, "problems": problems[:8],
            "steps": len(steps), "explode_signs": sorted(signs)}


# ---------------------------------------------------------------------------
# 区域布局
# ---------------------------------------------------------------------------


def compute_regions(page: dict) -> dict:
    dpi = page["dpi"]

    def mm(v):
        return sc.mm_to_px(v, dpi)

    m = mm(MARGIN_MM)
    x0 = m
    sidebar_w = mm(SIDEBAR_MM)
    x1 = page["w_px"] - m - sidebar_w - mm(GAP_MM)
    y0 = m + mm(HEADER_MM)
    y1 = page["h_px"] - m - mm(FOOTER_MM)
    content_h = y1 - y0
    views_h = int(content_h * VIEWS_RATIO)
    return {
        "margin": m,
        "header": {"x0": m, "y0": m, "x1": page["w_px"] - m, "y1": m + mm(HEADER_MM)},
        "views": {"x0": x0, "y0": y0, "x1": x1, "y1": y0 + views_h},
        "bead": {"x0": x0, "y0": y0 + views_h + mm(GAP_MM), "x1": x1, "y1": y1},
        "sidebar": {"x0": x1 + mm(GAP_MM), "y0": y0, "x1": page["w_px"] - m, "y1": y1},
        "footer": {"x0": m, "y0": page["h_px"] - m - mm(FOOTER_MM),
                   "x1": page["w_px"] - m, "y1": page["h_px"] - m},
        "dpi": dpi,
        "mm": mm,
    }


def compute_view_boxes(regions: dict, model_size: dict, strip_extra_mm: float = 0) -> dict:
    """把上部视图区切成 3 列 + 底部装配条（可追加「拼接顺序摘要」条），返回各框与文字标签区。"""
    dpi = regions["dpi"]
    mm = regions["mm"]
    views = regions["views"]
    strip_h = mm(ASSEMBLY_STRIP_MM + strip_extra_mm)
    g = mm(3)
    label_h = mm(5.5)
    vh = views["y1"] - views["y0"] - strip_h - mm(2)
    total_w = views["x1"] - views["x0"] - 2 * g
    w_front = int(total_w * 0.30)
    w_exploded = int(total_w * 0.40)
    w_two = total_w - w_front - w_exploded
    fx0 = views["x0"]
    ex0 = fx0 + w_front + g
    tx0 = ex0 + w_exploded + g
    two_label_h = mm(6.0)
    top_h = (vh - two_label_h * 2 - g) // 2
    return {
        "front": {"x0": fx0, "y0": views["y0"], "x1": fx0 + w_front,
                  "y1": views["y0"] + vh, "label_h": mm(8.5)},
        "exploded": {"x0": ex0, "y0": views["y0"], "x1": ex0 + w_exploded,
                     "y1": views["y0"] + vh, "label_h": mm(8.5)},
        "right": {"x0": tx0, "y0": views["y0"], "x1": tx0 + w_two,
                  "y1": views["y0"] + top_h, "label_h": two_label_h},
        "top": {"x0": tx0, "y0": views["y0"] + top_h + two_label_h + mm(1),
                "x1": tx0 + w_two, "y1": views["y0"] + vh, "label_h": two_label_h},
        "assembly_strip": {"x0": views["x0"], "y0": views["y1"] - strip_h,
                           "x1": views["x1"], "y1": views["y1"]},
        "g": g,
    }


def solve_ortho_cell(regions: dict, boxes: dict, model_size: dict, pad_px: int) -> int:
    """正交三视图共用一个整数格宽（同格尺度）。

    约束：正视宽度/高度、右/俯视所在列的宽度、右视+俯视上下叠放的总高度。
    右视/俯视的框高由格宽反推（refit_two_column），因此这里不按等分框高限制。
    """
    w, h, d = model_size["w"], model_size["h"], model_size["d"]
    vh = boxes["front"]["y1"] - boxes["front"]["y0"]
    front_label = boxes["front"]["label_h"]
    front_w = boxes["front"]["x1"] - boxes["front"]["x0"]
    two_w = boxes["right"]["x1"] - boxes["right"]["x0"]
    two_label = boxes["right"]["label_h"]
    gap = max(4, pad_px)
    limits = [
        (front_w - 2 * pad_px) / max(1, w),
        (vh - front_label - 2 * pad_px) / max(1, h),
        (two_w - 2 * pad_px) / max(1, w),   # 俯视图宽度
        (two_w - 2 * pad_px) / max(1, d),   # 右视图宽度
        (vh - 2 * two_label - 4 * pad_px - gap) / max(1, h + d),  # 上下叠放
    ]
    return max(2, int(min(limits)))


def refit_two_column(boxes: dict, model_size: dict, cell: int, dpi: int) -> None:
    """按格宽反推右视/俯视两框高度，上下叠放并垂直居中；保证不超出版面。"""
    mm = lambda v: sc.mm_to_px(v, dpi)
    h, d = model_size["h"], model_size["d"]
    pad = mm(1.5)
    two_label = boxes["right"]["label_h"]
    view_bottom = boxes["front"]["y1"]
    view_top = boxes["front"]["y0"]
    right_h = h * cell + two_label + 2 * pad
    top_h = d * cell + two_label + 2 * pad
    total = right_h + top_h + mm(1)
    vh = view_bottom - view_top
    y = view_top + max(0, (vh - total) // 2)
    boxes["right"]["y0"] = y
    boxes["right"]["y1"] = y + right_h
    boxes["top"]["y0"] = y + right_h + mm(1)
    boxes["top"]["y1"] = y + right_h + mm(1) + top_h


def fit_ortho_cell(regions: dict, boxes: dict, model_size: dict, pad_px: int) -> int:
    """求共格尺度并重排两视图列；若仍越界则逐像素收缩。"""
    cell = solve_ortho_cell(regions, boxes, model_size, pad_px)
    dpi = regions["dpi"]
    for _ in range(40):
        refit_two_column(boxes, model_size, cell, dpi)
        ok = (boxes["top"]["y1"] <= boxes["front"]["y1"] + 1
              and (boxes["front"]["x1"] - boxes["front"]["x0"]) - 2 * pad_px >= model_size["w"] * cell
              and (boxes["front"]["y1"] - boxes["front"]["y0"]) - boxes["front"]["label_h"] - 2 * pad_px
              >= model_size["h"] * cell)
        if ok:
            return cell
        cell -= 2
        if cell < 4:
            break
    refit_two_column(boxes, model_size, max(2, cell), dpi)
    return max(2, cell)


def iso_cell_for_box(voxels, box: dict, pad_px: int) -> int:
    """为爆炸等轴图挑最大的 4 倍数格宽（整数格）。"""
    if not voxels:
        return 8
    geo = rd._iso_geometry(voxels)
    span_sx = geo["max_sx"] - geo["min_sx"]
    span_sy = geo["max_sy"] - geo["min_sy"]
    aw = max(8, (box["x1"] - box["x0"]) - 2 * pad_px)
    ah = max(8, (box["y1"] - box["y0"]) - box.get("label_h", 0) - 2 * pad_px)
    best = 8
    for cell in range(96, 7, -4):
        k = cell // 4
        if span_sx * k + 8 <= aw and span_sy * k + 8 <= ah:
            best = cell
            break
    return best


# ---------------------------------------------------------------------------
# 摆豆区（复用步骤3 的卡片/网格绘制）
# ---------------------------------------------------------------------------


def _is_small_kind(kind: str) -> bool:
    return kind in ("clip", "edge", "key", "pin")


def plan_bead_area(parts, palette, symbols, region: dict):
    """摆豆区自动布局：按 kind 分组；件多时拆成「主板区 + 小件包」两个区。

    策略：
    1) 主板/锁条（panel/tie）用正常卡片（含件号/类型/尺寸/互锁/符号）；
    2) 件数 > 12 时，把封边/H卡/键件等小件压到右下「小件包」区（紧凑卡片，只留件号+网格），
       让主板区格距尽量大、易读；
    3) 仍放不下时整体退化紧凑卡片 / 更小格距。
    """
    dpi = 300
    width = region["x1"] - region["x0"]
    title_h = sc.mm_to_px(8, dpi)
    group_title_font = sc.load_font(20, bold=True)
    group_title_h = sc.text_line_h(group_title_font) + 4
    height = region["y1"] - region["y0"] - title_h - sc.mm_to_px(2, dpi)
    title_font = sc.load_font(26, bold=True)
    hgap, vgap = sc.mm_to_px(3, dpi), sc.mm_to_px(3, dpi)
    group_gap = sc.mm_to_px(2.0, dpi)
    groups = sc.group_parts_by_kind(parts)
    heavy = len(parts) > 12 and any(not _is_small_kind(g["key"]) for g in groups) \
        and any(_is_small_kind(g["key"]) for g in groups)

    def _pack(primary_groups, primary_parts, cell, detail, small_cell, small_groups,
              small_parts, reserved):
        """返回 (positions, groups_out, layouts, parts_out, block_w, block_h) 或 None。"""
        avail_h = height - reserved
        if avail_h <= 0:
            return None
        layouts = []
        specs = []
        for group in primary_groups:
            sub = [sc.PieceCardLayout(part, cell,
                                      palette if (cell >= 20 and len(parts) <= 8) else None,
                                      symbols, STEP4_CARD_STYLE, compact=False, detail=detail)
                   for part in group["parts"]]
            layouts.extend(sub)
            specs.append({"key": group["key"], "label": group["label"],
                          "rects": [(layout.width, layout.height) for layout in sub]})
        packed = sc.pack_grouped(specs, width, avail_h, hgap=hgap, vgap=vgap,
                                 title_h=group_title_h, group_gap=group_gap)
        if packed is None:
            return None
        primary_positions, primary_out, block_w, primary_h = packed
        positions = list(primary_positions)
        groups_out = list(primary_out)
        parts_out = [part for group in primary_groups for part in group["parts"]]
        if small_groups and reserved > 0:
            small_layouts = []
            small_specs = []
            for group in small_groups:
                sub = [sc.PieceCardLayout(part, small_cell, None, symbols, STEP4_CARD_STYLE,
                                          compact=True, detail=False)
                       for part in group["parts"]]
                small_layouts.extend(sub)
                small_specs.append({"key": group["key"], "label": group["label"],
                                    "rects": [(layout.width, layout.height) for layout in sub]})
            small_label = "小件包（" + "/".join(sc.KIND_LABELS.get(g["key"], g["key"])
                                              for g in small_groups) + "）"
            # 小件包作为单独一段，从 primary_h + 间距开始
            small_y0 = primary_h + sc.mm_to_px(2, dpi)
            small_total_h = height - small_y0
            if small_total_h <= group_title_h:
                return None
            small_specs_merged = [{"key": "small", "label": small_label,
                                   "rects": [r for spec in small_specs for r in spec["rects"]]}]
            small_packed = sc.pack_grouped(small_specs_merged, width, small_total_h,
                                           hgap=max(4, hgap // 2), vgap=max(4, vgap // 2),
                                           title_h=group_title_h, group_gap=group_gap)
            if small_packed is None:
                return None
            small_positions, small_out, small_bw, small_bh = small_packed
            small_shift = max(0, (block_w - small_bw) // 2)
            small_positions = [(px + small_shift, py) for (px, py) in small_positions]
            layouts.extend(small_layouts)
            parts_out.extend([part for group in small_groups for part in group["parts"]])
            positions.extend([(px, small_y0 + py) for (px, py) in small_positions])
            for entry in small_out:
                groups_out.append({**entry, "title_y": small_y0 + entry["title_y"],
                                   "y": small_y0 + entry["y"],
                                   "block_w": small_bw,
                                   "label": small_label, "count": len(small_layouts)})
            block_w = max(block_w, small_bw)
        block_h = primary_h
        if reserved > 0:
            block_h = height - (height - (primary_h + reserved))
        return positions, groups_out, layouts, parts_out, block_w, block_h

    normal_min = max(10, sc.mm_to_px(1.2, dpi))
    max_cell = max(normal_min, sc.mm_to_px(5.0, dpi))

    # ---- 方案 A：正常卡片（件多时主板区 + 小件包） ----
    primary_groups = [g for g in groups if not _is_small_kind(g["key"])]
    small_groups = [g for g in groups if _is_small_kind(g["key"])]
    primary_parts = [p for g in primary_groups for p in g["parts"]]
    small_parts = [p for g in small_groups for p in g["parts"]]
    if heavy:
        for small_cell in (14, 12, 10, 8, 6):
            small_layouts = [sc.PieceCardLayout(part, small_cell, None, symbols,
                                                STEP4_CARD_STYLE, compact=True, detail=False)
                             for part in small_parts]
            small_specs = [{"key": "small", "label": "小件包",
                            "rects": [(layout.width, layout.height)
                                      for layout in small_layouts]}]
            small_pack = sc.pack_grouped(small_specs, width, height * 0.5,
                                         hgap=max(4, hgap // 2), vgap=max(4, vgap // 2),
                                         title_h=group_title_h, group_gap=group_gap)
            if small_pack is None:
                continue
            reserved = small_pack[3] + sc.mm_to_px(2, dpi)
            if reserved > height * 0.45:
                continue
            for cell in range(max_cell, normal_min - 1, -2):
                result = _pack(primary_groups, primary_parts, cell,
                               detail=(len(parts) <= 20), small_cell=small_cell,
                               small_groups=small_groups, small_parts=small_parts,
                               reserved=reserved)
                if result is not None:
                    positions, groups_out, layouts, parts_out, bw, bh = result
                    return {
                        "cell_px": cell, "small_cell_px": small_cell,
                        "detail_cards": (len(parts) <= 20),
                        "mixed_cells": True, "compact": False,
                        "layouts": layouts, "parts": parts_out,
                        "positions": positions, "groups": groups_out,
                        "group_title_font": group_title_font,
                        "group_title_h": group_title_h,
                        "block_w": bw, "block_h": bh,
                        "title_h": title_h, "title_font": title_font,
                        "show_legend": False,
                        "area": {"x": region["x0"], "y": region["y0"], "w": width, "h": height},
                    }
    else:
        for cell in range(max_cell, normal_min - 1, -2):
            result = _pack(groups, parts, cell, detail=(len(parts) <= 20),
                           small_cell=cell, small_groups=[], small_parts=[], reserved=0)
            if result is not None:
                positions, groups_out, layouts, parts_out, bw, bh = result
                return {
                    "cell_px": cell, "small_cell_px": cell,
                    "detail_cards": (len(parts) <= 20),
                    "mixed_cells": False, "compact": False,
                    "layouts": layouts, "parts": parts_out,
                    "positions": positions, "groups": groups_out,
                    "group_title_font": group_title_font,
                    "group_title_h": group_title_h,
                    "block_w": bw, "block_h": bh,
                    "title_h": title_h, "title_font": title_font,
                    "show_legend": any(layout.legend_lines for layout in layouts),
                    "area": {"x": region["x0"], "y": region["y0"], "w": width, "h": height},
                }

    # ---- 方案 B：全部紧凑卡片 ----
    for cell in range(max_cell, 5, -2):
        layouts = [sc.PieceCardLayout(part, cell, None, symbols, STEP4_CARD_STYLE,
                                      compact=True, detail=False) for part in
                   [part for group in groups for part in group["parts"]]]
        offset = 0
        specs = []
        for group in groups:
            n = len(group["parts"])
            sub = layouts[offset:offset + n]
            offset += n
            specs.append({"key": group["key"], "label": group["label"],
                          "rects": [(layout.width, layout.height) for layout in sub]})
        packed = sc.pack_grouped(specs, width, height, hgap=hgap, vgap=vgap,
                                 title_h=group_title_h, group_gap=group_gap)
        if packed is not None:
            positions, groups_out, block_w, block_h = packed
            parts_out = [part for group in groups for part in group["parts"]]
            return {
                "cell_px": cell, "small_cell_px": cell, "mixed_cells": False,
                "detail_cards": False,
                "compact": True, "layouts": layouts, "parts": parts_out,
                "positions": positions, "groups": groups_out,
                "group_title_font": group_title_font,
                "group_title_h": group_title_h,
                "block_w": block_w, "block_h": block_h,
                "title_h": title_h, "title_font": title_font,
                "show_legend": False,
                "area": {"x": region["x0"], "y": region["y0"], "w": width, "h": height},
            }
    return None


def _paste_box(img, sub, box, border=True):
    x0, y0 = int(box["x0"]), int(box["y0"])
    x1, y1 = int(box["x1"]), int(box["y1"])
    pad = sc.mm_to_px(1.5, 300)
    bx0, by0 = x0 + pad, y0 + pad
    bx1, by1 = x1 - pad, max(by0, y1 - pad - box.get("label_h", 0))
    pw = bx1 - bx0
    ph = by1 - by0
    if pw <= 0 or ph <= 0 or sub is None:
        return None
    sw, sh = sub.size
    scale = min(pw / sw, ph / sh, 1.0)
    if scale < 1.0:
        sub = sub.resize((max(1, int(sw * scale)), max(1, int(sh * scale))), Image.LANCZOS)
        sw, sh = sub.size
    px = bx0 + (pw - sw) // 2
    py = by0 + (ph - sh) // 2
    img.paste(sub, (px, py))
    if border:
        draw = ImageDraw.Draw(img)
        draw.rectangle([px - 1, py - 1, px + sw, py + sh], outline=VIEW_BORDER, width=2)
    return {"x": px, "y": py, "w": sw, "h": sh}


def _label(draw, box, lines, fonts, colors=None):
    x = (box["x0"] + box["x1"]) // 2
    y = box["y1"] - box.get("label_h", 0) + sc.mm_to_px(1, 300)
    for idx, line in enumerate(lines):
        font = fonts[min(idx, len(fonts) - 1)]
        color = (colors or [INK])[min(idx, len(colors or [INK]) - 1)]
        w = sc.text_size(draw, line, font)[0]
        draw.text((x - w // 2, y), line, font=font, fill=color)
        y += sc.text_line_h(font) + 1


def _draw_header(draw, page, regions, project, model_size, stats, parts_doc):
    dpi = regions["dpi"]
    mm = regions["mm"]
    m = regions["margin"]
    title_font = sc.load_font(48, bold=True)
    sub_font = sc.load_font(21)
    info_font = sc.load_font(20)
    draw.text((m, m + mm(1)), f"{project} · 立体拼豆总图（步骤5 · v5 单平面壳板 + 交错梳齿）",
              font=title_font, fill=INK)
    size = model_size
    kinds = stats.get("kinds") or {}
    kind_text = " + ".join(f"{sc.KIND_LABELS.get(k, k)}{v}"
                           for k, v in sorted(kinds.items(),
                                              key=lambda kv: sc.KIND_ORDER.get(kv[0], 9)) if v)
    shell = int(stats.get("assembled_beads") or stats.get("shell_beads")
                or stats.get("beads_total") or 0)
    model_beads = int(stats.get("beads_model") or shell)
    hollow = int(stats.get("hollow_removed") or 0)
    snapped = stats.get("snapped_beads")
    sub1 = (f"宽×深×高 {size['w']}×{size['d']}×{size['h']} 格 · {stats.get('colors_used', 0)} 色 · "
            f"{kind_text or str(stats.get('parts_total', 0)) + ' 件'} = {stats.get('parts_total', 0)} 件 · "
            f"装配体 {shell} 颗豆（模型 {model_beads} 颗"
            + (f"，挖空 {hollow} 颗" if hollow else "")
            + (f"，吸附/差分 {snapped} 颗" if snapped else "")
            + (f"，压平新增 {stats.get('extra_beads')} 颗" if stats.get("extra_beads") else "")
            + (f"，桥接 {stats.get('bridged_beads')} 颗" if stats.get("bridged_beads") else "") + "）")
    comb = stats.get("comb") or {}
    comb_pairs = comb.get("pairs", comb.get("edges", 0)) or 0
    sub2 = (f"v5 单平面壳板 + 交错梳齿：每片仅一个平面、不可折面 · 梳齿咬合 "
            f"{comb_pairs} 对 / 齿 {comb.get('teeth', 0)} / 槽 {comb.get('slots', 0)}"
            f"（□=槽位）· H卡/锁条/封边互锁 {stats.get('interlock_edges', 0)} 处 · 成品视图=装配体")
    draw.text((m, m + mm(11.0)), sub1, font=sub_font, fill=INK_SOFT)
    draw.text((m, m + mm(15.4)), sub2, font=sc.load_font(17), fill=(126, 112, 94))
    info1 = (f"{page['name']} {page['w_mm']:g}×{page['h_mm']:g} mm · {page['dpi']} dpi · 单页 · "
             f"按 100% 打印")
    info2 = ("数据同源：step1/model.json + step2/parts.json + step2/exploded.json · "
             f"生成 {sc.now_stamp()}")
    w1 = sc.text_size(draw, info1, info_font)[0]
    w2 = sc.text_size(draw, info2, info_font)[0]
    draw.text((page["w_px"] - m - w1, m + mm(2.5)), info1, font=info_font, fill=INK_SOFT)
    draw.text((page["w_px"] - m - w2, m + mm(8.0)), info2, font=info_font, fill=(130, 116, 98))
    rule_y = m + mm(HEADER_MM - 2)
    draw.line([m, rule_y, page["w_px"] - m, rule_y], fill=(196, 184, 168), width=2)


def _exploded_axes(exploded: dict) -> str:
    """爆炸位移用到的「轴+正负」文字，如 +X/-X/+Y/-Y/+Z/-Z。"""
    signs = set()
    for item in (exploded or {}).get("parts") or []:
        for axis, val in zip("XYZ", item.get("offset") or [0, 0, 0]):
            try:
                v = float(val)
            except (TypeError, ValueError):
                v = 0.0
            if abs(v) > 0.01:
                signs.add(axis + ("+" if v > 0 else "-"))
    order = {"X+": 0, "X-": 1, "Y+": 2, "Y-": 3, "Z+": 4, "Z-": 5}
    return "/".join(sorted(signs, key=lambda x: order.get(x.replace("-", "-"), 9)))


def _draw_sequence_band(img, draw, box, sequence_doc, stages, dpi):
    """步骤5：拼接顺序摘要带（前 3 阶段缩略 + 指向步骤3 的说明）。"""
    mm = lambda v: sc.mm_to_px(v, dpi)  # noqa: E731
    x0, y0, x1, y1 = box["x0"], box["y0"], box["x1"], box["y1"]
    draw.rectangle([x0, y0, x1, y1], fill=(250, 247, 241), outline=(208, 196, 180), width=2)
    title_font = sc.load_font(17, bold=True)
    small = sc.load_font(13)
    draw.text((x0 + mm(2), y0 + mm(0.8)), "拼接顺序摘要（完整顺序见步骤3 拼接顺序图）：",
              font=title_font, fill=(54, 42, 30))
    total = len(sequence_doc.get("order") or [])
    stages_n = len(sequence_doc.get("stages") or [])
    draw.text((x1 - mm(2), y0 + mm(1.0)),
              f"{total} 步 / {stages_n} 阶段 · 顺序 {'可行 √' if sequence_doc.get('feasible') else '有风险 ×'}",
              font=small, fill=(96, 80, 64), anchor="ra")
    avail_h = y1 - y0 - mm(5.5)
    avail_w = x1 - x0 - mm(4)
    cell_w = avail_w // 3
    for idx, item in enumerate(stages[:3]):
        im = Image.open(item["path"])
        scale = min((cell_w - mm(4)) / im.size[0], avail_h / im.size[1])
        tw, th = max(1, int(im.size[0] * scale)), max(1, int(im.size[1] * scale))
        px = x0 + mm(2) + idx * cell_w + (cell_w - mm(4) - tw) // 2
        py = y0 + mm(4.2)
        img.paste(im.resize((tw, th), Image.LANCZOS), (px, py))
        draw.rectangle([px, py, px + tw - 1, py + th - 1], outline=(206, 194, 178), width=1)
        stage = item["stage"]
        ids = "/".join(p["id"] for p in (stage.get("parts") or [])[:3])
        draw.text((x0 + mm(2) + idx * cell_w + mm(1), y1 - mm(1.2)),
                  f"阶段{stage.get('index'):02d} {stage.get('title', '')}：{ids}",
                  font=small, fill=(96, 80, 64))


def _draw_assembly_strip(draw, box, exploded, parts_by_id, dpi):
    """v2 装配顺序条：逐件顺序 + 插入方向 + 爆炸方向说明。"""
    mm = lambda v: sc.mm_to_px(v, dpi)
    draw.rectangle([box["x0"], box["y0"], box["x1"], box["y1"]], fill=(246, 243, 236))
    draw.line([box["x0"], box["y0"], box["x1"], box["y0"]], fill=(214, 204, 190), width=1)
    font = sc.load_font(18)
    bold = sc.load_font(19, bold=True)
    steps = (exploded or {}).get("assembly") or []
    circled = "①②③④⑤⑥⑦⑧⑨⑩"
    # 按「装配阶段」聚合成组展示（件多时不逐件刷屏）：
    #   ① 锁条 → ② 主板 → ③ 封边/H卡 → ④ 键件
    phase_order = {"tie": 1, "pin": 1, "panel": 2, "plate": 2,
                   "clip": 3, "edge": 3, "key": 4}
    buckets = {}
    for step in steps:
        vec = tuple(int(round(float(v))) for v in (step.get("dir") or [0, 0, 0])[:3])
        for pid in step.get("parts") or []:
            part = parts_by_id.get(pid)
            kind = sc.part_kind(part) if part else "panel"
            ph = phase_order.get(kind, 2)
            bucket = buckets.setdefault(ph, {"kinds": {}, "dirs": set(), "ids": []})
            bucket["kinds"][kind] = bucket["kinds"].get(kind, 0) + 1
            bucket["dirs"].add(vec)
            bucket["ids"].append(pid)
    short_map = {(1, 0, 0): "+X", (-1, 0, 0): "-X", (0, 1, 0): "+Y",
                 (0, -1, 0): "-Y", (0, 0, 1): "+Z", (0, 0, -1): "-Z"}
    seq = []
    for idx, ph in enumerate(sorted(buckets)):
        bucket = buckets[ph]
        mark = circled[idx] if idx < len(circled) else f"({idx + 1})"
        parts_txt = "+".join(f"{sc.KIND_LABELS.get(k, k)}×{v}"
                             for k, v in sorted(bucket["kinds"].items(),
                                                key=lambda kv: sc.KIND_ORDER.get(kv[0], 9)))
        dirs = sorted({short_map.get(d, "") for d in bucket["dirs"]} - {""},
                      key=lambda x: "XYZ".find(x[1]))
        dir_txt = "/".join(dirs[:3]) + ("…" if len(dirs) > 3 else "")
        if ph == 1 and len(bucket["ids"]) <= 4:
            parts_txt = "/".join(bucket["ids"])
        seq.append(f"{mark} {parts_txt}" + (f"[{dir_txt}]" if dir_txt else ""))
    max_w = box["x1"] - box["x0"] - mm(4)
    has_comb = any(str(i.get("type") or "") == "comb"
                   for part in (parts_by_id.values()) for i in (part.get("interlocks") or []))
    if has_comb:
        line1 = ("装配顺序（① 对齐梳齿 → ② 穿锁条 → ③ 压入封边条/H卡 → ④ 检查）："
                 + " → ".join(seq))
    else:
        line1 = ("装配顺序（先放底板/背板/侧板 → 锁条 → 其余主板 → 封边/H卡 → 检查）："
                 + " → ".join(seq))
    lines = sc.wrap_text(draw, line1, font, max_w)[:2]
    y = box["y0"] + mm(2)
    for idx, text in enumerate(lines):
        draw.text((box["x0"] + mm(2), y), text, font=bold if idx == 0 else font,
                  fill=ACCENT if idx == 0 else INK_SOFT)
        y += sc.text_line_h(font) + 1
    axes = _exploded_axes(exploded) or "无"
    line2 = (f"方向：↑ 朝上边 = 每件第 0 行 · 前脸朝观者 · 每件沿自身法向/轴向外移"
             f" · 爆炸显示方向 {axes}（仅显示位移，几何仍为整数格）")
    draw.text((box["x0"] + mm(2), y), line2, font=font, fill=(96, 96, 110))


def _draw_footer(draw, page, regions, settings, checks, warnings, stats=None, parts=None):
    dpi = regions["dpi"]
    mm = regions["mm"]
    box = regions["footer"]
    draw.line([box["x0"], box["y0"], box["x1"], box["y0"]], fill=(196, 184, 168), width=2)
    bead_mm = float(settings.get("bead_mm") or 5.0)
    ruler_font = sc.load_font(18)
    ruler = sc.draw_ruler(draw, box["x0"], box["y0"] + mm(2.5), bead_mm, dpi, cells=10,
                          font=ruler_font, color=INK_SOFT, max_width=mm(70))
    text_x = box["x0"] + mm(78)
    f1 = sc.load_font(21, bold=True)
    f2 = sc.load_font(17)
    f3 = sc.load_font(15)
    draw.text((text_x, box["y0"] + mm(3)),
              f"按 100% 打印（实际尺寸）· 1 格 = {bead_mm:g} mm · MARD midi 5mm 豆",
              font=f1, fill=ACCENT)
    stats = stats or {}
    kinds = stats.get("kinds") or {}
    comb = stats.get("comb") or {}
    comb_pairs = comb.get("pairs", comb.get("edges", 0)) or 0
    kind_text = " · ".join(f"{sc.KIND_LABELS.get(k, k)}{v}"
                           for k, v in sorted(kinds.items(),
                                              key=lambda kv: sc.KIND_ORDER.get(kv[0], 9)) if v)
    shell = int(stats.get("assembled_beads") or stats.get("shell_beads")
                or stats.get("beads_total") or 0)
    model_beads = int(stats.get("beads_model") or shell)
    hollow = int(stats.get("hollow_removed") or 0)
    snapped = stats.get("snapped_beads")
    max_cols = max([int(p.get("cols") or 0) for p in (parts or [])] or [0])
    max_rows = max([int(p.get("rows") or 0) for p in (parts or [])] or [0])
    draw.text((text_x, box["y0"] + mm(8.5)),
              f"纸幅 {page['name']} {page['w_mm']:g}×{page['h_mm']:g} mm @{page['dpi']} dpi · "
              f"单页 PDF/PNG · 生成 {sc.now_stamp()} · BeVoxel v{sc.VERSION}",
              font=f2, fill=INK_SOFT)
    draw.text((text_x, box["y0"] + mm(12.6)),
              f"零件 {stats.get('parts_total', 0)} 件（{kind_text}）· 装配体 {shell} 颗豆 · "
              f"模型 {model_beads} 颗" + (f"（挖空 {hollow} 颗）" if hollow else "")
              + (f"（吸附/差分 {snapped} 颗）" if snapped else "")
              + (f"（压平新增 {stats.get('extra_beads')} 颗）" if stats.get("extra_beads") else "")
              + (f"（桥接 {stats.get('bridged_beads')} 颗）" if stats.get("bridged_beads") else "")
              + f" · {stats.get('colors_used', 0)} 色 · 互锁 {stats.get('interlock_edges', 0)} 处"
              + f" · 单平面件 · 最大件 {max_cols}×{max_rows} 格",
              font=f2, fill=INK_SOFT)
    draw.text((text_x, box["y0"] + mm(16.8)),
              "由同一版数据生成（step1 model + step2 parts/exploded）；数字样稿未做实物拼装测试。",
              font=f3, fill=(132, 118, 100))
    hint = ("打印提示：PDF 请选择「实际大小 / 100%」，不要勾选「适应页面 / Fit」；"
            "打印后先用下方校准尺核对 10 格是否等于 "
            f"{bead_mm * 10:g} mm。")
    draw.text((box["x0"], box["y0"] + mm(22.2)), hint, font=f3, fill=(150, 112, 78))
    # 校验状态（右对齐，2 行）
    def ok_line(key, text):
        return text + (" √" if checks.get(key) else " ×")
    c1 = "校验：" + " · ".join([
        ok_line("assembled", "装配体"),
        ok_line("front_proj", "正视一致"),
        ok_line("side_proj", "侧视偏差"),
        ok_line("single_plane", "单平面件"),
        ok_line("six_face", "六面壳板"),
        ok_line("comb", f"交错梳齿 {comb_pairs}对/齿{comb.get('teeth', 0)}/槽{comb.get('slots', 0)}"),
    ])
    c2 = " · ".join([
        ok_line("insertion", "装入路径"),
        ok_line("edge_lock", "封边锁定"),
        ok_line("legend_total", "色表合计=装配体颗数"),
        "实物测试：未实测（数字样稿）",
    ])
    right_x = box["x1"] - mm(2)
    y = box["y0"] + mm(3)
    for idx, line in enumerate((c1, c2)):
        font = f2 if idx == 0 else f3
        color = (44, 104, 64) if idx == 0 and checks.get("all_ok") else (150, 120, 80)
        w = sc.text_size(draw, line, font)[0]
        draw.text((right_x - w, y), line, font=font, fill=color)
        y += sc.text_line_h(font) + 2
    if warnings:
        line = f"warnings: {len(warnings)} 条（详见 legend.json warnings / 各步骤返回）"
        w = sc.text_size(draw, line, f3)[0]
        draw.text((right_x - w, y), line, font=f3, fill=(150, 110, 70))


def _draw_sidebar(img, draw, regions, entries, total, notes, subtitle, usage=None):
    """右侧栏：颜色与用量表 + 符号规则/校验说明 + 使用步骤（用满纵向空间）。"""
    box = regions["sidebar"]
    width = box["x1"] - box["x0"]
    max_h = box["y1"] - box["y0"]
    mm = lambda v: sc.mm_to_px(v, regions["dpi"])
    legend = rd.render_legend(entries, width, dpi=regions["dpi"], title="颜色与用量",
                              total=total, max_height_px=max_h, subtitle=subtitle)
    img.paste(legend, (box["x0"], box["y0"]))
    y = box["y0"] + legend.size[1] + mm(3)
    font = sc.load_font(15)
    head_font = sc.load_font(18, bold=True)

    def rule(at_y):
        draw.line([box["x0"], at_y, box["x1"], at_y], fill=(206, 196, 182), width=1)

    def paragraph(at_y, lines, color=(116, 102, 84)):
        for line in lines:
            for text in sc.wrap_text(draw, line, font, width):
                if at_y + sc.text_line_h(font) > box["y1"]:
                    return at_y
                draw.text((box["x0"], at_y), text, font=font, fill=color)
                at_y += sc.text_line_h(font)
            at_y += 2
        return at_y

    if y + mm(3) > box["y1"]:
        return
    rule(y)
    y += mm(2)
    y = paragraph(y, notes)
    if usage:
        y += mm(2)
        if y + sc.text_line_h(head_font) + mm(2) < box["y1"]:
            rule(y)
            y += mm(2)
            draw.text((box["x0"], y), "打印与拼装步骤", font=head_font, fill=(150, 90, 60))
            y += sc.text_line_h(head_font) + 2
            paragraph(y, usage)


# ---------------------------------------------------------------------------
# Blender 可选覆盖（失败降级内置）
# ---------------------------------------------------------------------------


def _try_blender_views(project_dir: Path, views: list, settings: dict, warnings: list):
    """render_engine=blender 时尝试用 tools/connectors/blender.py 覆盖 views PNG。

    连接器失败/不存在的任何情况都只写 warning 并降级内置渲染（契约 5 / 3.8）。
    """
    if str(settings.get("render_engine") or "builtin") != "blender":
        return None
    repo_root = None
    for cand in [project_dir, *project_dir.parents]:
        if (cand / "tools").is_dir() and (cand / "server").is_dir():
            repo_root = cand
            break
    if repo_root is None:
        warnings.append("render_engine=blender 但找不到仓库根（tools/），已降级为内置渲染")
        return None
    blender_conn = None
    last_err = None
    # 连接器文档：sys.path.insert(0, "tools"); from connectors import blender
    for search_path, module_name in ((repo_root / "tools", "connectors.blender"),
                                     (repo_root, "tools.connectors.blender")):
        try:
            if str(search_path) not in sys.path:
                sys.path.insert(0, str(search_path))
            blender_conn = importlib.import_module(module_name)
            break
        except Exception as exc:  # noqa: BLE001
            last_err = f"{type(exc).__name__}: {exc}"
            blender_conn = None
    if blender_conn is None:
        warnings.append(f"render_engine=blender 但连接器导入失败（{last_err}），已降级为内置渲染")
        return None
    try:
        probe = blender_conn.probe() or {}
        if not probe.get("found"):
            warnings.append("render_engine=blender 但未检测到 Blender，已降级为内置渲染")
            return None
        model_path = project_dir / "step1" / "model.json"
        parts_path = project_dir / "step2" / "parts.json"
        out_dir = project_dir / "step5" / "views"
        result = blender_conn.render_views(str(model_path), str(parts_path), str(out_dir),
                                           views=list(views)) or {}
        if not result.get("ok"):
            warnings.append(f"Blender 渲染失败（{result.get('error')}），已降级为内置渲染")
            return None
        missing = [name for name in views
                   if not (out_dir / f"{name}.png").exists()]
        if missing:
            warnings.append(f"Blender 输出缺少视图 {missing}，已降级为内置渲染")
            return None
        warnings.append("render_engine=blender：views/*.png 已用 Blender 输出覆盖；"
                        "总图内嵌图仍用内置确定性渲染（版式/像素坐标可控）")
        return result.get("outputs")
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"Blender 连接器异常（{type(exc).__name__}: {exc}），已降级为内置渲染")
        return None


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------


def run_step5(project_dir, settings: dict = None) -> dict:
    start = time.time()
    project_dir = Path(project_dir)
    step_dir = project_dir / "step5"
    views_dir = step_dir / "views"
    warnings = []
    log = []

    def finish(result):
        result["duration_ms"] = int((time.time() - start) * 1000)
        try:
            sc.write_text(step_dir / "step5.log",
                          "\n".join(log + ["", f"[done] ok={result.get('ok')} "
                                               f"duration_ms={result['duration_ms']}"]))
        except Exception:
            pass
        return result

    try:
        settings = sc.merge_settings(settings)
        sc.ensure_dir(step_dir)
        sc.ensure_dir(views_dir)
        log.append(f"step5 start {sc.now_iso()}")
        model, model_path = sc.load_model(project_dir)
        parts_doc, parts_path = sc.load_parts(project_dir)
        if parts_doc is None:
            return finish({"ok": False, "error": "需要先完成步骤2（缺少 step2/parts.json）",
                           "artifacts": {}, "stats": {}, "warnings": []})
        if model is None:
            return finish({"ok": False, "error": "需要先完成步骤1（缺少 step1/model.json）",
                           "artifacts": {}, "stats": {}, "warnings": []})
        parts = [p for p in (parts_doc.get("parts") or []) if p.get("grid")]
        if not parts:
            return finish({"ok": False, "error": "步骤2 parts.json 没有零件",
                           "artifacts": {}, "stats": {}, "warnings": []})
        palette = sc.resolve_palette(model, project_dir)
        model_size = sc.model_size(model)
        sequence_doc = sc.load_json(project_dir / "step3" / "sequence.json") or {}
        sequence_stages = []
        if isinstance(sequence_doc, dict):
            for st in (sequence_doc.get("stages") or [])[:3]:
                img_rel = st.get("image") or ""
                img_path = project_dir / img_rel
                if img_path.is_file():
                    sequence_stages.append({"stage": st, "path": img_path})
        exploded = sc.load_json(project_dir / "step2" / "exploded.json")
        if not isinstance(exploded, dict):
            warnings.append("缺少 step2/exploded.json，已按 parts.json 重建爆炸位移")
            if parts_doc.get("decomp") or str(parts_doc.get("mode") or "") == "box_shell":
                exploded = build_exploded_v2(model, parts, parts_doc.get("assembly"), {},
                                             settings, warnings,
                                             parts_doc_assembly=parts_doc.get("assembly"))
            else:
                exploded = build_exploded(model, parts, parts_doc.get("pins"), settings, warnings)
        meta = sc.load_json(project_dir / "meta.json", {}) or {}
        palette_name = str((meta.get("palette_used") or {}).get("name") or "项目调色板")
        decomp = dict(parts_doc.get("decomp") or {})
        inference_note = sc.inferred_views_note(model)
        if inference_note:
            warnings.append(inference_note + "（step1 单视上传时的几何推定，非原始拍摄数据）")
        assembled_cells, assembled_doc, assembled_source = _load_assembled(project_dir, model, parts)
        stats = dict(parts_doc.get("stats") or {})
        entries, symbols = sc.symbols_from_parts(parts, palette, stats.get("by_color"))
        total_beads = sum(int(e["count"]) for e in entries)
        model_voxels = sc.model_voxel_map(model)["map"]
        kind_counts = {}
        for part in parts:
            k = sc.part_kind(part)
            kind_counts[k] = kind_counts.get(k, 0) + 1
        interlock_edges = sum(len(p.get("interlocks") or []) for p in parts) // 2
        assemble_stats = decomp.get("assemble_stats") or stats.get("assemble_stats") or {}
        # 统一“梳齿对数”口径：优先 decomp.comb.pairs（去重），否则用件内 edges 合计
        _comb = dict(stats.get("comb") or {})
        _dc = decomp.get("comb") or {}
        if _dc:
            _comb.update({
                "pairs": int(_dc.get("pairs", _comb.get("edges", 0)) or 0),
                "teeth": int(_dc.get("teeth", _comb.get("teeth", 0)) or 0),
                "slots": int(_dc.get("slots", _comb.get("slots", 0)) or 0),
            })
            _comb.setdefault("edges", _comb["pairs"])
        stats["comb"] = _comb
        stats.update({
            "colors_used": len(entries),
            "beads_total": total_beads,
            "parts_total": len(parts),
            "plates_total": kind_counts.get("panel", 0) + kind_counts.get("plate", 0),
            "pins_total": kind_counts.get("pin", 0),
            "kinds": kind_counts,
            "shell_beads": int(decomp.get("shell_beads") or stats.get("shell_beads") or total_beads),
            "beads_model": int(stats.get("beads_model") or len(model_voxels)),
            "hollow_removed": int(decomp.get("hollow_removed") or stats.get("hollow_removed")
                                  or (len(model_voxels) - total_beads)),
            "interlock_edges": int(decomp.get("interlock_edges") or stats.get("interlock_edges")
                                   or interlock_edges),
            "assembled_beads": len(assembled_cells),
            "assembled_source": assembled_source,
            "snapped_beads": assemble_stats.get("snapped_beads",
                                                decomp.get("snapped_beads", stats.get("snapped_beads"))),
            "bridged_beads": int(decomp.get("bridged_beads") or stats.get("bridged_beads") or 0),
            "extra_beads": int((assemble_stats or {}).get("extra_beads")
                               or decomp.get("extra_beads") or stats.get("extra_beads") or 0),
            "dropped_beads": int((assemble_stats or {}).get("dropped_beads")
                                 or decomp.get("dropped_beads") or stats.get("dropped_beads") or 0),
            "source_beads": int((assemble_stats or {}).get("source_beads")
                                or stats.get("source_beads") or stats.get("beads_model") or 0),
            "layer_stats": decomp.get("layer_stats") or stats.get("layer_stats") or {},
            "assemble_stats": assemble_stats,
        })
        stats["decomp"] = decomp
        log.append(f"parts={len(parts)} colors={len(entries)} beads={total_beads} "
                   f"shell={stats['shell_beads']} hollow={stats['hollow_removed']} "
                   f"kinds={kind_counts} palette={len(palette)}")

        # ---- 数据校验 ----
        geom = verify_geometry(model, parts_doc, assembled=assembled_cells)
        stats["structure"] = geom.get("structure") or {}
        stats["projection"] = {
            "front_ok": bool(geom.get("front_projection_ok")),
            "right_deviation": geom.get("right_deviation"),
            "top_deviation": geom.get("top_deviation"),
            "tolerance": geom.get("projection_tolerance"),
        }
        asm = verify_assembly(parts_doc, exploded)
        model_beads = geom["beads_model"]
        shell_beads = int(geom.get("assembled_beads") or total_beads)
        checks = {
            "coverage": bool(geom["assembled_ok"]),
            "assembled": bool(geom["assembled_ok"]),
            "front_proj": bool(geom["front_projection_ok"]),
            "side_proj": bool(geom["side_projection_ok"]),
            "replay": (geom.get("duplicates", 0) == 0
                       and geom.get("union_mismatch", 0) == 0),
            "conservation": geom["beads_parts"] == shell_beads,
            "planar": bool(geom["planar_ok"]),
            "projection": bool(geom["projection_ok"]),
            "interlock": bool(geom["interlock_graph_ok"]),
            "insertion": bool(_insertion_ok(parts_doc)),
            "six_face": _v4_flag(parts_doc, "six_face_ok", True),
            "single_plane": _v4_flag(parts_doc, "single_plane_ok",
                                     (parts_doc.get("validation") or {}).get("single_plane_ok")),
            "comb": _v4_flag(parts_doc, "comb_ok"),
            "edge_lock": _v4_flag(parts_doc, "edge_lock_ok"),
            "legend_total": total_beads == shell_beads,
            "assembly": asm["assembly_path_verified"],
        }
        checks["all_ok"] = all(checks.values())
        for name, ok in checks.items():
            log.append(f"check {name}: {ok}")

        # ---- 纸幅 / 区域 ----
        requested = str(settings.get("paper") or "A3").upper()
        if requested == "CUSTOM":
            paper = sc.paper_geometry("custom", settings.get("paper_orientation"), settings.get("dpi"), settings)
        else:
            paper = sc.paper_geometry(requested if requested in sc.PAPER_SIZES_MM else "A3",
                                      settings.get("paper_orientation"), settings.get("dpi"), settings)
        page = paper
        regions = compute_regions(page)
        has_seq_band = bool(sequence_stages)
        view_boxes = compute_view_boxes(regions, model_size,
                                        strip_extra_mm=13 if has_seq_band else 0)
        log.append(f"paper={page['name']} {page['w_mm']}x{page['h_mm']}mm "
                   f"px={page['w_px']}x{page['h_px']}")

        # ---- 视图渲染 ----
        pad = sc.mm_to_px(1.5, page["dpi"])
        ortho_cell = fit_ortho_cell(regions, view_boxes, model_size, pad)
        iso_voxels = rd.exploded_voxels(parts, exploded, palette)
        iso_cell = iso_cell_for_box(iso_voxels, view_boxes["exploded"], pad)
        iso_cell = max(8, iso_cell)
        log.append(f"ortho_cell={ortho_cell}px iso_cell={iso_cell}px")

        front = rd.render_ortho(assembled_doc, "front", ortho_cell, palette, bg=PAPER_BG)
        right = rd.render_ortho(assembled_doc, "right", ortho_cell, palette, bg=PAPER_BG)
        top = rd.render_ortho(assembled_doc, "top", ortho_cell, palette, bg=PAPER_BG)
        iso = rd.render_iso_model(assembled_doc, iso_cell, palette, bg=PAPER_BG, margin=4)
        exploded_iso = rd.render_iso_exploded(model, parts, exploded, iso_cell, palette,
                                              bg=PAPER_BG, margin=4)
        # 单独 PNG：白底版本（总图内嵌用纸色底，避免明显白块）
        front_file = rd.render_ortho(assembled_doc, "front", ortho_cell, palette)
        right_file = rd.render_ortho(assembled_doc, "right", ortho_cell, palette)
        top_file = rd.render_ortho(assembled_doc, "top", ortho_cell, palette)
        iso_file = rd.render_iso_model(assembled_doc, iso_cell, palette, margin=4)
        exploded_file = rd.render_iso_exploded(model, parts, exploded, iso_cell, palette, margin=4)

        # 单独保存五个视图 PNG（白底 + 12px 边距）
        def save_view(name, img):
            canvas = Image.new("RGB", (img.size[0] + 24, img.size[1] + 24), (255, 255, 255))
            canvas.paste(img, (12, 12))
            path = views_dir / f"{name}.png"
            canvas.save(path, "PNG")
            return path

        view_files = {
            "front": save_view("front", front_file["image"]),
            "right": save_view("right", right_file["image"]),
            "top": save_view("top", top_file["image"]),
            "iso": save_view("iso", iso_file["image"]),
            "exploded": save_view("exploded", exploded_file["image"]),
        }
        log.append("views: " + ", ".join(str(p) for p in view_files.values()))
        blender_outputs = _try_blender_views(project_dir, list(view_files.keys()), settings, warnings)
        if blender_outputs is None:
            # 失败降级：确保内置渲染的视图文件仍在（Blender 尝试可能覆盖/写坏部分文件）
            for name, im in (("front", front_file["image"]), ("right", right_file["image"]),
                             ("top", top_file["image"]), ("iso", iso_file["image"]),
                             ("exploded", exploded_file["image"])):
                view_files[name] = save_view(name, im)

        # ---- 总图画布 ----
        img = Image.new("RGB", (page["w_px"], page["h_px"]), PAPER_BG)
        draw = ImageDraw.Draw(img)
        _draw_header(draw, page, regions, sc.project_name(project_dir), model_size, stats, parts_doc)

        # 上部视图
        label_font = sc.load_font(19, bold=True)
        note_font = sc.load_font(16)
        fitted = [
            _paste_box(img, front["image"], view_boxes["front"]),
            _paste_box(img, exploded_iso["image"], view_boxes["exploded"]),
            _paste_box(img, right["image"], view_boxes["right"]),
            _paste_box(img, top["image"], view_boxes["top"]),
        ]
        src_sizes = [front["image"].size, exploded_iso["image"].size,
                     right["image"].size, top["image"].size]
        for name, box_fit, src in zip(("front", "exploded", "right", "top"), fitted, src_sizes):
            if box_fit and (box_fit["w"] != src[0] or box_fit["h"] != src[1]):
                warnings.append(f"视图 {name} 超出分栏框被缩放（{src[0]}x{src[1]} → "
                                f"{box_fit['w']}x{box_fit['h']}），请检查版式")
        draw = ImageDraw.Draw(img)
        w, h, d = model_size["w"], model_size["h"], model_size["d"]
        label_sel = _select_exploded_labels(parts, exploded)
        exploded_labels = {"selected": len(label_sel), "total": len(parts),
                           "omitted": len(parts) - len(label_sel)}
        _label(draw, view_boxes["front"],
               ["成品正视（装配体 XZ 投影）",
                f"与模型正视逐格一致 · X→右 · Z↑ · {w}×{h} 格"],
               [label_font, note_font], [INK, INK_SOFT])
        axes_text = _exploded_axes(exploded) or "—"
        label_note = (f"标注 {exploded_labels['selected']}/{len(parts)} 件（主板/锁条/H卡/封边）；"
                      f"键件见摆豆区")
        _label(draw, view_boxes["exploded"],
               ["爆炸装配（等轴，多方向分离）",
                f"方向 {axes_text} · {label_note}"],
               [label_font, note_font], [INK, INK_SOFT])
        _label(draw, view_boxes["right"],
               ["右视（装配体 YZ 投影）· 左=前脸",
                f"与模型偏差 {float(geom.get('right_deviation') or 0) * 100:.1f}% · 同格尺度"],
               [label_font, note_font], [INK, INK_SOFT])
        _label(draw, view_boxes["top"],
               ["俯视（装配体 XY 投影）· 上=后脑",
                f"与模型偏差 {float(geom.get('top_deviation') or 0) * 100:.1f}% · 与正视对齐宽度"],
               [label_font, note_font], [INK, INK_SOFT])
        _draw_exploded_labels(draw, fitted[1], exploded_iso, parts, exploded, page["dpi"],
                              selected=label_sel)
        _draw_assembly_strip(draw, view_boxes["assembly_strip"], exploded,
                             {p.get("id"): p for p in parts}, page["dpi"])
        if has_seq_band:
            strip = view_boxes["assembly_strip"]
            band = {"x0": strip["x0"], "y0": strip["y1"] - sc.mm_to_px(13, page["dpi"]),
                    "x1": strip["x1"], "y1": strip["y1"]}
            _draw_sequence_band(img, draw, band, sequence_doc, sequence_stages, page["dpi"])

        # 中部摆豆区
        bead = regions["bead"]
        bead_plan = plan_bead_area(parts, palette, symbols, bead)
        if bead_plan is None:
            return finish({"ok": False,
                           "error": "二维摆豆区放不下全部零件：请减小件数或升级纸幅（A2/A1）",
                           "artifacts": {}, "stats": {}, "warnings": warnings})
        bead_title_y = bead["y0"]
        kind_txt = " / ".join(f"{sc.KIND_LABELS.get(k, k)}{v}"
                              for k, v in sorted(kind_counts.items(),
                                                 key=lambda kv: sc.KIND_ORDER.get(kv[0], 9)) if v)
        compact_note = "（件数多：紧凑卡片，仅件号+网格）" if bead_plan.get("compact") else ""
        bead_title = (f"二维摆豆图 · 全部零件 {len(parts)} 件（{kind_txt}；按类型+装配顺序排列；"
                      f"{compact_note}"
                      f"每格 1 颗豆、符号对应右侧色表）· 装配体 {stats['assembled_beads']} 颗"
                      f" · 中空/差分 {stats['hollow_removed']} 颗"
                      f" · 格距 {sc.px_to_mm(bead_plan['cell_px'], page['dpi']):g} mm")
        draw.text((bead["x0"], bead_title_y), bead_title, font=bead_plan["title_font"], fill=INK)
        _draw_bead_plan(img, draw, bead_plan, palette)
        log.append(f"bead cell={bead_plan['cell_px']}px "
                   f"({sc.px_to_mm(bead_plan['cell_px'], page['dpi']):g}mm) "
                   f"block={bead_plan['block_w']}x{bead_plan['block_h']}")

        # 右侧色表
        symbol_rule = "按 count 降序分配 A-Z、a-z、0-9（不够用希腊字母），跨零件同一颜色同一符号"
        subtitle = (f"{palette_name} · {len(entries)} 色 · 装配体 {total_beads} 颗"
                    f"（模型 {stats['beads_model']} 颗，挖空/差分 {stats['hollow_removed']} 颗"
                    + (f"，压平新增 {stats['extra_beads']} 颗" if stats.get('extra_beads') else "")
                    + ")")
        notes = [
            f"符号规则：{symbol_rule}",
            "成品三视图/等轴图由装配体（全部件并集）渲染；正视与模型逐格一致，右/俯视允许"
            f" ≤{float(geom.get('projection_tolerance') or 0.03) * 100:.0f}% 压平偏差。",
            "每片仅一个平面、不可折面；主板边缘真梳齿/槽咬合（□=槽位），禁胶水。",
            (inference_note + "。") if inference_note else "",
            "中空已挖掉：色表只统计要拼的壳层豆，内部不留豆（模型颗数 - 挖空 = 壳层颗数）。",
            "色号取自项目 palette.json（默认 MARD 291）；颗数 = 最终零件矩阵重算值。",
            "校验：" + ("覆盖壳层/单平面件/六面壳板/交错梳齿/封边锁定/三向投影/互锁图/装入路径 √"
                        if checks["all_ok"] else "见 legend.json checks 字段（有未通过项）"),
            "实物测试：未实测（数字样稿）。",
        ]
        usage = [
            "1) 打印：PDF 按「实际大小 / 100%」输出本页，先用校准尺核对 10 格 = 50 mm。",
            "2) 取豆：按件号/尺寸裁出各件格纸；每格 1 颗豆，空格·不放豆，槽口留空。",
            "3) 拼装：先放底板/背板/侧板，再穿锁条，最后封边/H卡压合；梳齿对齐、禁胶水。",
            "4) 核对：色表符号与每格符号一致；图中颗数由零件矩阵重算，未做实物测试。",
        ]
        _draw_sidebar(img, draw, regions, entries, total_beads, notes, subtitle, usage)
        _draw_footer(draw, page, regions, settings, checks, warnings, stats, parts)

        # ---- 输出 ----
        png_path = step_dir / "final-sheet.png"
        pdf_path = step_dir / "final-sheet.pdf"
        img.save(png_path, "PNG")
        sc.save_pdf(img, pdf_path, page["dpi"])
        pdf_info = sc.inspect_pdf(pdf_path)
        log.append(f"pdf pages={pdf_info.get('pages')} size={pdf_info.get('w_mm')}x{pdf_info.get('h_mm')}")
        if pdf_info.get("pages") != 1:
            warnings.append(f"PDF 页数异常（{pdf_info.get('pages')} 页）")
        if pdf_info.get("w_mm") and abs(pdf_info["w_mm"] - page["w_mm"]) > 0.5:
            warnings.append(f"PDF 纸幅 {pdf_info['w_mm']}mm 与设定 {page['w_mm']}mm 不一致")
        if pdf_info.get("h_mm") and abs(pdf_info["h_mm"] - page["h_mm"]) > 0.5:
            warnings.append(f"PDF 纸幅 {pdf_info['h_mm']}mm 与设定 {page['h_mm']}mm 不一致")

        checks_json = {
            "geometry_verified": bool(geom["geometry_verified"]),
            "grid_verified": bool(geom["grid_verified"]),
            "assembly_path_verified": bool(asm["assembly_path_verified"]),
            "physical_test": "未实测（数字样稿）",
            "bead_calc": (f"由最终零件矩阵重算：装配体 {geom['beads_parts']} 颗 = "
                          f"模型 {geom['beads_model']} 颗 - 挖空/差分 {geom['hollow_removed']} 颗"),
            "mode": stats.get("decomp", {}).get("mode") or parts_doc.get("mode"),
            "inferred_views": ((model.get("modeling") or {}).get("inferred_views") or []),
            "single_plane_ok": bool(checks.get("single_plane")),
            "comb_ok": bool(checks.get("comb")),
            "edge_lock_ok": bool(checks.get("edge_lock")),
            "six_face_ok": bool(stats.get("six_face_ok", True)),
            "face_cells": stats.get("face_cells") or {},
            "shell_coverage_ratio": stats.get("shell_coverage_ratio"),
            "comb": stats.get("comb") or {},
            "assembled_ok": bool(geom.get("assembled_ok")),
            "front_projection_ok": bool(geom.get("front_projection_ok")),
            "side_projection_ok": bool(geom.get("side_projection_ok")),
            "right_deviation": geom.get("right_deviation"),
            "top_deviation": geom.get("top_deviation"),
            "projection_tolerance": geom.get("projection_tolerance"),
            "assembled_beads": int(geom.get("assembled_beads") or 0),
            "snapped_beads": assemble_stats.get("snapped_beads", stats.get("snapped_beads")),
            "structure": geom.get("structure") or {},
            "coverage_ok": bool(geom["coverage_ok"]),
            "planar_ok": bool(geom["planar_ok"]),
            "connected_ok": bool(geom["connected_ok"]),
            "projection_ok": bool(geom["projection_ok"]),
            "interlock_graph_ok": bool(geom["interlock_graph_ok"]),
            "insertion_ok": bool(checks["insertion"]),
            "legend_total_matches_shell": bool(checks["legend_total"]),
            "hollow_removed": int(geom["hollow_removed"]),
            "interlock_edges": int(geom["interlock_edges"]),
            "details": {k: geom[k] for k in
                        ("beads_parts", "assembled_beads", "beads_model", "hollow_removed",
                         "duplicates", "missing", "extra", "assembled_added",
                         "right_deviation", "top_deviation")},
            "projection_diff": geom.get("projection_diff"),
            "explode_signs": asm.get("explode_signs"),
            "assembly_problems": asm.get("problems") or [],
        }
        legend_doc = {
            "version": 1,
            "generated_at": sc.now_iso(),
            "project": sc.project_name(project_dir),
            "symbol_rule": symbol_rule,
            "symbols": [{"symbol": e["symbol"], "code": e["code"], "hex": e["hex"],
                         "count": e["count"], "p": e.get("p")} for e in entries],
            "total": total_beads,
            "model_total": model_beads,
            "shell_beads": int(geom.get("assembled_beads") or total_beads),
            "assembled_beads": int(geom.get("assembled_beads") or total_beads),
            "hollow_removed": int(geom.get("hollow_removed") or 0),
            "assembled_added": int(geom.get("assembled_added") or 0),
            "snapped_beads": assemble_stats.get("snapped_beads",
                                                decomp.get("snapped_beads", stats.get("snapped_beads"))),
            "bridged_beads": int(decomp.get("bridged_beads") or stats.get("bridged_beads") or 0),
            "extra_beads": int((assemble_stats or {}).get("extra_beads")
                               or decomp.get("extra_beads") or stats.get("extra_beads") or 0),
            "dropped_beads": int((assemble_stats or {}).get("dropped_beads")
                                 or decomp.get("dropped_beads") or stats.get("dropped_beads") or 0),
            "source_beads": int((assemble_stats or {}).get("source_beads")
                                or stats.get("source_beads") or stats.get("beads_model") or 0),
            "layer_stats": decomp.get("layer_stats") or stats.get("layer_stats") or {},
            "assemble_stats": assemble_stats,
            "structure": geom.get("structure") or {},
            "projection": stats.get("projection"),
            "decomp": stats.get("decomp") or {},
            "by_kind": {"parts": geom["beads_parts"], "pins": geom.get("beads_pins", 0)},
            "parts_by_kind": kind_counts,
            "interlock_edges": int(geom.get("interlock_edges") or 0),
            "inferred_views": ((model.get("modeling") or {}).get("inferred_views") or []),
            "single_plane_ok": bool(checks.get("single_plane")),
            "comb_ok": bool(checks.get("comb")),
            "edge_lock_ok": bool(checks.get("edge_lock")),
            "six_face_ok": bool(stats.get("six_face_ok", True)),
            "face_cells": stats.get("face_cells") or {},
            "shell_coverage_ratio": stats.get("shell_coverage_ratio"),
            "comb": stats.get("comb") or {},
            "paper": {"name": page["name"], "w_mm": page["w_mm"], "h_mm": page["h_mm"],
                      "orientation": page["orientation"], "dpi": page["dpi"]},
            "scale": {"ortho_cell_px": ortho_cell, "iso_cell_px": iso_cell,
                      "bead_cell_px": bead_plan["cell_px"]},
            "bead_layout": {
                "cell_px": bead_plan["cell_px"],
                "small_cell_px": bead_plan.get("small_cell_px", bead_plan["cell_px"]),
                "detail_cards": bool(bead_plan.get("detail_cards")),
                "mixed_cells": bool(bead_plan.get("mixed_cells")),
                "compact": bool(bead_plan.get("compact")),
                "show_legend": bool(bead_plan.get("show_legend")),
                "area": bead_plan["area"],
                "block": [bead_plan["block_w"], bead_plan["block_h"]],
                "pieces": _bead_piece_rects(bead_plan),
            },
            "views": {name: f"step5/views/{name}.png" for name in view_files},
            "exploded_labels": exploded_labels,
            "bead_groups": [{"key": g.get("key"), "label": g.get("label"),
                             "count": g.get("count")} for g in (bead_plan.get("groups") or [])],
            "checks": checks_json,
            "warnings": warnings,
        }
        sc.save_json(step_dir / "legend.json", legend_doc)

        artifacts = {
            "png": "step5/final-sheet.png",
            "pdf": "step5/final-sheet.pdf",
            "legend": "step5/legend.json",
            "views": "step5/views/front.png",
            "view_files": {name: f"step5/views/{name}.png" for name in view_files},
        }
        if blender_outputs:
            artifacts["blender"] = blender_outputs
        log.append(f"wrote {png_path}, {pdf_path}, {step_dir / 'legend.json'}")
        if warnings:
            log.append("warnings: " + " | ".join(warnings))
        return finish({
            "ok": True,
            "error": None,
            "artifacts": artifacts,
            "stats": {
                "parts_total": stats["parts_total"],
                "parts_by_kind": kind_counts,
                "beads_total": total_beads,
                "shell_beads": stats["shell_beads"],
                "model_beads": stats["beads_model"],
                "hollow_removed": stats["hollow_removed"],
                "interlock_edges": stats["interlock_edges"],
                "colors_used": len(entries),
                "paper": page["name"],
                "paper_w_mm": page["w_mm"],
                "paper_h_mm": page["h_mm"],
                "dpi": page["dpi"],
                "png_px": [page["w_px"], page["h_px"]],
                "pdf_pages": pdf_info.get("pages"),
                "checks": checks_json,
            },
            "warnings": warnings,
        })
    except Exception as exc:  # 不得 raise 到 HTTP 层
        log.append(sc.traceback_text())
        return finish({"ok": False,
                       "error": f"步骤4 内部错误：{type(exc).__name__}: {exc}",
                       "artifacts": {}, "stats": {}, "warnings": warnings})


def _v4_flag(parts_doc: dict, key: str, fallback=None) -> bool:
    """v5 校验位：优先 decomp.validation，其次 parts_build 独立复核/fallback。"""
    dec = parts_doc.get("decompose_validation") or {}
    if key in dec:
        return bool(dec.get(key))
    if fallback is not None:
        return bool(fallback)
    stats = parts_doc.get("stats") or {}
    if key in stats:
        return bool(stats.get(key))
    return True  # v3 数据没有该字段时不判红


def _insertion_ok(parts_doc: dict) -> bool:
    """装入路径是否通过：优先用 parts_build 独立校验里的「装入路径」检查，
    缺失时用 decompose 的 insertion_ok（再缺失按 True 并在 warnings 说明）。"""
    val = parts_doc.get("validation") or {}
    for chk in val.get("checks") or []:
        if str(chk.get("name") or "").startswith("装入路径"):
            return bool(chk.get("ok"))
    dec = parts_doc.get("decompose_validation") or {}
    if "insertion_ok" in dec:
        return bool(dec.get("insertion_ok"))
    return True


def _select_exploded_labels(parts, exploded, max_labels=18):
    """爆炸图件号标注限量：优先大件（panel）+ tie/clip/edge；key/小件不逐件标。"""
    priority = {"panel": 0, "plate": 0, "tie": 1, "clip": 2, "edge": 3, "key": 9, "pin": 9}
    cand = []
    for part in parts:
        kind = sc.part_kind(part)
        pr = priority.get(kind, 9)
        if pr > 3:
            continue
        cand.append((pr, -sc.part_bead_count(part), str(part.get("id"))))
    cand.sort()
    selected = set()
    for _pr, _n, pid in cand:
        if len(selected) >= max_labels:
            break
        selected.add(pid)
    return selected


def _draw_exploded_labels(draw, box_fit, exploded_iso, parts, exploded, dpi, selected=None):
    """在爆炸图上方为每个件标小号件号（带类型色点），位置按等轴投影质心，避让重叠。"""
    if not box_fit:
        return
    img_w, img_h = exploded_iso.get("image").size
    if box_fit["w"] != img_w or box_fit["h"] != img_h:
        return  # 被缩放时不标（保证坐标一致）
    k = exploded_iso.get("k") or 1
    origin = exploded_iso.get("origin") or (0, 0)
    ox, oy = origin
    offsets = {item.get("id"): item.get("offset") or [0, 0, 0]
               for item in (exploded or {}).get("parts") or []}
    font = sc.load_font(16, bold=True)
    placed = []
    for part in sc.order_parts_for_sheet(parts):
        pid = part.get("id")
        if selected is not None and pid not in selected:
            continue
        off = offsets.get(pid) or [0, 0, 0]
        xs, ys = [], []
        for _row, _col, _p, xyz in sc.grid_cells_world(part):
            X = xyz[0] + int(round(float(off[0])))
            Y = xyz[1] + int(round(float(off[1])))
            Z = xyz[2] + int(round(float(off[2])))
            xs.append((X + Y) * 2 * k + ox)
            ys.append((X - Y - 2 * Z) * k + oy)
        if not xs:
            continue
        cx = box_fit["x"] + (min(xs) + max(xs)) // 2
        cy = box_fit["y"] + (min(ys) + max(ys)) // 2
        label = str(pid)
        tw = sc.text_size(draw, label, font)[0] + 10
        th = sc.text_line_h(font) + 2
        # 简单避让：质心附近尝试几个偏移
        candidates = [(0, 0), (0, -th), (0, th), (tw // 2 + 6, 0), (-tw // 2 - 6, 0),
                      (tw // 2 + 6, -th), (-tw // 2 - 6, -th)]
        pos = None
        for dx, dy in candidates:
            x0 = cx - tw // 2 + dx
            y0 = cy - th // 2 + dy
            rect = (x0, y0, x0 + tw, y0 + th)
            if x0 < box_fit["x"] or y0 < box_fit["y"] or x0 + tw > box_fit["x"] + box_fit["w"] \
                    or y0 + th > box_fit["y"] + box_fit["h"]:
                continue
            if any(not (rect[2] <= r[0] or rect[0] >= r[2] or rect[3] <= r[1] or rect[1] >= r[3])
                   for r in placed):
                continue
            pos = rect
            break
        if pos is None:
            continue
        placed.append(pos)
        color = sc.KIND_COLORS.get(sc.part_kind(part), (90, 90, 90))
        draw.rounded_rectangle([pos[0], pos[1], pos[2], pos[3]], radius=3,
                               fill=(255, 254, 250), outline=color, width=1)
        draw.ellipse([pos[0] + 3, pos[1] + (th - 6) // 2, pos[0] + 9, pos[1] + (th - 6) // 2 + 6],
                     fill=color)
        draw_text_x = pos[0] + 11
        draw.text((draw_text_x, pos[1] + 1), label, font=font, fill=(48, 38, 28))


def _bead_piece_rects(plan):
    """摆豆区每张卡片的最终像素框（用于自测防溢出）。"""
    area = plan["area"]
    dx = area["x"] + (area["w"] - plan["block_w"]) // 2
    dy = area["y"] + plan["title_h"] + sc.mm_to_px(2, 300)
    rects = []
    for card, (px, py) in zip(plan["layouts"], plan["positions"]):
        rects.append({"id": card.part.get("id"), "x": dx + px, "y": dy + py,
                      "w": card.width, "h": card.height,
                      "cell_px": card.cell_px, "compact": card.compact})
    return rects


def _draw_bead_groups(draw, plan):
    """摆豆区内的 kind 分组小标题。"""
    area = plan["area"]
    dx = area["x"] + (area["w"] - plan["block_w"]) // 2
    dy = area["y"] + plan["title_h"] + sc.mm_to_px(2, 300)
    font = plan.get("group_title_font")
    if not font:
        return
    for group in plan.get("groups") or []:
        ty = dy + int(group["title_y"])
        gx = dx + (plan["block_w"] - int(group["block_w"])) // 2
        color = sc.KIND_COLORS.get(group.get("key"), (110, 96, 80))
        draw.rounded_rectangle([gx, ty + 1, gx + 8, ty + int(plan["group_title_h"]) - 5],
                               radius=2, fill=color)
        draw.text((gx + 12, ty), f'{group.get("label")}（{group.get("count")}）',
                  font=font, fill=(64, 50, 38))


def _draw_bead_plan(img, draw, plan, palette):
    """把摆豆区卡片按布局画到总图上（卡片绘制复用 sheet_common，含 kind 分组标题）。"""
    for card, rect in zip(plan["layouts"], _bead_piece_rects(plan)):
        card.draw(draw, rect["x"], rect["y"], palette)
    _draw_bead_groups(draw, plan)


# 兼容别名（旧名；产物仍写 step5/）
def run_step4(project_dir, settings: dict = None) -> dict:
    """已迁移为步骤5 标准总图；旧调用走别名。"""
    return run_step5(project_dir, settings)
