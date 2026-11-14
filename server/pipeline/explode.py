"""步骤2 爆炸图数据（exploded.json）。

爆炸图只改「显示位移」（单位=格，可为小数），几何仍是整数格；
前端滑杆把 offset 乘以 0–1 的系数即可做装配动画。

偏移规则（确定性，写进 docs/steps234-algorithm.md）：
- 板片沿 Y 展开：``offset_y = (layer - (D-1)/2) * gap``，即前脸层往 -Y、
  后层往 +Y，相邻层间距 = gap（默认 4 格，整数格）。
- 贯穿销沿 -Y 拔出到所有板片之前：``offset_y = -((D-1)/2 + 2) * gap``。
- 装配顺序：先穿销（order 0），再「从后往前」套板片（order 1..N）。
"""

from __future__ import annotations

import math

try:
    from . import sheet_common as sc
except ImportError:
    import sheet_common as sc


def _part_sort_key(part):
    layer = part.get("layer")
    layer = -1 if layer is None else int(layer)
    return (-layer, part.get("assembleOrder") or 0, part.get("id") or "")


def build_exploded(model: dict, parts: list, pins_meta: list = None,
                   settings: dict = None, warnings: list = None) -> dict:
    """根据 parts.json 的零件生成 exploded.json 内容。

    pins_meta: parts.json["pins"] 里的销元数据（含 cells 孔位）；缺省从零件反推。
    """
    settings = settings or {}
    warnings = warnings if warnings is not None else []
    pin_cells_by_id = {}
    for item in pins_meta or []:
        cells = [tuple(c) for c in (item.get("cells") or []) if isinstance(c, (list, tuple)) and len(c) >= 2]
        pin_cells_by_id[item.get("id")] = cells
    size = sc.model_size(model)
    w, h, d = size["w"], size["h"], size["d"]
    d = max(1, d)
    # 显示间距：每相邻板片 4 格（整数格，渲染端不做插值）
    gap = 4.0
    y_center = (d - 1) / 2.0

    plates = [p for p in parts if p.get("plane") != "YROD"]
    pins = [p for p in parts if p.get("plane") == "YROD"]

    # 板片装配序：后层（y 大）先装，前层（y=0）最后；同层按原有 assembleOrder
    plates_sorted = sorted(plates, key=_part_sort_key)
    pin_order = {}
    for idx, pin in enumerate(sorted(pins, key=lambda p: p.get("id") or "")):
        pin.setdefault("assembleOrder", 0)
        pin["assembleOrder"] = 0
    plate_orders = {}
    for idx, part in enumerate(plates_sorted):
        plate_orders[part["id"]] = idx + 1
    for part in parts:
        if part.get("plane") != "YROD":
            part["assembleOrder"] = plate_orders.get(part["id"], part.get("assembleOrder", 0))

    exploded_parts = []
    for pin in sorted(pins, key=lambda p: p.get("id") or ""):
        pin_offset = -(y_center + 2.0) * gap
        # 取整：显示用位移保持整数格（渲染端不再做插值缩放）
        pin_offset = float(int(round(pin_offset)))
        exploded_parts.append({
            "id": pin["id"],
            "kind": "pin",
            "offset": [0.0, pin_offset, 0.0],
            "order": 0,
        })
    for part in plates_sorted:
        layer = int(part.get("layer") or 0)
        # 前脸层（layer=0）朝观者（-Y）展开，后层朝后（+Y）；相邻层间距 = gap
        offset_y = (layer - y_center) * gap
        offset_y = float(int(round(offset_y)))
        exploded_parts.append({
            "id": part["id"],
            "kind": "plate",
            "offset": [0.0, offset_y, 0.0],
            "order": plate_orders[part["id"]],
        })

    # 装配步骤文本（由数据生成）
    assembly = []
    if pins:
        pin_cells = "、".join(
            "(%d,%d)" % tuple(cell) for pin in sorted(pins, key=lambda p: p.get("id") or "")
            for cell in (pin_cells_by_id.get(pin["id"]) or [])[:1]
        )
        assembly.append({
            "step": 1,
            "text": "先把 %d 根贯穿销按孔位穿过后部板片（孔位：%s）" % (len(pins), pin_cells),
            "parts": [pin["id"] for pin in sorted(pins, key=lambda p: p.get("id") or "")],
        })
    else:
        warnings.append("模型没有全深度列，未生成贯穿销；板片按层叠装（无销定位）")
        assembly.append({"step": 1, "text": "无贯穿销：直接按层叠装板片", "parts": []})
    step = len(assembly) + 1
    for part in plates_sorted:
        layer = part.get("layer")
        assembly.append({
            "step": step,
            "text": "套入 %s %s（y=%s，第 %d/%d 片）前先对准朝上边与销孔"
            % (part.get("id"), part.get("name", ""), layer,
               (d - int(layer)) if layer is not None else 0, d),
            "parts": [part["id"]],
        })
        step += 1
    assembly.append({
        "step": step,
        "text": "检查：↑ 朝上边一致、前脸朝观者、所有销孔穿满，轻压各层完成装配",
        "parts": [],
    })

    # 相机参数（前端 three.js 用；单位=格）
    target = [round(w / 2.0, 2), round(d / 2.0, 2), round(h / 2.0, 2)]
    distance = round(2.8 * max(w, h, d) + 10.0, 1)

    return {
        "version": 1,
        "units": "grid",
        "gap": gap,
        "method": "板片沿 Y 展开、贯穿销沿 -Y 拔出；仅显示位移，几何整数格",
        "parts": exploded_parts,
        "camera": {"target": target, "distance": distance},
        "assembly": assembly,
        "warnings": warnings,
    }
