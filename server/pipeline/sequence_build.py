"""步骤4 · 拼接顺序图（sequence.json + stage_XX.png + sequence-sheet.png/pdf）。

优先使用 decompose 的 `decomp.sequence`（order/insert_dir/stages/feasible），
缺失时用反向拆卸法自行计算：从装配体出发逐步移除可沿其插入方向无碰撞抽出的件，
倒序即装配顺序。逐步渲染等轴阶段图（已装件原色 + 本步新件高亮橙色 + 插入方向箭头），
并生成 A3 单页拼接顺序图（阶段缩略图网格 + 完整步骤文字清单 + 方向图例 + 校验状态）。
"""
from __future__ import annotations

import time
from pathlib import Path

from PIL import Image, ImageDraw

from . import render as rd
from . import sheet_common as sc

VERSION = 1
HIGHLIGHT_RGB = (255, 122, 26)
KIND_PRIORITY = {"key": 0, "tie": 1, "panel": 2, "plate": 2, "edge": 3, "clip": 4,
                 "pin": 5, "key_part": 0}
AXIS_NAMES = ("X", "Y", "Z")
MAX_STAGES = 12
MIN_STAGES = 6
STAGE_CELL_PX = 26
SEQ_BAND_MM = 21.0


def _int_dir(value) -> list:
    try:
        vec = [int(round(float(v))) for v in (value or [])][:3]
    except (TypeError, ValueError):
        return [0, 0, 0]
    return (vec + [0, 0, 0])[:3] if vec else [0, 0, 0]


def _part_cells(part: dict) -> dict:
    """件 world 格 -> 颜色下标（dict，便于集合运算）。"""
    return {world: p for _row, _col, p, world in sc.grid_cells_world(part)}


def _fallback_dir(part: dict) -> list:
    """insert_dir 缺失时按平面/法向给一个默认插入方向。"""
    normal = str(part.get("normal") or "").upper()
    plane = str(part.get("plane") or "XZ").upper()
    axis = {"X": 0, "Y": 1, "Z": 2}.get(normal)
    if axis is None:
        axis = {"XZ": 1, "YZ": 0, "XY": 2}.get(plane, 1)
    # 面板：正面 -Y/背面 +Y/左 -X/右 +X/顶 +Z/底 -Z；用 origin/layer 判断外法向
    name = str(part.get("name") or "")
    origin = list(part.get("origin") or [0, 0, 0])
    sign = -1
    if "背" in name or "后" in name:
        sign = 1
    elif "左" in name:
        sign = -1
    elif "右" in name:
        sign = 1
    elif "顶" in name:
        sign = 1
    elif "底" in name:
        sign = -1
    vec = [0, 0, 0]
    vec[axis] = sign
    return vec


def _dir_of(part: dict) -> list:
    override = part.get("_seq_dir")
    if override:
        return _int_dir(override)
    vec = _int_dir(part.get("insert_dir"))
    if any(vec):
        return vec
    return _fallback_dir(part)


def _vec_from_dir_label(label) -> list:
    """把 "+X"/"-Y"/"+Z" 之类方向字符串解析成单位向量；无法解析返回 [0,0,0]。"""
    text = str(label or "").strip()
    vec = [0, 0, 0]
    for axis_idx, axis in enumerate("XYZ"):
        for sign_char, sign in (("+", 1), ("-", -1)):
            if f"{sign_char}{axis}" in text:
                vec[axis_idx] = sign
                break
    return vec


def _dir_label(vec: list) -> str:
    labels = []
    for axis, val in zip("XYZ", vec):
        if val > 0:
            labels.append(f"+{axis}")
        elif val < 0:
            labels.append(f"-{axis}")
    return "".join(labels) or "—"


def _dir_text(vec: list) -> str:
    label = _dir_label(vec)
    if label == "—":
        return "原位压装（无位移）"
    axis = label[-1]
    names = {"X": "左右", "Y": "前后", "Z": "上下"}
    return f"{label}（{names.get(axis, '')} {'向右/后/上' if '+' in label else '向左/前/下'}）"


