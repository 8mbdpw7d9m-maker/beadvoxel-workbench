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
    from .explode import build_exploded
except ImportError:  # 目录/脚本导入
    import sheet_common as sc
    import render as rd
    from explode import build_exploded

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


def verify_geometry(model: dict, parts_doc: dict) -> dict:
    vm = sc.model_voxel_map(model)
    expected = vm["map"]
    seen = {}
    duplicates = []
    color_mismatch = []
    part_cells = 0
    pin_cells = 0
    for part in parts_doc.get("parts") or []:
        plane = part.get("plane")
        for _row, _col, p, xyz in sc.grid_cells_world(part):
            if xyz in seen:
                duplicates.append(xyz)
            seen[xyz] = p
            if plane == "YROD":
                pin_cells += 1
            else:
                part_cells += 1
                if expected.get(xyz) != p:
                    color_mismatch.append(xyz)
    missing = [k for k in expected if k not in seen]
    extra = [k for k in seen if k not in expected]
    grid_ok = True
    for part in parts_doc.get("parts") or []:
        cols, rows = int(part.get("cols") or 0), int(part.get("rows") or 0)
        grid = part.get("grid") or []
        if len(grid) != rows or any(len(row) != cols for row in grid):
            grid_ok = False
        origin = part.get("origin") or []
        if len(origin) != 3 or any(not isinstance(v, int) for v in origin):
            grid_ok = False
        if part.get("plane") == "YROD" and (rows != 1 or cols != int((model.get("size") or {}).get("d") or cols)):
            grid_ok = False
    total = part_cells + pin_cells
    geometry_ok = (not duplicates and not missing and not extra and not color_mismatch
                   and total == len(expected))
    return {
        "geometry_verified": geometry_ok,
        "grid_verified": grid_ok,
        "beads_parts": part_cells,
        "beads_pins": pin_cells,
        "beads_total": total,
        "beads_model": len(expected),
        "duplicates": len(duplicates),
        "missing": len(missing),
        "extra": len(extra),
        "color_mismatch": len(color_mismatch),
    }


def verify_assembly(parts_doc: dict, exploded: dict) -> dict:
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
            problems.append(f"{item.get('id')} offset 非法")
        orders[item.get("id")] = item.get("order")
    plates = [p for p in parts_doc.get("parts") or [] if p.get("plane") != "YROD"]
    pins = [p for p in parts_doc.get("parts") or [] if p.get("plane") == "YROD"]
    for pin in pins:
        if orders.get(pin.get("id")) != 0:
            problems.append(f"{pin.get('id')} 销的装配序应为 0")
    plate_orders = [orders.get(p.get("id")) for p in plates]
    if sorted([o for o in plate_orders if o is not None]) != list(range(1, len(plates) + 1)):
        problems.append("板片装配序不是 1..N 连续序列")
    steps = (exploded or {}).get("assembly") or []
    covered = set()
    for step in steps:
        covered.update(step.get("parts") or [])
    for pid in ids:
        if pid not in covered:
            problems.append(f"装配步骤漏掉 {pid}")
    return {"assembly_path_verified": not problems, "problems": problems[:6],
            "steps": len(steps)}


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


def compute_view_boxes(regions: dict, model_size: dict) -> dict:
    """把上部视图区切成 3 列 + 底部装配条，返回各框与文字标签区（像素）。"""
    dpi = regions["dpi"]
    mm = regions["mm"]
    views = regions["views"]
    strip_h = mm(ASSEMBLY_STRIP_MM)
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


