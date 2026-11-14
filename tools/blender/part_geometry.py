"""parts.json / exploded.json → 世界整数格 + 爆炸显示位移（纯标准库，不依赖 bpy）。

供 `tools/blender/render_views.py`（Blender 子进程）与 `tools/tests/*`（普通 Python）
共用，保证「Blender 渲染」和「自测断言」用的是同一份坐标映射实现。

坐标契约（CONTRACT.md §3.5a「坐标映射（全局唯一）」）
-----------------------------------------------------
grid 值 `p` = `step1/model.json` 的 `palette` 全局下标（0 起，`-1` = 空格/孔位），
`localPalette` 只是图例（symbol/count，`p` 回指全局下标）。

::

    XZ   （法向 Y）：world = (ox+col,     oy,     oz-row)   origin=(x_min,  y_layer, z_max)
    YZ   （法向 X）：world = (ox,         oy+col, oz-row)   origin=(x_layer, y_min,   z_max)
    XY   （法向 Z）：world = (ox+col,     oy+row, oz)       origin=(x_min,  y_min,   z_layer)（行 0=y_min=最前）
    YROD （兼容 v1 沿 Y 销）：world = (ox, oy+col, oz)

行方向统一「从最上一行往下」= -Z（XZ/YZ）；XY 的行方向是 +Y（行 0 = y_min = 前脸）。
v2 的贯穿锁条（tie，沿 X/Y/Z）按契约用 XZ/YZ/XY 平面表达（1 格厚条），不引入新的 plane 名。

爆炸位移
--------
`exploded.json.parts[].offset` 是**三维向量**（单位=格，可为小数），渲染时 **x/y/z 三轴全部应用**，
只改显示坐标、不改几何数据。没有 `exploded.json` 时按零件平面法向给出确定性回退位移
（面板朝外、tie 拉更远），保证"缺文件也能看出分离"；回退位移的轴向与幅度都在
`part_offsets()` 返回值里可查。
"""

from __future__ import annotations

PLANE_SPECS = {
    # plane: (col_axis, row_axis, normal_axis_index, normal_name)
    "XZ": ((1, 0, 0), (0, 0, -1), 1, "Y"),
    "YZ": ((0, 1, 0), (0, 0, -1), 0, "X"),
    "XY": ((1, 0, 0), (0, 1, 0), 2, "Z"),
    "YROD": ((0, 1, 0), (0, 0, 0), 1, "Y"),
}

SUPPORTED_PLANES = tuple(PLANE_SPECS)

_COLOR_FALLBACK = "#FF00FF"  # 越界兜底色（肉眼可见的洋红，同时记诊断）


def plane_supported(plane) -> bool:
    return str(plane) in PLANE_SPECS


def part_plane_axes(plane):
    """返回 (col_axis, row_axis) 世界增量（三元组）。未知 plane 直接报错，不静默画错。"""
    spec = PLANE_SPECS.get(str(plane))
    if spec is None:
        raise ValueError(f"未知 plane: {plane!r}；支持 {SUPPORTED_PLANES}"
                         "（CONTRACT §3.5a：锁条用 XZ/YZ/XY 平面表达，无 XROD/ZROD）")
    return spec[0], spec[1]


def part_normal_axis(plane) -> int:
    """法向轴：X=0 / Y=1 / Z=2（YROD 按沿 Y 的棒，法向轴=1）。"""
    spec = PLANE_SPECS.get(str(plane))
    if spec is None:
        raise ValueError(f"未知 plane: {plane!r}；支持 {SUPPORTED_PLANES}")
    return spec[2]


def part_normal_name(plane) -> str:
    spec = PLANE_SPECS.get(str(plane))
    if spec is None:
        raise ValueError(f"未知 plane: {plane!r}；支持 {SUPPORTED_PLANES}")
    return spec[3]


def cell_world(part, row_i, col_i):
    """部件内 (row, col) -> 世界整数格（契约公式，见模块 docstring）。"""
    origin = [float(v) for v in (part.get("origin") or [0, 0, 0])[:3]]
    while len(origin) < 3:
        origin.append(0.0)
    col_axis, row_axis = part_plane_axes(part.get("plane", "XZ"))
    x = origin[0] + col_axis[0] * col_i + row_axis[0] * row_i
    y = origin[1] + col_axis[1] * col_i + row_axis[1] * row_i
    z = origin[2] + col_axis[2] * col_i + row_axis[2] * row_i
    return int(round(x)), int(round(y)), int(round(z))


