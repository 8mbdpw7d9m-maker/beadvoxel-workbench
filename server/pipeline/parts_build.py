"""步骤2 · 沿 Y 逐层拆件 + 贯穿销 + 爆炸图数据。

算法（详见 docs/steps234-algorithm.md）：
1. 每个 y 层（1 格厚，plane=XZ）按 4 邻接拆连通分量 → 独立平面件；
2. 在「全深度列」（所有 y 层都有体素的 (x,z)）里自动选贯穿销：
   - 排除贴边 / 窗口中（要求 3×3 在每一层都实心）;
   - 排除移除后会断开层内连通性的「铰点」列；
   - auto：模型宽 W≥10 → 2 根，否则 1 根；对称 + 上下分散评分选位；
3. 从所有层挖去销孔（每孔 1 颗豆移到销件），生成 YROD 销件；
4. 严格守恒校验：件非空格 + 销格 = 模型体素；无重复占格；
   整数刚性变换回放世界格与模型颜色一致；每件 4 邻接连通。
校验失败 → ok:false + 原因（写入 step2.log 并返回）。

产物：step2/parts.json、step2/exploded.json、step2/parts-preview.png、step2/step2.log
"""

from __future__ import annotations

import json
import time
import traceback
from pathlib import Path

from PIL import Image, ImageDraw

try:
    from . import sheet_common as sc
    from .explode import build_exploded
except ImportError:  # 直接按目录/脚本导入
    import sheet_common as sc
    from explode import build_exploded


# ---------------------------------------------------------------------------
# 图算法（整数格）
# ---------------------------------------------------------------------------


def connected_components(cells) -> list:
    """4 邻接（x±1 / z±1）连通分量，返回按 (-size, min_x, min_z) 排序的集合列表。"""
    remaining = set(cells)
    comps = []
    while remaining:
        start = min(remaining)
        stack = [start]
        remaining.discard(start)
        comp = {start}
        while stack:
            cx, cz = stack.pop()
            for nx, nz in ((cx + 1, cz), (cx - 1, cz), (cx, cz + 1), (cx, cz - 1)):
                if (nx, nz) in remaining:
                    remaining.discard((nx, nz))
                    comp.add((nx, nz))
                    stack.append((nx, nz))
        comps.append(comp)
    comps.sort(key=lambda c: (-len(c), min(c)[0], min(c)[1]))
    return comps


def component_count(cells) -> int:
    return len(connected_components(cells))


def is_connected(cells) -> bool:
    return len(cells) <= 1 or component_count(cells) == 1


def articulation_cells(cells) -> list:
    """返回移除后会断开连通性的格（单格细颈）。"""
    cells = set(cells)
    if len(cells) <= 2:
        return []
    base = component_count(cells)
    out = []
    for cell in sorted(cells):
        rest = cells - {cell}
        if not rest:
            continue
        if component_count(rest) != base:
            out.append(cell)
    return out


def chebyshev_solid_radius(cell, layer_sets, max_r: int = 8) -> int:
    """所有层里以 cell 为中心的「实心切比雪夫半径」的最小值。"""
    r = 0
    cx, cz = cell
    while r < max_r:
        rr = r + 1
        ok = True
        for layer in layer_sets:
            for dx in range(-rr, rr + 1):
                for dz in range(-rr, rr + 1):
                    if max(abs(dx), abs(dz)) <= r:
                        continue
                    if (cx + dx, cz + dz) not in layer:
                        ok = False
                        break
                if not ok:
                    break
            if not ok:
                break
        if not ok:
            break
        r = rr
    return r


def column_removal_safe(cell, layer_sets) -> bool:
    """挖掉 (x,z) 这一列后，每一层的连通分量数必须不变（不产生断裂小片）。"""
    for layer in layer_sets:
        if cell not in layer:
            return False
        before = component_count(layer)
        after_cells = set(layer)
        after_cells.discard(cell)
        if component_count(after_cells) != before:
            return False
    return True


# ---------------------------------------------------------------------------
# 销选择
# ---------------------------------------------------------------------------


def _parse_pin_count(pin_count, w: int) -> int:
    if pin_count is None or pin_count == "auto":
        return 2 if w >= 10 else 1
    try:
        return max(0, min(3, int(pin_count)))
    except (TypeError, ValueError):
        return 2 if w >= 10 else 1