def plan_bead_area(parts, palette, symbols, region: dict):
    """在摆豆区里自动选格距并货架装箱；返回布局或 None。"""
    dpi = 300
    width = region["x1"] - region["x0"]
    title_h = sc.mm_to_px(8, dpi)
    height = region["y1"] - region["y0"] - title_h - sc.mm_to_px(2, dpi)
    title_font = sc.load_font(26, bold=True)
    min_cell = max(10, sc.mm_to_px(1.2, dpi))
    max_cell = max(min_cell, sc.mm_to_px(5.0, dpi))
    hgap, vgap = sc.mm_to_px(3, dpi), sc.mm_to_px(3, dpi)
    for cell in range(max_cell, min_cell - 1, -2):
        layouts = [sc.PieceCardLayout(part, cell, palette, symbols, STEP4_CARD_STYLE)
                   for part in parts]
        show_legend = all(len(layout.legend_lines) <= 1 for layout in layouts)
        if not show_legend:
            # 颜色多时卡片图例会占 2–3 行；总图右侧已有全局色表，这里统一关掉以省高度
            layouts = [sc.PieceCardLayout(part, cell, None, symbols, STEP4_CARD_STYLE)
                       for part in parts]
        rects = [(layout.width, layout.height) for layout in layouts]
        packed = sc.pack_shelf(rects, width, height, hgap=hgap, vgap=vgap)
        if packed is not None:
            return {
                "cell_px": cell,
                "layouts": layouts,
                "positions": packed[0],
                "block_w": packed[1],
                "block_h": packed[2],
                "title_h": title_h,
                "title_font": title_font,
                "show_legend": show_legend,
                "area": {"x": region["x0"], "y": region["y0"], "w": width, "h": height},
            }
    return None


# ---------------------------------------------------------------------------
# 页面绘制
# ---------------------------------------------------------------------------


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
    sub_font = sc.load_font(22)
    info_font = sc.load_font(20)
    draw.text((m, m + mm(1)), f"{project} · 立体拼豆总图", font=title_font, fill=INK)
    size = model_size
    sub = (f"宽×深×高 {size['w']}×{size['d']}×{size['h']} 格 · "
           f"{stats['colors_used']} 色 · {stats['plates_total']} 平面件 + {stats['pins_total']} 销 "
           f"= {stats['parts_total']} 件 · 共 {stats['beads_total']} 颗豆 · 每格 1 颗豆")
    draw.text((m, m + mm(12.2)), sub, font=sub_font, fill=INK_SOFT)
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