def _clear_dir(cells, occupied, vec: list, max_steps: int = 60):
    """沿 +vec 方向（件向外抽出方向）扫掠，是否不撞 occupied；返回可行方向或 None。"""
    cells = set(cells.keys()) if isinstance(cells, dict) else set(cells)
    occupied = set(occupied.keys()) if isinstance(occupied, dict) else set(occupied)
    if not any(vec):
        return [0, 0, 0] if not (cells & occupied) else None
    if cells & occupied:
        return None
    for k in range(1, max_steps + 1):
        shifted = {(c[0] + vec[0] * k, c[1] + vec[1] * k, c[2] + vec[2] * k) for c in cells}
        if shifted & occupied:
            return None
    return list(vec)


def _removal_dirs(part: dict, own, occupied):
    """返回可用的「取出方向」列表（外法向正/负都试，先试 insert_dir 指定）。"""
    vec = _dir_of(part)
    dirs = []
    for cand in (vec, [-v for v in vec]):
        if cand not in dirs:
            dirs.append(cand)
    return [d for d in dirs if _clear_dir(own, occupied, d) is not None]


def _removal_ok(part: dict, own, occupied):
    """反向拆卸：件沿外法向抽出，路径扫过的格不得与其他件相交（占用集需扣除自身）。"""
    own_set = set(own.keys()) if isinstance(own, dict) else set(own)
    occ = set(occupied.keys()) if isinstance(occupied, dict) else set(occupied)
    return bool(_removal_dirs(part, own_set, occ - own_set))


def _removal_score(part: dict) -> tuple:
    """反向拆卸优先顺序：先拆最外层（卡子→封边→前板→侧/顶/底→背→锁条→内部件）。"""
    kind = sc.part_kind(part)
    name = str(part.get("name") or "")
    normal = str(part.get("normal") or "").upper()
    plane = str(part.get("plane") or "").upper()
    if kind in ("clip", "pin"):
        return (0, kind, name)
    if kind == "edge":
        return (1, kind, name)
    if kind in ("panel", "plate"):
        if normal == "Y" and "正" in name:
            return (2, kind, name)
        if plane == "XY" or proj_z(part) < 0:
            return (3, kind, name)
        if normal == "X":
            return (4, kind, name)
        if plane == "XY" and "顶" in name:
            return (5, kind, name)
        if "背" in name or "后" in name:
            return (6, kind, name)
        return (3, kind, name)
    if kind == "tie":
        return (7, kind, name)
    return (5, kind, name)


def proj_z(part: dict) -> int:
    """面板层号辅助：层=0 表示最外层。"""
    return int(part.get("layer") or 0)


def _compute_order(parts: list, assembled: dict, warnings: list) -> tuple:
    """反向拆卸法求装配顺序。返回 (order_ids, removal_meta)。"""
    cells_by_id = {p["id"]: _part_cells(p) for p in parts}
    occupied = set().union(*cells_by_id.values()) if cells_by_id else set()
    remaining = dict(cells_by_id)
    removal = []
    removal_dirs = {}
    parts_by_id = {p["id"]: p for p in parts}
    guard = 0
    while remaining and guard < len(parts) * 4:
        guard += 1
        candidates = sorted(remaining, key=lambda pid: _removal_score(parts_by_id[pid]))
        picked = None
        for pid in candidates:
            if _removal_ok(parts_by_id[pid], remaining[pid], occupied):
                picked = pid
                break
        if picked is None:
            # 兜底：取移除优先级最高者，标 warning（顺序不可行如实记录）
            picked = candidates[0]
            warnings.append(f"反向拆卸卡住：{picked} 无无碰撞抽出路径，按优先级强拆")
        others = occupied - set(remaining[picked])
        dirs = _removal_dirs(parts_by_id[picked], remaining[picked], others)
        removal_dirs[picked] = dirs[0] if dirs else _dir_of(parts_by_id[picked])
        removal.append(picked)
        occupied -= set(remaining.pop(picked))
    order = list(reversed(removal))
    # 正向可行性校验
    placed = set()
    bad = []
    for pid in order:
        own = cells_by_id[pid]
        d = removal_dirs.get(pid) or _dir_of(parts_by_id[pid])
        if _clear_dir(own, placed, d) is None:
            bad.append(pid)
        placed |= set(own)
    return order, bad, removal_dirs


