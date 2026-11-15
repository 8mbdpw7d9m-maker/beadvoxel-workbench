"""步骤5 · 零件排版图（所有零件排在一张纸上，单页 PNG/PDF）。

规则（CONTRACT 3.7 / task-4）：
- 每件网格图：件号、名称、plane、尺寸(cols×rows)、份数、↑朝上边、
  每格豆色 + 全局唯一符号、孔位 ○、空格 ·；
- 货架装箱（shelf packing），格距自动（≥4mm，上限 8mm，按面积估算），
  放不下时自动升档纸幅 A3→A2→A1 并写 warnings；
- 单页 PDF，纸幅准确，页脚标注「按 100% 打印」，附 0–10 格校准尺。

产物：step5/parts-sheet.png、step5/parts-sheet.pdf、step5/layout.json
"""

from __future__ import annotations

import time
from pathlib import Path

from PIL import Image, ImageDraw

try:
    from . import sheet_common as sc
except ImportError:  # 目录/脚本导入
    import sheet_common as sc

MARGIN_MM = 10
HEADER_MM = 24
FOOTER_MM = 22
MIN_CELL_MM = 4.0
MAX_CELL_MM = 8.0
CARD_STYLE_STEP3 = {
    "pad": 10,
    "title_px": 30,
    "meta_px": 21,
    "orient_px": 21,
    "legend_px": 19,
    "gap": 5,
    "border": 2,
}
PAPER_BG = (252, 250, 245)
INK = (42, 34, 26)
INK_SOFT = (104, 90, 74)
ACCENT = (172, 72, 44)


def _palette_from_parts(parts: list, model, project_dir):
    """优先 model.palette；否则用 parts.localPalette 重组。"""
    if isinstance(model, dict) and model.get("palette"):
        return sc.resolve_palette(model, project_dir)
    found = {}
    for part in parts:
        for entry in part.get("localPalette") or []:
            p = entry.get("p")
            if isinstance(p, int) and p >= 0:
                found[p] = entry
    if not found:
        return sc.resolve_palette({"palette": []})
    size = max(found) + 1
    palette = []
    for idx in range(size):
        entry = found.get(idx)
        if entry:
            rgb = sc.hex_to_rgb(entry.get("hex")) or sc.fallback_color(idx)
            palette.append({"code": str(entry.get("code") or f"C{idx + 1}"),
                            "hex": sc.rgb_to_hex(rgb), "rgb": rgb})
        else:
            rgb = sc.fallback_color(idx)
            palette.append({"code": f"C{idx + 1}", "hex": sc.rgb_to_hex(rgb), "rgb": rgb})
    return palette


def _count_beads(parts) -> int:
    return sum(sc.part_bead_count(p) for p in parts)


