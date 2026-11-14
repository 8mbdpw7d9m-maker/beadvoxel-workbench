"""步骤2 爆炸图数据（exploded.json）。

v2（CONTRACT §3.5a）：盒式拆件的每件沿自身法向/轴向外移，`offset` 是**三维向量**
（前后 ±Y、左右 ±X、上下 ±Z；tie 沿插入轴拉出更长距离），只改显示位移，几何仍是整数格。
v1（逐层切片）的 build_exploded 保留给旧数据/兼容，不再由 run_step2 调用。
"""

from __future__ import annotations

try:
    from . import sheet_common as sc
except ImportError:  # 目录/脚本导入
    import sheet_common as sc

# 各类件的爆炸基础倍率（面板法向 4 格、锁条沿轴拉出更长）
_KIND_MULTIPLIER = {
    "panel": 4.0, "plate": 4.0,
    "tie": 7.0,
    "clip": 3.0,
    "edge": 3.0,
    "key": 3.0,
    "pin": 6.0,
}


def _int3(value, default=(0, 0, 0)):
    try:
        out = [int(round(float(v))) for v in list(value)[:3]]
    except (TypeError, ValueError):
        return list(default)
    while len(out) < 3:
        out.append(0)
    return out


def dir_text(vec) -> str:
    vec = tuple(vec)
    if not any(vec):
        return "就位"
    if sum(1 for v in vec if v) == 1:
        return sc.AXIS_LABELS.get(vec, f"({vec[0]:+d},{vec[1]:+d},{vec[2]:+d})")
    return f"({vec[0]:+d},{vec[1]:+d},{vec[2]:+d})"


def _fallback_offset(part) -> list:
    """decompose 没给 explode 时：沿 insert_dir/法向按 kind 放大。"""
    kind = sc.part_kind(part)
    mult = _KIND_MULTIPLIER.get(kind, 4.0)
    vec = _int3(part.get("insert_dir") or [0, 0, 0])
    if not any(vec):
        normal = str(part.get("normal") or "Y").upper()
        vec = {"X": [1, 0, 0], "Y": [0, 1, 0], "Z": [0, 0, 1]}.get(normal, [0, 1, 0])
    return [int(round(vec[0] * mult)), int(round(vec[1] * mult)), int(round(vec[2] * mult))]


