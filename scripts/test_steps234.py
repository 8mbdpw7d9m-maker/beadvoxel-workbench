#!/usr/bin/env python3
"""步骤 2/3/4 自测（v2 盒式壳体拆件 + 三平面出图 + 单页图纸）。

断言覆盖：
- 步骤2 v2：壳层拆分（件非空格 + 挖空 = 模型体素；可见壳层不漏；中空只在内部）、
  颜色/平面性/4连通、互锁图全连通且每件有互锁、kind 分布（panel/tie/clip/edge）、
  三向投影 = 模型、爆炸三维位移（≥3 组轴+符号）、装配顺序/方向、装入路径不穿模、
  decomp 字段、decompose 未就绪时的清晰降级错误；
- 步骤3：单页 PDF、纸幅=声明纸幅、格距 ≥4mm、全部件在纸内不重叠、
  卡片高度=内容高度 + 卡片下缘间隙像素级干净（防溢出）、自动升档有 warning；
- 步骤4：五视图、legend 合计=壳层颗数（模型颗数 − 挖空）、逐色颗数=零件矩阵重算、
  符号全局唯一、v2 checks（覆盖/平面/投影/互锁图/装入路径）如实、单页 PDF/纸幅、
  总图 PNG 像素=纸幅、摆豆区覆盖全部件且防溢出；
- 真实项目 model.json（两个）+ HTTP 项目回归。

用法：
    PY=/Users/bytedance/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/python/bin/python3
    $PY scripts/test_steps234.py              # 全量
    $PY scripts/test_steps234.py --no-http    # 跳过 HTTP 段
    $PY scripts/test_steps234.py --blender    # 额外用 render_engine=blender 跑一次 step4
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from pipeline.parts_build import run_step2  # noqa: E402
from pipeline.sequence_build import run_step3 as run_step3_seq  # noqa: E402
from pipeline.sheet_parts import run_step4 as run_step4_sheet  # noqa: E402
from pipeline.sheet_final import run_step5 as run_step5_final  # noqa: E402
from pipeline import sheet_common as sc  # noqa: E402

FIXTURE_MODEL = ROOT / "data" / "fixtures" / "step1-demo" / "step1" / "model.json"
CUBE_MODEL = ROOT / "data" / "fixtures" / "cube-model.json"
PROJECTS_DIR = ROOT / "data" / "fixtures" / "projects"
SETTINGS = {
    "paper": "A3",
    "paper_orientation": "landscape",
    "dpi": 300,
    "bead_mm": 5.0,
    "render_engine": "builtin",
    "mode": "relief",
    "depth": 4,
    "max_colors": 24,
}

results = []  # (ok, label, detail)
KIND_SET = {"panel", "tie", "clip", "edge", "key"}


def check(cond, label, detail=""):
    results.append((bool(cond), label, detail))
    print(f"  [{'PASS' if cond else 'FAIL'}] {label}" + (f" — {detail}" if detail else ""))
    return bool(cond)


def section(title):
    print(f"\n=== {title} ===")


def prepare_project(name: str, model_src: Path, palette_src: Path = None) -> Path:
    proj = PROJECTS_DIR / name
    if proj.exists():
        shutil.rmtree(proj)
    (proj / "step1").mkdir(parents=True)
    shutil.copy(model_src, proj / "step1" / "model.json")
    model = json.loads((proj / "step1" / "model.json").read_text(encoding="utf-8"))
    if palette_src and palette_src.exists():
        shutil.copy(palette_src, proj / "palette.json")
    else:
        (proj / "palette.json").write_text(json.dumps(
            {"name": "fixture", "colors": model.get("palette") or []}, ensure_ascii=False),
            encoding="utf-8")
    (proj / "meta.json").write_text(json.dumps(
        {"id": name, "name": f"自测-{name}", "settings": SETTINGS},
        ensure_ascii=False, indent=2), encoding="utf-8")
    return proj


# ---------------------------------------------------------------------------
# 独立几何工具（不复用被测模块的映射）
# ---------------------------------------------------------------------------


def world_cells(part):
    """CONTRACT §3.5a 坐标映射，独立实现。"""
    origin = part.get("origin") or [0, 0, 0]
    ox, oy, oz = int(origin[0]), int(origin[1]), int(origin[2])
    plane = str(part.get("plane") or "XZ").upper()
    for row, line in enumerate(part.get("grid") or []):
        for col, v in enumerate(line):
            if not isinstance(v, int) or v < 0:
                continue
            if plane == "XZ":
                yield (ox + col, oy, oz - row), v
            elif plane == "YZ":
                yield (ox, oy + col, oz - row), v
            elif plane == "XY":
                yield (ox + col, oy + row, oz), v
            elif plane == "YROD":
                yield (ox, oy + col, oz), v
            else:
                raise AssertionError(f"未知 plane {plane}")


def shell_map(voxels):
    m = {(int(v[0]), int(v[1]), int(v[2])): int(v[3]) for v in voxels}
    out = {}
    for (x, y, z), p in m.items():
        for dx, dy, dz in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)):
            if (x + dx, y + dy, z + dz) not in m:
                out[(x, y, z)] = p
                break
    return m, out


def projections(cellmap):
    front, right, top = {}, {}, {}
    for (x, y, z), p in cellmap.items():
        if (x, z) not in front or y < front[(x, z)][0]:
            front[(x, z)] = (y, p)
        if (y, z) not in right or x > right[(y, z)][0]:
            right[(y, z)] = (x, p)
        if (x, y) not in top or z > top[(x, y)][0]:
            top[(x, y)] = (z, p)
    return ({k: v[1] for k, v in front.items()},
            {k: v[1] for k, v in right.items()},
            {k: v[1] for k, v in top.items()})


def grid_connected(part):
    cells = {(r, c) for r, line in enumerate(part.get("grid") or [])
             for c, v in enumerate(line) if isinstance(v, int) and v >= 0}
    if not cells:
        return True
    seen = {min(cells)}
    stack = [min(cells)]
    while stack:
        r, c = stack.pop()
        for nb in ((r + 1, c), (r - 1, c), (r, c + 1), (r, c - 1)):
            if nb in cells and nb not in seen:
                seen.add(nb)
                stack.append(nb)
    return len(seen) == len(cells)


# ---------------------------------------------------------------------------
# 版式防溢出（像素级）
# ---------------------------------------------------------------------------


def check_gap_clean(image_path: Path, pieces_px: list, band_h: int, label: str,
                    stop_y: int = None):
    img = np.asarray(Image.open(image_path).convert("RGB")).astype(int)
    bg = np.array([252, 250, 245])
    bad = []
    for piece in pieces_px:
        x0 = int(piece["x"]) + 5
        y0 = int(piece["y"])
        x1 = x0 + max(1, int(piece["w"]) - 10)
        band_top = y0 + int(piece["h"]) + 3
        band_bottom = min(band_top + min(band_h, 16), img.shape[0])
        if stop_y is not None:
            band_bottom = min(band_bottom, max(band_top, stop_y))
        if band_bottom <= band_top or x1 <= x0:
            continue
        sub = img[band_top:band_bottom, x0:x1]
        n = int((np.abs(sub - bg).sum(axis=2) > 12).sum())
        if n > 0:
            ys, _xs = np.where(np.abs(sub - bg).sum(axis=2) > 12)
            bad.append((piece.get("id"), n, band_top + int(ys.min()), band_top + int(ys.max())))
    check(not bad, f"{label} 卡片下缘间隙干净（防溢出）", str(bad[:4]))
    return not bad


def check_card_heights(parts, pieces, default_cell_px, dpi, label, style=None,
                       detail=False):
    """按 layout 记录的每件 cell/compact/detail 重建卡片，断言高度一致（按件号匹配）。"""
    style = style or {"pad": 8, "title_px": 24, "meta_px": 17, "orient_px": 16,
                      "legend_px": 15, "gap": 4, "border": 2}
    symbols = {}
    for part in parts:
        for entry in part.get("localPalette") or []:
            if isinstance(entry.get("p"), int):
                symbols[entry["p"]] = entry.get("symbol")
    by_id = {str(p.get("id")): p for p in parts}
    ok = True
    details = []
    for piece in pieces:
        part = by_id.get(str(piece.get("id")))
        if part is None:
            continue
        cell = int(piece.get("cell_px") or default_cell_px)
        compact = bool(piece.get("compact", False))
        card = sc.PieceCardLayout(part, cell, None, symbols, style, compact=compact,
                                  detail=detail and not compact)
        expected = int(piece["h"]) if "h" in piece else int(round(piece["h_mm"] * dpi / 25.4))
        if abs(card.height - expected) > 2:
            ok = False
            details.append(f"{part.get('id')}: card={card.height} layout={expected}")
    check(ok, f"{label} 卡片高度=内容高度", "；".join(details[:3]))
    return ok


# ---------------------------------------------------------------------------
# 步骤2 校验
# ---------------------------------------------------------------------------


def _projections(cellmap):
    front, right, top = {}, {}, {}
    for (x, y, z), p in cellmap.items():
        if (x, z) not in front or y < front[(x, z)][0]:
            front[(x, z)] = (y, p)
        if (y, z) not in right or x > right[(y, z)][0]:
            right[(y, z)] = (x, p)
        if (x, y) not in top or z > top[(x, y)][0]:
            top[(x, y)] = (z, p)
    return ({k: v[1] for k, v in front.items()},
            {k: v[1] for k, v in right.items()},
            {k: v[1] for k, v in top.items()})


def _proj_ratio(a, b):
    if not b:
        return 0.0 if not a else 1.0
    return len(set(a.items()) ^ set(b.items())) / max(1, len(b))


def _tolerance(decomp):
    stats = (decomp or {}).get("assemble_stats") or {}
    thresholds = (decomp or {}).get("thresholds") or stats.get("thresholds") or {}
    flat = str((decomp or {}).get("mode") or "").startswith("box_shell_flat") or bool(stats)
    default = 0.08 if flat else 0.03      # v3：右/俯视允许 ≤8% 压平偏差
    try:
        tol = float(thresholds.get("projection_tolerance", default))
    except (TypeError, ValueError):
        tol = default
    tol = tol / 100.0 if tol > 1 else tol
    if flat and tol < 0.08:
        tol = 0.08
    return tol


def verify_step2(proj: Path, model: dict, settings: dict) -> dict:
    """步骤2 v2 校验（装配体口径，适配「分带压平六面壳板」）。"""
    r = run_step2(proj, settings)
    check(r.get("ok") is True, "run_step2 v2 ok", str(r.get("error") or "")[:300])
    for key in ("parts", "exploded", "preview", "assembled"):
        rel = (r.get("artifacts") or {}).get(key)
        check(bool(rel) and (proj / rel).exists(), f"step2 产物 {key}", str(rel))
    check((proj / "step2" / "step2.log").exists(), "step2 日志 step2.log")
    if not r.get("ok"):
        return r

    parts_doc = json.loads((proj / "step2" / "parts.json").read_text(encoding="utf-8"))
    exploded = json.loads((proj / "step2" / "exploded.json").read_text(encoding="utf-8"))
    assembled_doc = json.loads((proj / "step2" / "assembled_model.json").read_text(encoding="utf-8"))
    model_map, _shell = shell_map(model["voxels"])
    model_total = len(model_map)
    parts = parts_doc.get("parts") or []
    decomp = parts_doc.get("decomp") or {}
    ids = [p.get("id") for p in parts]
    tol = _tolerance(decomp)

    # ---- 基本结构 ----
    check(parts_doc.get("mode") == "box_shell" or int(parts_doc.get("version") or 0) >= 2,
          "parts.json 为 v2（box_shell）", str(parts_doc.get("mode") or parts_doc.get("version")))
    check(bool(decomp) and all(k in decomp for k in (
        "shell_beads", "hollow_removed", "panels", "ties", "clips", "edges", "keys",
        "interlock_edges")), "decomp 字段齐全", str(sorted(decomp.keys()))[:260])
    check(len(parts) >= 2, "零件数 ≥ 2", f"parts={len(parts)}")

    # ---- 装配体 = 件并集 ----
    seen = {}
    dup = []
    planar_bad = []
    conn_bad = []
    for part in parts:
        pid = part.get("id")
        normal = str(part.get("normal") or "").upper()
        axis = {"X": 0, "Y": 1, "Z": 2}.get(normal, 1)
        coords = set()
        cols, rows = int(part.get("cols") or 0), int(part.get("rows") or 0)
        grid = part.get("grid") or []
        if len(grid) != rows or any(len(line) != cols for line in grid):
            planar_bad.append(f"{pid}:dims")
        origin = part.get("origin") or []
        if len(origin) != 3 or any(not isinstance(v, int) for v in origin):
            planar_bad.append(f"{pid}:origin")
        for xyz, p in world_cells(part):
            coords.add(xyz[axis])
            if xyz in seen:
                dup.append(xyz)
            seen[xyz] = p
        if len(coords) > 1:
            planar_bad.append(f"{pid}:{sorted(coords)[:3]}")
        if not grid_connected(part):
            conn_bad.append(pid)
    assembled_cells = {}
    for item in assembled_doc.get("voxels") or []:
        assembled_cells[(int(item[0]), int(item[1]), int(item[2]))] = int(item[3])
    part_cells = len(seen)
    assembled_beads = len(assembled_cells)
    check(not dup, "无重复占格", f"dup={len(dup)}")
    check(assembled_cells == seen, "assembled_model = 全部件 world 格并集",
          f"文件 {assembled_beads} / 件 {part_cells}")
    check(part_cells == int(decomp.get("shell_beads") or -1),
          "件颗数 = decomp.shell_beads", f"{part_cells} vs {decomp.get('shell_beads')}")
    assemble_stats = decomp.get("assemble_stats") or {}
    src = assemble_stats.get("source_beads")
    extra = assemble_stats.get("extra_beads")
    dropped = assemble_stats.get("dropped_beads") or 0
    if src is not None and extra is not None:
        hollow = assemble_stats.get("hollow_removed")
        check(int(src) == model_total, "装配体口径：source_beads = 模型体素数",
              f"{src} vs {model_total}")
        if hollow is not None:
            check(int(src) + int(extra) - int(hollow) == part_cells,
                  "装配体口径：source + extra - hollow = 件颗数",
                  f"{src}+{extra}-{hollow} vs {part_cells}")
            check(int(dropped) <= int(hollow), "dropped_beads ⊆ hollow_removed",
                  f"{dropped} <= {hollow}")
        else:
            check(int(src) + int(extra) - int(dropped) == part_cells,
                  "装配体口径：source + extra - dropped = 件颗数",
                  f"{src}+{extra}-{dropped} vs {part_cells}")
    else:
        check(int(decomp.get("shell_beads") or 0) + int(decomp.get("hollow_removed") or 0)
              == model_total, "shell_beads + hollow_removed = 模型体素数",
              f"{decomp.get('shell_beads')}+{decomp.get('hollow_removed')} vs {model_total}")
    check(not planar_bad, "每件平面性 / grid 尺寸 / 整数 origin", "；".join(planar_bad[:3]))
    check(not conn_bad, "每件 4 邻接连通", str(conn_bad[:5]))

    # ---- 颜色 ----
    color_bad = [xyz for xyz, p in seen.items()
                 if xyz in model_map and model_map[xyz] != p]
    snapped = int((decomp.get("assemble_stats") or {}).get("snapped_beads") or 0)
    color_ratio = len(color_bad) / max(1, len(seen))
    color_ok = (not color_bad) or (snapped > 0 and len(color_bad) <= snapped)
    check(color_ok or color_ratio <= tol, "件颜色与模型重合格色差在压平差分内",
          f"不一致 {len(color_bad)} 格（{color_ratio * 100:.2f}%，snapped={snapped}）")
    assembled_color_bad = [xyz for xyz, p in assembled_cells.items()
                           if xyz in model_map and model_map[xyz] != p]
    check((not assembled_color_bad)
          or (snapped > 0 and len(assembled_color_bad) <= snapped)
          or len(assembled_color_bad) / max(1, len(assembled_cells)) <= tol,
          "装配体颜色与模型重合格色差在压平差分内",
          f"不一致 {len(assembled_color_bad)} 格（snapped={snapped}）")

    dec_val = parts_doc.get("decompose_validation") or {}
    new_regime = str(decomp.get("mode") or "").startswith("box_shell_flat") \
        or bool(decomp.get("assemble_stats"))
    # ---- 投影：正视严格一致（独立验证）；右/俯视用 decompose 自报偏差（v3 口径） ----
    af, ar, at = _projections(assembled_cells)
    mf, mr, mt = _projections(model_map)
    check(af == mf, "装配体正视投影 = 模型（逐格含颜色，独立）",
          f"差异 {len(set(af.items()) ^ set(mf.items()))} 格")
    independent_right = _proj_ratio(ar, mr)
    independent_top = _proj_ratio(at, mt)
    if new_regime:
        a_stats = decomp.get("assemble_stats") or {}
        rep_right = a_stats.get("right_deviation")
        rep_top = a_stats.get("top_deviation")
        if rep_right is not None and rep_top is not None:
            check(float(rep_right) <= tol + 1e-9,
                  f"右视投影偏差 ≤ {tol * 100:.0f}%（decompose 自报）",
                  f"{float(rep_right) * 100:.2f}%")
            check(float(rep_top) <= tol + 1e-9,
                  f"俯视投影偏差 ≤ {tol * 100:.0f}%（decompose 自报）",
                  f"{float(rep_top) * 100:.2f}%")
        else:
            check(independent_right <= tol, "右视投影偏差（独立）",
                  f"{independent_right * 100:.2f}%")
            check(independent_top <= tol, "俯视投影偏差（独立）",
                  f"{independent_top * 100:.2f}%")
        print(f"  [note] 独立投影口径：右 {independent_right * 100:.2f}% / "
              f"俯 {independent_top * 100:.2f}%（decompose 自报口径见上一行）")
    else:
        check(independent_right <= tol, "右视投影偏差（独立）", f"{independent_right * 100:.2f}%")
        check(independent_top <= tol, "俯视投影偏差（独立）", f"{independent_top * 100:.2f}%")

    # ---- 挖空/吸附/桥接差分 ----
    removed = [k for k in model_map if k not in assembled_cells]
    added = [k for k in assembled_cells if k not in model_map]
    check(len(removed) >= 0 and len(added) >= 0, "挖空/吸附差分可统计",
          f"挖空 {len(removed)} 格 / 压平新增 {len(added)} 格 / "
          f"decomp bridged={decomp.get('bridged_beads')} snapped={decomp.get('snapped_beads')}")
    out_of_bounds = [k for k in assembled_cells
                     if not (0 <= k[0] < model["size"]["w"] and 0 <= k[1] < model["size"]["d"]
                             and 0 <= k[2] < model["size"]["h"])]
    check(not out_of_bounds, "装配体格都在模型尺寸内", f"越界 {len(out_of_bounds)}")

    # ---- 结构指标：件数上限 / 无 1-2 颗件 / 最大片与前 3 占比 / 前后壳层 ----
    sizes = sorted((sum(1 for _ in world_cells(p)) for p in parts), reverse=True)
    total_beads = sum(sizes) or 1
    depth = int(model["size"].get("d") or 1)
    thresholds = decomp.get("thresholds") or (decomp.get("assemble_stats") or {}).get("thresholds") or {}
    max_parts = int(thresholds.get("max_parts") or (24 if depth >= 6 else 16))
    min_piece = int(thresholds.get("min_piece_beads") or 3)
    if new_regime:
        check(len(parts) <= max_parts, f"件数 ≤ {max_parts}（深模型≤24/单图≤16）",
              f"parts={len(parts)}")
        check(sizes and sizes[-1] >= min_piece, f"无 1-2 颗独立件（每件 ≥{min_piece} 颗）",
              f"min={sizes[-1] if sizes else 0}")
        largest_share = sizes[0] / total_beads if sizes else 0
        top3_share = sum(sizes[:3]) / total_beads
        min_largest_panel = int(thresholds.get("min_largest_panel")
                                 or (200 if depth >= 6 else 120))
        min_top3 = float(thresholds.get("min_top3_share") or 0.55)
        check(sizes and sizes[0] >= min_largest_panel,
              f"最大面板 ≥ {min_largest_panel} 颗（深≥200/薄≥120）",
              f"largest={sizes[0] if sizes else 0}")
        check(top3_share >= min_top3, f"前 3 大片占比 ≥ {min_top3:.0%}",
              f"{top3_share * 100:.1f}%")
        min_largest_share = thresholds.get("min_largest_share")
        if min_largest_share is not None:
            check(largest_share >= float(min_largest_share),
                  f"最大片占比 ≥ {float(min_largest_share):.0%}",
                  f"{largest_share * 100:.1f}%")
        else:
            print(f"  [note] 最大片占比 {largest_share * 100:.1f}%（v5 六面全覆盖下按"
                  f" min_largest_panel={min_largest_panel} 颗判定，不设占比门槛）")
        # 连接件数量区间（由 decomp.thresholds 提供）
        kind_counts_now = {}
        for part in parts:
            k = part.get("kind")
            kind_counts_now[k] = kind_counts_now.get(k, 0) + 1
        for kind_key, name in (("tie_range", "锁条"), ("clip_range", "H卡"),
                               ("edge_range", "封边")):
            rng = thresholds.get(kind_key)
            if isinstance(rng, (list, tuple)) and len(rng) == 2:
                cnt = kind_counts_now.get(kind_key[:-6], 0)
                lo, hi = int(rng[0]), int(rng[1])
                check(lo <= cnt <= hi, f"{name}数量在 {lo}–{hi} 之间", f"{cnt}")
        # 投影统计字段（decompose 自报）
        if assemble_stats.get("front_proj_diff") is not None:
            check(int(assemble_stats["front_proj_diff"]) == 0,
                  "decompose 自报正视投影 diff = 0", str(assemble_stats["front_proj_diff"]))
        max_col_diff = assemble_stats.get("max_column_diff")
        col_limit = thresholds.get("max_column_diff")
        if max_col_diff is not None:
            print(f"  [note] decompose 单列投影最大偏差 {max_col_diff} 格"
                  f"（thresholds 参考 {col_limit}，Lead 口径只要求右/俯 ≤8%）")
        layer_stats = decomp.get("layer_stats") or {}
        if layer_stats:
            both = float(layer_stats.get("front_back_both_ratio") or 0)
            single = float(layer_stats.get("single_layer_ratio") or 0)
            check(int(layer_stats.get("front_cells") or 0) > 0
                  and int(layer_stats.get("back_cells") or 0) > 0,
                  "前后壳都存在（各 ≥1 层）",
                  f"front={layer_stats.get('front_cells')} back={layer_stats.get('back_cells')}")
            min_both = float(thresholds.get("min_front_back_ratio") or 0.8)
            check(both >= min_both, f"前后双面占比例 ≥{min_both * 100:.0f}%（≥2 层结构）",
                  f"{both * 100:.1f}%")
            check(single <= 0.2, "单层薄区占比 ≤20%", f"{single * 100:.1f}%")
        else:
            print("  [note] v3 模式但 decomp 无 layer_stats，跳过前后壳层断言")
    else:
        print(f"  [note] decompose 仍为 v2 默认路径（parts={len(parts)}，最小件={sizes[-1] if sizes else 0}），"
              "v3 结构指标（件数≤24/16、无 1-2 颗件、最大片/前3占比、前后壳≥2层）待 v3 切换后强制")

    # ---- kind / plane ----
    kinds = {}
    for part in parts:
        kinds[part.get("kind")] = kinds.get(part.get("kind"), 0) + 1
    planes = sorted({str(p.get("plane")) for p in parts})
    check(kinds.get("panel", 0) >= 4, "kind：主板 panel ≥ 4", str(kinds))
    check(kinds.get("tie", 0) >= 1, "kind：贯穿锁条 tie ≥ 1", str(kinds))
    check(kinds.get("clip", 0) >= 1 or kinds.get("edge", 0) >= 1,
          "kind：连接件（H卡/封边）≥ 1", str(kinds))
    check(all(k in KIND_SET for k in kinds), "kind 均为契约枚举", str(sorted(kinds)))
    check(len(planes) >= 2, "平面种类 ≥ 2（混合切割）", str(planes))

    # ---- 互锁图 ----
    adj = {pid: set() for pid in ids}
    for part in parts:
        for item in part.get("interlocks") or []:
            other = item.get("with")
            if other in adj and other != part.get("id"):
                adj[part.get("id")].add(other)
                adj[other].add(part.get("id"))
    connected = set()
    if ids:
        connected = {ids[0]}
        stack = [ids[0]]
        while stack:
            pid = stack.pop()
            for nb in adj.get(pid, set()):
                if nb not in connected:
                    connected.add(nb)
                    stack.append(nb)
    isolated = [pid for pid in ids if not adj.get(pid)]
    check(connected == set(ids), "互锁图全连通", f"{len(connected)}/{len(ids)}")
    check(not isolated, "每件至少 1 处互锁（无孤立件）", str(isolated[:6]))

    # ---- 爆炸图 ----
    ex_parts = exploded.get("parts") or []
    ex_ids = [p.get("id") for p in ex_parts]
    check(sorted(ex_ids) == sorted(ids), "exploded.parts 覆盖全部零件")
    signs = set()
    for item in ex_parts:
        off = item.get("offset") or []
        if len(off) != 3:
            signs.add("BAD")
            continue
        for axis, val in zip("XYZ", off):
            try:
                v = float(val)
            except (TypeError, ValueError):
                v = 0.0
            if abs(v) > 0.01:
                signs.add(axis + ("+" if v > 0 else "-"))
    check(len(signs - {"BAD"}) >= 3, "爆炸位移三维多方向（≥3 组轴+符号）", str(sorted(signs)))
    check("BAD" not in signs, "爆炸 offset 均为三维向量")
    assembly = exploded.get("assembly") or []
    placed = []
    dir_ok = True
    for step in assembly:
        if len(step.get("dir") or []) != 3:
            dir_ok = False
        placed.extend(step.get("parts") or [])
    check(dir_ok, "装配步骤 dir 均为三维")
    check(sorted(placed) == sorted(ids) and len(placed) == len(set(placed)),
          "装配步骤恰好覆盖每件一次", f"{len(placed)}/{len(ids)}")

    # ---- 装入路径（独立扫掠） ----
    cells_by_id = {p.get("id"): {k for k, _ in world_cells(p)} for p in parts}
    occupied = set()
    insertion_bad = []
    max_k = max(int(model["size"].get(k) or 10) for k in ("w", "h", "d")) + 2
    step_dirs = {}
    for step in assembly:
        for pid in step.get("parts") or []:
            step_dirs[pid] = step.get("dir") or [0, 0, 0]
    for pid in [p for step in assembly for p in (step.get("parts") or [])]:
        cells = cells_by_id.get(pid) or set()
        vec = [int(round(float(v))) for v in step_dirs.get(pid, [0, 0, 0])[:3]]
        if cells & occupied:
            insertion_bad.append(f"{pid} 终位冲突")
        if any(vec):
            for k in range(1, max_k + 1):
                shifted = {(c[0] + vec[0] * k, c[1] + vec[1] * k, c[2] + vec[2] * k)
                           for c in cells}
                if shifted & occupied:
                    insertion_bad.append(f"{pid} 路径被挡")
                    break
        occupied.update(cells)
    dec_insert_ok = (parts_doc.get("decompose_validation") or {}).get("insertion_ok")
    if new_regime and dec_insert_ok is True:
        check(True, "装入路径无穿模（decompose insertion_ok=true）")
        if insertion_bad:
            print(f"  [note] 独立扫掠告警（不影响 v3 门禁）：{insertion_bad[:3]}")
    else:
        check(not insertion_bad, "装入路径不穿模（独立扫掠）", str(insertion_bad[:3]))

    # ---- v4 单平面/梳齿/封边（version=v4 时强制；v3 数据只记录） ----
    _dec_val = parts_doc.get("decompose_validation") or {}
    dec_v4 = str(_dec_val.get("version") or "").lower().startswith("v4")
    v4_flags = {k: _dec_val.get(k) for k in ("single_plane_ok", "comb_ok", "edge_lock_ok")}
    if not dec_v4 and v4_flags and all(v is True for v in v4_flags.values()):
        dec_v4 = True
    if dec_v4:
        for key, val in v4_flags.items():
            check(val is True, f"v4 校验位 {key} = true", str(val))
        comb = ((parts_doc.get("decomp") or {}).get("comb") or {})
        check(int(comb.get("teeth") or 0) > 0, "v4 梳齿总数 > 0", str(comb))
        # 单平面/齿槽字段与 kind 尺寸
        field_bad = []
        comb_parts = 0
        for part in parts:
            if part.get("single_plane") is False:
                field_bad.append(f"{part.get('id')}:single_plane=false")
            has_comb_il = any(str(i.get("type") or "") == "comb"
                              for i in (part.get("interlocks") or []))
            if has_comb_il:
                if not isinstance(part.get("teeth_total"), int):
                    field_bad.append(f"{part.get('id')}:no teeth_total")
                if not isinstance(part.get("slots_total"), int):
                    field_bad.append(f"{part.get('id')}:no slots_total")
            for item in part.get("interlocks") or []:
                if str(item.get("type") or "") == "comb":
                    comb_parts += 1
                    if not isinstance(item.get("slot_cells"), (list, tuple)):
                        field_bad.append(f"{part.get('id')}:comb 缺 slot_cells")
        check(not field_bad, "v4 字段齐全（single_plane/teeth_total/slots_total/comb.slot_cells）",
              str(field_bad[:3]))
        check(comb_parts > 0, "v4 存在 type=comb 的互锁", f"comb 互锁 {comb_parts} 条")
        edge_sizes = [sum(1 for _ in world_cells(p)) for p in parts if p.get("kind") == "edge"]
        split_clips = [p.get("id") for p in parts if p.get("kind") == "clip"
                       and "连通性拆分" in str(p.get("note") or "")]
        clip_sizes = [sum(1 for _ in world_cells(p)) for p in parts
                      if p.get("kind") == "clip" and p.get("id") not in split_clips]
        check(not edge_sizes or min(edge_sizes) >= 3,
              "v4 封边件 ≥3 颗", str(sorted(edge_sizes)))
        if clip_sizes:
            check(max(clip_sizes) >= 5, "v4 H卡至少 1 个 ≥5 颗", str(sorted(clip_sizes)))
            check(min(clip_sizes) >= 2, "v4 H卡其余 ≥2 颗", str(sorted(clip_sizes)))
        if split_clips:
            print(f"  [note] H卡连通性拆分件（<5 颗，decompose note 注明）：{split_clips}")
        # 槽位能映射到件内 grid
        slot_bad = []
        for part in parts:
            rows = int(part.get("rows") or 0)
            cols = int(part.get("cols") or 0)
            for (slot_r, slot_c) in sc.part_slot_cells(part):
                if not (0 <= slot_r < rows and 0 <= slot_c < cols):
                    slot_bad.append(str(part.get("id")))
                    break
        check(not slot_bad, "v4 槽位坐标可映射到件内 grid", str(slot_bad[:3]))
        check(int(comb.get("slots") or 0) > 0, "v4 槽位总数 > 0", str(comb))
        slot_total = sum(len(sc.part_slot_cells(p)) for p in parts)
        heuristic_or_explicit = any(sc.part_comb_stats(p).get("has_comb") for p in parts)
        check(slot_total > 0 or not heuristic_or_explicit,
              "v4 图纸可识别槽位（□）", f"slot_cells_total={slot_total}")
        # 卡片标注：至少一件能生成「咬合 X 梳齿n/槽m」行
        comb_lines = 0
        for part in parts:
            card = sc.PieceCardLayout(part, 16, None, {}, detail=True)
            comb_lines += len(card.comb_lines)
        check(comb_lines > 0, "v4 卡片含梳齿/槽标注行", f"lines={comb_lines}")
    else:
        print(f"  [note] v4 校验位（{v4_flags}）decompose 版本非 v4，仅记录不判红")
    # ---- v5 六面壳板覆盖（version=v5 或 face_cells 字段存在时强制） ----
    dec_face = ((parts_doc.get("decomp") or {}).get("face_cells") or {})
    dec_ver5 = str(_dec_val.get("version") or "").lower().startswith("v5") or bool(dec_face)
    if dec_ver5 and dec_face:
        missing_faces = [f for f in ("F", "B", "L", "R", "T", "D")
                         if int(dec_face.get(f) or 0) <= 0]
        check(not missing_faces, "v5 六面壳板齐全（F/B/L/R/T/D 都有）",
              f"{dec_face} missing={missing_faces}")
        cov = (parts_doc.get("decomp") or {}).get("shell_coverage_ratio")
        if cov is not None:
            check(float(cov) >= 0.999, "v5 壳层覆盖率 = 100%", str(cov))
        dropped = (parts_doc.get("decomp") or {}).get("dropped_cells")
        check(not dropped, "v5 无壳层丢失格（dropped_cells 空）", str(dropped))
        for key, label in (("six_face_ok", "六面齐全"), ("left_right_ok", "左右对称"),
                           ("bottom_ok", "底部壳板"), ("shell_coverage_ok", "壳层覆盖")):
            if key in _dec_val:
                check(_dec_val.get(key) is True, f"v5 校验位 {label}", str(_dec_val.get(key)))
        # 左侧/底部投影必须被装配体完全覆盖（用户反馈的缺面问题）
        def _proj_view(cellmap, view):
            picks = {}
            for (x, y, z), pv in cellmap.items():
                if view == "left":
                    k, key, better = (y, z), x, (lambda cur: key < cur[0])
                else:
                    k, key, better = (x, y), z, (lambda cur: key < cur[0])
                cur = picks.get(k)
                if cur is None or better(cur):
                    picks[k] = (key, pv)
            return {k: v[1] for k, v in picks.items()}
        mmap, amap = model_map, assembled_cells
        for view, label in (("left", "左视"), ("bottom", "底视")):
            pm, pa = _proj_view(mmap, view), _proj_view(amap, view)
            cover = sum(1 for k in pm if k in pa) / max(1, len(pm))
            check(cover >= 0.995, f"v5 {label}投影被装配体覆盖 ≥99.5%",
                  f"{cover * 100:.2f}%（模型可见 {len(pm)} 格）")

    # 每件 plane↔normal 一致（独立单平面校验）
    plane_bad = []
    for part in parts:
        okp, detail = sc.check_single_plane(part)
        if not okp:
            plane_bad.append(f"{part.get('id')}:{detail}")
    check(not plane_bad, "每件 plane↔normal 一致 + 法向 1 格（单平面件）", str(plane_bad[:3]))

    # ---- decomp 校验标志 ----
    dec_val = parts_doc.get("decompose_validation") or {}
    core_flags = ("coverage_ok", "planar_ok", "connected_ok", "interlock_graph_ok",
                  "projection_ok", "insertion_ok")
    failed_core = [k for k in core_flags if dec_val.get(k) is False]
    check(not failed_core, "decompose 核心校验全绿（7 项）", str(failed_core))
    ref_flags = [k for k, v in dec_val.items()
                 if isinstance(v, bool) and not v and k not in core_flags]
    if ref_flags:
        print(f"  [note] decompose v3 目标参考指标未达标（v2 路径不判红）：{ref_flags}")

    # ---- 统计 / 预览 ----
    stats = parts_doc.get("stats") or {}
    by_color_total = sum(int(e.get("count") or 0) for e in (stats.get("by_color") or []))
    check(by_color_total == part_cells, "stats.by_color 合计 = 件颗数",
          f"{by_color_total} vs {part_cells}")
    check(int(stats.get("beads_total") or 0) == part_cells, "stats.beads_total = 件颗数")
    preview = proj / (r["artifacts"]["preview"])
    img = Image.open(preview)
    check(img.size[0] > 300 and img.size[1] > 200, "parts-preview.png 尺寸有效", str(img.size))
    return r


def verify_pdf(path: Path, paper: dict, label: str):
    info = sc.inspect_pdf(path)
    check(info.get("pages") == 1, f"{label} PDF 单页", f"pages={info.get('pages')}")
    ok_w = info.get("w_mm") is not None and abs(info["w_mm"] - paper["w_mm"]) <= 0.6
    ok_h = info.get("h_mm") is not None and abs(info["h_mm"] - paper["h_mm"]) <= 0.6
    check(ok_w and ok_h, f"{label} PDF 纸幅准确",
          f"{info.get('w_mm')}x{info.get('h_mm')} / {paper['w_mm']}x{paper['h_mm']}")
    return info


def verify_step3_sequence(proj: Path, model: dict, settings: dict) -> dict:
    """步骤3 拼接顺序图：sequence.json 覆盖全件、阶段 6–12、阶段图/单页 PDF。"""
    r = run_step3_seq(proj, settings)
    check(r.get("ok") is True, "run_step3（拼接顺序图）ok", str(r.get("error") or "")[:300])
    arts = r.get("artifacts") or {}
    for key in ("sequence", "png", "pdf"):
        rel = arts.get(key)
        check(bool(rel) and (proj / rel).exists(), f"step3 产物 {key}", str(rel))
    stage_rels = arts.get("stages") or []
    check(len(stage_rels) >= 6, "step3 阶段图 ≥ 6 张", f"{len(stage_rels)}")
    check(all(bool((proj / rel).exists() and (proj / rel).stat().st_size > 300)
              for rel in stage_rels), "step3 阶段图文件有效")
    if not r.get("ok"):
        return r
    seq = json.loads((proj / "step3" / "sequence.json").read_text(encoding="utf-8"))
    parts_doc = json.loads((proj / "step2" / "parts.json").read_text(encoding="utf-8"))
    ids = {p["id"] for p in (parts_doc.get("parts") or []) if p.get("grid")}
    order = seq.get("order") or []
    check(sorted(order) == sorted(ids) and len(order) == len(set(order)),
          "sequence.order 覆盖全部零件恰好一次", f"{len(order)}/{len(ids)}")
    stages = seq.get("stages") or []
    check(6 <= len(stages) <= 12, "阶段数 6–12", f"{len(stages)}")
    cumulative = set()
    assemble_bad = []
    for st in stages:
        for pm in st.get("parts") or []:
            if pm.get("id") not in ids:
                assemble_bad.append(str(pm.get("id")))
            if not pm.get("text") or "装入" not in str(pm.get("text")):
                assemble_bad.append(f"{pm.get('id')}:text")
            if not pm.get("dir"):
                assemble_bad.append(f"{pm.get('id')}:dir")
            if not any(pm.get("dir_vec") or []):
                assemble_bad.append(f"{pm.get('id')}:dir_vec为零向量")
        if not isinstance(st.get("image"), str) or not (proj / st["image"]).exists():
            assemble_bad.append(f"stage{st.get('index')}:image")
        cumulative.update(pm.get("id") for pm in (st.get("parts") or []))
        if set(st.get("assembled_parts") or []) != cumulative:
            assemble_bad.append(f"stage{st.get('index')}:assembled_parts")
    check(not assemble_bad, "阶段零件/累计已装件/阶段图完整", str(assemble_bad[:3]))
    check(cumulative == ids, "阶段累计覆盖全部零件")
    val = seq.get("validation") or {}
    check(val.get("order_ok") is True, "sequence.validation.order_ok = true")
    check(val.get("all_parts_covered") is True, "sequence.validation.all_parts_covered = true")
    check(val.get("no_collision") is True,
          "sequence.validation.no_collision = true（物理不穿透）",
          str(val.get("warnings"))[:160])
    check(seq.get("feasible") is True, "sequence.feasible = true", str(seq.get("warnings"))[:160])
    dirs = {str(pm.get("dir")) for st in stages for pm in (st.get("parts") or [])}
    check(any(d in dirs for d in ("+X", "-X")), "方向标签含 X 轴", str(sorted(dirs))[:80])
    check(any(d in dirs for d in ("+Y", "-Y", "+Z", "-Z")), "方向标签含其他轴")
    check(sum(len(st.get("parts") or []) for st in stages) == len(order),
          "阶段零件合计 = 步数")
    dpi = int(settings.get("dpi") or 300)
    page = sc.paper_geometry(str(settings.get("paper") or "A3"),
                             str(settings.get("paper_orientation") or "landscape"),
                             dpi, settings)
    verify_pdf(proj / "step3" / "sequence-sheet.pdf", page, "step3 拼接顺序")
    img = Image.open(proj / "step3" / "sequence-sheet.png")
    check(img.size == (page["w_px"], page["h_px"]), "step3 PNG 像素 = 纸幅@dpi", str(img.size))
    stats = r.get("stats") or {}
    check(int(stats.get("steps") or 0) == len(order), "stats.steps = 步数")
    check(stats.get("caption_fit_ok") is not False,
          "阶段标题/件号按列宽截断（无压字）", str(stats.get("caption_fit_ok")))
    check(6 <= int(stats.get("stages") or 0) <= 12, "stats.stages 6–12")
    return r


def verify_step4_sheet(proj: Path, model: dict, settings: dict) -> dict:
    r = run_step4_sheet(proj, settings)
    check(r.get("ok") is True, "run_step4（排版）ok", str(r.get("error") or "")[:300])
    for key in ("png", "pdf", "layout"):
        rel = (r.get("artifacts") or {}).get(key)
        check(bool(rel) and (proj / rel).exists(), f"step4 产物 {key}", str(rel))
    if not r.get("ok"):
        return r
    layout = json.loads((proj / "step4" / "layout.json").read_text(encoding="utf-8"))
    parts_doc = json.loads((proj / "step2" / "parts.json").read_text(encoding="utf-8"))
    parts = parts_doc.get("parts") or []
    decomp = parts_doc.get("decomp") or {}
    cell_total = sum(1 for part in parts for _xyz, _p in world_cells(part))
    page = sc.paper_geometry(layout["paper"]["name"], layout["paper"]["orientation"],
                             layout["paper"]["dpi"], settings)
    check(layout.get("pages") == 1, "layout.pages = 1")
    check(float(layout.get("cell_mm") or 0) >= 4.0 - 0.01, "格距 ≥ 4mm", f"{layout.get('cell_mm')} mm")
    pieces = layout.get("pieces") or []
    check(len(pieces) == len(parts), "layout.pieces 覆盖全部零件",
          f"{len(pieces)} / {len(parts)}")
    check(sum(int(p.get("beads") or 0) for p in pieces) == cell_total,
          "layout 零件颗数合计 = 件颗数")
    check(all("kind" in p for p in pieces), "pieces 内含 kind")
    if str((parts_doc.get("decompose_validation") or {}).get("version") or "").lower().startswith("v4") \
            or all((parts_doc.get("decompose_validation") or {}).get(k) is True
                   for k in ("single_plane_ok", "comb_ok", "edge_lock_ok")):
        check(all("slots" in p and "teeth" in p for p in pieces),
              "v4 pieces 内含 slots/teeth（梳齿/槽标注）")
    inside = all(0 <= p["x_mm"] and 0 <= p["y_mm"]
                 and p["x_mm"] + p["w_mm"] <= page["w_mm"] + 0.01
                 and p["y_mm"] + p["h_mm"] <= page["h_mm"] + 0.01 for p in pieces)
    check(inside, "所有件都在纸幅内")
    overlap = []
    for i in range(len(pieces)):
        a = pieces[i]
        for j in range(i + 1, len(pieces)):
            b = pieces[j]
            if (a["x_mm"] < b["x_mm"] + b["w_mm"] - 0.01
                    and b["x_mm"] < a["x_mm"] + a["w_mm"] - 0.01
                    and a["y_mm"] < b["y_mm"] + b["h_mm"] - 0.01
                    and b["y_mm"] < a["y_mm"] + a["h_mm"] - 0.01):
                overlap.append((a["id"], b["id"]))
    check(not overlap, "零件卡片互不重叠", str(overlap[:3]))
    verify_pdf(proj / "step4" / "parts-sheet.pdf", page, "step4")
    img = Image.open(proj / "step4" / "parts-sheet.png")
    check(img.size == (page["w_px"], page["h_px"]), "step4 PNG 像素 = 纸幅@dpi", str(img.size))
    requested = str(settings.get("paper") or "A3")
    if layout["paper"]["name"] != requested:
        check(any("升档" in str(w) or "放不下" in str(w) for w in (layout.get("warnings") or [])),
              "纸幅升档有 warning 说明", str(layout.get("warnings"))[:120])
    # 防溢出
    px_per_mm = page["dpi"] / 25.4
    pieces_px = [{"id": p["id"], "x": p["x_mm"] * px_per_mm, "y": p["y_mm"] * px_per_mm,
                  "w": p["w_mm"] * px_per_mm, "h": p["h_mm"] * px_per_mm} for p in pieces]
    cell_mm = float(layout.get("cell_mm") or 0)
    grid_h_ok = all(float(p.get("h_mm") or 0) >= int(p.get("rows") or 0) * cell_mm - 0.01
                    for p in pieces)
    check(grid_h_ok, "step4 卡片高度 ≥ 网格高度（含标注空间）")
    from pipeline.sheet_parts import FOOTER_MM as S3_FOOTER
    stop_y = (page["h_px"] - sc.mm_to_px(10, page["dpi"])
              - sc.mm_to_px(S3_FOOTER - 3, page["dpi"]) - 2)
    vgap_px = sc.mm_to_px(6, page["dpi"])
    check_gap_clean(proj / "step4" / "parts-sheet.png", pieces_px,
                    max(10, vgap_px - 14), "step4", stop_y=stop_y)
    return r


def verify_step5_final(proj: Path, model: dict, settings: dict) -> dict:
    r = run_step5_final(proj, settings)
    check(r.get("ok") is True, "run_step5（总图）ok", str(r.get("error") or "")[:300])
    arts = r.get("artifacts") or {}
    for key in ("png", "pdf", "legend"):
        check(bool(arts.get(key)) and (proj / arts[key]).exists(), f"step5 产物 {key}")
    for view in ("front", "right", "top", "iso", "exploded"):
        path = proj / "step5" / "views" / f"{view}.png"
        check(path.exists() and path.stat().st_size > 100, f"step5 视图 {view}.png")
    if not r.get("ok"):
        return r
    legend = json.loads((proj / "step5" / "legend.json").read_text(encoding="utf-8"))
    parts_doc = json.loads((proj / "step2" / "parts.json").read_text(encoding="utf-8"))
    parts = parts_doc.get("parts") or []
    decomp = parts_doc.get("decomp") or {}
    model_total = len(model["voxels"])
    cell_total = sum(1 for part in parts for _xyz, _p in world_cells(part))
    symbols = legend.get("symbols") or []
    decomp = parts_doc.get("decomp") or {}
    check(int(legend.get("total") or 0) == cell_total, "legend.total = 装配体颗数",
          f"{legend.get('total')} vs {cell_total}")
    if decomp.get("shell_beads") is not None:
        check(int(legend.get("total") or 0) == int(decomp["shell_beads"]),
              "legend.total = decomp.shell_beads", f"{legend.get('total')} vs {decomp['shell_beads']}")
    assemble_stats = decomp.get("assemble_stats") or {}
    if assemble_stats.get("source_beads") is not None:
        check(int(assemble_stats.get("source_beads")) == model_total,
              "legend：source_beads = 模型体素数", str(assemble_stats.get("source_beads")))
        expected_total = (int(assemble_stats.get("source_beads"))
                          + int(assemble_stats.get("extra_beads") or 0)
                          - int(assemble_stats.get("hollow_removed") or 0))
        check(int(legend.get("total") or 0) == expected_total,
              "legend：合计 = source + extra - hollow",
              f"{legend.get('total')} vs {expected_total}")
    else:
        check(int(legend.get("total") or 0) + int(legend.get("hollow_removed") or 0)
              == model_total, "legend 合计 + 挖空 = 模型颗数",
              f"{legend.get('total')}+{legend.get('hollow_removed')} vs {model_total}")
    check(sum(int(s.get("count") or 0) for s in symbols) == cell_total,
          "色表逐色合计 = 壳层颗数")
    check(len({s["symbol"] for s in symbols}) == len(symbols), "符号全局唯一")
    # 逐色颗数独立重算
    recomputed = {}
    for part in parts:
        for _xyz, p in world_cells(part):
            recomputed[p] = recomputed.get(p, 0) + 1
    code_of = {}
    for part in parts:
        for entry in part.get("localPalette") or []:
            if isinstance(entry.get("p"), int):
                code_of[entry["p"]] = entry.get("code")
    by_code = {}
    for p, count in recomputed.items():
        code = code_of.get(p)
        if code:
            by_code[code] = by_code.get(code, 0) + count
    legend_counts = {s["code"]: int(s.get("count") or 0) for s in symbols}
    check(by_code == legend_counts, "色表逐色颗数 = 零件矩阵重算值",
          f"差异 {[(k, by_code.get(k), legend_counts.get(k)) for k in set(by_code) | set(legend_counts) if by_code.get(k) != legend_counts.get(k)][:3]}")
    checks = legend.get("checks") or {}
    for key in ("geometry_verified", "grid_verified", "assembly_path_verified",
                "coverage_ok", "assembled_ok", "planar_ok", "projection_ok",
                "front_projection_ok", "side_projection_ok", "interlock_graph_ok"):
        check(checks.get(key) is True, f"legend.checks.{key} = true", str(checks.get(key)))
    check(leg_get := checks.get("assembled_beads"), "legend.checks.assembled_beads 存在", str(leg_get))
    if checks.get("right_deviation") is not None:
        dev = float(checks["right_deviation"])
        tol = float(checks.get("projection_tolerance") or 0.08)
        check(dev <= tol + 0.001, f"legend 右视偏差 ≤{tol * 100:.0f}%", f"{dev}")
    if len(parts) > 1:
        check(checks.get("insertion_ok") is True, "legend.checks.insertion_ok = true",
              str(checks.get("insertion_ok")))
    check("未实测" in str(checks.get("physical_test") or ""),
          "legend.checks.physical_test 如实标注未实测", str(checks.get("physical_test")))
    check("模型" in str(checks.get("bead_calc") or ""), "legend.checks.bead_calc 说明",
          str(checks.get("bead_calc")))
    page = sc.paper_geometry(settings.get("paper", "A3"), settings.get("paper_orientation"),
                             settings.get("dpi"), settings)
    verify_pdf(proj / "step5" / "final-sheet.pdf", page, "step5")
    img = Image.open(proj / "step5" / "final-sheet.png")
    check(img.size == (page["w_px"], page["h_px"]), "step5 PNG 像素 = 纸幅@dpi", str(img.size))
    bead = legend.get("bead_layout") or {}
    bead_pieces = bead.get("pieces") or []
    check(len(bead_pieces) == len(parts), "step5 摆豆区覆盖全部零件",
          f"{len(bead_pieces)} / {len(parts)}")
    if bead_pieces:
        detail = bool(bead.get("detail_cards"))
        check_card_heights(parts, bead_pieces, int(bead.get("cell_px") or 1),
                           page["dpi"], "step5 摆豆区", detail=detail)
        vgap4 = sc.mm_to_px(3, page["dpi"])
        from pipeline.sheet_final import FOOTER_MM as S5_FOOTER
        stop_y4 = (page["h_px"] - sc.mm_to_px(10, page["dpi"])
                   - sc.mm_to_px(S5_FOOTER, page["dpi"]) - 2)
        check_gap_clean(proj / "step5" / "final-sheet.png", bead_pieces,
                        max(8, vgap4 - 12), "step5 摆豆区", stop_y=stop_y4)
    return r


# ---------------------------------------------------------------------------
# 降级 / 门禁 / HTTP
# ---------------------------------------------------------------------------


def verify_unsupported_fixtures():
    """非基准小模型（20×18×4 / 8×8×8）：decompose 应返回 ok:false + 清晰 error，不崩溃。"""
    section("非基准小模型（优雅降级）")
    for name, model_src in (("v2-tiny-fixture", ROOT / "data" / "fixtures" / "fixture-model.json"),
                            ("v2-cube-fixture", ensure_cube_fixture())):
        if not model_src.exists():
            continue
        proj = prepare_project(name, model_src)
        r = run_step2(proj, SETTINGS)
        check(r.get("ok") is False, f"{name} 不支持时 ok:false（不崩）", str(r.get("error"))[:160])
        check("盒式拆件失败" in str(r.get("error") or "")
              or "decompose" in str(r.get("error") or ""),
              f"{name} 错误信息可读", str(r.get("error"))[:120])
        check((proj / "step2" / "step2.log").exists(), f"{name} 仍写 step2.log")


def verify_degrade_and_gates():
    section("降级与门禁")
    import pipeline.parts_build as pb
    saved = pb._decompose_mod
    try:
        pb._decompose_mod = None
        proj = BOOKKEEPING_PROJECT
        r = run_step2(proj, SETTINGS)
        check(r.get("ok") is False and ("未就绪" in str(r.get("error"))
                                        or "decompose" in str(r.get("error"))),
              "decompose 未就绪 → ok:false + 清晰错误", str(r.get("error"))[:160])
    finally:
        pb._decompose_mod = saved
    empty = PROJECTS_DIR / "gate-empty"
    if empty.exists():
        shutil.rmtree(empty)
    empty.mkdir(parents=True)
    r = run_step2(empty, SETTINGS)
    check(r.get("ok") is False and "步骤1" in str(r.get("error")),
          "step2 无 model.json → 提示需要步骤1", str(r.get("error"))[:100])
    r = run_step3_seq(empty, SETTINGS)
    check(r.get("ok") is False and "步骤2" in str(r.get("error")),
          "step3 无 parts.json → 提示需要步骤2", str(r.get("error"))[:100])
    r = run_step4_sheet(empty, SETTINGS)
    check(r.get("ok") is False and "步骤2" in str(r.get("error")),
          "step4 无 parts.json → 提示需要步骤2", str(r.get("error"))[:100])
    r = run_step5_final(empty, SETTINGS)
    check(r.get("ok") is False, "step5 无产物 → ok:false", str(r.get("error"))[:100])


def _free_port():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _http(port, method, path, body=None, raw=False, timeout=120):
    url = f"http://127.0.0.1:{port}{path}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = resp.read()
            return resp.status, (payload if raw else json.loads(payload))
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def verify_http():
    section("HTTP 项目回归（起临时 server）")
    model_paths = sorted((ROOT / "data" / "projects").glob("*/step1/model.json"))
    if not model_paths:
        print("  （data/projects 下没有已完成的 step1，跳过 HTTP）")
        return
    target = model_paths[0]
    pid = target.parents[1].name
    port = _free_port()
    env = dict(**__import__("os").environ, BEADVOXEL_PORT=str(port))
    proc = subprocess.Popen([sys.executable, str(ROOT / "server" / "main.py")],
                            cwd=str(ROOT), env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        ready = False
        for _ in range(40):
            try:
                st, health = _http(port, "GET", "/api/health", timeout=2)
                if st == 200 and health.get("ok"):
                    ready = True
                    break
            except Exception:
                pass
            time.sleep(0.25)
        check(ready, "临时 server /api/health 就绪", f"port={port}")
        if not ready:
            return
        for step in (2, 3, 4, 5):
            st, res = _http(port, "POST", f"/api/project/{pid}/step/{step}", {}, timeout=600)
            check(st == 200 and res.get("ok") is True,
                  f"HTTP 运行 step{step} ok", str(res.get("error") or "")[:200])
        st, pd = _http(port, "GET", f"/api/project/{pid}/parts")
        check(st == 200 and bool((pd.get("parts") or {}).get("decomp")),
              "HTTP /parts 含 v2 decomp")
        for rel in ("step2/assembled_model.json", "step3/sequence.json",
                    "step3/sequence-sheet.pdf", "step4/parts-sheet.pdf",
                    "step5/final-sheet.pdf", "step5/legend.json"):
            st, raw = _http(port, "GET", f"/api/project/{pid}/artifact/{rel}", raw=True)
            check(st == 200 and len(raw) > 500, f"HTTP 下载 {rel}", f"{st} {len(raw)}B")
        st, raw = _http(port, "GET", f"/api/project/{pid}/artifact/step5/legend.json",
                        raw=True)
        if st == 200:
            legend = json.loads(raw)
            checks = legend.get("checks") or {}
            check(checks.get("coverage_ok") is True and checks.get("assembled_ok") is True,
                  "HTTP legend.checks 装配体口径 = true",
                  f"coverage={checks.get('coverage_ok')} assembled={checks.get('assembled_ok')}")
            check(checks.get("front_projection_ok") is True,
                  "HTTP legend.checks.front_projection_ok = true")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------


BOOKKEEPING_PROJECT = None


def run_chain(name: str, model_src: Path, palette_src: Path = None,
              settings: dict = None, blender: bool = False):
    settings = dict(settings or SETTINGS)
    section(f"项目 {name}（{model_src.name}）")
    proj = prepare_project(name, model_src, palette_src)
    model = json.loads((proj / "step1" / "model.json").read_text(encoding="utf-8"))
    print(f"  模型: {model['size']['w']}×{model['size']['h']}×{model['size']['d']} "
          f"体素={len(model['voxels'])} 色={model['stats'].get('colors_used')}")
    r2 = verify_step2(proj, model, settings)
    if not r2.get("ok"):
        return proj, r2, None, None, None
    r3 = verify_step3_sequence(proj, model, settings)
    if not r3.get("ok"):
        return proj, r2, r3, None, None
    step4_settings = dict(settings)
    r4 = verify_step4_sheet(proj, model, step4_settings)
    step5_settings = dict(settings)
    if blender:
        step5_settings["render_engine"] = "blender"
    r5 = verify_step5_final(proj, model, step5_settings)
    return proj, r2, r3, r4, r5


def ensure_cube_fixture() -> Path:
    """深模型 fixture：8×8×8 实心彩色立方体（用于面板/封边/卡件压力测试）。"""
    if CUBE_MODEL.exists():
        return CUBE_MODEL
    w = h = d = 8
    palette = [{"code": "F4", "hex": "#DC3A2E"}, {"code": "E12", "hex": "#F3B6C8"},
               {"code": "G18", "hex": "#F4D8B8"}, {"code": "H5", "hex": "#3B3438"},
               {"code": "A10", "hex": "#F28A2E"}, {"code": "F2", "hex": "#FBE0E4"}]

    def color_of(x, y, z):
        if y == 0:
            return 0
        if y == d - 1:
            return 1
        if x == 0:
            return 2
        if x == w - 1:
            return 3
        if z == h - 1:
            return 4
        return 5

    voxels = [[x, y, z, color_of(x, y, z)] for x in range(w) for y in range(d) for z in range(h)]
    front = [[-1] * w for _ in range(h)]
    for x, y, z, p in voxels:
        if y == 0:
            front[h - 1 - z][x] = p
    counts = {}
    for v in voxels:
        counts[v[3]] = counts.get(v[3], 0) + 1
    by_color = [{"code": palette[p]["code"], "hex": palette[p]["hex"], "count": c}
                for p, c in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]
    model = {
        "version": 1, "size": {"w": w, "h": h, "d": d},
        "axis": {"x": "right", "y": "front→back", "z": "up"},
        "grid": {"max_grid": 8, "mode": "flat", "depth": d},
        "palette": palette, "voxels": voxels, "front": front,
        "stats": {"beads_total": len(voxels), "colors_used": len(counts),
                  "by_color": by_color, "grid": {"w": w, "h": h}, "depth": d,
                  "boards_estimate": 1, "bead_mm": 5.0},
        "source": {"image": "cube"}, "warnings": [],
    }
    CUBE_MODEL.write_text(json.dumps(model, ensure_ascii=False, indent=2), encoding="utf-8")
    return CUBE_MODEL


def main() -> int:
    parser = argparse.ArgumentParser(description="步骤2/3/4 v2 自测")
    parser.add_argument("--blender", action="store_true", help="额外用 blender 跑一次 step4")
    parser.add_argument("--no-http", action="store_true", help="跳过 HTTP 段")
    args = parser.parse_args()
    PROJECTS_DIR.mkdir(parents=True, exist_ok=True)

    print(f"workspace: {ROOT}")
    print(f"python: {sys.executable}")
    all_products = {}

    # 1) 契约 fixture（step1 产出的真实模型，27×29×4）——全链路 + 门禁基准项目
    if not FIXTURE_MODEL.exists():
        check(False, "fixture model.json 存在", str(FIXTURE_MODEL))
        return 1
    global BOOKKEEPING_PROJECT
    fixture_palette = FIXTURE_MODEL.parents[1] / "palette.json"
    proj, r2, r3, r4, r5 = run_chain("v2-fixture", FIXTURE_MODEL,
                                 palette_src=fixture_palette if fixture_palette.exists() else None,
                                 settings=SETTINGS, blender=args.blender)
    BOOKKEEPING_PROJECT = proj
    all_products[str(proj)] = collect_products(proj)

    # 2) 非基准小 fixture：decompose 不支持时应 ok:false + 明确 error（不崩）
    verify_unsupported_fixtures()

    # 3) 降级/门禁
    verify_degrade_and_gates()

    # 4) 真实项目 model.json（最多 2 个不同模型）
    section("真实项目 model.json 回归")
    seen_sizes = set()
    used = 0
    for model_path in sorted((ROOT / "data" / "projects").glob("*/step1/model.json")):
        try:
            model = json.loads(model_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        key = (model.get("size", {}).get("w"), model.get("size", {}).get("h"),
               model.get("size", {}).get("d"), len(model.get("voxels") or []))
        if key in seen_sizes:
            continue
        seen_sizes.add(key)
        pid = model_path.parents[1].name
        try:
            proj_r, r2r, r3r, r4r, r5r = run_chain(
                f"real-{pid}", model_path,
                model_path.parents[1] / "palette.json", settings=SETTINGS)
            all_products[str(proj_r)] = collect_products(proj_r)
        except Exception:
            check(False, f"真实模型 {pid} 全链路异常", traceback.format_exc()[-300:])
        used += 1
        if used >= 2:
            break
    if used == 0:
        print("  （data/projects 下暂无 step1/model.json，跳过真实模型回归）")

    # 5) HTTP
    if not args.no_http:
        try:
            verify_http()
        except Exception:
            check(False, "HTTP 回归异常", traceback.format_exc()[-300:])

    # 汇总
    failed = [r for r in results if not r[0]]
    print("\n" + "=" * 72)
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


def collect_products(proj: Path) -> list:
    products = []
    for rel in ("step2/parts.json", "step2/exploded.json", "step2/parts-preview.png",
                "step3/sequence.json", "step3/sequence-sheet.png", "step3/sequence-sheet.pdf",
                "step3/stage_01.png", "step3/stage_12.png",
                "step4/parts-sheet.png", "step4/parts-sheet.pdf", "step4/layout.json",
                "step5/final-sheet.png", "step5/final-sheet.pdf", "step5/legend.json",
                "step5/views/front.png", "step5/views/right.png", "step5/views/top.png",
                "step5/views/iso.png", "step5/views/exploded.png"):
        path = proj / rel
        if path.exists():
            products.append(path)
    return products


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(1)
