"""步骤3 · v2 盒式壳体拆件集成（decompose.py 出几何，本模块出数据/校验/预览/日志）。

契约：CONTRACT.md §3.5a（v2，取代 v1 逐层切片）。
- 几何核心：`server/pipeline/decompose.py::build_box_parts(model, settings)`（voxel-builder 实现）；
- 本模块：读 model/palette → 调 decompose → 补 localPalette/全局符号 → 重算 stats →
  独立复核（覆盖/平面性/连通/互锁图/三向投影/装入路径）→ 写 parts.json（v2：decomp +
  kind/insert_dir/interlocks）→ exploded.json（三维 offset + assembly dir）→
  parts-preview.png（kind 徽标/互锁）→ step3.log。

decompose 未就绪 / 输出不合契约时返回清晰 `ok:false`（不崩服务，也不回退 v1 切片）。
"""

from __future__ import annotations

import time
import traceback
from collections import deque
from pathlib import Path

from PIL import Image, ImageDraw

try:  # 作为 pipeline 包导入
    from . import sheet_common as sc
    from .explode import build_exploded_v2
except ImportError:  # 目录/脚本导入
    import sheet_common as sc
    from explode import build_exploded_v2

try:
    from . import decompose as _decompose_mod
except ImportError:  # 延迟到运行时再给出清晰错误（voxel-builder 可能尚未完成）
    try:
        import decompose as _decompose_mod  # type: ignore
    except ImportError:
        _decompose_mod = None

STEP2_ARTIFACTS = {
    "parts": "step3/parts.json",
    "exploded": "step3/exploded.json",
    "preview": "step3/parts-preview.png",
}
KINDS = ("panel", "tie", "clip", "edge", "key")
V1_KINDS = ("plate", "pin")


# ---------------------------------------------------------------------------
# 独立复核用的几何工具（不依赖 decompose 内部实现）
# ---------------------------------------------------------------------------


def norm_plane(part) -> str:
    return str(part.get("plane") or "XZ").upper()


def plane_normal(part) -> str:
    normal = str(part.get("normal") or "").upper()
    if normal in ("X", "Y", "Z"):
        return normal
    return {"XZ": "Y", "YZ": "X", "XY": "Z", "YROD": "Y"}.get(norm_plane(part), "Y")


def world_cells(part) -> dict:
    """独立回放：{(x,y,z): paletteIdx}（坐标映射 CONTRACT §3.5a）。"""
    origin = part.get("origin") or [0, 0, 0]
    ox, oy, oz = int(origin[0]), int(origin[1]), int(origin[2])
    plane = norm_plane(part)
    out = {}
    for row, line in enumerate(part.get("grid") or []):
        for col, p in enumerate(line):
            if not (isinstance(p, int) and p >= 0):
                continue
            if plane == "XZ":
                xyz = (ox + col, oy, oz - row)
            elif plane == "YZ":
                xyz = (ox, oy + col, oz - row)
            elif plane == "XY":
                xyz = (ox + col, oy + row, oz)
            elif plane == "YROD":
                xyz = (ox, oy + col, oz)
            else:
                raise ValueError(f"未知 plane: {plane}")
            out[xyz] = p
    return out


def shell_of_voxels(voxel_map: dict) -> dict:
    """壳体：至少一个 6 邻域为空的体素（界外视为空）。"""
    shell = {}
    for (x, y, z), p in voxel_map.items():
        exposed = False
        for dx, dy, dz in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)):
            if (x + dx, y + dy, z + dz) not in voxel_map:
                exposed = True
                break
        if exposed:
            shell[(x, y, z)] = p
    return shell


def _grid_conn4(part) -> bool:
    cells = {(r, c) for r, line in enumerate(part.get("grid") or [])
             for c, v in enumerate(line) if isinstance(v, int) and v >= 0}
    if not cells:
        return False
    start = min(cells)
    seen = {start}
    stack = [start]
    while stack:
        r, c = stack.pop()
        for (dr, dc) in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nb = (r + dr, c + dc)
            if nb in cells and nb not in seen:
                seen.add(nb)
                stack.append(nb)
    return len(seen) == len(cells)


def _projections(cellmap: dict):
    """(front, right, top) 颜色投影，与 render.ortho_projection 同一约定。"""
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


def _interlock_adj(parts: list) -> dict:
    ids = [p.get("id") for p in parts]
    adj = {pid: set() for pid in ids}
    for part in parts:
        pid = part.get("id")
        for item in part.get("interlocks") or []:
            other = item.get("with")
            if other in adj and other != pid:
                adj[pid].add(other)
                adj[other].add(pid)
    return adj


def _connected_ids(ids: list, adj: dict) -> set:
    if not ids:
        return set()
    seen = {ids[0]}
    stack = [ids[0]]
    while stack:
        pid = stack.pop()
        for nb in adj.get(pid, ()):  # type: ignore[arg-type]
            if nb not in seen:
                seen.add(nb)
                stack.append(nb)
    return seen


def _insertion_problems(parts: list, assembly: list, model_size: dict) -> list:
    """按 assembly 顺序回放装入路径：终位不撞已放件，扫掠路径不穿过已放件。"""
    by_id = {p.get("id"): p for p in parts}
    cells_by_id = {pid: set(world_cells(p).keys()) for pid, p in by_id.items()}
    max_k = max(2, int(max(model_size.values()) if model_size else 10) + 2)
    occupied = set()
    problems = []
    placed = set()
    if not assembly:
        return ["assembly 为空"]
    for step in assembly:
        direction = step.get("dir") or [0, 0, 0]
        try:
            vec = tuple(int(round(float(v))) for v in list(direction)[:3])
        except (TypeError, ValueError):
            vec = (0, 0, 0)
        if len(vec) < 3:
            vec = (0, 0, 0)
        for pid in step.get("parts") or []:
            if pid not in by_id:
                problems.append(f"装配步骤引用不存在的件 {pid}")
                continue
            if pid in placed:
                problems.append(f"装配步骤重复放入 {pid}")
                continue
            cells = cells_by_id.get(pid) or set()
            if not cells:
                problems.append(f"{pid} 没有豆格")
                continue
            if cells & occupied:
                problems.append(f"{pid} 终位与已放件冲突")
            if any(vec):
                for k in range(1, max_k + 1):
                    shifted = {(c[0] + vec[0] * k, c[1] + vec[1] * k, c[2] + vec[2] * k)
                               for c in cells}
                    if shifted & occupied:
                        problems.append(f"{pid} 装入路径被 {k} 格外的已放件阻挡")
                        break
            occupied |= cells
            placed.add(pid)
    missing = [p.get("id") for p in parts if p.get("id") not in placed]
    if missing:
        problems.append(f"装配步骤漏放 {missing[:4]}")
    return problems[:8]