def _draw_assembly_strip(draw, box, exploded, parts_by_id, dpi):
    """装配顺序条：序列（销→后层→…→前层→检查）+ 方向说明。"""
    mm = lambda v: sc.mm_to_px(v, dpi)
    draw.rectangle([box["x0"], box["y0"], box["x1"], box["y1"]], fill=(246, 243, 236))
    draw.line([box["x0"], box["y0"], box["x1"], box["y0"]], fill=(214, 204, 190), width=1)
    font = sc.load_font(18)
    bold = sc.load_font(19, bold=True)
    steps = (exploded or {}).get("assembly") or []
    circled = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮"
    seq = []
    for idx, step in enumerate(steps):
        mark = circled[idx] if idx < len(circled) else f"({idx + 1})"
        ids = step.get("parts") or []
        if not ids:
            text = "检查方向/压合"
        elif len(ids) == 1:
            text = ids[0]
        else:
            text = "/".join(ids)
        seq.append(f"{mark} {text}")
    max_w = box["x1"] - box["x0"] - mm(4)
    line1 = "装配顺序（先穿销 → 板片从后往前叠 → 检查）：" + " → ".join(seq)
    lines = sc.wrap_text(draw, line1, font, max_w)[:2]
    y = box["y0"] + mm(2)
    for idx, text in enumerate(lines):
        draw.text((box["x0"] + mm(2), y), text, font=bold if idx == 0 else font,
                  fill=ACCENT if idx == 0 else INK_SOFT)
        y += sc.text_line_h(font) + 1
    gap = float((exploded or {}).get("gap") or 2.0)
    line2 = (f"方向：↑ 朝上边 = 每件第 0 行 · 前脸朝观者 · 销沿 Y 从后脑向前脸穿入"
             f" · 爆炸显示位移 {gap:g} 格/层（仅显示，几何仍为整数格）")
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
    max_cols = max([int(p.get("cols") or 0) for p in (parts or [])] or [0])
    max_rows = max([int(p.get("rows") or 0) for p in (parts or [])] or [0])
    stats = stats or {}
    draw.text((text_x, box["y0"] + mm(8.5)),
              f"纸幅 {page['name']} {page['w_mm']:g}×{page['h_mm']:g} mm @{page['dpi']} dpi · "
              f"单页 PDF/PNG · 生成 {sc.now_stamp()} · BeVoxel v{sc.VERSION}",
              font=f2, fill=INK_SOFT)
    draw.text((text_x, box["y0"] + mm(12.8)),
              f"零件 {stats.get('plates_total', 0)} 平面件 + {stats.get('pins_total', 0)} 贯穿销 "
              f"= {stats.get('parts_total', 0)} 件 · 总 {stats.get('beads_total', 0)} 颗 · "
              f"{stats.get('colors_used', 0)} 色 · 最大件 {max_cols}×{max_rows} 格",
              font=f2, fill=INK_SOFT)
    draw.text((text_x, box["y0"] + mm(17.0)),
              "由同一版数据生成（step1 model + step2 parts/exploded）；数字样稿未做实物拼装测试。",
              font=f3, fill=(132, 118, 100))
    # 打印提示（横跨页脚底部）
    hint = ("打印提示：PDF 请选择「实际大小 / 100%」，不要勾选「适应页面 / Fit」；"
            "打印后先用下方校准尺核对 10 格是否等于 "
            f"{bead_mm * 10:g} mm。")
    draw.text((box["x0"], box["y0"] + mm(22.2)), hint, font=f3, fill=(150, 112, 78))
    # 校验状态（右对齐，2 行）
    check_lines = [
        ("校验：" + ("格数守恒 √ " if checks.get("conservation") else "格数守恒 × ")
         + ("格位回放 √ " if checks.get("replay") else "格位回放 × ")
         + ("色表合计=模型颗数 √" if checks.get("legend_total") else "色表合计 ×")),
        (("装配路径 √" if checks.get("assembly") else "装配路径 ×")
         + " · 实物测试：未实测（数字样稿）"),
    ]
    right_x = box["x1"] - mm(2)
    y = box["y0"] + mm(3)
    for idx, line in enumerate(check_lines):
        font = f2 if idx == 0 else f3
        color = (44, 104, 64) if (checks.get("all_ok") if idx == 0 else checks.get("assembly")) else (160, 60, 50)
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
        out_dir = project_dir / "step4" / "views"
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


