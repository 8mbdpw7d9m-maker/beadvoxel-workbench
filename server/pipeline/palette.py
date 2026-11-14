#!/usr/bin/env python3
"""色号表：加载/校验 + sRGB→CIELAB + CIEDE2000 色差。

本模块不内置任何色号（硬规则：色号只能来自色号表文件），仅提供：
  * ``load_palette_file`` / ``normalize_palette``：读取并规范化
    ``{"name","source","colors":[{"code","hex","rgb"}]}``；
  * ``resolve_palette(project_dir)``：解析优先级
      1) ``<project_dir>/palette.json``（项目快照 / 用户导入）
      2) ``server/palettes/mard291.json``（默认 MARD 291）
      3) ``data/fixtures/palette_fixture.json``（开发自测兜底，带 warning）
  * 颜色科学：sRGB(8bit)→Lab(D65)、CIEDE2000、最近邻调色板匹配。

所有函数确定性、无第三方依赖（仅标准库 + numpy）。
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path

import numpy as np

# ── 路径（server/pipeline/palette.py → repo 根） ──────────────────────────
SERVER_DIR = Path(__file__).resolve().parent.parent
ROOT = SERVER_DIR.parent
DEFAULT_PALETTE_PATH = SERVER_DIR / "palettes" / "mard291.json"
FIXTURE_PALETTE_PATH = ROOT / "data" / "fixtures" / "palette_fixture.json"

_HEX_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")
_HEX3_RE = re.compile(r"^#?([0-9a-fA-F]{3})$")

# D65 白点（CIE 1931 2°）
_XN, _YN, _ZN = 95.047, 100.0, 108.883


class PaletteError(Exception):
    """色号表缺失/格式非法等可预期的业务错误。"""


# ════════════════════════════════════════════════════════════════ 基础转换 ══
def hex_to_rgb(value: str) -> tuple[int, int, int]:
    """``#RRGGBB`` / ``#RGB`` / 无 ``#`` → (r,g,b)；非法抛 ValueError。"""
    s = str(value or "").strip()
    m = _HEX_RE.match(s)
    if m:
        h = m.group(1)
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    m = _HEX3_RE.match(s)
    if m:
        h = m.group(1)
        return (int(h[0] * 2, 16), int(h[1] * 2, 16), int(h[2] * 2, 16))
    raise ValueError(f"非法 hex 颜色：{value!r}")


def rgb_to_hex(rgb) -> str:
    r, g, b = (max(0, min(255, int(round(float(v))))) for v in rgb[:3])
    return f"#{r:02X}{g:02X}{b:02X}"


def _srgb_channel_to_linear(c: np.ndarray) -> np.ndarray:
    c = np.asarray(c, dtype=np.float64) / 255.0
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def srgb_to_lab(rgb: np.ndarray) -> np.ndarray:
    """sRGB (0..255, 形状 (...,3)) → CIELAB D65 (形状 (...,3))。"""
    arr = np.asarray(rgb, dtype=np.float64)
    shape = arr.shape
    flat = arr.reshape(-1, 3)
    lin = _srgb_channel_to_linear(flat)
    x = lin @ np.array([0.4124564, 0.3575761, 0.1804375]) * 100.0
    y = lin @ np.array([0.2126729, 0.7151522, 0.0721750]) * 100.0
    z = lin @ np.array([0.0193339, 0.1191920, 0.9503041]) * 100.0

    def f(t):
        delta = 6.0 / 29.0
        return np.where(t > delta ** 3, np.cbrt(t), t / (3 * delta ** 2) + 4.0 / 29.0)

    fx, fy, fz = f(x / _XN), f(y / _YN), f(z / _ZN)
    lab = np.stack([116.0 * fy - 16.0, 500.0 * (fx - fy), 200.0 * (fy - fz)], axis=-1)
    return lab.reshape(shape)


def hex_to_lab(hex_value: str) -> np.ndarray:
    return srgb_to_lab(np.array([hex_to_rgb(hex_value)], dtype=np.float64))[0]


