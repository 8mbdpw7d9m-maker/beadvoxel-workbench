"""BeVoxel 流水线 B 共用工具。

步骤 2/3/4 共享：纸张换算、字体、颜色、符号分配、货架装箱、PDF 输出、
零件卡片（网格）绘制、颜色用量图例、校准尺、原子写盘等。

约定（见 CONTRACT.md 第 2 节）：
- 数据层全部整数格；本模块只在「毫米 -> 像素」换算处做一次取整，绘图坐标全为整数。
- 行 0 = 件的最上一行（最大 z）；列 0 = 最左（x 最小）。
- 平面件 grid[row][col] 存 model.palette 全局下标（-1 = 空格/孔位）。
"""

from __future__ import annotations

import colorsys
import json
import math
import os
import re
import tempfile
import traceback
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

VERSION = "0.1.0"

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
    "paper": "A3",
    "paper_orientation": "landscape",
    "dpi": 300,
    "pin_count": "auto",
    "render_engine": "builtin",
    "trim": True,
}

MM_PER_INCH = 25.4

# 纸张尺寸（毫米，纵向基准，宽<高）
PAPER_SIZES_MM = {
    "A4": (210.0, 297.0),
    "A3": (297.0, 420.0),
    "A2": (420.0, 594.0),
    "A1": (594.0, 841.0),
}
# 放不下时按此顺序升档
PAPER_UPGRADE = {
    "A4": ["A4", "A3", "A2", "A1"],
    "A3": ["A3", "A2", "A1"],
    "A2": ["A2", "A1"],
    "A1": ["A1"],
}

# ---------------------------------------------------------------------------
# 时间 / 文件
# ---------------------------------------------------------------------------


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def now_stamp() -> str:
    return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")


def ensure_dir(path) -> Path:
    p = Path(path)
    p.mkdir(parents=True, exist_ok=True)
    return p


def load_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return default
    except Exception:
        return default


def save_json(path, obj) -> Path:
    """原子写 JSON（tmp + rename）。"""
    path = Path(path)
    ensure_dir(path.parent)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def write_text(path, text: str) -> Path:
    path = Path(path)
    ensure_dir(path.parent)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            if not text.endswith("\n"):
                fh.write("\n")
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def merge_settings(settings=None) -> dict:
    out = dict(DEFAULT_SETTINGS)
    if isinstance(settings, dict):
        for key, val in settings.items():
            if val is not None:
                out[key] = val
    return out


def project_name(project_dir) -> str:
    meta = load_json(Path(project_dir) / "meta.json", {}) or {}
    return str(meta.get("name") or Path(project_dir).name)


# ---------------------------------------------------------------------------
# 字体
# ---------------------------------------------------------------------------

FONT_REGULAR_CANDIDATES = [
    ("/System/Library/Fonts/Hiragino Sans GB.ttc", 0),  # W3
    ("/System/Library/Fonts/STHeiti Light.ttc", 0),  # Heiti TC Light
    ("/System/Library/Fonts/STHeiti Light.ttc", 1),  # Heiti SC Light
    ("/System/Library/Fonts/PingFang.ttc", 0),
]
FONT_BOLD_CANDIDATES = [
    ("/System/Library/Fonts/Hiragino Sans GB.ttc", 2),  # W6
    ("/System/Library/Fonts/Hiragino Sans GB.ttc", 0),
    ("/System/Library/Fonts/STHeiti Light.ttc", 1),
]

_font_cache = {}
_font_state = {"regular": None, "bold": None, "warnings": []}


def _try_font(path, index, size):
    try:
        return ImageFont.truetype(path, size, index=index)
    except Exception:
        return None


def load_font(size: int, bold: bool = False):
    """加载中文字体；失败时回退默认位图字体并记录 warning（只记一次）。"""
    size = max(6, int(size))
    key = (size, bool(bold))
    if key in _font_cache:
        return _font_cache[key]
    candidates = FONT_BOLD_CANDIDATES if bold else FONT_REGULAR_CANDIDATES
    font = None
    used = None
    for path, index in candidates:
        if not os.path.exists(path):
            continue
        font = _try_font(path, index, size)
        if font is not None:
            used = f"{path}#{index}"
            break
    if font is None:
        # 中文字体不可用：英文标签 + 明确报错（警告由各步骤写入 warnings）
        try:
            font = ImageFont.load_default(size=size)
        except TypeError:  # Pillow < 10.1
            font = ImageFont.load_default()
        used = "PIL-default"
        msg = "中文字体加载失败（Hiragino Sans GB / STHeiti 均不可用），已回退 PIL 默认字体，中文可能显示为方块"
        if msg not in _font_state["warnings"]:
            _font_state["warnings"].append(msg)
    _font_state["regular" if not bold else "bold"] = used
    _font_cache[key] = font
    return font


def font_report() -> dict:
    return {
        "regular": _font_state["regular"],
        "bold": _font_state["bold"],
        "warnings": list(_font_state["warnings"]),
    }


def text_size(draw, text, font) -> tuple:
    if not text:
        return (0, 0)
    box = draw.textbbox((0, 0), text, font=font, anchor="lt")
    return (int(box[2] - box[0]), int(box[3] - box[1]))


def draw_text(draw, xy, text, font, fill=(30, 26, 22), anchor="lt"):
    if not text:
        return None
    return draw.text((int(xy[0]), int(xy[1])), text, font=font, fill=tuple(fill), anchor=anchor)


def wrap_text(draw, text, font, max_w: int):
    """按像素宽度折行；中文逐字断行，英文优先在空格处断。"""
    text = str(text or "")
    if not text:
        return []
    if max_w <= 0:
        return [text]
    if text_size(draw, text, font)[0] <= max_w:
        return [text]
    lines = []
    cur = ""
    tokens = re.findall(r"[A-Za-z0-9_.:/+%#=×·@-]+|\s+|[^A-Za-z0-9_.:/+%#=×·@\s]", text)
    for tok in tokens:
        candidate = cur + tok
        if text_size(draw, candidate, font)[0] <= max_w or not cur:
            cur = candidate
        else:
            lines.append(cur.rstrip())
            cur = tok.lstrip()
    if cur.strip():
        lines.append(cur.rstrip())
    return lines or [text]


def ellipsize(draw, text, font, max_w: int) -> str:
    text = str(text or "")
    if text_size(draw, text, font)[0] <= max_w:
        return text
    while text and text_size(draw, text + "…", font)[0] > max_w:
        text = text[:-1]
    return (text + "…") if text else "…"


def text_line_h(font, draw=None) -> int:
    """字体的单行行高（含少量留白）。"""
    try:
        ascent, descent = font.getmetrics()
        return int(ascent + descent)
    except Exception:
        return 20


# ---------------------------------------------------------------------------
# 颜色
# ---------------------------------------------------------------------------


def hex_to_rgb(value):
    if isinstance(value, (tuple, list)) and len(value) >= 3:
        try:
            return tuple(max(0, min(255, int(v))) for v in value[:3])
        except Exception:
            return None
    if not isinstance(value, str):
        return None
    s = value.strip().lstrip("#")
    if len(s) == 3:
        s = "".join(ch * 2 for ch in s)
    if len(s) != 6 or re.search(r"[^0-9a-fA-F]", s):
        return None
    return tuple(int(s[i : i + 2], 16) for i in (0, 2, 4))


