"""确定性软件渲染器（Pillow，纯整数像素）。

对外可复用函数：
- ``render_ortho``      正交三视图（正/右/俯），体素投影 + 面明暗，逐格着色
- ``render_iso``        等轴图（体素画家算法，右/上/左三面明暗，整数格不插值）
- ``render_iso_exploded`` 按 exploded.json 的显示位移画爆炸等轴图
- ``render_part_grid``  单件网格图（豆色 + 符号；孔位 ○、空格 ·）
- ``render_legend``     颜色与用量图例（符号/色块/色号/颗数）

所有输出坐标都是整数；不使用浮点几何缩放（纸张/格距换算在 sheet_common 中
一次性换算成整数像素）。等轴图格宽 = 4k 像素（k 为整数），保证 2:1 等轴与
整数格。
"""

from __future__ import annotations

from PIL import Image, ImageDraw

try:  # 作为 pipeline 包导入
    from . import sheet_common as sc
except ImportError:  # 直接以文件/目录导入（自测脚本）
    import sheet_common as sc

# 面明暗系数：顶面最亮、右面中、左面（-Y 前脸）最暗
FACE_SHADE = {"top": 1.14, "left": 0.80, "right": 0.94}
ORTHO_SHADE = {"front": 1.00, "right": 0.92, "top": 1.10}


# ---------------------------------------------------------------------------
# 正交三视图
# ---------------------------------------------------------------------------


def ortho_projection(model: dict, view: str, palette: list):
    """把体素投影成二维色块矩阵。

    返回 dict(cols, rows, cells[row][col], axis_note, nearest)：
    - front: 沿 +Y 看（XZ 平面），取最小 y（最靠前）的体素颜色；row0=最大 z
    - right: 沿 -X 看（YZ 平面），取最大 x；row0=最大 z，col0=y=0 前脸
    - top:   沿 -Z 看（XY 平面），取最大 z；row0=y=D-1（上=后脑），col0=x=0
    """
    size = sc.model_size(model)
    w, h, d = size["w"], size["h"], size["d"]
    voxels = model.get("voxels") or []
    picks = {}  # (col,row) -> (depth_key, p)
    if view == "front":
        cols, rows = w, h
        for item in voxels:
            x, y, z, p = (int(item[0]), int(item[1]), int(item[2]), int(item[3]))
            key = (x, h - 1 - z)
            cur = picks.get(key)
            if cur is None or y < cur[0]:
                picks[key] = (y, p)
        note = "沿 +Y 看 · X→右 · Z↑"
        axis = "XZ"
    elif view == "right":
        cols, rows = d, h
        for item in voxels:
            x, y, z, p = (int(item[0]), int(item[1]), int(item[2]), int(item[3]))
            key = (y, h - 1 - z)
            cur = picks.get(key)
            if cur is None or x > cur[0]:
                picks[key] = (x, p)
        note = "沿 -X 看 · 左=前脸 y=0 · 右=后脑"
        axis = "YZ"
    elif view == "top":
        cols, rows = w, d
        for item in voxels:
            x, y, z, p = (int(item[0]), int(item[1]), int(item[2]), int(item[3]))
            key = (x, d - 1 - y)
            cur = picks.get(key)
            if cur is None or z > cur[0]:
                picks[key] = (z, p)
        note = "沿 -Z 看 · X→右 · 上=后脑 y=D-1"
        axis = "XY"
    else:
        raise ValueError(f"未知视图: {view}")
    cells = [[-1] * cols for _ in range(rows)]
    for (col, row), (_depth, p) in picks.items():
        if 0 <= row < rows and 0 <= col < cols:
            cells[row][col] = p
    return {"cols": cols, "rows": rows, "cells": cells, "axis": axis, "note": note}


def render_ortho(model: dict, view: str = "front", cell_px: int = 24, palette=None,
                 grid_lines: bool = True, bg=(255, 255, 255)) -> dict:
    """渲染正交视图，返回 {'image', 'cols', 'rows', 'cell_px', 'axis', 'note'}。"""
    palette = palette if palette is not None else sc.resolve_palette(model)
    cell = max(1, int(cell_px))
    proj = ortho_projection(model, view, palette)
    cols, rows = proj["cols"], proj["rows"]
    img = Image.new("RGB", (max(1, cols * cell), max(1, rows * cell)), tuple(bg))
    draw = ImageDraw.Draw(img)
    shade_factor = ORTHO_SHADE.get(view, 1.0)
    for row in range(rows):
        for col in range(cols):
            p = proj["cells"][row][col]
            if not isinstance(p, int) or p < 0:
                continue
            rgb = sc.palette_entry(palette, p)["rgb"]
            face = sc.shade(rgb, shade_factor)
            x, y = col * cell, row * cell
            draw.rectangle([x, y, x + cell - 1, y + cell - 1], fill=face)
            if grid_lines and cell >= 10:
                edge = sc.shade(face, 0.86)
                draw.rectangle([x, y, x + cell - 1, y + cell - 1], outline=edge, width=1)
    return {
        "image": img,
        "cols": cols,
        "rows": rows,
        "cell_px": cell,
        "axis": proj["axis"],
        "note": proj["note"],
        "view": view,
    }