def model_voxels(model):
    """契约 model -> [(x,y,z,hex)]；越界体素跳过（不应出现，调用方可先校验）。"""
    palette = model.get("palette") or []
    size = model.get("size") or {}
    width = int(size.get("w", 0))
    height = int(size.get("h", 0))
    depth = int(size.get("d", 0))
    out = []
    for item in model.get("voxels") or []:
        x, y, z, p = (int(item[0]), int(item[1]), int(item[2]), int(item[3]))
        if not (0 <= x < max(width, 1) and 0 <= y < max(depth, 1) and 0 <= z < max(height, 1)):
            continue
        color = str(palette[p].get("hex") or _COLOR_FALLBACK) if 0 <= p < len(palette) else _COLOR_FALLBACK
        out.append((x, y, z, color))
    return out


def model_color_map(model) -> dict:
    return {(x, y, z): color for x, y, z, color in model_voxels(model)}


def resolve_part_colors(parts_doc, model):
    """把 parts.json 逐格解析成 [(x, y, z, hex)]，并对照 model.json 校验颜色。

    取色规则：grid 值 p 优先按 `model.palette[p]`；超出 model palette 范围时回退 `localPalette[p]`
    （兼容 localPalette 下标式的旧数据），仍越界用品红兜底并记诊断。
    同时把每格颜色与 model.json 装配态对照（pin/tie 等"换色件"允许差异，按件记录）。

    返回 ``(resolved, diagnostics)``：
    - resolved = [(part, [(x,y,z,hex), ...]), ...]
    - diagnostics dict 含 grid_value_semantics / cells_total / fallback_parts_localpalette /
      out_of_range_cells / vs_model_color_mismatch / model_palette_colors
    """
    model_palette = [str(entry.get("hex") or "#000000") for entry in (model.get("palette") or [])]
    model_colors = model_color_map(model)
    diagnostics = {
        "grid_value_semantics": "model.palette index (globally, -1=empty)",
        "cells_total": 0,
        "fallback_parts_localpalette": [],
        "out_of_range_cells": [],
        "unsupported_planes": [],
        "vs_model_color_mismatch": {},
        "model_palette_colors": len(model_palette),
    }
    resolved = []
    for part in parts_doc.get("parts") or []:
        pid = part.get("id")
        plane = part.get("plane", "XZ")
        if not plane_supported(plane):
            diagnostics["unsupported_planes"].append({"id": pid, "plane": plane})
            raise ValueError(f"零件 {pid} 的 plane={plane!r} 不受支持；支持 {SUPPORTED_PLANES}")
        local_palette = part.get("localPalette") or []
        cells = []
        fallback = 0
        out_of_range = 0
        mismatch = 0
        for row_i, row in enumerate(part.get("grid") or []):
            for col_i, value in enumerate(row):
                if value is None or int(value) < 0:
                    continue
                p = int(value)
                if 0 <= p < len(model_palette):
                    color = model_palette[p]
                elif 0 <= p < len(local_palette):
                    color = str(local_palette[p].get("hex") or _COLOR_FALLBACK)
                    fallback += 1
                else:
                    color = _COLOR_FALLBACK
                    out_of_range += 1
                world = cell_world(part, row_i, col_i)
                cells.append((world[0], world[1], world[2], color))
                expected = model_colors.get(world)
                if expected is not None and expected.lower() != color.lower():
                    mismatch += 1
        diagnostics["cells_total"] += len(cells)
        if fallback:
            diagnostics["fallback_parts_localpalette"].append({"id": pid, "cells": fallback})
        if out_of_range:
            diagnostics["out_of_range_cells"].append({"id": pid, "cells": out_of_range})
        if mismatch:
            kind = part.get("kind")
            diagnostics["vs_model_color_mismatch"][pid] = {
                "mismatch": mismatch,
                "cells": len(cells),
                "plane": plane,
                "kind": kind,
                "note": "pin/tie 等换色件颜色来自挖孔层/条体主色，允许与 model 对应格不同",
            }
        resolved.append((part, cells))
    return resolved, diagnostics


def _offset_from_insert_dir(part, normal_axis):
    """从 v2 `insert_dir` 字段推断法向符号（支持 [0,-1,0] / "-Y" / {"axis":"Y","sign":-1}）。"""
    insert = part.get("insert_dir")
    if isinstance(insert, (list, tuple)) and len(insert) >= 3:
        value = float(insert[normal_axis])
        if value:
            return 1.0 if value > 0 else -1.0
    if isinstance(insert, str):
        text = insert.strip().upper()
        for name, axis in (("X", 0), ("Y", 1), ("Z", 2)):
            if axis == normal_axis and name in text:
                return -1.0 if "-" in text else 1.0
    if isinstance(insert, dict):
        try:
            if int(insert.get("axis", -1)) == normal_axis:
                return 1.0 if float(insert.get("sign", 1)) >= 0 else -1.0
        except (TypeError, ValueError):
            pass
    return 0.0