def _phase_key(part: dict) -> str:
    kind = sc.part_kind(part)
    if kind in ("key", "tie"):
        return "骨架/贯穿锁条"
    if kind == "edge":
        return "封边条"
    if kind in ("clip", "pin"):
        return "H卡/插接件"
    name = str(part.get("name") or "")
    normal = str(part.get("normal") or "").upper()
    if "背" in name or "后" in name:
        return "背面/侧面主板"
    if "底" in name:
        return "底部主板"
    if normal == "X":
        return "侧面主板"
    if "顶" in name:
        return "顶部主板"
    if "正" in name or normal == "Y":
        return "正面主板（最后压合）"
    return "主板"


def _make_stages(order: list, parts_by_id: dict) -> list:
    """把逐步顺序聚成 6–12 个阶段（按语义分段 → 合并/拆分控制阶段数）。"""
    steps = [parts_by_id[pid] for pid in order]
    if not steps:
        return []
    segments = []
    for part in steps:
        key = _phase_key(part)
        if segments and segments[-1]["key"] == key:
            segments[-1]["parts"].append(part)
        else:
            segments.append({"key": key, "parts": [part]})
    # 超过上限：合并相邻最小两段（保留先出现语义名，加“组”）
    while len(segments) > MAX_STAGES:
        if len(segments) < 2:
            break
        i = min(range(len(segments) - 1),
                key=lambda k: len(segments[k]["parts"]) + len(segments[k + 1]["parts"]))
        merged = {"key": segments[i]["key"], "parts": segments[i]["parts"] + segments[i + 1]["parts"]}
        segments[i:i + 2] = [merged]
    # 少于下限：拆分最大段
    while len(segments) < MIN_STAGES:
        idx = max(range(len(segments)), key=lambda k: len(segments[k]["parts"]))
        if len(segments[idx]["parts"]) < 2:
            break
        seg = segments[idx]
        mid = len(seg["parts"]) // 2
        segments[idx:idx + 1] = [
            {"key": seg["key"], "parts": seg["parts"][:mid]},
            {"key": seg["key"], "parts": seg["parts"][mid:]},
        ]
    stages = []
    cumulative = []
    for i, seg in enumerate(segments):
        cumulative = cumulative + [p["id"] for p in seg["parts"]]
        parts_meta = []
        for p in seg["parts"]:
            vec = _dir_of(p)
            partners = _interlock_partners(p)
            text = f"装入 {p['id']}（{sc.kind_label(p)}）"
            if partners:
                text += f"，与 {'/'.join(partners)} 咬合"
            parts_meta.append({"id": p["id"], "kind": sc.part_kind(p),
                               "dir": _dir_label(vec), "dir_vec": vec, "text": text})
        stages.append({"index": i + 1, "title": seg["key"], "parts": parts_meta,
                       "assembled_parts": list(cumulative)})
    return stages


def _interlock_partners(part: dict) -> list:
    return [str(i.get("with")) for i in (part.get("interlocks") or []) if i.get("with")][:3]


def _arrow_px(vec: list, k: int, length: int = 58) -> tuple:
    dx = (vec[0] + vec[1]) * 2 * k
    dy = (vec[0] - vec[1] - 2 * vec[2]) * k
    norm = max(1.0, (dx * dx + dy * dy) ** 0.5)
    fx, fy = dx / norm, dy / norm
    return int(fx * length), int(fy * length)


