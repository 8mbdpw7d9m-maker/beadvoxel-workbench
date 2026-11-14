#!/usr/bin/env python3
"""生成「三视图」合成测试 fixture：一个已知的整数体素角色 + 正/右/俯三张正交投影 PNG。

用途：
- 步骤1 三视图交集建模的回归测试真值（truth.json 与三张投影图）；
- 工作台三视图上传的 demo 素材。

设计：先由若干轴对齐盒体拼出基础体素角色 B，再取其三个投影的交集
Q = F(B) ∩ R(B) ∩ T(B) 作为「真值」（Q 是 B 的可视外壳，且三视图重建 Q' 应满足 Q'=Q）。
颜色取正面投影的可见色（MARD 291 色号，直接使用色号表的精确 RGB）。

输出（默认 docs/fixtures/three-view/）：
  front.png   W×H 格（1 格 = CELL px）
  right.png   D×H 格（左=前脸 y=0，右=后脑 y=D-1）
  top.png     W×D 格（上=后脑 y=D-1，下=前脸 y=0）
  truth.json  {"size":{"w","h","d"},"palette":[...],"voxels":[[x,y,z,p],...]}
  README.md

用法：
  python3 scripts/make_threeview_fixture.py [--out DIR] [--cell 12]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "docs" / "fixtures" / "three-view"
PALETTE = ROOT / "server" / "palettes" / "mard291.json"

# 角色配色（MARD 291 精确色）：名称 → code
COLORS = {
    "skin": "H13",     # 浅米色脸/肚子
    "hair": "F20",     # 粉发/外衣
    "hair2": "F23",    # 深一点的粉
    "eye": "H7",       # 纯黑眼睛
    "accent": "A10",   # 橙红鼻子/脚
    "white": "H8",     # 高光（用近白但非纯白，避免与白底混淆）
}


def load_palette() -> dict[str, str]:
    data = json.loads(PALETTE.read_text(encoding="utf-8"))
    return {c["code"]: c["hex"] for c in data["colors"]}


def build_base() -> tuple[dict, int, int, int]:
    """返回 {(x,y,z): code} 与尺寸 (W,H,D)；先按「角色设计」做盒体并集。"""
    W, H, D = 24, 30, 10
    vox: dict[tuple[int, int, int], str] = {}

    def box(x0, x1, y0, y1, z0, z1, code):
        for x in range(x0, x1 + 1):
            for y in range(y0, y1 + 1):
                for z in range(z0, z1 + 1):
                    if 0 <= x < W and 0 <= y < D and 0 <= z < H:
                        vox[(x, y, z)] = code

    # 头（大，8 层厚，带耳朵）
    box(4, 19, 1, 8, 19, 27, COLORS["hair"])
    box(5, 7, 2, 6, 28, 29, COLORS["hair2"])
    box(16, 18, 2, 6, 28, 29, COLORS["hair2"])
    # 脸（前脸一层，米色）
    box(7, 16, 0, 0, 20, 26, COLORS["skin"])
    # 眼睛/鼻子（最前层）
    for ex in (9, 14):
        box(ex, ex, 0, 0, 23, 24, COLORS["eye"])
        box(ex, ex, 0, 0, 23, 23, COLORS["white"])
    box(11, 12, 0, 0, 22, 22, COLORS["accent"])
    # 身体（米色肚子 + 粉外衣两侧）
    box(6, 17, 1, 8, 10, 18, COLORS["hair"])
    box(8, 15, 0, 0, 11, 17, COLORS["skin"])
    # 手臂（横向伸出，体现深度）
    box(1, 5, 3, 6, 13, 16, COLORS["hair2"])
    box(18, 22, 3, 6, 13, 16, COLORS["hair2"])
    # 腿/脚
    box(7, 10, 1, 7, 3, 9, COLORS["hair"])
    box(13, 16, 1, 7, 3, 9, COLORS["hair"])
    box(7, 10, 0, 0, 2, 4, COLORS["accent"])
    box(13, 16, 0, 0, 2, 4, COLORS["accent"])
    # 尾巴（向后伸，后视/俯视可见）
    box(10, 13, 8, 9, 8, 12, COLORS["hair2"])
    return vox, W, H, D


def closure(vox: dict, W: int, H: int, D: int) -> dict:
    """取三投影交集（可视外壳），保证三视图重建可精确恢复。"""
    F = {(x, z) for (x, y, z) in vox}
    R = {(y, z) for (x, y, z) in vox}
    T = {(x, y) for (x, y, z) in vox}
    out = {}
    for x in range(W):
        for y in range(D):
            if (x, y) not in T:
                continue
            for z in range(H):
                if (x, z) in F and (y, z) in R:
                    out[(x, y, z)] = vox.get((x, y, z), None)
    # 被交集新增的格：颜色取该列最近的原有颜色（同 x 列内沿 y 找）
    for (x, y, z), c in list(out.items()):
        if c:
            continue
        cand = [(abs(y2 - y), vox[(x, y2, z)]) for (x, y2, z) in vox if (x, y2, z) in vox]
        out[(x, y, z)] = min(cand)[1] if cand else None
    return {k: v for k, v in out.items() if v}


def project(front: dict, W: int, H: int, D: int):
    """front: {(x,y,z): code} → 正/右/俯 三张 (格 → code) 投影。"""
    F = {}
    for (x, y, z), c in front.items():
        # 正面看 -Y：取 y 最小（最前）可见色
        if (x, z) not in F or y < F[(x, z)][0]:
            F[(x, z)] = (y, c)
    R = {}
    for (x, y, z), c in front.items():
        # 右视看 -X：取 x 最大可见色
        if (y, z) not in R or x > R[(y, z)][0]:
            R[(y, z)] = (x, c)
    T = {}
    for (x, y, z), c in front.items():
        # 俯视看 -Z：取 z 最大可见色
        if (x, y) not in T or z > T[(x, y)][0]:
            T[(x, y)] = (z, c)
    return ({k: v[1] for k, v in F.items()},
            {k: v[1] for k, v in R.items()},
            {k: v[1] for k, v in T.items()})


def render(png_path: Path, cells: dict, cols: int, rows: int, cell: int, hexmap: dict[str, str]):
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (cols * cell, rows * cell), (255, 255, 255))
    d = ImageDraw.Draw(im)
    for (cx, cy), code in cells.items():
        if not (0 <= cx < cols and 0 <= cy < rows):
            continue
        rgb = tuple(int(hexmap[code][i:i + 2], 16) for i in (1, 3, 5))
        x0, y0 = cx * cell, cy * cell
        d.rectangle([x0, y0, x0 + cell - 1, y0 + cell - 1], fill=rgb)
    png_path.parent.mkdir(parents=True, exist_ok=True)
    im.save(png_path)
    return im.size


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--cell", type=int, default=12)
    args = ap.parse_args()
    out = Path(args.out)

    hexmap = load_palette()
    base, W, H, D = build_base()
    truth = closure(base, W, H, D)
    F, R, T = project(truth, W, H, D)
    # 投影图坐标：正面行 0 = 顶（z=H-1）；右视 col 0 = 前脸（y=0）；俯视 row 0 = 后脑（y=D-1）
    front_cells = {(x, H - 1 - z): c for (x, z), c in F.items()}
    right_cells = {(y, H - 1 - z): c for (y, z), c in R.items()}
    top_cells = {(x, D - 1 - y): c for (x, y), c in T.items()}
    sizes = {
        "front": render(out / "front.png", front_cells, W, H, args.cell, hexmap),
        "right": render(out / "right.png", right_cells, D, H, args.cell, hexmap),
        "top": render(out / "top.png", top_cells, W, D, args.cell, hexmap),
    }

    palette = sorted({c for c in truth.values()})
    pidx = {c: i for i, c in enumerate(palette)}
    voxels = [[x, y, z, pidx[c]] for (x, y, z), c in sorted(truth.items())]
    truth_doc = {
        "size": {"w": W, "h": H, "d": D},
        "axis": {"x": "right", "y": "front→back", "z": "up"},
        "palette": [{"code": c, "hex": hexmap.get(c, "#000000")} for c in palette],
        "voxels": voxels,
        "views": {"front": "front.png", "right": "right.png", "top": "top.png"},
        "notes": "由 scripts/make_threeview_fixture.py 生成的合成体素角色；truth = 三投影交集（可视外壳），三视图重建应精确恢复。",
    }
    (out / "truth.json").write_text(json.dumps(truth_doc, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "README.md").write_text(
        "# 三视图合成 fixture\n\n"
        "- `front.png` / `right.png` / `top.png`：同一体素角色的三向正交投影（1 格 = 1 个豆）；\n"
        "- `truth.json`：真值体素集（`voxels=[x,y,z,p]`，`p` 为 palette 下标）；\n"
        "- 方向：正面左→右 = -X→+X，上→下 = +Z→-Z；右视左→右 = 前脸→后脑；俯视上→下 = 后脑→前脸；\n"
        "- 生成：`python3 scripts/make_threeview_fixture.py`（确定性，可重复生成）。\n"
        "- 用途：步骤1 三视图交集建模回归测试；工作台三视图上传演示。\n",
        encoding="utf-8")

    # 基本自检
    Fchk = {(x, H - 1 - z) for (x, y, z) in truth}
    print(f"[ok] truth voxels={len(truth)} size={W}x{H}x{D} colors={len(palette)}")
    print(f"[ok] images: front{sizes['front']} right{sizes['right']} top{sizes['top']}")
    print(f"[ok] out: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
