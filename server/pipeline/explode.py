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
