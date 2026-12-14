#!/usr/bin/env python3
"""步骤2：角色原图/六视图（单图浮雕 / 三视图交集 / 多视图） → 整数体素 3D 模型。

接口（CONTRACT.md §4）::

    run_step2(project_dir: Path, settings: dict) -> dict
        {"ok": True, "artifacts": {...}, "stats": {...}, "warnings": [...]}
        / {"ok": False, "error": "人类可读原因"}

纯函数（便于单测）::

    build_model(source_path, palette, settings) -> {"model": {...}, "warnings": [...], "info": {...}}
        # 单图浮雕（views_mode=single / 只有正面图时）
    build_model_three_view(front, right, top, palette, settings) -> 同上
        # 三视图交集（right/top 可为 None，只传一张侧/俯视图也能跑）

产物（``<project_dir>/step2/``）：
  * ``model.json``  —— 契约 §3.4（整数体素、前视格稿、统计），确定性字节级输出；
  * ``front.png``   —— 格稿预览（每格色块 + 网格线）；
  * ``model.vox``   —— MagicaVoxel v150（SIZE/XYZI/RGBA，索引从 1 开始）；
  * ``stats.json``  —— model.stats + 尺寸/轴；
  * ``step2.log``   —— 处理日志（含异常 traceback）。

两条建模路径（CONTRACT §3.2a）：
  1. **单图浮雕**：去背景 → 剪裁 → 面积加权缩到整数格 → ΔE00 调色板量化 →
     浮雕/平板深度轮廓 → 体素（隐藏层用 5×5 邻域主色）。与步骤1 旧行为逐字节一致。
  2. **三视图交集**：正面定 W×H；右视按同一 H 缩放得 D_right；俯视按同一 W 缩放得
     D_top；D=clamp(round(均值),1,24)；occupied(x,y,z)=F(x,z)∧R(y,z)∧T(x,y)；
     颜色把正面色投影到整列。交集为空/占用率<30%/空层 → 回退单图并 warning。

全部整数格、确定性、不联网、不改项目目录之外的任何文件。
"""
from __future__ import annotations

import json
import math
import os
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

import numpy as np

try:  # 以 ``pipeline.model_build`` 方式被 import（main.py 把 server/ 加进 sys.path）
    from . import imageio, palette as palette_mod, quantize, vox
except ImportError:  # 直接执行本文件 / flat sys.path 时兜底
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import imageio  # type: ignore[no-redef]
    import palette as palette_mod  # type: ignore[no-redef]
    import quantize  # type: ignore[no-redef]
    import vox  # type: ignore[no-redef]

# 与 server/paths.py 的 DEFAULT_SETTINGS 保持一致；这里只取步骤1相关项
DEFAULT_SETTINGS = {
    "max_grid": 29,
    "depth": 4,
    "relief": 0.6,
    "mode": "relief",
    "max_colors": 24,
    "merge_delta": 12.0,
    "bg_mode": "auto",
    "bg_tolerance": 28,
    "bead_mm": 5.0,
    "board_cols": 29,
    "board_rows": 29,
    "trim": True,
    "views_mode": "auto",
    "right_flip": False,
    "top_flip": False,
}

# 多视图视觉外壳（CONTRACT §3.2b）：视图角色 → 投影约定
MULTI_VIEW_MIN_KEEP_RATIO = 0.30   # 体素占用率（占包围盒体积）低于该值 → 回退单图
MULTI_VIEW_SCALE_WARN = 0.15       # 视图画布与目标格网比例偏差 >15% → warning
MULTI_VIEW_DEPTH_MAX = 48          # 多视图深度上限（防异常比例）

AXIS = {"x": "right", "y": "front→back", "z": "up"}

THREE_VIEW_ROLES = ("front", "right", "top")
MULTI_VIEW_ROLES = ("front", "back", "left", "right", "top", "bottom")
VIEW_ROLES = MULTI_VIEW_ROLES

# 浮雕：内部/背面取该列 5×5 邻域主色
_DOMINANT_RADIUS = 2

# 模型版本（契约 §3.4）
MODEL_VERSION = 1

# ── 三视图模式常量（CONTRACT §3.2a）──
THREE_VIEW_D_MAX = 24                 # 三视图模式深度上限（不受 settings.depth 限制）
THREE_VIEW_OCCUPANCY_THRESHOLD = 0.5  # 三视图格占用阈值（多数占优，减少交集膨胀）
THREE_VIEW_MIN_KEEP_RATIO = 0.30      # 交集占用列 / 正面占用列 低于该值 → 回退单图
THREE_VIEW_SCALE_WARN = 0.15          # 三视图与正面尺度偏差 >15% → warning


class Step1Error(Exception):
    """步骤1 可预期的业务错误（会被转成 ok:false 返回）。"""


# ═══════════════════════════════════════════════════════ 设置规范化 ══
def _clamp(value, lo, hi, cast):
    try:
        v = cast(value)
    except (TypeError, ValueError):
        return lo
    return max(lo, min(hi, v))


def normalize_settings(settings: dict | None) -> dict:
    """合并默认值并做范围裁剪（与 server/paths.py 的校验规则一致）。"""
    out = dict(DEFAULT_SETTINGS)
    if isinstance(settings, dict):
        if "max_grid" in settings:
            out["max_grid"] = _clamp(settings["max_grid"], 12, 48, int)
        if "depth" in settings:
            out["depth"] = _clamp(settings["depth"], 2, 8, int)
        if "relief" in settings:
            out["relief"] = _clamp(settings["relief"], 0.0, 1.0, float)
        if "max_colors" in settings:
            out["max_colors"] = _clamp(settings["max_colors"], 6, 48, int)
        if "merge_delta" in settings:
            out["merge_delta"] = _clamp(settings["merge_delta"], 0.0, 30.0, float)
        if "bg_tolerance" in settings:
            out["bg_tolerance"] = _clamp(settings["bg_tolerance"], 0, 100, int)
        if "bead_mm" in settings:
            out["bead_mm"] = _clamp(settings["bead_mm"], 1.0, 20.0, float)
        if "board_cols" in settings:
            out["board_cols"] = _clamp(settings["board_cols"], 8, 64, int)
        if "board_rows" in settings:
            out["board_rows"] = _clamp(settings["board_rows"], 8, 64, int)
        if "trim" in settings:
            out["trim"] = bool(settings["trim"])
        if settings.get("mode") in ("relief", "flat"):
            out["mode"] = settings["mode"]
        if settings.get("bg_mode") in ("auto", "white", "alpha", "none"):
            out["bg_mode"] = settings["bg_mode"]
        if settings.get("views_mode") in ("auto", "three_view", "single", "multi_view"):
            out["views_mode"] = settings["views_mode"]
        if "right_flip" in settings:
            out["right_flip"] = bool(settings["right_flip"])
        if "top_flip" in settings:
            out["top_flip"] = bool(settings["top_flip"])
    return out


# ═══════════════════════════════════════════════════════ 深度轮廓 ══
def distance_to_background(occupied: np.ndarray) -> np.ndarray:
    """前景格的 2D 距离变换（到最近空格/画幅外的欧氏距离；边界格 = 1）。

    网格很小（≤48×48），直接对空格做广播求最近距离，精确且实现简单。
    """
    occupied = np.asarray(occupied, dtype=bool)
    h, w = occupied.shape
    padded = np.zeros((h + 2, w + 2), dtype=bool)
    padded[1:h + 1, 1:w + 1] = occupied
    empty_ys, empty_xs = np.nonzero(~padded)
    dist = np.zeros((h, w), dtype=np.float64)
    ys, xs = np.nonzero(occupied)
    if ys.size == 0:
        return dist
    py = (ys + 1).astype(np.float64)
    px = (xs + 1).astype(np.float64)
    dmin = np.full(ys.size, np.inf, dtype=np.float64)
    for ey, ex in zip(empty_ys.tolist(), empty_xs.tolist()):
        d = np.hypot(py - ey, px - ex)
        np.minimum(dmin, d, out=dmin)
    dist[ys, xs] = dmin
    return dist


def depth_profile(occupied: np.ndarray, depth: int, relief: float, mode: str) -> np.ndarray:
    """生成每列（前视格）的整数深度 1..depth。

    * ``flat``   ：所有占用列 = depth（等厚平板）；
    * ``relief`` ：``d = depth - round((depth-1)·(1-shape)·relief)``，
      ``shape = (dist-1)/(max_dist-1)`` 归一到 0..1：
      轮廓边缘 shape=0 → 较薄（relief=1 时 1 层），内部 shape=1 → 满深 depth。
    """
    occupied = np.asarray(occupied, dtype=bool)
    depth = max(1, int(depth))
    relief = max(0.0, min(1.0, float(relief)))
    profile = np.zeros(occupied.shape, dtype=np.int16)
    if not occupied.any():
        return profile
    if mode == "flat" or relief <= 0.0:
        profile[occupied] = depth
        return profile
    dist = distance_to_background(occupied)
    dmax = float(dist[occupied].max())
    if dmax <= 1.0:
        # 内容没有“内部格”（例如单格宽线条/极小图案）：浮雕退化为等厚平板，
        # 保证 size.d 的每一层都至少有一个体素、不产生空层。
        profile[occupied] = depth
        return profile
    shape = np.zeros_like(dist)
    shape[occupied] = np.clip((dist[occupied] - 1.0) / (dmax - 1.0), 0.0, 1.0)
    inner = np.rint((depth - 1) * (1.0 - shape) * relief).astype(np.int64)
    profile[occupied] = np.clip(depth - inner[occupied], 1, depth).astype(np.int16)
    return profile


def dominant_color_map(index: np.ndarray, palette_lab: np.ndarray,
                       radius: int = _DOMINANT_RADIUS) -> np.ndarray:
    """隐藏层颜色：每个占用格取 5×5 邻域内出现最多的颜色（列主色）。

    并列时取与格自身颜色 ΔE00 最近者（再并列取色号下标小者），确定性。
    """
    index = np.asarray(index)
    h, w = index.shape
    out = np.full((h, w), -1, dtype=np.int16)
    ys, xs = np.nonzero(index >= 0)
    if ys.size == 0:
        return out
    n_palette = int(palette_lab.shape[0])
    for y, x in zip(ys.tolist(), xs.tolist()):
        y0, y1 = max(0, y - radius), min(h, y + radius + 1)
        x0, x1 = max(0, x - radius), min(w, x + radius + 1)
        vals = index[y0:y1, x0:x1]
        vals = vals[vals >= 0]
        if vals.size == 0:
            out[y, x] = index[y, x]
            continue
        counts = np.bincount(vals, minlength=n_palette)
        best = int(counts.max())
        cands = np.flatnonzero(counts == best)
        if cands.size == 1:
            out[y, x] = int(cands[0])
        else:
            center_lab = palette_lab[int(index[y, x])]
            de = np.array([float(palette_mod.delta_e00(center_lab, palette_lab[c])) for c in cands])
            out[y, x] = int(cands[int(np.argmin(de))])
    return out


