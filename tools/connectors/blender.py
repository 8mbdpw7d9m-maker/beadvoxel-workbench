"""Blender headless 连接器（blender.org 官方免费版，后台 Python 渲染）。

契约接口（CONTRACT.md §5）::

    probe() -> {"found", "path", "version", "error"}
    render_views(model_json, parts_json, out_dir, views=[...]) ->
        {"ok", "outputs": {view: png_path}, "duration_ms", "error", ...}

实现方式：用 ``Blender -b --factory-startup --python tools/blender/render_views.py`` 在后台跑
渲染脚本；本模块只做进程编排 + 输出校验（纯标准库）。

典型用法::

    import sys; sys.path.insert(0, "tools")
    from connectors import blender
    print(blender.probe())
    result = blender.render_views("data/.../step1/model.json",
                                  "data/.../step2/parts.json",
                                  "data/.../step4/views",
                                  views=["front", "right", "top", "iso", "exploded"])
"""

from __future__ import annotations

import json
import os
import re
import shutil
import struct
import subprocess
import time
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parents[1]
PROJECT_ROOT = TOOLS_DIR.parent
BLENDER_DIR = TOOLS_DIR / "blender"
RENDER_SCRIPT = BLENDER_DIR / "render_views.py"

_CANDIDATES = [
    BLENDER_DIR / "Blender.app" / "Contents" / "MacOS" / "Blender",
    Path("/Applications/Blender.app/Contents/MacOS/Blender"),
    Path("/Applications/blender.app/Contents/MacOS/Blender"),
    Path("/opt/homebrew/bin/blender"),
    Path("/usr/local/bin/blender"),
]

_CACHE = {}
_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d+\s+")
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def find_blender() -> Path | None:
    for path in _CANDIDATES:
        if path.is_file() and os.access(path, os.X_OK):
            return path
    found = shutil.which("blender")
    return Path(found) if found else None


def binary_path() -> str | None:
    found = find_blender()
    return str(found) if found else None


def _clean(text: str) -> str:
    return _TS_RE.sub("", _ANSI_RE.sub("", text or ""))


def _run(args, timeout=600, cwd=None, env=None) -> dict:
    cmd = [str(a) for a in args]
    run_env = dict(os.environ)
    if env:
        run_env.update(env)
    try:
        proc = subprocess.run(
            cmd, cwd=str(cwd) if cwd else None,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=timeout, env=run_env,
        )
        return {
            "ok": proc.returncode == 0,
            "rc": proc.returncode,
            "cmd": cmd,
            "stdout": proc.stdout.decode("utf-8", "replace"),
            "stderr": proc.stderr.decode("utf-8", "replace"),
        }
    except subprocess.TimeoutExpired:
        return {"ok": False, "rc": -1, "cmd": cmd, "stdout": "", "stderr": f"TIMEOUT after {timeout}s", "timeout": True}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "rc": -1, "cmd": cmd, "stdout": "", "stderr": f"{type(exc).__name__}: {exc}"}


def _version_of(binary: Path) -> str:
    result = _run([binary, "-b", "--version"], timeout=120)
    text = _clean(result["stdout"] + "\n" + result["stderr"])
    # "Blender 4.5.9 LTS (hash ...)" / "Blender 5.0.0"
    match = re.search(r"Blender\s+([0-9]+\.[0-9]+(?:\.[0-9]+)?(?:\s+LTS)?)", text)
    return match.group(1).strip() if match else ""


def probe(force: bool = False) -> dict:
    """探测 Blender 是否可用（契约 §5）。"""
    if _CACHE.get("probe") is not None and not force:
        return dict(_CACHE["probe"])
    started = time.time()
    binary = find_blender()
    if not binary:
        result = {
            "found": False,
            "path": None,
            "version": "",
            "error": f"未找到 Blender；运行 `bash tools/install_blender.sh` 安装到 {BLENDER_DIR}/Blender.app",
            "probe_ms": int((time.time() - started) * 1000),
        }
        _CACHE["probe"] = result
        return dict(result)
    version = _version_of(binary)
    found = bool(version)
    result = {
        "found": found,
        "path": str(binary),
        "version": version,
        "render_script": str(RENDER_SCRIPT) if RENDER_SCRIPT.is_file() else None,
        "error": None if found else "`Blender -b --version` 未返回版本（可能被 macOS Gatekeeper 拦截）",
        "probe_ms": int((time.time() - started) * 1000),
    }
    _CACHE["probe"] = result
    return dict(result)


def png_size(path) -> tuple | None:
    """读 PNG IHDR 拿宽高（标准库，不依赖 Pillow）。"""
    try:
        with open(path, "rb") as handle:
            header = handle.read(33)
        if header[:8] != b"\x89PNG\r\n\x1a\n":
            return None
        width, height = struct.unpack(">II", header[16:24])
        return width, height
    except Exception:  # noqa: BLE001
        return None


def _parse_render_output(stdout: str) -> dict:
    done = None
    views = {}
    errors = []
    for raw in stdout.splitlines():
        line = _clean(raw).strip()
        if line.startswith("RENDER_DONE "):
            try:
                done = json.loads(line[len("RENDER_DONE "):])
            except json.JSONDecodeError:
                pass
        elif line.startswith("VIEW_OK "):
            parts = line.split()
            if len(parts) >= 3:
                views[parts[1]] = parts[2]
        elif line.startswith("RENDER_ERROR "):
            errors.append(line[len("RENDER_ERROR "):])
    return {"done": done, "views": views, "errors": errors}