def _plan_layout(parts, palette, symbols, settings, requested_paper, warnings):
    """在纸张序列里从大到小找「格距 + 分组装箱」都可行的方案。

    v2：件数多时按 kind 分组（主板/锁条/H卡/封边/键件），每组一行小标题；
    >24 件自动用简化卡片（无卡片内符号表、字号 0.82 倍）以便尽量留在 A3/A2。
    """
    dpi = int(settings.get("dpi") or 300)
    orientation = str(settings.get("paper_orientation") or "landscape")
    chain = sc.paper_chain(requested_paper)
    min_cell_px = max(1, sc.mm_to_px(MIN_CELL_MM, dpi))
    max_cell_px = max(min_cell_px, sc.mm_to_px(MAX_CELL_MM, dpi))
    simple = len(parts) > 24
    style = dict(CARD_STYLE_STEP3)
    if simple:
        for key in ("pad", "title_px", "meta_px", "orient_px", "legend_px", "gap"):
            style[key] = max(2, int(round(style[key] * 0.82)))
    group_title_font = sc.load_font(26, bold=True)
    group_title_h = sc.text_line_h(group_title_font) + sc.mm_to_px(1.2, dpi)
    group_gap = sc.mm_to_px(2, dpi)
    groups = sc.group_parts_by_kind(parts)
    ordered_parts = [part for group in groups for part in group["parts"]]
    last_error = None
    for paper in chain:
        page = sc.paper_geometry(paper, orientation, dpi, settings)
        margin = sc.mm_to_px(MARGIN_MM, dpi)
        header_h = sc.mm_to_px(HEADER_MM, dpi)
        footer_h = sc.mm_to_px(FOOTER_MM, dpi)
        content_x = margin
        content_y = margin + header_h
        content_w = page["w_px"] - 2 * margin
        content_h = page["h_px"] - 2 * margin - header_h - footer_h
        if content_w <= 0 or content_h <= 0:
            last_error = f"纸张 {paper} 可用区域为负"
            continue
        cell_px = max_cell_px
        found = None
        while cell_px >= min_cell_px:
            layouts = [sc.PieceCardLayout(part, cell_px,
                                          None if simple else palette, symbols, style,
                                          detail=not simple)
                       for part in ordered_parts]
            offset = 0
            group_specs = []
            for group in groups:
                n = len(group["parts"])
                sub = layouts[offset:offset + n]
                offset += n
                group_specs.append({
                    "key": group["key"], "label": group["label"],
                    "rects": [(layout.width, layout.height) for layout in sub],
                })
            packed = sc.pack_grouped(group_specs, content_w, content_h,
                                     hgap=sc.mm_to_px(6, dpi), vgap=sc.mm_to_px(6, dpi),
                                     title_h=group_title_h, group_gap=group_gap)
            if packed is not None:
                positions, groups_out, block_w, block_h = packed
                found = {
                    "paper": page,
                    "cell_px": cell_px,
                    "simple": simple,
                    "layouts": layouts,
                    "parts": ordered_parts,
                    "positions": positions,
                    "groups": groups_out,
                    "group_title_h": group_title_h,
                    "group_title_font": group_title_font,
                    "group_gap": group_gap,
                    "block_w": block_w,
                    "block_h": block_h,
                    "content": {"x": content_x, "y": content_y, "w": content_w, "h": content_h},
                }
                break
            cell_px -= max(2, sc.mm_to_px(0.3, dpi))
        if found is None:
            last_error = f"{paper} 在格距 ≥{MIN_CELL_MM:g}mm 时仍放不下全部零件"
            continue
        if paper != requested_paper:
            warnings.append(
                f"设定纸幅 {requested_paper} 在格距 ≥{MIN_CELL_MM:g}mm 时放不下全部零件，"
                f"已自动升档为 {paper}（单页），请按实际纸幅打印"
            )
        if simple:
            warnings.append("件数较多：零件卡片使用简化版式（无卡片内符号表），符号见总图/右侧色表")
        return found
    raise RuntimeError(last_error or "纸幅不足，无法排下全部零件（已试到 A1）")