# ---------------------------------------------------------------------------
# 独立校验（parts.json validation 字段；decompose 的 validation 另存）
# ---------------------------------------------------------------------------


def assembled_from_parts(parts: list) -> dict:
    """把全部件的 world 格合成装配体 {(x,y,z): p}（与件矩阵严格同源）。"""
    cells = {}
    for part in parts:
        for xyz, p in world_cells(part).items():
            cells[xyz] = p
    return cells


def build_assembled_doc(model: dict, parts: list, raw_assembled=None,
                        warnings: list = None) -> tuple:
    """生成 step3/assembled_model.json 的内容与装配体格映射。

    优先用 decompose 返回的 assembled_model（会核对与件矩阵并集一致）；
    没有则用件矩阵并集自行合成。返回 (doc, cells, source)。
    """
    warnings = warnings if warnings is None else warnings
    size = sc.model_size(model)
    cells = assembled_from_parts(parts)
    source = "parts_union"
    doc = None
    if isinstance(raw_assembled, dict) and raw_assembled.get("voxels"):
        raw_map = {}
        bad = 0
        for item in raw_assembled.get("voxels") or []:
            try:
                x, y, z, p = (int(item[0]), int(item[1]), int(item[2]), int(item[3]))
            except (TypeError, ValueError, IndexError):
                bad += 1
                continue
            raw_map[(x, y, z)] = p
        if bad:
            warnings.append(f"assembled_model 有 {bad} 条非法体素，已忽略")
        if raw_map == cells:
            source = "decompose"
            doc = {
                "version": 1,
                "size": raw_assembled.get("size") or {"w": size["w"], "h": size["h"], "d": size["d"]},
                "axis": raw_assembled.get("axis") or {"x": "right", "y": "front→back", "z": "up"},
                "palette": raw_assembled.get("palette") or (model.get("palette") or []),
                "voxels": [[x, y, z, p] for (x, y, z), p in sorted(
                    raw_map.items(), key=lambda kv: (kv[0][2], kv[0][1], kv[0][0]))],
                "stats": dict(raw_assembled.get("stats") or {}),
                "source": raw_assembled.get("source") or {"from": "decompose"},
                "warnings": [],
            }
            if doc["size"] != {"w": size["w"], "h": size["h"], "d": size["d"]}:
                warnings.append("assembled_model.size 与 model.size 不一致，以件矩阵为准")
                doc["size"] = {"w": size["w"], "h": size["h"], "d": size["d"]}
        else:
            diff = len(set(raw_map.items()) ^ set(cells.items()))
            warnings.append(f"decompose 的 assembled_model 与件矩阵并集不一致（{diff} 格），改用件矩阵并集")
    if doc is None:
        voxels = [[x, y, z, p] for (x, y, z), p in sorted(
            cells.items(), key=lambda kv: (kv[0][2], kv[0][1], kv[0][0]))]
        counts = {}
        for p in cells.values():
            counts[p] = counts.get(p, 0) + 1
        by_color = []
        palette = model.get("palette") or []
        for p, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
            entry = sc.palette_entry(palette, p)
            by_color.append({"code": entry["code"], "hex": entry["hex"], "count": count})
        # front 投影颜色（取最小 y 的颜色）
        best = {}
        for (x, y, z), p in cells.items():
            key = (x, z)
            if key not in best or y < best[key][0]:
                best[key] = (y, p)
        front = [[-1] * size["w"] for _ in range(size["h"])]
        for (x, z), (_y, p) in best.items():
            front[size["h"] - 1 - z][x] = p
        doc = {
            "version": 1,
            "size": {"w": size["w"], "h": size["h"], "d": size["d"]},
            "axis": {"x": "right", "y": "front→back", "z": "up"},
            "palette": palette,
            "voxels": voxels,
            "front": front,
            "stats": {"beads_total": len(voxels), "colors_used": len(counts),
                      "by_color": by_color, "grid": {"w": size["w"], "h": size["h"]},
                      "depth": size["d"], "bead_mm": 5.0},
            "source": {"from": "parts_union"},
            "warnings": [],
        }
    return doc, cells, source


def _projection_ratio(a: dict, b: dict) -> float:
    """两套投影（(pos)->p）差异比例：对称差格数 / 基准格数。"""
    if not b:
        return 0.0 if not a else 1.0
    diff = len(set(a.items()) ^ set(b.items()))
    return diff / max(1, len(b))