# ---------------------------------------------------------------------------
# 等轴视图（体素画家算法）
# ---------------------------------------------------------------------------


def _iso_geometry(voxels):
    """计算等轴投影包围盒（整数）。voxels: [(X,Y,Z,p)] 整数格。"""
    min_sx = min_sy = None
    max_sx = max_sy = None
    for X, Y, Z, _p in voxels:
        sx0 = (X + Y) * 2
        sy0 = (X - Y - 2 * Z) * 1
        lo_x, hi_x = sx0, sx0 + 4
        lo_y, hi_y = sy0 - 3, sy0 + 1
        if min_sx is None:
            min_sx, max_sx, min_sy, max_sy = lo_x, hi_x, lo_y, hi_y
        else:
            min_sx = min(min_sx, lo_x)
            max_sx = max(max_sx, hi_x)
            min_sy = min(min_sy, lo_y)
            max_sy = max(max_sy, hi_y)
    return {"min_sx": min_sx, "max_sx": max_sx, "min_sy": min_sy, "max_sy": max_sy}


def iso_cell_size(requested: int) -> int:
    """等轴格宽取 4 的整数倍（2:1 等轴 + 整数坐标）。"""
    k = max(1, int(round(max(4, requested) / 4.0)))
    return 4 * k


def render_iso(voxels, cell_px: int = 16, palette=None, bg=(255, 255, 255), margin: int = 2) -> dict:
    """体素画家算法等轴渲染。

    voxels: [(X, Y, Z, p)]，X/Y/Z 为整数（显示位移已加好），p 为 palette 下标。
    返回 {'image', 'cell_px', 'k', ...}；绘图全部整数坐标。
    """
    palette = palette or []
    cell = iso_cell_size(cell_px)
    k = cell // 4
    voxels = [(int(v[0]), int(v[1]), int(v[2]), int(v[3])) for v in voxels if len(v) >= 4]
    if not voxels:
        return {"image": Image.new("RGB", (max(1, cell), max(1, cell)), tuple(bg)),
                "cell_px": cell, "k": k, "empty": True}
    geo = _iso_geometry(voxels)
    width = (geo["max_sx"] - geo["min_sx"]) * k + 2 * margin
    height = (geo["max_sy"] - geo["min_sy"]) * k + 2 * margin
    img = Image.new("RGB", (max(1, width), max(1, height)), tuple(bg))
    draw = ImageDraw.Draw(img)
    ox = margin - geo["min_sx"] * k
    oy = margin - geo["min_sy"] * k
    # 画家算法：沿视线深度 (x - y + z) 升序（远的先画）；同深度无遮挡，稳定排序
    ordered = sorted(voxels, key=lambda v: (v[0] - v[1] + v[2], v[2], v[1], v[0]))
    for X, Y, Z, p in ordered:
        rgb = sc.palette_entry(palette, p)["rgb"]
        # 屏幕锚点：cube 顶面参考点 A = (X,Y,Z+1)
        ax = (X + Y) * 2 * k + ox
        ay = (X - Y - 2 * Z - 2) * k + oy
        top = [(ax, ay), (ax + 2 * k, ay + k), (ax + 4 * k, ay), (ax + 2 * k, ay - k)]
        left = [(ax, ay), (ax + 2 * k, ay + k), (ax + 2 * k, ay + 3 * k), (ax, ay + 2 * k)]
        right = [(ax + 2 * k, ay + k), (ax + 4 * k, ay), (ax + 4 * k, ay + 2 * k), (ax + 2 * k, ay + 3 * k)]
        draw.polygon(left, fill=sc.shade(rgb, FACE_SHADE["left"]))
        draw.polygon(right, fill=sc.shade(rgb, FACE_SHADE["right"]))
        draw.polygon(top, fill=sc.shade(rgb, FACE_SHADE["top"]))
    return {"image": img, "cell_px": cell, "k": k, "width": width, "height": height,
            "origin": (ox, oy), "geo": geo, "empty": False}