def rgb_to_hex(rgb) -> str:
    r, g, b = (max(0, min(255, int(v))) for v in rgb[:3])
    return "#%02X%02X%02X" % (r, g, b)


def shade(rgb, factor: float):
    """按系数调明暗，返回整数 RGB。factor>1 提亮，<1 压暗。"""
    out = []
    for v in rgb[:3]:
        nv = int(round(v * factor))
        out.append(max(0, min(255, nv)))
    return tuple(out)


def mix(a, b, t: float):
    t = max(0.0, min(1.0, t))
    return tuple(int(round(a[i] * (1 - t) + b[i] * t)) for i in range(3))


def luminance(rgb) -> float:
    r, g, b = rgb[:3]
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def text_on(rgb):
    return (24, 20, 16) if luminance(rgb) > 145 else (255, 255, 255)


def fallback_color(index: int):
    """调色板缺项时的确定性兜底颜色（金色色相分布）。"""
    hue = (index * 0.618033988749895) % 1.0
    r, g, b = colorsys.hsv_to_rgb(hue, 0.45, 0.85)
    return (int(r * 255), int(g * 255), int(b * 255))


def resolve_palette(model: dict, project_dir=None) -> list:
    """把 model.palette 规整成 [{'code','hex','rgb'}]；缺项用兜底色。"""
    raw = model.get("palette") if isinstance(model, dict) else None
    if not raw and project_dir is not None:
        meta = load_json(Path(project_dir) / "meta.json", {}) or {}
        palette_used = meta.get("palette_used") or {}
        pf = palette_used.get("file")
        if pf:
            snap = load_json(Path(project_dir) / pf, {}) or {}
            raw = snap.get("colors")
    if not raw and project_dir is not None:
        snap = load_json(Path(project_dir) / "palette.json", {}) or {}
        raw = snap.get("colors")
    raw = raw or []
    out = []
    for idx, entry in enumerate(raw):
        if isinstance(entry, dict):
            code = str(entry.get("code") or f"C{idx + 1}")
            rgb = hex_to_rgb(entry.get("hex")) or hex_to_rgb(entry.get("rgb")) or fallback_color(idx)
        elif isinstance(entry, str):
            code = f"C{idx + 1}"
            rgb = hex_to_rgb(entry) or fallback_color(idx)
        else:
            code = f"C{idx + 1}"
            rgb = fallback_color(idx)
        out.append({"code": code, "hex": rgb_to_hex(rgb), "rgb": rgb})
    return out


def palette_entry(palette: list, p) -> dict:
    """按全局 palette 下标取色；越界时给确定性兜底色。"""
    try:
        p = int(p)
    except Exception:
        p = -1
    if 0 <= p < len(palette):
        return palette[p]
    rgb = fallback_color(max(0, p))
    return {"code": f"C{p + 1}", "hex": rgb_to_hex(rgb), "rgb": rgb}


# ---------------------------------------------------------------------------
# 符号分配（全局唯一）
# ---------------------------------------------------------------------------

SYMBOL_POOL = list("ABCDEFGHIJKLMNOPQRSTUVWXYZ") + list("abcdefghijklmnopqrstuvwxyz") + list("0123456789")
GREEK_POOL = list("αβγδεζηθικλμνξοπρστυφχψω")


def symbol_pool(count: int) -> list:
    pool = list(SYMBOL_POOL)
    if count > len(pool):
        pool.extend(GREEK_POOL)
    n = 0
    while len(pool) < count:  # 极端兜底（>86 色）
        pool.append("§%d" % n)
        n += 1
    return pool[:count]


def assign_symbols(counts_by_p: dict, palette: list) -> list:
    """按颗数降序（同数按色号）分配全局唯一符号，返回按 count 降序的条目列表。"""
    items = []
    for p, count in counts_by_p.items():
        if count <= 0:
            continue
        entry = palette_entry(palette, p)
        items.append({"p": int(p), "code": entry["code"], "hex": entry["hex"], "count": int(count)})
    items.sort(key=lambda e: (-e["count"], e["code"]))
    pool = symbol_pool(len(items))
    for entry, symbol in zip(items, pool):
        entry["symbol"] = symbol
    return items


def symbols_from_parts(parts: list, palette: list, stats_by_color=None) -> tuple:
    """从零件网格 + step3 统计恢复全局符号。

    返回 (entries 按 count 降序, symbols_by_p)。
    规则：优先用 step3 stats.by_color 里已分配的 symbol（跨步骤一致）；
    缺失/覆盖不全时按网格重新统计并重新分配。
    """
    counts = {}
    for part in parts or []:
        for row in part.get("grid") or []:
            for p in row:
                if isinstance(p, int) and p >= 0:
                    counts[p] = counts.get(p, 0) + 1
    entries = []
    symbols = {}
    if stats_by_color:
        for item in stats_by_color:
            p = item.get("p")
            sym = item.get("symbol")
            code = str(item.get("code") or "")
            if not sym or not code:
                continue
            entry = {
                "p": int(p) if isinstance(p, int) else -1,
                "code": code,
                "hex": item.get("hex") or "#CCCCCC",
                "count": int(item.get("count") or 0),
                "symbol": sym,
            }
            entries.append(entry)
            if entry["p"] >= 0:
                symbols[entry["p"]] = sym
    # 校验覆盖率，不足则重算并按 count 降序重新分配
    if len(symbols) < len(counts) or any(p not in symbols for p in counts):
        entries = assign_symbols(counts, palette)
        symbols = {e["p"]: e["symbol"] for e in entries}
    else:
        entries.sort(key=lambda e: (-e["count"], e["code"]))
        # 用实际网格颗数校核统计值
        for entry in entries:
            p = entry.get("p")
            if isinstance(p, int) and p in counts:
                entry["count"] = counts[p]
        entries.sort(key=lambda e: (-e["count"], e["code"]))
    return entries, symbols


def normalize_by_color(entries: list) -> list:
    """stats.by_color 输出格式（code/hex/count + symbol/p 附加字段）。"""
    out = []
    for e in entries:
        out.append({
            "code": e.get("code", ""),
            "hex": e.get("hex", "#CCCCCC"),
            "count": int(e.get("count") or 0),
            "symbol": e.get("symbol", ""),
            "p": e.get("p"),
        })
    return out


# ---------------------------------------------------------------------------
# 模型 / 零件数据
# ---------------------------------------------------------------------------


def load_model(project_dir):
    path = Path(project_dir) / "step2" / "model.json"
    model = load_json(path)
    if not isinstance(model, dict):
        return None, path
    return model, path


def load_parts(project_dir):
    path = Path(project_dir) / "step3" / "parts.json"
    data = load_json(path)
    if not isinstance(data, dict):
        return None, path
    return data, path


