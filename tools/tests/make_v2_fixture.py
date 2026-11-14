"""生成 v2 盒式壳体拆件风格 fixture（CONTRACT §3.5a），供 Blender 连接器 v2 支持自测。

产物（默认 tools/evidence/sample_v2_box_shell/）：
- model.json    10×8×6（w×h×d）壳体：6 面各 1 格厚 + 1 根沿 Y 的贯穿锁条（tie），292 体素、6 色
- parts.json    6 块面板（XZ×2 / YZ×2 / XY×2）+ 1 根 YROD 锁条，含 v2 字段 kind/insert_dir/interlocks
- exploded.json 三维 offset：前后 ±Y、左右 ±X、上下 ±Z、锁条沿 -Y 拉更远（x/y/z 三轴都出现）
- fixture_info.json 期望值（尺寸/planes/体素数/offset 轴向），供测试断言

坐标映射遵循 CONTRACT §3.5a（全局唯一）：
    XZ  world=(ox+col, oy,     oz-row)     YZ  world=(ox,     oy+col, oz-row)
    XY  world=(ox+col, oy+row, oz)         YROD world=(ox,    oy+col, oz)

说明：这是**渲染连接器自测 fixture**，不是 step2 算法产物；它保证 parts 覆盖 = model 体素
（一格不重不漏、颜色一致），用于验证 Blender 渲染的 plane 映射 / 颜色解析 / 三维爆炸位移。
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]          # <repo>
DEFAULT_OUT = ROOT / "tools" / "evidence" / "sample_v2_box_shell"

W, H, D = 10, 8, 6  # 宽(x) × 高(z) × 深(y)

PALETTE = [
    {"code": "F20", "hex": "#CD9391"},   # 正面
    {"code": "G17", "hex": "#78524B"},   # 背面
    {"code": "F10", "hex": "#8A4526"},   # 左面 / 底面
    {"code": "G9", "hex": "#E6B483"},    # 右面
    {"code": "H7", "hex": "#000000"},    # 锁条（纯黑，顺带覆盖黑色号渲染路径）
    {"code": "A20", "hex": "#FFD568"},   # 顶面
]

TIE_X, TIE_Z = 5, 3   # 贯穿锁条所在 (x, z)，沿 Y 贯穿 y=0..D-1
TIE_P = 4             # 锁条颜色 = palette[4] 纯黑，模型对应格同色（保证覆盖颜色一致）


def _xz_part(part_id, y, color_p, origin_z, name, note):
    """XZ 面板：cols=W, rows=H, world=(x, y, z)，z=H-1-row；锁条所在列挖空（归 tie）。"""
    grid = []
    for row in range(H):
        z = H - 1 - row
        line = []
        for x in range(W):
            if (TIE_X, TIE_Z) == (x, z):
                line.append(-1)  # 该格归贯穿锁条
            else:
                line.append(color_p)
        grid.append(line)
    return {
        "id": part_id, "name": name, "plane": "XZ", "normal": "Y", "layer": y,
        "kind": "panel", "qty": 1, "cols": W, "rows": H, "grid": grid,
        "origin": [0, y, origin_z], "insert_dir": [0, -1 if y == 0 else 1, 0],
        "assembleOrder": 1 if y == 0 else 2, "holes": [], "fragile": [], "interlocks": [],
        "note": note,
    }


def _yz_part(part_id, x, origin_y, origin_z, color_p, name, note):
    """YZ 面板：cols=D-2（y=1..D-2）, rows=H, world=(x, 1+col, H-1-row)。"""
    cols = D - 2
    grid = []
    for row in range(H):
        z = H - 1 - row
        grid.append([color_p if 0 <= z < H else -1 for _ in range(cols)])
    return {
        "id": part_id, "name": name, "plane": "YZ", "normal": "X", "layer": x,
        "kind": "panel", "qty": 1, "cols": cols, "rows": H, "grid": grid,
        "origin": [x, origin_y, origin_z],
        "insert_dir": [-1 if x == 0 else 1, 0, 0],
        "assembleOrder": 3, "holes": [], "fragile": [], "interlocks": [], "note": note,
    }


def _xy_part(part_id, z, color_p, name, note):
    """XY 面板：cols=W-2（x=1..W-2）, rows=D-2（y=1..D-2）, world=(1+col, 1+row, z)。"""
    cols, rows = W - 2, D - 2
    grid = [[color_p for _ in range(cols)] for _ in range(rows)]
    return {
        "id": part_id, "name": name, "plane": "XY", "normal": "Z", "layer": z,
        "kind": "panel", "qty": 1, "cols": cols, "rows": rows, "grid": grid,
        "origin": [1, 1, z],
        "insert_dir": [0, 0, 1 if z == H - 1 else -1],
        "assembleOrder": 4, "holes": [], "fragile": [], "interlocks": [], "note": note,
    }


def _tie_part():
    """YROD 贯穿锁条：沿 Y 的 1×D 棒，world=(TIE_X, 0+col, TIE_Z)。"""
    return {
        "id": "T1", "name": "贯穿锁条（沿 Y）", "plane": "YROD", "normal": "Y", "layer": None,
        "kind": "tie", "qty": 1, "cols": D, "rows": 1, "grid": [[TIE_P] * D],
        "origin": [TIE_X, 0, TIE_Z], "insert_dir": [0, -1, 0],
        "assembleOrder": 0, "holes": [], "fragile": [], "interlocks": [], "note": "先穿入",
    }


def _attach_palette(part, palettes):
    counts = {}
    for row in part["grid"]:
        for value in row:
            if isinstance(value, int) and value >= 0:
                counts[value] = counts.get(value, 0) + 1
    local = []
    for index, (p, count) in enumerate(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))):
        entry = PALETTE[p]
        local.append({
            "code": entry["code"], "hex": entry["hex"], "symbol": chr(65 + index),
            "count": count, "p": int(p),
        })
    part["localPalette"] = local
    return part


def build_model(parts_doc):
    occupied = {}
    for part in parts_doc["parts"]:
        from part_geometry import cell_world  # 与渲染器共用同一映射，避免 fixture 自己再猜
        for row_i, row in enumerate(part["grid"]):
            for col_i, value in enumerate(row):
                if value is None or int(value) < 0:
                    continue
                world = cell_world(part, row_i, col_i)
                if world in occupied:
                    raise ValueError(f"fixture 内部重叠格: {world}（{part['id']}）")
                occupied[world] = int(value)
    if len(occupied) != 292:
        raise ValueError(f"fixture 体素数异常: {len(occupied)} != 292")
    voxels = [[x, y, z, p] for (x, y, z), p in sorted(occupied.items(), key=lambda kv: (kv[0][2], kv[0][1], kv[0][0]))]
    front = [[-1] * W for _ in range(H)]
    for x, y, z, p in voxels:
        row = H - 1 - z
        if front[row][x] == -1:
            front[row][x] = p
    by_color = {}
    for _x, _y, _z, p in voxels:
        by_color[p] = by_color.get(p, 0) + 1
    return {
        "version": 1,
        "size": {"w": W, "h": H, "d": D},
        "axis": {"x": "right", "y": "front→back", "z": "up"},
        "grid": {"max_grid": max(W, H), "mode": "box_shell", "depth": D},
        "palette": PALETTE,
        "voxels": voxels,
        "front": front,
        "stats": {
            "beads_total": len(voxels),
            "colors_used": len(by_color),
            "by_color": [
                {"code": PALETTE[p]["code"], "hex": PALETTE[p]["hex"], "count": by_color[p]}
                for p in sorted(by_color, key=lambda k: -by_color[k])
            ],
            "grid": {"w": W, "h": H},
            "depth": D,
            "boards_estimate": 1,
            "bead_mm": 5.0,
        },
        "warnings": [],
    }


def build_parts():
    parts = [
        _xz_part("P01", 0, 0, H - 1, "正面主板(y=0)", "F(-Y) 面，XZ 平面"),
        _xz_part("P02", D - 1, 1, H - 1, "背面主板(y=d-1)", "B(+Y) 面，XZ 平面"),
        _yz_part("P03", 0, 1, H - 1, 2, "左侧板(x=0)", "L(-X) 面，YZ 平面"),
        _yz_part("P04", W - 1, 1, H - 1, 3, "右侧板(x=w-1)", "R(+X) 面，YZ 平面"),
        _xy_part("P05", H - 1, 5, "顶板(z=h-1)", "T(+Z) 面，XY 平面（上=前脸）"),
        _xy_part("P06", 0, 2, "底板(z=0)", "D(-Z) 面，XY 平面（上=前脸）"),
        _tie_part(),
    ]
    parts = [_attach_palette(part, PALETTE) for part in parts]
    kinds = {}
    color_counts = {}
    for part in parts:
        kinds[part["kind"]] = kinds.get(part["kind"], 0) + 1
        for row in part["grid"]:
            for value in row:
                if isinstance(value, int) and value >= 0:
                    color_counts[value] = color_counts.get(value, 0) + 1
    by_color = [
        {"code": PALETTE[p]["code"], "hex": PALETTE[p]["hex"], "count": count}
        for p, count in sorted(color_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    return {
        "version": 1,
        "size": {"w": W, "h": H, "d": D},
        "decomp": {
            "mode": "box_shell", "hollow_removed": W * H * D - 292, "shell_beads": 292,
            "panels": kinds.get("panel", 0), "ties": kinds.get("tie", 0),
            "clips": 0, "edges": 0, "keys": 0, "interlock_edges": 0,
        },
        "parts": parts,
        "pins": [{"id": "T1", "cells": [[TIE_X, TIE_Z]], "length": D}],
        "stats": {
            "parts_total": len(parts),
            "plates_total": kinds.get("panel", 0),
            "beads_total": 292,
            "by_color": by_color,
            "fragile": [],
        },
        "warnings": [],
    }


def build_exploded():
    """三维爆炸位移：前后 ±Y、左右 ±X、上下 ±Z，锁条沿 -Y 拉更远。"""
    offsets = {
        "P01": [0.0, -9.0, 0.0],
        "P02": [0.0, 9.0, 0.0],
        "P03": [-9.0, 0.0, 0.0],
        "P04": [9.0, 0.0, 0.0],
        "P05": [0.0, 0.0, 9.0],
        "P06": [0.0, 0.0, -9.0],
        "T1": [0.0, -16.0, 0.0],
    }
    kinds = {"P01": "panel", "P02": "panel", "P03": "panel", "P04": "panel",
             "P05": "panel", "P06": "panel", "T1": "tie"}
    return {
        "version": 1,
        "units": "grid",
        "gap": 3.0,
        "parts": [
            {"id": pid, "kind": kinds[pid], "offset": offsets[pid],
             "order": (0 if pid == "T1" else 1)}
            for pid in offsets
        ],
        "camera": {"target": [W / 2.0, D / 2.0, H / 2.0], "distance": 100},
        "assembly": [
            {"step": 1, "text": "先把沿 Y 的贯穿锁条 T1 穿入", "parts": ["T1"], "dir": [0, 1, 0]},
            {"step": 2, "text": "扣上正面/背面主板", "parts": ["P01", "P02"], "dir": [0, 1, 0]},
            {"step": 3, "text": "左右侧板与顶底板收边", "parts": ["P03", "P04", "P05", "P06"], "dir": [1, 0, 0]},
        ],
        "warnings": [],
    }


def fixture_info(model, parts_doc):
    offsets = {item["id"]: item["offset"] for item in build_exploded()["parts"]}
    axes = []
    for index, name in enumerate(("x", "y", "z")):
        if any(abs(vec[index]) > 1e-9 for vec in offsets.values()):
            axes.append(name)
    return {
        "style": "v2 box_shell fixture（渲染连接器自测用，非 step2 产物）",
        "size": {"w": W, "h": H, "d": D},
        "model_voxels": len(model["voxels"]),
        "palette": [entry["code"] for entry in PALETTE],
        "parts_total": len(parts_doc["parts"]),
        "planes": sorted({part["plane"] for part in parts_doc["parts"]}),
        "kinds": sorted({part["kind"] for part in parts_doc["parts"]}),
        "offsets": offsets,
        "offset_axes": axes,
        "tie_column": {"x": TIE_X, "z": TIE_Z, "length": D},
        "expect": {
            "cells_total": 292,
            "render_views": ["front", "right", "top", "iso", "exploded"],
            "no_magenta": True,
            "exploded_offset_axes": ["x", "y", "z"],
        },
    }


def write_v2_fixtures(out_dir=None):
    out = Path(out_dir) if out_dir else DEFAULT_OUT
    out.mkdir(parents=True, exist_ok=True)
    # 让 fixture 生成器与渲染器共用同一份坐标映射实现
    import sys
    blender_dir = Path(__file__).resolve().parents[1] / "blender"
    if str(blender_dir) not in sys.path:
        sys.path.insert(0, str(blender_dir))

    parts_doc = build_parts()
    model = build_model(parts_doc)
    exploded = build_exploded()
    info = fixture_info(model, parts_doc)
    (out / "model.json").write_text(json.dumps(model, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "parts.json").write_text(json.dumps(parts_doc, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "exploded.json").write_text(json.dumps(exploded, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "fixture_info.json").write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"out_dir": str(out), "model": model, "parts": parts_doc,
            "exploded": exploded, "info": info}


if __name__ == "__main__":
    result = write_v2_fixtures()
    print(json.dumps(result["info"], ensure_ascii=False, indent=2))
    print("written to:", result["out_dir"])