def run_step4(project_dir, settings: dict = None) -> dict:
    start = time.time()
    project_dir = Path(project_dir)
    step_dir = project_dir / "step4"
    views_dir = step_dir / "views"
    warnings = []
    log = []

    def finish(result):
        result["duration_ms"] = int((time.time() - start) * 1000)
        try:
            sc.write_text(step_dir / "step4.log",
                          "\n".join(log + ["", f"[done] ok={result.get('ok')} "
                                               f"duration_ms={result['duration_ms']}"]))
        except Exception:
            pass
        return result

    try:
        settings = sc.merge_settings(settings)
        sc.ensure_dir(step_dir)
        sc.ensure_dir(views_dir)
        log.append(f"step4 start {sc.now_iso()}")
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
        exploded = sc.load_json(project_dir / "step2" / "exploded.json")
        if not isinstance(exploded, dict):
            warnings.append("缺少 step2/exploded.json，已按 parts.json 重建爆炸位移")
            exploded = build_exploded(model, parts, parts_doc.get("pins"), settings, warnings)
        meta = sc.load_json(project_dir / "meta.json", {}) or {}
        palette_name = str((meta.get("palette_used") or {}).get("name") or "项目调色板")
        stats = dict(parts_doc.get("stats") or {})
        entries, symbols = sc.symbols_from_parts(parts, palette, stats.get("by_color"))
        total_beads = sum(int(e["count"]) for e in entries)
        stats["colors_used"] = len(entries)
        stats["beads_total"] = total_beads
        stats.setdefault("parts_total", len(parts))
        stats.setdefault("plates_total", sum(1 for p in parts if p.get("plane") != "YROD"))
        stats.setdefault("pins_total", sum(1 for p in parts if p.get("plane") == "YROD"))
        log.append(f"parts={len(parts)} colors={len(entries)} beads={total_beads} "
                   f"palette={len(palette)}")

        # ---- 数据校验 ----
        geom = verify_geometry(model, parts_doc)
        asm = verify_assembly(parts_doc, exploded)
        model_beads = geom["beads_model"]
        checks = {
            "conservation": geom["beads_total"] == model_beads,
            "replay": (geom["missing"] == 0 and geom["extra"] == 0 and geom["duplicates"] == 0),
            "legend_total": total_beads == model_beads,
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
        view_boxes = compute_view_boxes(regions, model_size)
        log.append(f"paper={page['name']} {page['w_mm']}x{page['h_mm']}mm "
                   f"px={page['w_px']}x{page['h_px']}")

        # ---- 视图渲染 ----
        pad = sc.mm_to_px(1.5, page["dpi"])
        ortho_cell = fit_ortho_cell(regions, view_boxes, model_size, pad)
        iso_voxels = rd.exploded_voxels(parts, exploded, palette)
        iso_cell = iso_cell_for_box(iso_voxels, view_boxes["exploded"], pad)
        iso_cell = max(8, iso_cell)
        log.append(f"ortho_cell={ortho_cell}px iso_cell={iso_cell}px")

        front = rd.render_ortho(model, "front", ortho_cell, palette, bg=PAPER_BG)
        right = rd.render_ortho(model, "right", ortho_cell, palette, bg=PAPER_BG)
        top = rd.render_ortho(model, "top", ortho_cell, palette, bg=PAPER_BG)
        iso = rd.render_iso_model(model, iso_cell, palette, bg=PAPER_BG, margin=4)
        exploded_iso = rd.render_iso_exploded(model, parts, exploded, iso_cell, palette,
                                              bg=PAPER_BG, margin=4)
        # 单独 PNG：白底版本（总图内嵌用纸色底，避免明显白块）
        front_file = rd.render_ortho(model, "front", ortho_cell, palette)
        right_file = rd.render_ortho(model, "right", ortho_cell, palette)
        top_file = rd.render_ortho(model, "top", ortho_cell, palette)
        iso_file = rd.render_iso_model(model, iso_cell, palette, margin=4)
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
        _label(draw, view_boxes["front"],
               ["成品正视（XZ 投影）", f"X→右 · Z↑ · {w}×{h} 格"],
               [label_font, note_font], [INK, INK_SOFT])
        _label(draw, view_boxes["exploded"],
               ["爆炸装配（等轴，位移 {:.0f} 格/层）".format(float(exploded.get("gap") or 2.0)),
                "销先抽出，板片从后往前展开"],
               [label_font, note_font], [INK, INK_SOFT])
        _label(draw, view_boxes["right"],
               ["右视（YZ 投影）· 左=前脸", f"深度 {d} 格 · 高 {h} 格 · 同格尺度"],
               [label_font, note_font], [INK, INK_SOFT])
        _label(draw, view_boxes["top"],
               ["俯视（XY 投影）· 上=后脑", f"宽 {w} 格 · 深 {d} 格 · 与正视对齐宽度"],
               [label_font, note_font], [INK, INK_SOFT])
        _draw_assembly_strip(draw, view_boxes["assembly_strip"], exploded,
                             {p.get("id"): p for p in parts}, page["dpi"])

        # 中部摆豆区
        bead = regions["bead"]
        bead_plan = plan_bead_area(parts, palette, symbols, bead)
        if bead_plan is None:
            return finish({"ok": False,
                           "error": "二维摆豆区放不下全部零件：请减小件数或升级纸幅（A2/A1）",
                           "artifacts": {}, "stats": {}, "warnings": warnings})
        bead_title_y = bead["y0"]
        bead_title = (f"二维摆豆图 · 全部零件 {len(parts)} 件（每格 1 颗豆；符号对应右侧色表；"
                      f"格距 {sc.px_to_mm(bead_plan['cell_px'], page['dpi']):g} mm）")
        draw.text((bead["x0"], bead_title_y), bead_title, font=bead_plan["title_font"], fill=INK)
        _draw_bead_plan(img, draw, bead_plan, palette)
        log.append(f"bead cell={bead_plan['cell_px']}px "
                   f"({sc.px_to_mm(bead_plan['cell_px'], page['dpi']):g}mm) "
                   f"block={bead_plan['block_w']}x{bead_plan['block_h']}")

        # 右侧色表
        symbol_rule = "按 count 降序分配 A-Z、a-z、0-9（不够用希腊字母），跨零件同一颜色同一符号"
        subtitle = f"{palette_name} · {len(entries)} 色 · 合计 {total_beads} 颗"
        notes = [
            f"符号规则：{symbol_rule}",
            "色号取自项目 palette.json（默认 MARD 291）；颗数 = 最终零件矩阵重算值。",
            "校验：" + ("格数守恒 √ · 格位回放 √ · 色表合计=模型颗数 √ · 装配路径 √"
                        if checks["all_ok"] else "见 legend.json checks 字段（有未通过项）"),
            "实物测试：未实测（数字样稿）。",
        ]
        usage = [
            "1) 打印：PDF 按「实际大小 / 100%」输出本页，先用校准尺核对 10 格 = 50 mm。",
            "2) 取豆：按件号/尺寸裁出各件格纸，每格 1 颗豆；空格·不放豆，销孔○留空。",
            "3) 拼装：先把贯穿销穿过后部板片，按装配顺序从后往前套片，最后轻压检查。",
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
            "bead_calc": (f"由最终零件矩阵重算：{geom['beads_total']} 颗 = 模型 {model_beads} 颗"
                          if geom["beads_total"] == model_beads
                          else f"不一致：零件矩阵 {geom['beads_total']} 颗 vs 模型 {model_beads} 颗"),
            "legend_total_matches_model": bool(checks["legend_total"]),
            "conservation": bool(checks["conservation"]),
            "details": {k: geom[k] for k in
                        ("beads_parts", "beads_pins", "beads_total", "beads_model",
                         "duplicates", "missing", "extra", "color_mismatch")},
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
            "by_kind": {"parts": geom["beads_parts"], "pins": geom["beads_pins"]},
            "paper": {"name": page["name"], "w_mm": page["w_mm"], "h_mm": page["h_mm"],
                      "orientation": page["orientation"], "dpi": page["dpi"]},
            "scale": {"ortho_cell_px": ortho_cell, "iso_cell_px": iso_cell,
                      "bead_cell_px": bead_plan["cell_px"]},
            "bead_layout": {
                "cell_px": bead_plan["cell_px"],
                "show_legend": bool(bead_plan.get("show_legend")),
                "area": bead_plan["area"],
                "block": [bead_plan["block_w"], bead_plan["block_h"]],
                "pieces": _bead_piece_rects(bead_plan),
            },
            "views": {name: f"step4/views/{name}.png" for name in view_files},
            "checks": checks_json,
            "warnings": warnings,
        }
        sc.save_json(step_dir / "legend.json", legend_doc)

        artifacts = {
            "png": "step4/final-sheet.png",
            "pdf": "step4/final-sheet.pdf",
            "legend": "step4/legend.json",
            "views": "step4/views/front.png",
            "view_files": {name: f"step4/views/{name}.png" for name in view_files},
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
                "beads_total": total_beads,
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


def _bead_piece_rects(plan):
    """摆豆区每张卡片的最终像素框（用于自测防溢出）。"""
    area = plan["area"]
    dx = area["x"] + (area["w"] - plan["block_w"]) // 2
    dy = area["y"] + plan["title_h"] + sc.mm_to_px(1, 300) + \
        max(0, (area["h"] - plan["block_h"] - plan["title_h"]) // 2)
    rects = []
    for card, (px, py) in zip(plan["layouts"], plan["positions"]):
        rects.append({"id": card.part.get("id"), "x": dx + px, "y": dy + py,
                      "w": card.width, "h": card.height})
    return rects


def _draw_bead_plan(img, draw, plan, palette):
    """把摆豆区卡片按布局画到总图上（卡片绘制复用 sheet_common）。"""
    for card, rect in zip(plan["layouts"], _bead_piece_rects(plan)):
        card.draw(draw, rect["x"], rect["y"], palette)