def model_iso_voxels(model: dict):
    return [(int(v[0]), int(v[1]), int(v[2]), int(v[3])) for v in (model.get("voxels") or [])]


def render_iso_model(model: dict, cell_px: int = 16, palette=None, bg=(255, 255, 255), margin: int = 2) -> dict:
    palette = palette if palette is not None else sc.resolve_palette(model)
    return render_iso(model_iso_voxels(model), cell_px, palette, bg=bg, margin=margin)


def exploded_voxels(parts: list, exploded: dict, palette=None) -> list:
    """按 exploded.json 的 offset 组装显示体素 [(X,Y,Z,p)]（offset 取整，整数格）。"""
    offsets = {}
    for item in (exploded or {}).get("parts") or []:
        pid = item.get("id")
        off = item.get("offset") or [0, 0, 0]
        try:
            offsets[pid] = (int(round(float(off[0]))), int(round(float(off[1]))), int(round(float(off[2]))))
        except Exception:
            offsets[pid] = (0, 0, 0)
    out = []
    for part in parts or []:
        off = offsets.get(part.get("id"), (0, 0, 0))
        for _row, _col, p, xyz in sc.grid_cells_world(part):
            out.append((xyz[0] + off[0], xyz[1] + off[1], xyz[2] + off[2], p))
    return out


def render_iso_exploded(model: dict, parts: list, exploded: dict, cell_px: int = 16,
                        palette=None, bg=(255, 255, 255), margin: int = 2) -> dict:
    palette = palette if palette is not None else sc.resolve_palette(model)
    voxels = exploded_voxels(parts, exploded, palette)
    result = render_iso(voxels, cell_px, palette, bg=bg, margin=margin)
    result["voxels"] = len(voxels)
    return result


# ---------------------------------------------------------------------------
# 单件网格图（复用于步骤2 预览、步骤3/4 摆豆区）
# ---------------------------------------------------------------------------