def select_pins(layers: dict, w: int, h: int, d: int, pin_count, warnings: list) -> list:
    """在全部深度列中选贯穿销位置，返回 [{'x':x,'z':z,'r':r}]（最多 3 根）。"""
    desired = _parse_pin_count(pin_count, w)
    layer_sets = [set(layers[y].keys()) for y in range(d)]
    full = set.intersection(*layer_sets) if layer_sets else set()
    interior = [(x, z) for (x, z) in full if 1 <= x <= w - 2 and 1 <= z <= h - 2]
    if not interior:
        warnings.append("没有全深度内列：模型各层轮廓不重合，无法生成贯穿销（件仍可叠装）")
        return []
    candidates = []
    for (x, z) in interior:
        if not column_removal_safe((x, z), layer_sets):
            continue
        r = chebyshev_solid_radius((x, z), layer_sets)
        candidates.append({"x": x, "z": z, "r": r})
    # 优先：3×3 全实心（r≥1，避开边缘/窗口/细颈）；不足时放宽
    strict = [c for c in candidates if c["r"] >= 1]
    if len(strict) < desired:
        pool = sorted(candidates, key=lambda c: (-c["r"], c["x"], c["z"]))
        if len(strict) < len(pool):
            warnings.append("可用的全深度「实心内部列」不足，销位放宽到贴边候选（请人工复核孔位）")
        candidates = pool
    else:
        candidates = strict
    if not candidates:
        warnings.append("全深度列都存在断裂风险（铰点），未生成贯穿销")
        return []

    cx, cz = (w - 1) / 2.0, (h - 1) / 2.0

    def dist(c):
        return ((c["x"] - cx) ** 2 + (c["z"] - cz) ** 2) ** 0.5

    candidates.sort(key=lambda c: (-c["r"], dist(c), c["x"], c["z"]))
    if desired <= 0:
        return []
    if desired == 1:
        chosen = [candidates[0]]
    else:
        top = candidates[: min(len(candidates), 30)]
        min_sep = max(2, min(w, h) // 8)
        z_min_sep = max(1, h // 10)
        best = None
        for i in range(len(top)):
            for j in range(i + 1, len(top)):
                a, b = top[i], top[j]
                sep = max(abs(a["x"] - b["x"]), abs(a["z"] - b["z"]))
                if sep < min_sep:
                    continue
                min_r = min(a["r"], b["r"])
                sym = abs((a["x"] + b["x"]) - (w - 1))
                sym_bonus = 8 if sym <= 1 else (4 if sym <= 3 else 0)
                dz = abs(a["z"] - b["z"])
                sep_bonus = 6 if (h * 0.12 <= dz <= h * 0.65) else (2 if dz >= z_min_sep else 0)
                score = 20.0 * min_r + sym_bonus + sep_bonus - 0.3 * (dist(a) + dist(b))
                key = (score, -sep)
                if best is None or key > best[0]:
                    best = (key, [a, b])
        if best is None:
            warnings.append("找不到满足间距的全深度销位组合，只生成 1 根销")
            chosen = [candidates[0]]
        else:
            chosen = best[1]
            if desired >= 3:
                extra = None
                for c in candidates:
                    if any(c["x"] == ch["x"] and c["z"] == ch["z"] for ch in chosen):
                        continue
                    if all(max(abs(c["x"] - ch["x"]), abs(c["z"] - ch["z"])) >= max(2, min(w, h) // 10)
                           for ch in chosen):
                        extra = c
                        break
                if extra is None:
                    warnings.append("第 3 根销没有足够分散的候选，仅使用 2 根")
                else:
                    chosen.append(extra)
    chosen = chosen[: max(1, desired)]
    if len(chosen) < desired:
        warnings.append(f"pin_count={desired}，实际只找到 {len(chosen)} 根可用贯穿销")
    return sorted(chosen, key=lambda c: (c["x"], c["z"]))


# ---------------------------------------------------------------------------
# 拆件
# ---------------------------------------------------------------------------


def _component_name(layer: int, index: int, is_main: bool, cells: set) -> str:
    suffix = "·主片" if is_main else ""
    return f"层{layer} 件{index}{suffix}"


def build_plates(layers: dict, pin_cells: dict, w: int, h: int, d: int,
                 palette: list, warnings: list) -> tuple:
    """按层拆 4 邻接件，并从每层挖去销孔。返回 (plate_parts, holes_by_part, pin_removed)。"""
    plate_specs = []
    pin_holes = {pid: [] for pid in pin_cells}
    for layer in range(d):
        layer_cells = layers[layer]
        comps = connected_components(set(layer_cells.keys()))
        for comp_index, comp in enumerate(comps, start=1):
            my_holes = []
            for pid, cell in pin_cells.items():
                if cell in comp:
                    my_holes.append((pid, cell))
            cells = set(comp) - {cell for _pid, cell in my_holes}
            for pid, cell in my_holes:
                pin_holes[pid].append((cell[0], layer, cell[1]))
            if not cells:
                warnings.append(f"层 {layer} 的 1 格小件正好在销位上，整件被销替代（件号跳过）")
                continue
            xs = [c[0] for c in comp]
            zs = [c[1] for c in comp]
            x0, x1 = min(xs), max(xs)
            z_top = max(zs)
            cols, rows = x1 - x0 + 1, max(zs) - min(zs) + 1
            grid = [[-1] * cols for _ in range(rows)]
            for (x, z) in cells:
                grid[z_top - z][x - x0] = layer_cells[(x, z)]
            connected = is_connected(cells)
            if not connected:
                warnings.append(f"层 {layer} 件 {comp_index} 在挖孔后断开（销位选择异常）")
            plate_specs.append({
                "id": None,
                "name": _component_name(layer, comp_index, comp_index == 1, comp),
                "plane": "XZ",
                "normal": "Y",
                "layer": layer,
                "qty": 1,
                "cols": cols,
                "rows": rows,
                "grid": grid,
                "origin": [x0, layer, z_top],
                "holes": [[x, z] for x, z in sorted({cell for _pid, cell in my_holes})],
                "hole_pins": [pid for pid, _cell in my_holes],
                "cells_set": sorted(cells),
                "fragile": [],
                "note": "",
                "assembleOrder": 0,
            })
    # 稳定编号：层升序；层内主片（格数最多）优先，再按最小 x、最大 z
    plate_specs.sort(key=lambda p: (p["layer"], -len(p.get("cells_set") or []),
                                    p["origin"][0], -p["origin"][2]))
    for idx, part in enumerate(plate_specs, start=1):
        part["id"] = f"P{idx:02d}"
    return plate_specs, pin_holes


def build_pins(pin_cells: dict, pin_holes: dict, layers: dict, palette: list,
               d: int, warnings: list) -> list:
    """生成 YROD 销件：颜色取被挖格主色（同颗数取小 palette 下标）。"""
    pins = []
    for idx, (pid, cell) in enumerate(sorted(pin_cells.items(), key=lambda kv: (kv[1][0], kv[1][1])), start=1):
        removed = pin_holes.get(pid) or []
        color_counts = {}
        for (x, y, z) in removed:
            p = layers[y].get((x, z))
            if p is not None:
                color_counts[p] = color_counts.get(p, 0) + 1
        if color_counts:
            main_p = sorted(color_counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        else:
            main_p = 0
            warnings.append(f"{pid} 没有可用的挖孔颜色，销件颜色回退到调色板第 1 色")
        entry = sc.palette_entry(palette, main_p)
        pins.append({
            "id": None,
            "name": f"贯穿销 {idx}",
            "plane": "YROD",
            "normal": "Y",
            "layer": None,
            "qty": 1,
            "cols": d,
            "rows": 1,
            "grid": [[main_p] * d],
            "origin": [cell[0], 0, cell[1]],
            "holes": [],
            "hole_pins": [],
            "fragile": [],
            "note": "先穿入；第 0 格 = 前脸 y=0",
            "assembleOrder": 0,
            "_cell": [cell[0], cell[1]],
            "_color_code": entry["code"],
            "_removed": removed,
        })
    for idx, pin in enumerate(pins, start=1):
        pin["id"] = f"N{idx}"
    return pins


def attach_palette(parts: list, palette: list, symbols: dict, warnings: list) -> None:
    for part in parts:
        counts = {}
        for row in part.get("grid") or []:
            for p in row:
                if isinstance(p, int) and p >= 0:
                    counts[p] = counts.get(p, 0) + 1
        local = []
        for p, count in sorted(counts.items(), key=lambda kv: (-kv[1], sc.palette_entry(palette, kv[0])["code"])):
            entry = sc.palette_entry(palette, p)
            local.append({
                "code": entry["code"],
                "hex": entry["hex"],
                "symbol": symbols.get(p, ""),
                "count": count,
                "p": int(p),
            })
        part["localPalette"] = local


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------


def validate_parts(model: dict, parts: list, pins_meta: list, d: int) -> dict:
    """严格守恒校验：件非空格 + 销格 = 模型体素；无重复占格；回放颜色一致。"""
    vm = sc.model_voxel_map(model)
    expected = vm["map"]
    n_model = len(expected)
    bead_seen = {}          # 物理豆格（件 + 销）
    duplicate = []
    color_mismatch = []
    missing_pin_cell = []
    grid_dims_ok = True
    connectivity_ok = True
    bad_conn = []
    part_cells = 0
    pin_cells = 0
    holes_all = []

    def add_bead(world, p):
        if world in bead_seen:
            duplicate.append(world)
        bead_seen[world] = p

    for part in parts:
        grid = part.get("grid") or []
        cols, rows = int(part.get("cols") or 0), int(part.get("rows") or 0)
        if len(grid) != rows or any(len(row) != cols for row in grid):
            grid_dims_ok = False
        origin = part.get("origin") or [0, 0, 0]
        if any(not isinstance(v, int) for v in origin):
            grid_dims_ok = False
        plane = part.get("plane")
        if plane == "YROD":
            if cols != d or rows != 1:
                grid_dims_ok = False
            for row, line in enumerate(grid):
                for col, p in enumerate(line):
                    if isinstance(p, int) and p >= 0:
                        pin_cells += 1
                        world = (origin[0], origin[1] + col, origin[2])
                        add_bead(world, p)
                        if world not in expected:
                            color_mismatch.append((world, p, None))
            # 销长必须 = D 且与 parts.json.pins 一致
            continue
        local_cells = set()
        for row, line in enumerate(grid):
            for col, p in enumerate(line):
                if isinstance(p, int) and p >= 0:
                    part_cells += 1
                    local_cells.add((row, col))
                    world = (origin[0] + col, origin[1], origin[2] - row)
                    add_bead(world, p)
                    want = expected.get(world)
                    if want is None:
                        color_mismatch.append((world, p, None))
                    elif want != p:
                        color_mismatch.append((world, p, want))
        # 连通性（挖孔后，按世界 (x,z) 判断）
        world_cells = {(origin[0] + col, origin[2] - row) for (row, col) in local_cells}
        if not is_connected(world_cells):
            connectivity_ok = False
            bad_conn.append(part.get("id"))
        # 孔位：必须落在模型内、不能被本件当豆格占着，并且由某根销贯穿
        for hx, hz in sc.part_holes_world(part):
            world = (hx, origin[1], hz)
            holes_all.append(world)
            if world not in expected:
                color_mismatch.append((world, -1, expected.get(world)))
            if world in bead_seen:
                duplicate.append(world)

    # 销孔与销格必须一一对应
    pin_positions = set()
    for pin in parts:
        if pin.get("plane") == "YROD":
            o = pin.get("origin") or [0, 0, 0]
            for col in range(int(pin.get("cols") or 0)):
                pin_positions.add((o[0], o[1] + col, o[2]))
    hole_set = set(holes_all)
    if hole_set != pin_positions:
        missing_pin_cell = sorted(hole_set ^ pin_positions)[:8]

    missing = [k for k in expected if k not in bead_seen]
    extra = [k for k in bead_seen if k not in expected]
    conservation = (part_cells + pin_cells) == n_model and not missing and not extra
    pins_ok = all(
        int(pin.get("rows") or 0) == 1 and int(pin.get("cols") or 0) == d
        for pin in parts if pin.get("plane") == "YROD"
    )
    pin_meta_ok = len(pins_meta) == sum(1 for p in parts if p.get("plane") == "YROD") and all(
        int(item.get("length") or 0) == d for item in pins_meta
    )
    checks = [
        {"name": "件非空格 + 销格 = 模型体素数", "ok": conservation,
         "detail": f"{part_cells} + {pin_cells} = {part_cells + pin_cells}（模型 {n_model}）"},
        {"name": "无重复占格", "ok": not duplicate,
         "detail": f"重复 {len(duplicate)} 格" + (f"：{duplicate[:5]}" if duplicate else "")},
        {"name": "整数刚性变换回放无丢格/多格", "ok": not missing and not extra,
         "detail": f"缺 {len(missing)} 格，多 {len(extra)} 格"
                   + (f"；缺：{missing[:3]}" if missing else "")},
        {"name": "回放颜色与模型一致（板片）/ 销格在模型内", "ok": not color_mismatch,
         "detail": f"不一致 {len(color_mismatch)} 处"
                   + (f"：{color_mismatch[:3]}" if color_mismatch else "")},
        {"name": "grid 尺寸/行 0=最上/列 0=最左（整数 origin）", "ok": grid_dims_ok,
         "detail": "全部件 grid 行列数与 cols/rows 一致"},
        {"name": "每件挖孔后 4 邻接连通", "ok": connectivity_ok,
         "detail": "全部连通" if connectivity_ok else f"断开件：{bad_conn}"},
        {"name": "销件 = 1×D YROD、孔位与销格一一对应", "ok": pins_ok and pin_meta_ok and not missing_pin_cell,
         "detail": f"销 {len(pins_meta)} 根，孔位 {len(hole_set)} 格"
                   + (f"，差异：{missing_pin_cell}" if missing_pin_cell else "")},
    ]
    ok = all(c["ok"] for c in checks)
    return {
        "ok": ok,
        "checks": checks,
        "beads_expected": n_model,
        "beads_parts": part_cells,
        "beads_pins": pin_cells,
        "beads_total": part_cells + pin_cells,
        "duplicates": duplicate,
        "missing": missing,
        "extra": extra,
        "color_mismatch": color_mismatch,
        "holes_total": len(hole_set),
        "pin_count": len(pins_meta),
        "model_duplicates": vm["info"]["duplicates"],
        "model_out_of_bounds": vm["info"]["out_of_bounds"],
    }


def detect_fragile(parts: list, warnings: list) -> list:
    """单格细颈检测（移除该格会把件断成两片）。返回 fragile 字符串列表。"""
    fragile = []
    for part in parts:
        if part.get("plane") == "YROD":
            continue
        cells = set()
        origin = part.get("origin") or [0, 0, 0]
        for row, line in enumerate(part.get("grid") or []):
            for col, p in enumerate(line):
                if isinstance(p, int) and p >= 0:
                    cells.add((origin[0] + col, origin[2] - row))
        if len(cells) > 600:
            warnings.append(f"{part.get('id')} 格数较多，跳过逐格细颈检测（>600 格）")
            continue
        arts = articulation_cells(cells)
        for (x, z) in arts[:6]:
            text = f"{part.get('id')} 单格细颈 @ ({x},{part.get('layer')},{z})"
            part.setdefault("fragile", []).append(text)
            fragile.append(text)
    if fragile:
        warnings.append(f"检测到 {len(fragile)} 个单格细颈（脆弱点），详见 parts.json stats.fragile；"
                        f"示例：{fragile[0]}")
    return fragile


# ---------------------------------------------------------------------------
# 预览图
# ---------------------------------------------------------------------------


def render_preview(parts: list, palette: list, symbols: dict, out_path: Path,
                   meta: dict) -> Path:
    style = {"pad": 6, "title_px": 17, "meta_px": 13, "orient_px": 12, "legend_px": 11, "gap": 3}
    cell = 13
    if len(parts) > 20:
        cell = 9
    layouts = [sc.PieceCardLayout(part, cell, None, symbols, style) for part in parts]
    rects = [(layout.width, layout.height) for layout in layouts]
    width = max(1100, meta.get("min_width", 1100))
    packed = sc.pack_shelf(rects, width, 100000, hgap=12, vgap=12)
    if packed is None:  # 极端兜底：单列
        x = y = 0
        positions = []
        for w_, h_ in rects:
            positions.append((0, y))
            y += h_ + 12
        block_w, block_h = max(w_ for w_, _ in rects), y
    else:
        positions, block_w, block_h = packed
    header_h = 74
    canvas_w = max(block_w + 48, 1100)
    canvas_h = header_h + block_h + 40
    img = Image.new("RGB", (canvas_w, canvas_h), (252, 250, 245))
    draw = ImageDraw.Draw(img)
    title_font = sc.load_font(30, bold=True)
    sub_font = sc.load_font(19)
    draw.text((24, 16), "步骤2 · 拆件/爆炸预览", font=title_font, fill=(36, 28, 20))
    sub = (f'{meta.get("plates", 0)} 个平面件 + {meta.get("pins", 0)} 根贯穿销 = '
           f'{meta.get("parts_total", 0)} 件 · 总 {meta.get("beads", 0)} 颗 · '
           f'{meta.get("colors", 0)} 色 · 模型 {meta.get("w", 0)}×{meta.get("h", 0)}×{meta.get("d", 0)} 格')
    draw.text((24, 50), sub, font=sub_font, fill=(96, 82, 66))
    draw.line([24, header_h - 8, canvas_w - 24, header_h - 8], fill=(200, 188, 172), width=2)
    for layout, (px, py) in zip(layouts, positions):
        layout.draw(draw, 24 + px, header_h + py, palette)
    sc.ensure_dir(out_path.parent)
    img.save(out_path, "PNG")
    return out_path


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------


def _empty_result(error: str):
    return {"ok": False, "error": error, "artifacts": {}, "stats": {}, "warnings": []}


def run_step2(project_dir, settings: dict = None) -> dict:
    start = time.time()
    project_dir = Path(project_dir)
    step_dir = project_dir / "step2"
    log_lines = []
    warnings = []

    def log(text=""):
        log_lines.append(text)

    def finish(result: dict) -> dict:
        result["duration_ms"] = int((time.time() - start) * 1000)
        result.setdefault("warnings", [])
        log("")
        log(f"[done] ok={result.get('ok')} duration_ms={result['duration_ms']} "
            f"warnings={len(result.get('warnings') or [])}")
        if result.get("error"):
            log(f"[error] {result['error']}")
        try:
            sc.write_text(step_dir / "step2.log", "\n".join(log_lines))
        except Exception:
            pass
        return result

    try:
        settings = sc.merge_settings(settings)
        sc.ensure_dir(step_dir)
        log(f"step2 start {sc.now_iso()}")
        log(f"project_dir={project_dir}")
        log(f"settings: mode={settings.get('mode')} depth={settings.get('depth')} "
            f"pin_count={settings.get('pin_count')} bead_mm={settings.get('bead_mm')}")

        model, model_path = sc.load_model(project_dir)
        if model is None:
            return finish(_empty_result("需要先完成步骤1（缺少 step1/model.json）"))
        log(f"input: {model_path}")

        vm = sc.model_voxel_map(model)
        size = vm["size"]
        w, h, d = size["w"], size["h"], size["d"]
        voxels = vm["map"]
        log(f"model size: {w}×{h}×{d}, voxels={len(voxels)}")
        if not voxels:
            return finish(_empty_result("步骤1 模型为空（voxels 为 0）"))
        if vm["info"]["duplicates"]:
            msg = f"步骤1 模型有重复体素 {len(vm['info']['duplicates'])} 个（如 {vm['info']['duplicates'][:3]}）"
            return finish(_empty_result(msg))
        if vm["info"]["out_of_bounds"]:
            msg = f"步骤1 模型有越界体素 {len(vm['info']['out_of_bounds'])} 个"
            return finish(_empty_result(msg))
        if int(settings.get("depth") or 0) and int(settings["depth"]) != d:
            warnings.append(f"settings.depth={settings['depth']} 与模型 depth={d} 不一致，以模型为准")

        palette = sc.resolve_palette(model, project_dir)
        log(f"palette entries: {len(palette)}")
        max_p = max(voxels.values()) if voxels else -1
        if max_p >= len(palette):
            warnings.append(f"model.voxels 用到 palette 下标 {max_p}，但 model.palette 只有 {len(palette)} 条；"
                            f"缺失色号用兜底色")
            log(f"WARNING palette 覆盖不足: max_p={max_p} len={len(palette)}")

        # 分层
        layers = {y: {} for y in range(d)}
        for (x, y, z), p in voxels.items():
            layers[y][(x, z)] = p
        log("layer cells: " + ", ".join(f"y={y}:{len(layers[y])}" for y in range(d)))

        # 销选择
        pin_cols = select_pins(layers, w, h, d, settings.get("pin_count"), warnings)
        log(f"pins selected: {[(c['x'], c['z'], c['r']) for c in pin_cols]}")
        pin_cells = {f"P{i + 1}": (c["x"], c["z"]) for i, c in enumerate(pin_cols)}

        # 拆板片 + 挖孔
        plates, pin_holes = build_plates(layers, pin_cells, w, h, d, palette, warnings)
        pins = build_pins(pin_cells, pin_holes, layers, palette, d, warnings)
        parts = plates + pins
        log(f"plates={len(plates)} pins={len(pins)}")

        # 颜色统计 + 全局符号
        counts = sc.parts_color_counts(parts)
        entries = sc.assign_symbols(counts, palette)
        symbols = {e["p"]: e["symbol"] for e in entries}
        attach_palette(parts, palette, symbols, warnings)

        # 装配顺序：销 0；板片从后往前
        plate_order = sorted(plates, key=lambda p: (-int(p["layer"]), p["id"]))
        for idx, part in enumerate(plate_order, start=1):
            part["assembleOrder"] = idx

        # 校验
        pins_meta = []
        for pin in pins:
            pins_meta.append({
                "id": pin["id"],
                "cells": [[pin["origin"][0], pin["origin"][2]]],
                "length": int(pin["cols"]),
                "color": pin.get("_color_code", ""),
                "p": int(pin["grid"][0][0]),
            })
        fragile = detect_fragile(plates, warnings)
        validation = validate_parts(model, parts, pins_meta, d)
        log("validation checks:")
        for check in validation["checks"]:
            log(f"  [{'OK' if check['ok'] else 'FAIL'}] {check['name']} — {check['detail']}")
        if validation["missing"]:
            log(f"  missing cells (first 10): {validation['missing'][:10]}")
        if validation["extra"]:
            log(f"  extra cells (first 10): {validation['extra'][:10]}")

        # 清掉内部临时字段再落盘
        for part in parts:
            for key in ("cells_set", "hole_pins", "_cell", "_color_code", "_removed"):
                part.pop(key, None)

        by_color = entries
        beads_total = int(validation["beads_total"])
        stats = {
            "parts_total": len(parts),
            "plates_total": len(plates),
            "pins_total": len(pins),
            "beads_total": beads_total,
            "beads_model": int(validation["beads_expected"]),
            "holes_total": int(validation["holes_total"]),
            "colors_used": len(by_color),
            "layers": d,
            "grid": {"w": w, "h": h},
            "depth": d,
            "pin_count": len(pins),
            "by_color": sc.normalize_by_color(by_color),
            "fragile": fragile,
        }
        exploded = build_exploded(model, parts, pins_meta, settings=settings, warnings=warnings)

        # 落盘
        parts_doc = {
            "version": 1,
            "size": {"w": w, "h": h, "d": d},
            "axis": {"x": "right", "y": "front→back", "z": "up"},
            "generated_at": sc.now_iso(),
            "settings": settings,
            "parts": parts,
            "pins": pins_meta,
            "stats": stats,
            "validation": validation,
            "warnings": warnings,
        }
        sc.save_json(step_dir / "parts.json", parts_doc)
        explode_doc = {"version": 1, **exploded, "generated_at": sc.now_iso()}
        if explode_doc.get("warnings") is None:
            explode_doc["warnings"] = []
        sc.save_json(step_dir / "exploded.json", explode_doc)
        log(f"wrote {step_dir / 'parts.json'}")
        log(f"wrote {step_dir / 'exploded.json'}")

        preview_path = step_dir / "parts-preview.png"
        render_preview(parts, palette, symbols, preview_path, {
            "plates": len(plates), "pins": len(pins), "parts_total": len(parts),
            "beads": beads_total, "colors": len(by_color), "w": w, "h": h, "d": d,
            "min_width": 1100,
        })
        log(f"wrote {preview_path}")

        artifacts = {
            "parts": "step2/parts.json",
            "exploded": "step2/exploded.json",
            "preview": "step2/parts-preview.png",
        }
        if not validation["ok"]:
            failed = "；".join(c["name"] for c in validation["checks"] if not c["ok"])
            result = {
                "ok": False,
                "error": f"拆件守恒/回放校验失败：{failed}",
                "artifacts": artifacts,
                "stats": stats,
                "warnings": warnings,
                "validation": validation,
            }
            return finish(result)

        log(f"stats: parts={len(parts)} beads={beads_total} colors={len(by_color)} fragile={len(fragile)}")
        result = {
            "ok": True,
            "error": None,
            "artifacts": artifacts,
            "stats": stats,
            "warnings": warnings,
            "validation": validation,
        }
        return finish(result)
    except Exception as exc:  # 不得 raise 到 HTTP 层
        err = f"步骤2 内部错误：{type(exc).__name__}: {exc}"
        log(sc.traceback_text())
        return finish(_empty_result(err))