def part_offsets(parts_doc, exploded_doc=None, gap=2.0) -> dict:
    """每件爆炸显示位移 {id: [dx, dy, dz]}（三维、可为小数）。

    优先用 exploded.json 的 per-part offset（v2：三维向量，x/y/z 全向应用）。
    缺失 exploded.json 时给出确定性回退：沿该件平面法向朝外（左右/上下/前后成对分开），
    tie/kind=="tie" 拉得更远（物理上锁条需要抽出来），多层同平面按法向坐标排序递增。
    """
    offsets = {}
    if exploded_doc:
        for item in exploded_doc.get("parts") or []:
            pid = item.get("id")
            raw = item.get("offset") or [0.0, 0.0, 0.0]
            values = [float(raw[i]) if i < len(raw) else 0.0 for i in range(3)]
            offsets[pid] = values
        return offsets

    owners = list((parts_doc or {}).get("parts") or [])
    # 每个 plane 内按法向坐标排序，用于决定分离层级与方向（法向坐标小的一侧朝负方向拉）
    by_plane = {}
    for part in owners:
        by_plane.setdefault(part.get("plane", "XZ"), []).append(part)
    for plane, group in by_plane.items():
        normal_axis = part_normal_axis(plane)
        entries = []
        for part in group:
            origin = list(part.get("origin") or [0, 0, 0]) + [0, 0, 0]
            entries.append((float(origin[normal_axis]), part))
        entries.sort(key=lambda item: (item[0], str(item[1].get("id"))))
        count = max(len(entries), 1)
        for rank, (coord, part) in enumerate(entries):
            sign = _offset_from_insert_dir(part, normal_axis)
            if sign == 0.0:
                sign = -1.0 if rank < count / 2.0 else 1.0
            base = gap * (1.0 + rank)
            if str(part.get("kind") or "") == "tie":
                # 物理上锁条要先抽出来，回退位移比同组面板更远（≥ 2*count*gap）
                base = gap * (2.0 + count + rank)
            vector = [0.0, 0.0, 0.0]
            vector[normal_axis] = sign * base
            offsets[part.get("id")] = vector
    return offsets


def exploded_voxels(parts_doc, exploded_doc=None, gap=2.0, resolved=None):
    """零件 + 爆炸显示位移 -> [(x, y, z, hex)]（坐标可为浮点）。

    位移只加到渲染坐标上；`resolved` 传入 `resolve_part_colors()` 的结果可复用颜色解析。
    """
    offsets = part_offsets(parts_doc, exploded_doc, gap=gap)
    if resolved is None:
        resolved = [(part, []) for part in ((parts_doc or {}).get("parts") or [])]
    out = []
    for part, cells in resolved:
        offset = offsets.get(part.get("id"), [0.0, 0.0, 0.0])
        for x, y, z, color in cells:
            out.append((x + offset[0], y + offset[1], z + offset[2], color))
    return out


def offset_axes(offsets: dict) -> list:
    """返回实际出现非零位移的轴名列表（用于报告/断言"三维分离"）。"""
    axes = []
    names = ("x", "y", "z")
    for index, name in enumerate(names):
        if any(abs(vector[index]) > 1e-9 for vector in offsets.values()):
            axes.append(name)
    return axes


def plane_coverage(parts_doc) -> dict:
    counts = {}
    for part in (parts_doc or {}).get("parts") or []:
        plane = str(part.get("plane", "XZ"))
        counts[plane] = counts.get(plane, 0) + 1
    return counts


def verify_partition(parts_doc, model) -> dict:
    """校验 parts 覆盖 = model 体素（一格不重不漏、颜色一致），供 fixture/真实数据自测。"""
    model_colors = model_color_map(model)
    used = {}
    duplicates = []
    for part, cells in resolve_part_colors(parts_doc, model)[0]:
        for x, y, z, color in cells:
            key = (x, y, z)
            if key in used:
                duplicates.append(key)
            used[key] = color
    missing = sorted(set(model_colors) - set(used))
    extra = sorted(set(used) - set(model_colors))
    color_mismatch = sorted(key for key in set(used) & set(model_colors)
                            if used[key].lower() != model_colors[key].lower())
    return {
        "ok": not duplicates and not missing and not extra and not color_mismatch,
        "model_voxels": len(model_colors),
        "part_cells": len(used),
        "duplicates": len(duplicates),
        "duplicate_sample": duplicates[:5],
        "missing": len(missing),
        "missing_sample": missing[:5],
        "extra": len(extra),
        "extra_sample": extra[:5],
        "color_mismatch": len(color_mismatch),
        "color_mismatch_sample": color_mismatch[:5],
    }
