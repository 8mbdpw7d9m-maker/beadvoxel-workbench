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
    """从零件网格 + step2 统计恢复全局符号。

    返回 (entries 按 count 降序, symbols_by_p)。
    规则：优先用 step2 stats.by_color 里已分配的 symbol（跨步骤一致）；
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
    path = Path(project_dir) / "step1" / "model.json"
    model = load_json(path)
    if not isinstance(model, dict):
        return None, path
    return model, path


def load_parts(project_dir):
    path = Path(project_dir) / "step2" / "parts.json"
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
    """遍历件的非空格，返回 (row, col, p, world_xyz)。"""
    origin = part.get("origin") or [0, 0, 0]
    ox, oy, oz = int(origin[0]), int(origin[1]), int(origin[2])
    grid = part.get("grid") or []
    for row, line in enumerate(grid):
        for col, p in enumerate(line):
            if isinstance(p, int) and p >= 0:
                if part.get("plane") == "YROD":
                    yield row, col, p, (ox, oy + col, oz)
                else:
                    yield row, col, p, (ox + col, oy, oz - row)


def part_bead_count(part: dict) -> int:
    return sum(1 for _ in grid_cells_world(part))


def part_holes_world(part: dict) -> list:
    return [tuple(int(v) for v in h) for h in (part.get("holes") or []) if isinstance(h, (list, tuple)) and len(h) >= 2]


def part_holes_local(part: dict) -> set:
    """把 holes 世界坐标转成件内 (row, col)（row 0=最上一行）。"""
    origin = part.get("origin") or [0, 0, 0]
    ox, oy, oz = int(origin[0]), int(origin[1]), int(origin[2])
    cols = int(part.get("cols") or 0)
    rows = int(part.get("rows") or 0)
    out = set()
    for hx, hz in part_holes_world(part):
        col = hx - ox
        row = oz - hz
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


def _part_meta_text(part) -> tuple:
    plane = str(part.get("plane") or "XZ")
    cols = int(part.get("cols") or 0)
    rows = int(part.get("rows") or 0)
    qty = int(part.get("qty") or 1)
    holes = len(part.get("holes") or [])
    if plane == "YROD":
        line1 = f"YROD 销 · 长 {cols} 格 · 份数 {qty}"
        line2 = "沿 Y 穿入 · 第 0 格 = 前脸"
        orient = "← 前脸 y=0 · 后脑 y=D-1 →"
    else:
        layer = part.get("layer")
        layer_txt = f" · y={layer}" if layer is not None else ""
        line1 = f"{plane} · {cols}×{rows} 格 · 份数 {qty}{layer_txt}"
        line2 = f"孔位 ○×{holes} · 空格=· · 每格 1 颗豆"
        orient = "↑ 朝上边（第 0 行）"
    return line1, line2, orient


class PieceCardLayout:
    """一张零件卡片的布局（像素整数）。

    用「行块列表」驱动：量高（height）与绘制（draw）复用同一份 rows，
    避免出现「估高与实际内容不一致 → 文字/网格溢出卡片」的问题。
    """

    def __init__(self, part, cell_px, palette, symbols, style=None):
        self.part = part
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
        cols = int(part.get("cols") or 0)
        rows = int(part.get("rows") or 0)
        self.cols = cols
        self.rows_n = rows
        self.grid_w = cols * self.cell_px
        self.grid_h = rows * self.cell_px
        self.hole_cells = part_holes_local(part)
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
        inner_w = max(self.grid_w,
                      text_size(dummy, self.title, self.title_font)[0],
                      text_size(dummy, meta1, self.meta_font)[0],
                      text_size(dummy, meta2, self.meta_font)[0],
                      text_size(dummy, orient, self.orient_font)[0])
        for line in self.legend_lines:
            inner_w = max(inner_w, text_size(dummy, line, self.legend_font)[0])
        self.inner_w = int(inner_w)
        # 行块：[kind, text, font, 行高, 行后间距, 颜色]
        title_color = st["title_color"]
        meta_color = st["meta_color"]
        rows_blocks = [
            ["text", self.title, self.title_font, self.title_h, self.gap, title_color],
            ["text", meta1, self.meta_font, self.meta_h, self.gap_half, meta_color],
            ["text", meta2, self.meta_font, self.meta_h, self.gap, meta_color],
            ["text", orient, self.orient_font, self.orient_h, self.gap, (58, 84, 120)],
            ["grid", None, None, self.grid_h,
             self.gap if self.legend_lines else 0, None],
        ]
        for idx, line in enumerate(self.legend_lines):
            rows_blocks.append(["text", line, self.legend_font, self.legend_h,
                                0 if idx == len(self.legend_lines) - 1 else 0, meta_color])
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
            if kind == "text":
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
                    draw.rectangle([x, y, x + cell - 1, y + cell - 1], fill=st["card_bg"],
                                   outline=st["grid_line_empty"], width=1)
                    draw_text(draw, (x + cell // 2, y + cell // 2 + 1), "·", self.empty_font,
                              st["empty_dot"], anchor="mm")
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
