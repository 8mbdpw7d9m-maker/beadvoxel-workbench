"""Vengi voxconvert 连接器（vengi-voxel/vengi，开源免费）。

职责边界
--------
- 探测本机 vengi-voxconvert 是否可用（路径/版本/可导出格式/Lua 脚本能力）；
- 读写 MagicaVoxel ``.vox``（v150）：标准库实现，便于工作台确定性生成/校验；
- 用 voxconvert 做读回校验与格式转换（vox ↔ obj/gltf/qb/...）；
- 用 voxconvert 的 Lua 脚本能力生成体素（``--script`` + ``volume:setVoxel``）。

坐标系（**重要**，均已实测，见 docs/CONNECTORS.md）
----------------------------------------------------
工作台契约（CONTRACT.md §2）：X 右 / Y 前脸→后脑 / Z 上；体素整数格
``0≤x<W, 0≤y<D, 0≤z<H``；``.vox`` 的 ``SIZE`` 写作 ``(W, D, H)``（MagicaVoxel Z 向上）。

vengi 内部是 Y-up：``--resize x(right) y(up) z(back)``，Lua 里 volume 的内部坐标
``(x, y, z)_vengi`` 与契约坐标的实测映射为::

    x_vengi = (W-1) - x        # X 轴镜像（vengi 写到 .vox 时会再镜像一次）
    y_vengi = z                # up
    z_vengi = y                # back
    palette_index = p + 1      # 契约 palette 0 起；vengi/`.vox` 色号 1 起

因此 Lua 生成的 ``.vox`` 与契约坐标逐格一致（smoke 测试会逐格比对）。

典型用法::

    import sys; sys.path.insert(0, "tools")
    from connectors import vengi
    print(vengi.probe())
    vengi.generate_vox(model_json_dict, "/path/step1/model.vox")
    vengi.validate_vox("/path/step1/model.vox")
    vengi.convert("model.vox", "preview.obj")
"""

from __future__ import annotations

import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import time
from pathlib import Path

# ---------------------------------------------------------------- 路径常量

TOOLS_DIR = Path(__file__).resolve().parents[1]      # <root>/tools
PROJECT_ROOT = TOOLS_DIR.parent                      # <root>
VENGI_DIR = TOOLS_DIR / "vengi"

#: 依次尝试的 voxconvert 可执行文件（workbench 便携版优先，其次 PATH）
_BINARY_RELATIVE = [
    "voxconvert/vengi-voxconvert.app/Contents/MacOS/vengi-voxconvert",
    "vengi-voxconvert.app/Contents/MacOS/vengi-voxconvert",
    "vengi-voxconvert",
    "voxconvert/vengi-voxconvert",
]

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d+\s+")  # vengi stderr 日志时间戳

# 沙箱不允许写 ~/Library/Application Support/vengi 时 vengi 会刷这两条错误；
# 不影响 voxconvert 实际转换/脚本能力（已实测），单独标注为环境提示而不是失败。
_ENV_NOISE = (
    "Failed to mkdir /Users/",
    "Failed to mkdir /home/",
    "Failed to initialize the filesystem",
    "Could not create home dir",
)


def _is_env_noise(line: str) -> bool:
    return any(needle in line for needle in _ENV_NOISE)


def _error_lines(lines) -> list:
    """从 vengi 日志里挑出真正的错误行（滤掉 home 目录沙箱噪音）。"""
    picked = []
    for line in lines:
        upper = line.upper()
        if _is_env_noise(line):
            continue
        if "ERROR" in upper or "FAILED TO " in upper or "ALREADY EXISTS" in upper:
            picked.append(line)
    return picked

_CACHE = {}  # 进程内缓存 probe 结果


# ---------------------------------------------------------------- 基础工具


def _clean(text: str) -> str:
    """去掉 vengi stderr 的 ANSI 颜色与行首时间戳，保留可读日志。"""
    text = _ANSI_RE.sub("", text or "")
    return _TS_RE.sub("", text)