def model_size(model: dict) -> dict:
    size = (model or {}).get("size") or {}
    w = int(size.get("w") or 0)
    h = int(size.get("h") or 0)
    d = int(size.get("d") or 0)
    if not (w and h and d):
        voxels = (model or {}).get("voxels") or []
        if voxels:
            w = max(int(v[0]) for v in voxels) + 1
            h = max(int(v[2]) for v in voxels) + 1
            d = max(int(v[1]) for v in voxels) + 1
    return {"w": w, "h": h, "d": d}


def model_voxel_map(model: dict) -> dict:
    """{(x,y,z): p}；同时做基础合法性校验（整数/界内/重复）。"""
    size = model_size(model)
    out = {}
    dup = []
    for item in model.get("voxels") or []:
        if not isinstance(item, (list, tuple)) or len(item) < 4:
            continue
        try:
            x, y, z, p = (int(item[0]), int(item[1]), int(item[2]), int(item[3]))
        except Exception:
            continue
        key = (x, y, z)
        if key in out:
            dup.append(key)
            continue
        out[key] = p
    info = {
        "count": len(out),
        "duplicates": dup,
        "out_of_bounds": [
            k for k in out
            if not (0 <= k[0] < size["w"] and 0 <= k[1] < size["d"] and 0 <= k[2] < size["h"])
        ],
    }
    return {"map": out, "size": size, "info": info}


def grid_cells_world(part: dict):
    """遍历件的非空格，返回 (row, col, p, world_xyz)。

    坐标映射（CONTRACT §3.5a，全项目唯一）：
    - XZ  : world=(ox+col, oy,      oz-row)
    - YZ  : world=(ox,      oy+col, oz-row)
    - XY  : world=(ox+col, oy+row, oz)
    - YROD: world=(ox,      oy+col, oz)
    """
    origin = part.get("origin") or [0, 0, 0]
    ox, oy, oz = int(origin[0]), int(origin[1]), int(origin[2])
    plane = str(part.get("plane") or "XZ").upper()
    grid = part.get("grid") or []
    for row, line in enumerate(grid):
        for col, p in enumerate(line):
            if not (isinstance(p, int) and p >= 0):
                continue
            if plane == "XZ":
                world = (ox + col, oy, oz - row)
            elif plane == "YZ":
                world = (ox, oy + col, oz - row)
            elif plane == "XY":
                world = (ox + col, oy + row, oz)
            elif plane == "YROD":
                world = (ox, oy + col, oz)
            else:
                raise ValueError(f"未知 plane: {plane}")
            yield row, col, p, world


def part_bead_count(part: dict) -> int:
    return sum(1 for _ in grid_cells_world(part))


def part_holes_world(part: dict) -> list:
    return [tuple(int(v) for v in h) for h in (part.get("holes") or []) if isinstance(h, (list, tuple)) and len(h) >= 2]


def part_holes_local(part: dict) -> set:
    """把 holes 世界坐标转成件内 (row, col)（row 0 = 最上一行）。

    holes 二元组按件的平面解释：XZ=[x,z]；YZ=[y,z]；XY=[x,y]；
    YROD=[y, z]（兼容旧 v1 数据）。v2 齿/槽一般直接写在 grid 的 -1 里，
    holes 主要用于旧数据与销孔。
    """
    origin = part.get("origin") or [0, 0, 0]
    ox, oy, oz = int(origin[0]), int(origin[1]), int(origin[2])
    cols = int(part.get("cols") or 0)
    rows = int(part.get("rows") or 0)
    plane = str(part.get("plane") or "XZ").upper()
    out = set()
    for h in part.get("holes") or []:
        if not isinstance(h, (list, tuple)) or len(h) < 2:
            continue
        try:
            a, b = int(h[0]), int(h[1])
        except (TypeError, ValueError):
            continue
        if plane == "XZ":
            row, col = oz - b, a - ox
        elif plane == "YZ":
            row, col = oz - b, a - oy
        elif plane == "XY":
            row, col = a - oy, b - ox
        elif plane == "YROD":
            row, col = 0, a - ox
        else:
            continue
        if 0 <= row < rows and 0 <= col < cols:
            out.add((row, col))
    return out


def parts_color_counts(parts: list) -> dict:
    counts = {}
    for part in parts or []:
        for _row, _col, p, _xyz in grid_cells_world(part):
            counts[p] = counts.get(p, 0) + 1
    return counts


# ---------------------------------------------------------------------------
# 平面 / 类型 / 插入方向（v2 盒式拆件出图共用）
# ---------------------------------------------------------------------------

PLANE_HINTS = {
    "XZ": "↑ 朝上边（第 0 行）· 上=头顶 · 左=画面左",
    "YZ": "↑ 朝上边（第 0 行）· 上=头顶 · 左=前脸",
    "XY": "↑ 朝上边（第 0 行）· 上=前脸 · 左=画面左",
    "YROD": "← 前脸 y=0 · 后脑 y=D-1 →",
}
PLANE_NORMAL = {"XZ": "Y", "YZ": "X", "XY": "Z", "YROD": "Y"}
KIND_LABELS = {
    "panel": "主板", "tie": "锁条", "clip": "H卡", "edge": "封边", "key": "键",
    "plate": "板片", "pin": "销",
}
KIND_ORDER = {"panel": 0, "plate": 0, "tie": 1, "clip": 2, "edge": 3, "key": 4, "pin": 5}
KIND_COLORS = {
    "panel": (47, 111, 159), "plate": (90, 107, 122), "tie": (181, 115, 42),
    "clip": (122, 90, 168), "edge": (46, 139, 110), "key": (176, 72, 60),
    "pin": (138, 109, 59),
}
AXIS_LABELS = {
    (1, 0, 0): "+X（右）", (-1, 0, 0): "-X（左）",
    (0, 1, 0): "+Y（后脑方向）", (0, -1, 0): "-Y（前脸方向）",
    (0, 0, 1): "+Z（上）", (0, 0, -1): "-Z（下）",
}


def part_kind(part: dict) -> str:
    kind = str(part.get("kind") or "").strip()
    if kind:
        return kind
    return "pin" if str(part.get("plane") or "").upper() == "YROD" else "plate"


def kind_label(part: dict) -> str:
    kind = part_kind(part)
    return KIND_LABELS.get(kind, kind)


def plane_hint(part: dict) -> str:
    return PLANE_HINTS.get(str(part.get("plane") or "XZ").upper(), "")


def insert_dir_label(part: dict) -> str:
    """把 insert_dir 三维整数方向转成中文标签。"""
    raw = part.get("insert_dir") or [0, 0, 0]
    try:
        vec = tuple(int(round(float(v))) for v in list(raw)[:3])
    except (TypeError, ValueError):
        vec = (0, 0, 0)
    if len(vec) < 3:
        vec = (0, 0, 0)
    if not any(vec):
        return "就位"
    if sum(1 for v in vec if v) == 1:
        return AXIS_LABELS.get(vec, f"({vec[0]:+d},{vec[1]:+d},{vec[2]:+d})")
    return f"({vec[0]:+d},{vec[1]:+d},{vec[2]:+d})"


GROUP_ORDER = ["panel", "plate", "tie", "clip", "edge", "key", "pin"]
GROUP_LABELS = {
    "panel": "主板", "plate": "板片", "tie": "锁条", "clip": "H卡",
    "edge": "封边", "key": "键件/小件", "pin": "销",
}


