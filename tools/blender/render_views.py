"""Blender 后台渲染脚本：拼豆整数体素模型 → 正交三视图 / 等轴图 / 爆炸图。

由 ``tools/connectors/blender.py`` 以如下方式调用（也可手动跑）::

    tools/blender/Blender.app/Contents/MacOS/Blender -b --factory-startup \
        --python-exit-code 1 --python tools/blender/render_views.py -- \
        --model step1/model.json --parts step2/parts.json \
        --out outdir --engine EEVEE --views front,right,top,iso,exploded

输入契约（CONTRACT.md §3.4/§3.5/§3.6，均为工作台流水线产物）::

    model.json: {"size":{"w":W,"h":H,"d":D},
                 "palette":[{"code":"E12","hex":"#D5C0C5"}...],
                 "voxels":[[x,y,z,p]...]}          # p = palette 下标（0 起）

    parts.json: {"parts":[{"id","plane":"XZ|YZ|XY|YROD","layer","cols","rows",
                           "grid":[[p|-1]...],"localPalette":[{"code","hex","symbol","count","p"}],
                           "origin":[x0,y0,z0]}...]}
               # grid 的数值 p 是 **model.json palette 的全局下标**（-1=空格/孔位），
               # localPalette 只是该件用到的颜色图例（symbol/count，p 字段回指全局下标）。
               # 兼容旧式「localPalette 下标」数据：仅当 p 超出 model palette 范围时回退，
               # 并在 render_report.json 的 parts_color_mapping 里记警告。

    v2（CONTRACT §3.5a，盒式壳体拆件）支持全部四种 plane（XZ/YZ/XY/YROD，含 v2 贯穿锁条
    用 XZ/YZ/XY 平面表达的窄条件）与 **三维 exploded offset**；坐标映射/爆炸位移逻辑在
    tools/blender/part_geometry.py（纯标准库，可被普通 Python 单测）：
        XZ  world=(ox+col, oy,     oz-row)      YZ  world=(ox,     oy+col, oz-row)
        XY  world=(ox+col, oy+row, oz)          YROD world=(ox,    oy+col, oz)
    爆炸 offset 的 x/y/z 三轴全部应用（只改显示位移，几何不变）。

    exploded.json（可选，与 parts.json 同目录）: {"parts":[{"id","offset":[dx,dy,dz]}]}

渲染约定：
- 世界坐标 = 契约坐标（X 右 / Y 前脸→后脑 / Z 上）；每格 1×1×1，格心 (x+0.5, y+0.5, z+0.5)；
- 正交相机、透明背景 PNG、Standard 色彩管理（不糊色）、材质 Emission 纯色（无渐变/无高光）；
- 正视图沿 +Y 看（相机在 -Y 侧）；右视图沿 -X 看；俯视图沿 -Z 看；等轴图在右前上方；
- 所有视图同一像素/格比例（--ppv），方便总图排版；
- 爆炸图：显示位移只加在渲染坐标上，几何数据不变；优先读 exploded.json 的 offset，
  缺失时按 parts.layer 沿 -Y 等距平移（gap=2 格）。

输出：``{out}/front.png, right.png, top.png, iso.png, exploded.png`` 及 ``{out}/render_report.json``。
stdout 协议（供 blender.py 解析）：``VIEW_OK <name> <path> <w>x<h> <ms>`` / ``RENDER_ERROR <msg>`` /
``RENDER_DONE <单行 JSON>``。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
import traceback

import bpy
from mathutils import Vector

# 纯几何逻辑（parts→world / 爆炸位移 / 颜色解析）抽到 part_geometry.py，可被普通 Python 单测。
# Blender 用 --python 执行本文件时不会自动把脚本目录加进 sys.path，这里显式加一次。
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)
from part_geometry import (  # noqa: E402
    SUPPORTED_PLANES,
    exploded_voxels,
    model_voxels,
    offset_axes,
    part_offsets,
    plane_coverage,
    resolve_part_colors,
)

VIEW_DIRECTIONS = {
    # 相机相对模型中心的方向（单位向量，指向相机）
    "front": (0.0, -1.0, 0.0),
    "right": (1.0, 0.0, 0.0),
    "top": (0.0, 0.0, 1.0),
    "iso": (1.0, -1.0, 0.9),
    # 爆炸图：更偏右视，让「沿 -Y 分离」在画面上呈水平展开（正/右/俯仍是标准正投影）
    "exploded": (1.5, -0.5, 0.8),
}

ENGINE_IDS = {
    "EEVEE": "BLENDER_EEVEE_NEXT",
    "BLENDER_EEVEE_NEXT": "BLENDER_EEVEE_NEXT",
    "EEVEE_NEXT": "BLENDER_EEVEE_NEXT",
    "WORKBENCH": "BLENDER_WORKBENCH",
    "BLENDER_WORKBENCH": "BLENDER_WORKBENCH",
    "CYCLES": "CYCLES",
}


# --------------------------------------------------------------------- 参数


def parse_args():
    argv = sys.argv
    argv = argv[argv.index("--") + 1:] if "--" in argv else []
    parser = argparse.ArgumentParser(description="bead-voxel blender renderer")
    parser.add_argument("--model", required=True)
    parser.add_argument("--parts", default="")
    parser.add_argument("--out", required=True)
    parser.add_argument("--engine", default="EEVEE")
    parser.add_argument("--views", default="front,right,top,iso,exploded")
    parser.add_argument("--ppv", type=float, default=36.0, help="每格像素数（所有视图一致）")
    parser.add_argument("--gap", type=float, default=2.0, help="无 exploded.json 时沿 -Y 的层间距（格）")
    args = parser.parse_args(argv)
    args.views = [v.strip() for v in args.views.split(",") if v.strip()]
    return args


# --------------------------------------------------------------------- 数据


def hex_to_linear(hex_value):
    text = str(hex_value or "").strip().lstrip("#")
    if len(text) == 3:
        text = "".join(c * 2 for c in text)
    if len(text) < 6:
        return (0.5, 0.5, 0.5, 1.0)
    try:
        srgb = [int(text[i:i + 2], 16) / 255.0 for i in (0, 2, 4)]
    except ValueError:
        return (0.5, 0.5, 0.5, 1.0)

    def to_linear(c):
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    return tuple(to_linear(c) for c in srgb) + (1.0,)


def load_json(path):
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


# --------------------------------------------------------------------- 场景


FACES = (
    # (邻居偏移, 4 个角顶点偏移) —— 顶点按外法线逆时针
    ((0, -1, 0), ((0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1))),   # -Y
    ((0, 1, 0), ((0, 1, 1), (1, 1, 1), (1, 1, 0), (0, 1, 0))),    # +Y
    ((-1, 0, 0), ((0, 1, 0), (0, 0, 0), (0, 0, 1), (0, 1, 1))),   # -X
    ((1, 0, 0), ((1, 0, 0), (1, 1, 0), (1, 1, 1), (1, 0, 1))),    # +X
    ((0, 0, -1), ((0, 0, 0), (0, 1, 0), (1, 1, 0), (1, 0, 0))),   # -Z
    ((0, 0, 1), ((0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1))),    # +Z
)


def material_for_color(hex_value, cache):
    if hex_value in cache:
        return cache[hex_value]
    linear = hex_to_linear(hex_value)
    mat = bpy.data.materials.new(f"bead_{hex_value.lstrip('#').lower()}")
    mat.use_nodes = True
    nodes = mat.node_tree.nodes
    links = mat.node_tree.links
    for node in list(nodes):
        nodes.remove(node)
    emission = nodes.new("ShaderNodeEmission")
    emission.inputs["Color"].default_value = linear
    emission.inputs["Strength"].default_value = 1.0
    output = nodes.new("ShaderNodeOutputMaterial")
    links.new(emission.outputs["Emission"], output.inputs["Surface"])
    mat.diffuse_color = linear   # Workbench MATERIAL 颜色
    mat.roughness = 1.0
    mat.specular_intensity = 0.0
    mat.use_backface_culling = False
    cache[hex_value] = mat
    return mat


def build_voxel_mesh(voxels, name="voxels"):
    """把体素列表建成一个网格：只出外表面，面按调色板色分材质（整数格、不缩放、平滑关闭）。"""
    occupied = {}
    for x, y, z, color in voxels:
        occupied[(int(round(x)), int(round(y)), int(round(z)))] = color
    vertices = []
    faces = []
    face_materials = []
    material_cache = {}
    material_slots = []
    slot_by_color = {}
    for (x, y, z), color in sorted(occupied.items(), key=lambda kv: (kv[0][2], kv[0][1], kv[0][0])):
        if color not in slot_by_color:
            slot_by_color[color] = len(material_slots)
            material_slots.append(color)
        slot = slot_by_color[color]
        for (nx, ny, nz), corners in FACES:
            if (x + nx, y + ny, z + nz) in occupied:
                continue  # 内部面剔除：不透明实体看不到
            base = len(vertices)
            for cx, cy, cz in corners:
                vertices.append((x + cx, y + cy, z + cz))
            faces.append((base, base + 1, base + 2, base + 3))
            face_materials.append(slot)
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(vertices, [], faces)
    mesh.update()
    for color in material_slots:
        mesh.materials.append(material_for_color(color, material_cache))
    for index, polygon in enumerate(mesh.polygons):
        polygon.use_smooth = False  # 硬边：不平滑
        polygon.material_index = face_materials[index]
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    return obj, len(faces)


def projected_bounds(camera, points):
    """把世界坐标点投到相机平面，返回 (minx,maxx,miny,maxy)（正交投影=相机局部 x/y）。"""
    bpy.context.view_layer.update()
    inverse = camera.matrix_world.inverted()
    xs = []
    ys = []
    for point in points:
        local = inverse @ Vector(point)
        xs.append(local.x)
        ys.append(local.y)
    return min(xs), max(xs), min(ys), max(ys)


def aim_camera(camera, center, direction, distance):
    target = Vector(center)
    cam_dir = Vector(direction).normalized()
    camera.location = target + cam_dir * distance
    look = (target - camera.location).normalized()
    camera.rotation_euler = look.to_track_quat("-Z", "Y").to_euler()
    camera.data.type = "ORTHO"
    camera.data.sensor_fit = "HORIZONTAL"


def setup_scene(engine_key):
    scene = bpy.context.scene
    engine_key = (engine_key or "EEVEE").upper()
    engine_id = ENGINE_IDS.get(engine_key)
    if not engine_id:
        raise ValueError(f"不支持的 engine: {engine_key}（可选 EEVEE/WORKBENCH/CYCLES）")
    scene.render.engine = engine_id
    scene.render.film_transparent = True
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    scene.render.image_settings.color_depth = "8"
    scene.view_settings.view_transform = "Standard"   # 不糊色：RGB 直出
    scene.view_settings.look = "None"
    scene.view_settings.exposure = 0.0
    scene.view_settings.gamma = 1.0
    scene.render.film_transparent = True
    if engine_id == "BLENDER_EEVEE_NEXT":
        try:
            scene.eevee.taa_render_samples = 16
        except Exception:  # noqa: BLE001 - 不同版本属性名可能不同
            pass
    elif engine_id == "CYCLES":
        scene.cycles.samples = 16
        scene.cycles.use_denoising = False
        try:
            scene.cycles.device = "CPU"
        except Exception:  # noqa: BLE001
            pass
    elif engine_id == "BLENDER_WORKBENCH":
        shading = scene.display.shading
        shading.light = "FLAT"
        shading.color_type = "MATERIAL"
        shading.show_shadows = False
        shading.show_cavity = False
        shading.show_specular_highlight = False
        scene.display.render_aa = "8"
    return engine_id


def voxel_corners(voxels):
    points = []
    for x, y, z, _ in voxels:
        for cx in (0.0, 1.0):
            for cy in (0.0, 1.0):
                for cz in (0.0, 1.0):
                    points.append((x + cx, y + cy, z + cz))
    return points


def render_view(scene, camera, voxels, out_path, ppv, pad=0.6):
    """设置正交相机 + 渲染一帧。返回 {path,w,h,ms}。"""
    points = voxel_corners(voxels)
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    zs = [p[2] for p in points]
    center = ((min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0, (min(zs) + max(zs)) / 2.0)
    diagonal = math.sqrt((max(xs) - min(xs)) ** 2 + (max(ys) - min(ys)) ** 2 + (max(zs) - min(zs)) ** 2)
    started = time.time()
    minx, maxx, miny, maxy = projected_bounds(camera, points)
    # 把投影中心移到画面中心
    width0 = maxx - minx
    height0 = maxy - miny
    right = camera.matrix_world.to_quaternion() @ Vector((1.0, 0.0, 0.0))
    up = camera.matrix_world.to_quaternion() @ Vector((0.0, 1.0, 0.0))
    camera.location = camera.location + right * ((minx + maxx) / 2.0) + up * ((miny + maxy) / 2.0)
    width = width0 + 2.0 * pad
    height = height0 + 2.0 * pad
    scene.render.resolution_x = max(48, int(round(width * ppv)))
    scene.render.resolution_y = max(48, int(round(height * ppv)))
    scene.render.resolution_percentage = 100
    camera.data.ortho_scale = width
    scene.render.filepath = out_path
    bpy.ops.render.render(write_still=True)
    elapsed = int((time.time() - started) * 1000)
    return {
        "path": out_path,
        "width": scene.render.resolution_x,
        "height": scene.render.resolution_y,
        "ms": elapsed,
    }


def main():
    args = parse_args()
    result = {
        "ok": False,
        "blender_version": bpy.app.version_string,
        "engine_requested": args.engine,
        "engine_used": None,
        "views": {},
        "warnings": [],
        "errors": [],
    }
    started = time.time()
    model = load_json(args.model)
    voxels = model_voxels(model)
    if not voxels:
        raise ValueError(f"model.json 无体素: {args.model}")
    parts_doc = load_json(args.parts) if args.parts and args.parts not in ("-", "none") else None
    exploded_doc = None
    if parts_doc:
        exploded_path = os.path.join(os.path.dirname(os.path.abspath(args.parts)), "exploded.json")
        if os.path.isfile(exploded_path):
            try:
                exploded_doc = load_json(exploded_path)
            except Exception as exc:  # noqa: BLE001
                result["warnings"].append(f"exploded.json 解析失败，使用层间距: {exc}")
    # parts.json 逐格解析颜色（grid 值 = model.palette 全局下标；对照 model.json 校验）
    resolved_parts = []
    if parts_doc:
        resolved_parts, color_diagnostics = resolve_part_colors(parts_doc, model)
        result["parts_color_mapping"] = color_diagnostics
        if color_diagnostics["out_of_range_cells"]:
            result["warnings"].append(
                "parts.grid 颜色下标越界（洋红兜底格）: " + str(color_diagnostics["out_of_range_cells"]))
        if color_diagnostics["fallback_parts_localpalette"]:
            result["warnings"].append(
                "parts.grid 按 model.palette 越界、已回退 localPalette 下标: "
                + str(color_diagnostics["fallback_parts_localpalette"]))
        result["parts_planes"] = plane_coverage(parts_doc)
        result["supported_planes"] = list(SUPPORTED_PLANES)
        # v2 换色件（YROD 销 / tie 锁条）允许与 model 对应格颜色不同，其它件不一致才告警
        changed_color_parts = {pid: info for pid, info in color_diagnostics["vs_model_color_mismatch"].items()
                               if info.get("plane") != "YROD" and str(info.get("kind") or "") != "tie"}
        if changed_color_parts:
            result["warnings"].append(f"非换色件颜色与 model.json 不一致（请核对 parts.json）: {changed_color_parts}")
        offsets = part_offsets(parts_doc, exploded_doc, args.gap)
        result["exploded_offsets"] = {pid: [round(v, 3) for v in vec] for pid, vec in offsets.items()}
        result["exploded_offset_axes"] = offset_axes(offsets)
        if not exploded_doc:
            result["warnings"].append(
                "未找到 step2/exploded.json，exploaded 视图使用按平面法向的回退位移（建议流水线提供 exploded.json）")

    # 干净场景
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    engine_used = setup_scene(args.engine)
    result["engine_used"] = engine_used

    obj, face_count = build_voxel_mesh(voxels, "bead_assembled")
    result["faces"] = face_count
    result["voxels"] = len(voxels)

    cam_data = bpy.data.cameras.new("bead_cam")
    camera = bpy.data.objects.new("bead_cam", cam_data)
    scene.collection.objects.link(camera)
    scene.camera = camera

    os.makedirs(args.out, exist_ok=True)

    def render_named(name, render_voxels):
        # 场景里只保留一个体素对象：切换爆炸时重建网格（数据量小，简单可靠）
        for existing in [o for o in scene.objects if o.name.startswith("bead_") and o.type == "MESH"]:
            bpy.data.objects.remove(existing, do_unlink=True)
        build_voxel_mesh(render_voxels, f"bead_{name}")
        direction = VIEW_DIRECTIONS[name]
        points = voxel_corners(render_voxels)
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        zs = [p[2] for p in points]
        center = ((min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0, (min(zs) + max(zs)) / 2.0)
        diagonal = math.sqrt((max(xs) - min(xs)) ** 2 + (max(ys) - min(ys)) ** 2 + (max(zs) - min(zs)) ** 2)
        aim_camera(camera, center, direction, max(diagonal * 2.0 + 8.0, 16.0))
        out_path = os.path.join(os.path.abspath(args.out), f"{name}.png")
        info = render_view(scene, camera, render_voxels, out_path, args.ppv)
        info["voxels"] = len(render_voxels)
        print(f"VIEW_OK {name} {out_path} {info['width']}x{info['height']} {info['ms']}ms", flush=True)
        return info

    for name in args.views:
        if name == "exploded":
            if not parts_doc:
                result["warnings"].append("请求 exploded 但未提供 parts.json，已跳过")
                continue
            exploded = exploded_voxels(parts_doc, exploded_doc, args.gap, resolved=resolved_parts)
            if not exploded:
                result["warnings"].append("parts.json 无可渲染零件，exploded 跳过")
                continue
            result["views"][name] = render_named(name, exploded)
        elif name in VIEW_DIRECTIONS:
            result["views"][name] = render_named(name, voxels)
        else:
            result["warnings"].append(f"未知视图 {name}，已跳过（可选 front/right/top/iso/exploded）")

    result["ok"] = bool(result["views"])
    result["duration_ms"] = int((time.time() - started) * 1000)
    with open(os.path.join(os.path.abspath(args.out), "render_report.json"), "w", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=1)
    print("RENDER_DONE " + json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001
        print("RENDER_ERROR " + f"{type(exc).__name__}: {exc}", flush=True)
        traceback.print_exc()
        sys.exit(1)
