#!/usr/bin/env python3
"""图像 IO：读图/EXIF 转正 → 背景去除 → 剪裁 → 面积加权降采样到整数格 → 格稿 PNG。

只依赖 Pillow + numpy。所有结果确定性（同一输入同一输出）。
坐标约定：数组下标 ``[y, x]``（行、列），原点在左上角；**不在这里做世界坐标变换**。
"""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageOps

# 项目里的原图命名：source.<ext>（main.py 上传时写这个）
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif")

# 超过这个像素量先等比缩小再分析（避免 4K+ 大图占用过多内存/时间；不影响整数格结果）
MAX_ANALYSIS_PIXELS = 8_000_000

# 一个输出格被前景覆盖多少面积才算“占用”。0.30 能保住 1 格宽的细线/飘带。
OCCUPANCY_THRESHOLD = 0.30

# 背景自动检测时，从图像四边取的采样环宽度（像素）
_BORDER_RING = 2

# alpha 模式下低于该值的像素视为完全背景
_ALPHA_BG_THRESHOLD = 128


class ImageLoadError(Exception):
    """原图无法读取/无法识别。"""


class EmptyContentError(Exception):
    """背景去除/剪裁后没有可建模内容。"""


# ═══════════════════════════════════════════════════════════ 读图与预处理 ══
def find_source_file(project_dir: Path) -> Path | None:
    """在项目目录里找上传的原图 ``source.<ext>``（不区分大小写）。"""
    project_dir = Path(project_dir)
    if not project_dir.is_dir():
        return None
    for ext in IMAGE_EXTS:
        p = project_dir / f"source{ext}"
        if p.is_file():
            return p
    for p in sorted(project_dir.iterdir(), key=lambda q: q.name.lower()):
        if p.is_file() and p.stem.lower() == "source" and p.suffix.lower() in IMAGE_EXTS:
            return p
    return None


def load_image(path: Path) -> dict:
    """读取图片并按 EXIF 转正；返回统一 RGBA 结构。

    返回dict::

        {"rgb": np.uint8(H,W,3), "alpha": np.uint8(H,W), "has_alpha": bool,
         "work_size": (w,h), "orig_size": (w,h), "work_scale": float,
         "format": "PNG", "warnings": [...]}

    ``work_scale = work_w / orig_w``：分析用的工作图相对原图的缩放（<=1）。
    """
    path = Path(path)
    try:
        with Image.open(path) as im:
            im.load()
            fmt = im.format or path.suffix.lstrip(".").upper()
            has_alpha = (im.mode in ("RGBA", "LA", "PA", "La")) or ("transparency" in im.info)
            rgba = ImageOps.exif_transpose(im).convert("RGBA")
    except Exception as e:  # noqa: BLE001 - 转成项目自定义异常
        raise ImageLoadError(f"无法读取图片 {path.name}：{type(e).__name__}: {e}") from e

    warnings: list[str] = []
    orig_size = rgba.size
    w, h = orig_size
    if w <= 0 or h <= 0:
        raise ImageLoadError(f"图片尺寸非法：{orig_size}")
    work = rgba
    work_scale = 1.0
    if w * h > MAX_ANALYSIS_PIXELS:
        s = math.sqrt(MAX_ANALYSIS_PIXELS / float(w * h))
        nw, nh = max(1, int(round(w * s))), max(1, int(round(h * s)))
        work = rgba.resize((nw, nh), Image.LANCZOS)
        work_scale = nw / float(w)
        warnings.append(
            f"原图 {w}×{h} 超过分析上限 {MAX_ANALYSIS_PIXELS} 像素，已缩放到 {nw}×{nh} 分析（输出格数不受影响）"
        )
    arr = np.asarray(work, dtype=np.uint8)
    rgb = np.ascontiguousarray(arr[..., :3])
    alpha = np.ascontiguousarray(arr[..., 3])
    if not has_alpha and int(alpha.min()) == 255:
        alpha = np.full((rgb.shape[0], rgb.shape[1]), 255, dtype=np.uint8)
    return {
        "rgb": rgb,
        "alpha": alpha,
        "has_alpha": bool(has_alpha),
        "work_size": (rgb.shape[1], rgb.shape[0]),
        "orig_size": (w, h),
        "work_scale": work_scale,
        "format": fmt,
        "warnings": warnings,
    }