def group_parts_by_kind(parts: list) -> list:
    """按 kind 分组（契约顺序 panel→tie→clip→edge→key），返回 [{key,label,parts}]。"""
    buckets = {}
    for part in parts or []:
        buckets.setdefault(part_kind(part), []).append(part)
    out = []
    used = set()
    for kind in GROUP_ORDER:
        if kind in buckets:
            out.append({"key": kind, "label": GROUP_LABELS.get(kind, KIND_LABELS.get(kind, kind)),
                        "parts": buckets[kind]})
            used.add(kind)
    for kind, items in buckets.items():
        if kind not in used:
            out.append({"key": kind, "label": KIND_LABELS.get(kind, kind), "parts": items})
    return out


def pack_grouped(groups: list, content_w: int, content_h: int, hgap: int = 0, vgap: int = 0,
                 title_h: int = 0, group_gap: int = 0):
    """按组做货架装箱，再纵向叠放（每组前一行小标题 + 组间留白）。

    groups: [{"key","label","rects":[(w,h),...]}]，rects 与该组件的顺序一致。
    返回 (positions, groups_out, block_w, block_h) 或 None。
    positions 按 groups 顺序展平，与输入件顺序一致。
    """
    specs = []
    total_h = 0
    block_w = 0
    for group in groups:
        rects = group.get("rects") or []
        if not rects:
            continue
        packed = pack_shelf(rects, content_w, 10 ** 9, hgap=hgap, vgap=vgap)
        if packed is None:
            return None
        positions, bw, bh = packed
        specs.append({"key": group.get("key"), "label": group.get("label", ""),
                      "positions": positions, "block_w": bw, "block_h": bh,
                      "count": len(rects)})
        total_h += bh + title_h + group_gap
        block_w = max(block_w, bw)
    if not specs:
        return [], [], 0, 0
    if total_h > content_h:
        return None
    y = 0
    positions_out = []
    groups_out = []
    for spec in specs:
        y += group_gap
        title_y = y
        y += title_h
        shift = (block_w - spec["block_w"]) // 2
        for (px, py) in spec["positions"]:
            positions_out.append((px + shift, y + py))
        groups_out.append({
            "key": spec["key"], "label": spec["label"], "count": spec["count"],
            "title_y": title_y, "y": y, "block_w": spec["block_w"], "block_h": spec["block_h"],
        })
        y += spec["block_h"]
    return positions_out, groups_out, block_w, y


def inferred_views_note(model: dict) -> str:
    """step2 镜像推定提示（如只上传右视 → 左侧按右视镜像推定）。"""
    modeling = (model or {}).get("modeling") or {}
    inferred = modeling.get("inferred_views") or []
    if not inferred:
        return ""
    labels = {"left_from_right": "左侧按右视镜像推定",
              "right_from_left": "右侧按左视镜像推定",
              "back_from_front": "背面按正面镜像推定",
              "top_from_bottom": "顶部按底部镜像推定"}
    parts = []
    for item in inferred:
        text = str(item)
        parts.append(labels.get(text, text))
    return "镜像推定：" + "；".join(parts)


PLANE_NORMAL_EXPECT = {"XZ": "Y", "YZ": "X", "XY": "Z", "YROD": "Y"}


def check_single_plane(part: dict) -> tuple:
    """校验「单平面件」：plane 与 normal 一致，且该件在法向只有 1 个坐标。

    返回 (ok, detail)。v4 用户要求每片只在一个平面上，不可折面。
    """
    plane = str(part.get("plane") or "XZ").upper()
    expected = PLANE_NORMAL_EXPECT.get(plane)
    if expected is None:
        return False, f"未知 plane {plane}"
    normal = str(part.get("normal") or "").upper()
    if normal and normal != expected:
        return False, f"plane={plane} 但 normal={normal}（应为 {expected}）"
    axis = {"X": 0, "Y": 1, "Z": 2}[expected]
    origin = part.get("origin") or [0, 0, 0]
    coords = set()
    rows = part.get("grid") or []
    for row, line in enumerate(rows):
        for col, value in enumerate(line):
            if not (isinstance(value, int) and value >= 0):
                continue
            if plane == "XZ":
                coords.add(int(origin[1]))
            elif plane == "YZ":
                coords.add(int(origin[0]))
            elif plane == "XY":
                coords.add(int(origin[2]))
            else:
                coords.add(int(origin[1]))
    if len(coords) > 1:
        return False, f"法向坐标不唯一 {sorted(coords)[:4]}"
    return True, "单平面"


def _local_from_world(part: dict, xyz) -> tuple:
    """世界格 -> 件内 (row, col)；不适用时返回 None。"""
    try:
        x, y, z = (int(xyz[0]), int(xyz[1]), int(xyz[2]))
    except (TypeError, ValueError, IndexError):
        return None
    ox, oy, oz = (int(v) for v in (part.get("origin") or [0, 0, 0]))
    plane = str(part.get("plane") or "XZ").upper()
    rows = int(part.get("rows") or 0)
    cols = int(part.get("cols") or 0)
    if plane == "XZ":
        row, col = oz - z, x - ox
    elif plane == "YZ":
        row, col = oz - z, y - oy
    elif plane == "XY":
        row, col = y - oy, x - ox
    else:
        row, col = 0, y - oy
    if 0 <= row < rows and 0 <= col < cols:
        return (row, col)
    return None


def part_slot_cells(part: dict) -> set:
    """该件的「梳齿槽位」件内 (row, col) 集合（v4 真槽，用于图纸画 □）。

    优先显式字段：part.slots_local / slotsLocal（件内 [[row,col]]）、
    part.slot_cells / slots（世界坐标 [[x,y,z]] 或 [[x,z]]）；
    其次 interlocks[].slot_cells / slots_cells（世界坐标）；
    最后启发式：bbox 内 -1 且上下或左右两侧都有实格（槽通常在边缘内侧）。
    """
    out = set()
    rows = int(part.get("rows") or 0)
    cols = int(part.get("cols") or 0)
    plane = str(part.get("plane") or "XZ").upper()

    def add_local_2x2(cell):
        try:
            r, c = int(cell[0]), int(cell[1])
        except (TypeError, ValueError, IndexError):
            return
        if 0 <= r < rows and 0 <= c < cols:
            out.add((r, c))

    for key in ("slots_local", "slotsLocal", "slot_cells_local"):
        for cell in part.get(key) or []:
            add_local_2x2(cell)
    for key in ("slot_cells", "slots_cells", "slots"):
        data = part.get(key)
        if not isinstance(data, (list, tuple)):
            continue
        for cell in data:
            if not isinstance(cell, (list, tuple)) or len(cell) < 2:
                continue
            if len(cell) >= 3:
                local = _local_from_world(part, cell)
                if local:
                    out.add(local)
            else:
                # 2 元组可能是世界 [x,z]/[y,z]/[x,y] 或件内 [row,col]；先按世界映射，失败再按件内
                if plane == "XZ":
                    world = (int(cell[0]), int(part.get("origin", [0, 0, 0])[1]), int(cell[1]))
                elif plane == "YZ":
                    world = (int(part.get("origin", [0, 0, 0])[0]), int(cell[0]), int(cell[1]))
                elif plane == "XY":
                    world = (int(cell[0]), int(cell[1]), int(part.get("origin", [0, 0, 0])[2]))
                else:
                    world = None
                local = _local_from_world(part, world) if world else None
                if local:
                    out.add(local)
                else:
                    add_local_2x2(cell)
    for item in part.get("interlocks") or []:
        for key in ("slot_cells", "slots_cells", "slotCells"):
            for cell in item.get(key) or []:
                local = _local_from_world(part, cell) if isinstance(cell, (list, tuple)) and len(cell) >= 3 else None
                if local:
                    out.add(local)
    if not out:
        # 启发式：-1 且左&右 或 上&下 都有实格 → 视为槽
        grid = part.get("grid") or []
        for r in range(rows):
            for c in range(cols):
                value = grid[r][c] if r < len(grid) and c < len(grid[r]) else -1
                if isinstance(value, int) and value >= 0:
                    continue
                def filled(rr, cc):
                    return (0 <= rr < rows and 0 <= cc < cols and rr < len(grid)
                            and cc < len(grid[rr]) and isinstance(grid[rr][cc], int)
                            and grid[rr][cc] >= 0)
                if (filled(r, c - 1) and filled(r, c + 1)) or (filled(r - 1, c) and filled(r + 1, c)):
                    out.add((r, c))
    return out