# ═══════════════════════════════════════════════ 项目来源文件解析 ══
def _read_project_meta(project_dir: Path) -> dict:
    path = Path(project_dir) / "meta.json"
    try:
        with open(path, "r", encoding="utf-8") as f:
            meta = json.load(f)
        return meta if isinstance(meta, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def resolve_sources(project_dir: Path) -> dict:
    """解析项目里的视图来源文件（CONTRACT §3.1 meta.sources）。

    返回::

        {"front": Path|None, "right": Path|None, "top": Path|None,
         "files": {"front": "source_front.png", ...},   # 已存在的角色 → 文件名
         "meta": {...}, "warnings": [...]}

    兼容旧项目（只有 ``source.*`` 且没有 meta.sources）：``source.*`` 作为 front。
    也兼容只有 ``source_front.*`` 而没有 meta.json 的情况（按文件名推断）。
    """
    project_dir = Path(project_dir)
    meta = _read_project_meta(project_dir)
    sources = meta.get("sources") if isinstance(meta.get("sources"), dict) else {}
    legacy = meta.get("source") if isinstance(meta.get("source"), dict) else {}
    warnings: list[str] = []
    found: dict[str, Path] = {}
    files: dict[str, str] = {}

    def _accept(role: str, path: Path | None) -> None:
        if path is not None and path.is_file():
            found[role] = path
            files[role] = path.name

    for role in VIEW_ROLES:
        entry = sources.get(role)
        if isinstance(entry, dict) and entry.get("file"):
            cand = project_dir / str(entry["file"])
            if cand.is_file():
                _accept(role, cand)
            else:
                warnings.append(f"meta.sources.{role} 指向的文件不存在：{entry['file']}（已尝试回退）")
        if role in found:
            continue
        for ext in imageio.IMAGE_EXTS:
            cand = project_dir / f"source_{role}{ext}"
            if cand.is_file():
                _accept(role, cand)
                break
        if role in found:
            continue
        for cand in sorted(project_dir.glob("source_*.*")):
            if (cand.is_file() and cand.stem.lower() == f"source_{role}"
                    and cand.suffix.lower() in imageio.IMAGE_EXTS):
                _accept(role, cand)
                break
        if role == "front" and "front" not in found:
            if legacy.get("file"):
                _accept("front", project_dir / str(legacy["file"]))
            if "front" not in found:
                _accept("front", imageio.find_source_file(project_dir))
    # 步骤1 AI 产出的六视图优先（step1/ai/views/<role>.png）；缺失角色回退用户手传图
    ai_views_dir = project_dir / "step1" / "ai" / "views"
    ai_found: dict[str, Path] = {}
    if ai_views_dir.is_dir():
        for role in MULTI_VIEW_ROLES:
            cand = ai_views_dir / f"{role}.png"
            if cand.is_file() and cand.stat().st_size > 200:
                ai_found[role] = cand
    if ai_found:
        for role, path in ai_found.items():
            found[role] = path
            try:
                files[role] = str(path.relative_to(project_dir))
            except ValueError:
                files[role] = path.name
        warnings.append("建模图源：使用步骤1 AI 生成的六视图（step1/ai/views）")
        meta = dict(meta or {})
        meta["ai_views"] = {r: str(p.relative_to(project_dir)) if project_dir in p.parents else p.name
                            for r, p in ai_found.items()}
    out = {role: found.get(role) for role in MULTI_VIEW_ROLES}
    out.update({"files": files, "meta": meta, "warnings": warnings})
    return out


# ═══════════════════════════════════════════════════ 单图浮雕（旧行为） ══
def _build_single_parts(source_path: Path, palette: dict, cfg: dict) -> dict:
    """单图浮雕：原图 → 体素（调色板仍为“前视格”压缩下标，由 _finalize 重排）。

    返回 ``{"voxels", "front", "used_palette", "size", "warnings", "info"}``。
    """
    source_path = Path(source_path)
    warnings: list[str] = []

    # 1) 读图 + 去背景 + 剪裁
    image = imageio.load_image(source_path)
    warnings.extend(image.get("warnings") or [])
    prep = imageio.prepare_foreground(
        image,
        bg_mode=cfg["bg_mode"],
        bg_tolerance=cfg["bg_tolerance"],
        trim=bool(cfg["trim"]),
    )
    warnings.extend(prep["warnings"])

    # 2) 整数格尺寸（最长边 = max_grid，等比）
    content_w = int(prep["rgb"].shape[1])
    content_h = int(prep["rgb"].shape[0])
    grid_w, grid_h = imageio.plan_grid_size(content_w, content_h, cfg["max_grid"])

    # 3) 面积加权降采样 → 每格代表色
    grid = imageio.downsample_to_grid(
        prep["rgb"], prep["alpha"], prep["fg"], grid_w, grid_h,
        occupancy_threshold=imageio.OCCUPANCY_THRESHOLD,
    )
    occupied = grid["occupied"]
    if not occupied.any():
        raise Step1Error(
            f"缩到 {grid_w}×{grid_h} 格后没有占用格（原图内容过细或去背景容差过大）；"
            "可调大 max_grid / 调整 bg_tolerance 后重试"
        )

    # 4) 调色板量化（ΔE00 最近邻 + 近色合并 + max_colors 限色）
    q = quantize.quantize_grid(
        grid["colors"], occupied, palette,
        max_colors=cfg["max_colors"], merge_delta=cfg["merge_delta"],
    )
    warnings.extend(q["warnings"])
    index = q["index"]
    used_palette = q["palette"]
    if not used_palette:
        raise Step1Error("调色板量化失败：没有可用颜色")
    palette_lab = palette_mod.srgb_to_lab(
        np.array([c["rgb"] for c in used_palette], dtype=np.float64)
    )

    # 5) 深度轮廓（整数 Y 层）与隐藏层颜色
    depth_d = int(cfg["depth"])
    profile = depth_profile(occupied, depth_d, cfg["relief"], cfg["mode"])
    hidden_index = dominant_color_map(index, palette_lab)

    # 6) 生成整数体素：world (x, y, z)，z 向上、y=0 前脸
    voxels: list[tuple[int, int, int, int]] = []
    for row in range(grid_h):
        z = grid_h - 1 - row              # row 0 = 最上一行 = 最大 z
        for x in range(grid_w):
            p = int(index[row, x])
            if p < 0:
                continue
            col_depth = int(profile[row, x])
            hidden = int(hidden_index[row, x])
            if hidden < 0:
                hidden = p
            for y in range(col_depth):
                voxels.append((int(x), int(y), int(z), p if y == 0 else hidden))
    front = [[int(index[row, x]) for x in range(grid_w)] for row in range(grid_h)]

    info = {
        "mode": "single",
        "settings": cfg,
        "source": str(source_path),
        "content_px": [content_w, content_h],
        "bg_mode": prep["bg_mode_used"],
        "bg_color": prep["bg_color"],
        "removed_components": prep["removed_components"],
        "cropped_source": dict(prep["cropped_source"]),
        "grid": [grid_w, grid_h],
        "quantize": q["info"],
        "depth_min_max": [int(profile[occupied].min()), int(profile[occupied].max())],
        "depth_histogram": {
            int(d): int((profile[occupied] == d).sum())
            for d in sorted(set(profile[occupied].tolist()))
        },
        "hidden_colors": len(set(
            int(hidden_index[r, x]) for r in range(grid_h) for x in range(grid_w)
            if hidden_index[r, x] >= 0
        )),
        "beads_total": len(voxels),
        "occupied_cells": int(occupied.sum()),
    }
    info["log_lines"] = [
        f"去背景：mode={info['bg_mode']} 底色={info['bg_color']} "
        f"去除孤立块={len(info['removed_components'])}",
        f"剪裁（原图像素）：{info['cropped_source']}",
        f"内容像素：{content_w}×{content_h} → 整数格 {grid_w}×{grid_h}"
        f"（占用 {info['occupied_cells']} 格）",
        f"量化：唯一色 {info['quantize']['unique_colors_before']} → 限色后 "
        f"{info['quantize']['colors_after_limit']}"
        f"（合并记录 {len(info['quantize']['merges'])} 条，"
        f"格色最大ΔE00 {info['quantize']['max_delta_e_cell']:.1f}）",
        f"深度：mode={cfg['mode']} depth={cfg['depth']} relief={cfg['relief']:g} "
        f"实际层数={info['depth_min_max'][0]}..{info['depth_min_max'][1]} "
        f"直方图={json.dumps(info['depth_histogram'], ensure_ascii=False, sort_keys=True)}",
        f"体素：{len(voxels)} 颗 / 占用列 {info['occupied_cells']} / "
        f"隐藏层颜色 {info['hidden_colors']} 种",
    ]
    return {"voxels": voxels, "front": front, "used_palette": used_palette,
            "size": (grid_w, grid_h, depth_d), "warnings": warnings, "info": info}


# ═══════════════════════════════════════════════════ 三视图交集建模 ══
def _load_view_canvas(path: Path, cfg: dict, flip_h: bool = False,
                      flip_v: bool = False) -> dict:
    """读一张视图并保留**整幅画布**（不剪裁，保证三视图共用同一格网）。"""
    image = imageio.load_image(path)
    prep = imageio.prepare_foreground(
        image, bg_mode=cfg["bg_mode"], bg_tolerance=cfg["bg_tolerance"], trim=False,
    )
    rgb = prep["rgb"]
    alpha = prep["alpha"]
    fg = prep["fg"]
    if flip_h:
        rgb = np.ascontiguousarray(np.fliplr(rgb))
        alpha = np.ascontiguousarray(np.fliplr(alpha))
        fg = np.ascontiguousarray(np.fliplr(fg))
    if flip_v:
        rgb = np.ascontiguousarray(np.flipud(rgb))
        alpha = np.ascontiguousarray(np.flipud(alpha))
        fg = np.ascontiguousarray(np.flipud(fg))
    return {
        "rgb": rgb, "alpha": alpha, "fg": fg,
        "w": int(rgb.shape[1]), "h": int(rgb.shape[0]),
        "image": image, "prep": prep,
    }


def _front_grid_size(fw: int, fh: int, max_grid: int) -> tuple[int, int]:
    """三视图模式：正面**画布**最长边 = max_grid，其余边等比取整（不裁剪）。"""
    scale = max_grid / float(max(fw, fh))
    return max(1, int(round(fw * scale))), max(1, int(round(fh * scale)))


def _resize_bool_axis(mask: np.ndarray, new_len: int, axis: int) -> np.ndarray:
    """布尔掩码沿某一轴最近邻缩放到 new_len（深度估计不一致时对齐用）。"""
    src_len = int(mask.shape[axis])
    if src_len == new_len or src_len <= 0:
        return mask
    idx = [min(src_len - 1, max(0, int(round((i + 0.5) * src_len / new_len - 0.5))))
           for i in range(new_len)]
    return np.take(mask, np.asarray(idx, dtype=np.int64), axis=axis)


def _resize_bool_to(mask: np.ndarray, rows: int, cols: int) -> np.ndarray:
    return _resize_bool_axis(_resize_bool_axis(mask, rows, 0), cols, 1)


def _fallback_single(front_path: Path, palette: dict, cfg: dict, warnings: list[str],
                     reason: str, attempt: dict) -> dict:
    """三视图退化 → 单图浮雕（统一兜底出口）。"""
    warnings.append(reason + "，已回退单图浮雕模式")
    parts = _build_single_parts(front_path, palette, cfg)
    parts["warnings"] = warnings + parts["warnings"]
    parts["modeling_mode"] = "single"
    parts["views_used"] = ["front"]
    parts["fallback"] = True
    parts["fallback_reason"] = reason
    parts["info"]["fallback_from_three_view"] = reason
    parts["info"]["three_view_attempt"] = attempt
    parts["info"]["log_lines"] = [
        f"三视图尝试失败：{reason}；已回退单图浮雕（front-only）",
    ] + list(parts["info"].get("log_lines") or [])
    return parts


def _build_three_parts(front_path: Path, right_path: Path | None, top_path: Path | None,
                       palette: dict, cfg: dict) -> dict:
    """三视图交集：front(+right/top) → 体素。交集退化时内部回退单图。"""
    warnings: list[str] = []
    front_view = _load_view_canvas(front_path, cfg)
    warnings.extend(front_view["image"].get("warnings") or [])
    warnings.extend(front_view["prep"].get("warnings") or [])
    fw, fh = front_view["w"], front_view["h"]
    W, H = _front_grid_size(fw, fh, cfg["max_grid"])
    cell_px = max(fw, fh) / float(cfg["max_grid"])

    front_grid = imageio.downsample_to_grid(
        front_view["rgb"], front_view["alpha"], front_view["fg"], W, H,
        occupancy_threshold=THREE_VIEW_OCCUPANCY_THRESHOLD,
    )
    front_occ = front_grid["occupied"]
    if not front_occ.any():
        raise Step1Error(
            f"正面图去背景后没有可建模内容（{fw}×{fh}px → {W}×{H} 格）；"
            "请检查正面原图或调整 bg_mode / bg_tolerance"
        )
    q = quantize.quantize_grid(
        front_grid["colors"], front_occ, palette,
        max_colors=cfg["max_colors"], merge_delta=cfg["merge_delta"],
    )
    warnings.extend(q["warnings"])
    index = q["index"]
    used_palette = q["palette"]
    if not used_palette:
        raise Step1Error("调色板量化失败：没有可用颜色")
    front_cols = int(front_occ.sum())

    # ── 右视图：按同一 H 缩放得 D_right ──
    right_mask = None
    D_right = None
    if right_path is not None:
        try:
            right_view = _load_view_canvas(right_path, cfg, flip_h=bool(cfg["right_flip"]))
            warnings.extend(right_view["image"].get("warnings") or [])
            rw, rh = right_view["w"], right_view["h"]
            D_right = max(1, int(round(rw * H / float(rh))))
            dev = abs(rh / float(H) - cell_px) / cell_px
            if dev > THREE_VIEW_SCALE_WARN:
                warnings.append(
                    f"右视图与正面比例偏差 {dev:.0%}（>15%）：右视图 {rw}×{rh}px 按 H={H} 格缩放后"
                    f"约 {rh / float(H):.1f}px/格，正面约 {cell_px:.1f}px/格；建议三视图同尺度导出"
                )
            right_mask = imageio.downsample_to_grid(
                right_view["rgb"], right_view["alpha"], right_view["fg"], D_right, H,
                occupancy_threshold=THREE_VIEW_OCCUPANCY_THRESHOLD,
            )["occupied"]
        except (imageio.ImageLoadError, imageio.EmptyContentError) as e:
            warnings.append(f"右视图读取失败（{type(e).__name__}: {e}），已忽略右视图")
            right_path = None
            right_mask, D_right = None, None

    # ── 俯视图：按同一 W 缩放得 D_top ──
    top_mask = None
    D_top = None
    if top_path is not None:
        try:
            top_view = _load_view_canvas(top_path, cfg, flip_v=bool(cfg["top_flip"]))
            warnings.extend(top_view["image"].get("warnings") or [])
            tw, th = top_view["w"], top_view["h"]
            D_top = max(1, int(round(th * W / float(tw))))
            dev = abs(tw / float(W) - cell_px) / cell_px
            if dev > THREE_VIEW_SCALE_WARN:
                warnings.append(
                    f"俯视图与正面比例偏差 {dev:.0%}（>15%）：俯视图 {tw}×{th}px 按 W={W} 格缩放后"
                    f"约 {tw / float(W):.1f}px/格，正面约 {cell_px:.1f}px/格；建议三视图同尺度导出"
                )
            top_mask = imageio.downsample_to_grid(
                top_view["rgb"], top_view["alpha"], top_view["fg"], W, D_top,
                occupancy_threshold=THREE_VIEW_OCCUPANCY_THRESHOLD,
            )["occupied"]
        except (imageio.ImageLoadError, imageio.EmptyContentError) as e:
            warnings.append(f"俯视图读取失败（{type(e).__name__}: {e}），已忽略俯视图")
            top_path = None
            top_mask, D_top = None, None

    if right_mask is None and top_mask is None:
        return _fallback_single(
            front_path, palette, cfg, warnings,
            "右视/俯视图均不可用（读取失败、为空或未提供可用方向）",
            {"grid": [W, H], "D_right": D_right, "D_top": D_top},
        )

    # ── 深度 D：右/俯估计的平均，clamp 到 [1, 24] ──
    estimates = [d for d in (D_right, D_top) if d is not None]
    if estimates:
        d_avg = sum(estimates) / float(len(estimates))
        D = max(1, min(THREE_VIEW_D_MAX, int(round(d_avg))))
        if d_avg > THREE_VIEW_D_MAX:
            warnings.append(
                f"三视图深度估计 {d_avg:.1f} 层超过三视图上限 {THREE_VIEW_D_MAX}，已裁剪为 {THREE_VIEW_D_MAX}"
            )
        if D_right is not None and D_top is not None:
            tol = max(1, int(round(0.15 * D)))
            if abs(D_right - D_top) > tol:
                warnings.append(
                    f"右视/俯视深度估计不一致（D_right={D_right}、D_top={D_top}），"
                    f"已取平均 D={D}；可检查两视图比例或用 right_flip/top_flip 校正方向"
                )
    else:
        # 理论不会走到（调用方只在一张侧/俯视图存在时进三视图）；防御性回退
        D = int(cfg["depth"])
        warnings.append("没有可用的右视/俯视图，三视图模式退化为单图矩形拉伸")

    if right_mask is not None and right_mask.shape[1] != D:
        right_mask = _resize_bool_axis(right_mask, D, axis=1)
    if top_mask is not None and top_mask.shape[0] != D:
        top_mask = _resize_bool_axis(top_mask, D, axis=0)

    # ── 体素占用：F(x,z) ∧ R(y,z) ∧ T(x,y) ──
    occ = np.zeros((D, H, W), dtype=bool)     # occ[y, row, x]
    for row in range(H):
        for x in range(W):
            if not front_occ[row, x]:
                continue
            col = np.ones(D, dtype=bool)
            if right_mask is not None:
                col &= right_mask[row, :]
            if top_mask is not None:
                col &= top_mask[D - 1 - np.arange(D), x]
            if col.any():
                occ[:, row, x] = col

    # ── 退化检查：空交集 / 占用率过低 / 空深度层 → 回退单图 ──
    rec_cols = int(occ.any(axis=0).sum())
    ratio = rec_cols / float(front_cols) if front_cols else 0.0
    empty_layers = [y for y in range(D) if not occ[y].any()]
    total_voxels = int(occ.sum())
    fallback_reason = None
    if total_voxels == 0:
        fallback_reason = "三视图交集为空（可能三张图方向/尺度不一致）"
    elif ratio < THREE_VIEW_MIN_KEEP_RATIO:
        fallback_reason = f"三视图交集占用率过低（{ratio:.0%} < {THREE_VIEW_MIN_KEEP_RATIO:.0%}）"
    elif empty_layers:
        fallback_reason = f"三视图交集存在空深度层（y={empty_layers[:5]}）"

    if fallback_reason is not None:
        return _fallback_single(front_path, palette, cfg, warnings, fallback_reason, {
            "grid": [W, H], "D_right": D_right, "D_top": D_top, "D": D,
            "ratio": round(ratio, 4), "empty_layers": empty_layers[:5],
        })

    # ── 生成体素：正面颜色投影到整列（隐藏面沿用正面色）──
    voxels: list[tuple[int, int, int, int]] = []
    front = [[-1] * W for _ in range(H)]
    for row in range(H):
        z = H - 1 - row
        for x in range(W):
            col = occ[:, row, x]
            if not col.any():
                continue
            p = int(index[row, x])
            if p < 0:
                continue
            front[row][x] = p
            for y in np.flatnonzero(col).tolist():
                voxels.append((int(x), int(y), int(z), p))

    views_used = ["front"] + (["right"] if right_mask is not None else []) + (
        ["top"] if top_mask is not None else [])
    info = {
        "mode": "three_view",
        "settings": cfg,
        "source": str(front_path),
        "front_px": [fw, fh],
        "grid": [W, H, D],
        "cell_px": round(cell_px, 3),
        "D_right": D_right,
        "D_top": D_top,
        "views": list(views_used),
        "front_cols": front_cols,
        "occupied_cols": rec_cols,
        "ratio": round(ratio, 4),
        "voxels": len(voxels),
        "quantize": q["info"],
        "front_cropped": {"x": 0, "y": 0, "w": fw, "h": fh},
        "log_lines": [
            f"三视图交集建模：views={views_used}",
            f"正面画布 {fw}×{fh}px → 整数格 {W}×{H}（{cell_px:.2f}px/格）",
            f"右视图 → D_right={D_right}" + (f"（{right_path.name}）" if right_path else "（无）")
            + f"；俯视图 → D_top={D_top}" + (f"（{top_path.name}）" if top_path else "（无）"),
            f"深度 D={D}（上限 {THREE_VIEW_D_MAX}；settings.depth={cfg['depth']} 仅用于单图浮雕）",
            f"交集占用列 {rec_cols}/{front_cols}（{ratio:.0%}），体素 {len(voxels)} 颗",
        ],
    }
    return {"voxels": voxels, "front": front, "used_palette": used_palette,
            "size": (W, H, D), "warnings": warnings, "info": info,
            "modeling_mode": "three_view", "views_used": views_used,
            "fallback": False, "fallback_reason": None}

# ═════════════════════════════════════════════ 多视图视觉外壳（CONTRACT §3.2b） ══
# 投影约定（与三视图/前端一致）：
#   front : 行=H-1-z（上=头顶），列=x
#   back  : 行=H-1-z，列 ↔ x=W-1-col（背面镜像）
#   right : 行=H-1-z，列 ↔ y=col（左=前脸）
#   left  : 行=H-1-z，列 ↔ y=D-1-col（左=后脑）
#   top   : 行 ↔ y=D-1-row（上=后脑），列=x
#   bottom: 行 ↔ y=row（上=前脸），列=x
_MULTI_ROLE_ORDER = ("front", "back", "left", "right", "top", "bottom")


def _multi_load_view(path: Path, cfg: dict) -> dict:
    """多视图模式专用读图：保留整幅画布；稳健去背景（角点底色 + 边界泛洪）。

    侧视图内容经常贴左右边，``detect_background(auto)`` 的四边采样会被内容污染，
    导致整图不透明；这里优先用四角底色作参考色，再做边界泛洪。
    """
    image = imageio.load_image(path)
    warnings = list(image.get("warnings") or [])
    rgb = image["rgb"]
    alpha = image["alpha"]
    has_alpha = bool(image["has_alpha"])
    h, w = rgb.shape[:2]
    alpha_bg = alpha < imageio._ALPHA_BG_THRESHOLD
    transparent_frac = float(alpha_bg.mean())
    tol = float(cfg["bg_tolerance"])
    bg_mode = cfg["bg_mode"]
    bg_mode_used = bg_mode
    bg_color = None
    if bg_mode == "none":
        bg = alpha_bg if has_alpha else np.zeros((h, w), dtype=bool)
        bg_mode_used = "none"
    elif has_alpha and transparent_frac >= 0.02:
        bg = alpha_bg
        bg_mode_used = "alpha"
    else:
        # 四角 2×2 中位色作背景参考
        corners = [rgb[:2, :2].reshape(-1, 3), rgb[:2, -2:].reshape(-1, 3),
                   rgb[-2:, :2].reshape(-1, 3), rgb[-2:, -2:].reshape(-1, 3)]
        ref = np.median(np.concatenate(corners, axis=0).astype(np.float32), axis=0)
        ref_t = (float(ref[0]), float(ref[1]), float(ref[2]))
        candidate = imageio._rgb_distance(rgb, ref_t) <= tol
        bg = imageio._flood_fill_from_border(candidate)
        if not bg.any():
            # 角点估计失败 → 回退 imageio auto
            bgd = imageio.detect_background(rgb, alpha, has_alpha, "auto", tol)
            warnings.extend(bgd.get("warnings") or [])
            bg = bgd["bg"]
            bg_mode_used = bgd.get("mode_used") or "auto"
        else:
            bg_mode_used = "corner(角点底色)"
        bg_color = ref_t
    fg = ~bg
    if bg_mode != "none":
        fg, removed, clean_warnings = imageio.cleanup_small_components(fg)
        warnings.extend(clean_warnings)
    if not fg.any():
        raise imageio.EmptyContentError(f"{Path(path).name} 去背景后没有内容")
    return {"rgb": np.ascontiguousarray(rgb), "alpha": np.ascontiguousarray(alpha),
            "fg": np.ascontiguousarray(fg), "w": int(w), "h": int(h),
            "image": image, "warnings": warnings, "bg_mode_used": bg_mode_used,
            "bg_color": bg_color}


def _multi_grid_dims(pix: dict[str, tuple[int, int]], max_grid: int,
                     warnings: list[str]) -> tuple[int, int, int, dict]:
    """由各视图画布像素尺寸推断整数格 (W,H,D)。

    W 取 front/back 宽，其次 top/bottom 宽；H 取 front/back 高，其次 left/right 高；
    D 取 left/right 宽，其次 top/bottom 高；缺失维度按已有比例推并 warning。
    """
    def _first(roles, idx):
        vals = [pix[r][idx] for r in roles if r in pix]
        return (sum(vals) / float(len(vals))) if vals else None

    Wpx = _first(("front", "back"), 0) or _first(("top", "bottom"), 0)
    Hpx = _first(("front", "back"), 1) or _first(("left", "right"), 1)
    Dpx = _first(("left", "right"), 0) or _first(("top", "bottom"), 1)
    if Wpx is None and Dpx is not None:
        Wpx = Dpx
        warnings.append("缺少 front/back/top/bottom 宽度信息，W 按已知深度 D 推定")
    if Hpx is None:
        known = max(v for v in (Wpx, Dpx) if v is not None) if (Wpx or Dpx) else 1.0
        Hpx = known
        warnings.append("缺少正/背/左/右视图高度信息，H 按已知最大边 1:1 推定")
    if Dpx is None:
        side = max(Wpx, Hpx)
        Dpx = max(1.0, round(side * 0.5))
        warnings.append(f"缺少左/右(或俯/仰)深度信息，D 按最大边 0.5 推定（≈{int(Dpx)}px）")
    raw = (Wpx, Hpx, Dpx)
    scale = float(max_grid) / float(max(1.0, max(raw)))
    W = max(1, int(round(Wpx * scale)))
    H = max(1, int(round(Hpx * scale)))
    D = max(1, int(round(Dpx * scale)))
    D = min(D, MULTI_VIEW_DEPTH_MAX)
    dims = {"W_px": round(Wpx, 2), "H_px": round(Hpx, 2), "D_px": round(Dpx, 2),
            "scale": round(scale, 6)}
    return W, H, D, dims


def _multi_view_target(role: str, W: int, H: int, D: int) -> tuple[int, int]:
    """某视图掩码的目标 (cols, rows)。"""
    if role in ("front", "back"):
        return W, H
    if role in ("left", "right"):
        return D, H
    return W, D  # top / bottom


def _view_to_voxel_constraint(role: str, occ_view: np.ndarray, W: int, H: int, D: int) -> np.ndarray:
    """把一张视图掩码（rows,cols）展开成体积约束 (W,D,H) bool。"""
    xs = np.arange(W)
    ys = np.arange(D)
    zs = np.arange(H)
    X, Y, Z = np.meshgrid(xs, ys, zs, indexing="ij")   # (W,D,H)
    if role == "front":
        return occ_view[H - 1 - Z, X]
    if role == "back":
        return occ_view[H - 1 - Z, W - 1 - X]
    if role == "right":
        return occ_view[H - 1 - Z, Y]
    if role == "left":
        return occ_view[H - 1 - Z, D - 1 - Y]
    if role == "top":
        return occ_view[D - 1 - Y, X]
    if role == "bottom":
        return occ_view[Y, X]
    raise ValueError(role)


def _projection_of_volume(role: str, occ: np.ndarray, W: int, H: int, D: int) -> np.ndarray:
    """体积占用 (W,D,H) → 该视图的 2D 投影掩码（与输入视图同方向）。"""
    if role == "front":            # rows=z 反向, cols=x
        return occ.any(axis=1).T[::-1, :]
    if role == "back":             # rows=z 反向, cols ↔ x=W-1-col
        return occ.any(axis=1).T[::-1, :][:, ::-1]
    if role == "right":            # rows=z 反向, cols=y
        return occ.any(axis=0).T[::-1, :]
    if role == "left":             # rows=z 反向, cols ↔ y=D-1-col
        return occ.any(axis=0).T[::-1, :][:, ::-1]
    if role == "top":              # rows ↔ y=D-1-row, cols=x
        return occ.any(axis=2).T[::-1, :]
    if role == "bottom":           # rows=y, cols=x
        return occ.any(axis=2).T[:, :]
    raise ValueError(role)


def _fallback_single_multi(anchor_path: Path, anchor_role: str, palette: dict, cfg: dict,
                           warnings: list[str], reason: str, attempt: dict) -> dict:
    warnings.append(reason + "，已回退单图浮雕模式")
    parts = _build_single_parts(anchor_path, palette, cfg)
    parts["warnings"] = warnings + parts["warnings"]
    parts["modeling_mode"] = "single"
    parts["views_used"] = [anchor_role]
    parts["fallback"] = True
    parts["fallback_reason"] = reason
    parts["info"]["fallback_from_multi_view"] = reason
    parts["info"]["multi_view_attempt"] = attempt
    parts["info"]["log_lines"] = [
        f"多视图尝试失败：{reason}；已回退单图浮雕（{anchor_role}-only）",
    ] + list(parts["info"].get("log_lines") or [])
    return parts


def _build_multi_parts(views: dict[str, Path], palette: dict, cfg: dict) -> dict:
    """任意面多视图（≤6 视图，正交视觉外壳交集）→ 体素。"""
    warnings: list[str] = []
    loaded: dict[str, dict] = {}
    for role in _MULTI_ROLE_ORDER:
        path = views.get(role)
        if path is None:
            continue
        path = Path(path)
        if not path.is_file():
            warnings.append(f"{role} 视图文件不存在：{path.name}（已忽略）")
            continue
        try:
            view = _multi_load_view(path, cfg)
            if role == "right" and cfg.get("right_flip"):
                view["rgb"] = np.ascontiguousarray(np.fliplr(view["rgb"]))
                view["alpha"] = np.ascontiguousarray(np.fliplr(view["alpha"]))
                view["fg"] = np.ascontiguousarray(np.fliplr(view["fg"]))
            if role == "top" and cfg.get("top_flip"):
                view["rgb"] = np.ascontiguousarray(np.flipud(view["rgb"]))
                view["alpha"] = np.ascontiguousarray(np.flipud(view["alpha"]))
                view["fg"] = np.ascontiguousarray(np.flipud(view["fg"]))
            warnings.extend(view.get("warnings") or [])
            loaded[role] = view
        except (imageio.ImageLoadError, imageio.EmptyContentError) as e:
            warnings.append(f"{role} 视图读取失败（{type(e).__name__}: {e}），已忽略")
    if not loaded:
        raise Step1Error("多视图模式没有可用视图（全部为空/读取失败）；请重新上传至少 1 张视图")
    views_used = [r for r in _MULTI_ROLE_ORDER if r in loaded]

    # 只有 1 张可用视图 → 回退单图浮雕
    if len(loaded) == 1:
        role = views_used[0]
        return _fallback_single_multi(Path(views[role]), role, palette, cfg, warnings,
                                      "多视图模式只有 1 张可用视图（至少 2 张才能推断立体形状）",
                                      {"views": views_used})

    # 视图对齐策略：优先「整幅画布」（对同相机导出的视图最精确）；
    # 若不同来源（Codex 生成/手机照片）留白与缩放不一致，整幅交集会塌缩，
    # 则退而按各视图前景包围盒归一化（每张内容框映射到目标格网）。
    def _build_variant(normalize: bool) -> dict:
        bboxes: dict[str, tuple[int, int, int, int] | None] = {}
        pix: dict[str, tuple[int, int]] = {}
        for role, canvas in loaded.items():
            fg = np.asarray(canvas["fg"], dtype=bool)
            ys, xs = np.nonzero(fg)
            if xs.size == 0:
                bboxes[role] = None
                pix[role] = (int(canvas["w"]), int(canvas["h"]))
                continue
            x0, x1 = int(xs.min()), int(xs.max())
            y0, y1 = int(ys.min()), int(ys.max())
            bboxes[role] = (x0, y0, x1, y1)
            pix[role] = (x1 - x0 + 1, y1 - y0 + 1) if normalize else (int(canvas["w"]), int(canvas["h"]))
        try:
            W, H, D, dims = _multi_grid_dims(pix, cfg["max_grid"], warnings)
        except Exception:
            return {"ok": False}
        masks: dict[str, np.ndarray] = {}
        color_grids: dict[str, np.ndarray] = {}
        for role, canvas in loaded.items():
            cols, rows = _multi_view_target(role, W, H, D)
            rgb = canvas["rgb"]
            alpha = canvas["alpha"]
            fg = canvas["fg"]
            if normalize:
                bb = bboxes.get(role)
                if bb:
                    x0, y0, x1, y1 = bb
                    rgb = rgb[y0:y1 + 1, x0:x1 + 1]
                    alpha = alpha[y0:y1 + 1, x0:x1 + 1]
                    fg = fg[y0:y1 + 1, x0:x1 + 1]
            grid = imageio.downsample_to_grid(
                rgb, alpha, fg, cols, rows,
                occupancy_threshold=THREE_VIEW_OCCUPANCY_THRESHOLD,
            )
            masks[role] = np.asarray(grid["occupied"], dtype=bool)
            color_grids[role] = np.asarray(grid["colors"], dtype=np.float32)
        allowed = np.ones((W, D, H), dtype=bool)
        for role in views_used:
            if masks.get(role) is not None and masks[role].any():
                allowed &= _view_to_voxel_constraint(role, masks[role], W, H, D)
        rate = float(allowed.sum()) / float(max(1, W * H * D))
        return {"ok": True, "W": W, "H": H, "D": D, "dims": dims, "pix": pix,
                "masks": masks, "color_grids": color_grids, "rate": rate}

    v_full = _build_variant(False)
    v_bbox = _build_variant(True)
    keep_min = float(MULTI_VIEW_MIN_KEEP_RATIO)
    chosen = v_full
    normalize_used = False
    if not chosen.get("ok") or chosen.get("rate", 0.0) < keep_min:
        if v_bbox.get("ok") and (not chosen.get("ok") or v_bbox["rate"] > chosen.get("rate", 0.0)):
            chosen = v_bbox
            normalize_used = True
    if not chosen.get("ok"):
        raise Step1Error("多视图尺寸推断失败（视图为空或无法读取）")
    W, H, D, dims = chosen["W"], chosen["H"], chosen["D"], chosen["dims"]
    pix = chosen["pix"]
    masks = chosen["masks"]
    color_grids = chosen["color_grids"]
    if normalize_used:
        warnings.append("多视图视图留白/缩放不一致，已按各视图内容框归一化后重建"
                        f"（交集占用率 {v_full.get('rate', 0):.1%} → {chosen['rate']:.1%}）")
    usable = [r for r in views_used if masks[r].any()]
    if not usable:
        raise Step1Error("多视图模式的视图去背景后都没有可建模内容")
    if usable != views_used:
        for r in list(views_used):
            if r not in usable:
                views_used.remove(r)
        if len(views_used) == 1:
            role = views_used[0]
            return _fallback_single_multi(Path(views[role]), role, palette, cfg, warnings,
                                          "多视图模式只有 1 张有效视图", {"views": views_used})

    # ── 占用：各视图轮廓约束交集（视觉外壳）──
    allowed = np.ones((W, D, H), dtype=bool)
    for role in views_used:
        allowed &= _view_to_voxel_constraint(role, masks[role], W, H, D)
    occ = allowed
    total = int(occ.sum())
    occ_rate = total / float(max(1, W * H * D))
    attempt = {"grid": [W, H, D], "views": list(views_used), "pixels": dict(pix),
               "dims": dims, "occupancy_rate": round(occ_rate, 4), "voxels": total}
    if total == 0:
        anchor = views_used[0]
        return _fallback_single_multi(Path(views[anchor]), anchor, palette, cfg, warnings,
                                      "多视图轮廓交集为空（可能视图方向/尺度不一致）", attempt)
    if occ_rate < MULTI_VIEW_MIN_KEEP_RATIO:
        anchor = views_used[0]
        return _fallback_single_multi(Path(views[anchor]), anchor, palette, cfg, warnings,
                                      f"多视图轮廓交集占用率过低（{occ_rate:.0%} < "
                                      f"{MULTI_VIEW_MIN_KEEP_RATIO:.0%}，可能方向不一致）", attempt)

    # ── 每张视图颜色量化 → 项目色号表下标 ──
    proj_colors = list(palette.get("colors") or [])
    code_to_proj = {str(c.get("code", "")): i for i, c in enumerate(proj_colors)}
    hex_to_proj = {str(c.get("hex", "")).upper(): i for i, c in enumerate(proj_colors)}

    def _hex_rgb(hx: str) -> tuple[float, float, float]:
        hx = str(hx or "").lstrip("#")
        try:
            return (float(int(hx[0:2], 16)), float(int(hx[2:4], 16)), float(int(hx[4:6], 16)))
        except (ValueError, IndexError):
            return (0.0, 0.0, 0.0)

    def _nearest_proj(hx: str) -> int:
        rgb = _hex_rgb(hx)
        best_i, best_d = 0, float("inf")
        for i, c in enumerate(proj_colors):
            cr = _hex_rgb(str(c.get("hex", "")))
            d = sum((a - b) ** 2 for a, b in zip(rgb, cr))
            if d < best_d:
                best_i, best_d = i, d
        return best_i

    view_index: dict[str, np.ndarray] = {}
    for role in views_used:
        q = quantize.quantize_grid(
            color_grids[role], masks[role], palette,
            max_colors=cfg["max_colors"], merge_delta=cfg["merge_delta"],
        )
        warnings.extend(q["warnings"])
        idx_map = np.full(q["index"].shape, -1, dtype=np.int16)
        for vi, entry in enumerate(q["palette"]):
            code = str(entry.get("code") or "")
            hx = str(entry.get("hex", "")).upper()
            pidx = code_to_proj.get(code)
            if pidx is None:
                pidx = hex_to_proj.get(hx)
            if pidx is None:  # 合并色不在项目色号表 → 最近色兜底
                pidx = _nearest_proj(hx)
            idx_map[q["index"] == vi] = pidx
        view_index[role] = idx_map

    # ── 生成体素颜色：每个可视外表面取对应视图颜色；内部隐藏层取最近主色 ──
    vox_index = np.full((W, D, H), -1, dtype=np.int16)
    face_order = ("front", "back", "left", "right", "top", "bottom")
    for role in face_order:
        if role not in view_index:
            continue
        # 该视图「可见外表面」的体素：每根投影线上最外侧的占用体素
        if role in ("front", "back"):
            for x in range(W):
                for z in range(H):
                    ys = np.flatnonzero(occ[x, :, z])
                    if ys.size == 0:
                        continue
                    y_min = int(ys.min())
                    y_max = int(ys.max())
                    if role == "front":
                        cc = int(view_index[role][H - 1 - z, x])
                        if cc >= 0 and vox_index[x, y_min, z] < 0:
                            vox_index[x, y_min, z] = cc
                    else:
                        cc = int(view_index[role][H - 1 - z, W - 1 - x])
                        if cc >= 0 and vox_index[x, y_max, z] < 0:
                            vox_index[x, y_max, z] = cc
        elif role in ("left", "right"):
            for y in range(D):
                for z in range(H):
                    xs = np.flatnonzero(occ[:, y, z])
                    if xs.size == 0:
                        continue
                    x_min = int(xs.min())
                    x_max = int(xs.max())
                    if role == "right":
                        cc = int(view_index[role][H - 1 - z, y])
                        if cc >= 0 and vox_index[x_max, y, z] < 0:
                            vox_index[x_max, y, z] = cc
                    else:
                        cc = int(view_index[role][H - 1 - z, D - 1 - y])
                        if cc >= 0 and vox_index[x_min, y, z] < 0:
                            vox_index[x_min, y, z] = cc
        elif role in ("top", "bottom"):
            for x in range(W):
                for y in range(D):
                    zs = np.flatnonzero(occ[x, y, :])
                    if zs.size == 0:
                        continue
                    z_min = int(zs.min())
                    z_max = int(zs.max())
                    if role == "top":
                        cc = int(view_index[role][D - 1 - y, x])
                        if cc >= 0 and vox_index[x, y, z_max] < 0:
                            vox_index[x, y, z_max] = cc
                    else:
                        cc = int(view_index[role][y, x])
                        if cc >= 0 and vox_index[x, y, z_min] < 0:
                            vox_index[x, y, z_min] = cc
    # 内部隐藏层：BFS 最近有色体素（确定性 BFS，按 x,y,z 顺序）
    missing = total - int((vox_index >= 0).sum())
    if missing > 0:
        from collections import deque as _deque
        dq = _deque()
        vox_occ = occ
        for x in range(W):
            for y in range(D):
                for z in range(H):
                    if vox_occ[x, y, z] and vox_index[x, y, z] >= 0:
                        dq.append((x, y, z))
        while dq:
            cx, cy, cz = dq.popleft()
            for dx, dy, dz in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)):
                nx, ny, nz = cx + dx, cy + dy, cz + dz
                if 0 <= nx < W and 0 <= ny < D and 0 <= nz < H and vox_occ[nx, ny, nz] \
                        and vox_index[nx, ny, nz] < 0:
                    vox_index[nx, ny, nz] = vox_index[cx, cy, cz]
                    dq.append((nx, ny, nz))
    # 兜底：仍未着色的隐藏格取最常见色
    if (vox_index[occ] < 0).any():
        vals = vox_index[occ][vox_index[occ] >= 0]
        fallback_idx = int(np.bincount(vals).argmax()) if vals.size else 0
        vox_index[occ & (vox_index < 0)] = fallback_idx

    # ── 体素列表 / 前视格稿（色号压缩到 used_palette 下标，_finalize_model 要求）──
    used_indices = sorted({int(v) for v in vox_index[occ].tolist() if int(v) >= 0})
    remap = {old: new for new, old in enumerate(used_indices)}
    voxels: list[tuple[int, int, int, int]] = []
    front = [[-1] * W for _ in range(H)]
    for x in range(W):
        for y in range(D):
            for z in range(H):
                if not occ[x, y, z]:
                    continue
                raw = int(vox_index[x, y, z])
                voxels.append((x, y, z, int(remap.get(raw, 0))))
    for x in range(W):
        for z in range(H):
            ys = np.flatnonzero(occ[x, :, z])
            if ys.size == 0:
                continue
            raw = int(vox_index[x, int(ys.min()), z])
            front[H - 1 - z][x] = int(remap.get(raw, -1)) if raw >= 0 else -1
    used_palette = [dict(palette["colors"][i]) for i in used_indices]

    # ── 视图校验：投影 vs 输入掩码 + 颜色抽检 ──
    view_checks = []
    front_diff = None
    for role in views_used:
        proj = _projection_of_volume(role, occ, W, H, D)
        mask = masks[role]
        miss = int((mask & ~proj).sum())
        extra = int((proj & ~mask).sum())
        denom = max(1, int(mask.sum()))
        diff_ratio = (miss + extra) / float(denom)
        # 颜色抽检：该视图可见外表面颜色 vs 输入视图颜色
        color_cells = 0
        color_bad = 0
        if role in ("front", "back"):
            for x in range(W):
                for z in range(H):
                    ys = np.flatnonzero(occ[x, :, z])
                    if ys.size == 0:
                        continue
                    y_outer = int(ys.min()) if role == "front" else int(ys.max())
                    px = (H - 1 - z, x) if role == "front" else (H - 1 - z, W - 1 - x)
                    if mask[px] and view_index[role][px] >= 0:
                        color_cells += 1
                        if int(vox_index[x, y_outer, z]) != int(view_index[role][px]):
                            color_bad += 1
        elif role in ("left", "right"):
            for y in range(D):
                for z in range(H):
                    xs = np.flatnonzero(occ[:, y, z])
                    if xs.size == 0:
                        continue
                    x_outer = int(xs.max()) if role == "right" else int(xs.min())
                    px = (H - 1 - z, y) if role == "right" else (H - 1 - z, D - 1 - y)
                    if mask[px] and view_index[role][px] >= 0:
                        color_cells += 1
                        if int(vox_index[x_outer, y, z]) != int(view_index[role][px]):
                            color_bad += 1
        else:
            for x in range(W):
                for y in range(D):
                    zs = np.flatnonzero(occ[x, y, :])
                    if zs.size == 0:
                        continue
                    z_outer = int(zs.max()) if role == "top" else int(zs.min())
                    px = (D - 1 - y, x) if role == "top" else (y, x)
                    if mask[px] and view_index[role][px] >= 0:
                        color_cells += 1
                        if int(vox_index[x, y, z_outer]) != int(view_index[role][px]):
                            color_bad += 1
        color_ratio = (1.0 - color_bad / float(color_cells)) if color_cells else 1.0
        if role == "front":
            front_diff = (miss, extra)
        check = {"role": role, "mask_cells": denom, "projected_cells": int(proj.sum()),
                 "missing": miss, "extra": extra, "diff_ratio": round(diff_ratio, 4),
                 "color_cells": color_cells, "color_bad": color_bad,
                 "color_match_ratio": round(color_ratio, 4)}
        view_checks.append(check)
        if role == "front" and (miss or extra):
            warnings.append(f"正视投影与输入不一致：缺 {miss} 格、多 {extra} 格（多视图交集未覆盖全部正面轮廓）")
        elif role != "front" and diff_ratio > 0.08:
            warnings.append(f"{role} 视图投影与输入偏差 {diff_ratio:.0%}（>8%，可能视图方向/尺度不一致）")
        if color_cells and color_ratio < 0.95:
            warnings.append(f"{role} 视图颜色抽检一致率 {color_ratio:.0%}（<95%）")

    info = {
        "mode": "multi_view",
        "settings": cfg,
        "grid": [W, H, D],
        "views": list(views_used),
        "pixels": {r: [int(pix[r][0]), int(pix[r][1])] for r in views_used},
        "dims": dims,
        "occupancy_rate": round(occ_rate, 4),
        "voxels": len(voxels),
        "view_checks": view_checks,
        "log_lines": [
            f"多视图视觉外壳建模：views={views_used}",
            f"画布像素 → 整数格：{ {r: pix[r] for r in views_used} } → W×H×D={W}×{H}×{D}"
            f"（scale={dims['scale']:.4f}）",
            f"交集占用率 {occ_rate:.0%}，体素 {len(voxels)} 颗",
            "视图校验：" + "；".join(
                f"{c['role']} 差 {c['diff_ratio']:.1%}/色 {c['color_match_ratio']:.0%}"
                for c in view_checks),
        ],
    }
    return {"voxels": voxels, "front": front, "used_palette": used_palette,
            "size": (W, H, D), "warnings": warnings, "info": info,
            "modeling_mode": "multi_view", "views_used": views_used,
            "fallback": False, "fallback_reason": None,
            "view_checks": view_checks}


