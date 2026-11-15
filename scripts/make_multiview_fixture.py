#!/usr/bin/env python3
"""生成「任意传图（多视图）」合成 fixture：已知体素角色 + 6 个方向投影 PNG。

方向与 CONTRACT 约定一致（正交/视觉外壳）：
- front : 行=H-1-z（上=头顶），列=x；颜色取该列最前（y 最小）可见格
- back  : 行=H-1-z，列 ↔ x=W-1-col（背面镜像）；颜色取 y 最大
- right : 行=H-1-z，列 ↔ y=col（左=前脸）；颜色取 x 最大
- left  : 行=H-1-z，列 ↔ y=D-1-col；颜色取 x 最小
- top   : 行 ↔ y=D-1-row（上=后脑），列=x；颜色取 z 最大
- bottom: 行 ↔ y=row（上=前脸），列=x；颜色取 z 最小

输出（默认 docs/fixtures/multi-view/）：front.png back.png left.png right.png top.png bottom.png truth.json README.md
用法：python3 scripts/make_multiview_fixture.py [--out DIR] [--cell 12]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "docs" / "fixtures" / "multi-view"
PALETTE = ROOT / "server" / "palettes" / "mard291.json"

COLORS = {
    "skin": "H13",
    "hair": "F20",
    "hair2": "F23",
    "eye": "H7",
    "accent": "A10",
    "white": "H8",
}


def load_palette() -> dict[str, str]:
    data = json.loads(PALETTE.read_text(encoding="utf-8"))
    return {c["code"]: c["hex"] for c in data["colors"]}


def build_base() -> tuple[dict, int, int, int]:
    """一个前后左右可区分的小角色（带尾巴、耳朵、前口袋），保证六视图信息充分。"""
    W, H, D = 22, 28, 9
    vox: dict[tuple[int, int, int], str] = {}

    def box(x0, x1, y0, y1, z0, z1, code):
        for x in range(x0, x1 + 1):
            for y in range(y0, y1 + 1):
                for z in range(z0, z1 + 1):
                    if 0 <= x < W and 0 <= y < D and 0 <= z < H:
                        vox[(x, y, z)] = code

    # 头（后脑偏胖，前脸略窄，形成前/后轮廓差异）
    box(4, 17, 2, 8, 18, 26, COLORS["hair"])
    box(4, 17, 1, 8, 19, 25, COLORS["hair"])
    # 耳朵（左右）
    box(4, 6, 3, 6, 26, 27, COLORS["hair2"])
    box(15, 17, 3, 6, 26, 27, COLORS["hair2"])
    # 脸/眼睛/鼻子（最前层）
    box(7, 14, 0, 0, 20, 25, COLORS["skin"])
    for ex in (9, 12):
        box(ex, ex, 0, 0, 22, 23, COLORS["eye"])
    box(10, 11, 0, 0, 21, 21, COLORS["accent"])
    # 身体（前胸米色口袋，背面粉色）
    box(6, 15, 1, 8, 9, 17, COLORS["hair"])
    box(8, 13, 0, 0, 10, 16, COLORS["skin"])
    box(9, 12, 0, 0, 12, 15, COLORS["white"])
    # 手臂
    box(1, 5, 2, 6, 11, 15, COLORS["hair2"])
    box(16, 20, 2, 6, 11, 15, COLORS["hair2"])
    # 腿/脚
    box(7, 9, 1, 7, 2, 8, COLORS["hair"])
    box(12, 14, 1, 7, 2, 8, COLORS["hair"])
    box(7, 9, 0, 0, 1, 3, COLORS["accent"])
    box(12, 14, 0, 0, 1, 3, COLORS["accent"])
    # 尾巴（后伸，体现 back/left/right 差异）
    box(9, 12, 7, 8, 7, 11, COLORS["hair2"])
    # 前口袋（front/bottom 可见）
    box(9, 12, 0, 0, 6, 8, COLORS["accent"])
    return vox, W, H, D


def closure(vox: dict, W: int, H: int, D: int) -> dict:
    """六方向投影交集（可视外壳），保证多视图重建可恢复。"""
    masks = {k: set() for k in ("front", "back", "left", "right", "top", "bottom")}
    for (x, y, z), c in vox.items():
        masks["front"].add((x, z))
        masks["back"].add((x, z))
        masks["left"].add((y, z))
        masks["right"].add((y, z))
        masks["top"].add((x, y))
        masks["bottom"].add((x, y))
    out = {}
    for x in range(W):
        for y in range(D):
            for z in range(H):
                if ((x, z) in masks["front"] and (x, z) in masks["back"]
                        and (y, z) in masks["left"] and (y, z) in masks["right"]
                        and (x, y) in masks["top"] and (x, y) in masks["bottom"]):
                    out[(x, y, z)] = vox.get((x, y, z), None)
    # 交集新增的格：用同列最近可见色
    for (x, y, z), c in list(out.items()):
        if c:
            continue
        cand = [(abs(y2 - y), vox[(x, y2, z)]) for (x, y2, z) in vox if (x, y2, z) in vox]
        out[(x, y, z)] = min(cand)[1] if cand else COLORS["hair"]
    return {k: v for k, v in out.items() if v}


def project(vox: dict, W: int, H: int, D: int):
    """返回六方向投影 {(u,v): code}，u/v 已是图像行列坐标（row0 上）。"""
    front, back, left, right, top, bottom = {}, {}, {}, {}, {}, {}
    for (x, y, z), c in vox.items():
        # front: 取 y 最小
        k = (x, H - 1 - z)
        if k not in front or y < front[k][0]:
            front[k] = (y, c)
        # back: 取 y 最大，列镜像 x→W-1-x
        k = (W - 1 - x, H - 1 - z)
        if k not in back or y > back[k][0]:
            back[k] = (y, c)
        # right: 取 x 最大，列=y，行=H-1-z
        k = (y, H - 1 - z)
        if k not in right or x > right[k][0]:
            right[k] = (x, c)
        # left: 取 x 最小，列=D-1-y
        k = (D - 1 - y, H - 1 - z)
        if k not in left or x < left[k][0]:
            left[k] = (x, c)
        # top: 取 z 最大，行=D-1-y，列=x
        k = (x, D - 1 - y)
        if k not in top or z > top[k][0]:
            top[k] = (z, c)
        # bottom: 取 z 最小，行=y，列=x
        k = (x, y)
        if k not in bottom or z < bottom[k][0]:
            bottom[k] = (z, c)
    out = {}
    for name, d in (("front", front), ("back", back), ("left", left),
                    ("right", right), ("top", top), ("bottom", bottom)):
        out[name] = {k: v[1] for k, v in d.items()}
    return out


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
    proj = project(truth, W, H, D)
    shapes = {
        "front": (proj["front"], W, H),
        "back": (proj["back"], W, H),
        "right": (proj["right"], D, H),
        "left": (proj["left"], D, H),
        "top": (proj["top"], W, D),
        "bottom": (proj["bottom"], W, D),
    }
    sizes = {}
    for name, (cells, cols, rows) in shapes.items():
        sizes[name] = render(out / f"{name}.png", cells, cols, rows, args.cell, hexmap)

    palette = sorted({c for c in truth.values()})
    pidx = {c: i for i, c in enumerate(palette)}
    truth_doc = {
        "size": {"w": W, "h": H, "d": D},
        "axis": {"x": "right", "y": "front→back", "z": "up"},
        "palette": [{"code": c, "hex": hexmap.get(c, "#000000")} for c in palette],
        "voxels": [[x, y, z, pidx[c]] for (x, y, z), c in sorted(truth.items())],
        "views": {k: f"{k}.png" for k in shapes},
        "notes": "六方向投影交集（可视外壳），供多视图重建测试；方向约定见 README。",
    }
    (out / "truth.json").write_text(json.dumps(truth_doc, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "README.md").write_text(
        "# 任意传图（6 视图）fixture\n\n"
        "- `front/back/left/right/top/bottom.png`：同一体素角色的六个正交投影（1 格 = 1 豆）；\n"
        "- `truth.json`：真值体素集；\n"
        "- 方向：front 上=头顶/左=画面左；back 为背面镜像（左=画面右）；left 上=头顶/左=后脑；"
        "right 上=头顶/左=前脸；top 上=后脑/左=画面左；bottom 上=前脸/左=画面左；\n"
        "- 生成：`python3 scripts/make_multiview_fixture.py`（确定性）。\n",
        encoding="utf-8")
    print(f"[ok] truth voxels={len(truth)} size={W}x{H}x{D} colors={len(palette)}")
    print("[ok] images:", {k: v for k, v in sizes.items()})
    print("[ok] out:", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