def plane_is_rod(part: dict) -> bool:
    return str(part.get("plane") or "").upper() == "YROD"


COMB_TYPES = {"comb", "slot", "edge_lock", "teeth"}


def part_comb_stats(part: dict) -> dict:
    """梳齿/槽统计 + 咬合对象（v4 interlocks；兼容 type=comb/slot/edge_lock）。"""
    teeth = 0
    slots = 0
    pairs = []
    for item in part.get("interlocks") or []:
        typ = str(item.get("type") or "comb").lower()
        if typ not in COMB_TYPES:
            continue
        t = int(item.get("teeth") or 0)
        sl = item.get("slots")
        if isinstance(sl, (int, float)):
            s_count = int(sl)
        elif isinstance(sl, (list, tuple)):
            s_count = len(sl)
        else:
            s_count = None
        teeth += t
        if s_count:
            slots += s_count
        if item.get("with"):
            pairs.append({"with": str(item.get("with")), "teeth": t, "slots": s_count})
    teeth = int(part.get("teeth_total") or teeth)
    slots = int(part.get("slots_total") or slots)
    return {"teeth": teeth, "slots": slots, "pairs": pairs,
            "has_comb": teeth > 0 or slots > 0 or bool(pairs)}


def part_has_comb(parts: list) -> bool:
    return any(str(i.get("type") or "").lower() in COMB_TYPES
               for part in (parts or []) for i in (part.get("interlocks") or []))


def order_parts_for_sheet(parts: list) -> list:
    """按 kind 分组 + 装配顺序排序（确定性，供排版/摆豆区使用）。"""
    def key(part):
        try:
            order = int(part.get("assembleOrder") or 0)
        except (TypeError, ValueError):
            order = 0
        return (KIND_ORDER.get(part_kind(part), 9), order, str(part.get("id") or ""))

    return sorted(parts or [], key=key)


# ---------------------------------------------------------------------------
# 纸张
# ---------------------------------------------------------------------------


def paper_geometry(paper: str, orientation: str, dpi: int, settings=None) -> dict:
    settings = settings or {}
    paper = str(paper or "A3")
    orientation = str(orientation or "landscape")
    dpi = int(dpi or 300)
    custom = settings.get("paper_custom_mm")
    if paper == "custom":
        if isinstance(custom, (list, tuple)) and len(custom) >= 2:
            w_mm, h_mm = float(custom[0]), float(custom[1])
        elif isinstance(custom, dict) and custom.get("w_mm") and custom.get("h_mm"):
            w_mm, h_mm = float(custom["w_mm"]), float(custom["h_mm"])
        else:
            w_mm, h_mm = PAPER_SIZES_MM["A3"][1], PAPER_SIZES_MM["A3"][0]
    else:
        w_mm, h_mm = PAPER_SIZES_MM.get(paper, PAPER_SIZES_MM["A3"])
    if orientation == "landscape":
        if h_mm > w_mm:
            w_mm, h_mm = h_mm, w_mm
    else:
        if w_mm > h_mm:
            w_mm, h_mm = h_mm, w_mm
    w_px = int(round(w_mm / MM_PER_INCH * dpi))
    h_px = int(round(h_mm / MM_PER_INCH * dpi))
    return {
        "name": paper,
        "w_mm": round(w_mm, 2),
        "h_mm": round(h_mm, 2),
        "orientation": orientation,
        "dpi": dpi,
        "w_px": w_px,
        "h_px": h_px,
    }


def mm_to_px(mm: float, dpi: int) -> int:
    return int(round(float(mm) / MM_PER_INCH * int(dpi)))


def px_to_mm(px: float, dpi: int) -> float:
    return round(float(px) * MM_PER_INCH / int(dpi), 2)


def paper_chain(paper: str) -> list:
    if paper == "custom":
        return ["custom"]
    return list(PAPER_UPGRADE.get(paper, ["A3", "A2", "A1"]))


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------


def save_pdf(image: Image.Image, pdf_path, dpi: int) -> Path:
    """保存单页 PDF：像素 @dpi 即真实纸幅；Pillow 写入 MediaBox=px*72/dpi。"""
    pdf_path = Path(pdf_path)
    ensure_dir(pdf_path.parent)
    img = image.convert("RGB")
    img.save(str(pdf_path), "PDF", resolution=int(dpi), quality=95)
    return pdf_path


def inspect_pdf(pdf_path) -> dict:
    """不依赖 pypdf：解析 PDF 里的 /Type /Page 计数与 MediaBox 纸幅（毫米）。"""
    try:
        data = Path(pdf_path).read_bytes()
    except Exception as exc:
        return {"ok": False, "error": f"无法读取 PDF: {exc}"}
    pages = data.count(b"/Type /Page") - data.count(b"/Type /Pages")
    w_mm = h_mm = None
    match = re.search(rb"/MediaBox\s*\[\s*([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)\s*\]", data)
    if match:
        x0, y0, x1, y1 = (float(match.group(i)) for i in range(1, 5))
        w_mm = round(abs(x1 - x0) * MM_PER_INCH / 72.0, 2)
        h_mm = round(abs(y1 - y0) * MM_PER_INCH / 72.0, 2)
    return {
        "ok": pages == 1 and w_mm is not None,
        "pages": pages,
        "w_mm": w_mm,
        "h_mm": h_mm,
        "bytes": len(data),
    }


# ---------------------------------------------------------------------------
# 货架装箱（shelf packing）
# ---------------------------------------------------------------------------