def delta_e00(lab1: np.ndarray, lab2: np.ndarray) -> np.ndarray:
    """CIEDE2000 色差。

    参数形状可广播：``lab1 (...,3)``、``lab2 (...,3)``；结果形状为两者广播后的
    前缀维度（常用 ``(N,3)/(M,3) → (N,M)``，即 ``lab1[:,None,:]`` 形式）。
    输入可以已经是 (N,M,3) 的成对数组。
    """
    a1 = np.asarray(lab1, dtype=np.float64)
    a2 = np.asarray(lab2, dtype=np.float64)
    if a1.shape[-1] != 3 or a2.shape[-1] != 3:
        raise ValueError("delta_e00 需要最后一维为 3 的 Lab 数组")
    a1, a2 = np.broadcast_arrays(a1, a2)

    L1, A1, B1 = a1[..., 0], a1[..., 1], a1[..., 2]
    L2, A2, B2 = a2[..., 0], a2[..., 1], a2[..., 2]

    C1 = np.hypot(A1, B1)
    C2 = np.hypot(A2, B2)
    Cbar = (C1 + C2) / 2.0
    Cbar7 = Cbar ** 7
    G = 0.5 * (1.0 - np.sqrt(Cbar7 / (Cbar7 + 25.0 ** 7 + 1e-30)))

    A1p = (1.0 + G) * A1
    A2p = (1.0 + G) * A2
    C1p = np.hypot(A1p, B1)
    C2p = np.hypot(A2p, B2)

    h1p = np.degrees(np.arctan2(B1, A1p)) % 360.0
    h2p = np.degrees(np.arctan2(B2, A2p)) % 360.0
    # 彩度接近 0 时色相无意义
    h1p = np.where(C1p < 1e-12, 0.0, h1p)
    h2p = np.where(C2p < 1e-12, 0.0, h2p)

    dLp = L2 - L1
    dCp = C2p - C1p
    zero_c = (C1p * C2p) < 1e-12
    dh = h2p - h1p
    dh = np.where(dh > 180.0, dh - 360.0, dh)
    dh = np.where(dh < -180.0, dh + 360.0, dh)
    dh = np.where(zero_c, 0.0, dh)
    dHp = 2.0 * np.sqrt(np.maximum(C1p * C2p, 0.0)) * np.sin(np.radians(dh) / 2.0)

    Lbar = (L1 + L2) / 2.0
    Cbarp = (C1p + C2p) / 2.0
    hsum = h1p + h2p
    hdiff = np.abs(h1p - h2p)
    hbar = np.where(
        zero_c, hsum,
        np.where(hdiff <= 180.0, hsum / 2.0,
                 np.where(hsum < 360.0, (hsum + 360.0) / 2.0, (hsum - 360.0) / 2.0)),
    )

    T = (1.0
         - 0.17 * np.cos(np.radians(hbar - 30.0))
         + 0.24 * np.cos(np.radians(2.0 * hbar))
         + 0.32 * np.cos(np.radians(3.0 * hbar + 6.0))
         - 0.20 * np.cos(np.radians(4.0 * hbar - 63.0)))

    d_theta = 30.0 * np.exp(-(((hbar - 275.0) / 25.0) ** 2))
    Cbarp7 = Cbarp ** 7
    Rc = 2.0 * np.sqrt(Cbarp7 / (Cbarp7 + 25.0 ** 7 + 1e-30))
    Sl = 1.0 + 0.015 * (Lbar - 50.0) ** 2 / np.sqrt(20.0 + (Lbar - 50.0) ** 2)
    Sc = 1.0 + 0.045 * Cbarp
    Sh = 1.0 + 0.015 * Cbarp * T
    Rt = -np.sin(np.radians(2.0 * d_theta)) * Rc

    dL = dLp / Sl
    dC = dCp / Sc
    dH = dHp / Sh
    return np.sqrt(np.maximum(dL * dL + dC * dC + dH * dH + Rt * dC * dH, 0.0))


def nearest_palette_index(lab_colors: np.ndarray, palette_lab: np.ndarray):
    """逐色找调色板最近色（ΔE00 最近邻）。

    返回 ``(idx, dist)``，形状分别为 ``(N,)`` 与 ``(N,)``。
    ``palette_lab`` 为空时抛 ValueError。
    """
    lab_colors = np.asarray(lab_colors, dtype=np.float64)
    palette_lab = np.asarray(palette_lab, dtype=np.float64)
    if palette_lab.ndim != 2 or palette_lab.shape[0] == 0:
        raise PaletteError("调色板为空")
    pair = delta_e00(lab_colors[:, None, :], palette_lab[None, :, :])
    idx = np.argmin(pair, axis=1).astype(np.int32)
    dist = pair[np.arange(pair.shape[0]), idx]
    return idx, dist


