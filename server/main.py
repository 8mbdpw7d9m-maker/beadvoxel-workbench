#!/usr/bin/env python3
"""BeadVoxel 立体拼豆图纸工作台 — 本地服务（标准库 HTTP，仅监听 127.0.0.1）。

职责：项目/设置/色号表管理、四步流水线调度、静态前端、产物文件服务、连接器探测。
流水线算法在 server/pipeline/ 下（见 CONTRACT.md）。
"""
from __future__ import annotations

import base64
import importlib
import importlib.util
import io
import json
import mimetypes
import os
import re
import shutil
import sys
import threading
import time
import traceback
import uuid
import zipfile
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse, parse_qs

SERVER_DIR = Path(__file__).resolve().parent
ROOT = SERVER_DIR.parent
for _p in (str(SERVER_DIR), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from paths import (  # noqa: E402
    APP_NAME, DEFAULT_PALETTE, DEFAULT_SETTINGS, DOCS_DIR, HOST, LOG_FILE, MAX_BODY_BYTES,
    MAX_UPLOAD_BYTES, PAPER_SIZES_MM, PORT, PROJECTS_DIR, ROOT as APP_ROOT, SERVER_JSON,
    STEP_MODULES, STEP_TITLES, TOOLS_DIR, VERSION, WEB_DIR, ensure_dirs, paper_mm,
)

STARTED_AT = time.time()
_LOG_LOCK = threading.Lock()
_PROJECT_LOCKS: dict[str, threading.Lock] = {}
_PROJECT_LOCKS_LOCK = threading.Lock()
_CAPS_CACHE: dict = {"ts": 0.0, "data": None}

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
_HEX_RE = re.compile(r"^#?[0-9a-fA-F]{6}$")
_PID_RE = re.compile(r"^p\d{8}-\d{6}-[0-9a-f]{4}$")
_STEP_KEYS = ("1", "2", "3", "4", "5", "6")


# ───────────────────────────────────────────────────────────── 基础工具 ──

def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def log(msg: str) -> None:
    line = f"[{now_iso()}] {msg}\n"
    try:
        with _LOG_LOCK:
            LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(line)
    except Exception:
        pass
    try:
        sys.stdout.write(line)
        sys.stdout.flush()
    except Exception:
        pass


def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _read_json(path: Path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _project_lock(pid: str) -> threading.Lock:
    with _PROJECT_LOCKS_LOCK:
        lk = _PROJECT_LOCKS.get(pid)
        if lk is None:
            lk = threading.Lock()
            _PROJECT_LOCKS[pid] = lk
        return lk


def _project_dir(pid: str) -> Path | None:
    if not _PID_RE.match(pid or ""):
        return None
    p = PROJECTS_DIR / pid
    return p if p.is_dir() else None


def _new_pid() -> str:
    return "p" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]


def default_palette() -> dict | None:
    pal = _read_json(DEFAULT_PALETTE)
    if not isinstance(pal, dict) or not isinstance(pal.get("colors"), list):
        return None
    return pal


def _clean_step() -> dict:
    return {
        "status": "idle", "started_at": None, "finished_at": None, "duration_ms": None,
        "error": None, "artifacts": {}, "stats": {}, "warnings": [],
    }


def create_project(name: str = "未命名项目") -> dict:
    ensure_dirs()
    pid = _new_pid()
    pdir = PROJECTS_DIR / pid
    pdir.mkdir(parents=True, exist_ok=False)
    meta = {
        "id": pid,
        "name": (name or "未命名项目").strip()[:60] or "未命名项目",
        "created_at": now_iso(),
        "updated_at": now_iso(),
        "source": None,
        "sources": {},
        "palette_used": None,
        "settings": dict(DEFAULT_SETTINGS),
        "steps": {k: _clean_step() for k in _STEP_KEYS},
        "warnings": [],
    }
    pal = default_palette()
    if pal:
        _write_json(pdir / "palette.json", pal)
        meta["palette_used"] = {
            "name": pal.get("name") or "MARD 291", "count": len(pal.get("colors") or []),
            "file": "palette.json", "custom": False,
        }
    _write_json(pdir / "meta.json", meta)
    log(f"project created: {pid} ({meta['name']})")
    return meta


def load_meta(pid: str) -> dict | None:
    pdir = _project_dir(pid)
    if not pdir:
        return None
    meta = _read_json(pdir / "meta.json")
    if not isinstance(meta, dict):
        return None
    for k in _STEP_KEYS:
        meta.setdefault("steps", {}).setdefault(k, _clean_step())
    meta.setdefault("settings", dict(DEFAULT_SETTINGS))
    meta.setdefault("sources", {})
    if meta.get("source") and not meta["sources"].get("front"):
        meta["sources"]["front"] = meta["source"]
    return meta


def save_meta(meta: dict) -> None:
    meta["updated_at"] = now_iso()
    _write_json(PROJECTS_DIR / meta["id"] / "meta.json", meta)


def _reset_steps(meta: dict, remove_dirs: bool = True) -> None:
    pdir = PROJECTS_DIR / meta["id"]
    for k in _STEP_KEYS:
        meta["steps"][k] = _clean_step()
        if remove_dirs:
            for d in (f"step{k}",):
                try:
                    shutil.rmtree(pdir / d, ignore_errors=True)
                except Exception:
                    pass
    if remove_dirs:
        for f in ("thumbnail.png",):
            try:
                (pdir / f).unlink()
            except Exception:
                pass


# ───────────────────────────────────────────────────────────── 设置校验 ──

def _clamp(value, lo, hi, cast):
    try:
        v = cast(value)
    except Exception:
        return lo
    return max(lo, min(hi, v))


def validate_settings(partial: dict, current: dict) -> dict:
    out = dict(current)
    if not isinstance(partial, dict):
        return out
    if "max_grid" in partial:
        out["max_grid"] = _clamp(partial["max_grid"], 12, 48, int)
    if "depth" in partial:
        out["depth"] = _clamp(partial["depth"], 2, 8, int)
    if "relief" in partial:
        out["relief"] = _clamp(partial["relief"], 0.0, 1.0, float)
    if "max_colors" in partial:
        out["max_colors"] = _clamp(partial["max_colors"], 6, 48, int)
    if "merge_delta" in partial:
        out["merge_delta"] = _clamp(partial["merge_delta"], 0.0, 30.0, float)
    if "bg_tolerance" in partial:
        out["bg_tolerance"] = _clamp(partial["bg_tolerance"], 0, 100, int)
    if "bead_mm" in partial:
        out["bead_mm"] = _clamp(partial["bead_mm"], 1.0, 20.0, float)
    if "board_cols" in partial:
        out["board_cols"] = _clamp(partial["board_cols"], 8, 64, int)
    if "board_rows" in partial:
        out["board_rows"] = _clamp(partial["board_rows"], 8, 64, int)
    if "trim" in partial:
        out["trim"] = bool(partial["trim"])
    if partial.get("mode") in ("relief", "flat"):
        out["mode"] = partial["mode"]
    if partial.get("bg_mode") in ("auto", "white", "alpha", "none"):
        out["bg_mode"] = partial["bg_mode"]
    if str(partial.get("paper", "")).upper() in ("A4", "A3", "A2", "A1", "CUSTOM"):
        out["paper"] = str(partial["paper"]).upper()
    if partial.get("paper_orientation") in ("landscape", "portrait"):
        out["paper_orientation"] = partial["paper_orientation"]
    if "dpi" in partial:
        out["dpi"] = _clamp(partial["dpi"], 120, 400, int)
    if partial.get("pin_count") in ("auto", 1, 2, 3, "1", "2", "3"):
        pc = partial["pin_count"]
        out["pin_count"] = pc if pc == "auto" else int(pc)
    if partial.get("render_engine") in ("builtin", "blender"):
        out["render_engine"] = partial["render_engine"]
    if partial.get("views_mode") in ("auto", "three_view", "single", "multi_view"):
        out["views_mode"] = partial["views_mode"]
    if partial.get("ai_provider") in ("codex", "mock", "off"):
        out["ai_provider"] = partial["ai_provider"]
    if isinstance(partial.get("ai_cli"), str) and partial.get("ai_cli").strip():
        out["ai_cli"] = partial["ai_cli"].strip()
    if isinstance(partial.get("ai_model"), str) and partial.get("ai_model").strip():
        out["ai_model"] = partial["ai_model"].strip()[:64]
    if "ai_timeout" in partial:
        out["ai_timeout"] = _clamp(partial["ai_timeout"], 60, 3600, int)
    if isinstance(partial.get("ai_mock_dir"), str):
        out["ai_mock_dir"] = partial["ai_mock_dir"].strip()
    if partial.get("model_mode") in ("auto", "part", "hull", "spec"):
        out["model_mode"] = partial["model_mode"]
    if "part_height" in partial:
        out["part_height"] = _clamp(partial["part_height"], 10, 40, int)
    if "right_flip" in partial:
        out["right_flip"] = bool(partial["right_flip"])
    if "top_flip" in partial:
        out["top_flip"] = bool(partial["top_flip"])
    return out


def _validate_palette(payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("色号表格式错误")
    colors = payload.get("colors")
    if not isinstance(colors, list) or not colors:
        raise ValueError("色号表 colors 不能为空")
    if len(colors) > 1024:
        raise ValueError("色号表最多 1024 色")
    cleaned, seen = [], set()
    for i, c in enumerate(colors):
        if not isinstance(c, dict):
            raise ValueError(f"第 {i + 1} 条色号格式错误")
        code = str(c.get("code", "")).strip()
        hexv = str(c.get("hex", "")).strip()
        if not code or len(code) > 12:
            raise ValueError(f"第 {i + 1} 条缺少 code")
        if code in seen:
            raise ValueError(f"code 重复：{code}")
        if not _HEX_RE.match(hexv):
            raise ValueError(f"色号 {code} 的 hex 非法：{hexv}")
        if not hexv.startswith("#"):
            hexv = "#" + hexv
        hexv = hexv.upper()
        seen.add(code)
        rgb = [int(hexv[1:3], 16), int(hexv[3:5], 16), int(hexv[5:7], 16)]
        cleaned.append({"code": code, "hex": hexv, "rgb": rgb})
    return {
        "name": str(payload.get("name") or "自定义色号表").strip()[:60],
        "source": str(payload.get("source") or "用户导入"),
        "colors": cleaned,
    }


# ───────────────────────────────────────────────────────────── 连接器 ──

def _load_connector(name: str):
    path = TOOLS_DIR / "connectors" / f"{name}.py"
    if not path.is_file():
        return None
    try:
        spec = importlib.util.spec_from_file_location(f"beadvoxel_connector_{name}", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)  # type: ignore[union-attr]
        return mod
    except Exception as e:
        log(f"connector {name} load error: {e}")
        return None


def capabilities(refresh: bool = False) -> dict:
    if not refresh and _CAPS_CACHE["data"] and time.time() - _CAPS_CACHE["ts"] < 60:
        return _CAPS_CACHE["data"]
    out: dict = {}
    for name in ("vengi", "blender"):
        mod = _load_connector(name)
        if mod is None:
            out[name] = {"found": False, "error": "连接器模块未安装（tools/connectors 缺失）"}
            continue
        try:
            probe = getattr(mod, "probe", None)
            info = probe() if callable(probe) else {"found": False, "error": "连接器缺少 probe()"}
            if not isinstance(info, dict):
                info = {"found": False, "error": "probe() 返回格式错误"}
        except Exception as e:
            info = {"found": False, "error": f"探测失败: {type(e).__name__}: {e}"}
        out[name] = info
    pal = default_palette()
    out["palette"] = {
        "id": "mard291",
        "name": (pal or {}).get("name") or "MARD 291",
        "count": len((pal or {}).get("colors") or []),
    }
    out["port"] = PORT
    out["version"] = VERSION
    out["ok"] = True
    _CAPS_CACHE.update({"ts": time.time(), "data": out})
    return out


def _post_step_connectors(project_dir: Path, step: int, settings: dict, result: dict) -> None:
    """步骤成功后的可选连接器动作（vengi 校验 .vox / blender 渲染）。失败只写 warning。"""
    warnings = result.setdefault("warnings", [])
    try:
        if step == 2:
            mod = _load_connector("vengi")
            vox = project_dir / "step2" / "model.vox"
            if mod is None or not callable(getattr(mod, "probe", None)):
                return
            if not (mod.probe() or {}).get("found"):
                return
            if vox.is_file():
                val = mod.validate_vox(str(vox))
                result.setdefault("stats", {})["connector_vengi"] = val
                if not val.get("ok"):
                    warnings.append(f"Vengi 读回校验失败：{val.get('error')}")
                else:
                    log(f"vengi validated {vox.name}: {val.get('size')}")
        # 步骤4 的 Blender 渲染由 sheet_final 内部完成（失败自动降级内置视图），此处不重复调用
    except Exception as e:
        warnings.append(f"连接器动作异常（已忽略）：{type(e).__name__}: {e}")
        log("connector post-step error: " + traceback.format_exc())


# ───────────────────────────────────────────────────────────── 流水线 ──

def _gate(meta: dict, n: int) -> str | None:
    pdir = PROJECTS_DIR / meta["id"]
    if n == 1:
        sources = meta.get("sources") or {}
        any_ok = any(role != "reference" and bool(v.get("file")) and (pdir / v["file"]).is_file()
                     for role, v in sources.items())
        if not any_ok:
            legacy = meta.get("source") or {}
            any_ok = bool(legacy.get("file")) and (pdir / legacy["file"]).is_file()
        if not any_ok:
            return "请先上传至少一张原图（AI 步骤需要一张参考图）"
        if not (pdir / "palette.json").is_file():
            return "色号表未就绪：请先导入或等待默认 MARD 291 色号表生成"
        return None
    need = {2: 1, 3: 2, 4: 3, 5: 4, 6: 5}.get(n, 1)
    if meta["steps"][str(need)]["status"] != "done":
        return f"需要先完成步骤 {need}（{STEP_TITLES[need]}）"
    return None


def run_step(pid: str, n: int) -> dict:
    meta = load_meta(pid)
    if not meta:
        return {"ok": False, "step": n, "error": "项目不存在"}
    pdir = PROJECTS_DIR / pid
    lock = _project_lock(pid)
    with lock:
        err = _gate(meta, n)
        if err:
            return {"ok": False, "step": n, "error": err}
        # 每次运行前清空该步产物目录，避免旧版本（如 4 步→5 步迁移）的残留文件混淆
        try:
            shutil.rmtree(pdir / f"step{n}", ignore_errors=True)
        except Exception:
            pass
        step = meta["steps"][str(n)]
        step.update({"status": "running", "started_at": now_iso(), "finished_at": None,
                     "duration_ms": None, "error": None, "warnings": []})
        save_meta(meta)
    log(f"step {n} start: {pid}")
    t0 = time.time()
    result: dict
    try:
        modname, fnname = STEP_MODULES[n]
        try:
            mod = importlib.import_module(modname)
        except ModuleNotFoundError as e:
            raise RuntimeError(f"流水线模块未就绪：{modname}（{e}）") from e
        fn = getattr(mod, fnname, None)
        if not callable(fn):
            raise RuntimeError(f"流水线模块 {modname} 缺少 {fnname}()")
        res = fn(pdir, dict(meta.get("settings") or {}))
        if not isinstance(res, dict):
            raise RuntimeError("流水线返回格式错误（应为 dict）")
        if res.get("ok") is False:
            raise RuntimeError(str(res.get("error") or "步骤执行失败"))
        result = {
            "ok": True, "step": n,
            "duration_ms": int((time.time() - t0) * 1000),
            "artifacts": res.get("artifacts") or {},
            "stats": res.get("stats") or {},
            "warnings": list(res.get("warnings") or []),
        }
    except Exception as e:
        log(f"step {n} failed: {pid}: {traceback.format_exc()}")
        result = {"ok": False, "step": n, "duration_ms": int((time.time() - t0) * 1000),
                  "error": f"{type(e).__name__}: {e}", "warnings": []}
    # 可选连接器动作（仅成功时）
    if result.get("ok"):
        try:
            _post_step_connectors(pdir, n, dict(meta.get("settings") or {}), result)
        except Exception:
            pass
    # 写回状态
    with lock:
        meta = load_meta(pid) or meta
        step = meta["steps"][str(n)]
        step["finished_at"] = now_iso()
        step["duration_ms"] = result.get("duration_ms")
        if result.get("ok"):
            step["status"] = "done"
            step["artifacts"] = result.get("artifacts") or {}
            step["stats"] = result.get("stats") or {}
            step["warnings"] = result.get("warnings") or []
            step["error"] = None
        else:
            step["status"] = "error"
            step["error"] = result.get("error")
            step["warnings"] = []
        save_meta(meta)
    log(f"step {n} {'done' if result.get('ok') else 'error'} in {result.get('duration_ms')}ms: {pid}")
    return result


def run_all(pid: str) -> dict:
    steps = []
    stopped_at = None
    for n in (1, 2, 3, 4, 5, 6):
        res = run_step(pid, n)
        steps.append(res)
        if not res.get("ok"):
            stopped_at = n
            break
    return {"ok": stopped_at is None, "steps": steps, "stopped_at": stopped_at}


# ───────────────────────────────────────────────────────────── HTTP ──

class Handler(BaseHTTPRequestHandler):
    server_version = f"BeadVoxel/{VERSION}"
    protocol_version = "HTTP/1.1"

    # ---- helpers ----
    def _cors(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Requested-With")
        self.send_header("Access-Control-Max-Age", "600")

    def _send_json(self, obj, status: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._cors()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_bytes(self, body: bytes, ctype: str, status: int = 200, extra: dict | None = None) -> None:
        self.send_response(status)
        self._cors()
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _err(self, msg: str, status: int = 200) -> None:
        self._send_json({"ok": False, "error": msg}, status)

    def _body_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ValueError("Content-Length 非法")
        if length > MAX_BODY_BYTES:
            raise ValueError("请求体过大")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            raise ValueError("请求体不是合法 JSON")
        if not isinstance(data, dict):
            raise ValueError("请求体应为 JSON 对象")
        return data

    def log_message(self, fmt, *args):  # noqa: A003
        log(f"http {self.address_string()} {fmt % args}")

    # ---- HTTP verbs ----
    def do_OPTIONS(self):  # noqa: N802
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):  # noqa: N802
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        query = parse_qs(parsed.query)
        try:
            self._route_get(path, query)
        except Exception as e:
            log("GET error: " + traceback.format_exc())
            self._err(f"服务端错误：{type(e).__name__}: {e}", 500)

    def do_POST(self):  # noqa: N802
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        try:
            self._route_post(path)
        except ValueError as e:
            self._err(str(e), 400)
        except Exception as e:
            log("POST error: " + traceback.format_exc())
            self._err(f"服务端错误：{type(e).__name__}: {e}", 500)

    def do_DELETE(self):  # noqa: N802
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        try:
            m = re.match(r"^/api/project/([^/]+)$", path)
            if m:
                pid = m.group(1)
                if load_meta(pid):
                    shutil.rmtree(PROJECTS_DIR / pid, ignore_errors=True)
                    log(f"project deleted: {pid}")
                    return self._send_json({"ok": True})
                return self._err("项目不存在")
            self._err("未知接口", 404)
        except Exception as e:
            self._err(f"服务端错误：{type(e).__name__}: {e}", 500)

    # ---- GET routes ----
    def _route_get(self, path: str, query: dict) -> None:
        if path == "/api/health":
            return self._send_json({"ok": True, "version": VERSION, "app": APP_NAME,
                                    "uptime_ms": int((time.time() - STARTED_AT) * 1000),
                                    "port": PORT})
        if path == "/api/capabilities":
            return self._send_json(capabilities(refresh="refresh" in query))
        if path == "/api/palettes":
            pal = default_palette()
            plist = [{"id": "mard291", "name": (pal or {}).get("name") or "MARD 291",
                      "count": len((pal or {}).get("colors") or [])}] if pal else []
            return self._send_json({"ok": True, "palettes": plist})
        if path == "/api/palettes/mard291":
            pal = default_palette()
            if not pal:
                return self._err("默认 MARD 291 色号表尚未生成（server/palettes/mard291.json 缺失）")
            return self._send_json({"ok": True, "palette": pal})
        if path == "/api/projects":
            projects = []
            if PROJECTS_DIR.is_dir():
                for d in PROJECTS_DIR.iterdir():
                    if not d.is_dir():
                        continue
                    meta = _read_json(d / "meta.json")
                    if not isinstance(meta, dict):
                        continue
                    projects.append({
                        "id": meta.get("id"), "name": meta.get("name"),
                        "created_at": meta.get("created_at"), "updated_at": meta.get("updated_at"),
                        "source": meta.get("source"),
                        "steps": {k: (meta.get("steps") or {}).get(k, {}).get("status", "idle") for k in _STEP_KEYS},
                    })
            projects.sort(key=lambda m: str(m.get("updated_at") or ""), reverse=True)
            return self._send_json({"ok": True, "projects": projects})
        m = re.match(r"^/api/project/([^/]+)$", path)
        if m:
            meta = load_meta(m.group(1))
            if not meta:
                return self._err("项目不存在")
            return self._send_json({"ok": True, "project": meta})
        m = re.match(r"^/api/project/([^/]+)/(model)$", path)
        if m:
            pdir = _project_dir(m.group(1))
            if not pdir:
                return self._err("项目不存在")
            model = _read_json(pdir / "step2" / "model.json")
            if model is None:
                return self._err("步骤2 尚未生成模型")
            return self._send_json({"ok": True, "model": model})
        m = re.match(r"^/api/project/([^/]+)/parts$", path)
        if m:
            pdir = _project_dir(m.group(1))
            if not pdir:
                return self._err("项目不存在")
            parts = _read_json(pdir / "step3" / "parts.json")
            exploded = _read_json(pdir / "step3" / "exploded.json")
            if parts is None:
                return self._err("步骤3 尚未生成零件")
            return self._send_json({"ok": True, "parts": parts, "exploded": exploded})
        m = re.match(r"^/api/project/([^/]+)/download/all$", path)
        if m:
            return self._download_all(m.group(1))
        m = re.match(r"^/api/project/([^/]+)/artifact/(.+)$", path)
        if m:
            return self._serve_artifact(m.group(1), m.group(2), download="download" in query)
        if path == "/api/version":
            return self._send_json({"ok": True, "version": VERSION})
        if path.startswith("/api/"):
            return self._err("未知接口", 404)
        return self._serve_static(path)

    # ---- POST routes ----
    def _route_post(self, path: str) -> None:
        if path == "/api/projects":
            data = self._body_json()
            meta = create_project(str(data.get("name") or "未命名项目"))
            return self._send_json({"ok": True, "project": meta})
        m = re.match(r"^/api/project/([^/]+)/(upload|settings|palette|run-all|step/([1-6]))$", path)
        if not m:
            return self._err("未知接口", 404)
        pid, action, step = m.group(1), m.group(2), m.group(3)
        meta = load_meta(pid)
        if not meta:
            return self._err("项目不存在")
        pdir = PROJECTS_DIR / pid
        if action == "upload":
            return self._handle_upload(meta, pdir)
        if action == "settings":
            data = self._body_json()
            with _project_lock(pid):
                meta = load_meta(pid) or meta
                meta["settings"] = validate_settings(data.get("settings") or {}, meta["settings"])
                _reset_steps(meta)
                save_meta(meta)
            return self._send_json({"ok": True, "settings": meta["settings"]})
        if action == "palette":
            data = self._body_json()
            try:
                pal = _validate_palette(data)
            except ValueError as e:
                return self._err(str(e))
            with _project_lock(pid):
                _write_json(pdir / "palette.json", pal)
                meta = load_meta(pid) or meta
                meta["palette_used"] = {"name": pal["name"], "count": len(pal["colors"]),
                                        "file": "palette.json", "custom": True}
                _reset_steps(meta)
                save_meta(meta)
            return self._send_json({"ok": True, "palette_used": meta["palette_used"]})
        if action == "run-all":
            return self._send_json(run_all(pid))
        if step:
            return self._send_json(run_step(pid, int(step)))
        return self._err("未知接口", 404)

    # ---- handlers ----
    def _handle_upload(self, meta: dict, pdir: Path) -> None:
        """上传/替换/删除单个视图：role = front/back/left/right/top/bottom（默认 front）。

        三视图模式：正面必填，右视/俯视可选（见 CONTRACT §3.2a）；
        任意传图模式（multi_view）：最多 6 张，每个方向唯一（见 CONTRACT §3.2b）。
        文件命名 source_<role>.<ext>；meta.sources 登记；任何变更清空步骤状态。
        """
        data = self._body_json()
        role = str(data.get("role") or "front").strip().lower()
        _roles = ("front", "back", "left", "right", "top", "bottom", "reference")
        if role not in _roles:
            return self._err("role 只支持 front/back/left/right/top/bottom/reference")
        pid = meta["id"]
        label = {"front": "正面图", "back": "背面图", "left": "左视图",
                 "right": "右视图", "top": "俯视图", "bottom": "仰视图",
                 "reference": "参考成品图"}[role]
        with _project_lock(pid):
            meta = load_meta(pid) or meta
            # 删除该角色
            if data.get("remove"):
                for old in pdir.glob(f"source_{role}.*"):
                    try:
                        old.unlink()
                    except Exception:
                        pass
                meta.setdefault("sources", {}).pop(role, None)
                if role == "front":
                    meta["source"] = meta["sources"].get("front")
                    for old in pdir.glob("source.*"):
                        try:
                            old.unlink()
                        except Exception:
                            pass
                _reset_steps(meta)
                save_meta(meta)
                log(f"upload remove role={role} -> {pid}")
                return self._send_json({"ok": True, "removed": role, "sources": meta.get("sources") or {},
                                        "project": meta})
            b64 = str(data.get("data_base64") or "")
            if "," in b64 and b64.strip().lower().startswith("data:"):
                b64 = b64.split(",", 1)[1]
            try:
                raw = base64.b64decode(b64, validate=False)
            except Exception:
                return self._err("图片 base64 解码失败")
            if not raw:
                return self._err("图片为空")
            if len(raw) > MAX_UPLOAD_BYTES:
                return self._err("图片超过 20MB 限制")
            filename = str(data.get("filename") or f"{role}.png")
            ext = Path(filename).suffix.lower()
            if ext not in IMAGE_EXTS:
                return self._err(f"不支持的图片格式：{ext or '(无扩展名)'}（支持 png/jpg/webp/bmp/gif）")
            # 换图前清掉该角色旧文件（避免 png/jpg 并存）
            for old in pdir.glob(f"source_{role}.*"):
                try:
                    old.unlink()
                except Exception:
                    pass
            target = pdir / f"source_{role}{ext}"
            tmp = target.with_suffix(target.suffix + ".tmp")
            with open(tmp, "wb") as f:
                f.write(raw)
            os.replace(tmp, target)
            if role == "front":
                # 兼容旧版流水线：正面图同时写一份 source.<ext>
                for old in pdir.glob("source.*"):
                    try:
                        old.unlink()
                    except Exception:
                        pass
                try:
                    shutil.copyfile(target, pdir / f"source{ext}")
                except Exception:
                    pass
            dims = _image_dims(target)
            entry = {"file": target.name, "w": dims[0], "h": dims[1],
                     "format": ext.lstrip("."), "uploaded_at": now_iso(),
                     "bytes": len(raw), "filename": filename, "role": role}
            meta.setdefault("sources", {})
            meta["sources"][role] = entry
            if role == "front":
                meta["source"] = entry
            if data.get("name"):
                meta["name"] = str(data["name"]).strip()[:60] or meta["name"]
            _reset_steps(meta)
            save_meta(meta)
        log(f"upload {label} {target.name} {dims[0]}x{dims[1]} -> {pid}")
        resp = {"ok": True, "role": role, "source": entry,
                "sources": meta.get("sources") or {}, "project": meta}
        views = [k for k in ("front", "back", "left", "right", "top", "bottom")
                 if (meta.get("sources") or {}).get(k)]
        if (meta.get("sources") or {}).get("reference"):
            resp["reference"] = True
        resp["views"] = views
        if len(views) >= 4 or any(k in ("back", "left", "bottom") for k in views):
            resp["mode_hint"] = "multi_view"
        else:
            resp["mode_hint"] = "three_view" if len(views) >= 2 else "single"
        return self._send_json(resp)

    def _serve_artifact(self, pid: str, relpath: str, download: bool = False) -> None:
        pdir = _project_dir(pid)
        if not pdir:
            return self._err("项目不存在")
        rel = Path(relpath)
        if rel.is_absolute() or ".." in rel.parts:
            return self._err("非法路径", 400)
        target = (pdir / rel).resolve()
        try:
            target.relative_to(pdir.resolve())
        except ValueError:
            return self._err("非法路径", 400)
        if not target.is_file():
            return self._err(f"产物不存在：{relpath}", 404)
        ctype = _content_type(target)
        extra = {}
        if download:
            extra["Content-Disposition"] = f'attachment; filename="{target.name}"'
        try:
            body = target.read_bytes()
        except Exception as e:
            return self._err(f"读取产物失败：{e}", 500)
        return self._send_bytes(body, ctype, extra=extra)

    def _download_all(self, pid: str) -> None:
        pdir = _project_dir(pid)
        if not pdir:
            return self._err("项目不存在")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for f in sorted(pdir.rglob("*")):
                if f.is_file() and f.name != "meta.json.tmp":
                    zf.write(f, arcname=str(f.relative_to(pdir)))
        return self._send_bytes(buf.getvalue(), "application/zip",
                                extra={"Content-Disposition": f'attachment; filename="{pid}.zip"'})

    def _serve_static(self, path: str) -> None:
        rel = path.lstrip("/") or "index.html"
        target = (WEB_DIR / rel).resolve()
        try:
            target.relative_to(WEB_DIR.resolve())
        except ValueError:
            return self._err("非法路径", 400)
        if target.is_dir():
            target = target / "index.html"
        if not target.is_file():
            # SPA fallback：未知无扩展名路径回 index.html
            if "." not in Path(rel).name:
                target = WEB_DIR / "index.html"
            if not target.is_file():
                msg = "<!doctype html><meta charset=utf-8><h1>BeadVoxel 工作台</h1><p>前端资源缺失：web/index.html</p>"
                return self._send_bytes(msg.encode("utf-8"), "text/html; charset=utf-8", 404)
        body = target.read_bytes()
        return self._send_bytes(body, _content_type(target))


# ───────────────────────────────────────────────────────────── 杂项 ──

_CTYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".pdf": "application/pdf",
    ".vox": "application/octet-stream",
    ".txt": "text/plain; charset=utf-8",
    ".woff2": "font/woff2",
}


def _content_type(p: Path) -> str:
    ext = p.suffix.lower()
    if ext in _CTYPES:
        return _CTYPES[ext]
    guess = mimetypes.guess_type(str(p))[0]
    return guess or "application/octet-stream"


def _image_dims(p: Path) -> tuple[int, int]:
    try:
        from PIL import Image  # type: ignore
        with Image.open(p) as im:
            return int(im.width), int(im.height)
    except Exception:
        return (0, 0)


def main() -> None:
    ensure_dirs()
    _write_json(SERVER_JSON, {"pid": os.getpid(), "port": PORT, "version": VERSION,
                              "started_at": now_iso(), "app": APP_NAME})
    log(f"{APP_NAME} v{VERSION} listening on http://{HOST}:{PORT} (root={APP_ROOT})")
    if not default_palette():
        log("WARN: 默认色号表 server/palettes/mard291.json 缺失，步骤1 将不可用")
    try:
        httpd = ThreadingHTTPServer((HOST, PORT), Handler)
    except OSError as e:
        log(f"FATAL: 端口 {PORT} 启动失败：{e}")
        sys.exit(1)
    httpd.daemon_threads = True
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        log("bye")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