def pack_shelf(rects: list, content_w: int, content_h: int, hgap: int = 0, vgap: int = 0,
               center_rows: bool = True):
    """把 [(w,h), ...] 装进 content_w x content_h 的货架。

    返回 (positions, block_w, block_h)；positions[i] = (x, y) 与输入同序。
    放不下返回 None。排序：先高后宽（同高按宽降序），确定性。
    center_rows=True 时每行在 block 宽度内水平居中（纯平移，不影响碰撞）。
    """
    n = len(rects)
    if n == 0:
        return [], 0, 0
    if content_w <= 0 or content_h <= 0:
        return None
    order = sorted(range(n), key=lambda i: (-rects[i][1], -rects[i][0], i))
    positions = [None] * n
    rows = []          # [(y, shelf_h, [idx,...])]
    x = 0
    y = 0
    shelf_h = 0
    row_items = []
    block_w = 0
    for idx in order:
        w, h = int(rects[idx][0]), int(rects[idx][1])
        if w > content_w or h > content_h:
            return None
        if x > 0 and x + w > content_w:
            rows.append((y, shelf_h, row_items))
            y += shelf_h + vgap
            x = 0
            shelf_h = 0
            row_items = []
        if y + h > content_h:
            return None
        positions[idx] = (x, y)
        row_items.append(idx)
        x += w + hgap
        shelf_h = max(shelf_h, h)
        block_w = max(block_w, max(0, x - hgap))
    rows.append((y, shelf_h, row_items))
    block_h = min(content_h, y + shelf_h)
    if block_h > content_h:
        return None
    if center_rows:
        for (row_y, _shelf_h, items) in rows:
            if not items:
                continue
            row_x0 = min(positions[i][0] for i in items)
            row_x1 = max(positions[i][0] + int(rects[i][0]) for i in items)
            shift = (block_w - (row_x1 - row_x0)) // 2 - row_x0
            if shift:
                for i in items:
                    px, py = positions[i]
                    positions[i] = (px + shift, py)
    return positions, block_w, block_h


# ---------------------------------------------------------------------------
# 零件卡片（步骤 3 与步骤 4 摆豆区复用）
# ---------------------------------------------------------------------------

CARD_STYLE = {
    "pad": 10,
    "title_px": 30,
    "meta_px": 22,
    "orient_px": 22,
    "legend_px": 20,
    "gap": 5,
    "border": 2,
    "paper_bg": (252, 250, 245),
    "card_bg": (255, 254, 250),
    "card_border": (208, 198, 184),
    "grid_border": (96, 84, 70),
    "grid_line_empty": (214, 206, 194),
    "empty_dot": (176, 166, 152),
    "slot_fill": (244, 240, 231),
    "slot_mark": (120, 96, 72),
    "hole_fill": (247, 244, 237),
    "hole_ring": (120, 108, 94),
    "title_color": (36, 28, 20),
    "meta_color": (92, 80, 66),
}


def _style_for(style=None, scale: float = 1.0) -> dict:
    merged = dict(CARD_STYLE)
    if style:
        merged.update(style)
    if scale != 1.0:
        for key in ("pad", "title_px", "meta_px", "orient_px", "legend_px", "gap", "border"):
            merged[key] = max(2, int(round(merged[key] * scale)))
    return merged


def _legend_lines(draw, part, palette, symbols, font, max_w, max_lines=3):
    local = part.get("localPalette") or []
    items = []
    for entry in local:
        sym = entry.get("symbol") or ""
        code = entry.get("code") or ""
        count = entry.get("count")
        if not sym:
            continue
        items.append(f"{sym}={code}" + (f"({count})" if count is not None else ""))
    if not items:
        return []
    text = "符号 " + " · ".join(items)
    lines = wrap_text(draw, text, font, max_w)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = ellipsize(draw, lines[-1] + "…", font, max_w)
    return lines


def _interlock_lines(part, font, max_w, max_lines=1, detail=False):
    """互锁说明行：默认只列互锁件号（v2 件多时控制卡片宽度/高度）。

    detail=True 时附类型/齿数/缝长（调试用）。
    """
    interlocks = part.get("interlocks") or []
    if not interlocks:
        return []
    typ_labels = {"comb": "梳齿", "slot": "槽", "bridge": "桥接", "clip": "H卡",
                  "edge": "封边", "tie": "锁条"}
    items = []
    for item in interlocks:
        with_id = str(item.get("with") or "?")
        typ = str(item.get("type") or "comb")
        if detail:
            label = f"{with_id}({typ_labels.get(typ, typ)}"
            teeth = item.get("teeth")
            seam = item.get("seam") or []
            if teeth:
                label += f",齿{teeth}"
            if seam:
                label += f",缝{len(seam)}"
            label += ")"
        else:
            label = with_id
            if typ not in ("comb", "slot"):
                label += f"[{typ_labels.get(typ, typ)}]"
        items.append(label)
    text = "互锁 " + "·".join(items)
    lines = wrap_text(ImageDraw.Draw(Image.new("RGB", (8, 8))), text, font, max_w)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = ellipsize(ImageDraw.Draw(Image.new("RGB", (8, 8))),
                              lines[-1] + "…", font, max_w)
    return lines


def _part_meta_text(part) -> tuple:
    """卡片三行说明：类型/尺寸/份数、互锁/插入方向、朝向。"""
    plane = str(part.get("plane") or "XZ").upper()
    cols = int(part.get("cols") or 0)
    rows = int(part.get("rows") or 0)
    qty = int(part.get("qty") or 1)
    kind = part_kind(part)
    kind_txt = KIND_LABELS.get(kind, kind)
    if plane == "YROD":
        line1 = f"{kind_txt} · YROD 销 · 长 {cols} 格 · 份数 {qty}"
        line2 = "沿 Y 穿入 · 第 0 格 = 前脸"
        orient = PLANE_HINTS["YROD"]
        return line1, line2, orient
    layer = part.get("layer")
    layer_txt = ""
    if layer is not None:
        axis = {"XZ": "y", "YZ": "x", "XY": "z"}.get(plane, "layer")
        layer_txt = f" · {axis}={layer}"
    line1 = f"{kind_txt} · {plane} · {cols}×{rows} 格 · 份数 {qty}{layer_txt}"
    interlocks = part.get("interlocks") or []
    if interlocks or part.get("insert_dir"):
        line2 = f"互锁 {len(interlocks)} 处 · 插入 {insert_dir_label(part)} · 每格 1 颗豆"
    else:
        holes = len(part.get("holes") or [])
        line2 = f"孔位 ○×{holes} · 空格=· · 每格 1 颗豆"
    orient = PLANE_HINTS.get(plane, "↑ 朝上边（第 0 行）")
    return line1, line2, orient


