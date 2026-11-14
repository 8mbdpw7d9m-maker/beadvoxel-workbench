#!/usr/bin/env python3
"""步骤1：角色原图（单图浮雕 / 三视图交集） → 整数体素 3D 模型。

接口（CONTRACT.md §4）::

    run_step1(project_dir: Path, settings: dict) -> dict
        {"ok": True, "artifacts": {...}, "stats": {...}, "warnings": [...]}
        / {"ok": False, "error": "人类可读原因"}

纯函数（便于单测）::

    build_model(source_path, palette, settings) -> {"model": {...}, "warnings": [...], "info": {...}}
        # 单图浮雕（views_mode=single / 只有正面图时）
    build_model_three_view(front, right, top, palette, settings) -> 同上
        # 三视图交集（right/top 可为 None，只传一张侧/俯视图也能跑）

产物（``<project_dir>/step1/``）：
  * ``model.json``  —— 契约 §3.4（整数体素、前视格稿、统计），确定性字节级输出；
  * ``front.png``   —— 格稿预览（每格色块 + 网格线）；
  * ``model.vox``   —— MagicaVoxel v150（SIZE/XYZI/RGBA，索引从 1 开始）；
  * ``stats.json``  —— model.stats + 尺寸/轴；
  * ``step1.log``   —— 处理日志（含异常 traceback）。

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

AXIS = {"x": "right", "y": "front→back", "z": "up"}

VIEW_ROLES = ("front", "right", "top")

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
        if settings.get("views_mode") in ("auto", "three_view", "single"):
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
    return {"front": found.get("front"), "right": found.get("right"),
            "top": found.get("top"), "files": files, "meta": meta,
            "warnings": warnings}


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
    """step1.log 写入器：ISO 本地时间戳，异常时附完整 traceback。"""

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
def run_step1(project_dir: Path, settings: dict) -> dict:
    """CONTRACT §4 步骤1入口：读项目视图来源 + palette，写 step1/ 产物。

    * 成功：``{"ok": True, "artifacts": {model/front/vox/stats}, "stats": {...}, "warnings": []}``
    * 失败：``{"ok": False, "error": "..."}``（完整 traceback 写 step1/step1.log，不 raise）
    """
    project_dir = Path(project_dir)
    t0 = time.perf_counter()
    step_dir = project_dir / "step1"
    logger = _StepLogger(step_dir / "step1.log")
    try:
        if not project_dir.is_dir():
            raise Step1Error(f"项目目录不存在：{project_dir}")
        src = resolve_sources(project_dir)
        front = src["front"]
        if front is None:
            raise Step1Error(
                "缺少原图 source_front.png/source.png（正面必填，请先上传正面原图）"
            )
        palette, pal_warnings = palette_mod.resolve_palette(project_dir)
        warnings = list(src["warnings"]) + list(pal_warnings)

        cfg = normalize_settings(settings)
        views_available = [r for r in VIEW_ROLES if src.get(r)]
        side_views = [r for r in ("right", "top") if src.get(r)]
        use_three = cfg["views_mode"] != "single" and bool(side_views)

        logger.log("step1 开始")
        logger.log(f"项目：{project_dir.name}")
        logger.log("视图来源：" + json.dumps(src["files"], ensure_ascii=False))
        logger.log(f"色号表：{palette['name']}（{len(palette['colors'])} 色，{palette['file']}）")
        logger.log("设置：" + json.dumps(cfg, ensure_ascii=False, sort_keys=True))
        logger.log(f"建模模式：{'three_view（三视图交集）' if use_three else 'single（单图浮雕）'}"
                   f"；views_mode={cfg['views_mode']}，可用视图={views_available}")
        if cfg["views_mode"] == "three_view" and not side_views:
            warnings.append("views_mode=three_view 但只上传了正面图，已按单图浮雕模式运行")
        if cfg["views_mode"] == "single" and side_views:
            warnings.append(f"views_mode=single：已忽略 {'/'.join(side_views)} 视图，仅用正面图浮雕")

        if use_three:
            built = build_model_three_view(
                front, src.get("right"), src.get("top"), palette, cfg,
                sources_doc=src["files"],
            )
        else:
            built = build_model(front, palette, cfg, sources_doc=src["files"])
        model = built["model"]
        info = built["info"]
        warnings.extend(built["warnings"])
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
                "model": "step1/model.json",
                "front": "step1/front.png",
                "vox": "step1/model.vox",
                "stats": "step1/stats.json",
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
    "VIEW_ROLES",
    "build_model",
    "build_model_three_view",
    "depth_profile",
    "distance_to_background",
    "dominant_color_map",
    "normalize_settings",
    "resolve_sources",
    "run_step1",
]
