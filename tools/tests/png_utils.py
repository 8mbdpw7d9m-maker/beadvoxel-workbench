"""纯标准库 PNG 读取/统计（不依赖 Pillow），用于连接器自测断言渲染产物。

只支持连接器实际用到的格式：8-bit、非隔行、RGB(2)/RGBA(6)（Blender 输出 RGBA）。
提供：
    read_png_rgba(path) -> {"w","h","rgba"(bytes/bytearray), "color_type"}  # rgba 统一 4 通道
    color_stats(path)   -> {"opaque", "transparent", "magenta", "distinct_colors", "w", "h"}
    count_rgb(path, rgb, tolerance=0) -> int
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

_PNG_SIG = b"\x89PNG\r\n\x1a\n"


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _unfilter(raw: bytes, width: int, height: int, bpp: int) -> bytearray:
    stride = width * bpp
    out = bytearray(height * stride)
    prev = bytearray(stride)
    pos = 0
    for row in range(height):
        filter_type = raw[pos]
        pos += 1
        line = bytearray(raw[pos:pos + stride])
        pos += stride
        if filter_type == 0:
            pass
        elif filter_type == 1:  # Sub
            for i in range(bpp, stride):
                line[i] = (line[i] + line[i - bpp]) & 0xFF
        elif filter_type == 2:  # Up
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 0xFF
        elif filter_type == 3:  # Average
            for i in range(stride):
                left = line[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif filter_type == 4:  # Paeth
            for i in range(stride):
                left = line[i - bpp] if i >= bpp else 0
                up_left = prev[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + _paeth(left, prev[i], up_left)) & 0xFF
        else:
            raise ValueError(f"不支持的 PNG filter: {filter_type} (row {row})")
        out[row * stride:(row + 1) * stride] = line
        prev = line
    return out


def read_png_rgba(path):
    data = Path(path).read_bytes()
    if data[:8] != _PNG_SIG:
        raise ValueError(f"不是 PNG: {path}")
    pos = 8
    width = height = bit_depth = color_type = interlace = None
    idat = bytearray()
    while pos + 8 <= len(data):
        length, ctype = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            width, height, bit_depth, color_type, _comp, _filt, interlace = struct.unpack(">IIBBBBB", body)
        elif ctype == b"IDAT":
            idat += body
        elif ctype == b"IEND":
            break
    if not width or not height:
        raise ValueError(f"PNG 缺少 IHDR: {path}")
    if bit_depth != 8 or interlace != 0:
        raise ValueError(f"只支持 8-bit 非隔行 PNG: bit_depth={bit_depth} interlace={interlace}")
    if color_type not in (2, 6):
        raise ValueError(f"只支持 RGB(2)/RGBA(6) PNG: color_type={color_type}")
    channels = 4 if color_type == 6 else 3
    raw = zlib.decompress(bytes(idat))
    expected = height * (1 + width * channels)
    if len(raw) != expected:
        raise ValueError(f"PNG 数据长度异常: {len(raw)} != {expected}")
    pixels = _unfilter(raw, width, height, channels)
    if channels == 3:
        rgba = bytearray(width * height * 4)
        for i in range(width * height):
            rgba[i * 4:i * 4 + 3] = pixels[i * 3:i * 3 + 3]
            rgba[i * 4 + 3] = 255
        pixels = rgba
    return {"w": width, "h": height, "rgba": bytes(pixels), "color_type": color_type}


def color_stats(path):
    info = read_png_rgba(path)
    w, h, rgba = info["w"], info["h"], info["rgba"]
    opaque = 0
    transparent = 0
    magenta = 0
    distinct = set()
    total = w * h
    for i in range(total):
        r, g, b, a = rgba[i * 4], rgba[i * 4 + 1], rgba[i * 4 + 2], rgba[i * 4 + 3]
        if a == 0:
            transparent += 1
            continue
        opaque += 1
        distinct.add((r, g, b))
        if r > 240 and g < 40 and b > 240:
            magenta += 1
    return {
        "w": w, "h": h, "opaque": opaque, "transparent": transparent,
        "magenta": magenta, "distinct_colors": len(distinct),
    }


def count_rgb(path, rgb, tolerance=0):
    info = read_png_rgba(path)
    rgba = info["rgba"]
    target = tuple(int(v) for v in rgb)
    count = 0
    for i in range(0, len(rgba), 4):
        if rgba[i + 3] == 0:
            continue
        if all(abs(rgba[i + k] - target[k]) <= tolerance for k in range(3)):
            count += 1
    return count


def opaque_bbox(path):
    """不透明像素的外接框 (minx, miny, maxx, maxy)，可用于检查视图内容范围。"""
    info = read_png_rgba(path)
    w, h, rgba = info["w"], info["h"], info["rgba"]
    minx, miny, maxx, maxy = w, h, -1, -1
    for y in range(h):
        row = y * w * 4
        for x in range(w):
            if rgba[row + x * 4 + 3] != 0:
                if x < minx:
                    minx = x
                if x > maxx:
                    maxx = x
                if y < miny:
                    miny = y
                if y > maxy:
                    maxy = y
    if maxx < 0:
        return None
    return (minx, miny, maxx, maxy)