# ═══════════════════════════════════════════════ 统一收尾：重排/统计 ══
def _finalize_model(parts: dict, palette: dict, cfg: dict, source_doc: dict,
                    modeling_mode: str, views_used: list[str],
                    warnings: list[str]) -> dict:
    """体素 → 契约 §3.4 model dict（调色板按真实颗数重排、stats、modeling 标签）。"""
    voxels = list(parts["voxels"])
    used_palette = list(parts["used_palette"])
    W, H, D = parts["size"]
    front_raw = parts["front"]

    # 逐色计数（含隐藏层）→ 按颗数重排调色板，使 palette 与 by_color 顺序一致
    vox_by_color = [0] * len(used_palette)
    for v in voxels:
        vox_by_color[v[3]] += 1
    total = len(voxels)
    if sum(vox_by_color) != total:
        raise Step1Error("内部错误：体素逐色计数不一致")
    order = sorted(range(len(used_palette)),
                   key=lambda i: (-vox_by_color[i], used_palette[i]["code"]))
    new_of_old = {old: new for new, old in enumerate(order)}
    if any(new_of_old[i] != i for i in range(len(order))):
        voxels = [(x, y, z, new_of_old[p]) for x, y, z, p in voxels]
        remap = np.array([new_of_old[i] for i in range(len(order))], dtype=np.int16)
        front_raw = [[(-1 if p < 0 else int(remap[p])) for p in row] for row in front_raw]
    ordered_palette = [used_palette[old] for old in order]
    ordered_counts = [vox_by_color[old] for old in order]
    voxels.sort(key=lambda v: (v[0], v[1], v[2], v[3]))

    by_color = [
        {"code": c["code"], "hex": c["hex"], "count": int(n)}
        for c, n in zip(ordered_palette, ordered_counts)
    ]
    boards_estimate = (math.ceil(W / float(cfg["board_cols"]))
                       * math.ceil(H / float(cfg["board_rows"])))
    stats = {
        "beads_total": total,
        "colors_used": len(ordered_palette),
        "by_color": by_color,
        "grid": {"w": W, "h": H},
        "depth": int(D),
        "boards_estimate": int(boards_estimate),
        "bead_mm": float(cfg["bead_mm"]),
    }
    if parts.get("view_checks"):
        stats["view_checks"] = list(parts["view_checks"])
    # 镜像推定：当前只有右视槽（无左视槽）时，左侧按右视镜像推定
    inferred_views: list[str] = []
    if modeling_mode == "three_view":
        if "right" in views_used and "left" not in views_used:
            inferred_views.append("left_from_right")
            warnings.append("左侧按右视镜像推定（仅上传右视图，未上传左视图；拆件/图纸将标注）")
    model = {
        "version": MODEL_VERSION,
        "size": {"w": W, "h": H, "d": int(D)},
        "axis": dict(AXIS),
        "grid": {"max_grid": int(cfg["max_grid"]), "mode": cfg["mode"],
                 "depth": int(cfg["depth"])},
        "palette": [{"code": c["code"], "hex": c["hex"]} for c in ordered_palette],
        "voxels": [[int(x), int(y), int(z), int(p)] for x, y, z, p in voxels],
        "front": [[int(p) for p in row] for row in front_raw],
        "stats": stats,
        "source": dict(source_doc),
        "modeling": {"mode": modeling_mode,
                     "views": list(views_used),
                     "grid": {"w": W, "h": H, "d": int(D)},
                     **({"inferred_views": inferred_views} if inferred_views else {})},
        "warnings": list(warnings),
    }
    return {"model": model, "warnings": warnings, "info": parts["info"]}