# ═══════════════════════════════════════════════════════════ 背景去除 ══
def _flood_fill(candidate: np.ndarray, seeds: list[tuple[int, int]]) -> np.ndarray:
    """对 ``candidate``（bool，True=可填充）从 ``seeds``（(x,y) 列表）做 4 邻接泛洪。

    使用扫描线算法：按行合并连续区间后压栈，复杂度约 O(区间数)；
    几十万像素的线稿/白底图通常在毫秒~几十毫秒量级。返回填充掩码。
    """
    h, w = candidate.shape
    filled = np.zeros((h, w), dtype=bool)
    if h == 0 or w == 0:
        return filled
    stack: list[tuple[int, int]] = list(seeds)

    while stack:
        x, y = stack.pop()
        if filled[y, x] or not candidate[y, x]:
            continue
        row = candidate[y]
        # 向左右扩展成整段
        x1 = x
        while x1 > 0 and row[x1 - 1] and not filled[y, x1 - 1]:
            x1 -= 1
        x2 = x
        while x2 < w - 1 and row[x2 + 1] and not filled[y, x2 + 1]:
            x2 += 1
        filled[y, x1:x2 + 1] = True
        # 相邻行里与 [x1,x2] 相交的候选段压栈
        for ny in (y - 1, y + 1):
            if ny < 0 or ny >= h:
                continue
            nrow_c = candidate[ny]
            nrow_f = filled[ny]
            seg = nrow_c[x1:x2 + 1] & ~nrow_f[x1:x2 + 1]
            if not seg.any():
                continue
            idx = np.flatnonzero(seg)
            if idx.size == 0:
                continue
            run_starts = np.concatenate(([0], np.flatnonzero(np.diff(idx) > 1) + 1))
            for pos in run_starts:
                stack.append((x1 + int(idx[int(pos)]), ny))
    return filled


def _flood_fill_from_border(candidate: np.ndarray) -> np.ndarray:
    """从图像四边对 ``candidate`` 做 4 邻接泛洪（背景检测用）。"""
    h, w = candidate.shape
    seeds: list[tuple[int, int]] = []
    for x in range(w):
        if candidate[0, x]:
            seeds.append((x, 0))
        if h > 1 and candidate[h - 1, x]:
            seeds.append((x, h - 1))
    for y in range(h):
        if candidate[y, 0]:
            seeds.append((0, y))
        if w > 1 and candidate[y, w - 1]:
            seeds.append((w - 1, y))
    return _flood_fill(candidate, seeds)


def _connected_components(mask: np.ndarray):
    """4 邻接连通分量生成器：``yield (component_mask, area, bbox)``。

    实现方式：取第一个未访问前景像素做扫描线泛洪，再从剩余像素继续；
    图像上的连通块数量通常很少，所以代价近似一次泛洪。
    """
    remaining = np.asarray(mask, dtype=bool).copy()
    h, w = remaining.shape
    while remaining.any():
        ys, xs = np.nonzero(remaining)
        seed = (int(xs[0]), int(ys[0]))
        comp = _flood_fill(remaining, [seed])
        remaining &= ~comp
        area = int(comp.sum())
        if area == 0:
            break
        cys, cxs = np.nonzero(comp)
        bbox = (int(cxs.min()), int(cys.min()), int(cxs.max()) + 1, int(cys.max()) + 1)
        yield comp, area, bbox