def _log_lines(proc_result: dict) -> list:
    """从成功/失败的进程结果里取干净的日志行（stderr 是 vengi 的日志通道）。"""
    lines = []
    for line in _clean(proc_result.get("stderr", "")).splitlines():
        line = line.strip()
        if line:
            lines.append(line)
    return lines


def _run(args, timeout=300, cwd=None) -> dict:
    """跑一个子进程，返回统一结构。不 raise（网络/权限/超时都如实返回）。"""
    cmd = [str(a) for a in args]
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd) if cwd else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            env=dict(os.environ),
        )
        return {
            "ok": proc.returncode == 0,
            "rc": proc.returncode,
            "cmd": cmd,
            "stdout": proc.stdout.decode("utf-8", "replace"),
            "stderr": proc.stderr.decode("utf-8", "replace"),
        }
    except subprocess.TimeoutExpired as exc:
        return {
            "ok": False,
            "rc": -1,
            "cmd": cmd,
            "stdout": (exc.stdout or b"").decode("utf-8", "replace") if exc.stdout else "",
            "stderr": f"TIMEOUT after {timeout}s",
            "timeout": True,
        }
    except Exception as exc:  # FileNotFoundError / PermissionError ...
        return {"ok": False, "rc": -1, "cmd": cmd, "stdout": "", "stderr": f"{type(exc).__name__}: {exc}"}


def find_binary() -> Path | None:
    """定位 vengi-voxconvert。优先仓库内 tools/vengi/，其次 PATH。"""
    for rel in _BINARY_RELATIVE:
        candidate = VENGI_DIR / rel
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    for name in ("vengi-voxconvert", "voxconvert"):
        found = shutil.which(name)
        if found:
            return Path(found)
    # 兜底：vengi/ 下任意可执行文件名叫 vengi-voxconvert 的（便携解压目录结构变化时）
    if VENGI_DIR.is_dir():
        for path in sorted(VENGI_DIR.rglob("vengi-voxconvert")):
            if path.is_file() and os.access(path, os.X_OK):
                return path
    return None


def binary_path() -> str | None:
    found = find_binary()
    return str(found) if found else None


# ---------------------------------------------------------------- .vox 读写
# MagicaVoxel v150 最小实现：MAIN 内含 SIZE / XYZI / RGBA 三个 chunk。
# 契约：size {"w","h","d"}，voxels [[x,y,z,p]]，palette [{"code","hex"}...]；p 0 起。
# .vox 落盘：SIZE = (w, d, h)（MagicaVoxel Z-up），颜色索引 = p+1，RGBA[i] 对应色号 i+1。


def _hex_to_rgb(value: str):
    text = str(value).strip().lstrip("#")
    if len(text) == 3:
        text = "".join(c * 2 for c in text)
    if len(text) < 6:
        return None
    try:
        return int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)
    except ValueError:
        return None


def _chunk(chunk_id: bytes, content: bytes = b"", children: bytes = b"") -> bytes:
    return chunk_id + struct.pack("<II", len(content), len(children)) + content + children