def render_part_grid(part: dict, palette: list, cell_px: int = 24, symbols=None,
                     style=None, hole_mark: bool = True, empty_mark: bool = True,
                     grid_lines: bool = True, bg=None) -> Image.Image:
    """单件网格图：每格豆色 + 唯一符号；孔位 ○；空格 ·（整数像素）。"""
    style = style or {}
    cell = max(4, int(cell_px))
    cols = int(part.get("cols") or 0)
    rows = int(part.get("rows") or 0)
    sym_font = sc.load_font(max(10, int(cell * 0.62)))
    small_font = sc.load_font(max(8, int(cell * 0.46)))
    bg = bg or style.get("card_bg") or (255, 254, 250)
    img = Image.new("RGB", (max(1, cols * cell), max(1, rows * cell)), tuple(bg))
    draw = ImageDraw.Draw(img)
    holes = sc.part_holes_local(part)
    grid = part.get("grid") or []
    symbols = symbols or {}
    for row in range(rows):
        line = grid[row] if row < len(grid) else []
        for col in range(cols):
            p = line[col] if col < len(line) else -1
            x, y = col * cell, row * cell
            if (row, col) in holes and hole_mark:
                draw.rectangle([x, y, x + cell - 1, y + cell - 1],
                               fill=style.get("hole_fill", (247, 244, 237)),
                               outline=style.get("grid_line_empty", (214, 206, 194)), width=1)
                r = max(3, int(cell * 0.30))
                cx, cy = x + cell // 2, y + cell // 2
                draw.ellipse([cx - r, cy - r, cx + r, cy + r],
                             outline=style.get("hole_ring", (120, 108, 94)), width=max(2, cell // 12))
                continue
            if not isinstance(p, int) or p < 0:
                draw.rectangle([x, y, x + cell - 1, y + cell - 1], fill=bg,
                               outline=style.get("grid_line_empty", (214, 206, 194)) if grid_lines else bg,
                               width=1)
                if empty_mark and cell >= 10:
                    draw.text((x + cell // 2, y + cell // 2 + 1), "·", font=small_font,
                              fill=style.get("empty_dot", (176, 166, 152)), anchor="mm")
                continue
            rgb = sc.palette_entry(palette, p)["rgb"]
            draw.rectangle([x, y, x + cell - 1, y + cell - 1], fill=rgb,
                           outline=sc.shade(rgb, 0.82) if grid_lines else rgb, width=1)
            symbol = symbols.get(p, "")
            if symbol and cell >= 12:
                draw.text((x + cell // 2, y + cell // 2), symbol, font=sym_font,
                          fill=sc.text_on(rgb), anchor="mm")
    return img


# ---------------------------------------------------------------------------
# 颜色与用量图例
# ---------------------------------------------------------------------------


def render_legend(entries: list, width_px: int, dpi: int = 300, title: str = "颜色与用量",
                  total: int = None, max_height_px: int = None, palette=None,
                  subtitle: str = None) -> Image.Image:
    """渲染颜色/用量表：符号徽标、色块、色号、颗数；自动 1–3 栏。

    entries: [{'symbol','code','hex','count'}]（按 count 降序）
    """
    width_px = max(120, int(width_px))
    n = len(entries)
    total = int(total if total is not None else sum(int(e.get("count") or 0) for e in entries))
    cols = 1 if n <= 14 else (2 if n <= 30 else 3)
    rows = max(1, (n + cols - 1) // cols)
    # 行高自适应：颜色少时排大一点（更易读），超高时压缩
    overhead = 120
    notes_reserve = 210  # 给侧栏底部说明文字留空间
    row_h = 64
    if max_height_px:
        avail = max(140, int(max_height_px) - overhead - notes_reserve)
        row_h = max(20, min(110, avail // max(1, rows)))
        row_h = min(row_h, max(20, (int(max_height_px) - overhead) // max(1, rows)))
    title_font = sc.load_font(34, bold=True)
    sub_font = sc.load_font(20)
    sym_font = sc.load_font(max(11, int(row_h * 0.55)), bold=True)
    code_font = sc.load_font(max(10, int(row_h * 0.42)))
    count_font = sc.load_font(max(10, int(row_h * 0.42)), bold=True)
    height = overhead + rows * row_h
    if max_height_px:
        height = min(height, int(max_height_px))
    img = Image.new("RGB", (width_px, max(1, height)), (255, 254, 250))
    draw = ImageDraw.Draw(img)
    y = 4
    draw.text((4, y), title, font=title_font, fill=(48, 38, 28))
    y += sc.text_line_h(title_font) + 2
    rule_y = y + 4
    draw.line([0, rule_y, width_px, rule_y], fill=(190, 178, 162), width=2)
    y = rule_y + 6
    if subtitle:
        draw.text((4, y), subtitle, font=sub_font, fill=(104, 90, 74))
        y += sc.text_line_h(sub_font) + 2
    # 合计行
    total_font = sc.load_font(26, bold=True)
    draw.text((4, y), "合计", font=total_font, fill=(150, 90, 60))
    total_txt = f"{total} 颗"
    tw = sc.text_size(draw, total_txt, total_font)[0]
    draw.text((max(4, width_px - 4 - tw), y), total_txt, font=total_font, fill=(48, 38, 28))
    y += sc.text_line_h(total_font) + 3
    draw.line([0, y, width_px, y], fill=(210, 200, 186), width=1)
    y += 3
    col_w = width_px // cols
    badge = max(12, int(row_h * 0.62))
    for idx, entry in enumerate(entries):
        col = idx // rows
        row = idx % rows
        x = col * col_w
        ry = y + row * row_h
        if ry + row_h > height + 2:
            break
        rgb = sc.hex_to_rgb(entry.get("hex")) or sc.fallback_color(idx)
        # 符号徽标
        bx = x + 6
        by = ry + (row_h - badge) // 2
        draw.rectangle([bx, by, bx + badge, by + badge], fill=rgb, outline=(90, 78, 62), width=1)
        draw.text((bx + badge // 2, by + badge // 2), str(entry.get("symbol") or ""),
                  font=sym_font, fill=sc.text_on(rgb), anchor="mm")
        # 色号
        tx = bx + badge + 8
        draw.text((tx, ry + row_h // 2), str(entry.get("code") or ""), font=code_font,
                  fill=(52, 42, 32), anchor="lm")
        # 颗数右对齐
        cnt = str(int(entry.get("count") or 0))
        cw = sc.text_size(draw, cnt, count_font)[0]
        draw.text((x + col_w - 6 - cw, ry + row_h // 2), cnt, font=count_font,
                  fill=(48, 38, 28), anchor="lm")
        if row < rows - 1:
            draw.line([x + 4, ry + row_h - 1, x + col_w - 6, ry + row_h - 1],
                      fill=(228, 220, 208), width=1)
    return img