# ═══════════════════════════════════════════════ 步骤2B：部件化建模 ══
# 旧版六视图交集只能决定外轮廓，耳朵/口鼻/前足等内部结构会被压平。
# 这里按步骤1的部件分析 + 参考成品图的“摆件比例”直接搭部件（头/身体/耳片/口鼻/眼/前足/尾），
# 六视图只用于前视轮廓与颜色校验（不做交集）。
def _read_ai_analysis(project_dir: Path) -> dict:
    path = project_dir / "step1" / "ai" / "analysis.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _hex_rgb(hx: str) -> tuple[int, int, int]:
    hx = str(hx or "").lstrip("#")
    try:
        return (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16))
    except Exception:
        return (128, 128, 128)


def _nearest_palette_index(hx: str, colors: list) -> int:
    rgb = _hex_rgb(hx)
    best, best_d = 0, 1e18
    for i, c in enumerate(colors):
        cr = _hex_rgb(str(c.get("hex") or ""))
        d = sum((a - b) ** 2 for a, b in zip(rgb, cr))
        if d < best_d:
            best, best_d = i, d
    return best


TOY_TEMPLATE_PATH = Path(__file__).resolve().parents[1] / "templates" / "toy_rabbit_16.json"


def _load_toy_template() -> dict:
    try:
        data = json.loads(TOY_TEMPLATE_PATH.read_text(encoding="utf-8"))
        if data.get("size") and data.get("voxels"):
            return data
    except Exception:
        pass
    return {}