def parse_vox(path) -> dict:
    """标准库解析 .vox：返回 version/size/voxels/bbox/palette(RGBA 列表)/chunks。

    size 以契约顺序 [w, h, d] 返回（内部把 .vox 的 (x, y, z) 还原为 (x, z, y)）。
    """
    data = Path(path).read_bytes()
    if len(data) < 8 or data[:4] != b"VOX ":
        raise ValueError(f"不是 MagicaVoxel .vox 文件: {path}")
    out = {
        "path": str(path),
        "version": struct.unpack("<I", data[4:8])[0],
        "size": None,
        "voxels": 0,
        "voxel_list": [],
        "bbox": None,
        "palette": [],
        "chunks": [],
        "bytes": len(data),
    }

    def walk(start: int, end: int):
        pos = start
        while pos + 12 <= end:
            chunk_id = data[pos:pos + 4].decode("ascii", "replace")
            n, m = struct.unpack("<II", data[pos + 4:pos + 12])
            body = data[pos + 12:pos + 12 + n]
            children_start = pos + 12 + n
            pos = children_start + m
            out["chunks"].append(chunk_id)
            if chunk_id == "MAIN":
                walk(children_start, children_start + m)
            elif chunk_id == "SIZE" and len(body) >= 12:
                sx, sy, sz = struct.unpack("<iii", body[:12])
                out["size_raw"] = [sx, sy, sz]
                out["size"] = [sx, sz, sy]  # .vox(x,y,z) -> 契约(w,h,d)
            elif chunk_id == "XYZI" and len(body) >= 4:
                count = struct.unpack("<I", body[:4])[0]
                voxels = []
                for i in range(count):
                    if 4 + i * 4 + 4 > len(body):
                        break
                    x, y, z, c = struct.unpack("<BBBB", body[4 + i * 4:8 + i * 4])
                    voxels.append([x, y, z, c])
                out["voxels"] = len(voxels)
                out["voxel_list"] = voxels
            elif chunk_id == "RGBA" and len(body) >= 256 * 4:
                out["palette"] = [
                    [body[i * 4], body[i * 4 + 1], body[i * 4 + 2], body[i * 4 + 3]]
                    for i in range(256)
                ]

    walk(8, len(data))
    if out["voxel_list"]:
        xs = [v[0] for v in out["voxel_list"]]
        ys = [v[1] for v in out["voxel_list"]]
        zs = [v[2] for v in out["voxel_list"]]
        out["bbox"] = {
            "min": [min(xs), min(ys), min(zs)],
            "max": [max(xs), max(ys), max(zs)],
            "size": [max(xs) - min(xs) + 1, max(ys) - min(ys) + 1, max(zs) - min(zs) + 1],
        }
    return out


def model_to_voxel_set(model: dict) -> dict:
    """把契约 model（model.json）规整成 {(x,y,z): p}，并做基本合法性检查。"""
    size = model.get("size") or {}
    width = int(size.get("w", 0))
    height = int(size.get("h", 0))
    depth = int(size.get("d", 0))
    if width <= 0 or height <= 0 or depth <= 0:
        raise ValueError(f"model.size 非法: {size}")
    palette = model.get("palette") or []
    occupied = {}
    for item in model.get("voxels") or []:
        if len(item) < 4:
            raise ValueError(f"voxel 需要 4 个整数 [x,y,z,p]: {item}")
        x, y, z, p = (int(item[0]), int(item[1]), int(item[2]), int(item[3]))
        if not (0 <= x < width and 0 <= y < depth and 0 <= z < height):
            raise ValueError(f"voxel 越界 ({x},{y},{z})，模型 {width}x{height}x{depth}(w,h,d)")
        if not (0 <= p < len(palette)):
            raise ValueError(f"palette 下标越界 p={p}，共 {len(palette)} 色")
        occupied[(x, y, z)] = p
    return {"size": [width, height, depth], "palette": palette, "occupied": occupied}


def write_vox(model: dict, out_path) -> dict:
    """纯标准库写 MagicaVoxel v150 .vox（确定性、不依赖任何外部程序）。

    契约 layout: size(w,h,d) / voxels[x,y,z,p] / palette[{code,hex}]。
    落盘 .vox: SIZE=(w,d,h)，颜色索引 p+1，RGBA 槽 i = palette[i]。
    """
    normalized = model_to_voxel_set(model)
    width, height, depth = normalized["size"]
    palette = normalized["palette"]
    occupied = normalized["occupied"]
    if not occupied:
        raise ValueError("model.voxels 为空，无法写出 .vox")
    if len(palette) > 255:
        raise ValueError(f".vox 最多 255 色（当前 {len(palette)}）")

    body_voxels = bytearray()
    for (x, y, z), p in sorted(occupied.items(), key=lambda kv: (kv[0][2], kv[0][1], kv[0][0])):
        body_voxels += struct.pack("<BBBB", x, y, z, p + 1)

    size_chunk = _chunk(b"SIZE", struct.pack("<iii", width, depth, height))
    xyzi_chunk = _chunk(b"XYZI", struct.pack("<I", len(occupied)) + bytes(body_voxels))

    rgba = bytearray(256 * 4)
    for i, color in enumerate(palette):
        rgb = _hex_to_rgb(color.get("hex", ""))
        if rgb is None:
            rgb = (0, 0, 0)
        rgba[i * 4:i * 4 + 4] = bytes((rgb[0], rgb[1], rgb[2], 255))
    rgba_chunk = _chunk(b"RGBA", bytes(rgba))

    payload = (
        b"VOX " + struct.pack("<I", 150)
        + _chunk(b"MAIN", b"", size_chunk + xyzi_chunk + rgba_chunk)
    )
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(payload)
    return {
        "ok": True,
        "out": str(out_path),
        "method": "python-stdlib",
        "voxels": len(occupied),
        "size": [width, height, depth],
        "bytes": len(payload),
    }