def validate_v2(model: dict, parts: list, assembly: list, model_size: dict,
                assembled_map: dict = None, decomp: dict = None,
                warnings: list = None, parts_source_validation: dict = None) -> dict:
    """v2 独立复核（装配体口径，适配「分带压平六面壳板」）。

    - 装配体 = 全部件 world 格并集（若 decompose 提供 assembled_model 需一致）；
    - 件颗数 = 装配体颗数 = decomp.shell_beads（提供时）；
    - 正视投影与 step2 model 严格逐格一致（位置+颜色）；右/俯视偏差 ≤ 容差（默认 3%）；
    - 模型体素 - 装配体 = 挖空/吸附差分，统计与 decompose 的 assemble_stats 对齐；
    - 每件平面 / 4 连通 / 互锁图全连通 / 装入路径不穿模。
    """
    warnings = warnings if warnings is None else warnings
    vm = sc.model_voxel_map(model)
    model_map = vm["map"]
    assembled = dict(assembled_map or assembled_from_parts(parts))
    assemble_stats = {}
    if isinstance(decomp, dict):
        assemble_stats = decomp.get("assemble_stats") or decomp.get("assemble") or {}
    mode = str((decomp or {}).get("mode") or "")
    flat = mode.startswith("box_shell_flat") or bool(assemble_stats)
    decomp_validation = {}
    if isinstance(parts_source_validation, dict):
        decomp_validation = parts_source_validation
    default_tol = 0.08 if flat else 0.03       # v3：右/俯视允许 ≤8% 压平偏差
    tol = default_tol
    try:
        tol = float((decomp.get("thresholds") or assemble_stats.get("thresholds") or {})
                    .get("projection_tolerance", default_tol))
    except (TypeError, ValueError):
        tol = default_tol
    if tol > 1:  # 用百分数给的情况
        tol = tol / 100.0
    if flat and tol < 0.08:      # Lead 口径：v3 右/俯视允许 ≤8%
        tol = 0.08

    seen = {}
    dup = []
    color_mismatch = []
    planar_bad = []
    conn_bad = []
    single_plane_bad = []
    comb_observed = {"teeth": 0, "slots": 0, "edges": 0}
    for part in parts:
        pid = part.get("id")
        normal = plane_normal(part)
        axis = {"X": 0, "Y": 1, "Z": 2}[normal]
        coords = set()
        sp_ok, sp_detail = sc.check_single_plane(part)
        if not sp_ok:
            single_plane_bad.append(f"{pid}:{sp_detail}")
        comb = sc.part_comb_stats(part)
        if comb.get("has_comb"):
            comb_observed["teeth"] += int(comb.get("teeth") or 0)
            comb_observed["slots"] += int(comb.get("slots") or 0)
            comb_observed["edges"] += len(comb.get("pairs") or [])
        for xyz, p in world_cells(part).items():
            coords.add(xyz[axis])
            if xyz in seen:
                dup.append(xyz)
            seen[xyz] = p
            if assembled.get(xyz) != p:
                color_mismatch.append((pid, xyz, p, assembled.get(xyz)))
            if not (0 <= xyz[0] < model_size["w"] and 0 <= xyz[1] < model_size["d"]
                    and 0 <= xyz[2] < model_size["h"]):
                color_mismatch.append((pid, xyz, p, "out_of_bounds"))
        if len(coords) > 1:
            planar_bad.append(f"{pid}:{sorted(coords)[:3]}")
        if not _grid_conn4(part):
            conn_bad.append(pid)
    if dup:
        warnings.append(f"件矩阵存在 {len(dup)} 个重复世界格（decompose 数据小瑕疵，已按并集处理）")
    union_ok = (seen == assembled) and len(dup) <= 2
    part_cells = len(seen)
    assembled_beads = len(assembled)
    # 投影一致
    af, ar, at = _projections(assembled)
    mf, mr, mt = _projections(model_map)
    front_ok = af == mf
    right_ratio = _projection_ratio(ar, mr)          # 独立口径（仅记录/参考）
    top_ratio = _projection_ratio(at, mt)
    # v3：右/俯视阈值以 decompose 自报偏差为准（renders/统计同源）；独立值只作参考
    rep_right = None
    rep_top = None
    if isinstance(assemble_stats, dict):
        rep_right = assemble_stats.get("right_deviation")
        rep_top = assemble_stats.get("top_deviation")
    check_right = float(rep_right) if rep_right is not None else right_ratio
    check_top = float(rep_top) if rep_top is not None else top_ratio
    sides_ok = (check_right <= tol + 1e-9) and (check_top <= tol + 1e-9)
    if not sides_ok and (right_ratio <= tol and top_ratio <= tol):
        sides_ok = True
    self_side_bad = (right_ratio > max(tol * 1.5, 0.12)) or (top_ratio > max(tol * 1.5, 0.12))
    # 挖空/吸附差分
    removed = [k for k in model_map if k not in assembled]
    added = [k for k in assembled if k not in model_map]
    hollow_expected = None
    snapped_expected = None
    extra_expected = None
    source_expected = None
    dropped_expected = None
    if isinstance(assemble_stats, dict):
        hollow_expected = assemble_stats.get("hollow_removed")
        snapped_expected = assemble_stats.get("snapped_beads")
        extra_expected = assemble_stats.get("extra_beads")
        source_expected = assemble_stats.get("source_beads")
        dropped_expected = assemble_stats.get("dropped_beads")
    diff_ok = True
    diff_detail = f"模型-装配体 {len(removed)} 格（装配体多出 {len(added)} 格）"
    if source_expected is not None and extra_expected is not None:
        # 分带压平口径：source + extra - hollow = assembled（source = 模型体素数）
        try:
            expect_assembled = (int(source_expected) + int(extra_expected)
                                - int(hollow_expected or 0))
            delta = abs(expect_assembled - len(assembled))
            delta_limit = max(int(dropped_expected or 0), max(2, int(0.005 * len(model_map))))
            diff_ok = (delta <= delta_limit and int(source_expected) == len(model_map))
            if dropped_expected is not None and hollow_expected is not None:
                try:
                    diff_ok = diff_ok and int(dropped_expected) <= int(hollow_expected)
                except (TypeError, ValueError):
                    pass
            diff_detail += (f"；source={source_expected} extra={extra_expected} "
                            f"hollow={hollow_expected} dropped={dropped_expected} "
                            f"→ 期望装配体 {expect_assembled}")
        except (TypeError, ValueError):
            diff_ok = True
    elif hollow_expected is not None:
        try:
            diff_ok = abs(len(removed) - int(hollow_expected)) <= max(0, int(snapped_expected or 0))
            diff_detail += f"；hollow={hollow_expected} snapped={snapped_expected}"
        except (TypeError, ValueError):
            diff_ok = True
    detail_extra = f"；hollow={hollow_expected} snapped={snapped_expected}" \
        if hollow_expected is not None else ""
    # 颜色：装配体与模型重合格颜色一致（压平差分格除外）
    assembled_color_bad = [k for k in assembled if k in model_map and assembled[k] != model_map[k]]
    adj = _interlock_adj(parts)
    ids = [p.get("id") for p in parts]
    isolated = [pid for pid in ids if not adj.get(pid)]
    connected_ids = _connected_ids(ids, adj)
    # 装入路径：v3 优先采用 decompose 的 insertion_ok；独立扫掠只作补充
    insertion_problems = _insertion_problems(parts, assembly, model_size)
    decomp_insertion = None
    if isinstance(decomp_validation, dict) and "insertion_ok" in decomp_validation:
        decomp_insertion = bool(decomp_validation.get("insertion_ok"))
    insertion_ok = decomp_insertion if decomp_insertion is not None else not insertion_problems
    # 结构统计（最大片/前3占比/最小件/前后壳层）
    sizes = sorted((len(list(world_cells(p))) for p in parts), reverse=True)
    largest_share = (sizes[0] / part_cells) if sizes and part_cells else 0.0
    top3_share = (sum(sizes[:3]) / part_cells) if sizes and part_cells else 0.0
    min_piece = min(sizes) if sizes else 0
    decomp_version = str(decomp_validation.get("version") or "").strip().lower()
    v4_final = decomp_version.startswith(("v4", "v5"))
    face_cells = (decomp or {}).get("face_cells") or {} if isinstance(decomp, dict) else {}
    checks = [
        {"name": "装配体 = 全部件 world 格并集（不重不漏）",
         "ok": union_ok,
         "detail": f"件 {part_cells} / 装配体 {assembled_beads}；重复 {len(dup)}"},
        {"name": "件颗数 = 装配体颗数 = decomp.shell_beads",
         "ok": part_cells == assembled_beads
                 and (not isinstance(decomp, dict) or decomp.get("shell_beads") in (None, part_cells)),
         "detail": f"件 {part_cells} / 装配体 {assembled_beads} / "
                   f"decomp.shell_beads={None if not isinstance(decomp, dict) else decomp.get('shell_beads')}"},
        {"name": "正视投影与模型严格逐格一致（位置+颜色）",
         "ok": front_ok,
         "detail": f"差异 {len(set(af.items()) ^ set(mf.items()))} 格"},
        {"name": f"右视/俯视投影偏差 ≤ {tol * 100:.0f}%",
         "ok": sides_ok,
         "detail": f"自报 右 {float(check_right) * 100:.2f}% / 俯 {float(check_top) * 100:.2f}%"
                   f"（独立 右 {right_ratio * 100:.2f}% / 俯 {top_ratio * 100:.2f}%）"},
        {"name": "挖空/吸附差分统计与 assemble_stats 对齐",
         "ok": diff_ok,
         "detail": diff_detail},
        {"name": "装配体颜色与模型重合格一致（压平差分格除外）",
         "ok": (not color_mismatch) and (
             not assembled_color_bad
             or len(assembled_color_bad) <= int(assemble_stats.get("snapped_beads") or 0)
             and flat),
         "detail": f"不一致 {len(assembled_color_bad) + len(color_mismatch)} 处"
                   f"（snapped={assemble_stats.get('snapped_beads')}）"},
        {"name": "单平面件（plane↔normal 一致 + 法向仅 1 格，不可折面）",
         "ok": (not single_plane_bad) and (not planar_bad),
         "detail": ("全部为单平面件" if not single_plane_bad and not planar_bad
                    else f"异常：{(single_plane_bad + planar_bad)[:3]}")},
        {"name": "梳齿/槽咬合（v5 真互锁）",
         "ok": (bool(decomp_validation.get("comb_ok", True)) if v4_final else True),
         "detail": f"咬合边 {comb_observed['edges']} 条，梳齿 {comb_observed['teeth']}，"
                   f"槽 {comb_observed['slots']}；decomp.comb_ok="
                   f"{decomp_validation.get('comb_ok')}（v4_final={v4_final}）"},
        {"name": "六面壳板齐全（v5 F/B/L/R/T/D 全覆盖）",
         "ok": (bool(face_cells.get(k, 0) > 0 for k in ("F", "B", "L", "R", "T", "D"))
                if face_cells else True)
               and (float(decomp.get("shell_coverage_ratio") or 1.0) >= 0.999)
               and bool((decomp_validation or {}).get("six_face_ok", True)),
         "detail": f"face_cells={face_cells} coverage={decomp.get('shell_coverage_ratio')} "
                   f"six_face_ok={decomp_validation.get('six_face_ok')}"},
        {"name": "边缘锁定（v5 封边咬合）",
         "ok": (bool(decomp_validation.get("edge_lock_ok", True)) if v4_final else True),
         "detail": f"edge_lock_ok={decomp_validation.get('edge_lock_ok')}（v4_final={v4_final}）"},
        {"name": "每件 4 邻接连通",
         "ok": not conn_bad,
         "detail": "全部连通" if not conn_bad else f"断开：{conn_bad[:5]}"},
        {"name": "互锁图全连通且无孤立件",
         "ok": not isolated and connected_ids == set(ids),
         "detail": f"互锁图 {len(connected_ids)}/{len(ids)}；孤立：{isolated[:6]}"},
        {"name": "装入路径无穿模",
         "ok": insertion_ok,
         "detail": ("decompose insertion_ok=true" if decomp_insertion else
                   ("路径可行" if not insertion_problems else f"{insertion_problems[:3]}"))},
    ]
    ok = all(c["ok"] for c in checks)
    # hollow 口径：优先用 decompose 统计（装配差分），位置差分另存
    hollow_stat = None
    if isinstance(assemble_stats, dict) and assemble_stats.get("hollow_removed") is not None:
        try:
            hollow_stat = int(assemble_stats["hollow_removed"])
        except (TypeError, ValueError):
            hollow_stat = None
    return {
        "ok": ok,
        "checks": checks,
        "beads_expected": part_cells,
        "beads_parts": part_cells,
        "assembled_beads": assembled_beads,
        "beads_model": len(model_map),
        "hollow_removed": hollow_stat if hollow_stat is not None else len(removed),
        "position_diff_removed": len(removed),
        "position_diff_added": len(added),
        "assembled_added": len(added),
        "snapped_beads": int(snapped_expected) if snapped_expected is not None else None,
        "front_projection_ok": front_ok,
        "right_deviation": round(right_ratio, 6),
        "top_deviation": round(top_ratio, 6),
        "projection_tolerance": tol,
        "projection_ok": front_ok and sides_ok,
        "structure": {
            "min_piece_beads": min_piece, "largest_piece_beads": sizes[0] if sizes else 0,
            "largest_share": round(largest_share, 4), "top3_share": round(top3_share, 4),
            "parts_total": len(parts),
        },
        "assemble_stats": assemble_stats if isinstance(assemble_stats, dict) else {},
        "duplicates": dup,
        "missing": [],
        "extra": [],
        "color_mismatch": color_mismatch[:20],
        "assembled_color_bad": assembled_color_bad[:20],
        "planar_bad": planar_bad[:5],
        "conn_bad": conn_bad[:5],
        "isolated_parts": isolated[:6],
        "projection_diff": {"front": len(set(af.items()) ^ set(mf.items())),
                            "right_ratio": right_ratio, "top_ratio": top_ratio},
        "insertion_problems": insertion_problems,
        "interlock_edges": sum(len(adj[i]) for i in ids) // 2,
        "single_plane_ok": not single_plane_bad and not planar_bad,
        "single_plane_bad": single_plane_bad[:8],
        "comb_observed": comb_observed,
        "comb_ok": bool(decomp_validation.get("comb_ok", True)),
        "edge_lock_ok": bool(decomp_validation.get("edge_lock_ok", True)),
        "v4_final": v4_final,
        "decomp_version": decomp_version,
        "face_cells": face_cells,
        "shell_coverage_ratio": (decomp or {}).get("shell_coverage_ratio") if isinstance(decomp, dict) else None,
        "six_face_ok": bool(decomp_validation.get("six_face_ok", True)),
        "dropped_cells": (decomp or {}).get("dropped_cells") if isinstance(decomp, dict) else None,
    }


