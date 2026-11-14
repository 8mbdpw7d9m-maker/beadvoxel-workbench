#!/usr/bin/env python3
"""调色板量化：格色 → 最近色号（ΔE00）→ 近色合并 → max_colors 限色。

确定性规则（详见 docs/step1-algorithm.md 第 4 节）：

1. 每个占用格的面积加权代表色（float RGB）四舍五入到 8bit 后去重，逐色用
   CIEDE2000 找参考色号表最近色；
2. **近色合并**：只合并“非小面积特征色”的相邻色对，阈值 ``merge_delta``；
   合并方向为大面积色留下、小面积色并入；同面积时保留调色板下标小者。
3. **max_colors 限色**：保留评分最高的 ``max_colors`` 种色，其余并入最近保留色。
   评分 = ``log1p(count) + 2·特征色 + 1.5·主色``：
     * 特征色 = 面积 ≤ max(3, 2%占用格) 且与 4 邻格最大 ΔE00 ≥ 20（眼睛、发夹等
       小面积高对比元素，不允许被“淹没”）；
     * 主色 = 面积 ≥ 8% 占用格（大面积色，优先保留）。
   被强制并入的颜色若 ΔE00 较大（>15），会写 warning 提示视觉偏差。
4. 最终只保留用到的色号，按 ``(-count, 原调色板下标)`` 重新编号（0 起）。
"""
from __future__ import annotations

import math

import numpy as np

from .palette import delta_e00, nearest_palette_index, palette_to_lab, srgb_to_lab

# 小面积特征判定
FEATURE_MAX_FRACTION = 0.02      # 占用量 ≤ max(3, 2% 占用格)
FEATURE_MIN_CONTRAST = 20.0      # 与 4 邻格最大 ΔE00 ≥ 20
# 主色判定
MAJOR_COVERAGE = 0.08            # 面积占比 ≥ 8%
# 被 max_colors 强制并入时，ΔE00 超过该值记 warning
FORCED_MERGE_WARN_DELTA = 15.0


def _round_colors(colors: np.ndarray) -> np.ndarray:
    """float 格色四舍五入到整 8bit RGB（确定性的颜色去重键）。"""
    return np.clip(np.rint(np.asarray(colors, dtype=np.float64)), 0, 255)


def map_to_palette(colors: np.ndarray, occupied: np.ndarray, palette_lab: np.ndarray) -> dict:
    """把每格代表色映射到调色板最近色（ΔE00 最近邻）。

    返回 ``{"index": int16(H,W) 空格=-1, "dist": float32(H,W) 最近 ΔE00,
    "unique_colors": int}``。
    """
    colors = np.asarray(colors, dtype=np.float64)
    occupied = np.asarray(occupied, dtype=bool)
    h, w = occupied.shape
    index = np.full((h, w), -1, dtype=np.int16)
    dist = np.zeros((h, w), dtype=np.float32)
    if not occupied.any():
        return {"index": index, "dist": dist, "unique_colors": 0}
    cell_colors = _round_colors(colors[occupied])
    unique, inverse = np.unique(cell_colors, axis=0, return_inverse=True)
    unique_lab = srgb_to_lab(unique)
    nearest, nearest_dist = nearest_palette_index(unique_lab, palette_lab)
    index[occupied] = nearest[inverse].astype(np.int16)
    dist[occupied] = nearest_dist[inverse].astype(np.float32)
    return {"index": index, "dist": dist, "unique_colors": int(unique.shape[0])}


def _local_contrast(index: np.ndarray, occupied: np.ndarray, palette_lab: np.ndarray) -> np.ndarray:
    """每个占用格与本格 4 邻格里不同色号的最大 ΔE00（空格忽略）。"""
    h, w = index.shape
    contrast = np.zeros((h, w), dtype=np.float64)
    dirs = ((1, 0), (-1, 0), (0, 1), (0, -1))
    for dy, dx in dirs:
        ys = slice(max(0, dy), h + min(0, dy))
        xs = slice(max(0, dx), w + min(0, dx))
        ys2 = slice(max(0, -dy), h + min(0, -dy))
        xs2 = slice(max(0, -dx), w + min(0, -dx))
        a_idx = index[ys, xs]
        b_idx = index[ys2, xs2]
        pair_ok = (a_idx >= 0) & (b_idx >= 0) & (a_idx != b_idx)
        if not pair_ok.any():
            continue
        la = palette_lab[a_idx[pair_ok]]
        lb = palette_lab[b_idx[pair_ok]]
        de = delta_e00(la, lb)
        sub = contrast[ys, xs]
        sub[pair_ok] = np.maximum(sub[pair_ok], de)
        contrast[ys, xs] = sub
    return contrast