# ---------------------------------------------------------------- Lua 生成


def _lua_color_hex(hex_value: str) -> tuple:
    rgb = _hex_to_rgb(hex_value) or (0, 0, 0)
    return rgb


def _build_lua_script(normalized: dict) -> str:
    """生成 Lua 脚本：resize 到精确尺寸 + 写调色板 + 逐格 setVoxel。

    实测映射（vengi 内部 Y-up，输出 .vox Z-up）：
        x_vengi = (W-1) - x, y_vengi = z, z_vengi = y, 色号 = p+1
    """
    width, height, depth = normalized["size"]
    palette = normalized["palette"]
    occupied = normalized["occupied"]
    lines = [
        "-- generated by tools/connectors/vengi.py (bead-voxel workbench)",
        "function main(node, region, color)",
        "  local v = node:volume()",
        "  local r = v:region()",
        f"  v:resize({width} - r:width(), {height} - r:height(), {depth} - r:depth())",
        "  local pal = node:palette()",
    ]
    for i, color in enumerate(palette):
        r, g, b = _lua_color_hex(color.get("hex", ""))
        lines.append(f"  pal:setColor({i + 1}, {r}, {g}, {b}, 255)")
    for (x, y, z), p in sorted(occupied.items(), key=lambda kv: (kv[0][2], kv[0][1], kv[0][0])):
        vx = (width - 1) - x
        vy = z
        vz = y
        lines.append(f"  v:setVoxel({vx}, {vy}, {vz}, {p + 1})")
    lines.append("end")
    return "\n".join(lines) + "\n"


def _generate_via_lua(normalized: dict, out_path: Path, binary: Path, timeout=120) -> dict:
    """通过 voxconvert --script 生成 .vox。返回 {ok,out,error,log,cmd}。"""
    with tempfile.TemporaryDirectory(prefix="vengi-lua-", dir=str(VENGI_DIR)) as tmp:
        script = Path(tmp) / "gen_bead_model.lua"
        script.write_text(_build_lua_script(normalized), encoding="utf-8")
        out_path = out_path.resolve()  # cwd 在临时目录，输出必须用绝对路径
        result = _run(
            # --force: vengi 默认拒绝覆盖已存在文件（实测），生成/转换都要显式覆盖
            [binary, "--force", "--script", str(script), "--output", str(out_path)],
            timeout=timeout,
            cwd=tmp,  # cwd 在临时目录，避免拾取杂志目录里的 lua modules
        )
        errors = _error_lines(_log_lines(result))
        if not out_path.is_file() or out_path.stat().st_size == 0:
            return {
                "ok": False,
                "out": str(out_path),
                "method": "lua",
                "error": "voxconvert 未产出 .vox: " + ("; ".join(errors[:4]) or f"rc={result['rc']}"),
                "log": _log_lines(result)[-12:],
                "cmd": result["cmd"],
            }
        return {"ok": True, "out": str(out_path), "method": "lua", "log": _log_lines(result)[-12:], "cmd": result["cmd"]}