def cleanup_small_components(fg: np.ndarray, protect_alpha: bool = True) -> tuple[np.ndarray, list[dict], list[str]]:
    """去掉“又小又远离主体”的孤立前景块（典型：角落水印/杂点）。

    规则（确定性）：
      * 找出最大连通块作为主体，记其外接框；
      * 若存在其它连通块，且某块面积 < max(40, 1% 前景总面积)，且它的外接框与
        主体外接框（向外扩 3% 画幅）不相交 → 判为水印/杂点并删除；
      * 被删块记入返回值，调用方写 warning/日志。

    返回 ``(fg_clean, removed, warnings)``。
    """
    fg = np.asarray(fg, dtype=bool)
    total = int(fg.sum())
    warnings: list[str] = []
    removed: list[dict] = []
    if total == 0:
        return fg, removed, warnings
    comps = list(_connected_components(fg))
    if len(comps) <= 1:
        return fg, removed, warnings
    comps.sort(key=lambda c: c[1], reverse=True)
    main_mask, main_area, main_bbox = comps[0]
    h, w = fg.shape
    pad = max(4, int(round(0.03 * max(w, h))))
    mx0, my0, mx1, my1 = main_bbox
    region = (mx0 - pad, my0 - pad, mx1 + pad, my1 + pad)
    min_area = max(40, int(round(0.01 * total)))
    drop = np.zeros_like(fg)
    for comp, area, bbox in comps[1:]:
        x0, y0, x1, y1 = bbox
        intersects = not (x1 <= region[0] or x0 >= region[2] or y1 <= region[1] or y0 >= region[3])
        if area >= min_area or intersects:
            continue
        drop |= comp
        removed.append({"area": area, "bbox": [x0, y0, x1, y1]})
    if not removed:
        return fg, removed, warnings
    removed.sort(key=lambda r: r["area"], reverse=True)
    warnings.append(
        f"已去除 {len(removed)} 个疑似水印/杂点的孤立小块（共 {sum(r['area'] for r in removed)} 像素，"
        "均小于前景 1% 且位于主体范围之外）"
    )
    return fg & ~drop, removed, warnings


def _rgb_distance(rgb: np.ndarray, ref: tuple[float, float, float]) -> np.ndarray:
    """RGB 欧氏距离（0..441），float32。"""
    dr = rgb[..., 0].astype(np.float32) - float(ref[0])
    dg = rgb[..., 1].astype(np.float32) - float(ref[1])
    db = rgb[..., 2].astype(np.float32) - float(ref[2])
    return np.sqrt(dr * dr + dg * dg + db * db)


