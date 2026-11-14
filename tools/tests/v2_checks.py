"""v2（盒式壳体拆件，CONTRACT §3.5a）Blender 连接器支持自测。

两组检查：
- ``geometry_checks()``：纯几何（不需要 Blender）——plane 映射公式、v2 fixture 覆盖/颜色、
  三维爆炸位移全轴应用、缺 exploded.json 时的回退位移、未知 plane 报错；
- ``render_checks()``：调用 Blender 连接器渲染 v2 fixture 5 视图，断言无洋红兜底、
  产物命名严格、render_report 的 parts_color_mapping / parts_planes / exploded_offset_axes 正确。

返回统一结构 ``[{"name","ok","detail"}, ...]``，供 `tools/smoke_connectors.py` 或
`tools/tests/test_v2_part_geometry.py` 直接消费。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parents[1]
ROOT = TOOLS_DIR.parent
for _path in (TOOLS_DIR, TOOLS_DIR / "blender", TOOLS_DIR / "tests"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import part_geometry as pg          # noqa: E402
import make_v2_fixture              # noqa: E402
import png_utils                    # noqa: E402

FIXTURE_DIR = TOOLS_DIR / "evidence" / "sample_v2_box_shell"
VIEW_NAMES = ["front", "right", "top", "iso", "exploded"]


def write_fixtures():
    return make_v2_fixture.write_v2_fixtures(FIXTURE_DIR)


def _check(name, ok, detail):
    return {"name": name, "ok": bool(ok), "detail": detail}


# ----------------------------------------------------------------- 纯几何


def geometry_checks(fixtures=None) -> list:
    fixtures = fixtures or write_fixtures()
    model = fixtures["model"]
    parts_doc = fixtures["parts"]
    exploded_doc = fixtures["exploded"]
    out_dir = Path(fixtures["out_dir"])
    checks = []

    # 1) plane 映射公式（严格按 CONTRACT §3.5a「坐标映射（全局唯一）」）
    samples = [
        ("XZ", {"plane": "XZ", "origin": [2, 3, 4]}, 2, 3, (5, 3, 2)),
        ("YZ", {"plane": "YZ", "origin": [2, 3, 4]}, 2, 3, (2, 6, 2)),
        ("XY", {"plane": "XY", "origin": [2, 3, 4]}, 2, 3, (5, 5, 4)),
        ("YROD", {"plane": "YROD", "origin": [2, 3, 4]}, 0, 3, (2, 6, 4)),
    ]
    mapping_errors = []
    for plane, part, row, col, want in samples:
        got = pg.cell_world(part, row, col)
        if got != want:
            mapping_errors.append(f"{plane}: row={row} col={col} -> {got} != {want}")
    checks.append(_check(
        "v2.plane_mapping",
        not mapping_errors,
        "XZ(ox+col,oy,oz-row) YZ(ox,oy+col,oz-row) XY(ox+col,oy+row,oz) YROD(ox,oy+col,oz) 逐条断言"
        + ("" if not mapping_errors else f"；错误: {mapping_errors}"),
    ))

    # 2) v2 fixture 覆盖：parts 世界格 = model 体素（不重不漏、颜色一致）
    partition = pg.verify_partition(parts_doc, model)
    checks.append(_check(
        "v2.fixture_partition",
        partition["ok"] and partition["model_voxels"] == 292 and partition["part_cells"] == 292,
        f"model={partition['model_voxels']} part_cells={partition['part_cells']} "
        f"dups={partition['duplicates']} missing={partition['missing']} extra={partition['extra']} "
        f"color_mismatch={partition['color_mismatch']}",
    ))

    # 3) 颜色解析（grid=model.palette 全局下标）+ 无洋红兜底/无回退
    resolved, diagnostics = pg.resolve_part_colors(parts_doc, model)
    color_ok = (
        diagnostics["cells_total"] == 292
        and not diagnostics["out_of_range_cells"]
        and not diagnostics["fallback_parts_localpalette"]
        and not diagnostics["unsupported_planes"]
        and not diagnostics["vs_model_color_mismatch"]
    )
    checks.append(_check(
        "v2.color_mapping",
        color_ok,
        f"cells_total={diagnostics['cells_total']} planes={pg.plane_coverage(parts_doc)} "
        f"out_of_range={diagnostics['out_of_range_cells']} "
        f"fallback={diagnostics['fallback_parts_localpalette']} "
        f"mismatch={list(diagnostics['vs_model_color_mismatch'])}",
    ))

    # 4) 三维爆炸位移：x/y/z 全轴应用 + 每格恰好平移 offset + 三轴两侧都向外扩
    offsets = pg.part_offsets(parts_doc, exploded_doc, gap=3.0)
    axes = pg.offset_axes(offsets)
    assembled_cells = [cell for _part, cells in resolved for cell in cells]
    exploded_cells = pg.exploded_voxels(parts_doc, exploded_doc, gap=3.0, resolved=resolved)
    shift_errors = []
    cursor = 0
    for part, cells in resolved:
        offset = offsets.get(part["id"], [0.0, 0.0, 0.0])
        for cell in cells:
            got = exploded_cells[cursor]
            want = (cell[0] + offset[0], cell[1] + offset[1], cell[2] + offset[2], cell[3])
            if abs(got[0] - want[0]) > 1e-9 or abs(got[1] - want[1]) > 1e-9 or abs(got[2] - want[2]) > 1e-9:
                shift_errors.append((part["id"], cell, got, want))
                break
            cursor += 1
        if shift_errors:
            break

    def _extent(voxels, axis):
        values = [item[axis] for item in voxels]
        return min(values), max(values)

    grow_ok = True
    grow_detail = []
    for axis, name in enumerate(("x", "y", "z")):
        asm = _extent(assembled_cells, axis)
        exp = _extent(exploded_cells, axis)
        grew = exp[0] < asm[0] and exp[1] > asm[1]
        grow_ok = grow_ok and grew
        grow_detail.append(f"{name}: {asm}->{exp}{'' if grew else '(未双向扩)'}")
    axis_names = ("x", "y", "z")
    expected_axes = sorted({axis_names[i] for vec in offsets.values()
                            for i in range(3) if abs(vec[i]) > 1e-9})
    checks.append(_check(
        "v2.exploded_offsets_3d",
        axes == ["x", "y", "z"] and expected_axes == ["x", "y", "z"]
        and not shift_errors and grow_ok and len(exploded_cells) == 292,
        f"axes={axes} offsets_parts={len(offsets)} cells={len(exploded_cells)} "
        f"extent={' '.join(grow_detail)}"
        + ("" if not shift_errors else f"；平移错误: {shift_errors[:1]}"),
    ))

    # 5) 缺 exploded.json 时的回退位移：仍三维、沿各平面法向、对面反号、tie 拉更远
    fallback = pg.part_offsets(parts_doc, None, gap=3.0)
    fallback_axes = pg.offset_axes(fallback)
    plan = {
        "P01": ("y", -1), "P02": ("y", 1),
        "P03": ("x", -1), "P04": ("x", 1),
        "P05": ("z", 1), "P06": ("z", -1),
        "T1": ("y", -1),
    }
    axis_index = {"x": 0, "y": 1, "z": 2}
    fallback_errors = []
    for pid, (axis, sign) in plan.items():
        vector = fallback.get(pid)
        if vector is None:
            fallback_errors.append(f"{pid} 缺位移")
            continue
        component = vector[axis_index[axis]]
        if component * sign <= 0:
            fallback_errors.append(f"{pid} {axis} 方向错误: {vector}")
        if sum(1 for value in vector if abs(value) > 1e-9) != 1:
            fallback_errors.append(f"{pid} 回退位移不是单轴: {vector}")
    tie_mag = abs(fallback.get("T1", [0, 0, 0])[1])
    panel_mags = [abs(vector[axis_index[axis]]) for pid, (axis, _s) in plan.items() if pid != "T1"
                  for vector in [fallback[pid]]]
    checks.append(_check(
        "v2.fallback_offsets",
        fallback_axes == ["x", "y", "z"] and not fallback_errors and tie_mag > max(panel_mags),
        f"axes={fallback_axes} tie_y={tie_mag} panel_max={max(panel_mags)} "
        + ("" if not fallback_errors else f"；错误: {fallback_errors}"),
    ))

    # 6) 未知 plane 显式报错（不静默画错）
    unknown_errors = []
    for part in ({"plane": "XROD", "origin": [0, 0, 0]},):
        try:
            pg.cell_world(part, 0, 0)
            unknown_errors.append("cell_world 未报错")
        except ValueError:
            pass
    try:
        pg.resolve_part_colors({"parts": [{"id": "X", "plane": "ZROD", "origin": [0, 0, 0],
                                           "grid": [[0]]}]}, model)
        unknown_errors.append("resolve_part_colors 未报错")
    except ValueError:
        pass
    checks.append(_check(
        "v2.unknown_plane_error",
        not unknown_errors,
        "未知 plane（XROD/ZROD）显式 ValueError，不静默渲染错位；支持: "
        + ",".join(pg.SUPPORTED_PLANES),
    ))

    # fixture 落盘信息（供 smoke matrix / docs 引用）
    out_dir.mkdir(parents=True, exist_ok=True)
    return checks


# ----------------------------------------------------------------- 渲染


def render_checks(fixtures=None, out_dir=None, engine="EEVEE") -> tuple:
    """渲染 v2 fixture 并断言产物。返回 (checks, meta)。"""
    fixtures = fixtures or write_fixtures()
    model_path = Path(fixtures["out_dir"]) / "model.json"
    parts_path = Path(fixtures["out_dir"]) / "parts.json"
    render_dir = Path(out_dir) if out_dir else Path(fixtures["out_dir"]) / "render"
    render_dir.mkdir(parents=True, exist_ok=True)
    meta = {"render_dir": str(render_dir), "engine": engine}

    from connectors import blender  # 延迟导入：纯几何检查不依赖连接器

    probe = blender.probe()
    if not probe.get("found"):
        return [_check("v2.render_views", False, f"Blender 未安装/不可用: {probe.get('error')}")], meta

    result = blender.render_views(model_path, parts_path, render_dir, views=list(VIEW_NAMES), engine=engine)
    meta.update({
        "ok": result.get("ok"),
        "duration_ms": result.get("duration_ms"),
        "engine_used": result.get("engine_used"),
        "outputs": result.get("outputs"),
        "warnings": result.get("warnings"),
    })
    outputs = result.get("outputs") or {}
    naming_ok = result.get("ok") and set(outputs) == set(VIEW_NAMES)
    png_sizes = {}
    for name in VIEW_NAMES:
        path = outputs.get(name)
        size = blender.png_size(path) if path and Path(path).is_file() else None
        png_sizes[name] = size
        if size is None:
            naming_ok = False
    meta["png_sizes"] = png_sizes
    checks = [_check(
        "v2.render_views",
        naming_ok,
        f"ok={result.get('ok')} engine={result.get('engine_used')} duration_ms={result.get('duration_ms')} "
        f"views={sorted(outputs)} png={png_sizes} warnings={result.get('warnings')}",
    )]

    # 无洋红兜底：每个 PNG 的 #FF00FF（容差）像素必须为 0，且视图非空
    stats = {}
    magenta_ok = True
    for name in VIEW_NAMES:
        path = outputs.get(name)
        if not path or not Path(path).is_file():
            magenta_ok = False
            continue
        info = png_utils.color_stats(path)
        stats[name] = info
        if info["magenta"] != 0 or info["opaque"] == 0:
            magenta_ok = False
    meta["png_stats"] = stats
    checks.append(_check(
        "v2.render_no_magenta",
        magenta_ok,
        "洋红兜底像素=0 且视图非空: "
        + ", ".join(f"{name}(opaque={info['opaque']},magenta={info['magenta']})"
                    for name, info in stats.items()),
    ))

    # render_report：颜色映射 / plane 覆盖 / 三维 offset 轴
    report_path = render_dir / "render_report.json"
    report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.is_file() else {}
    mapping = report.get("parts_color_mapping") or {}
    planes = report.get("parts_planes") or {}
    offset_axes = report.get("exploded_offset_axes") or []
    report_ok = (
        report.get("ok")
        and mapping.get("cells_total") == 292
        and not mapping.get("out_of_range_cells")
        and not mapping.get("fallback_parts_localpalette")
        and not mapping.get("vs_model_color_mismatch")
        and planes == {"XZ": 2, "YZ": 2, "XY": 2, "YROD": 1}
        and offset_axes == ["x", "y", "z"]
        and (report.get("views") or {}).get("exploded", {}).get("voxels") == 292
    )
    meta["report"] = {
        "ok": report.get("ok"), "parts_color_mapping": mapping, "parts_planes": planes,
        "exploded_offset_axes": offset_axes,
    }
    checks.append(_check(
        "v2.render_report",
        report_ok,
        f"cells_total={mapping.get('cells_total')} planes={planes} offset_axes={offset_axes} "
        f"out_of_range={mapping.get('out_of_range_cells')} mismatch={list((mapping.get('vs_model_color_mismatch') or {}).keys())}",
    ))
    return checks, meta


if __name__ == "__main__":
    fixtures = write_fixtures()
    print(json.dumps(fixtures["info"], ensure_ascii=False, indent=2))
    for item in geometry_checks(fixtures):
        print(("PASS" if item["ok"] else "FAIL"), item["name"], "-", item["detail"])