def _compare_vox_with_model(model: dict, vox_path: Path) -> dict:
    """逐格比对 .vox 与契约 model：坐标一致、palette 下标一致。"""
    normalized = model_to_voxel_set(model)
    parsed = parse_vox(vox_path)
    width, height, depth = normalized["size"]
    occupied = normalized["occupied"]
    palette = normalized["palette"]
    problems = []
    if parsed.get("size") != [width, height, depth]:
        problems.append(f"size 不一致: vox={parsed.get('size')} model={[width, height, depth]}")
    if parsed["voxels"] != len(occupied):
        problems.append(f"体素数不一致: vox={parsed['voxels']} model={len(occupied)}")
    expected = {(x, y, z): p for (x, y, z), p in occupied.items()}
    actual = {}
    color_mismatch = 0
    palette_rgba = parsed.get("palette") or []
    for x, y, z, c in parsed["voxel_list"]:
        p = c - 1
        actual[(x, y, z)] = p
        if 0 <= p < len(palette) and p < len(palette_rgba):
            want = _hex_to_rgb(palette[p].get("hex", ""))
            got = tuple(palette_rgba[p][:3])
            if want and tuple(want) != got:
                color_mismatch += 1
    missing = sorted(set(expected) - set(actual))
    extra = sorted(set(actual) - set(expected))
    wrong = sorted(k for k in set(expected) & set(actual) if expected[k] != actual[k])
    if missing:
        problems.append(f"缺格 {len(missing)}，例如 {missing[:3]}")
    if extra:
        problems.append(f"多格 {len(extra)}，例如 {extra[:3]}")
    if wrong:
        problems.append(f"色号不一致 {len(wrong)}，例如 {wrong[:3]}")
    if color_mismatch:
        problems.append(f"RGBA 色值不一致 {color_mismatch} 格")
    return {
        "ok": not problems,
        "voxels": parsed["voxels"],
        "size": parsed.get("size"),
        "color_mismatch": color_mismatch,
        "problems": problems,
        "parsed": parsed,
    }


def generate_vox(model: dict, out_path, prefer_lua=True, timeout=120) -> dict:
    """用 Vengi 生成 model.vox；Lua 失败/校验不过则回退纯 Python 写入。

    返回: {"ok", "out", "method": "lua"|"python-stdlib", "verified": bool, "warnings": [...]}
    """
    out_path = Path(out_path).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    warnings = []
    normalized = model_to_voxel_set(model)
    binary = find_binary()
    if prefer_lua and binary:
        lua = _generate_via_lua(normalized, out_path, binary, timeout=timeout)
        if lua["ok"]:
            check = _compare_vox_with_model(model, out_path)
            if check["ok"]:
                return {
                    "ok": True,
                    "out": str(out_path),
                    "method": "lua",
                    "verified": True,
                    "voxels": normalized["occupied"].__len__(),
                    "size": normalized["size"],
                    "warnings": warnings,
                    "log": lua["log"],
                }
            warnings.append("Lua 生成结果逐格校验失败，已用 Python 重写: " + "; ".join(check["problems"]))
        else:
            warnings.append("Lua 生成失败，回退 Python: " + lua["error"])
    written = write_vox(model, out_path)
    check = _compare_vox_with_model(model, out_path)
    return {
        "ok": check["ok"],
        "out": str(out_path),
        "method": written["method"],
        "verified": check["ok"],
        "voxels": written["voxels"],
        "size": written["size"],
        "warnings": warnings + ([] if check["ok"] else check["problems"]),
        "log": [],
    }


# ---------------------------------------------------------------- 探测 / 校验 / 转换


def _vengi_version(binary: Path) -> str:
    result = _run([binary, "--version"], timeout=30)
    text = _clean(result["stdout"] + "\n" + result["stderr"])
    match = re.search(r"voxconvert\s+([0-9][0-9A-Za-z.\-]*)", text, re.I)
    if not match:
        match = re.search(r"Version\s+([0-9][0-9A-Za-z.\-]*)", text, re.I)
    return match.group(1).strip(".") if match else ""


def _print_formats(binary: Path) -> dict:
    result = _run([binary, "--print-formats"], timeout=60)
    if not result["ok"]:
        return {}
    try:
        return json.loads(result["stdout"])
    except json.JSONDecodeError:
        return {}