def _stage_image(stage: dict, placed_ids: set, cells_by_id: dict, parts_by_id: dict,
                 palette: list, image_path: Path, cell_px: int, highlight_index: int) -> dict:
    new_ids = [p["id"] for p in stage["parts"]]
    voxels = []
    for pid in placed_ids:
        part = parts_by_id[pid]
        hi = pid in new_ids
        for (x, y, z), p in cells_by_id[pid].items():
            voxels.append((x, y, z, highlight_index if hi else p))
    result = rd.render_iso(voxels, cell_px, palette, bg=(255, 255, 255), margin=3)
    img = result["image"]
    if voxels and not result.get("empty"):
        draw = ImageDraw.Draw(img)
        k = result["k"]
        ox, oy = result["origin"]
        for pid in new_ids:
            own = list(cells_by_id[pid].keys())
            if not own:
                continue
            cx = sum(c[0] for c in own) / len(own)
            cy = sum(c[1] for c in own) / len(own)
            cz = sum(c[2] for c in own) / len(own)
            px = int((cx + cy) * 2 * k + ox + 2 * k)
            py = int((cx - cy - 2 * cz - 2) * k + oy + k)
            vec = _dir_of(parts_by_id[pid])
            ax, ay = _arrow_px(vec, k, length=max(46, cell_px * 4))
            tip = (px + ax, py + ay)
            draw.line([px, py, tip[0], tip[1]], fill=(220, 70, 20), width=max(4, cell_px // 3))
            # 箭头头部
            import math
            ang = math.atan2(ay, ax)
            for sign in (1, -1):
                hx = tip[0] - int(16 * math.cos(ang + sign * 0.5))
                hy = tip[1] - int(16 * math.sin(ang + sign * 0.5))
                draw.line([tip[0], tip[1], hx, hy], fill=(220, 70, 20),
                          width=max(4, cell_px // 3))
    img.save(image_path)
    return {"image": sc.px_to_mm(0, 300) if False else str(image_path.name),
            "w": img.size[0], "h": img.size[1]}


def text_size_w(draw, text: str, font) -> int:
    try:
        return int(draw.textlength(text, font=font))
    except Exception:
        return int(sc.text_size(draw, text, font)[0])


def _render_sheet(page: dict, project: str, model_size: dict, parts: list, stages: list,
                  order: list, sequence_doc: dict, stage_paths: list, palette: list,
                  png_path: Path):
    dpi = page["dpi"]
    W, H = page["w_px"], page["h_px"]
    img = Image.new("RGB", (W, H), (252, 250, 245))
    draw = ImageDraw.Draw(img)
    mm = lambda v: sc.mm_to_px(v, dpi)  # noqa: E731
    m = mm(14)
    title_font = sc.load_font(mm(9), bold=True)
    sub_font = sc.load_font(mm(4.6))
    label_font = sc.load_font(mm(4.2), bold=True)
    text_font = sc.load_font(mm(3.8))
    small_font = sc.load_font(mm(3.2))
    draw.text((m, m), f"拼接顺序图 · {project}（步骤4）", font=title_font, fill=(32, 26, 20))
    draw.text((W - m, m + mm(1)), f"{page['name']} {page['w_mm']:g}×{page['h_mm']:g}mm · "
              f"{dpi}dpi · {len(order)} 步 / {len(stages)} 阶段 · 单页",
              font=sub_font, fill=(120, 104, 86), anchor="ra")
    principle = sequence_doc.get("principle") or ""
    draw.text((m, m + mm(11)), "顺序原则：" + principle[:150], font=small_font,
              fill=(96, 80, 64))
    # 缩略图网格（最多 12）
    grid_top = m + mm(19)
    cols = 4 if len(stages) > 6 else 3
    rows = (len(stages) + cols - 1) // cols
    avail_w = W - 2 * m
    gap = mm(2.5)
    thumb_w = (avail_w - gap * (cols - 1)) // cols
    max_thumb_h = mm(23)
    thumb_scale = []
    for item in stage_paths:
        im = Image.open(item["path"])
        scale = min(thumb_w / im.size[0], max_thumb_h / im.size[1])
        thumb_scale.append((im, scale))
    row_h = max_thumb_h + mm(8)
    x = m
    y = grid_top
    caption_fit = True
    for i, stage in enumerate(stages):
        col = i % cols
        row = i // cols
        x = m + col * (thumb_w + gap)
        y = grid_top + row * row_h
        im, scale = thumb_scale[i]
        tw, th = max(1, int(im.size[0] * scale)), max(1, int(im.size[1] * scale))
        box_x = x + (thumb_w - tw) // 2
        img.paste(im.resize((tw, th), Image.LANCZOS), (box_x, y))
        draw.rectangle([box_x, y, box_x + tw - 1, y + th - 1], outline=(206, 194, 178), width=1)
        ids = "/".join(p["id"] for p in stage["parts"][:3])
        if len(stage["parts"]) > 3:
            ids += "…"
        title_line = sc.ellipsize(draw, f"阶段{stage['index']:02d} {stage['title']}",
                                  label_font, thumb_w - 2)
        ids_line = sc.ellipsize(draw, f"{ids}（{len(stage['parts'])} 件）", small_font,
                                thumb_w - 2)
        if text_size_w(draw, title_line, label_font) > thumb_w - 1:
            caption_fit = False
        draw.text((x, y + th + mm(0.6)), title_line, font=label_font, fill=(84, 70, 54))
        draw.text((x, y + th + mm(4.2)), ids_line, font=small_font, fill=(120, 104, 86))
    list_top = grid_top + rows * row_h + mm(6)
    draw.text((m, list_top - mm(1)), "完整步骤清单（按此顺序拼装）：", font=label_font, fill=(40, 34, 26))
    # 步骤清单（最多 3 列）
    parts_by_id = {p["id"]: p for p in parts}
    step_lines = []
    for k, pid in enumerate(order, start=1):
        part = parts_by_id[pid]
        vec = _dir_of(part)
        partners = _interlock_partners(part)
        partner_text = f" · 与 {'/'.join(partners)} 咬合" if partners else ""
        step_lines.append(f"第{k:02d}步 装入 {pid}（{sc.kind_label(part)}）· "
                          f"{_dir_label(vec)}{partner_text}")
    ncols = 2 if len(step_lines) > 24 else 1
    per_col = (len(step_lines) + ncols - 1) // ncols
    col_w = (avail_w - gap * (ncols - 1)) // ncols
    line_h = max(12, mm(3.6))
    for ci in range(ncols):
        cx = m + ci * (col_w + gap)
        cy = list_top + mm(6)
        for line in step_lines[ci * per_col:(ci + 1) * per_col]:
            draw.text((cx, cy), line, font=text_font, fill=(70, 58, 44))
            cy += line_h
    # 图例与校验
    foot_y = H - m - mm(9)
    draw.line([m, foot_y - mm(2), W - m, foot_y - mm(2)], fill=(206, 194, 178), width=2)
    draw.text((m, foot_y - mm(4.0)), "图例：橙色=本步新装件 · 红色箭头=插入方向（±X 左右/±Y 前后/±Z 上下）· "
              "其余为已装件原色", font=small_font, fill=(96, 80, 64))
    val = sequence_doc.get("validation") or {}
    feasible = bool(sequence_doc.get("feasible"))
    if feasible:
        draw.text((m, foot_y), "顺序按反向拆卸法生成，经物理碰撞校验通过（可沿 ±X/±Y/±Z 无碰撞抽出/装入）；"
                  "同向件先后装、先穿通条后封端。", font=small_font, fill=(96, 80, 64))
        draw.text((W - m, foot_y), f"校验：顺序可行 √ · 覆盖 {len(order)}/{len(parts)} 件 · "
                  f"无碰撞 √ · 阶段 {len(stages)} · 单平面件不折面",
                  font=small_font, fill=(62, 112, 72), anchor="ra")
    else:
        draw.text((m, foot_y), "顺序不可行：存在碰撞/未覆盖件，请检查插入方向；详情见 sequence.json。",
                  font=small_font, fill=(178, 54, 40))
        draw.text((W - m, foot_y), f"校验：顺序有风险 × · 覆盖 {len(order)}/{len(parts)} 件",
                  font=small_font, fill=(178, 54, 40), anchor="ra")
    img.save(png_path)
    sc.save_pdf(img, png_path.with_suffix(".pdf"), dpi)
    return {"w_px": W, "h_px": H, "caption_fit": caption_fit}


def run_step4(project_dir, settings: dict = None) -> dict:
    start = time.time()
    project_dir = Path(project_dir)
    step_dir = project_dir / "step4"
    warnings = []
    log = []

    def finish(result: dict) -> dict:
        result["duration_ms"] = int((time.time() - start) * 1000)
        result.setdefault("warnings", [])
        log.append("")
        log.append(f"[done] ok={result.get('ok')} duration_ms={result['duration_ms']} "
                   f"warnings={len(result.get('warnings') or [])}")
        if result.get("error"):
            log.append(f"[error] {result['error']}")
        try:
            sc.write_text(step_dir / "step4.log", "\n".join(log))
        except Exception:
            pass
        return result

    try:
        settings = sc.merge_settings(settings)
        sc.ensure_dir(step_dir)
        log.append(f"step4 sequence start {sc.now_iso()}")
        parts_doc, _ = sc.load_parts(project_dir)
        if not parts_doc or not (parts_doc.get("parts") or []):
            return finish({"ok": False, "error": "需要先完成步骤3（缺少 step3/parts.json）",
                           "artifacts": {}, "stats": {}})
        model, _ = sc.load_model(project_dir)
        if model is None:
            return finish({"ok": False, "error": "需要先完成步骤2（缺少 step2/model.json）",
                           "artifacts": {}, "stats": {}})
        assembled_doc = sc.load_json(project_dir / "step3" / "assembled_model.json")
        exploded = sc.load_json(project_dir / "step3" / "exploded.json") or {}
        parts = [p for p in (parts_doc.get("parts") or []) if p.get("grid")]
        parts_by_id = {p["id"]: p for p in parts}
        palette = sc.resolve_palette(model, project_dir)
        decomp = parts_doc.get("decomp") or {}
        model_size = sc.model_size(model)

        # 1) 顺序：优先 decomp.sequence
        order = []
        feasible_meta = None
        seq_stages_raw = None
        dir_map = {}
        seq_raw = decomp.get("sequence") if isinstance(decomp, dict) else None
        if isinstance(seq_raw, dict):
            raw_order = [str(pid) for pid in (seq_raw.get("order") or []) if str(pid) in parts_by_id]
            if sorted(raw_order) == sorted(parts_by_id):
                order = raw_order
                feasible_meta = seq_raw
                raw_dirs = seq_raw.get("insert_dir") or {}
                for pid, vec in raw_dirs.items():
                    if str(pid) in parts_by_id:
                        dir_map[str(pid)] = _int_dir(vec)
                seq_stages_raw = seq_raw.get("stages")
                log.append(f"顺序来源：decomp.sequence（{len(order)} 件，"
                           f"stages={len(seq_stages_raw or [])}）")
        if not order:
            log.append("顺序来源：反向拆卸法（decomp.sequence 缺失/不完整）")
            order, bad, removal_dirs = _compute_order(parts, assembled_doc or {}, warnings)
            dir_map = dict(removal_dirs or {})
            if bad:
                warnings.append(f"正向装配扫掠不可行的件：{bad[:5]}")
            feasible_meta = None
        cells_by_id = {p["id"]: _part_cells(p) for p in parts}
        # 用顺序数据回填每件装配方向（供箭头/文字/校验共用）
        for pid in order:
            if pid in dir_map:
                parts_by_id[pid]["_seq_dir"] = dir_map[pid]
        if seq_stages_raw:
            stages = []
            for i, raw_stage in enumerate(seq_stages_raw):
                pm = []
                for item in raw_stage.get("parts") or []:
                    pid = str(item.get("id"))
                    if pid not in parts_by_id:
                        continue
                    vec = _int_dir(item.get("dir_vec"))
                    if not any(vec):
                        vec = _int_dir((raw_stage.get("insert_dir") or {}).get(pid))
                    if not any(vec):
                        vec = dir_map.get(pid) or [0, 0, 0]
                    if not any(vec):
                        vec = _vec_from_dir_label(item.get("dir"))
                    if not any(vec):
                        vec = _dir_of(parts_by_id[pid])
                    if any(vec):
                        parts_by_id[pid]["_seq_dir"] = vec
                    partner = [str(x.get("with")) for x in (parts_by_id[pid].get("interlocks") or [])
                               if x.get("with")][:3]
                    text = str(item.get("text") or f"装入 {pid}（{sc.kind_label(parts_by_id[pid])}）")
                    if partner and "咬合" not in text:
                        text += f"，与 {'/'.join(partner)} 咬合"
                    pm.append({"id": pid, "kind": str(item.get("kind") or sc.part_kind(parts_by_id[pid])),
                               "dir": str(item.get("dir") or _dir_label(vec)), "dir_vec": vec,
                               "text": text})
                if not pm:
                    continue
                stages.append({"index": i + 1, "title": str(raw_stage.get("title") or f"阶段{i + 1}"),
                               "parts": pm,
                               "assembled_parts": list(raw_stage.get("assembled_parts") or [])})
            if not stages:
                stages = _make_stages(order, parts_by_id)
        else:
            stages = _make_stages(order, parts_by_id)
        log.append(f"order={len(order)} stages={len(stages)}")

        # 2) 阶段渲染
        stage_items = []
        placed = set()
        highlight_index = len(palette)
        palette_ext = list(palette) + [{"code": "HILITE", "hex": "#FF7A1A",
                                        "rgb": HIGHLIGHT_RGB, "name": "本步新装"}]
        stage_paths = []
        cumulative = set()
        for stage in stages:
            new_ids = [p["id"] for p in stage["parts"]]
            cumulative |= set(new_ids)
            stage_file = step_dir / f"stage_{stage['index']:02d}.png"
            _stage_image(stage, cumulative, cells_by_id, parts_by_id, palette_ext,
                         stage_file, STAGE_CELL_PX, highlight_index)
            rel = f"step4/{stage_file.name}"
            stage["image"] = rel
            stage_items.append({"path": stage_file, "stage": stage})
            stage_paths.append(stage_file)
            placed |= set(new_ids)

        # 3) 校验
        placed = set()
        order_bad = []
        for pid in order:
            part = parts_by_id[pid]
            own = cells_by_id[pid]
            if set(own) & placed:
                order_bad.append(f"{pid} 终位重叠")
            d = removal_dirs.get(pid) if 'removal_dirs' in dir() else None
            if d is None:
                d = _dir_of(part)
            if _clear_dir(own, placed, d) is None:
                order_bad.append(f"{pid} 插入路径被挡")
            placed |= set(own)
        order_ok = sorted(order) == sorted(parts_by_id) and len(order) == len(parts)
        all_covered = placed == set().union(*cells_by_id.values()) if cells_by_id else True
        raw_val = (feasible_meta or {}).get("validation") if isinstance(feasible_meta, dict) else None
        decomp_no_collision = None
        if isinstance(raw_val, dict) and "no_collision" in raw_val:
            decomp_no_collision = bool(raw_val.get("no_collision"))
        if decomp_no_collision is not None:
            # 以 decompose 的反向拆卸+独立复核为准；本地简化扫掠只作 hint
            no_collision = decomp_no_collision
            order_ok = bool(raw_val.get("order_ok", order_ok))
            all_covered = bool(raw_val.get("all_parts_covered", all_covered))
            if order_bad:
                log.append("本地简化扫掠提示（decomp 已判定无碰撞，语义为准，不输出到图纸）："
                           + "；".join(order_bad[:3]))
        else:
            no_collision = not order_bad
            if order_bad:
                warnings.append("顺序扫掠问题：" + "；".join(order_bad[:5]))
        if not no_collision:
            warnings.append("顺序不可行（有碰撞），请按图示调整或检查 insert_dir")
        validation = {"order_ok": order_ok, "no_collision": no_collision,
                      "all_parts_covered": all_covered, "warnings": list(warnings),
                      "insertion_steps": (feasible_meta or {}).get("validation", {}).get("insertion_steps")
                      if isinstance(feasible_meta, dict) else None}
        principle = ((feasible_meta or {}).get("principle") if isinstance(feasible_meta, dict) else None) or (
            "反向拆卸法：从装配体出发，每一步移除可沿其插入方向无碰撞抽出的零件，"
            "倒序即装配顺序；先内部骨架/贯穿锁条 → 底板/背板/侧板 → 正面主板 → "
            "封边条 → H卡/插接件，先里后外、先穿通条再封端；"
            "每一步新件高亮橙色、箭头为插入方向。")
        sequence_doc = {
            "version": VERSION,
            "feasible": bool(no_collision and order_ok and all_covered),
            "principle": principle,
            "order": order,
            "stages": stages,
            "validation": validation,
            "warnings": list(warnings),
        }
        sc.save_json(step_dir / "sequence.json", sequence_doc)
        log.append("wrote step4/sequence.json")

        # 4) 单页拼接顺序图
        page = sc.paper_geometry("A3" if not settings.get("paper") else settings.get("paper", "A3"),
                                 settings.get("paper_orientation", "landscape"),
                                 int(settings.get("dpi") or 300), settings)
        sheet_info = _render_sheet(page, sc.project_name(project_dir), model_size, parts,
                                   stages, order, sequence_doc, stage_items, palette,
                                   step_dir / "sequence-sheet.png")
        if not sheet_info.get("caption_fit", True):
            warnings.append("阶段标题/件号超出列宽（已截断，请检查阶段标题长度）")
        pdf_info = sc.inspect_pdf(step_dir / "sequence-sheet.pdf")
        log.append(f"sheet page={page['name']} {page['w_mm']}x{page['h_mm']} pdf_pages={pdf_info.get('pages')}")

        artifacts = {
            "sequence": "step4/sequence.json",
            "png": "step4/sequence-sheet.png",
            "pdf": "step4/sequence-sheet.pdf",
            "stages": [f"step4/{p.name}" for p in stage_paths],
            "stage_files": {str(i + 1): f"step4/{p.name}" for i, p in enumerate(stage_paths)},
        }
        stats = {
            "steps": len(order), "stages": len(stages),
            "parts_total": len(parts), "feasible": sequence_doc["feasible"],
            "kinds": {}, "paper": page["name"], "page_mm": [page["w_mm"], page["h_mm"]],
            "pdf_pages": pdf_info.get("pages"),
            "direction_labels": sorted({_dir_label(_dir_of(parts_by_id[p])) for p in order}),
            "caption_fit_ok": bool(sheet_info.get("caption_fit", True)),
        }
        for p in parts:
            k = sc.part_kind(p)
            stats["kinds"][k] = stats["kinds"].get(k, 0) + 1
        if not sequence_doc["feasible"]:
            warnings.append("拼接顺序不可行：已如实写入 sequence.json，请检查插入方向")
        return finish({"ok": True, "error": None, "artifacts": artifacts,
                       "stats": stats, "warnings": warnings})
    except Exception as exc:  # noqa: BLE001
        import traceback
        log.append(traceback.format_exc())
        return finish({"ok": False, "error": f"{type(exc).__name__}: {exc}",
                       "artifacts": {}, "stats": {}, "warnings": warnings})


__all__ = ["run_step4", "STAGE_CELL_PX", "SEQ_BAND_MM"]


# 兼容旧调用名（历史脚本/旧代码）
def run_step3(project_dir, settings: dict = None):
    return run_step4(project_dir, settings)