def _render_once(binary: Path, model_json: Path, parts_json: Path | None, out_dir: Path,
                 views: list, engine: str, ppv: float, timeout: int) -> dict:
    command = [
        binary, "-b", "--factory-startup", "--python-exit-code", "1",
        "--python", RENDER_SCRIPT,
        "--",
        "--model", model_json,
        "--out", out_dir,
        "--engine", engine,
        "--views", ",".join(views),
        "--ppv", str(ppv),
    ]
    if parts_json is not None:
        command[command.index("--out"):command.index("--out")] = ["--parts", parts_json]
    env = {
        # 把 Blender 的用户配置/数据目录钉在工作区内，避免沙箱拒绝写 ~/Library
        "BLENDER_USER_CONFIG": str(out_dir / ".blender-config"),
        "BLENDER_USER_DATAFILES": str(out_dir / ".blender-datafiles"),
        "BLENDER_USER_SCRIPTS": str(out_dir / ".blender-scripts"),
        "BLENDER_SYSTEM_SCRIPTS": "",
    }
    started = time.time()
    result = _run(command, timeout=timeout, cwd=PROJECT_ROOT, env=env)
    elapsed = int((time.time() - started) * 1000)
    parsed = _parse_render_output(result["stdout"])
    # Blender 的进度/日志走 stdout（后台模式），stderr 里也抓一遍错误标记
    parsed2 = _parse_render_output(result["stderr"])
    if parsed2["done"]:
        parsed = parsed2
    result.update({
        "duration_ms": elapsed,
        "parsed": parsed,
        "views": parsed["views"],
        "log_tail": [_clean(line) for line in (result["stdout"] + "\n" + result["stderr"]).splitlines() if line.strip()][-12:],
    })
    return result


def render_views(model_json, parts_json, out_dir, views=None, engine="EEVEE",
                 ppv=36.0, timeout=600, allow_engine_fallback=True) -> dict:
    """用 Blender 后台渲染视图。返回 {ok, outputs, duration_ms, error, engine_used, warnings}。

    - model_json: `<project>/step1/model.json`（必需）
    - parts_json: `<project>/step2/parts.json`（渲染 exploded 需要；None 时跳过 exploded）
    - out_dir: 输出目录，写 front.png/right.png/top.png/iso.png/exploded.png + render_report.json
    - views: 默认 ["front","right","top","iso","exploded"]；缺失 parts 时自动跳过 exploded
    - engine: EEVEE（默认）/ WORKBENCH / CYCLES
    失败时**不抛异常**，返回 ok=False + error + 日志尾部（工作台据此降级内置 Pillow 渲染器）。
    """
    warnings = []
    probe_result = probe()
    if not probe_result["found"]:
        return {"ok": False, "outputs": {}, "duration_ms": 0, "error": probe_result["error"], "warnings": warnings}
    binary = Path(probe_result["path"])
    if not RENDER_SCRIPT.is_file():
        return {"ok": False, "outputs": {}, "duration_ms": 0,
                "error": f"缺少渲染脚本: {RENDER_SCRIPT}", "warnings": warnings}

    model_json = Path(model_json).resolve()
    if not model_json.is_file():
        return {"ok": False, "outputs": {}, "duration_ms": 0, "error": f"model.json 不存在: {model_json}", "warnings": warnings}
    parts_path = Path(parts_json).resolve() if parts_json else None
    has_parts = parts_path is not None and parts_path.is_file()
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    views = list(views) if views else ["front", "right", "top", "iso", "exploded"]
    if "exploded" in views and not has_parts:
        views = [v for v in views if v != "exploded"]
        warnings.append("未提供 parts.json，跳过 exploded 视图")
    if not views:
        return {"ok": False, "outputs": {}, "duration_ms": 0, "error": "没有可渲染的视图", "warnings": warnings}

    attempts = [engine]
    if allow_engine_fallback and str(engine).upper() not in ("WORKBENCH", "BLENDER_WORKBENCH"):
        attempts.append("WORKBENCH")

    last = None
    total_started = time.time()
    for index, attempt_engine in enumerate(attempts):
        result = _render_once(binary, model_json, parts_path if has_parts else None, out_dir,
                              views, attempt_engine, ppv, timeout)
        last = result
        done = result["parsed"]["done"] or {}
        outputs = {}
        for view in views:
            png = out_dir / f"{view}.png"
            if png.is_file() and png.stat().st_size > 0:
                outputs[view] = str(png)
        ok = result["ok"] and bool(done.get("ok", True)) and len(outputs) == len(views)
        if ok:
            if index > 0:
                warnings.append(f"engine {attempts[0]} 渲染失败，已自动降级 {attempt_engine}（失败原因见 log_tail）")
            return {
                "ok": True,
                "outputs": outputs,
                "duration_ms": int((time.time() - total_started) * 1000),
                "engine_requested": engine,
                "engine_used": (done.get("engine_used") or attempt_engine),
                "blender_version": (done.get("blender_version") or probe_result["version"]),
                "voxels": done.get("voxels"),
                "faces": done.get("faces"),
                "warnings": warnings + list(done.get("warnings") or []),
                "report": str(out_dir / "render_report.json"),
                "log_tail": result["log_tail"],
            }
    done = (last or {}).get("parsed", {}).get("done") or {}
    error = "; ".join((last or {}).get("parsed", {}).get("errors") or []) or f"Blender rc={(last or {}).get('rc')}"
    return {
        "ok": False,
        "outputs": {},
        "duration_ms": int((time.time() - total_started) * 1000),
        "engine_requested": engine,
        "error": error,
        "warnings": warnings + list(done.get("warnings") or []),
        "log_tail": (last or {}).get("log_tail", []),
    }


if __name__ == "__main__":  # pragma: no cover - 手动排查用
    print(json.dumps(probe(force=True), ensure_ascii=False, indent=2))