def _estimate_border_color(rgb: np.ndarray, alpha: np.ndarray) -> tuple[float, float, float]:
    """用四边采样环的中位色估计背景色（跳过全透明像素）。"""
    h, w = rgb.shape[:2]
    r = min(_BORDER_RING, max(1, min(h, w) // 8))
    parts = [rgb[:r, :, :], rgb[h - r:, :, :], rgb[:, :r, :], rgb[:, w - r:, :]]
    alphas = [alpha[:r, :], alpha[h - r:, :], alpha[:, :r], alpha[:, w - r:]]
    pixels = np.concatenate([p.reshape(-1, 3) for p in parts], axis=0)
    a = np.concatenate([q.reshape(-1) for q in alphas], axis=0)
    pixels = pixels[a >= _ALPHA_BG_THRESHOLD]
    if pixels.shape[0] == 0:
        return (255.0, 255.0, 255.0)
    med = np.median(pixels.astype(np.float32), axis=0)
    return (float(med[0]), float(med[1]), float(med[2]))


def detect_background(rgb: np.ndarray, alpha: np.ndarray, has_alpha: bool,
                      mode: str = "auto", tolerance: int = 28) -> dict:
    """背景检测。

    返回 ``{"bg": bool(H,W), "mode_used": str, "bg_color": (r,g,b)|None, "warnings": [...]}``。
    ``bg`` 为 True 表示该像素是背景（要被剔除）。

    mode:
      * ``auto``  —— 有透明通道且透明像素够多 → 用 alpha；否则从四边估计底色后泛洪；
      * ``white`` —— 泛洪匹配纯白（容差内）；
      * ``alpha`` —— 只用 alpha 通道（无 alpha 时回退 auto）；
      * ``none``  —— 只剔除全透明像素（保留白底/任何底色）。
    """
    rgb = np.asarray(rgb)
    alpha = np.asarray(alpha)
    h, w = rgb.shape[:2]
    warnings: list[str] = []
    tol = float(max(0.0, min(100.0, float(tolerance))))
    alpha_bg = alpha < _ALPHA_BG_THRESHOLD
    transparent_frac = float((alpha_bg).mean())

    if mode == "none":
        bg = (alpha < 1) if has_alpha else np.zeros((h, w), dtype=bool)
        return {"bg": bg, "mode_used": "none", "bg_color": None, "warnings": warnings}

    if mode == "alpha":
        if not has_alpha or transparent_frac < 1e-6:
            warnings.append("bg_mode=alpha 但原图没有透明背景，已回退 auto 模式")
            mode = "auto"
        else:
            return {"bg": alpha_bg, "mode_used": "alpha", "bg_color": None, "warnings": warnings}

    # auto：透明占比较高时直接信 alpha
    if mode == "auto" and has_alpha and transparent_frac >= 0.02:
        return {"bg": alpha_bg, "mode_used": "alpha(透明通道)", "bg_color": None,
                "warnings": warnings}

    if mode == "white":
        ref = (255.0, 255.0, 255.0)
        mode_used = "white"
    else:
        ref = _estimate_border_color(rgb, alpha)
        mode_used = "auto"
        # 估计色非常接近白时，明确按白底处理，结果更稳定
        if min(ref) >= 240.0:
            ref = (255.0, 255.0, 255.0)

    candidate = _rgb_distance(rgb, ref) <= tol
    # 完全透明像素永远算背景；有 alpha 时，半透明的边也可以留待覆盖率采样
    if has_alpha:
        candidate = candidate & ~alpha_bg
    flood = _flood_fill_from_border(candidate)
    bg = flood | (alpha_bg if has_alpha else False)
    if not bg.any():
        warnings.append(
            f"背景去除未命中任何像素（bg_mode={mode}，容差={tol:.0f}）；"
            "可尝试增大 bg_tolerance 或切换 bg_mode"
        )
    return {"bg": bg, "mode_used": mode_used, "bg_color": ref, "warnings": warnings}


def trim_to_content(fg: np.ndarray, trim: bool = True) -> tuple[tuple[int, int, int, int], bool]:
    """计算内容外接框 ``(x0, y0, x1, y1)``（右/下开区间）。

    返回 ``(bbox, ok)``；前景为空时 ``ok=False`` 且 bbox 为全图。
    """
    h, w = fg.shape
    if not fg.any():
        return (0, 0, w, h), False
    if not trim:
        return (0, 0, w, h), True
    cols = np.flatnonzero(fg.any(axis=0))
    rows = np.flatnonzero(fg.any(axis=1))
    if cols.size == 0 or rows.size == 0:
        return (0, 0, w, h), False
    return (int(cols[0]), int(rows[0]), int(cols[-1]) + 1, int(rows[-1]) + 1), True


def prepare_foreground(image: dict, bg_mode: str = "auto", bg_tolerance: int = 28,
                       trim: bool = True) -> dict:
    """一次完成：背景检测 → 小孤立块清理 → 剪裁到内容外接框。

    ``image`` 为 :func:`load_image` 的返回。返回dict::

        {"rgb","alpha","fg"  : 剪裁后的数组（工作分辨率）
         "bbox"              : 剪裁框 (x0,y0,x1,y1)，工作图像素
         "cropped_source"    : 同一剪裁框换算到原图像素 {"x","y","w","h"}
         "bg_mode_used","bg_color","warnings","removed_components"}

    没有可建模内容时抛 :class:`EmptyContentError`。
    """
    rgb = image["rgb"]
    alpha = image["alpha"]
    warnings = list(image.get("warnings") or [])

    bgd = detect_background(rgb, alpha, image["has_alpha"], bg_mode, bg_tolerance)
    warnings.extend(bgd.get("warnings") or [])
    fg = ~bgd["bg"]
    if bg_mode != "none":
        fg, removed, clean_warnings = cleanup_small_components(fg)
        warnings.extend(clean_warnings)
    else:
        removed = []
    bbox, ok = trim_to_content(fg, trim)
    if not ok:
        raise EmptyContentError(
            "原图去除背景后没有可建模内容；请检查 bg_mode / bg_tolerance，或改用 bg_mode=none"
        )
    x0, y0, x1, y1 = bbox
    scale = float(image.get("work_scale") or 1.0)
    cropped_source = {
        "x": int(round(x0 / scale)),
        "y": int(round(y0 / scale)),
        "w": int(round((x1 - x0) / scale)),
        "h": int(round((y1 - y0) / scale)),
    }
    return {
        "rgb": rgb[y0:y1, x0:x1],
        "alpha": alpha[y0:y1, x0:x1],
        "fg": fg[y0:y1, x0:x1],
        "bbox": bbox,
        "cropped_source": cropped_source,
        "bg_mode_used": bgd["mode_used"],
        "bg_color": bgd["bg_color"],
        "warnings": warnings,
        "removed_components": removed,
    }


# ═══════════════════════════════════════════════════════ 整数格降采样 ══
def _overlap_matrix(n_out: int, n_in: int) -> np.ndarray:
    """返回 (n_out, n_in) 的像素-格面积重叠矩阵（每行和 = n_in/n_out）。

    注意：用 float64 + ``np.einsum`` 而不是 ``@``。本机 numpy 0.2.3 / OpenBLAS
    的 float32 (s)gemm 在这台 macOS arm64 环境上会返回错误结果（实测 ones@ones
    得到 ~1e-15 而非 N），故所有矩阵乘法统一走 float64/einsum，避免依赖 BLAS。
    """
    m = np.zeros((n_out, n_in), dtype=np.float64)
    if n_out <= 0 or n_in <= 0:
        return m
    step = n_in / float(n_out)
    for i in range(n_out):
        a = i * step
        b = (i + 1) * step
        px0 = max(0, int(math.floor(a)))
        px1 = min(n_in, int(math.ceil(b)))
        for px in range(px0, px1):
            overlap = min(b, float(px + 1)) - max(a, float(px))
            if overlap > 0.0:
                m[i, px] = overlap
    return m


def downsample_to_grid(rgb: np.ndarray, alpha: np.ndarray, fg: np.ndarray,
                       grid_w: int, grid_h: int,
                       occupancy_threshold: float = OCCUPANCY_THRESHOLD) -> dict:
    """把（已剪裁的）前景图按面积加权缩到 ``grid_w × grid_h`` 整数格。

    返回dict::

        {"colors": float32(h,w,3) 每格前景代表色（空格处为 0）,
         "coverage": float32(h,w) 前景覆盖率 0..1,
         "occupied": bool(h,w) 是否占用}

    颜色 = 格内前景像素的 alpha 加权平均；覆盖 = 前景权重面积 / 格面积。
    """
    rgb = np.asarray(rgb)
    alpha = np.asarray(alpha)
    fg = np.asarray(fg).astype(bool)
    ch, cw = rgb.shape[:2]
    if cw <= 0 or ch <= 0:
        raise ValueError("剪裁后图像为空")
    grid_w = max(1, int(grid_w))
    grid_h = max(1, int(grid_h))

    gx = _overlap_matrix(grid_w, cw)   # (grid_w, cw)
    gy = _overlap_matrix(grid_h, ch)   # (grid_h, ch)

    # 前景权重：占用且不透明；半透明边缘按 alpha 加权。
    # 全部用 float64 + einsum（见 _overlap_matrix 的说明：本机 float32 gemm 不可靠）。
    weight = fg.astype(np.float64) * (alpha.astype(np.float64) / 255.0)
    gxt = np.ascontiguousarray(gx.T)
    cover = np.einsum("ab,bc,cd->ad", gy, weight, gxt, optimize=False)
    cell_area = (cw / float(grid_w)) * (ch / float(grid_h))
    coverage = np.clip(cover / cell_area, 0.0, 1.0)
    occupied = coverage >= float(occupancy_threshold)

    sums = np.empty((grid_h, grid_w, 3), dtype=np.float64)
    for c in range(3):
        channel = rgb[..., c].astype(np.float64) * weight
        sums[..., c] = np.einsum("ab,bc,cd->ad", gy, channel, gxt, optimize=False)
    safe = np.maximum(cover, 1e-9)
    colors = sums / safe[..., None]
    colors[~occupied] = 0.0
    colors = np.clip(colors, 0.0, 255.0)
    return {"colors": colors.astype(np.float32),
            "coverage": coverage.astype(np.float32),
            "occupied": occupied}


def plan_grid_size(content_w: int, content_h: int, max_grid: int) -> tuple[int, int]:
    """按最长边 = max_grid 等比规划整数格 ``(W, H)``。"""
    max_grid = int(max(1, max_grid))
    if content_w <= 0 or content_h <= 0:
        raise ValueError("内容尺寸非法")
    if content_w >= content_h:
        w = max_grid
        h = max(1, int(round(content_h * max_grid / float(content_w))))
    else:
        h = max_grid
        w = max(1, int(round(content_w * max_grid / float(content_h))))
    return max(1, min(max_grid, w)), max(1, min(max_grid, h))


# ═══════════════════════════════════════════════════════════ 格稿 PNG ══
_GRID_LINE = (198, 203, 209)
_EMPTY_FILL = (250, 250, 250)
_OUTER_LINE = (70, 74, 80)
_MARGIN = 12


def _palette_rgb(entry: dict) -> tuple[int, int, int]:
    """调色板条目 → RGB（优先 rgb 字段，否则解析 hex；与 palette.py 解耦）。"""
    rgb = entry.get("rgb")
    if isinstance(rgb, (list, tuple)) and len(rgb) >= 3:
        return tuple(max(0, min(255, int(v))) for v in rgb[:3])
    hexv = str(entry.get("hex") or "").strip().lstrip("#")
    if len(hexv) == 6:
        try:
            return (int(hexv[0:2], 16), int(hexv[2:4], 16), int(hexv[4:6], 16))
        except ValueError:
            pass
    return (200, 200, 200)


def _cell_px(grid_w: int, grid_h: int) -> int:
    """选一个让格稿大约 560–720px 的格子像素（确定性的）。"""
    longest = max(1, max(grid_w, grid_h))
    return max(10, min(28, int(round(640.0 / longest))))


def render_front_png(path: Path, front: list[list[int]], palette: list[dict],
                     cell_px: int | None = None) -> tuple[int, int]:
    """把前视格稿矩阵画成 PNG：每格色块 + 网格线，空格留白；返回 (w,h) 像素。"""
    h = len(front)
    w = len(front[0]) if h else 0
    if w <= 0 or h <= 0:
        raise ValueError("front 矩阵为空")
    px = int(cell_px) if cell_px else _cell_px(w, h)
    px = max(1, px)
    img_w = w * px + _MARGIN * 2
    img_h = h * px + _MARGIN * 2
    img = Image.new("RGB", (img_w, img_h), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    fills = [_palette_rgb(c) for c in palette]
    for r in range(h):
        row = front[r]
        y0 = _MARGIN + r * px
        for c in range(w):
            p = int(row[c])
            x0 = _MARGIN + c * px
            if 0 <= p < len(fills):
                draw.rectangle([x0, y0, x0 + px - 1, y0 + px - 1], fill=fills[p])
            else:
                draw.rectangle([x0, y0, x0 + px - 1, y0 + px - 1], fill=_EMPTY_FILL)
    # 网格线（1px，画在格子边界；空格也画）
    for c in range(1, w):
        x = _MARGIN + c * px
        draw.line([(x, _MARGIN), (x, _MARGIN + h * px)], fill=_GRID_LINE, width=1)
    for r in range(1, h):
        y = _MARGIN + r * px
        draw.line([(_MARGIN, y), (_MARGIN + w * px, y)], fill=_GRID_LINE, width=1)
    # 外框
    draw.rectangle(
        [_MARGIN, _MARGIN, _MARGIN + w * px, _MARGIN + h * px],
        outline=_OUTER_LINE, width=2,
    )
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, format="PNG", optimize=False)
    return img_w, img_h


__all__ = [
    "IMAGE_EXTS",
    "ImageLoadError",
    "MAX_ANALYSIS_PIXELS",
    "OCCUPANCY_THRESHOLD",
    "detect_background",
    "downsample_to_grid",
    "find_source_file",
    "load_image",
    "plan_grid_size",
    "render_front_png",
    "trim_to_content",
]