def _is_rabbit_like(analysis: dict) -> bool:
    text = " ".join(str(analysis.get(k) or "") for k in ("subject_name", "subject_description", "notes"))
    text += " " + json.dumps(analysis.get("parts") or [], ensure_ascii=False)
    return any(x in text for x in ("兔", "垂耳", "rabbit", "bunny", "lop"))


def _build_from_toy_template(project_dir: Path, settings: dict, palette: dict,
                             analysis: dict, source_doc: dict,
                             warnings: list[str]) -> dict:
    """用参考成品图学到的 16 格摆件形状模板（兔/垂耳兔）搭模，按主体分析重新配色。"""
    tpl = _load_toy_template()
    if not tpl:
        raise Step1Error("玩具模板缺失")
    cfg = normalize_settings(settings)
    colors = list(palette.get("colors") or [])
    H = max(10, min(int(settings.get("part_height") or 16), int(cfg["max_grid"])))
    tW, tD, tH = (int(tpl["size"][k]) for k in ("w", "d", "h"))
    # 模板颜色 → 分析调色板最近色 → MARD
    pal = [x for x in (analysis.get("palette") or []) if isinstance(x, dict) and x.get("hex")]
    tpl_pal = [tuple(int(v) for v in c.get("rgb") or (128, 128, 128)) for c in tpl.get("palette") or []]

    def _nearest(rgb):
        if isinstance(rgb, str):
            hx = rgb.lstrip("#")
            rgb = (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16))
        best, bestd = None, 1e18
        for c in colors:
            hx = str(c.get("hex") or "").lstrip("#")
            try:
                cr = (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16))
            except Exception:
                continue
            d = sum((a - b) ** 2 for a, b in zip(rgb, cr))
            if d < bestd:
                best, bestd = c, d
        return best

    def _role_hex(tpl_rgb):
        if not pal:
            return "#%02X%02X%02X" % tpl_rgb
        best, bestd = None, 1e18
        for x in pal:
            hx = str(x.get("hex") or "").lstrip("#")
            try:
                cr = (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16))
            except Exception:
                continue
            d = sum((a - b) ** 2 for a, b in zip(tpl_rgb, cr))
            if d < bestd:
                best, bestd = hx, d
        return "#" + best

    color_map = {}
    used_idx = []
    for i, rgb in enumerate(tpl_pal):
        entry = _nearest(_role_hex(rgb))
        if entry is None:
            continue
        ci = colors.index(entry)
        color_map[i + 1] = ci
        if ci not in used_idx:
            used_idx.append(ci)
    used_palette = [dict(colors[i]) for i in used_idx]
    remap = {old: new for new, old in enumerate(used_idx)}
    sx = W = max(6, int(round(tW * H / float(tH))))
    sz = H
    sy = D = max(6, int(round(tD * H / float(tH))))
    vox = {}
    for x, y, z, c1 in tpl["voxels"]:
        ci = color_map.get(int(c1))
        if ci is None:
            continue
        nx = int(round(x * (W - 1) / max(1, tW - 1)))
        ny = int(round(y * (D - 1) / max(1, tD - 1)))
        nz = int(round(z * (H - 1) / max(1, tH - 1)))
        vox[(nx, ny, nz)] = remap[ci]
    # 轻度补面：模板的极小凹坑（≥5 邻域被占）补回，避免正面出现白色针孔
    for _pass in range(2):
        additions = {}
        for z in range(H):
            for y in range(D):
                for x in range(W):
                    if (x, y, z) in vox:
                        continue
                    votes = {}
                    for dx, dy, dz in ((1, 0, 0), (-1, 0, 0), (0, 1, 0),
                                       (0, -1, 0), (0, 0, 1), (0, 0, -1)):
                        v = vox.get((x + dx, y + dy, z + dz))
                        if v is not None:
                            votes[v] = votes.get(v, 0) + 1
                    if len(votes) and sum(votes.values()) >= 5:
                        additions[(x, y, z)] = max(votes, key=votes.get)
        if not additions:
            break
        vox.update(additions)
    # 轴线补缝：两条已占用格之间 1–2 格的细缝补上（关闭模板表面的白色针孔）
    for _pass in range(2):
        add = {}
        axes = ((0, 1, 2), (1, 0, 2), (2, 0, 1))
        for z in range(H):
            for y in range(D):
                row = [(x, y, z) for x in range(W)]
                seq = [(i, vox.get(c)) for i, c in enumerate(row)]
                i = 0
                while i < len(seq):
                    if seq[i][1] is not None:
                        i += 1
                        continue
                    j = i
                    while j < len(seq) and seq[j][1] is None:
                        j += 1
                    left = seq[i - 1][1] if i > 0 else None
                    right = seq[j][1] if j < len(seq) else None
                    if left is not None and right is not None and 1 <= j - i <= 2:
                        for k in range(i, j):
                            add[row[k]] = left if k - i < j - k else right
                    i = j + 1
        for x in range(W):
            for z in range(H):
                col = [(x, y, z) for y in range(D)]
                seq = [(i, vox.get(c)) for i, c in enumerate(col)]
                i = 0
                while i < len(seq):
                    if seq[i][1] is not None:
                        i += 1; continue
                    j = i
                    while j < len(seq) and seq[j][1] is None: j += 1
                    left = seq[i - 1][1] if i > 0 else None
                    right = seq[j][1] if j < len(seq) else None
                    if left is not None and right is not None and 1 <= j - i <= 2:
                        for k in range(i, j):
                            add[col[k]] = left if k - i < j - k else right
                    i = j + 1
        if not add:
            break
        vox.update(add)
    # 前视投影
    front = [[-1] * W for _ in range(H)]
    for x in range(W):
        for z in range(H):
            ys = [y for (xx, y, zz) in vox if xx == x and zz == z]
            if ys:
                front[H - 1 - z][x] = int(vox[(x, min(ys), z)])
    xs = [k[0] for k in vox]
    ys = [k[1] for k in vox]
    zs = [k[2] for k in vox]
    x0, y0, z0 = min(xs), min(ys), min(zs)
    x1, y1, z1 = max(xs), max(ys), max(zs)
    W2, D2, H2 = x1 - x0 + 1, y1 - y0 + 1, z1 - z0 + 1
    vox = {(x - x0, y - y0, z - z0): c for (x, y, z), c in vox.items()}
    front2 = [[-1] * W2 for _ in range(H2)]
    for z in range(H2):
        for x in range(W2):
            front2[H2 - 1 - z][x] = front[H - 1 - (z + z0)][x + x0]
    parts = {
        "voxels": [(x, y, z, c) for (x, y, z), c in sorted(vox.items())],
        "front": front2, "used_palette": used_palette, "size": (W2, H2, D2),
        "warnings": warnings,
        "info": {"mode": "partwise", "part_height": H2, "template": "toy_rabbit_16",
                 "log_lines": [f"部件化建模（参考成品模板）：{W2}×{H2}×{D2}，体素 {len(vox)} 颗"]},
    }
    built = _finalize_model(parts, palette, cfg, source_doc, "partwise", [], warnings)
    model = built["model"]
    model["modeling"] = {"mode": "partwise", "views": [], "grid": {"w": W2, "h": H2, "d": D2},
                         "source": "toy_reference_template", "part_height": H2,
                         "template": "toy_rabbit_16"}
    model["stats"]["model_mode"] = "partwise"
    model["stats"]["model_template"] = "toy_rabbit_16"
    return built