def _render_sheet(parts, palette, symbols, layout, settings, page, warnings, title, subtitle,
                  meta=None):
    img = Image.new("RGB", (page["w_px"], page["h_px"]), PAPER_BG)
    draw = ImageDraw.Draw(img)
    dpi = page["dpi"]
    margin = sc.mm_to_px(MARGIN_MM, dpi)
    # ---------- 页眉 ----------
    title_font = sc.load_font(52, bold=True)
    sub_font = sc.load_font(24)
    info_font = sc.load_font(23)
    draw.text((margin, margin + sc.mm_to_px(2, dpi)), title, font=title_font, fill=INK)
    draw.text((margin, margin + sc.mm_to_px(13, dpi)), subtitle, font=sub_font, fill=INK_SOFT)
    info = (f'{page["name"]} {page["w_mm"]:g}×{page["h_mm"]:g} mm · {page["dpi"]} dpi · '
            f'格距 {sc.px_to_mm(layout["cell_px"], dpi):g} mm · 单页')
    info_w = sc.text_size(draw, info, info_font)[0]
    draw.text((page["w_px"] - margin - info_w, margin + sc.mm_to_px(4, dpi)), info,
              font=info_font, fill=INK_SOFT)
    rule_y = margin + sc.mm_to_px(HEADER_MM - 3, dpi)
    draw.line([margin, rule_y, page["w_px"] - margin, rule_y], fill=(196, 184, 168), width=2)

    # ---------- 零件卡片 ----------
    content = layout["content"]
    dx = content["x"] + (content["w"] - layout["block_w"]) // 2
    dy = content["y"] + (content["h"] - layout["block_h"]) // 2
    for card, (px, py) in zip(layout["layouts"], layout["positions"]):
        card.draw(draw, dx + px, dy + py, palette)
    # kind 分组小标题（主板/锁条/H卡/封边/键件）
    title_font = layout.get("group_title_font")
    if title_font:
        for group in layout.get("groups") or []:
            ty = dy + int(group["title_y"])
            gx = dx + (layout["block_w"] - int(group["block_w"])) // 2
            color = sc.KIND_COLORS.get(group.get("key"), (110, 96, 80))
            draw.rounded_rectangle([gx, ty + 2, gx + 10, ty + int(layout["group_title_h"]) - 6],
                                   radius=3, fill=color)
            draw.text((gx + 16, ty), f'{group.get("label")}（{group.get("count")} 件）',
                      font=title_font, fill=(56, 44, 32))
            line_y = ty + int(layout["group_title_h"]) - 4
            draw.line([gx + 16, line_y, gx + int(group["block_w"]), line_y],
                      fill=(214, 202, 186), width=1)

    # ---------- 页脚 ----------
    footer_top = page["h_px"] - margin - sc.mm_to_px(FOOTER_MM - 3, dpi)
    draw.line([margin, footer_top, page["w_px"] - margin, footer_top], fill=(196, 184, 168), width=2)
    bead_mm = float(settings.get("bead_mm") or 5.0)
    ruler_font = sc.load_font(20)
    ruler = sc.draw_ruler(draw, margin, footer_top + sc.mm_to_px(3, dpi), bead_mm, dpi,
                          cells=10, font=ruler_font, color=INK_SOFT,
                          max_width=sc.mm_to_px(120, dpi))
    note_font = sc.load_font(21)
    note_x = margin + ruler["w"] + sc.mm_to_px(12, dpi)
    line1 = f"按 100% 打印（实际尺寸）· 1 格 = {bead_mm:g} mm · 每格 1 颗豆"
    meta = meta or {}
    kind_text = meta.get("kind_text") or ""
    hollow = int(meta.get("hollow") or 0)
    shell = int(meta.get("shell_beads") or _count_beads(parts))
    model_beads = int(meta.get("model_beads") or shell)
    if kind_text:
        line2 = (f'共 {len(parts)} 件（{kind_text}）· 壳层 {shell} 颗 · '
                 f'模型 {model_beads} 颗' + (f'（中空挖除 {hollow} 颗）' if hollow else "")
                 + f' · 生成 {sc.now_stamp()} · BeVoxel v{sc.VERSION}（数字样稿，未实测）')
    else:
        line2 = (f'共 {len(parts)} 件 · {_count_beads(parts)} 颗豆 · '
                 f'生成 {sc.now_stamp()} · BeVoxel v{sc.VERSION}（数字样稿，未实测）')
    draw.text((note_x, footer_top + sc.mm_to_px(4, dpi)), line1, font=sc.load_font(25, bold=True), fill=ACCENT)
    comb = (meta or {}).get("comb") or {}
    if comb:
        line2 += (f' · 单平面不可折面 · 梳齿{comb.get("teeth", 0)}/槽{comb.get("slots", 0)}'
                  f'（□=槽位）')
    draw.text((note_x, footer_top + sc.mm_to_px(12, dpi)), line2, font=note_font, fill=INK_SOFT)
    return img


