"""生成连接器自测用的 8×6×4 样例（纯标准库，无 Pillow 依赖）。

产物（默认写到 tools/evidence/sample_8x6x4/）：
- model.json     契约 §3.4 结构；W=8 H=6 D=4，72 个体素，三种色号，含贯穿孔与异色异位标记
- parts.json     契约 §3.5 结构；4 片 XZ 层板（含挖孔）+ 1 根 YROD 贯穿销
- exploded.json  契约 §3.6 结构；层板沿 -Y 等距分离
- fixture 说明   fixture_info.json（尺寸/连通性/颗数统计，便于人工核对）

坐标约定：X 右 / Y 前脸→后脑 / Z 上；空格保留在目标尺寸内（测试 .vox SIZE 不被裁剪丢边）。
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]          # <root>
DEFAULT_OUT = ROOT / "tools" / "evidence" / "sample_8x6x4"

W, H, D = 8, 6, 4  # 宽 W(x) × 高 H(z) × 深 D(y)

PALETTE = [
    {"code": "E12", "hex": "#D5C0C5"},  # 主色
    {"code": "F11", "hex": "#C0392B"},  # 强调色（红）
    {"code": "E01", "hex": "#2E86C1"},  # 强调色（蓝）
]

# 正面剪影，行 = z 从高到低（z=5 顶 → z=0 底），列 = x 0..7
SILHOUETTE = [
    "..XXXX..",  # z=5
    ".XXXXXX.",  # z=4
    "XXXXXXXX",  # z=3
    "XXXXXXXX",  # z=2
    ".X.XX.X.",  # z=1
    ".X....X.",  # z=0
]
FRONT_LAYERS = (0, 1)      # 剪影
BACK_LAYERS = (2, 3)       # 只有中间 4×2 窗口
BACK_WINDOW = {"x": (2, 5), "z": (2, 3)}  # 闭区间

PIN_COLUMN = (2, 2)        # 贯穿销所在 (x, z)，所有 y 层都有 → 挖孔成 YROD
HOLES = [(3, 3), (4, 2)]   # 额外贯穿孔 (x, z)，用于验证读回/渲染时能看见孔


def build_model() -> dict:
    voxels = []
    occupied = set()

    def put(x, y, z, p):
        if (x, y, z) not in occupied:
            occupied.add((x, y, z))
            voxels.append([x, y, z, p])

    for y in range(D):
        for row, line in enumerate(SILHOUETTE):
            z = H - 1 - row
            for x, ch in enumerate(line):
                if ch != "X":
                    continue
                if y in BACK_LAYERS:
                    in_window = (BACK_WINDOW["x"][0] <= x <= BACK_WINDOW["x"][1]
                                 and BACK_WINDOW["z"][0] <= z <= BACK_WINDOW["z"][1])
                    if not in_window:
                        continue
                if (x, z) in HOLES:
                    continue
                p = 0
                # 正面两只眼睛（红）：y=0, z=4, x=2/5
                if y == 0 and z == 4 and x in (2, 5):
                    p = 1
                # 右下角异色豆（红）: (6,0,0)
                if y == 0 and z == 0 and x == 6:
                    p = 1
                # 后层左上角异色豆（蓝）: (2,3,3)
                if y == 3 and z == 3 and x == 2:
                    p = 2
                put(x, y, z, p)

    voxels.sort(key=lambda v: (v[2], v[1], v[0]))

    # 前视投影（H 行 × W 列；-1 为空）——契约 §3.4 的 front
    front = [[-1] * W for _ in range(H)]
    for x, y, z, p in voxels:
        # 沿 +Y 看：取最前面（y 最小）的体素颜色
        row = H - 1 - z
        if front[row][x] == -1:
            front[row][x] = p

    by_color = {}
    for x, y, z, p in voxels:
        by_color[p] = by_color.get(p, 0) + 1
    stats = {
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
    }
    return {
        "version": 1,
        "size": {"w": W, "h": H, "d": D},
        "axis": {"x": "right", "y": "front→back", "z": "up"},
        "grid": {"max_grid": max(W, H), "mode": "relief", "depth": D},
        "palette": PALETTE,
        "voxels": voxels,
        "front": front,
        "stats": stats,
        "warnings": [],
    }


def build_parts(model: dict) -> dict:
    """把模型按 y 层切成 XZ 板片，并把贯穿销所在列挖成 YROD 销件。"""
    occupied = {(v[0], v[1], v[2]): v[3] for v in model["voxels"]}
    pin = PIN_COLUMN
    pin_color = occupied.get((pin[0], 0, pin[1]), 0)

    parts = []
    for y in range(D):
        cells = {(x, z): p for (x, yy, z), p in occupied.items() if yy == y and (x, z) != pin}
        if not cells:
            continue
        # 与 server/pipeline/parts_build.attach_palette 一致：
        #   grid 值 = model.palette 的 0 起全局下标；localPalette = 按 count 降序的图例子集，
        #   每项带 symbol / count / p（p 回指 model.palette 全局下标）。
        counts = {}
        for p in cells.values():
            counts[p] = counts.get(p, 0) + 1
        local_palette = []
        for i, p in enumerate(sorted(counts, key=lambda k: (-counts[k], PALETTE[k]["code"]))):
            local_palette.append({
                "code": PALETTE[p]["code"],
                "hex": PALETTE[p]["hex"],
                "symbol": chr(65 + i),
                "count": counts[p],
                "p": int(p),
            })
        grid = []
        for row in range(H):
            z = H - 1 - row
            grid.append([cells[(x, z)] if (x, z) in cells else -1 for x in range(W)])
        parts.append({
            "id": f"P0{y + 1}",
            "name": f"前层 {y}（XZ）",
            "plane": "XZ",
            "normal": "Y",
            "layer": y,
            "qty": 1,
            "cols": W,
            "rows": H,
            "grid": grid,
            "localPalette": local_palette,
            "origin": [0, y, H - 1],
            "assembleOrder": y + 1,
            "holes": [list(h) for h in (HOLES + [pin]) if H - 1 - h[1] >= 0],
            "fragile": [],
            "note": "",
        })

    # YROD 贯穿销：沿 Y 的一列，world 位置 (pin.x, y=0..D-1, pin.z)
    pin_hex = PALETTE[pin_color]
    parts.append({
        "id": "N1",
        "name": "贯穿销 1",
        "plane": "YROD",
        "normal": "Y",
        "layer": None,
        "qty": 1,
        "cols": D,
        "rows": 1,
        "grid": [[pin_color] * D],  # grid 值 = model.palette 全局下标
        "localPalette": [{"code": pin_hex["code"], "hex": pin_hex["hex"], "symbol": "P",
                          "count": D, "p": int(pin_color)}],
        "origin": [pin[0], 0, pin[1]],
        "assembleOrder": 0,
        "holes": [],
        "fragile": [],
        "note": "先穿入",
    })

    beads = sum(1 for p in parts if p["plane"] != "YROD" for row in p["grid"] for c in row if c >= 0)
    beads += sum(1 for p in parts if p["plane"] == "YROD" for row in p["grid"] for c in row if c >= 0)
    stats = {
        "parts_total": len(parts),
        "beads_total": beads,
        "by_color": model["stats"]["by_color"],
        "fragile": [],
    }
    return {"version": 1, "size": model["size"], "parts": parts, "pins": [
        {"id": "N1", "cells": [[pin[0], pin[1]]], "length": D}
    ], "stats": stats, "warnings": []}


def build_exploded(parts: dict) -> dict:
    gap = 2.0
    entries = []
    plates = [p for p in parts["parts"] if p["plane"] == "XZ"]
    max_layer = max(p["layer"] for p in plates)
    for p in parts["parts"]:
        if p["plane"] == "XZ":
            offset = [0.0, -gap * (max_layer - p["layer"]), 0.0]
            entry = {"id": p["id"], "kind": "plate", "offset": offset, "order": p["layer"] + 1}
        else:
            entry = {"id": p["id"], "kind": "pin", "offset": [0.0, 0.0, 0.0], "order": 0}
        entries.append(entry)
    return {
        "version": 1,
        "units": "grid",
        "gap": gap,
        "parts": entries,
        "camera": {"target": [W / 2.0, D / 2.0, H / 2.0], "distance": 80},
        "assembly": [
            {"step": 1, "text": "先把贯穿销 N1 从后往前穿入", "parts": ["N1"]},
            {"step": 2, "text": "按层号由后向前叠入 P04 → P01", "parts": ["P04", "P01"]},
        ],
        "warnings": [],
    }


def write_fixtures(out_dir=None) -> dict:
    out = Path(out_dir) if out_dir else DEFAULT_OUT
    out.mkdir(parents=True, exist_ok=True)
    model = build_model()
    parts = build_parts(model)
    exploded = build_exploded(parts)
    (out / "model.json").write_text(json.dumps(model, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "parts.json").write_text(json.dumps(parts, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "exploded.json").write_text(json.dumps(exploded, ensure_ascii=False, indent=1), encoding="utf-8")
    info = {
        "size": {"w": W, "h": H, "d": D},
        "voxels": len(model["voxels"]),
        "preserved_empty_margin": True,
        "holes_through_y": HOLES + [PIN_COLUMN],
        "pin_column": list(PIN_COLUMN),
        "parts": len(parts["parts"]),
        "beads_total": parts["stats"]["beads_total"],
        "note": "自造样例：不是 pipeline 产物，仅用于连接器往返/渲染测试",
    }
    (out / "fixture_info.json").write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"out_dir": str(out), "model": model, "parts": parts, "exploded": exploded, "info": info}


if __name__ == "__main__":
    result = write_fixtures()
    print(json.dumps(result["info"], ensure_ascii=False, indent=2))
    print("written to:", result["out_dir"])