# ══════════════════════════════════════════════════════════════════════════
# 混合模式（spec）：AI 的 voxel_spec.parts 决定体块，模板只提供格数框架
# ══════════════════════════════════════════════════════════════════════════
_SPEC_SOLID_P = {
    "stepped cuboid": 6.0, "rounded cuboid": 6.0, "cuboid": 6.0,
    "stepped oval": 3.2, "folded oval": 2.4, "oval": 2.0,
    "short column": 8.0, "column": 8.0,
    "hanging slab": 4.0, "slab": 4.0,
    "flattened puff": 2.2, "puff": 2.2, "cap": 4.0,
}
_SPEC_PATCH_HINT = ("patch", "inlay", "toe", "fork", "rim", "stripe", "dot", "mark")


def _spec_shape_p(shape: str, default: float = 3.0) -> float:
    s = str(shape or "").strip().lower()
    for key in sorted(_SPEC_SOLID_P, key=len, reverse=True):
        if key in s:
            return _SPEC_SOLID_P[key]
    return default


def _spec_role_hex(analysis: dict) -> dict:
    out = {}
    for entry in analysis.get("palette") or []:
        if isinstance(entry, dict) and entry.get("hex"):
            role = str(entry.get("role") or "").strip().lower()
            if role:
                out[role] = str(entry["hex"])
    return out


def _spec_color_roles(analysis: dict, colors: list) -> tuple[dict, list, dict]:
    """角色 → MARD 色号下标；返回 (role→新下标, used_palette, role→旧下标)。"""
    role_hex = _spec_role_hex(analysis)
    fallback = {"fur": "#B7834D", "ear": "#95643E", "light_fur": "#E0B27D", "cream": "#F7E4C7",
                "tail": "#FBF6EC", "eye": "#211712", "nose": "#654633", "dark": "#6B4A32",
                "main": "#B7834D", "light": "#E8D9BA"}
    raw = {}
    for role in sorted(set(list(role_hex) + list(fallback))):
        hx = role_hex.get(role) or fallback.get(role) or "#B7834D"
        raw[role] = _nearest_palette_index(hx, colors)
    used: list[int] = []
    for role in sorted(raw):
        if raw[role] not in used:
            used.append(raw[role])
    remap = {old: new for new, old in enumerate(used)}
    used_palette = [dict(colors[i]) for i in used]
    role_idx = {role: remap[i] for role, i in raw.items()}
    return role_idx, used_palette, raw


def _build_from_voxel_spec(project_dir: Path, settings: dict, palette: dict,
                           analysis: dict, source_doc: dict, warnings: list[str]) -> dict:
    """用 AI 给出的 voxel_spec.parts 直接堆体块：每件的归一化中心/尺寸/形状/圆角都来自模型，
    模板只贡献「多少格高」这个框架（H=part_height，W/D 按 spec 的宽高比推）。"""
    spec = analysis.get("voxel_spec") if isinstance(analysis.get("voxel_spec"), dict) else {}
    raw_parts = [x for x in (spec.get("parts") or []) if isinstance(x, dict)]
    if not raw_parts:
        raise Step1Error("AI 分析里没有 voxel_spec.parts，无法按部件规格搭模")
    cfg = normalize_settings(settings)
    colors = list(palette.get("colors") or [])
    H = max(10, min(int(settings.get("part_height") or 16), int(cfg["max_grid"])))
    try:
        th = float(spec.get("target_height_cells") or 22) or 22.0
        tw = float(spec.get("target_width_cells") or 20) or 20.0
        td = float(spec.get("target_depth_cells") or 18) or 18.0
    except Exception:
        th, tw, td = 22.0, 20.0, 18.0
    W = max(6, min(int(round(H * tw / th)), int(cfg["max_grid"])))
    D = max(6, min(int(round(H * td / th)), int(cfg["max_grid"])))

    role_idx, used_palette, _raw = _spec_color_roles(analysis, colors)

    def _role_of(part: dict) -> int:
        role = str(part.get("role_color") or "fur").strip().lower()
        if role in role_idx:
            return role_idx[role]
        for key, val in role_idx.items():
            if key and (key in role or role in key):
                return val
        return role_idx.get("fur", 0)

    def _num(seq, i, default=0.0):
        try:
            return float(seq[i])
        except Exception:
            return default

    solids, patches = [], []
    for part in raw_parts:
        shape = str(part.get("shape") or "").lower()
        (patches if any(h in shape for h in _SPEC_PATCH_HINT) else solids).append(part)

    def _vol(part):
        s = part.get("size") or [0, 0, 0]
        return abs(_num(s, 0)) * abs(_num(s, 1)) * abs(_num(s, 2))

    solids.sort(key=_vol, reverse=True)
    patches.sort(key=_vol, reverse=True)

    vox: dict[tuple[int, int, int], int] = {}

    for part in solids:
        c = part.get("center") or [0, 0, 0]
        s = part.get("size") or [0, 0, 0]
        cx = (_num(c, 0) + 0.5) * W
        cy = _num(c, 1) * D
        cz = _num(c, 2) * H
        hw = max(0.55, abs(_num(s, 0)) * W / 2.0)
        hd = max(0.55, abs(_num(s, 1)) * D / 2.0)
        hh = max(0.55, abs(_num(s, 2)) * H / 2.0)
        shape_low = str(part.get("shape") or "").lower()
        p = _spec_shape_p(part.get("shape"))
        try:
            radius = float(part.get("rounded") or 0)
        except Exception:
            radius = 0.0
        # 方盒类（cuboid/column/slab/cap）用圆角盒 SDF：spec 的 rounded 就是倒角格数
        box_like = any(k in shape_low for k in ("cuboid", "column", "slab", "cap", "box"))
        rr = min(radius, min(hw, hd, hh) * 0.9) if box_like else 0.0
        ci = _role_of(part)
        for z in range(max(0, int(cz - hh - 1)), min(H, int(cz + hh + 2))):
            dz = abs(z + 0.5 - cz)
            for y in range(max(0, int(cy - hd - 1)), min(D, int(cy + hd + 2))):
                dy = abs(y + 0.5 - cy)
                for x in range(max(0, int(cx - hw - 1)), min(W, int(cx + hw + 2))):
                    dx = abs(x + 0.5 - cx)
                    if rr > 0.01:
                        qx = max(dx - (hw - rr), 0.0)
                        qy = max(dy - (hd - rr), 0.0)
                        qz = max(dz - (hh - rr), 0.0)
                        inside = (qx * qx + qy * qy + qz * qz) <= rr * rr
                    else:
                        inside = (dx / hw) ** p + (dy / hd) ** p + (dz / hh) ** p <= 1.0
                    if inside:
                        vox[(x, y, z)] = ci

    # 贴片/嵌色：画在正面（y 最小）表面上
    for part in patches:
        c = part.get("center") or [0, 0, 0]
        s = part.get("size") or [0, 0, 0]
        cx = (_num(c, 0) + 0.5) * W
        cz = _num(c, 2) * H
        hw = max(0.5, abs(_num(s, 0)) * W / 2.0)
        hh = max(0.5, abs(_num(s, 2)) * H / 2.0)
        p = _spec_shape_p(part.get("shape"), 2.0)
        ci = _role_of(part)
        for z in range(max(0, int(cz - hh - 1)), min(H, int(cz + hh + 2))):
            dz = abs(z + 0.5 - cz) / hh
            for x in range(max(0, int(cx - hw - 1)), min(W, int(cx + hw + 2))):
                dx = abs(x + 0.5 - cx) / hw
                if dx ** p + dz ** p > 1.0:
                    continue
                ys = [yy for (xx, yy, zz) in vox if xx == x and zz == z]
                if ys:
                    vox[(x, min(ys), z)] = ci

    if not vox:
        raise Step1Error("按 AI 部件规格没有生成任何体块（parts 全为空）")

    # 补小凹坑（≥5 邻域被占的孔）
    for _ in range(2):
        add = {}
        for (x, y, z) in list(vox):
            for d in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)):
                n = (x + d[0], y + d[1], z + d[2])
                if n in vox or n in add:
                    continue
                votes = {}
                for e in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)):
                    v = vox.get((n[0] + e[0], n[1] + e[1], n[2] + e[2]))
                    if v is not None:
                        votes[v] = votes.get(v, 0) + 1
                if sum(votes.values()) >= 5:
                    add[n] = max(votes, key=votes.get)
        if not add:
            break
        vox.update(add)

    # 连通性：保留最大块，其余用最短直线桥接到主体（耳朵/前肢挂在头上）
    def _components():
        seen = set()
        comps = []
        for cell in vox:
            if cell in seen:
                continue
            stack = [cell]
            seen.add(cell)
            comp = []
            while stack:
                cur = stack.pop()
                comp.append(cur)
                for d in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)):
                    n = (cur[0] + d[0], cur[1] + d[1], cur[2] + d[2])
                    if n in vox and n not in seen:
                        seen.add(n)
                        stack.append(n)
            comps.append(comp)
        return comps

    comps = _components()
    bridged = 0
    if len(comps) > 1:
        comps.sort(key=len, reverse=True)
        main = set(comps[0])
        for comp in comps[1:]:
            best = None
            probe_main = list(main)[:1200]
            for a in comp[:300]:
                for b in probe_main:
                    d = abs(a[0] - b[0]) + abs(a[1] - b[1]) + abs(a[2] - b[2])
                    if best is None or d < best[0]:
                        best = (d, a, b)
            if not best:
                continue
            _d, a, b = best
            steps = max(abs(b[0] - a[0]), abs(b[1] - a[1]), abs(b[2] - a[2])) or 1
            color = vox.get(a, 0)
            for i in range(steps + 1):
                x = int(round(a[0] + (b[0] - a[0]) * i / steps))
                y = int(round(a[1] + (b[1] - a[1]) * i / steps))
                z = int(round(a[2] + (b[2] - a[2]) * i / steps))
                vox.setdefault((x, y, z), color)
                main.add((x, y, z))
            bridged += 1

    xs = [k[0] for k in vox]
    zs = [k[2] for k in vox]
    ys = [k[1] for k in vox]
    x0, y0, z0 = min(xs), min(ys), min(zs)
    vox = {(x - x0, y - y0, z - z0): c for (x, y, z), c in vox.items()}
    W2 = max(xs) - x0 + 1
    H2 = max(zs) - z0 + 1
    D2 = max(ys) - y0 + 1

    front = [[-1] * W2 for _ in range(H2)]
    for x in range(W2):
        for z in range(H2):
            ys_row = [y for (xx, y, zz) in vox if xx == x and zz == z]
            if ys_row:
                front[H2 - 1 - z][x] = int(vox[(x, min(ys_row), z)])

    log = [f"AI 部件规格建模：{W2}×{H2}×{D2}，体素 {len(vox)} 颗，"
           f"solid {len(solids)} 件 / patch {len(patches)} 件，桥接 {bridged} 处"]
    if bridged:
        warnings.append(f"部件间有 {bridged} 处原本不相连，已用最短直线补 1 格宽的桥（成品可拆的前提下）")
    parts_doc = {
        "voxels": [(x, y, z, c) for (x, y, z), c in sorted(vox.items())],
        "front": front, "used_palette": used_palette, "size": (W2, H2, D2),
        "warnings": warnings,
        "info": {"mode": "partwise", "part_height": H2, "source": "ai_voxel_spec",
                 "log_lines": log},
    }
    built = _finalize_model(parts_doc, palette, cfg, source_doc, "partwise", [], warnings)
    model = built["model"]
    model["modeling"] = {"mode": "partwise", "views": [], "grid": {"w": W2, "h": H2, "d": D2},
                         "source": "ai_voxel_spec", "part_height": H2,
                         "spec_parts": len(raw_parts)}
    model["stats"]["model_mode"] = "partwise"
    model["stats"]["model_template"] = "ai_voxel_spec"
    return built