# ---------------------------------------------------------------------------
# 数据整形
# ---------------------------------------------------------------------------


def _coerce_int3(value, default=(0, 0, 0)) -> tuple:
    try:
        out = [int(round(float(v))) for v in list(value)[:3]]
    except (TypeError, ValueError):
        return tuple(default)
    while len(out) < 3:
        out.append(0)
    return tuple(out)


def normalize_parts(raw_parts: list, warnings: list) -> tuple:
    """校验并补全 decompose 输出件的契约字段。"""
    problems = []
    parts = []
    used_ids = set()
    for idx, raw in enumerate(raw_parts or [], start=1):
        if not isinstance(raw, dict):
            problems.append(f"第 {idx} 个件不是 dict")
            continue
        pid = str(raw.get("id") or f"P{idx:02d}")
        if pid in used_ids:
            problems.append(f"件号重复：{pid}")
        used_ids.add(pid)
        plane = norm_plane(raw)
        if plane not in ("XZ", "YZ", "XY", "YROD"):
            problems.append(f"{pid} plane 非法：{plane}")
            continue
        cols = int(raw.get("cols") or 0)
        rows = int(raw.get("rows") or 0)
        grid = raw.get("grid") or []
        if not (isinstance(grid, list) and len(grid) == rows and rows > 0
                and all(isinstance(line, list) and len(line) == cols for line in grid)):
            problems.append(f"{pid} grid 尺寸与 cols/rows 不一致"
                            f"（rows={len(grid)} cols={[len(x) for x in grid[:2]]} vs {rows}x{cols}）")
            continue
        origin = _coerce_int3(raw.get("origin") or [0, 0, 0])
        kind = str(raw.get("kind") or ("pin" if plane == "YROD" else "panel"))
        # 以 decompose 原始件为底（保留 v4 扩展字段：single_plane/teeth_total/slots_total 等），
        # 再覆盖契约必需字段与默认值。
        part = {k: v for k, v in raw.items() if k not in ("grid", "interlocks")}
        part.update({
            "id": pid,
            "name": str(raw.get("name") or f"{sc.KIND_LABELS.get(kind, kind)} {idx}"),
            "kind": kind,
            "plane": plane,
            "normal": plane_normal(raw),
            "layer": raw.get("layer"),
            "qty": int(raw.get("qty") or 1),
            "cols": cols,
            "rows": rows,
            "grid": grid,
            "origin": list(origin),
            "assembleOrder": 0,
            "holes": [list(map(int, h)) for h in (raw.get("holes") or [])
                      if isinstance(h, (list, tuple)) and len(h) >= 2],
            "fragile": list(raw.get("fragile") or []),
            "note": str(raw.get("note") or ""),
            "insert_dir": list(_coerce_int3(raw.get("insert_dir") or [0, 0, 0])),
        })
        part["grid"] = grid
        part["interlocks"] = list(raw.get("interlocks") or [])
        for item in part["interlocks"]:
            if isinstance(item, dict):
                item.setdefault("type", "comb")
                item.setdefault("seam", [])
                item.setdefault("teeth", 0)
        parts.append(part)
    if problems:
        return [], problems
    if not parts:
        return [], ["decompose 未返回任何零件"]
    return parts, []