def _print_lua_api(binary: Path) -> dict:
    result = _run([binary, "--print-lua-api"], timeout=60)
    if not result["ok"]:
        return {}
    try:
        return json.loads(result["stdout"])
    except json.JSONDecodeError:
        return {}


def _probe_script_support(binary: Path) -> dict:
    """真跑一次最小 Lua 生成，验证 --script + volume:setVoxel 可用（不臆造能力）。"""
    tiny = {
        "size": {"w": 2, "h": 1, "d": 1},
        "palette": [{"code": "T1", "hex": "#FF0000"}, {"code": "T2", "hex": "#00FF00"}],
        "voxels": [[0, 0, 0, 0], [1, 0, 0, 1]],
    }
    with tempfile.TemporaryDirectory(prefix="vengi-probe-", dir=str(VENGI_DIR)) as tmp:
        out = Path(tmp) / "probe.vox"
        normalized = model_to_voxel_set(tiny)
        lua = _generate_via_lua(normalized, out, binary, timeout=60)
        if not lua["ok"]:
            return {"script_support": False, "script_error": lua.get("error", "unknown")}
        check = _compare_vox_with_model(tiny, out)
        return {
            "script_support": bool(check["ok"]),
            "script_error": None if check["ok"] else "; ".join(check["problems"]),
            "script_mechanism": "--script <file.lua>（volume:setVoxel / node:palette），无输入时默认 64³ 体积，脚本内 resize 到精确尺寸",
        }


def probe(force: bool = False) -> dict:
    """探测 vengi 连接器。返回稳定结构（契约 §5）：

    {"found", "path", "version", "formats":[...savable ext...], "script_support",
     "formats_count", "lua", "error"}
    """
    if _CACHE.get("probe") is not None and not force:
        return dict(_CACHE["probe"])
    started = time.time()
    binary = find_binary()
    if not binary:
        result = {
            "found": False,
            "path": None,
            "version": "",
            "formats": [],
            "formats_count": 0,
            "script_support": False,
            "lua": {},
            "error": f"未找到 vengi-voxconvert；`bash tools/install_vengi.sh` 安装到 {VENGI_DIR}",
            "probe_ms": int((time.time() - started) * 1000),
        }
        _CACHE["probe"] = result
        return dict(result)

    version = _vengi_version(binary)
    formats = _print_formats(binary)
    savable_ext = []
    for fmt in formats.get("voxels", []) if isinstance(formats, dict) else []:
        if fmt.get("save"):
            for ext in fmt.get("extensions", []):
                ext = str(ext)
                if ext.lower() not in {e.lower() for e in savable_ext}:
                    savable_ext.append(ext)
    lua_api = _print_lua_api(binary)
    script = _probe_script_support(binary)
    result = {
        "found": True,
        "path": str(binary),
        "version": version,
        "formats": savable_ext,
        "formats_count": len(formats.get("voxels", [])) if isinstance(formats, dict) else 0,
        "script_support": script["script_support"],
        "script_error": script.get("script_error"),
        "lua": {
            "api_globals": len([k for k in lua_api.keys() if k.startswith("g_")]),
            "has_volume": "volume" in lua_api,
            "script_mechanism": script.get("script_mechanism"),
        },
        "error": None,
        "probe_ms": int((time.time() - started) * 1000),
    }
    _CACHE["probe"] = result
    return dict(result)