def color_stats(index: np.ndarray, occupied: np.ndarray, palette_lab: np.ndarray) -> dict:
    """统计每个色号用量 + 每个色号的最大局部对比度。"""
    n_palette = palette_lab.shape[0]
    counts = np.bincount(index[occupied], minlength=n_palette).astype(np.int64)
    contrast_cell = _local_contrast(index, occupied, palette_lab)
    max_contrast = np.zeros(n_palette, dtype=np.float64)
    if occupied.any():
        idx_cells = index[occupied]
        cc = contrast_cell[occupied]
        for p in np.unique(idx_cells):
            max_contrast[int(p)] = float(cc[idx_cells == p].max())
    used = [int(i) for i in np.flatnonzero(counts > 0)]
    return {"counts": counts, "max_contrast": max_contrast, "used": used}


def _pairwise_lab(palette_lab: np.ndarray, used: np.ndarray) -> np.ndarray:
    labs = palette_lab[np.asarray(used, dtype=np.int64)]
    return delta_e00(labs[:, None, :], labs[None, :, :])


def reduce_colors(index: np.ndarray, occupied: np.ndarray, palette_lab: np.ndarray,
                  max_colors: int = 24, merge_delta: float = 12.0) -> dict:
    """近色合并 + 限色。返回新 index、用量统计与合并记录。"""
    occupied = np.asarray(occupied, dtype=bool)
    index = np.asarray(index).copy()
    n_palette = palette_lab.shape[0]
    max_colors = max(1, int(max_colors))
    merge_delta = max(0.0, float(merge_delta))

    stats = color_stats(index, occupied, palette_lab)
    counts = stats["counts"].astype(np.int64).copy()
    contrast = stats["max_contrast"]
    total_occ = int(counts.sum())
    if total_occ == 0:
        return {"index": index, "counts": counts, "palette_order": [],
                "merges": [], "warnings": []}

    feature_limit = max(3, int(round(FEATURE_MAX_FRACTION * total_occ)))
    used_all = list(stats["used"])                    # 固定顺序，仅用 active 掩码裁剪
    n_used = len(used_all)
    is_feature = {p: bool(counts[p] <= feature_limit and contrast[p] >= FEATURE_MIN_CONTRAST)
                  for p in used_all}
    is_major = {p: bool(counts[p] >= MAJOR_COVERAGE * total_occ) for p in used_all}
    feature_pos = np.array([is_feature[p] for p in used_all], dtype=bool)
    pair = _pairwise_lab(palette_lab, np.array(used_all, dtype=np.int64))
    active = np.ones(n_used, dtype=bool)
    merges: list[dict] = []
    warnings: list[str] = []
    representative = {p: p for p in used_all}          # 原色号 → 当前代表色号

    # ── 1) 近色合并（feature 色不参与）─────────────────────────────────
    if n_used > 1:
        tri_i, tri_j = np.triu_indices(n_used, 1)
        while int(active.sum()) > 1:
            mask = (pair <= merge_delta) & active[:, None] & active[None, :]
            if feature_pos.any():
                mask[feature_pos, :] = False
                mask[:, feature_pos] = False
            valid = mask[tri_i, tri_j]
            if not valid.any():
                break
            pos_in_valid = int(np.argmin(pair[tri_i, tri_j][valid]))
            valid_pos = np.flatnonzero(valid)
            flat_pos = int(valid_pos[pos_in_valid])
            i, j = int(tri_i[flat_pos]), int(tri_j[flat_pos])
            d = float(pair[i, j])
            pi, pj = used_all[i], used_all[j]
            if counts[pi] > counts[pj] or (counts[pi] == counts[pj] and pi < pj):
                keep, drop = pi, pj
            else:
                keep, drop = pj, pi
            representative[drop] = keep
            counts[keep] += counts[drop]
            counts[drop] = 0
            drop_pos = i if drop == pi else j
            active[drop_pos] = False
            merges.append({"from": drop, "to": keep, "delta_e": round(d, 2), "reason": "near"})

    # ── 2) max_colors 限色 ────────────────────────────────────────────
    used = [p for pos, p in enumerate(used_all) if active[pos]]
    forced: list[dict] = []
    if len(used) > max_colors:
        def keep_score(p: int) -> float:
            return (math.log1p(float(counts[p]))
                    + 2.0 * (1.0 if is_feature[p] else 0.0)
                    + 1.5 * (1.0 if is_major[p] else 0.0))

        ordered = sorted(used, key=lambda p: (-keep_score(p), -int(counts[p]), int(p)))
        keep_list = ordered[:max_colors]
        drop_list = ordered[max_colors:]
        keep_arr = np.array(keep_list, dtype=np.int64)
        keep_lab = palette_lab[keep_arr]
        for drop in drop_list:
            dlab = np.tile(palette_lab[drop], (len(keep_list), 1))
            ds = delta_e00(dlab, keep_lab)
            min_d = float(ds.min())
            best_pos = int(np.argmin(ds))
            for pos in np.flatnonzero(np.isclose(ds, min_d, atol=1e-12)):
                pos = int(pos)
                if counts[keep_list[pos]] > counts[keep_list[best_pos]] or (
                    counts[keep_list[pos]] == counts[keep_list[best_pos]]
                    and keep_list[pos] < keep_list[best_pos]
                ):
                    best_pos = pos
            keep = int(keep_list[best_pos])
            representative[drop] = representative.get(keep, keep)
            counts[keep] += counts[drop]
            counts[drop] = 0
            forced.append({"from": drop, "to": keep, "delta_e": round(min_d, 2),
                           "reason": "max_colors"})
        used = list(keep_list)
        merges.extend(forced)
        big = [f for f in forced if f["delta_e"] > FORCED_MERGE_WARN_DELTA]
        if big:
            details = "、".join(f"#{f['from']}→#{f['to']}(ΔE{f['delta_e']:.1f})" for f in big[:4])
            warnings.append(
                f"max_colors={max_colors} 强制合并 {len(forced)} 种色，其中 {len(big)} 种色差较大"
                f"（{details}）；可调高 max_colors 或调低 merge_delta 保留更多颜色"
            )
        else:
            warnings.append(
                f"max_colors={max_colors}：近色合并后仍有 {len(ordered)} 色，已强制合并 {len(forced)} 种近色"
            )

    # ── 3) 用 representative 重映射格子，并压缩为最终色号（-1 空格）────
    def resolve(p: int) -> int:
        seen = 0
        while representative.get(p, p) != p:
            p = representative[p]
            seen += 1
            if seen > n_palette + 1:  # 理论上不会发生；防御死循环
                break
        return p

    remap = np.arange(n_palette, dtype=np.int16)
    for p in used_all:
        remap[p] = resolve(p)
    remapped = np.full(index.shape, -1, dtype=np.int16)
    if occupied.any():
        remapped[occupied] = remap[index[occupied]]
    else:
        remapped = index.astype(np.int16).copy()

    final_counts = np.bincount(remapped[occupied], minlength=n_palette).astype(np.int64)
    palette_order = sorted(
        [int(p) for p in np.flatnonzero(final_counts > 0)],
        key=lambda p: (-int(final_counts[p]), int(p)),
    )
    compact_of = {p: i for i, p in enumerate(palette_order)}
    compact = np.full(index.shape, -1, dtype=np.int16)
    for p in palette_order:
        compact[remapped == p] = compact_of[p]

    near = [m for m in merges if m["reason"] == "near"]
    if near:
        warnings.append(f"merge_delta={merge_delta:g}：合并 {len(near)} 组近色（ΔE00 ≤ {merge_delta:g}）")
    return {
        "index": compact,
        "counts": final_counts[np.array(palette_order, dtype=np.int64)],
        "palette_order": palette_order,
        "merges": merges,
        "warnings": warnings,
        "feature_limit": feature_limit,
        "features": [p for p in palette_order if is_feature.get(p)],
    }