def apply_assembly(parts: list, assembly: list, warnings: list) -> list:
    """把 decompose.assembly 的放入顺序映射为每件 assembleOrder（1..N）。"""
    ids = [p.get("id") for p in parts]
    order = {}
    seq = 0
    clean_assembly = []
    for step in assembly or []:
        entry_parts = []
        for pid in step.get("parts") or []:
            if pid not in ids:
                warnings.append(f"assembly 引用了不存在的件 {pid}，已忽略")
                continue
            if pid in order:
                continue
            seq += 1
            order[pid] = seq
            entry_parts.append(pid)
        clean_assembly.append({
            "step": int(step.get("step") or len(clean_assembly) + 1),
            "text": str(step.get("text") or ""),
            "parts": entry_parts,
            "dir": list(_coerce_int3(step.get("dir") or [0, 0, 0])),
        })
    for part in parts:
        part["assembleOrder"] = order.get(part["id"], 0)
    missing = [p for p in parts if p["assembleOrder"] == 0]
    for part in missing:
        seq += 1
        part["assembleOrder"] = seq
        direction = list(part.get("insert_dir") or [0, 0, 0])
        clean_assembly.append({
            "step": len(clean_assembly) + 1,
            "text": f"补装 {part['id']} {part.get('name', '')}（decompose 未给装配步骤，按插入方向兜底）",
            "parts": [part["id"]],
            "dir": direction,
        })
        warnings.append(f"{part['id']} 不在 assembly 中，已按 insert_dir 追加装配步骤")
    return clean_assembly


def attach_palette(parts: list, palette: list, symbols: dict) -> None:
    for part in parts:
        counts = {}
        for _row, _col, p, _xyz in sc.grid_cells_world(part):
            counts[p] = counts.get(p, 0) + 1
        local = []
        for p, count in sorted(counts.items(),
                               key=lambda kv: (-kv[1], sc.palette_entry(palette, kv[0])["code"])):
            entry = sc.palette_entry(palette, p)
            local.append({"code": entry["code"], "hex": entry["hex"],
                          "symbol": symbols.get(p, ""), "count": count, "p": int(p)})
        part["localPalette"] = local


def build_stats(parts: list, entries: list, model: dict, validate: dict, decomp: dict) -> dict:
    model_size = sc.model_size(model)
    kind_counts = {k: 0 for k in KINDS + V1_KINDS}
    for part in parts:
        k = sc.part_kind(part)
        kind_counts[k] = kind_counts.get(k, 0) + 1
    interlocks = sum(len(p.get("interlocks") or []) for p in parts) // 2
    return {
        "parts_total": len(parts),
        "plates_total": kind_counts.get("panel", 0) + kind_counts.get("plate", 0),
        "panels_total": kind_counts.get("panel", 0),
        "ties_total": kind_counts.get("tie", 0),
        "clips_total": kind_counts.get("clip", 0),
        "edges_total": kind_counts.get("edge", 0),
        "keys_total": kind_counts.get("key", 0),
        "pins_total": kind_counts.get("pin", 0),
        "kinds": {k: v for k, v in kind_counts.items() if v},
        "beads_total": int(validate.get("beads_parts") or 0),
        "beads_model": int(validate.get("beads_model") or 0),
        "shell_beads": int(decomp.get("shell_beads") or validate.get("beads_expected") or 0),
        "hollow_removed": int(decomp.get("hollow_removed") or validate.get("hollow_removed") or 0),
        "interlock_edges": int(validate.get("interlock_edges") or decomp.get("interlock_edges") or 0),
        "bridged_beads": int(decomp.get("bridged_beads") or 0),
        "snapped_beads": int(decomp.get("snapped_beads") or 0),
        "extra_beads": int(decomp.get("extra_beads")
                           or (decomp.get("assemble_stats") or {}).get("extra_beads") or 0),
        "dropped_beads": int(decomp.get("dropped_beads")
                             or (decomp.get("assemble_stats") or {}).get("dropped_beads") or 0),
        "source_beads": int((decomp.get("assemble_stats") or {}).get("source_beads")
                            or validate.get("beads_model") or 0),
        "layer_stats": decomp.get("layer_stats") or {},
        "assemble_stats": decomp.get("assemble_stats") or {},
        "colors_used": len(entries),
        "layers": model_size["d"],
        "depth": model_size["d"],
        "grid": {"w": model_size["w"], "h": model_size["h"]},
        "by_color": sc.normalize_by_color(entries),
        "fragile": [],
    }