def build_model_partwise(project_dir: Path, settings: dict, palette: dict,
                         analysis: dict, source_doc: dict,
                         warnings: list[str]) -> dict:
    """部件化搭模：从分析 JSON + 参考成品图比例生成“拼豆摆件”体素模型。"""
    if str(settings.get("model_mode") or "") == "spec":
        return _build_from_voxel_spec(project_dir, settings, palette, analysis,
                                      source_doc, warnings)
    cfg = normalize_settings(settings)
    colors = list(palette.get("colors") or [])
    if not colors:
        raise Step1Error("部件化建模需要 MARD 色号表")
    meta = _read_project_meta(project_dir)
    has_ref = bool(((meta.get("sources") or {}).get("reference") or {}).get("file"))
    ref_analysis = analysis.get("toy_reference") if isinstance(analysis.get("toy_reference"), dict) else {}
    if (has_ref or ref_analysis.get("found")) and _is_rabbit_like(analysis) and _load_toy_template():
        try:
            return _build_from_toy_template(project_dir, settings, palette, analysis,
                                            source_doc, warnings)
        except Exception as e:
            warnings.append(f"参考成品模板不可用（{type(e).__name__}: {e}），改用通用部件建模")
    H = max(10, min(int(settings.get("part_height") or 16), int(cfg["max_grid"])))
    ref = analysis.get("toy_reference") if isinstance(analysis.get("toy_reference"), dict) else {}
    grid = ref.get("grid_scale") if isinstance(ref.get("grid_scale"), dict) else {}
    try:
        ref_w = float(grid.get("width_cells") or 0)
        ref_h = float(grid.get("height_cells") or 0)
    except Exception:
        ref_w = ref_h = 0.0
    if ref_w > 0 and ref_h > 0:
        W = max(6, int(round(H * ref_w / ref_h)))
        D = max(6, int(round(W * 0.92)))
    else:
        W = max(6, int(round(H * 0.92)))
        D = max(6, int(round(H * 0.84)))
    W = min(W, int(cfg["max_grid"]))
    D = min(D, int(cfg["max_grid"]))
    head_ratio = ref.get("head_ratio")
    try:
        head_ratio = float(head_ratio)
    except Exception:
        head_ratio = 0.66
    head_ratio = max(0.46, min(0.72, head_ratio))
    body_ratio = max(0.28, min(0.52, float((analysis.get("proportions") or {}).get("body_ratio") or 0.48)))

    # 颜色角色：主体/浅色/深色眼/耳部/鼻口
    def _lum(hx: str) -> float:
        r, g, b = _hex_rgb(hx)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    pal = [x for x in (analysis.get("palette") or []) if isinstance(x, dict) and x.get("hex")]
    if not pal:
        pal = [{"role": "main", "hex": "#B7834D"}, {"role": "ear", "hex": "#95643E"},
               {"role": "light", "hex": "#E8D9BA"}, {"role": "eye", "hex": "#211A17"},
               {"role": "nose", "hex": "#654633"}]
    main_hx = str(pal[0]["hex"])
    light_hx = max(pal, key=lambda x: _lum(str(x["hex"])))["hex"]
    dark_hx = min(pal, key=lambda x: _lum(str(x["hex"])))["hex"]
    ear_hx = str(pal[1]["hex"]) if len(pal) > 1 else main_hx
    nose_hx = str(pal[2]["hex"]) if len(pal) > 2 else dark_hx
    role_codes = {"main": _nearest_palette_index(main_hx, colors),
                  "light": _nearest_palette_index(light_hx, colors),
                  "ear": _nearest_palette_index(ear_hx, colors),
                  "eye": _nearest_palette_index(dark_hx, colors),
                  "nose": _nearest_palette_index(nose_hx, colors)}
    used_idx: list[int] = []
    for k in ("main", "ear", "light", "eye", "nose"):
        i = role_codes[k]
        if i not in used_idx:
            used_idx.append(i)
    remap = {old: new for new, old in enumerate(used_idx)}
    ci = {role: remap[role_codes[role]] for role in role_codes}
    used_palette = [dict(colors[i]) for i in used_idx]

    vox: dict[tuple[int, int, int], int] = {}
    cx = (W - 1) // 2

    def put(x, y, z, color):
        if 0 <= x < W and 0 <= y < D and 0 <= z < H:
            vox[(x, y, z)] = color

    def ring(z, rx, y0, y1, color):
        """在高度 z 画一层圆角矩形环（rx 为半宽，y0..y1 为前后范围，0=前）。"""
        for x in range(W):
            dx = abs(x - cx) / max(0.6, rx)
            if dx > 1.0:
                continue
            # 圆角：越靠外侧前后收一点
            shrink = int(round((dx ** 3) * max(0.0, (y1 - y0) * 0.10)))
            for y in range(max(0, int(y0) + shrink), min(D - 1, int(y1) - shrink) + 1):
                put(x, y, z, color)

    def _profile_at(profile, t):
        t = max(0.0, min(1.0, t))
        lo, hi = profile[0], profile[-1]
        for i in range(len(profile) - 1):
            if profile[i][0] <= t <= profile[i + 1][0]:
                lo, hi = profile[i], profile[i + 1]
                break
        k = 0.0 if hi[0] <= lo[0] else (t - lo[0]) / (hi[0] - lo[0])
        return (lo[1] + (hi[1] - lo[1]) * k,
                lo[2] + (hi[2] - lo[2]) * k,
                lo[3] + (hi[3] - lo[3]) * k)

    # 身体：矮胖坐姿；参考成品摆件的身体只占下半部
    body_top = max(3, int(round(H * 0.48)))
    body_profile = [
        (0.00, 0.18, 0.46, 0.84), (0.10, 0.25, 0.38, 0.88),
        (0.22, 0.29, 0.30, 0.90), (0.36, 0.31, 0.27, 0.91),
        (0.50, 0.30, 0.28, 0.91), (0.65, 0.28, 0.30, 0.90),
        (0.80, 0.25, 0.33, 0.88), (1.00, 0.20, 0.38, 0.84),
    ]
    for z in range(0, body_top + 1):
        t = z / float(max(1, body_top))
        rfrac, y0f, y1f = _profile_at(body_profile, t)
        ring(z, W * rfrac * 0.78, D * y0f, D * y1f, ci["main"])
    # 后腿/臀部体块（两侧各一）
    for side in (-1, 1):
        for z in range(0, max(2, int(H * 0.18))):
            for x in range(cx + side * int(W * 0.16), cx + side * int(W * 0.34) + side, side):
                for y in range(int(D * 0.34), int(D * 0.86)):
                    put(x, y, z, ci["main"])
    # 头：占比更大、脸颊宽、额头圆；底边与身体重叠
    head_bottom = max(2, int(round(H * (1.0 - head_ratio))))
    head_top = H - 1
    head_profile = [
        (0.00, 0.14, 0.34, 0.62), (0.08, 0.24, 0.24, 0.68),
        (0.18, 0.32, 0.14, 0.73), (0.30, 0.38, 0.09, 0.76),
        (0.44, 0.41, 0.07, 0.78), (0.58, 0.42, 0.06, 0.78),
        (0.72, 0.41, 0.07, 0.78), (0.84, 0.38, 0.10, 0.77),
        (0.94, 0.32, 0.16, 0.74), (1.00, 0.22, 0.24, 0.68),
    ]
    for z in range(head_bottom, head_top + 1):
        t = (z - head_bottom) / float(max(1, head_top - head_bottom))
        rfrac, y0f, y1f = _profile_at(head_profile, t)
        ring(z, W * rfrac * 0.96, D * y0f, D * y1f, ci["main"])

    # 耳片：垂耳默认——从头顶两侧向下垂，2 格厚，外侧深色；立耳则向上
    subject_text = " ".join(str(analysis.get(k) or "") for k in ("subject_name", "subject_description", "notes"))
    parts_text = json.dumps(analysis.get("parts") or [], ensure_ascii=False)
    ear_style = str(ref.get("ear_style") or "").lower()
    lop = ("垂耳" in subject_text or "垂耳" in parts_text or "lop" in subject_text.lower()
           or "hanging" in ear_style or "lop" in ear_style or not ear_style)
    if lop:
        ear_z0 = max(2, int(round(H * 0.18)))
        ear_z1 = int(round(H * 0.88))
        for side in (-1, 1):
            z0 = ear_z0 + (0 if side < 0 else 1)
            z1 = ear_z1 - (0 if side < 0 else 1)
            for z in range(z0, z1 + 1):
                # 头在该高度的外沿
                t = max(0.0, min(1.0, (z - head_bottom) / float(max(1, head_top - head_bottom))))
                hx = _profile_at(head_profile, t)[0] * W
                base = int(round(cx + side * (hx + 0.2)))
                for k in range(0, 2):
                    x = base + side * k
                    # 耳朵前缘贴脸颊，后缘略向后；两列深色耳片
                    y0 = int(round(D * (0.16 + 0.04 * k)))
                    y1 = int(round(D * (0.58 + 0.05 * k)))
                    for y in range(max(0, y0), min(D - 1, y1) + 1):
                        put(x, y, z, ci["ear"])
    else:
        for side in (-1, 1):
            base = cx + side * int(W * 0.26)
            for z in range(head_top + 1, min(H, head_top + max(3, int(H * 0.22))) + 1):
                for x in range(base - 1, base + 2):
                    for y in range(int(D * 0.28), int(D * 0.58)):
                        put(x, y, z, ci["ear"])

    def face_cells(z):
        out = []
        for x in range(W):
            ys = [y for (xx, y, zz) in vox if xx == x and zz == z]
            if ys:
                out.append((x, min(ys)))
        return out

    # 口鼻/脸颊：只在脸下半部做小面积浅色块，不额外突出（兔子不是狗）
    cheek_z0 = head_bottom + max(1, int((head_top - head_bottom) * 0.20))
    cheek_z1 = head_bottom + max(2, int((head_top - head_bottom) * 0.40))
    for z in range(cheek_z0, cheek_z1 + 1):
        for x, y in face_cells(z):
            # 小面积浅色口鼻（中央 3 格左右），两侧保留主色脸颊
            if abs(x - cx) <= max(1, int(round(W * 0.13))):
                put(x, y, z, ci["light"])
    # 下巴/胸前浅色过渡（小面积，不横贯整张脸）
    for z in range(max(1, body_top - 2), body_top + 1):
        for x, y in face_cells(z):
            if abs(x - cx) <= max(1, int(round(W * 0.11))):
                put(x, y, z, ci["light"] if z >= body_top - 1 else ci["light"])
    # 眼睛：偏下、2 宽 × 2 高，左右对称
    eye_z = cheek_z1
    eye_dx = max(2, int(round(W * 0.21)))
    for side in (-1, 1):
        for dx in range(0, 2):
            for dz in range(0, 2):
                x, z = cx + side * eye_dx + side * dx, eye_z + dz
                ys = [y for (xx, y, zz) in vox if xx == x and zz == z]
                if ys:
                    put(x, min(ys), z, ci["eye"])
    # 鼻子：中央 2 格，位于脸颊浅色带上缘
    nose_z = cheek_z0 - 1
    for dx in (-1, 0, 1):
        ys = [y for (xx, y, zz) in vox if xx == cx + dx and zz == nose_z]
        if ys:
            put(cx + dx, min(ys), nose_z, ci["nose"])
    # 小嘴：鼻下 1 格
    for dx in (-1, 0, 1):
        z = nose_z - 1
        ys = [y for (xx, y, zz) in vox if xx == cx + dx and zz == z]
        if ys:
            put(cx + dx, min(ys), z, ci["nose"])
    # 前足：坐姿时露在腹前，必须与身体/腿块相连（不留悬空）
    paw_z0, paw_z1 = 0, max(1, int(H * 0.12))
    for side in (-1, 1):
        x_center = cx + side * max(2, int(round(W * 0.17)))
        for dx in range(0, max(2, int(round(W * 0.13))) + 1):
            x = x_center + side * dx
            for z in range(paw_z0, paw_z1 + 1):
                for y in range(0, max(3, int(round(D * 0.30))) + 1):
                    put(x, y, z, ci["light"])
    # 尾巴：后下方浅色小团
    tail_z = max(1, int(round(H * 0.12)))
    for dx in (-1, 0, 1):
        for dy in (0, 1):
            for dz in (0, 1):
                put(cx + dx, D - 1 - dy, tail_z + dz, ci["light"])

    if not vox:
        raise Step1Error("部件化建模没有生成体素")
    # 前视投影（最前颜色）
    front = [[-1] * W for _ in range(H)]
    for x in range(W):
        for z in range(H):
            ys = [y for (xx, y, zz) in vox if xx == x and zz == z]
            if ys:
                front[H - 1 - z][x] = int(vox[(x, min(ys), z)])
    # 包围盒裁到实际内容（可能耳朵超出边界）
    xs = [k[0] for k in vox]
    ys = [k[1] for k in vox]
    zs = [k[2] for k in vox]
    x0, y0, z0 = min(xs), min(ys), min(zs)
    x1, y1, z1 = max(xs), max(ys), max(zs)
    W2, D2, H2 = x1 - x0 + 1, y1 - y0 + 1, z1 - z0 + 1
    vox = {(x - x0, y - y0, z - z0): c for (x, y, z), c in vox.items()}
    front2 = [[-1] * W2 for _ in range(H2)]
    for z in range(H2):
        for x in range(W2):
            front2[H2 - 1 - z][x] = front[H - 1 - (z + z0)][x + x0]
    parts = {
        "voxels": [(x, y, z, c) for (x, y, z), c in sorted(vox.items())],
        "front": front2,
        "used_palette": used_palette,
        "size": (W2, H2, D2),
        "warnings": warnings,
        "info": {"mode": "partwise", "part_height": H2, "ear_style": "lop" if lop else "upright",
                 "source": "ai_analysis", "log_lines": [
                     f"部件化建模：目标高度 {H} → 实际 {W2}×{H2}×{D2}，体素 {len(vox)} 颗",
                     f"主体：{analysis.get('subject_name')}；耳型：{'垂耳' if lop else '立耳'}；"
                     f"参考成品图：{'有' if ref.get('found') else '无'}",
                 ]},
    }
    built = _finalize_model(parts, palette, cfg, source_doc, "partwise", [], warnings)
    model = built["model"]
    model["modeling"] = {"mode": "partwise", "views": [], "grid": {"w": W2, "h": H2, "d": D2},
                         "source": "ai_analysis", "part_height": H2,
                         "ear_style": "lop" if lop else "upright"}
    model["stats"]["model_mode"] = "partwise"
    return built


# ═══════════════════════════════════════════════════════ 对外构建入口 ══
def build_model(source_path: Path, palette: dict, settings: dict | None = None,
                sources_doc: dict | None = None) -> dict:
    """纯函数：单图原图 + 色号表 + 设置 → ``{"model","warnings","info"}``（浮雕模式）。"""
    cfg = normalize_settings(settings)
    source_path = Path(source_path)
    if not source_path.is_file():
        raise Step1Error(f"缺少原图：{source_path.name}")
    parts = _build_single_parts(source_path, palette, cfg)
    source_doc = {
        "image": source_path.name,
        "cropped": dict(parts["info"].get("cropped_source") or {"x": 0, "y": 0, "w": 1, "h": 1}),
        "views": dict(sources_doc or {"front": source_path.name}),
    }
    warnings = list(parts["warnings"])
    built = _finalize_model(parts, palette, cfg, source_doc, "single", ["front"], warnings)
    return built


