#!/usr/bin/env python3
"""步骤 2/3/4 自测：fixture（自造模型）+ 真实 step1/model.json（存在则跑）。

断言：
- 步骤2：拆件守恒（件非空格 + 销格 = 模型体素）、无重复占格、
  每件 grid + origin 整数刚性回放后与模型一致（颜色/位置）、
  销件 YROD 长度=D、孔位与销格一一对应、exploded.json 覆盖全部零件；
- 步骤3：单页 PDF（/Type /Page 计数=1）、纸幅准确、所有件在纸内不重叠、
  格距 ≥4mm、件数与 beads 合计正确；
- 步骤4：五个视图 PNG、legend.json 色表合计=模型颗数、符号全局唯一、
  checks 字段如实、单页 PDF、纸幅准确、总图 PNG 尺寸=纸幅像素；
- 门禁：缺少前置步骤时返回 ok:false 且 error 可读；
- 输出产物路径清单。

用法：
    /Users/bytedance/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/python/bin/python3 \
        scripts/test_steps234.py [--blender]

可重复运行：产物写 data/fixtures/projects/<name>/，每次先清空重建。
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import traceback
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from pipeline.parts_build import run_step2  # noqa: E402
from pipeline.sheet_parts import run_step3  # noqa: E402
from pipeline.sheet_final import run_step4  # noqa: E402
from pipeline import sheet_common as sc  # noqa: E402

FIXTURE_MODEL = ROOT / "data" / "fixtures" / "fixture-model.json"
PROJECTS_DIR = ROOT / "data" / "fixtures" / "projects"
PAPER_WANTED = "A3"
SETTINGS = {
    "paper": PAPER_WANTED,
    "paper_orientation": "landscape",
    "dpi": 300,
    "bead_mm": 5.0,
    "pin_count": "auto",
    "render_engine": "builtin",
    "mode": "relief",
    "depth": 4,
    "max_colors": 24,
}

results = []  # (ok, label, detail)


def check(cond, label, detail=""):
    results.append((bool(cond), label, detail))
    mark = "PASS" if cond else "FAIL"
    print(f"  [{mark}] {label}" + (f" — {detail}" if detail else ""))
    return bool(cond)


def section(title):
    print(f"\n=== {title} ===")


def prepare_project(name: str, model_src: Path, palette_src: Path = None,
                    meta_src: Path = None) -> Path:
    proj = PROJECTS_DIR / name
    if proj.exists():
        shutil.rmtree(proj)
    (proj / "step1").mkdir(parents=True)
    shutil.copy(model_src, proj / "step1" / "model.json")
    if palette_src and palette_src.exists():
        shutil.copy(palette_src, proj / "palette.json")
    else:
        model = json.loads((proj / "step1" / "model.json").read_text(encoding="utf-8"))
        (proj / "palette.json").write_text(json.dumps(
            {"name": "fixture", "colors": model.get("palette") or []}, ensure_ascii=False),
            encoding="utf-8")
    if meta_src and meta_src.exists():
        shutil.copy(meta_src, proj / "meta.json")
    else:
        (proj / "meta.json").write_text(json.dumps(
            {"id": name, "name": f"自测-{name}", "settings": SETTINGS},
            ensure_ascii=False, indent=2), encoding="utf-8")
    return proj


# ---------------------------------------------------------------------------
# 版式防溢出检查（像素级）
# ---------------------------------------------------------------------------


def check_gap_clean(image_path: Path, pieces_px: list, band_h: int, label: str,
                    stop_y: int = None):
    """卡片下缘与下一行之间必须是干净的纸色：文字/网格溢出会落进这个间隙。"""
    img = np.asarray(Image.open(image_path).convert("RGB")).astype(int)
    bg = np.array([252, 250, 245])
    bad = []
    for piece in pieces_px:
        x0 = int(piece["x"]) + 5
        y0 = int(piece["y"])
        x1 = x0 + max(1, int(piece["w"]) - 10)
        band_top = y0 + int(piece["h"]) + 3
        band_bottom = min(band_top + band_h, img.shape[0])
        if stop_y is not None:
            band_bottom = min(band_bottom, max(band_top, stop_y))
        if band_bottom <= band_top or x1 <= x0:
            continue
        sub = img[band_top:band_bottom, x0:x1]
        diff = np.abs(sub - bg).sum(axis=2)
        n = int((diff > 12).sum())
        if n > 0:
            ys, _xs = np.where(diff > 12)
            bad.append((piece.get("id"), n, band_top + int(ys.min()), band_top + int(ys.max())))
    check(not bad, f"{label} 卡片内容不越过卡片框（下缘间隙干净）", str(bad[:4]))
    return not bad


def check_card_heights(parts, pieces, cell_px, style, palette, symbols, dpi, label):
    """独立重建卡片布局，断言 layout 记录的 h 与卡片实际内容高度一致。"""
    from pipeline import sheet_common as sc_inner
    ok = True
    details = []
    for part, piece in zip(parts, pieces):
        card = sc_inner.PieceCardLayout(part, cell_px, palette, symbols, style)
        expected_h = int(round(piece["h_mm"] * dpi / 25.4)) if "h_mm" in piece else int(piece["h"])
        if abs(card.height - expected_h) > 2 or card.content_height() != card.height:
            ok = False
            details.append(f"{part.get('id')}: card={card.height} layout={expected_h}")
    check(ok, f"{label} 卡片高度 = 实际内容高度", "；".join(details[:3]))
    return ok


# ---------------------------------------------------------------------------
# 独立回放（不依赖被测模块的 helper，避免同源 bug）
# ---------------------------------------------------------------------------


def replay_parts(parts_doc: dict):
    """按 CONTRACT §2/3.5 独立回放：返回 (seen, dup, color_mismatch, problems)。"""
    seen = {}
    dup = []
    color_mismatch = []
    problems = []
    for part in parts_doc.get("parts") or []:
        pid = part.get("id")
        cols, rows = int(part.get("cols") or 0), int(part.get("rows") or 0)
        origin = part.get("origin") or []
        grid = part.get("grid") or []
        if len(origin) != 3 or any(not isinstance(v, int) for v in origin):
            problems.append(f"{pid} origin 非整数三元组: {origin}")
            continue
        if len(grid) != rows or any(len(row) != cols for row in grid):
            problems.append(f"{pid} grid 行列 {len(grid)}x"
                            f"{set(len(r) for r in grid)} 与 cols/rows {cols}x{rows} 不一致")
        ox, oy, oz = origin
        if part.get("plane") == "YROD":
            if rows != 1:
                problems.append(f"{pid} YROD rows={rows} 应为 1")
            for col, p in enumerate(grid[0] if grid else []):
                if isinstance(p, int) and p >= 0:
                    world = (ox, oy + col, oz)
                    if world in seen:
                        dup.append(world)
                    seen[world] = p
        else:
            for row, line in enumerate(grid):
                for col, p in enumerate(line):
                    if isinstance(p, int) and p >= 0:
                        world = (ox + col, oy, oz - row)
                        if world in seen:
                            dup.append(world)
                        seen[world] = p
    return seen, dup, color_mismatch, problems


def verify_step2(proj: Path, model: dict, settings: dict) -> dict:
    r = run_step2(proj, settings)
    check(r.get("ok") is True, "run_step2 ok", str(r.get("error") or ""))
    for key in ("parts", "exploded", "preview"):
        rel = (r.get("artifacts") or {}).get(key)
        check(bool(rel) and (proj / rel).exists(), f"step2 产物 {key}", str(rel))
    check((proj / "step2" / "step2.log").exists(), "step2 日志 step2.log")
    if not r.get("ok"):
        return r

    parts_doc = json.loads((proj / "step2" / "parts.json").read_text(encoding="utf-8"))
    exploded = json.loads((proj / "step2" / "exploded.json").read_text(encoding="utf-8"))
    expected = {(int(v[0]), int(v[1]), int(v[2])): int(v[3]) for v in model["voxels"]}
    size = model["size"]
    seen, dup, mismatch, problems = replay_parts(parts_doc)

    check(parts_doc.get("size") == {"w": size["w"], "h": size["h"], "d": size["d"]},
          "parts.json size 与模型一致", str(parts_doc.get("size")))
    check(not dup, "无重复占格", f"dup={len(dup)}")
    check(not mismatch, "回放颜色一致", f"mismatch={len(mismatch)}")
    check(not problems, "grid/origin 结构合法", "；".join(problems[:3]))
    check(set(seen.keys()) == set(expected.keys()), "grid+origin 回放 = 模型体素集合",
          f"回放 {len(seen)} / 模型 {len(expected)}")
    plate_seen = {}
    for part in parts_doc["parts"]:
        if part.get("plane") == "YROD":
            continue
        origin = part.get("origin") or []
        for row, line in enumerate(part.get("grid") or []):
            for col, val in enumerate(line):
                if isinstance(val, int) and val >= 0:
                    plate_seen[(origin[0] + col, origin[1], origin[2] - row)] = val
    check(plate_seen and all(expected.get(k) == v for k, v in plate_seen.items()),
          "板片回放颜色 = 模型颜色", f"{len(plate_seen)} 格")

    # 守恒：件非空格 + 销格 = 模型体素数
    part_cells = sum(1 for part in parts_doc["parts"] if part["plane"] != "YROD"
                     for row in part["grid"] for p in row if isinstance(p, int) and p >= 0)
    pin_cells = sum(1 for part in parts_doc["parts"] if part["plane"] == "YROD"
                    for row in part["grid"] for p in row if isinstance(p, int) and p >= 0)
    check(part_cells + pin_cells == len(expected), "守恒：件非空格 + 销格 = 模型体素",
          f"{part_cells}+{pin_cells}={part_cells + pin_cells} / {len(expected)}")

    # 孔位 / 销
    d = int(size["d"])
    pins = [p for p in parts_doc["parts"] if p.get("plane") == "YROD"]
    check(all(int(p["cols"]) == d and int(p["rows"]) == 1 for p in pins),
          "销件均为 1×D YROD", f"pins={len(pins)} D={d}")
    holes = [(int(h[0]), int(h[1])) for p in parts_doc["parts"] if p["plane"] != "YROD"
             for h in (p.get("holes") or [])]
    check(len(holes) == len(pins) * d, "孔位数 = 销数×D", f"{len(holes)} / {len(pins) * d}")
    check(len(parts_doc.get("pins") or []) == len(pins), "parts.json pins 元数据齐全")

    # 统计
    stats = parts_doc.get("stats") or {}
    by_color_total = sum(int(e.get("count") or 0) for e in (stats.get("by_color") or []))
    check(int(stats.get("beads_total") or 0) == len(expected), "stats.beads_total = 模型体素",
          f"{stats.get('beads_total')} / {len(expected)}")
    check(by_color_total == len(expected), "stats.by_color 合计 = 模型体素",
          f"{by_color_total} / {len(expected)}")
    check(int(stats.get("parts_total") or 0) == len(parts_doc["parts"]),
          "stats.parts_total = 零件数")

    # 零件数 = 各层连通分量数 + 销数（独立数一遍）
    from collections import deque
    layer_cells = {}
    for (x, y, z) in expected:
        layer_cells.setdefault(y, set()).add((x, z))
    pin_positions = {(p["origin"][0], p["origin"][2]) for p in pins}
    comp_total = 0
    for y, cells in layer_cells.items():
        rest = set(cells)
        rest -= pin_positions  # 挖孔不影响连通分量数（销位选的时候已保证）
        while rest:
            start = rest.pop()
            q = deque([start])
            while q:
                cx, cz = q.popleft()
                for nb in ((cx + 1, cz), (cx - 1, cz), (cx, cz + 1), (cx, cz - 1)):
                    if nb in rest:
                        rest.discard(nb)
                        q.append(nb)
            comp_total += 1
    plates = [p for p in parts_doc["parts"] if p.get("plane") != "YROD"]
    check(len(plates) == comp_total, "件数 = 各层 4 邻接连通分量数",
          f"plates={len(plates)} comps={comp_total}")

    # 爆炸图
    ex_ids = {p["id"] for p in exploded.get("parts") or []}
    part_ids = {p["id"] for p in parts_doc["parts"]}
    check(ex_ids == part_ids, "exploded.parts 覆盖全部零件", f"{len(ex_ids)} / {len(part_ids)}")
    check(all(len(p.get("offset") or []) == 3 for p in exploded.get("parts") or []),
          "exploded offset 均为 3 元组")
    covered = set()
    for step in exploded.get("assembly") or []:
        covered.update(step.get("parts") or [])
    check(part_ids <= covered, "装配步骤覆盖全部零件", f"{len(covered)} / {len(part_ids)}")
    check(any("销" in (s.get("text") or "") for s in exploded.get("assembly") or [])
          or not pins, "装配文本包含穿销说明")

    # 预览图非空
    preview = proj / (r["artifacts"]["preview"])
    if preview.exists():
        img = Image.open(preview)
        check(img.size[0] > 200 and img.size[1] > 200, "parts-preview.png 尺寸有效", str(img.size))
    return r


def verify_pdf(path: Path, paper: dict, label: str):
    info = sc.inspect_pdf(path)
    check(info.get("pages") == 1, f"{label} PDF 单页", f"pages={info.get('pages')}")
    ok_w = info.get("w_mm") is not None and abs(info["w_mm"] - paper["w_mm"]) <= 0.6
    ok_h = info.get("h_mm") is not None and abs(info["h_mm"] - paper["h_mm"]) <= 0.6
    check(ok_w and ok_h, f"{label} PDF 纸幅准确",
          f"{info.get('w_mm')}x{info.get('h_mm')} mm / 期望 {paper['w_mm']}x{paper['h_mm']}")
    return info


def verify_step3(proj: Path, model: dict, settings: dict) -> dict:
    r = run_step3(proj, settings)
    check(r.get("ok") is True, "run_step3 ok", str(r.get("error") or ""))
    for key in ("png", "pdf", "layout"):
        rel = (r.get("artifacts") or {}).get(key)
        check(bool(rel) and (proj / rel).exists(), f"step3 产物 {key}", str(rel))
    if not r.get("ok"):
        return r
    layout = json.loads((proj / "step3" / "layout.json").read_text(encoding="utf-8"))
    parts_doc = json.loads((proj / "step2" / "parts.json").read_text(encoding="utf-8"))
    page = sc.paper_geometry(layout["paper"]["name"], layout["paper"]["orientation"],
                             layout["paper"]["dpi"], settings)
    expected_beads = len(model["voxels"])
    check(layout.get("pages") == 1, "layout.pages = 1")
    check(int(layout.get("cell_mm") or 0) >= 4.0, "格距 ≥ 4mm", f"{layout.get('cell_mm')} mm")
    pieces = layout.get("pieces") or []
    check(len(pieces) == len(parts_doc["parts"]), "layout.pieces 覆盖全部零件",
          f"{len(pieces)} / {len(parts_doc['parts'])}")
    check(sum(int(p.get("beads") or 0) for p in pieces) == expected_beads,
          "layout 零件颗数合计 = 模型颗数")
    # 所有件在纸内、互不重叠（独立用 mm 判断）
    inside = all(0 <= p["x_mm"] and 0 <= p["y_mm"]
                 and p["x_mm"] + p["w_mm"] <= page["w_mm"] + 0.01
                 and p["y_mm"] + p["h_mm"] <= page["h_mm"] + 0.01 for p in pieces)
    check(inside, "所有件都在纸幅内")
    overlap = []
    for i in range(len(pieces)):
        a = pieces[i]
        for j in range(i + 1, len(pieces)):
            b = pieces[j]
            if (a["x_mm"] < b["x_mm"] + b["w_mm"] - 0.01 and b["x_mm"] < a["x_mm"] + a["w_mm"] - 0.01
                    and a["y_mm"] < b["y_mm"] + b["h_mm"] - 0.01
                    and b["y_mm"] < a["y_mm"] + a["h_mm"] - 0.01):
                overlap.append((a["id"], b["id"]))
    check(not overlap, "零件卡片互不重叠", str(overlap[:3]))
    # 实际纸幅 = layout 声明的纸幅
    verify_pdf(proj / "step3" / "parts-sheet.pdf", page, "step3")
    img = Image.open(proj / "step3" / "parts-sheet.png")
    check(img.size == (page["w_px"], page["h_px"]), "step3 PNG 像素 = 纸幅@dpi",
          f"{img.size} / {(page['w_px'], page['h_px'])}")
    # 防溢出：卡片高度=内容高度；卡片下缘间隙干净
    from pipeline.sheet_parts import CARD_STYLE_STEP3, _palette_from_parts
    parts = parts_doc["parts"]
    palette = _palette_from_parts(parts, model, proj)
    entries3, symbols3 = sc.symbols_from_parts(parts, palette,
                                               (parts_doc.get("stats") or {}).get("by_color"))
    px_per_mm = page["dpi"] / 25.4
    pieces_px = [{"id": p["id"], "x": p["x_mm"] * px_per_mm, "y": p["y_mm"] * px_per_mm,
                  "w": p["w_mm"] * px_per_mm, "h": p["h_mm"] * px_per_mm} for p in pieces]
    check_card_heights(parts, pieces, int(layout["cell_px"]), CARD_STYLE_STEP3,
                       palette, symbols3, page["dpi"], "step3")
    vgap_px = sc.mm_to_px(6, page["dpi"])
    from pipeline.sheet_parts import FOOTER_MM as S3_FOOTER_MM
    stop_y = (page["h_px"] - sc.mm_to_px(10, page["dpi"])
              - sc.mm_to_px(S3_FOOTER_MM - 3, page["dpi"]) - 2)
    check_gap_clean(proj / "step3" / "parts-sheet.png", pieces_px,
                    max(12, vgap_px - 12), "step3", stop_y=stop_y)
    if layout["paper"]["name"] != settings["paper"]:
        check(any("升档" in w for w in (layout.get("warnings") or [])),
              "纸幅升档有 warning 说明", str(layout.get("warnings")))
    return r


def verify_step4(proj: Path, model: dict, settings: dict) -> dict:
    r = run_step4(proj, settings)
    check(r.get("ok") is True, "run_step4 ok", str(r.get("error") or ""))
    arts = r.get("artifacts") or {}
    for key in ("png", "pdf", "legend"):
        check(bool(arts.get(key)) and (proj / arts[key]).exists(), f"step4 产物 {key}")
    for view in ("front", "right", "top", "iso", "exploded"):
        path = proj / "step4" / "views" / f"{view}.png"
        check(path.exists() and path.stat().st_size > 100, f"step4 视图 {view}.png")
    if not r.get("ok"):
        return r
    legend = json.loads((proj / "step4" / "legend.json").read_text(encoding="utf-8"))
    parts_doc = json.loads((proj / "step2" / "parts.json").read_text(encoding="utf-8"))
    expected_beads = len(model["voxels"])
    symbols = legend.get("symbols") or []
    check(int(legend.get("total") or 0) == expected_beads, "legend.total = 模型颗数",
          f"{legend.get('total')} / {expected_beads}")
    check(sum(int(s.get("count") or 0) for s in symbols) == expected_beads,
          "色表颗数合计 = 模型颗数")
    check(len({s["symbol"] for s in symbols}) == len(symbols), "符号全局唯一",
          f"{len(symbols)} 个符号")
    # 色表逐色颗数 = 从零件网格独立重算
    recomputed = {}
    for part in parts_doc["parts"]:
        for row in part["grid"]:
            for p in row:
                if isinstance(p, int) and p >= 0:
                    recomputed[p] = recomputed.get(p, 0) + 1
    by_code = {}
    for p, count in recomputed.items():
        code = None
        for part in parts_doc["parts"]:
            for entry in part.get("localPalette") or []:
                if entry.get("p") == p:
                    code = entry.get("code")
                    break
            if code:
                break
        if code:
            by_code[code] = by_code.get(code, 0) + count
    legend_counts = {s["code"]: int(s.get("count") or 0) for s in symbols}
    check(by_code == legend_counts, "色表逐色颗数 = 零件矩阵重算值",
          f"差异 {[(k, by_code.get(k), legend_counts.get(k)) for k in set(by_code) | set(legend_counts) if by_code.get(k) != legend_counts.get(k)][:3]}")
    checks = legend.get("checks") or {}
    for key in ("geometry_verified", "grid_verified", "assembly_path_verified"):
        check(checks.get(key) is True, f"legend.checks.{key} = true")
    check("未实测" in str(checks.get("physical_test") or ""),
          "legend.checks.physical_test 如实标注未实测", str(checks.get("physical_test")))
    check("模型" in str(checks.get("bead_calc") or ""), "legend.checks.bead_calc 说明",
          str(checks.get("bead_calc")))
    page = sc.paper_geometry(settings.get("paper", "A3"), settings.get("paper_orientation"),
                             settings.get("dpi"), settings)
    verify_pdf(proj / "step4" / "final-sheet.pdf", page, "step4")
    img = Image.open(proj / "step4" / "final-sheet.png")
    check(img.size == (page["w_px"], page["h_px"]), "step4 PNG 像素 = 纸幅@dpi",
          f"{img.size} / {(page['w_px'], page['h_px'])}")
    bead = legend.get("bead_layout") or {}
    bead_pieces = bead.get("pieces") or []
    check(len(bead_pieces) == len(parts_doc["parts"]), "step4 摆豆区覆盖全部零件",
          f"{len(bead_pieces)} / {len(parts_doc['parts'])}")
    if bead_pieces:
        from pipeline import sheet_common as sc_inner
        from pipeline.sheet_final import STEP4_CARD_STYLE
        parts = parts_doc["parts"]
        palette4 = sc.resolve_palette(model, proj)
        entries4, symbols4 = sc.symbols_from_parts(parts, palette4,
                                                   (parts_doc.get("stats") or {}).get("by_color"))
        card_palette = palette4 if bead.get("show_legend") else None
        check_card_heights(parts, bead_pieces, int(bead.get("cell_px") or 1),
                           STEP4_CARD_STYLE, card_palette, symbols4, page["dpi"], "step4 摆豆区")
        vgap4 = sc.mm_to_px(3, page["dpi"])
        from pipeline.sheet_final import FOOTER_MM as S4_FOOTER_MM
        stop_y4 = (page["h_px"] - sc.mm_to_px(10, page["dpi"])
                   - sc.mm_to_px(S4_FOOTER_MM, page["dpi"]) - 2)
        check_gap_clean(proj / "step4" / "final-sheet.png", bead_pieces,
                        max(10, vgap4 - 10), "step4 摆豆区", stop_y=stop_y4)
    return r


def verify_gates():
    section("门禁（缺少前置步骤）")
    empty = PROJECTS_DIR / "gate-empty"
    if empty.exists():
        shutil.rmtree(empty)
    empty.mkdir(parents=True)
    r = run_step2(empty, SETTINGS)
    check(r.get("ok") is False and "步骤1" in str(r.get("error")),
          "step2 无 model.json → ok:false + 提示", str(r.get("error")))
    r = run_step3(empty, SETTINGS)
    check(r.get("ok") is False and "步骤2" in str(r.get("error")),
          "step3 无 parts.json → ok:false + 提示", str(r.get("error")))
    r = run_step4(empty, SETTINGS)
    check(r.get("ok") is False and "步骤2" in str(r.get("error")),
          "step4 无 parts.json → ok:false + 提示", str(r.get("error")))


def collect_products(proj: Path) -> list:
    products = []
    for rel in ("step2/parts.json", "step2/exploded.json", "step2/parts-preview.png",
                "step3/parts-sheet.png", "step3/parts-sheet.pdf", "step3/layout.json",
                "step4/final-sheet.png", "step4/final-sheet.pdf", "step4/legend.json",
                "step4/views/front.png", "step4/views/right.png", "step4/views/top.png",
                "step4/views/iso.png", "step4/views/exploded.png"):
        path = proj / rel
        if path.exists():
            products.append(path)
    return products


def run_chain(name: str, model_src: Path, palette_src: Path = None,
              meta_src: Path = None, settings: dict = None, blender: bool = False,
              test_paper_upgrade: bool = False):
    settings = dict(settings or SETTINGS)
    section(f"项目 {name}（{model_src.name}）")
    proj = prepare_project(name, model_src, palette_src, meta_src)
    model = json.loads((proj / "step1" / "model.json").read_text(encoding="utf-8"))
    print(f"  模型: {model['size']['w']}×{model['size']['h']}×{model['size']['d']} "
          f"体素={len(model['voxels'])} 色={model['stats'].get('colors_used')}")
    r2 = verify_step2(proj, model, settings)
    if not r2.get("ok"):
        return proj, r2, None, None
    r3 = verify_step3(proj, model, settings)
    if test_paper_upgrade:
        # 纸幅不足时应自动升档并写 warning，且仍是单页 PDF
        r_a4 = run_step3(proj, dict(settings, paper="A4"))
        check(r_a4.get("ok") is True, "A4 纸幅回归 ok", str(r_a4.get("error")))
        if r_a4.get("ok"):
            layout_a4 = json.loads((proj / "step3" / "layout.json").read_text(encoding="utf-8"))
            page_a4 = layout_a4["paper"]
            upgraded = page_a4["name"] != "A4"
            if upgraded:
                check(any("升档" in str(w) for w in (r_a4.get("warnings") or [])),
                      "A4 放不下时自动升档 + warning", str(r_a4.get("warnings"))[:1])
            pdf_a4 = sc.inspect_pdf(proj / "step3" / "parts-sheet.pdf")
            check(pdf_a4.get("pages") == 1, "升档后仍单页 PDF", f"pages={pdf_a4.get('pages')}")
            check(pdf_a4.get("w_mm") is not None
                  and abs(pdf_a4["w_mm"] - page_a4["w_mm"]) <= 0.6,
                  "升档后 PDF 纸幅准确", f"{pdf_a4.get('w_mm')} / {page_a4['w_mm']}")
        # 恢复默认纸幅的步骤3 产物，避免影响后续人工查看
        run_step3(proj, settings)
    step4_settings = dict(settings)
    if blender:
        step4_settings["render_engine"] = "blender"
    r4 = verify_step4(proj, model, step4_settings)
    if blender and r4 and r4.get("ok"):
        check(any("Blender" in w for w in (r4.get("warnings") or []))
              or bool((r4.get("artifacts") or {}).get("blender")),
              "blender 模式有明确结果说明（成功覆盖或降级 warning）",
              str((r4.get("warnings") or [])[:2]))
    return proj, r2, r3, r4


def main() -> int:
    parser = argparse.ArgumentParser(description="步骤2/3/4 自测")
    parser.add_argument("--blender", action="store_true",
                        help="额外用 render_engine=blender 跑一次步骤4（连接器可用时）")
    args = parser.parse_args()
    PROJECTS_DIR.mkdir(parents=True, exist_ok=True)

    print(f"workspace: {ROOT}")
    print(f"python: {sys.executable}")

    # 1) fixture 全链路
    if not FIXTURE_MODEL.exists():
        check(False, "fixture-model.json 存在", str(FIXTURE_MODEL))
        return 1
    all_products = {}
    proj, r2, r3, r4 = run_chain("fixture-a", FIXTURE_MODEL, settings=SETTINGS,
                                 blender=args.blender)
    all_products[str(proj)] = collect_products(proj)

    # 2) pin_count=1 的 fixture 变体（参数敏感性）
    section("fixture pin_count=1 变体")
    settings_one = dict(SETTINGS, pin_count="1")
    proj_one = prepare_project("fixture-pin1", FIXTURE_MODEL)
    r = run_step2(proj_one, settings_one)
    check(r.get("ok") is True, "pin_count=1 运行 ok", str(r.get("error")))
    if r.get("ok"):
        doc = json.loads((proj_one / "step2" / "parts.json").read_text(encoding="utf-8"))
        pins = [p for p in doc["parts"] if p.get("plane") == "YROD"]
        check(len(pins) == 1, "pin_count=1 生成 1 根销", f"pins={len(pins)}")
        expected = len(json.loads((proj_one / "step1" / "model.json").read_text())["voxels"])
        total = sum(1 for part in doc["parts"] for row in part["grid"] for v in row
                    if isinstance(v, int) and v >= 0)
        check(total == expected, "pin_count=1 保守恒", f"{total} / {expected}")

    # 3) 门禁
    verify_gates()

    # 4) 真实 step1/model.json（存在则跑，取前 2 个不同模型）
    section("真实项目 model.json 回归")
    real_models = sorted((ROOT / "data" / "projects").glob("*/step1/model.json"))
    seen_sizes = set()
    used = 0
    for model_path in real_models:
        try:
            model = json.loads(model_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        size_key = (model.get("size", {}).get("w"), model.get("size", {}).get("h"),
                    model.get("size", {}).get("d"), len(model.get("voxels") or []))
        if size_key in seen_sizes:
            continue
        seen_sizes.add(size_key)
        pid = model_path.parents[1].name
        palette_src = model_path.parents[1] / "palette.json"
        meta_src = model_path.parents[1] / "meta.json"
        try:
            proj_r, r2, r3, r4 = run_chain(f"real-{pid}", model_path, palette_src,
                                           meta_src, settings=SETTINGS,
                                           test_paper_upgrade=True)
            all_products[str(proj_r)] = collect_products(proj_r)
        except Exception:
            check(False, f"真实模型 {pid} 全链路异常", traceback.format_exc()[-400:])
        used += 1
        if used >= 2:
            break
    if used == 0:
        print("  （暂无 data/projects/*/step1/model.json，跳过真实模型回归）")

    # 5) 汇总
    failed = [r for r in results if not r[0]]
    print("\n" + "=" * 70)
    print(f"断言：{len(results) - len(failed)}/{len(results)} 通过")
    if failed:
        print("失败项：")
        for _ok, label, detail in failed:
            print(f"  - {label}" + (f"：{detail}" if detail else ""))
    print("\n产物清单：")
    for proj_path, products in all_products.items():
        print(f"  {proj_path}")
        for path in products:
            print(f"    - {path}")
    print("\n自测" + ("通过 ✅" if not failed else "失败 ❌"))
    return 0 if not failed else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(1)