def quantize_grid(colors: np.ndarray, occupied: np.ndarray, palette: dict,
                  max_colors: int = 24, merge_delta: float = 12.0) -> dict:
    """完整量化流程：映射 → 合并 → 限色 → 压缩色号下标。

    返回dict::

        {"index": int16(H,W)（-1=空格，否则为压缩后色号下标）,
         "palette": [{"code","hex","rgb"}]（仅实际使用，按颗数降序）,
         "by_count": [int]（与 palette 对应）,
         "warnings": [...],
         "info": {...}}

    空格（occupied=False）在 index 中为 -1。
    """
    palette_lab = palette_to_lab(palette)
    mapped = map_to_palette(colors, occupied, palette_lab)
    reduced = reduce_colors(mapped["index"], occupied, palette_lab,
                            max_colors=max_colors, merge_delta=merge_delta)
    entries = palette["colors"]
    used_palette = []
    by_count = []
    for compact_idx, orig in enumerate(reduced["palette_order"]):
        info = entries[orig]
        used_palette.append({"code": info["code"], "hex": info["hex"], "rgb": list(info["rgb"])})
        by_count.append(int(reduced["counts"][compact_idx]))
    return {
        "index": reduced["index"],
        "palette": used_palette,
        "by_count": by_count,
        "warnings": reduced["warnings"],
        "info": {
            "unique_colors_before": mapped["unique_colors"],
            "colors_after_limit": len(used_palette),
            "merges": reduced["merges"],
            "features": reduced["features"],
            "max_delta_e_cell": float(mapped["dist"][occupied].max()) if occupied.any() else 0.0,
        },
    }


__all__ = [
    "FEATURE_MAX_FRACTION",
    "FEATURE_MIN_CONTRAST",
    "MAJOR_COVERAGE",
    "color_stats",
    "map_to_palette",
    "quantize_grid",
    "reduce_colors",
]