def readback_scene(vox_path, detail="all") -> dict:
    """调用 voxconvert 读回 .vox 场景信息（--json all），用于独立校验/调试。"""
    binary = find_binary()
    if not binary:
        return {"ok": False, "error": "vengi-voxconvert 未安装"}
    path = Path(vox_path)
    if not path.is_file():
        return {"ok": False, "error": f"文件不存在: {vox_path}"}
    result = _run([binary, "--json", detail, "--input", str(path)], timeout=120)
    if not result["ok"]:
        return {"ok": False, "error": "; ".join(_log_lines(result)[-4:]) or f"rc={result['rc']}", "cmd": result["cmd"]}
    try:
        data = json.loads(result["stdout"])
    except json.JSONDecodeError:
        return {"ok": False, "error": "voxconvert --json 输出不是 JSON", "stdout_head": result["stdout"][:200]}
    children = ((data.get("root") or {}).get("children") or [])
    model = None
    for child in children:
        volume = child.get("volume") if isinstance(child, dict) else None
        if volume:
            model = child
            break
    summary = {"ok": True, "raw": data}
    if model:
        volume = model.get("volume") or {}
        region = volume.get("region") or {}
        size_text = str(region.get("size") or "")
        size_internal = [int(v) for v in size_text.split(":")] if re.match(r"^\d+:\d+:\d+$", size_text) else None
        # vengi 内部 Y-up：(x, y=up, z=back) -> 契约 [w, h, d]
        summary.update({
            "model_name": model.get("name"),
            "size": [size_internal[0], size_internal[1], size_internal[2]] if size_internal else None,
            "voxels": volume.get("voxels"),
            "mesh": model.get("mesh"),
        })
    summary["stats"] = data.get("stats")
    return summary


def validate_vox(vox_path, use_voxconvert=True) -> dict:
    """读回校验 .vox（契约 §5: {"ok","size":[w,h,d],"voxels":n,"error"}）。

    先标准库精确解析（.vox 权威数据），再用 voxconvert ``--json all`` 独立读回交叉验证；
    voxconvert 未安装/读失败时仍返回解析结果，但 ok=False 并带 error（不臆造能力）。
    """
    path = Path(vox_path)
    if not path.is_file():
        return {"ok": False, "size": None, "voxels": 0, "error": f"文件不存在: {vox_path}"}
    try:
        parsed = parse_vox(path)
    except Exception as exc:
        return {"ok": False, "size": None, "voxels": 0, "error": f"解析失败: {exc}"}
    result = {
        "ok": bool(parsed["size"] and parsed["voxels"] > 0),
        "size": parsed.get("size"),
        "voxels": parsed["voxels"],
        "bbox": parsed.get("bbox"),
        # 颜色数 = 体素实际用到的 colorIndex 去重。
        # 不能按“RGBA 非空槽”统计：voxel-builder 的 writer 只写已用槽（其余 4 字节全 0，可靠），
        # 但 vengi 自己保存 .vox 时会带完整 256 槽默认调色板（alpha 全 255），会多计。
        # 也不能按 RGB 非零统计：纯黑 #000000 写作 (0,0,0,255) 会被误解为空槽（voxel-builder 报的 bug）。
        "palette_colors": len({c for (_x, _y, _z, c) in (parsed.get("voxel_list") or [])}),
        "palette_slots_nonempty": len([c for c in (parsed.get("palette") or []) if c[3] != 0]),
        "version": parsed.get("version"),
        "path": str(path),
        "backend": "python-stdlib",
        "error": None,
    }
    if not result["ok"]:
        result["error"] = "缺少 SIZE 或 XYZI 数据"
    if use_voxconvert:
        readback = readback_scene(path)
        result["voxconvert"] = {
            "ok": readback.get("ok", False),
            "size": readback.get("size"),
            "voxels": readback.get("voxels"),
            "error": readback.get("error"),
        }
        if readback.get("ok"):
            result["backend"] = "python-stdlib+voxconvert-readback"
            if readback.get("voxels") not in (None, parsed["voxels"]):
                result["warning"] = f"voxconvert 读回体素数 {readback.get('voxels')} != 解析 {parsed['voxels']}"
        else:
            result["ok"] = False
            result["error"] = f"voxconvert 读回失败: {readback.get('error')}"
    return result