def build_exploded_v2(model: dict, parts: list, raw_assembly=None, explode=None,
                      settings: dict = None, warnings: list = None,
                      parts_doc_assembly=None) -> dict:
    """由 decompose 的 `explode`（part_id→[dx,dy,dz]）与装配顺序生成 exploded.json。"""
    settings = settings or {}
    warnings = warnings if warnings is not None else []
    size = sc.model_size(model)
    by_id = {p.get("id"): p for p in parts}

    try:
        gain = float(settings.get("explode_gain", 2.0))
    except (TypeError, ValueError):
        gain = 2.0
    gain = max(1.0, min(6.0, gain))
    offsets = {}
    explode = explode if isinstance(explode, dict) else {}
    for part in parts:
        pid = part.get("id")
        vec = explode.get(pid)
        if vec is None and isinstance(raw_assembly, list):
            for step in raw_assembly:
                if pid in (step.get("parts") or []) and step.get("dir"):
                    vec = [v * 4 for v in _int3(step.get("dir"))]
                    break
        if vec is None:
            vec = _fallback_offset(part)
        vec3 = _int3(vec)
        offsets[pid] = [int(round(v * gain)) for v in vec3]
    # 爆炸方向修正：一律朝「远离装配体中心」的方向外移，避免零件内缩/相互穿插。
    # 逐轴判断：若位移分量与「件中心 - 装配体中心」方向相反，则翻转该分量（只改显示位移）。
    try:
        all_pts = []
        part_centroids = {}
        for part in parts:
            pts = [xyz for _row, _col, _p, xyz in sc.grid_cells_world(part)]
            if not pts:
                continue
            cx = sum(p[0] for p in pts) / len(pts)
            cy = sum(p[1] for p in pts) / len(pts)
            cz = sum(p[2] for p in pts) / len(pts)
            part_centroids[part.get("id")] = (cx, cy, cz)
            all_pts.extend(pts)
        if all_pts:
            ox = (min(p[0] for p in all_pts) + max(p[0] for p in all_pts)) / 2.0
            oy = (min(p[1] for p in all_pts) + max(p[1] for p in all_pts)) / 2.0
            oz = (min(p[2] for p in all_pts) + max(p[2] for p in all_pts)) / 2.0
            center = (ox, oy, oz)
            flipped = 0
            for pid, off in offsets.items():
                cen = part_centroids.get(pid)
                if not cen:
                    continue
                out = [cen[0] - center[0], cen[1] - center[1], cen[2] - center[2]]
                new = list(off)
                for k in range(3):
                    if new[k] == 0:
                        continue
                    if abs(out[k]) <= 0.10:
                        # 件在某轴方向几乎居中（如贯穿锁条）：用装配方向/法向决定符号
                        part = by_id.get(pid) or {}
                        vec = _int3(part.get("insert_dir") or [0, 0, 0])
                        if vec[k] != 0 and vec[k] * new[k] < 0:
                            new[k] = -new[k]
                        continue
                    if out[k] * new[k] < 0:
                        new[k] = -new[k]
                if new != list(off):
                    flipped += 1
                offsets[pid] = new
            if flipped:
                warnings.append(f"爆炸方向已按「远离装配体中心」修正 {flipped} 个零件")
    except Exception as e:  # 修正失败不影响基本爆炸
        warnings.append(f"爆炸方向修正跳过：{type(e).__name__}: {e}")

    # 重新计算爆炸位移：一律沿自身法向/插入轴、朝远离装配体中心方向拉开足够距离，
    # 保证相反两侧的板片不会重叠、零件不交错（只影响显示坐标）。
    try:
        idx = {"X": 0, "Y": 1, "Z": 2}
        size_dims = (float(size.get("w") or 1), float(size.get("d") or 1), float(size.get("h") or 1))
        for part in parts:
            pid = part.get("id")
            cen = part_centroids.get(pid)
            if not cen:
                continue
            kind = sc.part_kind(part)
            plane = str(part.get("plane") or "XZ").upper()
            normal = str(part.get("normal") or {"XZ": "Y", "YZ": "X", "XY": "Z", "YROD": "Y"}.get(plane, "Y")).upper()
            axis = idx.get(normal, 1)
            ins = _int3(part.get("insert_dir") or [0, 0, 0])
            ins_axis = next((k for k in range(3) if ins[k]), None)
            if kind in ("tie", "pin") and ins_axis is not None:
                axis = ins_axis
            delta = cen[axis] - center[axis]
            if abs(delta) > 0.2:
                sign = 1 if delta > 0 else -1
            elif ins_axis == axis and ins[axis] != 0:
                sign = 1 if ins[axis] > 0 else -1
            elif ins_axis is not None and ins[ins_axis] != 0:
                sign = 1 if ins[ins_axis] > 0 else -1
            else:
                sign = 1
            span = size_dims[axis]
            if kind in ("tie", "pin"):
                mag = max(span * 0.55 + 8.0, abs(delta) * 2.0 + 6.0)
            elif kind in ("clip", "edge", "key"):
                mag = max(abs(delta) * 1.6 + 6.0, 7.0)
            else:
                mag = max(abs(delta) * 2.2 + 5.0, 6.0)
            vec = [0, 0, 0]
            vec[axis] = sign * int(round(mag))
            offsets[pid] = vec
        warnings.append("爆炸位移已按「远离装配体中心」重算（分件沿法向/轴向拉开，避免交错）")
    except Exception as e:  # 失败时保留 decompose 建议位移
        warnings.append(f"爆炸位移重算跳过：{type(e).__name__}: {e}")

    # 若 decompose 的爆炸位移过于单一，补一点按件聚类的微调（只影响显示）
    axes_used = set()
    for pid, off in offsets.items():
        for axis, val in zip("XYZ", off):
            if val:
                axes_used.add(axis)
    if len(axes_used) < 2:
        warnings.append("爆炸位移方向单一（decompose.explode 只含一个轴向），已按件类型补充外移")

    assembly = parts_doc_assembly or []
    if not assembly:
        assembly = []
        ordered = sorted(parts, key=lambda p: int(p.get("assembleOrder") or 0))
        for step_idx, part in enumerate(ordered, start=1):
            assembly.append({
                "step": step_idx,
                "text": f"装入 {part.get('id')} {part.get('name', '')}"
                        f"（{sc.kind_label(part)}，{dir_text(offsets.get(part.get('id'), [0, 0, 0]))} 方向）",
                "parts": [part.get("id")],
                "dir": list(part.get("insert_dir") or [0, 0, 0]),
            })
    else:
        for step in assembly:
            if not step.get("text"):
                step["text"] = (f"放入 {'/'.join(step.get('parts') or [])}（"
                                f"{dir_text(_int3(step.get('dir') or [0, 0, 0]))} 方向）")

    # 相机：按装配态中心 + 爆炸后包围盒尺度
    xs, ys, zs = [], [], []
    for part in parts:
        off = offsets.get(part.get("id"), [0, 0, 0])
        for _row, _col, _p, xyz in sc.grid_cells_world(part):
            xs.append(xyz[0] + off[0])
            ys.append(xyz[1] + off[1])
            zs.append(xyz[2] + off[2])
    if xs:
        target = [round((min(xs) + max(xs)) / 2.0, 2),
                  round((min(ys) + max(ys)) / 2.0, 2),
                  round((min(zs) + max(zs)) / 2.0, 2)]
        span = max(max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs), 1)
        distance = round(2.9 * span + 12.0, 1)
    else:
        target = [size["w"] / 2.0, size["d"] / 2.0, size["h"] / 2.0]
        distance = round(2.8 * max(size.values()) + 10.0, 1)

    exploded_parts = []
    for part in parts:
        pid = part.get("id")
        exploded_parts.append({
            "id": pid,
            "kind": sc.part_kind(part),
            "offset": offsets[pid],
            "order": int(part.get("assembleOrder") or 0),
        })
    exploded_parts.sort(key=lambda item: (item["order"], item["id"]))
    return {
        "version": 1,
        "units": "grid",
        "mode": "box_shell",
        "gap": 2.0,
        "method": "多方向爆炸：每件沿插入反方向/法向外移（三维 offset，仅显示位移，几何仍整数格）",
        "parts": exploded_parts,
        "camera": {"target": target, "distance": distance},
        "assembly": assembly,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# v1 兼容：逐层整体展开（旧数据 / 旧前端仍可读）
# ---------------------------------------------------------------------------


def _part_sort_key(part):
    layer = part.get("layer")
    layer = -1 if layer is None else int(layer)
    return (-layer, part.get("assembleOrder") or 0, part.get("id") or "")


def build_exploded(model: dict, parts: list, pins_meta: list = None,
                   settings: dict = None, warnings: list = None) -> dict:
    """v1 逐层爆炸（仅旧数据兼容；v2 使用 build_exploded_v2）。"""
    settings = settings or {}
    warnings = warnings if warnings is not None else []
    pin_cells_by_id = {}
    for item in pins_meta or []:
        pin_cells_by_id[item.get("id")] = [tuple(c) for c in (item.get("cells") or [])
                                           if isinstance(c, (list, tuple)) and len(c) >= 2]
    size = sc.model_size(model)
    w, h, d = size["w"], size["h"], size["d"]
    d = max(1, d)
    gap = 4.0
    y_center = (d - 1) / 2.0
    plates = [p for p in parts if p.get("plane") != "YROD"]
    pins = [p for p in parts if p.get("plane") == "YROD"]
    plates_sorted = sorted(plates, key=_part_sort_key)
    for pin in pins:
        pin["assembleOrder"] = 0
    for idx, part in enumerate(plates_sorted, start=1):
        part["assembleOrder"] = idx
    exploded_parts = []
    for pin in sorted(pins, key=lambda p: p.get("id") or ""):
        exploded_parts.append({"id": pin["id"], "kind": "pin",
                               "offset": [0.0, float(int(round(-(y_center + 2.0) * gap))), 0.0],
                               "order": 0})
    for part in plates_sorted:
        layer = int(part.get("layer") or 0)
        exploded_parts.append({
            "id": part["id"], "kind": "plate",
            "offset": [0.0, float(int(round((layer - y_center) * gap))), 0.0],
            "order": int(part.get("assembleOrder") or 0),
        })
    assembly = []
    if pins:
        assembly.append({"step": 1, "parts": [p["id"] for p in sorted(pins, key=lambda p: p["id"] or "")],
                         "text": f"先把 {len(pins)} 根贯穿销按孔位穿过后部板片",
                         "dir": [0, -1, 0]})
    else:
        warnings.append("模型没有全深度列，未生成贯穿销；板片按层叠装（无销定位）")
        assembly.append({"step": 1, "parts": [], "text": "无贯穿销：直接按层叠装板片", "dir": [0, 1, 0]})
    step = len(assembly) + 1
    for part in plates_sorted:
        layer = part.get("layer")
        assembly.append({"step": step, "parts": [part["id"]],
                         "text": f"套入 {part.get('id')} {part.get('name', '')}（第 {d - (layer or 0)}/{d} 片）",
                         "dir": [0, 1, 0]})
        step += 1
    target = [round(w / 2.0, 2), round(d / 2.0, 2), round(h / 2.0, 2)]
    return {
        "version": 1, "units": "grid", "gap": gap,
        "method": "板片沿 Y 展开、贯穿销沿 -Y 拔出；仅显示位移，几何整数格",
        "parts": exploded_parts,
        "camera": {"target": target, "distance": round(2.8 * max(w, h, d) + 10.0, 1)},
        "assembly": assembly,
        "warnings": warnings,
    }
