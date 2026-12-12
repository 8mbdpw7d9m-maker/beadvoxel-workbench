#!/usr/bin/env python3
"""生成步骤 2/3/4 自测用的 fixture 模型（契约 3.4 格式）。

fixture 角色：20×18×4 格、6 色、带眼睛/腮红/发夹小特征，四层都有
「核心实心区」，保证存在全深度列可以打贯穿销。

用法（需要 Pillow/numpy 的 runtime python）：
    python3 data/fixtures/build_fixture.py
输出：data/fixtures/fixture-model.json
"""

from __future__ import annotations

import json
from pathlib import Path

W, H, D = 20, 18, 4

# 6 个颜色（MARD 风格色号；仅 fixture 用，真实项目色号来自 palette.json）
PALETTE = [
    ("F4", "#DC3A2E"),   # 0 主体红
    ("E12", "#F3B6C8"),  # 1 粉发
    ("G18", "#F4D8B8"),  # 2 肤色
    ("H5", "#3B3438"),   # 3 深色（眼睛/裤子/鞋）
    ("A10", "#F28A2E"),  # 4 橙色（发夹/裙摆点缀）
    ("F2", "#FBE0E4"),   # 5 浅粉（腮红/高光）
]
P = {code: i for i, (code, _hex) in enumerate(PALETTE)}


def rect(cells, layer, code, x0, x1, z0, z1):
    """在 layer 层画一个实心矩形（x0..x1, z0..z1 都是闭区间整数）。"""
    for x in range(x0, x1 + 1):
        for z in range(z0, z1 + 1):
            cells[(x, layer, z)] = P[code]


def hole(cells, layer, x, z):
    cells.pop((x, layer, z), None)


def build_layers():
    cells = {}

    # ---- y=0 前脸层：最完整，含五官/发夹 ----
    rect(cells, 0, "E12", 5, 14, 17, 17)   # 头顶发
    rect(cells, 0, "E12", 4, 15, 12, 16)   # 头发主体
    rect(cells, 0, "A10", 13, 15, 16, 16)  # 橙色发夹（右上）
    rect(cells, 0, "G18", 6, 13, 11, 15)   # 脸
    rect(cells, 0, "H5", 7, 7, 13, 13)     # 左眼
    rect(cells, 0, "H5", 12, 12, 13, 13)   # 右眼
    rect(cells, 0, "F2", 6, 6, 12, 12)     # 左腮红
    rect(cells, 0, "F2", 13, 13, 12, 12)   # 右腮红
    rect(cells, 0, "G18", 6, 13, 11, 15)   # 脸（覆盖发夹以下）
    for x, z in ((7, 13), (12, 13)):       # 重新点上眼睛
        cells[(x, 0, z)] = P["H5"]
    rect(cells, 0, "E12", 4, 5, 10, 11)    # 左侧发尾
    rect(cells, 0, "E12", 14, 15, 10, 11)  # 右侧发尾
    rect(cells, 0, "F4", 5, 14, 7, 10)     # 上衣
    rect(cells, 0, "F4", 4, 5, 8, 9)       # 左臂
    rect(cells, 0, "F4", 14, 15, 8, 9)     # 右臂
    rect(cells, 0, "A10", 8, 11, 7, 7)     # 腰带点缀
    rect(cells, 0, "F4", 5, 14, 5, 6)      # 裙摆
    rect(cells, 0, "A10", 6, 13, 4, 4)     # 裙摆橙边
    rect(cells, 0, "H5", 7, 8, 1, 3)       # 左腿
    rect(cells, 0, "H5", 11, 12, 1, 3)     # 右腿
    rect(cells, 0, "H5", 7, 8, 0, 0)       # 左鞋
    rect(cells, 0, "H5", 11, 12, 0, 0)     # 右鞋

    # ---- y=1 第二层：轮廓略简（无五官），颜色简化成主色 ----
    rect(cells, 1, "E12", 4, 15, 11, 17)   # 后脑头发
    rect(cells, 1, "G18", 6, 13, 11, 15)   # 脸（无眼）
    rect(cells, 1, "E12", 4, 5, 10, 11)
    rect(cells, 1, "E12", 14, 15, 10, 11)
    rect(cells, 1, "F4", 5, 14, 7, 10)
    rect(cells, 1, "F4", 4, 5, 8, 9)
    rect(cells, 1, "F4", 14, 15, 8, 9)
    rect(cells, 1, "F4", 5, 14, 4, 6)
    rect(cells, 1, "H5", 7, 8, 1, 3)
    rect(cells, 1, "H5", 11, 12, 1, 3)

    # ---- y=2 第三层：缩小到核心（头 + 躯干 + 两腿，层内多个连通分量）----
    rect(cells, 2, "E12", 6, 13, 11, 16)   # 后脑
    rect(cells, 2, "F4", 5, 14, 6, 10)     # 后躯干
    rect(cells, 2, "H5", 7, 8, 1, 3)       # 左后腿
    rect(cells, 2, "H5", 11, 12, 1, 3)     # 右后腿

    # ---- y=3 最后一层：更小两块（层内两个连通分量）----
    rect(cells, 3, "E12", 7, 12, 12, 15)   # 后脑小片
    rect(cells, 3, "F4", 6, 13, 7, 9)      # 后躯干小片

    return cells


def main():
    cells = build_layers()
    voxels = []
    for (x, y, z), p in sorted(cells.items(), key=lambda kv: (kv[0][1], kv[0][2], kv[0][0])):
        voxels.append([x, y, z, p])

    # 前视投影：每个 (x,z) 取最小 y 的颜色
    front_best = {}
    for (x, y, z), p in cells.items():
        key = (x, z)
        if key not in front_best or y < front_best[key][0]:
            front_best[key] = (y, p)
    front = [[-1] * W for _ in range(H)]
    for (x, z), (_y, p) in front_best.items():
        front[H - 1 - z][x] = p

    counts = {}
    for _xyz, p in cells.items():
        counts[p] = counts.get(p, 0) + 1
    by_color = []
    for p, cnt in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
        code, hexv = PALETTE[p]
        by_color.append({"code": code, "hex": hexv, "count": cnt})

    palette = [{"code": code, "hex": hexv} for code, hexv in PALETTE]

    # 全深度列检查（夹层 fixture 设计目标：存在贯穿列）
    full = []
    for x in range(W):
        for z in range(H):
            if all((x, y, z) in cells for y in range(D)):
                full.append([x, z])

    model = {
        "version": 1,
        "size": {"w": W, "h": H, "d": D},
        "axis": {"x": "right", "y": "front→back", "z": "up"},
        "grid": {"max_grid": 29, "mode": "relief", "depth": D, "source": "fixture"},
        "palette": palette,
        "voxels": voxels,
        "front": front,
        "stats": {
            "beads_total": len(voxels),
            "colors_used": len(counts),
            "by_color": by_color,
            "grid": {"w": W, "h": H},
            "depth": D,
            "boards_estimate": 1,
            "bead_mm": 5.0,
            "full_depth_columns": len(full),
        },
        "source": {"image": "fixture", "cropped": {"x": 0, "y": 0, "w": W, "h": H}},
        "warnings": [],
    }
    out = Path(__file__).resolve().parent / "fixture-model.json"
    out.write_text(json.dumps(model, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {out}")
    print(f"voxels={len(voxels)} colors={len(counts)} full_depth_columns={len(full)}")
    print("by_color=" + ", ".join(f'{c["code"]}:{c["count"]}' for c in by_color))


if __name__ == "__main__":
    main()