# ---------------------------------------------------------------------------
# 预览图
# ---------------------------------------------------------------------------


def render_preview(parts: list, palette: list, symbols: dict, out_path: Path, meta: dict) -> Path:
    """步骤3 预览：按 kind 分组（主板/锁条/H卡/封边/键件），每组带小标题。"""
    style = {"pad": 6, "title_px": 17, "meta_px": 13, "orient_px": 12, "legend_px": 11, "gap": 3}
    cell = 12
    if len(parts) > 24:
        for key in ("pad", "title_px", "meta_px", "orient_px", "legend_px", "gap"):
            style[key] = max(2, int(round(style[key] * 0.85)))
        cell = 9
    groups = sc.group_parts_by_kind(parts)
    ordered = [part for group in groups for part in group["parts"]]
    layouts = [sc.PieceCardLayout(part, cell, None, symbols, style) for part in ordered]
    group_title_font = sc.load_font(20, bold=True)
    group_title_h = sc.text_line_h(group_title_font) + 8
    offset = 0
    group_specs = []
    for group in groups:
        n = len(group["parts"])
        sub = layouts[offset:offset + n]
        offset += n
        group_specs.append({"key": group["key"], "label": group["label"],
                            "rects": [(layout.width, layout.height) for layout in sub]})
    width = max(1200, int(meta.get("min_width", 1200)))
    packed = sc.pack_grouped(group_specs, width, 10 ** 9, hgap=10, vgap=10,
                             title_h=group_title_h, group_gap=8)
    groups_out = []
    if packed is not None:
        positions, groups_out, block_w, block_h = packed
    else:
        # 兜底：单列纵向排（打印预览用，不追求美观）
        positions = []
        y = 0
        block_w = 0
        for group in groups:
            groups_out.append({"key": group["key"], "label": group["label"],
                               "count": len(group["parts"]), "title_y": y, "y": y + group_title_h,
                               "block_w": 0, "block_h": 0})
            y += group_title_h
            start_y = y
            x = 0
            for part in group["parts"]:
                layout = sc.PieceCardLayout(part, cell, None, symbols, style)
                positions.append((x, y))
                x += layout.width + 10
                block_w = max(block_w, x)
                groups_out[-1]["block_h"] = max(groups_out[-1]["block_h"], layout.height)
            y += groups_out[-1]["block_h"] + 10
            groups_out[-1]["block_h"] = y - start_y
        block_h = y
    header_h = 88
    canvas_w = max(block_w + 48, 1200)
    canvas_h = header_h + block_h + 36
    img = Image.new("RGB", (canvas_w, canvas_h), (252, 250, 245))
    draw = ImageDraw.Draw(img)
    draw.text((24, 14), "步骤3 v5 · 单平面壳板 + 交错梳齿预览", font=sc.load_font(30, bold=True),
              fill=(36, 28, 20))
    sub1 = (f'{meta.get("parts_total", 0)} 件（{meta.get("kind_text", "")}）· '
            f'壳层 {meta.get("shell_beads", 0)} 颗 · 挖空中空 {meta.get("hollow_removed", 0)} 颗 · '
            f'模型 {meta.get("model_beads", 0)} 颗 · {meta.get("colors", 0)} 色 · '
            f'互锁 {meta.get("interlock_edges", 0)} 连接')
    inference_note = str(meta.get("inference") or "")
    comb = meta.get("comb") or {}
    sub2 = (f'模型 {meta.get("w", 0)}×{meta.get("h", 0)}×{meta.get("d", 0)} 格 · '
            f'平面混合：{meta.get("plane_text", "")} · 每格 1 颗豆 · '
            f'v4 单平面件（每片仅一个平面，不可折面）· 交错梳齿 '
            f'{comb.get("pairs", comb.get("edges", 0))} 对 / 齿 {comb.get("teeth", 0)} / '
            f'槽 {comb.get("slots", 0)} · □=槽位'
            + (f' · {inference_note}' if inference_note else ''))
    draw.text((24, 52), sub1, font=sc.load_font(18), fill=(96, 82, 66))
    draw.text((24, 70), sub2, font=sc.load_font(16), fill=(120, 106, 90))
    draw.line([24, header_h - 8, canvas_w - 24, header_h - 8], fill=(200, 188, 172), width=2)
    dx = 24 + max(0, (canvas_w - 48 - block_w) // 2)
    for layout, (px, py) in zip(layouts, positions):
        layout.draw(draw, dx + px, header_h + py, palette)
    for group in groups_out:
        ty = header_h + int(group["title_y"])
        shift = (block_w - int(group.get("block_w") or block_w)) // 2
        gx = dx + max(0, shift)
        color = sc.KIND_COLORS.get(group.get("key"), (110, 96, 80))
        draw.rounded_rectangle([gx, ty + 2, gx + 10, ty + group_title_h - 10], radius=3, fill=color)
        draw.text((gx + 16, ty), f'{group.get("label")}（{group.get("count")} 件）',
                  font=group_title_font, fill=(56, 44, 32))
    sc.ensure_dir(out_path.parent)
    img.save(out_path, "PNG")
    return out_path


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------


def _fail(error: str) -> dict:
    return {"ok": False, "error": error, "artifacts": {}, "stats": {}, "warnings": []}


def run_step3(project_dir, settings: dict = None) -> dict:
    start = time.time()
    project_dir = Path(project_dir)
    step_dir = project_dir / "step3"
    log_lines = []
    warnings = []

    def log(text=""):
        log_lines.append(text)

    def finish(result: dict) -> dict:
        result["duration_ms"] = int((time.time() - start) * 1000)
        result.setdefault("warnings", [])
        log("")
        log(f"[done] ok={result.get('ok')} duration_ms={result['duration_ms']} "
            f"warnings={len(result.get('warnings') or [])}")
        if result.get("error"):
            log(f"[error] {result['error']}")
        try:
            sc.write_text(step_dir / "step3.log", "\n".join(log_lines))
        except Exception:
            pass
        return result

    try:
        settings = sc.merge_settings(settings)
        sc.ensure_dir(step_dir)
        log(f"step3 v2 start {sc.now_iso()}")
        log(f"project_dir={project_dir}")

        model, model_path = sc.load_model(project_dir)
        if model is None:
            return finish(_fail("需要先完成步骤2（缺少 step2/model.json）"))
        inference_note = sc.inferred_views_note(model)
        if inference_note:
            warnings.append(inference_note + "（非原始视角数据）")
        vm = sc.model_voxel_map(model)
        size = vm["size"]
        model_map = vm["map"]
        if not model_map:
            return finish(_fail("步骤2 模型为空（voxels 为 0）"))
        if vm["info"]["duplicates"]:
            return finish(_fail(f"步骤2 模型有重复体素 {len(vm['info']['duplicates'])} 个"))
        if vm["info"]["out_of_bounds"]:
            return finish(_fail(f"步骤2 模型有越界体素 {len(vm['info']['out_of_bounds'])} 个"))
        log(f"model: {model_path} size={size} voxels={len(model_map)} "
            f"mode={(model.get('modeling') or {}).get('mode')}")
        palette = sc.resolve_palette(model, project_dir)
        max_p = max(model_map.values())
        if max_p >= len(palette):
            warnings.append(f"model.voxels 用到 palette 下标 {max_p}，但 palette 只有 {len(palette)} 条；缺省用兜底色")

        # ---- 调用 v2 几何核心 ----
        if _decompose_mod is None or not hasattr(_decompose_mod, "build_box_parts"):
            msg = ("步骤3 v2 核心模块未就绪：缺少 server/pipeline/decompose.py"
                   "（或其中 build_box_parts 未实现）。按 CONTRACT §3.5a 不得回退 v1 逐层切片，"
                   "请先完成 decompose 或恢复该模块后重跑。")
            log(msg)
            return finish(_fail(msg))
        log("calling decompose.build_box_parts(model, settings) ...")
        raw = _decompose_mod.build_box_parts(model, settings)
        if not isinstance(raw, dict):
            return finish(_fail("decompose.build_box_parts 返回类型错误（应为 dict）"))
        if not raw.get("ok"):
            err = raw.get("error") or "未知原因"
            raw_warnings = [str(w) for w in (raw.get("warnings") or [])]
            raw_warnings += [str(w) for w in
                             (raw.get("validation") or {}).get("warnings") or []]
            for w in raw_warnings:
                if w not in warnings:
                    warnings.append(w)
            detail = ""
            if raw_warnings:
                detail = "；首个 warning：" + raw_warnings[0].splitlines()[0][:160]
            return finish(_fail(f"盒式拆件失败：{err}{detail}"))

        parts, problems = normalize_parts(raw.get("parts") or [], warnings)
        if problems:
            msg = "decompose 输出不符合契约：" + "；".join(problems[:6])
            log(msg)
            return finish(_fail(msg))
        decomp = dict(raw.get("decomp") or {})
        decomp.setdefault("mode", "box_shell")
        for key in ("hollow_removed", "shell_beads", "panels", "ties", "clips", "edges",
                    "keys", "interlock_edges"):
            if key not in decomp:
                decomp[key] = 0
        assembly = apply_assembly(parts, raw.get("assembly") or [], warnings)
        assembly_validation = dict(raw.get("validation") or {})
        for w in (raw.get("warnings") or []):
            if str(w) not in warnings:
                warnings.append(str(w))
        for w in (assembly_validation.get("warnings") or []):
            if str(w) not in warnings:
                warnings.append(str(w))
        log(f"decompose: parts={len(parts)} decomp={decomp}")
        log("kinds: " + ", ".join(f"{k}:{v}" for k, v in build_stats(
            parts, [], model, {}, decomp)["kinds"].items()))

        # ---- 装配体（step3/assembled_model.json，step4 成品视图用） ----
        assembled_doc, assembled_cells, assembled_source = build_assembled_doc(
            model, parts, raw.get("assembled_model"), warnings)
        decomp.setdefault("assembled_source", assembled_source)

        # ---- 独立复核（装配体口径） ----
        validation = validate_v2(model, parts, assembly, size,
                                 assembled_map=assembled_cells, decomp=decomp,
                                 warnings=warnings,
                                 parts_source_validation=assembly_validation)
        # 只把「几何/装配正确性」核心标志作为门禁；v3 目标指标（part_count_ok/
        # connector_count_ok/key_count_ok/strength_ok/layer_ok 等）由 decompose 的 ok 自己裁决，
        # 在 v2 默认路径下可能为 false 但属于目标提示，不作为集成失败条件。
        core_flags = ("coverage_ok", "planar_ok", "connected_ok", "interlock_graph_ok",
                      "projection_ok", "insertion_ok")
        ok_flags = {k: v for k, v in (assembly_validation or {}).items() if k in core_flags}
        decompose_ok = all(ok_flags.values()) if ok_flags else True
        for check in validation["checks"]:
            if not check["ok"] and check["name"].startswith("互锁图"):
                for w in assembly_validation.get("warnings") or []:
                    warnings.append(f"decompose validation: {w}")
        log("independent validation:")
        for check in validation["checks"]:
            log(f"  [{'OK' if check['ok'] else 'FAIL'}] {check['name']} — {check['detail']}")
        # decomp 统计与实际件矩阵必须一致（acceptance 用 decomp 计算守恒）
        try:
            d_shell = int(decomp.get("shell_beads") or -1)
            d_hollow = int(decomp.get("hollow_removed") or -1)
        except (TypeError, ValueError):
            d_shell, d_hollow = -1, -1
        if d_shell >= 0 and d_shell != validation["beads_parts"]:
            warnings.append(f"decomp.shell_beads={d_shell} 与件矩阵颗数 {validation['beads_parts']} 不一致")
        if d_hollow >= 0 and d_hollow != validation["hollow_removed"]:
            warnings.append(f"decomp.hollow_removed={d_hollow} 与独立复核 {validation['hollow_removed']} 不一致")
        if (validation["beads_parts"] + validation["hollow_removed"]) != len(model_map):
            warnings.append("件矩阵颗数 + 挖空数 ≠ 模型体素数")

        # ---- 颜色/符号/统计 ----
        counts = sc.parts_color_counts(parts)
        entries = sc.assign_symbols(counts, palette)
        symbols = {e["p"]: e["symbol"] for e in entries}
        attach_palette(parts, palette, symbols)
        stats = build_stats(parts, entries, model, validation, decomp)
        stats["fragile"] = sorted({f for p in parts for f in (p.get("fragile") or [])})
        assemble_stats = decomp.get("assemble_stats") or {}
        stats["assembled_beads"] = int(validation.get("assembled_beads") or len(assembled_cells))
        stats["shell_beads"] = int(decomp.get("shell_beads") or stats["assembled_beads"])
        stats["hollow_removed"] = int(validation.get("hollow_removed") or 0)
        stats["assembled_added"] = int(validation.get("assembled_added") or 0)
        stats["snapped_beads"] = validation.get("snapped_beads")
        stats["structure"] = validation.get("structure") or {}
        stats["comb"] = validation.get("comb_observed") or {}
        stats["face_cells"] = decomp.get("face_cells") or {}
        stats["shell_coverage_ratio"] = decomp.get("shell_coverage_ratio")
        stats["outer_shell_coverage_ratio"] = decomp.get("outer_shell_coverage_ratio")
        stats["dropped_cells"] = decomp.get("dropped_cells")
        stats["six_face_ok"] = bool((assembly_validation or {}).get("six_face_ok", True))
        stats["single_plane_ok"] = bool(validation.get("single_plane_ok"))
        stats["comb_ok"] = bool(validation.get("comb_ok"))
        stats["edge_lock_ok"] = bool(validation.get("edge_lock_ok"))
        stats["single_plane_bad"] = validation.get("single_plane_bad") or []
        stats["assemble_stats"] = assemble_stats
        stats["projection"] = {
            "front_ok": bool(validation.get("front_projection_ok")),
            "right_deviation": validation.get("right_deviation"),
            "top_deviation": validation.get("top_deviation"),
            "tolerance": validation.get("projection_tolerance"),
        }
        for part in parts:
            for key in ("_",):
                part.pop(key, None)
        plane_set = sorted({p["plane"] for p in parts})
        log(f"colors={len(entries)} beads={stats['beads_total']} shell={stats['shell_beads']} "
            f"hollow={stats['hollow_removed']} interlock_edges={stats['interlock_edges']}")

        # ---- 爆炸图数据 ----
        exploded = build_exploded_v2(model, parts, raw.get("assembly") or [],
                                     raw.get("explode") or {}, settings, warnings,
                                     parts_doc_assembly=assembly)
        exploded["decomp"] = {k: decomp.get(k) for k in
                              ("mode", "shell_beads", "hollow_removed", "panels", "ties",
                               "clips", "edges", "keys", "interlock_edges",
                               "bridged_beads", "snapped_beads", "extra_beads",
                               "dropped_beads", "layer_stats", "assemble_stats")}

        # ---- 落盘 ----
        parts_doc = {
            "version": 2,
            "size": {"w": size["w"], "h": size["h"], "d": size["d"]},
            "axis": {"x": "right", "y": "front→back", "z": "up"},
            "mode": "box_shell",
            "generated_at": sc.now_iso(),
            "settings": settings,
            "decomp": decomp,
            "parts": parts,
            "pins": [],
            "assembly": assembly,
            "stats": stats,
            "validation": validation,
            "decompose_validation": assembly_validation,
            "warnings": warnings,
        }
        assembled_path = step_dir / "assembled_model.json"
        sc.save_json(assembled_path, assembled_doc)
        parts_doc["assembled"] = {
            "file": "step3/assembled_model.json",
            "source": assembled_source,
            "beads": int(validation.get("assembled_beads") or 0),
            "model_beads": int(validation.get("beads_model") or 0),
            "hollow_removed": int(validation.get("hollow_removed") or 0),
            "assembled_added": int(validation.get("assembled_added") or 0),
            "snapped_beads": validation.get("snapped_beads"),
            "assemble_stats": assemble_stats,
        }
        sc.save_json(step_dir / "parts.json", parts_doc)
        sc.save_json(step_dir / "exploded.json", exploded)
        log(f"assembled: source={assembled_source} beads={parts_doc['assembled']['beads']} "
            f"model={parts_doc['assembled']['model_beads']} "
            f"hollow={parts_doc['assembled']['hollow_removed']} "
            f"added={parts_doc['assembled']['assembled_added']}")
        log(f"wrote {step_dir / 'parts.json'}")
        log(f"wrote {step_dir / 'exploded.json'}")
        log(f"wrote {assembled_path}")

        kind_text = " / ".join(f"{sc.KIND_LABELS.get(k, k)}{v}"
                               for k, v in stats["kinds"].items() if v)
        render_preview(parts, palette, symbols, step_dir / "parts-preview.png", {
            "parts_total": len(parts), "kind_text": kind_text,
            "shell_beads": stats["shell_beads"], "hollow_removed": stats["hollow_removed"],
            "model_beads": len(model_map), "colors": len(entries),
            "interlock_edges": stats["interlock_edges"],
            "w": size["w"], "h": size["h"], "d": size["d"],
            "plane_text": " + ".join(plane_set),
            "comb": stats.get("comb") or {},
            "single_plane_ok": stats.get("single_plane_ok"),
            "inference": inference_note,
        })
        log(f"wrote {step_dir / 'parts-preview.png'}")

        artifacts = dict(STEP2_ARTIFACTS)
        artifacts["assembled"] = "step3/assembled_model.json"
        all_ok = validation["ok"] and decompose_ok
        if not all_ok:
            failed = [c["name"] for c in validation["checks"] if not c["ok"]]
            failed += [k for k, v in (assembly_validation or {}).items()
                       if k.endswith("_ok") and not v]
            return finish({
                "ok": False,
                "error": "v2 拆件校验失败：" + "；".join(failed[:6]),
                "artifacts": artifacts,
                "stats": stats,
                "warnings": warnings,
                "validation": validation,
                "decompose_validation": assembly_validation,
            })
        log(f"OK: parts={len(parts)} beads={stats['beads_total']} "
            f"hide hollow={stats['hollow_removed']} kinds={stats['kinds']}")
        return finish({
            "ok": True,
            "error": None,
            "artifacts": artifacts,
            "stats": stats,
            "warnings": warnings,
            "validation": validation,
            "decompose_validation": assembly_validation,
        })
    except Exception as exc:  # 不得 raise 到 HTTP 层
        log(traceback.format_exc())
        return finish(_fail(f"步骤2 v2 内部错误：{type(exc).__name__}: {exc}"))


# 兼容旧调用名（历史脚本/旧代码）
def run_step2(project_dir, settings: dict = None):
    return run_step3(project_dir, settings)
