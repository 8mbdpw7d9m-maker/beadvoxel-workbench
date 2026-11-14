#!/usr/bin/env python3
"""MagicaVoxel ``.vox`` v150 读写（SIZE / XYZI / RGBA）。

文件结构::

    "VOX " + int32(version=150)
    MAIN  chunk (content=0, children=其余 chunk 字节数)
      SIZE  chunk  content: int32 x, int32 y, int32 z
      XYZI  chunk  content: int32 n, n × (u8 x, u8 y, u8 z, u8 colorIndex)  # 索引从 1 开始
      RGBA  chunk  content: 256 × (u8 r, u8 g, u8 b, u8 a)  # 第 i 个颜色 = colorIndex i

**坐标约定（与 tools/connectors/vengi.py 对齐，并经 voxconvert 实测）**：
MagicaVoxel ``.vox`` 是 **Z 向上**右手系：``x`` 向右、``y`` 向后（前脸→后脑）、``z`` 向上，
正好等于项目世界坐标 (x, y, z)。因此::

    .vox SIZE   = (W, D, H)   # 注意是 (宽, 深, 高)，不是 (宽, 高, 深)
    .vox voxel  = (x, y, z)   # 与世界坐标一致，无需换轴
    colorIndex  = p + 1       # p 为 model.palette 下标（0 起）

验证方式：vengi/voxconvert 把 .vox 读入内部 Y-up 场景时会做 (x,y,z)→(x,z,y)，
导出 OBJ 的包围盒为 (W, H, D)，即模型在 vengi/MagicaVoxel 里是正立的。
"""
from __future__ import annotations

import struct
from pathlib import Path

VOX_VERSION = 150
_CHUNK_HEADER = struct.Struct("<4sii")
_MAX_DIM = 2000          # 远大于本项目 48×8×48，仅作防御性校验
_MAX_VOXELS = 2 ** 32 - 1


class VoxFormatError(Exception):
    """非法 .vox 数据。"""


def _rgba_bytes(rgb: tuple[int, int, int]) -> bytes:
    r, g, b = (max(0, min(255, int(v))) for v in rgb[:3])
    return bytes((r, g, b, 255))


def _chunk(chunk_id: bytes, content: bytes, children: bytes = b"") -> bytes:
    return _CHUNK_HEADER.pack(chunk_id, len(content), len(children)) + content + children


def build_vox_bytes(size: tuple[int, int, int],
                    voxels: list[tuple[int, int, int, int]],
                    palette_rgb: list[tuple[int, int, int]]) -> bytes:
    """生成 .vox 字节串。

    ``size`` = (W, D, H)（Z-up：宽、深、高）；``voxels`` = 世界坐标 (x, y=前后, z=上)
    + 1 起颜色索引。
    """
    sx, sy, sz = (int(v) for v in size)
    for name, v in (("x", sx), ("y", sy), ("z", sz)):
        if not (1 <= v <= _MAX_DIM):
            raise VoxFormatError(f"尺寸 {name}={v} 超出 v150 支持范围 1..{_MAX_DIM}")
    if not palette_rgb:
        raise VoxFormatError("调色板为空")
    if len(palette_rgb) > 255:
        raise VoxFormatError(f"v150 单模型最多 255 色，当前 {len(palette_rgb)}")
    n = len(voxels)
    if n > _MAX_VOXELS:
        raise VoxFormatError(f"体素过多：{n}")
    # 颜色索引必须从 1 开始且不超过调色板长度
    packed = bytearray()
    prev = None
    for vox in voxels:
        x, y, z, ci = (int(v) for v in vox)
        if not (0 <= x < sx and 0 <= y < sy and 0 <= z < sz):
            raise VoxFormatError(f"体素坐标越界：{(x, y, z)} / size={(sx, sy, sz)}")
        if not (1 <= ci <= len(palette_rgb)):
            raise VoxFormatError(f"颜色索引 {ci} 超出 1..{len(palette_rgb)}")
        key = (x, y, z)
        if prev is not None and key == prev:
            raise VoxFormatError(f"体素重复：{key}")
        prev = key
        packed += bytes((x, y, z, ci))

    size_chunk = _chunk(b"SIZE", struct.pack("<iii", sx, sy, sz))
    xyzi_chunk = _chunk(b"XYZI", struct.pack("<i", n) + bytes(packed))
    rgba = bytearray(256 * 4)
    for i, rgb in enumerate(palette_rgb):
        rgba[i * 4:(i + 1) * 4] = _rgba_bytes(tuple(rgb))
    rgba_chunk = _chunk(b"RGBA", bytes(rgba))
    children = size_chunk + xyzi_chunk + rgba_chunk
    main = _chunk(b"MAIN", b"", children)
    return b"VOX " + struct.pack("<i", VOX_VERSION) + main