def convert(src, dst, extra_args=None, timeout=300) -> dict:
    """voxconvert 格式转换（契约 §5: {"ok","out","error"}）。

    例：``convert("model.vox", "preview.obj")``、``convert("model.vox", "model.gltf")``。
    """
    binary = find_binary()
    if not binary:
        return {"ok": False, "out": None, "error": "vengi-voxconvert 未安装"}
    src_path = Path(src).resolve()
    dst_path = Path(dst).resolve()
    if not src_path.is_file():
        return {"ok": False, "out": None, "error": f"输入不存在: {src}"}
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    args = [binary, "--force", "--input", str(src_path), "--output", str(dst_path)]
    if extra_args:
        args.extend(str(a) for a in extra_args)
    result = _run(args, timeout=timeout)
    log = _log_lines(result)
    errors = _error_lines(log)
    if not result["ok"] or not dst_path.is_file():
        return {
            "ok": False,
            "out": None,
            "error": "; ".join(errors[:4]) or f"voxconvert rc={result['rc']}",
            "log": log[-10:],
            "cmd": result["cmd"],
        }
    written = [str(dst_path)]
    # obj 等格式会同时写 .mtl / 贴图；一并列出便于调用方清理
    for suffix in (".mtl",):
        side = dst_path.with_suffix(suffix)
        if side.is_file():
            written.append(str(side))
    return {
        "ok": True,
        "out": str(dst_path),
        "bytes": dst_path.stat().st_size,
        "files": written,
        "log": log[-6:],
        "cmd": result["cmd"],
    }


def roundtrip(vox_path, work_dir, formats=("obj", "gltf")) -> dict:
    """往返校验：.vox -> obj/gltf -> 回到 .vox，逐项记录真实结果（不臆造）。"""
    source = Path(vox_path)
    work = Path(work_dir)
    work.mkdir(parents=True, exist_ok=True)
    original = parse_vox(source)
    report = {
        "ok": False,
        "source": str(source),
        "original": {"size": original.get("size"), "voxels": original["voxels"]},
        "conversions": [],
        "back_to_vox": None,
        "warnings": [],
    }
    back_from = None
    for fmt in formats:
        target = work / f"roundtrip.{fmt}"
        result = convert(source, target)
        record = {
            "format": fmt,
            "ok": result["ok"],
            "out": result.get("out"),
            "bytes": result.get("bytes"),
            "error": result.get("error"),
        }
        report["conversions"].append(record)
        if result["ok"] and fmt == "obj":
            back_from = target
        if fmt == "gltf" and result["ok"]:
            # gltf 输出为文本 json，确认能解析（证明 voxconvert 真的写了对的文件）
            try:
                gltf = json.loads(target.read_text(encoding="utf-8"))
                record["gltf_meshes"] = len(gltf.get("meshes", []))
                record["gltf_nodes"] = len(gltf.get("nodes", []))
            except Exception as exc:  # noqa: BLE001
                record["ok"] = False
                record["error"] = f"gltf 不可解析: {exc}"
    if back_from is not None:
        back_target = work / "roundtrip_back.vox"
        result = convert(back_from, back_target)
        if result["ok"]:
            parsed = parse_vox(back_target)
            report["back_to_vox"] = {
                "ok": True,
                "out": str(back_target),
                "size": parsed.get("size"),
                "voxels": parsed["voxels"],
                "original_size": original.get("size"),
                "original_voxels": original["voxels"],
                "size_preserved": parsed.get("size") == original.get("size"),
                "voxels_preserved": parsed["voxels"] == original["voxels"],
            }
            if not report["back_to_vox"]["size_preserved"]:
                report["warnings"].append(f"obj→vox 尺寸变化 {original.get('size')} -> {parsed.get('size')}（mesher 往返会丢空层/重采样，属预期）")
            if not report["back_to_vox"]["voxels_preserved"]:
                report["warnings"].append(f"obj→vox 体素数变化 {original['voxels']} -> {parsed['voxels']}（面网格重新体素化，属预期）")
        else:
            report["back_to_vox"] = {"ok": False, "error": result.get("error")}
    report["ok"] = bool(report["conversions"]) and all(c["ok"] for c in report["conversions"])
    return report


# ---------------------------------------------------------------- 自检入口

if __name__ == "__main__":  # pragma: no cover - 手动排查用
    print(json.dumps(probe(force=True), ensure_ascii=False, indent=2))