# ════════════════════════════════════════════════════════════════ 色号表 ══
def normalize_palette(raw: dict, source: str = "") -> dict:
    """把任意来源的色号表规范化为 ``{"name","source","colors":[{code,hex,rgb}]}``。

    * hex 为主、rgb 为辅；hex 缺失但 rgb 合法时反推 hex；
    * code 去重（同 code 不同色只保留第一条）；
    * 非法条目跳过并记入 ``warnings``（附在返回 dict 的 ``load_warnings``）。
    """
    warnings: list[str] = []
    if not isinstance(raw, dict) or not isinstance(raw.get("colors"), list):
        raise PaletteError("色号表格式错误：缺少 colors 列表")
    colors: list[dict] = []
    seen: dict[str, str] = {}
    for i, item in enumerate(raw["colors"]):
        if not isinstance(item, dict):
            warnings.append(f"色号表第 {i + 1} 条不是对象，已跳过")
            continue
        code = str(item.get("code") or "").strip()
        if not code:
            warnings.append(f"色号表第 {i + 1} 条缺少 code，已跳过")
            continue
        rgb = None
        hexv = str(item.get("hex") or "").strip()
        if hexv:
            try:
                rgb = hex_to_rgb(hexv)
            except ValueError:
                warnings.append(f"色号 {code} 的 hex 非法（{hexv}），尝试 rgb 字段")
        if rgb is None:
            raw_rgb = item.get("rgb")
            if isinstance(raw_rgb, (list, tuple)) and len(raw_rgb) >= 3:
                try:
                    rgb = tuple(max(0, min(255, int(round(float(v))))) for v in raw_rgb[:3])
                except (TypeError, ValueError):
                    rgb = None
        if rgb is None:
            warnings.append(f"色号 {code} 既无合法 hex 也无合法 rgb，已跳过")
            continue
        if code in seen:
            if seen[code] != rgb_to_hex(rgb):
                warnings.append(f"色号重复且颜色不同，保留第一条：{code}")
            continue
        seen[code] = rgb_to_hex(rgb)
        colors.append({"code": code, "hex": rgb_to_hex(rgb), "rgb": [int(rgb[0]), int(rgb[1]), int(rgb[2])]})
    if not colors:
        raise PaletteError("色号表没有可用颜色")
    out = {
        "name": str(raw.get("name") or "未命名色号表").strip()[:60],
        "source": str(raw.get("source") or source or "").strip(),
        "colors": colors,
    }
    if warnings:
        out["load_warnings"] = warnings
    return out


def load_palette_file(path: Path) -> dict:
    path = Path(path)
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        raise PaletteError(f"色号表文件读取失败（{path.name}）：{e}") from e
    pal = normalize_palette(raw, source=str(path))
    pal["file"] = str(path)
    return pal


def palette_to_lab(palette: dict) -> np.ndarray:
    colors = palette.get("colors") or []
    if not colors:
        raise PaletteError("调色板为空")
    return srgb_to_lab(np.array([c["rgb"] for c in colors], dtype=np.float64))


def resolve_palette(project_dir: Path) -> tuple[dict, list[str]]:
    """按项目快照 → 默认 MARD291 → 开发 fixture 的顺序解析色号表。

    返回 ``(palette, warnings)``；三者都不存在时抛 :class:`PaletteError`。
    """
    project_dir = Path(project_dir)
    warnings: list[str] = []
    candidates = [
        (project_dir / "palette.json", "项目色号表"),
        (DEFAULT_PALETTE_PATH, "默认 MARD 291 色号表"),
        (FIXTURE_PALETTE_PATH, "开发临时 fixture 色号表（非正式色号，仅用于自测）"),
    ]
    tried: list[str] = []
    for path, label in candidates:
        tried.append(str(path))
        if not path.is_file():
            continue
        try:
            pal = load_palette_file(path)
        except PaletteError as e:
            warnings.append(f"{label}读取失败（{path.name}）：{e}")
            continue
        if label.startswith("开发临时"):
            warnings.append(
                f"未找到正式色号表，已回退到 {label}：{path}；正式色号表生成后重跑步骤1即可自动使用"
            )
        warnings.extend(pal.get("load_warnings") or [])
        pal["file"] = str(path)
        pal["is_fixture"] = label.startswith("开发临时")
        return pal, warnings
    raise PaletteError("找不到色号表：" + "；".join(tried))


__all__ = [
    "DEFAULT_PALETTE_PATH",
    "PaletteError",
    "FIXTURE_PALETTE_PATH",
    "ROOT",
    "SERVER_DIR",
    "delta_e00",
    "hex_to_lab",
    "hex_to_rgb",
    "load_palette_file",
    "nearest_palette_index",
    "normalize_palette",
    "palette_to_lab",
    "resolve_palette",
    "rgb_to_hex",
    "srgb_to_lab",
]