def write_vox(path: Path, size: tuple[int, int, int],
              voxels: list[tuple[int, int, int, int]],
              palette_rgb: list[tuple[int, int, int]]) -> dict:
    """写 .vox 文件（原子写：先写 ``*.tmp`` 再 rename）。

    体素会先按 ``(x,y,z)`` 排序，保证同输入得到字节级一致的文件。
    返回 ``{"path", "bytes", "voxels", "colors", "size"}``。
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted((tuple(int(v) for v in vox) for vox in voxels), key=lambda t: (t[0], t[1], t[2], t[3]))
    data = build_vox_bytes(size, ordered, palette_rgb)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as f:
        f.write(data)
    import os
    os.replace(tmp, path)
    return {"path": str(path), "bytes": len(data), "voxels": len(ordered),
            "colors": len(palette_rgb), "size": list(size)}


def read_vox_bytes(data: bytes) -> dict:
    """解析 .vox 字节串；返回 model / 调色板 / chunk 列表。"""
    if len(data) < 8 or data[:4] != b"VOX ":
        raise VoxFormatError("不是 .vox 文件（缺少 'VOX ' magic）")
    version = struct.unpack_from("<i", data, 4)[0]
    pos = 8
    size = None
    raw_voxels: list[tuple[int, int, int, int]] = []
    palette = [(0, 0, 0, 0)] * 256
    chunk_ids: list[str] = []
    seen_main = False
    while pos + 12 <= len(data):
        cid, content_size, children_size = _CHUNK_HEADER.unpack_from(data, pos)
        pos += 12
        if content_size < 0 or children_size < 0 or pos + content_size + children_size > len(data):
            raise VoxFormatError(f"chunk 大小越界：{cid!r}")
        content = data[pos:pos + content_size]
        # 注意：children 是后续 chunk（也在同一字节流里），只跳过 content；
        # MAIN 的 children_size 只用于声明子块总长度，不能把子块一起跳过。
        pos += content_size
        name = cid.decode("ascii", "replace")
        chunk_ids.append(name)
        if cid == b"MAIN":
            seen_main = True
        elif cid == b"SIZE":
            if len(content) < 12:
                raise VoxFormatError("SIZE chunk 过短")
            size = struct.unpack_from("<iii", content, 0)
        elif cid == b"XYZI":
            if len(content) < 4:
                raise VoxFormatError("XYZI chunk 过短")
            n = struct.unpack_from("<i", content, 0)[0]
            if n < 0 or 4 + n * 4 > len(content):
                raise VoxFormatError(f"XYZI 体素数非法：{n}")
            raw = content[4:4 + n * 4]
            raw_voxels = [tuple(raw[i:i + 4]) for i in range(0, n * 4, 4)]
        elif cid == b"RGBA":
            if len(content) < 256 * 4:
                raise VoxFormatError("RGBA chunk 过短")
            palette = [tuple(content[i * 4:(i + 1) * 4]) for i in range(256)]
    if not seen_main:
        raise VoxFormatError("缺少 MAIN chunk")
    if size is None:
        raise VoxFormatError("缺少 SIZE chunk")
    return {
        "version": version,
        "size": [int(v) for v in size],
        "voxels": [(int(x), int(y), int(z), int(ci)) for x, y, z, ci in raw_voxels],
        "palette": palette,
        "chunk_ids": chunk_ids,
    }


def read_vox(path: Path) -> dict:
    with open(Path(path), "rb") as f:
        return read_vox_bytes(f.read())


__all__ = [
    "VOX_VERSION",
    "VoxFormatError",
    "build_vox_bytes",
    "read_vox",
    "read_vox_bytes",
    "write_vox",
]