def build_model_multi_view(views: dict, palette: dict, settings: dict | None = None,
                           sources_doc: dict | None = None) -> dict:
    """纯函数：任意面多视图（≤6 视图）+ 色号表 + 设置 → model dict。

    ``views`` 形如 ``{"front": Path, "left": Path, ...}``（front/back/left/right/top/bottom）。
    视觉外壳交集退化时会自动回退单图浮雕（model.modeling.mode="single"，warnings 说明原因）。
    """
    cfg = normalize_settings(settings)
    normalized: dict[str, Path] = {}
    if isinstance(views, dict):
        for role in MULTI_VIEW_ROLES:
            v = views.get(role)
            if v is None:
                continue
            vp = Path(v)
            if vp.is_file():
                normalized[role] = vp
    if not normalized:
        raise Step1Error("多视图模式没有可用视图文件（front/back/left/right/top/bottom 至少 1 张）")
    parts = _build_multi_parts(normalized, palette, cfg)
    anchor_role = parts["views_used"][0]
    anchor_path = normalized[anchor_role]
    cropped = dict(parts["info"].get("front_cropped")
                   or parts["info"].get("cropped_source")
                   or {"x": 0, "y": 0, "w": 1, "h": 1})
    views_doc = dict(sources_doc or {r: normalized[r].name for r in parts["views_used"]})
    source_doc = {"image": anchor_path.name, "cropped": cropped, "views": views_doc}
    warnings = list(parts["warnings"])
    return _finalize_model(parts, palette, cfg, source_doc,
                           parts["modeling_mode"], parts["views_used"], warnings)


def build_model_three_view(front_path: Path, right_path: Path | None,
                           top_path: Path | None, palette: dict,
                           settings: dict | None = None,
                           sources_doc: dict | None = None) -> dict:
    """纯函数：三视图（front 必有，right/top 可空）+ 色号表 + 设置 → model dict。

    交集退化时会自动回退单图浮雕（model.modeling.mode="single"，warnings 说明原因）。
    """
    cfg = normalize_settings(settings)
    front_path = Path(front_path)
    if not front_path.is_file():
        raise Step1Error(f"缺少正面原图：{front_path.name}")
    right = Path(right_path) if right_path is not None else None
    top = Path(top_path) if top_path is not None else None
    if right is not None and not right.is_file():
        right = None
    if top is not None and not top.is_file():
        top = None
    parts = _build_three_parts(front_path, right, top, palette, cfg)
    cropped = dict(parts["info"].get("front_cropped")
                   or parts["info"].get("cropped_source")
                   or {"x": 0, "y": 0, "w": 1, "h": 1})
    views_doc = dict(sources_doc or {})
    if not views_doc:
        views_doc = {"front": front_path.name}
        if right is not None:
            views_doc["right"] = right.name
        if top is not None:
            views_doc["top"] = top.name
    source_doc = {"image": front_path.name, "cropped": cropped, "views": views_doc}
    warnings = list(parts["warnings"])
    built = _finalize_model(parts, palette, cfg, source_doc,
                            parts["modeling_mode"], parts["views_used"], warnings)
    return built


# ═══════════════════════════════════════════════════════ 写盘小工具 ══
def _write_json_atomic(path: Path, data) -> int:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as f:
        f.write(raw)
    os.replace(tmp, path)
    return len(raw)


def _write_json_pretty(path: Path, data) -> int:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as f:
        f.write(raw)
    os.replace(tmp, path)
    return len(raw)


class _StepLogger:
    """step2.log 写入器：ISO 本地时间戳，异常时附完整 traceback。"""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.lines: list[str] = []
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text("", encoding="utf-8")
        except OSError:
            pass

    @staticmethod
    def _ts() -> str:
        return datetime.now().astimezone().isoformat(timespec="seconds")

    def _append(self, text: str) -> None:
        self.lines.append(text)
        try:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(text + "\n")
        except OSError:
            pass

    def log(self, msg: str) -> None:
        self._append(f"[{self._ts()}] {msg}")

    def warn(self, msg: str) -> None:
        self._append(f"[{self._ts()}] WARN {msg}")

    def error(self, msg: str) -> None:
        self._append(f"[{self._ts()}] ERROR {msg}")

    def flush(self) -> None:
        try:
            with open(self.path, "w", encoding="utf-8") as f:
                f.write("\n".join(self.lines) + ("\n" if self.lines else ""))
        except OSError:
            pass


# ═══════════════════════════════════════════════════════ 步骤入口 ══
def run_step2(project_dir: Path, settings: dict) -> dict:
    """CONTRACT §4 步骤2入口：读步骤1 AI 六视图或用户上传视图 + palette，写 step2/ 产物。

    * 成功：``{"ok": True, "artifacts": {model/front/vox/stats}, "stats": {...}, "warnings": []}``
    * 失败：``{"ok": False, "error": "..."}``（完整 traceback 写 step2/step2.log，不 raise）
    """
    project_dir = Path(project_dir)
    t0 = time.perf_counter()
    step_dir = project_dir / "step2"
    logger = _StepLogger(step_dir / "step2.log")
    try:
        if not project_dir.is_dir():
            raise Step1Error(f"项目目录不存在：{project_dir}")
        src = resolve_sources(project_dir)
        front = src["front"]
        cfg = normalize_settings(settings)
        views_available = [r for r in MULTI_VIEW_ROLES if src.get(r)]
        extra_roles = [r for r in views_available if r not in THREE_VIEW_ROLES]
        side_views = [r for r in ("right", "top") if src.get(r)]
        # multi_view：显式模式；auto 且出现非 right/top 角色（back/left/bottom）或 ≥4 视图
        use_multi = cfg["views_mode"] == "multi_view" or (
            cfg["views_mode"] == "auto" and (bool(extra_roles) or len(views_available) >= 4)
        )
        use_three = (not use_multi) and cfg["views_mode"] != "single" and bool(side_views)
        if not views_available:
            raise Step1Error(
                "缺少原图：至少需要 1 张视图（front/back/left/right/top/bottom，"
                "正面 source_front.png/source.png 为默认；请先上传）"
            )
        if front is None and not use_multi:
            raise Step1Error(
                "缺少原图 source_front.png/source.png（正面必填，请先上传正面原图）"
            )
        anchor_role = front is not None and "front" or views_available[0]
        anchor_path = src.get(anchor_role)
        palette, pal_warnings = palette_mod.resolve_palette(project_dir)
        warnings = list(src["warnings"]) + list(pal_warnings)

        logger.log("step2 开始")
        logger.log(f"项目：{project_dir.name}")
        logger.log("视图来源：" + json.dumps(src["files"], ensure_ascii=False))
        logger.log(f"色号表：{palette['name']}（{len(palette['colors'])} 色，{palette['file']}）")
        logger.log("设置：" + json.dumps(cfg, ensure_ascii=False, sort_keys=True))
        # 步骤2B：优先部件化建模（步骤1 有 parts 分析时）；失败再回退六视图/单图
        analysis = _read_ai_analysis(project_dir)
        model_mode = str(settings.get("model_mode") or "auto")
        part_built = None
        if model_mode in ("auto", "part", "spec"):
            if analysis and (analysis.get("parts") or analysis.get("voxel_spec")):
                try:
                    part_built = build_model_partwise(
                        project_dir, settings, palette, analysis,
                        {"image": src["files"].get("front", ""), "views": dict(src["files"])},
                        warnings)
                    warnings.extend(part_built.get("warnings") or [])
                    warnings = [w for w in warnings if "使用步骤1 AI 生成的六视图" not in str(w)]
                    _src = (part_built.get("model", {}).get("modeling") or {}).get("source")
                    warnings.append("建模图源：步骤1 AI 主体分析" + (
                        " + 参考成品摆件模板" if _src == "toy_reference_template"
                        else ("（按 AI 部件规格）" if _src == "ai_voxel_spec" else "（部件化）")))
                    logger.log("建模模式：partwise（按步骤1部件分析"
                               + ("+ AI 部件规格" if _src == "ai_voxel_spec" else " + 参考成品图比例") + "搭模）")
                except Exception as e:
                    warnings.append(f"部件化建模失败（{type(e).__name__}: {e}），回退六视图/单图")
                    logger.warn(f"partwise failed: {type(e).__name__}: {e}")
            elif model_mode == "part":
                warnings.append("model_mode=part，但步骤1没有部件分析，回退六视图/单图")
        if part_built is None:
            mode_text = "multi_view（任意面多视图视觉外壳）" if use_multi else (
                "three_view（三视图交集）" if use_three else "single（单图浮雕）")
            logger.log(f"建模模式：{mode_text}；views_mode={cfg['views_mode']}，可用视图={views_available}")
        if cfg["views_mode"] == "three_view" and not side_views:
            warnings.append("views_mode=three_view 但只上传了正面图，已按单图浮雕模式运行")
        if use_three and extra_roles:
            warnings.append(
                f"views_mode=three_view：已忽略非三视图角色 {extra_roles}（只使用 front/right/top）")
        if cfg["views_mode"] == "single" and views_available != ["front"]:
            warnings.append(f"views_mode=single：忽略 {'/'.join(views_available)} 中的非正面视图，仅用正面图浮雕")
        if use_multi and len(views_available) < 2:
            warnings.append("multi_view：只有 1 张视图，立体形状无法推断，已回退单图浮雕")

        if part_built is not None:
            built = part_built
        elif use_multi:
            built = build_model_multi_view(
                {r: src[r] for r in views_available}, palette, cfg,
                sources_doc=src["files"],
            )
        elif use_three:
            built = build_model_three_view(
                front, src.get("right"), src.get("top"), palette, cfg,
                sources_doc=src["files"],
            )
        else:
            built = build_model(anchor_path, palette, cfg, sources_doc=src["files"])
        model = built["model"]
        info = built["info"]
        warnings.extend(built["warnings"])
        warnings = [w for w in warnings if "使用步骤1 AI 生成的六视图" not in str(w)]
        warnings = list(dict.fromkeys(warnings))  # 去重但保序
        model["warnings"] = list(warnings)

        # ── 落盘：model.json / front.png / model.vox / stats.json ──
        model_bytes = _write_json_atomic(step_dir / "model.json", model)

        front_png = step_dir / "front.png"
        front_px = imageio.render_front_png(front_png, model["front"], model["palette"])

        # MagicaVoxel v150 是 Z-up：SIZE=(w, d, h)，体素坐标与世界坐标一致 (x,y,z)，
        # 颜色索引从 1 开始。与 tools/connectors/vengi.py 的约定一致（voxconvert 实测）。
        vox_size = (model["size"]["w"], model["size"]["d"], model["size"]["h"])
        mv_voxels = [(v[0], v[1], v[2], v[3] + 1) for v in model["voxels"]]
        mv_palette = [palette_mod.hex_to_rgb(c["hex"]) for c in model["palette"]]
        vox_info = vox.write_vox(step_dir / "model.vox", vox_size, mv_voxels, mv_palette)

        stats_doc = {
            "version": MODEL_VERSION,
            "size": model["size"],
            "axis": model["axis"],
            **model["stats"],
        }
        _write_json_pretty(step_dir / "stats.json", stats_doc)

        duration_ms = int((time.perf_counter() - t0) * 1000)
        for line in info.get("log_lines") or []:
            logger.log(line)
        if info.get("fallback_from_three_view"):
            logger.warn(f"三视图回退单图：{info['fallback_from_three_view']}")
        logger.log(
            f"产物：modeling={model['modeling']['mode']} size={model['size']} "
            f"体素={model['stats']['beads_total']} 色数={model['stats']['colors_used']}"
        )
        for c in model["stats"]["by_color"]:
            logger.log(f"  色号 {c['code']} {c['hex']}：{c['count']} 颗")
        logger.log(
            f"产物：model.json {model_bytes}B、front.png {front_px[0]}×{front_px[1]}px、"
            f"model.vox {vox_info['bytes']}B（{vox_info['voxels']} 体素 / {vox_info['colors']} 色）"
        )
        for w in warnings:
            logger.warn(w)
        logger.log(f"完成，用时 {duration_ms}ms")
        logger.flush()

        return {
            "ok": True,
            "artifacts": {
                "model": "step2/model.json",
                "front": "step2/front.png",
                "vox": "step2/model.vox",
                "stats": "step2/stats.json",
            },
            "stats": model["stats"],
            "warnings": warnings,
        }
    except (Step1Error, imageio.ImageLoadError, imageio.EmptyContentError,
            palette_mod.PaletteError) as e:
        err = str(e)
        logger.error(f"可预期错误：{err}")
        logger.log(traceback.format_exc())
        logger.log(f"失败，用时 {int((time.perf_counter() - t0) * 1000)}ms")
        logger.flush()
        return {"ok": False, "error": err}
    except Exception as e:  # noqa: BLE001 - 步骤入口不得 raise 到 HTTP 层
        err = f"{type(e).__name__}: {e}"
        logger.error("未预期异常：\n" + traceback.format_exc())
        logger.log(f"失败，用时 {int((time.perf_counter() - t0) * 1000)}ms")
        logger.flush()
        return {"ok": False, "error": err}


__all__ = [
    "AXIS",
    "DEFAULT_SETTINGS",
    "MODEL_VERSION",
    "Step1Error",
    "THREE_VIEW_D_MAX",
    "THREE_VIEW_MIN_KEEP_RATIO",
    "THREE_VIEW_OCCUPANCY_THRESHOLD",
    "MULTI_VIEW_ROLES",
    "THREE_VIEW_ROLES",
    "VIEW_ROLES",
    "build_model",
    "build_model_multi_view",
    "build_model_three_view",
    "depth_profile",
    "distance_to_background",
    "dominant_color_map",
    "normalize_settings",
    "resolve_sources",
    "run_step2",
]


# 兼容旧调用名（历史脚本/旧代码）
def run_step1(project_dir, settings: dict = None):
    return run_step2(project_dir, settings)