def run_step5(project_dir, settings: dict = None) -> dict:
    start = time.time()
    project_dir = Path(project_dir)
    step_dir = project_dir / "step5"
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
        log.append(f"step5 start {sc.now_iso()}")
        parts_doc, parts_path = sc.load_parts(project_dir)
        if parts_doc is None:
            return finish({"ok": False, "error": "需要先完成步骤3（缺少 step3/parts.json）",
                           "artifacts": {}, "stats": {}, "warnings": []})
        parts = [p for p in (parts_doc.get("parts") or []) if p.get("grid")]
        parts = sc.order_parts_for_sheet(parts)
        if not parts:
            return finish({"ok": False, "error": "步骤3 parts.json 没有可排版的零件",
                           "artifacts": {}, "stats": {}, "warnings": []})
        log.append(f"input: {parts_path}, parts={len(parts)}")
        model, _model_path = sc.load_model(project_dir)
        palette = _palette_from_parts(parts, model, project_dir)
        stats_by_color = (parts_doc.get("stats") or {}).get("by_color")
        entries, symbols = sc.symbols_from_parts(parts, palette, stats_by_color)
        log.append(f"palette={len(palette)}, colors_used={len(entries)}")

        requested_paper = str(settings.get("paper") or "A3").upper()
        if requested_paper not in sc.PAPER_SIZES_MM and requested_paper != "CUSTOM":
            warnings.append(f"未知纸幅 {requested_paper}，按 A3 处理")
            requested_paper = "A3"
        elif requested_paper == "CUSTOM":
            requested_paper = "custom"
        layout = _plan_layout(parts, palette, symbols, settings, requested_paper, warnings)
        page = layout["paper"]
        cell_px = layout["cell_px"]
        cell_mm = sc.px_to_mm(cell_px, page["dpi"])
        log.append(f"paper={page['name']} {page['w_mm']}x{page['h_mm']}mm "
                   f"cell={cell_mm}mm ({cell_px}px) parts={len(parts)}")

        # 校验排版结果
        content = layout["content"]
        rects = []
        for card, (px, py) in zip(layout["layouts"], layout["positions"]):
            gx = content["x"] + (content["w"] - layout["block_w"]) // 2 + px
            gy = content["y"] + (content["h"] - layout["block_h"]) // 2 + py
            rects.append((gx, gy, card.width, card.height))
        placement_checks = _check_placement(rects, page, margin_px=sc.mm_to_px(MARGIN_MM, page["dpi"]))
        if not placement_checks["ok"]:
            return finish({"ok": False,
                           "error": "零件排版越界/重叠：" + "; ".join(placement_checks["problems"]),
                           "artifacts": {}, "stats": {}, "warnings": warnings})

        total_beads = _count_beads(parts)
        project = sc.project_name(project_dir)
        decomp = parts_doc.get("decomp") or {}
        pstats = parts_doc.get("stats") or {}
        kinds = pstats.get("kinds") or {}
        kind_text = " + ".join(f"{sc.KIND_LABELS.get(k, k)}{v}"
                               for k, v in sorted(kinds.items(),
                                                  key=lambda kv: sc.KIND_ORDER.get(kv[0], 9)) if v)
        shell_beads = int(decomp.get("shell_beads") or pstats.get("shell_beads") or total_beads)
        model_beads = int(pstats.get("beads_model") or shell_beads)
        hollow = int(decomp.get("hollow_removed") or pstats.get("hollow_removed") or 0)
        planes = sorted({str(p.get("plane")) for p in parts})
        title = "步骤5 · 零件排版图 · v5 单平面壳板 + 交错梳齿（单页）"
        hollow_txt = (f" · 挖空中空 {hollow} 颗" if hollow else "")
        comb = pstats.get("comb") or {}
        inference = sc.inferred_views_note(model)
        subtitle = (f"{project} · 全部零件 {len(parts)} 件（{kind_text}）· 壳层 {shell_beads} 颗"
                    f"（模型 {model_beads} 颗{hollow_txt}）· {len(entries)} 色 · "
                    f"平面 {'/'.join(planes)} · 单平面件（每片仅一个平面，不可折面） · "
                    + (f"{inference} · " if inference else "") +
                    f"梳齿{comb.get('teeth', 0)}/槽{comb.get('slots', 0)}（□=槽位） · "
                    f"件号/尺寸/份数/↑朝上边/孔位○/空格· · 符号全局唯一")
        if not decomp:
            subtitle = (f"{project} · 全部零件 {len(parts)} 件 · {total_beads} 颗豆 · "
                        f"{len(entries)} 色 · 件号/尺寸/份数/↑朝上边/孔位○/空格· · 符号全局唯一")
        layout_meta = {"kind_text": kind_text, "shell_beads": shell_beads,
                       "model_beads": model_beads, "hollow": hollow, "decomp": decomp,
                       "comb": comb}
        img = _render_sheet(parts, palette, symbols, layout, settings, page, warnings, title,
                            subtitle, layout_meta)

        png_path = step_dir / "parts-sheet.png"
        pdf_path = step_dir / "parts-sheet.pdf"
        img.save(png_path, "PNG")
        sc.save_pdf(img, pdf_path, page["dpi"])
        pdf_info = sc.inspect_pdf(pdf_path)
        log.append(f"pdf: pages={pdf_info.get('pages')} size={pdf_info.get('w_mm')}x{pdf_info.get('h_mm')}mm")
        if pdf_info.get("pages") != 1:
            warnings.append(f"PDF 页数异常（{pdf_info.get('pages')} 页），预期 1 页")
        if pdf_info.get("w_mm") and abs(pdf_info["w_mm"] - page["w_mm"]) > 0.5:
            warnings.append(f"PDF 纸幅 {pdf_info['w_mm']}mm 与设定 {page['w_mm']}mm 不一致")
        if pdf_info.get("h_mm") and abs(pdf_info["h_mm"] - page["h_mm"]) > 0.5:
            warnings.append(f"PDF 纸幅 {pdf_info['h_mm']}mm 与设定 {page['h_mm']}mm 不一致")

        pieces = []
        for part, (px, py), card in zip(layout.get("parts") or parts, layout["positions"],
                                        layout["layouts"]):
            gx = content["x"] + (content["w"] - layout["block_w"]) // 2 + px
            gy = content["y"] + (content["h"] - layout["block_h"]) // 2 + py
            pieces.append({
                "id": part.get("id"),
                "name": part.get("name"),
                "plane": part.get("plane"),
                "x_mm": sc.px_to_mm(gx, page["dpi"]),
                "y_mm": sc.px_to_mm(gy, page["dpi"]),
                "w_mm": sc.px_to_mm(card.width, page["dpi"]),
                "h_mm": sc.px_to_mm(card.height, page["dpi"]),
                "cell_mm": cell_mm,
                "cols": int(part.get("cols") or 0),
                "rows": int(part.get("rows") or 0),
                "qty": int(part.get("qty") or 1),
                "beads": sc.part_bead_count(part),
                "kind": sc.part_kind(part),
                "normal": part.get("normal") or sc.PLANE_NORMAL.get(part.get("plane"), "Y"),
                "insert_dir": part.get("insert_dir") or [0, 0, 0],
                "interlocks": len(part.get("interlocks") or []),
                "slots": len(sc.part_slot_cells(part)),
                "teeth": int(sc.part_comb_stats(part).get("teeth") or 0),
                "single_plane": bool(part.get("single_plane", True)),
                "group": sc.group_parts_by_kind([part])[0]["label"] if part else "",
            })
        layout_doc = {
            "version": 1,
            "generated_at": sc.now_iso(),
            "project": project,
            "paper": {
                "name": page["name"],
                "w_mm": page["w_mm"],
                "h_mm": page["h_mm"],
                "orientation": page["orientation"],
                "dpi": page["dpi"],
            },
            "cell_mm": cell_mm,
            "cell_px": cell_px,
            "pieces": pieces,
            "groups": [
                {"key": g.get("key"), "label": g.get("label"), "count": g.get("count"),
                 "y_mm": sc.px_to_mm(content["y"] + (content["h"] - layout["block_h"]) // 2
                                     + int(g["title_y"]), page["dpi"])}
                for g in (layout.get("groups") or [])
            ],
            "cell_px": cell_px,
            "simple_cards": bool(layout.get("simple")),
            "pages": 1,
            "pdf": {"pages": pdf_info.get("pages"), "w_mm": pdf_info.get("w_mm"),
                    "h_mm": pdf_info.get("h_mm")},
            "symbols": [{"symbol": e["symbol"], "code": e["code"], "hex": e["hex"],
                         "count": e["count"]} for e in entries],
            "stats": {
                "parts_total": len(parts),
                "beads_total": total_beads,
                "colors_used": len(entries),
                "kinds": kinds,
                "shell_beads": shell_beads,
                "model_beads": model_beads,
                "hollow_removed": hollow,
                "interlock_edges": int(decomp.get("interlock_edges") or 0),
                "deck": ("v4_single_plane_comb" if (parts_doc.get("stats") or {}).get("comb")
                         else "v3_box_shell_flat" if decomp else "v1_layers"),
                "single_plane_ok": bool((parts_doc.get("stats") or {}).get("single_plane_ok")),
                "comb": (parts_doc.get("stats") or {}).get("comb") or {},
                "v4_checks": {k: (parts_doc.get("decompose_validation") or {}).get(k)
                              for k in ("single_plane_ok", "comb_ok", "edge_lock_ok")},
            },
            "placement_checks": placement_checks,
            "warnings": warnings,
        }
        sc.save_json(step_dir / "layout.json", layout_doc)
        log.append(f"wrote {png_path}, {pdf_path}, {step_dir / 'layout.json'}")
        if warnings:
            log.append("warnings: " + " | ".join(warnings))
        return finish({
            "ok": True,
            "error": None,
            "artifacts": {
                "png": "step5/parts-sheet.png",
                "pdf": "step5/parts-sheet.pdf",
                "layout": "step5/layout.json",
            },
            "stats": {
                "parts_total": len(parts),
                "beads_total": total_beads,
                "colors_used": len(entries),
                "cell_mm": cell_mm,
                "paper": page["name"],
                "paper_w_mm": page["w_mm"],
                "paper_h_mm": page["h_mm"],
                "dpi": page["dpi"],
                "pdf_pages": pdf_info.get("pages"),
                "png_px": [page["w_px"], page["h_px"]],
            },
            "warnings": warnings,
        })
    except Exception as exc:  # 不得 raise 到 HTTP 层
        log.append(sc.traceback_text())
        return finish({"ok": False,
                       "error": f"步骤5 内部错误：{type(exc).__name__}: {exc}",
                       "artifacts": {}, "stats": {}, "warnings": warnings})


def _check_placement(rects, page, margin_px=118):
    """排版结果自检：全部件在纸内、互不重叠。"""
    problems = []
    page_w, page_h = page["w_px"], page["h_px"]
    for (x, y, w, h) in rects:
        if x < 0 or y < 0 or x + w > page_w or y + h > page_h:
            problems.append(f"越界 ({x},{y},{w},{h})")
    n = len(rects)
    for i in range(n):
        x1, y1, w1, h1 = rects[i]
        for j in range(i + 1, n):
            x2, y2, w2, h2 = rects[j]
            if x1 < x2 + w2 and x2 < x1 + w1 and y1 < y2 + h2 and y2 < y1 + h1:
                problems.append(f"重叠 #{i} 与 #{j}")
    return {"ok": not problems, "problems": problems[:8]}


# 兼容别名（旧名；产物仍写 step5/）
def run_step3(project_dir, settings: dict = None) -> dict:
    """已迁移为步骤5 零件排版图；旧调用走别名。"""
    return run_step5(project_dir, settings)


# 兼容旧调用名（历史脚本/旧代码）
def run_step4(project_dir, settings: dict = None):
    return run_step5(project_dir, settings)