class PieceCardLayout:
    """一张零件卡片的布局（像素整数）。

    用「行块列表」驱动：量高（height）与绘制（draw）复用同一份 rows，
    避免出现「估高与实际内容不一致 → 文字/网格溢出卡片」的问题。
    """

    def __init__(self, part, cell_px, palette, symbols, style=None, compact: bool = False,
                 detail: bool = True):
        self.part = part
        self.compact = bool(compact)
        self.detail = bool(detail)
        self.cell_px = max(4, int(cell_px))
        self.style = _style_for(style)
        st = self.style
        self.pad = st["pad"]
        self.gap = st["gap"]
        self.gap_half = max(1, st["gap"] // 2)
        self.title_font = load_font(st["title_px"], bold=True)
        self.meta_font = load_font(st["meta_px"])
        self.orient_font = load_font(st["orient_px"])
        self.legend_font = load_font(st["legend_px"])
        self.symbol_font = load_font(max(10, int(self.cell_px * 0.62)))
        self.empty_font = load_font(max(8, int(self.cell_px * 0.46)))
        self.hole_font = load_font(max(8, int(self.cell_px * 0.5)))
        self.badge_font = load_font(max(12, int(st["title_px"] * 0.72)), bold=True)
        cols = int(part.get("cols") or 0)
        rows = int(part.get("rows") or 0)
        self.cols = cols
        self.rows_n = rows
        self.grid_w = cols * self.cell_px
        self.grid_h = rows * self.cell_px
        self.hole_cells = part_holes_local(part)
        self.kind = part_kind(part)
        self.kind_text = KIND_LABELS.get(self.kind, self.kind)
        self.kind_color = KIND_COLORS.get(self.kind, (100, 96, 88))
        self.single_plane_ok, self.single_plane_detail = check_single_plane(part)
        self.slot_cells = (set() if plane_is_rod(part) else part_slot_cells(part))
        self.comb = part_comb_stats(part)
        self.title = f'{part.get("id", "?")} {part.get("name", "")}'.strip()
        meta1, meta2, orient = _part_meta_text(part)
        self.meta1 = meta1
        self.meta2 = meta2
        self.orient = orient
        dummy = ImageDraw.Draw(Image.new("RGB", (8, 8)))
        self.title_h = text_line_h(self.title_font)
        self.meta_h = text_line_h(self.meta_font)
        self.orient_h = text_line_h(self.orient_font)
        self.legend_h = text_line_h(self.legend_font)
        # 图例（可选）：按卡片网格宽度折行，最多 3 行
        self.legend_lines = []
        if palette is not None and part.get("localPalette"):
            self.legend_lines = _legend_lines(dummy, part, palette, symbols,
                                              self.legend_font, max(160, self.grid_w))
            if len(self.legend_lines) > 3:
                self.legend_lines = self.legend_lines[:3]
        # v2：互锁说明（默认只列互锁件号，避免卡片过宽；detail=True 时带类型/齿数）
        self.interlock_lines = (_interlock_lines(part, self.legend_font, max(160, self.grid_w),
                                                 detail=False)
                                if self.detail else [])
        # v4：梳齿/槽咬合说明（每件最多 2 行，列出与谁咬合、齿数/槽数）
        self.comb_lines = []
        if self.detail and self.comb.get("has_comb"):
            for pair in self.comb.get("pairs") or []:
                if pair.get("slots") is None:
                    self.comb_lines.append(f"咬合 {pair['with']} 齿{pair['teeth']}")
                else:
                    self.comb_lines.append(
                        f"咬合 {pair['with']} 梳齿{pair['teeth']}/槽{pair['slots']}")
            if not self.comb_lines:
                self.comb_lines.append(f"梳齿{self.comb['teeth']}/槽{self.comb['slots']}")
            self.comb_lines = self.comb_lines[:2]
            if self.comb.get("slots"):
                self.comb_lines[0] += " · □=槽位"
        self.plane_note = ("" if plane_is_rod(part) else
                           ("单平面件（法向 1 格）· 不可折面"
                            if self.single_plane_ok else
                            f"单平面件异常：{self.single_plane_detail}"))
        if self.compact:
            # 紧凑模式：只保留「件号 + 类型色点 + 网格」，用于件数很多时的摆豆区兜底
            self.title_font = load_font(max(11, int(st["title_px"] * 0.72)), bold=True)
            self.title_h = text_line_h(self.title_font)
            self.title = str(part.get("id") or "?")
            self.meta1 = self.meta2 = self.orient = ""
            self.legend_lines = []
            self.interlock_lines = []
            self.badge_text = ""
            self.badge_w = 8
            self.badge_h = 8
            self.kind = part_kind(part)
            self.kind_color = KIND_COLORS.get(self.kind, (100, 96, 88))
            if not compact and self.comb.get("has_comb"):
                self.title = (f"{self.title} · 齿{self.comb.get('teeth', 0)}"
                              f"/槽{self.comb.get('slots', 0)}")
            title_w = text_size(dummy, self.title, self.title_font)[0]
            self.inner_w = int(max(self.grid_w, title_w + 16))
            self.rows = [
                ["title_compact", self.title, self.title_font, self.title_h, 2, st["title_color"]],
                ["grid", None, None, self.grid_h, 0, None],
            ]
            self.width = self.inner_w + self.pad * 2
            self.height = self.pad * 2 + self.title_h + 2 + self.grid_h
            self.symbols = symbols or {}
            return
        inner_w = max(self.grid_w,
                      text_size(dummy, self.title, self.title_font)[0],
                      text_size(dummy, meta1, self.meta_font)[0],
                      text_size(dummy, meta2, self.meta_font)[0],
                      text_size(dummy, orient, self.orient_font)[0])
        for line in self.legend_lines + self.interlock_lines + self.comb_lines:
            inner_w = max(inner_w, text_size(dummy, line, self.legend_font)[0])
        if self.plane_note:
            inner_w = max(inner_w, text_size(dummy, self.plane_note, self.meta_font)[0])
        self.badge_text = self.kind_text
        self.badge_w = text_size(dummy, self.badge_text, self.badge_font)[0] + max(12, self.title_h // 2)
        self.badge_h = max(14, int(self.title_h * 0.82))
        inner_w = max(inner_w, text_size(dummy, self.title, self.title_font)[0] + self.badge_w + 12)
        self.inner_w = int(inner_w)
        # 行块：[kind, text, font, 行高, 行后间距, 颜色]
        title_color = st["title_color"]
        meta_color = st["meta_color"]
        extra_lines = list(self.interlock_lines) + list(self.comb_lines) + list(self.legend_lines)
        rows_blocks = [
            ["title", self.title, self.title_font, self.title_h, self.gap, title_color],
            ["text", meta1, self.meta_font, self.meta_h, self.gap_half, meta_color],
            ["text", meta2, self.meta_font, self.meta_h, self.gap_half, meta_color],
        ]
        if self.plane_note:
            rows_blocks.append(["text", self.plane_note, self.meta_font, self.meta_h,
                                self.gap_half, (54, 110, 78) if self.single_plane_ok
                                else (176, 60, 48)])
        rows_blocks.append(["text", orient, self.orient_font, self.orient_h, self.gap,
                            (58, 84, 120)])
        rows_blocks.append(["grid", None, None, self.grid_h, self.gap if extra_lines else 0, None])
        for idx, line in enumerate(extra_lines):
            if idx < len(self.interlock_lines):
                color = (150, 90, 60)
            elif idx < len(self.interlock_lines) + len(self.comb_lines):
                color = (120, 72, 40)
            else:
                color = meta_color
            rows_blocks.append(["text", line, self.legend_font, self.legend_h,
                                0 if idx == len(extra_lines) - 1 else 0, color])
        self.rows = rows_blocks
        self.width = self.inner_w + self.pad * 2
        self.height = self.pad * 2 + sum(r[3] + r[4] for r in self.rows)
        self.symbols = symbols or {}

    # -- 供测试/断言使用：内容底边相对卡片顶部的偏移（含下 padding）--
    def content_height(self) -> int:
        return self.pad * 2 + sum(r[3] + r[4] for r in self.rows)

    def draw(self, draw, x0, y0, palette):
        st = self.style
        x0, y0 = int(x0), int(y0)
        w, h = self.width, self.height
        draw.rounded_rectangle([x0, y0, x0 + w - 1, y0 + h - 1], radius=6,
                               fill=st["card_bg"], outline=st["card_border"], width=st["border"])
        cy = y0 + self.pad
        gx = x0 + (w - self.grid_w) // 2
        for kind, text, font, line_h, gap_after, color in self.rows:
            if kind == "title_compact":
                draw.rectangle([x0 + self.pad, cy + 3, x0 + self.pad + 7, cy + 10],
                               fill=self.kind_color)
                draw_text(draw, (x0 + self.pad + 12, cy), text, font, color)
                cy += line_h + gap_after
                continue
            if kind == "title":
                draw_text(draw, (x0 + self.pad, cy), text, font, color)
                # 类型徽标（主板/锁条/H卡/封边/键）右上角
                bx1 = x0 + w - self.pad
                bx0 = bx1 - self.badge_w
                by0 = cy + max(0, (line_h - self.badge_h) // 2) - 1
                draw.rounded_rectangle([bx0, by0, bx1, by0 + self.badge_h], radius=4,
                                       fill=self.kind_color)
                draw_text(draw, ((bx0 + bx1) // 2, (by0 + by0 + self.badge_h) // 2),
                          self.badge_text, self.badge_font, (255, 255, 255), anchor="mm")
            elif kind == "text":
                draw_text(draw, (x0 + self.pad, cy), text, font, color)
            else:
                self._draw_grid(draw, gx, cy, palette)
            cy += line_h + gap_after
        return (x0, y0, w, h)

    # -- 网格绘制 -------------------------------------------------------
    def _draw_grid(self, draw, gx, gy, palette):
        st = self.style
        cell = self.cell_px
        grid = self.part.get("grid") or []
        holes = self.hole_cells
        for row in range(self.rows_n):
            line = grid[row] if row < len(grid) else []
            for col in range(self.cols):
                p = line[col] if col < len(line) else -1
                x = gx + col * cell
                y = gy + row * cell
                if (row, col) in holes:
                    draw.rectangle([x, y, x + cell - 1, y + cell - 1], fill=st["hole_fill"],
                                   outline=st["grid_line_empty"], width=1)
                    r = max(3, int(cell * 0.30))
                    cx, cy = x + cell // 2, y + cell // 2
                    draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=st["hole_ring"],
                                 width=max(2, cell // 12))
                    continue
                if not isinstance(p, int) or p < 0:
                    is_slot = (row, col) in self.slot_cells
                    draw.rectangle([x, y, x + cell - 1, y + cell - 1],
                                   fill=st["slot_fill"] if is_slot else st["card_bg"],
                                   outline=st["grid_line_empty"], width=1)
                    if is_slot:
                        # 真梳齿槽位：画空心方框 +
                        pad = max(2, cell // 6)
                        draw.rectangle([x + pad, y + pad, x + cell - 1 - pad, y + cell - 1 - pad],
                                       outline=st["slot_mark"], width=max(2, cell // 10))
                        if cell >= 18:
                            draw_text(draw, (x + cell // 2, y + cell // 2 + 1), "□",
                                      self.empty_font, st["slot_mark"], anchor="mm")
                    else:
                        draw_text(draw, (x + cell // 2, y + cell // 2 + 1), "·",
                                  self.empty_font, st["empty_dot"], anchor="mm")
                    continue
                entry = palette_entry(palette, p)
                rgb = entry["rgb"]
                draw.rectangle([x, y, x + cell - 1, y + cell - 1], fill=rgb,
                               outline=shade(rgb, 0.82), width=1)
                symbol = self.symbols.get(p, "")
                if symbol and cell >= 12:
                    draw_text(draw, (x + cell // 2, y + cell // 2), symbol, self.symbol_font,
                              text_on(rgb), anchor="mm")
        draw.rectangle([gx - 1, gy - 1, gx + self.grid_w, gy + self.grid_h],
                       outline=st["grid_border"], width=max(2, st["border"]))


def build_card_layouts(parts: list, cell_px: int, palette, symbols, style=None) -> list:
    return [PieceCardLayout(part, cell_px, palette, symbols, style) for part in parts]


# ---------------------------------------------------------------------------
# 颜色用量表（步骤 3/4 共用；render.render_legend 使用同一数据）
# ---------------------------------------------------------------------------


def legend_rows(entries: list, palette: list) -> list:
    """图例行：符号 / 色块 / 色号 / 颗数。"""
    rows = []
    for e in entries:
        rgb = hex_to_rgb(e.get("hex")) or fallback_color(0)
        rows.append({
            "symbol": e.get("symbol", ""),
            "code": e.get("code", ""),
            "hex": rgb_to_hex(rgb),
            "rgb": rgb,
            "count": int(e.get("count") or 0),
        })
    return rows


# ---------------------------------------------------------------------------
# 校准尺
# ---------------------------------------------------------------------------


def draw_ruler(draw, x0, y0, bead_mm: float, dpi: int, cells: int = 10, font=None,
               color=(62, 54, 44), label="校准尺", max_width=None) -> dict:
    """画 0–10 格实尺（按 bead_mm 的真实物理长度）。返回 {w,h,baseline_y}。"""
    font = font or load_font(20)
    bead_mm = float(bead_mm or 5.0)
    if bead_mm <= 0:
        bead_mm = 5.0
    px_per_cell = bead_mm / MM_PER_INCH * int(dpi)
    if max_width and px_per_cell * cells > max_width:
        px_per_cell = max_width / cells
    x0, y0 = int(x0), int(y0)
    bar_y = int(y0 + 2)
    label_h = text_line_h(font)
    draw_text(draw, (x0, bar_y), f"{label} 0–{cells} 格（每格 {bead_mm:g} mm 实尺）", font, color)
    base_y = bar_y + label_h + 4
    total_w = int(round(px_per_cell * cells))
    draw.line([x0, base_y, x0 + total_w, base_y], fill=color, width=2)
    for i in range(cells + 1):
        x = int(round(x0 + px_per_cell * i))
        tick = 10 if i % 5 == 0 else 6
        draw.line([x, base_y - tick, x, base_y], fill=color, width=2)
        draw_text(draw, (x, base_y + 2), str(i), font, color, anchor="mt")
    return {"w": total_w + 2, "h": label_h + 4 + 12 + label_h, "baseline_y": base_y, "px_per_cell": px_per_cell}


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------


def safe_call(fn, *args, **kwargs):
    """执行可选能力（如 blender 连接器），异常时返回 (None, err)。"""
    try:
        return fn(*args, **kwargs), None
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}: {exc}"


def traceback_text() -> str:
    return traceback.format_exc()
