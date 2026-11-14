#!/usr/bin/env python3
"""一键自检两个连接器：Vengi voxconvert + Blender headless。

运行（纯标准库，系统 python3 / 工作台 python 都可以）::

    python3 tools/smoke_connectors.py                    # 完整自检（含渲染，约 20~30s）
    python3 tools/smoke_connectors.py --skip-render      # 只测 vengi
    python3 tools/smoke_connectors.py --out /tmp/smoke   # 换输出目录
    python3 tools/smoke_connectors.py --json             # 只打印 JSON 能力矩阵

产物默认写到 ``tools/evidence/sample_8x6x4/``（另有 ``tools/evidence/sample_v2_box_shell/``
为 v2 盒式壳体拆件 fixture，覆盖 XZ/YZ/XY/YROD plane + 三维爆炸位移）：
- model.json / parts.json / exploded.json    自造 8×6×4 测试件（W=8 H=6 D=4，72 体素）
- vengi/model_lua.vox                         vengi Lua 脚本生成（主路径）
- vengi/model_py.vox                          Python 标准库生成（交叉对手）
- vengi/roundtrip/                            voxconvert 转 obj/gltf/回读
- render/ + render_workbench/                 Blender 渲染的 5 视图
- smoke_report.json / smoke.log               能力矩阵与全部真实日志

退出码：0 = 关键能力全部通过；1 = 有失败项（失败项在 JSON 的 checks 里如实列出）。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = TOOLS_DIR.parent
sys.path.insert(0, str(TOOLS_DIR))
sys.path.insert(0, str(TOOLS_DIR / "tests"))

from connectors import blender, vengi  # noqa: E402
from make_test_fixtures import write_fixtures  # noqa: E402
import v2_checks  # noqa: E402  (v2 盒式壳体拆件支持检查)

RUN_LOGS = []
JSON_MODE = False  # --json 时人读日志改走 stderr，stdout 只输出纯 JSON 能力矩阵


def log(message: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {message}"
    print(line, file=sys.stderr if JSON_MODE else sys.stdout, flush=True)
    RUN_LOGS.append(line)


class Checker:
    def __init__(self):
        self.checks = []

    def add(self, name: str, ok: bool, detail="", critical=True):
        record = {"name": name, "ok": bool(ok), "detail": detail, "critical": critical}
        self.checks.append(record)
        mark = "PASS" if ok else ("FAIL" if critical else "WARN")
        log(f"{mark} {name}: {detail}")
        return record

    def run(self, name, func, critical=True):
        try:
            ok, detail = func()
        except Exception as exc:  # noqa: BLE001
            ok, detail = False, f"EXC {type(exc).__name__}: {exc}"
            RUN_LOGS.append(traceback.format_exc())
        return self.add(name, ok, detail, critical)

    def ok(self, only_critical=True):
        relevant = [c for c in self.checks if c["critical"] or not only_critical]
        return all(c["ok"] for c in relevant)


def voxel_set(parsed: dict) -> set:
    return {(x, y, z, c) for (x, y, z, c) in parsed.get("voxel_list", [])}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="bead-voxel connectors smoke test")
    parser.add_argument("--out", default=str(TOOLS_DIR / "evidence" / "sample_8x6x4"))
    parser.add_argument("--skip-render", action="store_true")
    parser.add_argument("--engine", default="EEVEE")
    parser.add_argument("--views", default="front,right,top,iso,exploded")
    parser.add_argument("--json", action="store_true", help="只打印 JSON 能力矩阵")
    args = parser.parse_args(argv)

    global JSON_MODE
    JSON_MODE = bool(args.json)
    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    started = time.time()
    checker = Checker()
    matrix = {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "root": str(PROJECT_ROOT), "out_dir": str(out_dir)}

    # ---------------------------------------------------------------- 0. fixtures
    fixtures = write_fixtures(out_dir)
    model = fixtures["model"]
    model_path = out_dir / "model.json"
    parts_path = out_dir / "parts.json"
    log(f"fixtures: {out_dir / 'model.json'} 8x6x4 {len(model['voxels'])} voxels, palette={len(model['palette'])}")
    checker.add("fixtures.8x6x4", len(model["voxels"]) == 72 and model["size"] == {"w": 8, "h": 6, "d": 4},
                f"{len(model['voxels'])} voxels / size {model['size']} / {len(fixtures['parts']['parts'])} parts")
    matrix["fixture"] = fixtures["info"]

    # ---------------------------------------------------------------- 1. vengi
    vengi_probe = vengi.probe(force=True)
    matrix["vengi"] = {"probe": vengi_probe}
    checker.add("vengi.probe.found", vengi_probe["found"],
                f"version={vengi_probe['version']} path={vengi_probe['path']}")
    checker.add("vengi.probe.script_support", vengi_probe["script_support"],
                f"Lua --script 实测生成: {vengi_probe.get('lua', {}).get('script_mechanism')}")
    sample_formats = {"vox", "obj", "gltf", "qb", "qbt", "ply", "stl"}
    present_formats = set(vengi_probe.get("formats") or [])
    matrix["vengi"]["savable_formats"] = sorted(present_formats)
    checker.add("vengi.probe.formats", bool(sample_formats & present_formats),
                f"{len(present_formats)} 个可导扩展名；含 vox={('vox' in present_formats)} "
                f"obj={('obj' in present_formats)} gltf={('gltf' in present_formats)}")

    vengi_dir = out_dir / "vengi"
    vengi_dir.mkdir(parents=True, exist_ok=True)
    # 把连接器生成的 Lua 脚本也落盘成证据（可手动用 voxconvert 复现同一条命令）
    normalized = vengi.model_to_voxel_set(model)
    (vengi_dir / "gen_bead_model.lua").write_text(vengi._build_lua_script(normalized), encoding="utf-8")
    lua_result = vengi.generate_vox(model, vengi_dir / "model_lua.vox", prefer_lua=True)
    matrix["vengi"]["generate_lua"] = {k: v for k, v in lua_result.items() if k != "log"}
    checker.add("vengi.generate.lua", lua_result["ok"] and lua_result["method"] == "lua" and lua_result.get("verified"),
                f"method={lua_result['method']} voxels={lua_result.get('voxels')} warnings={lua_result.get('warnings')}")

    py_result = vengi.generate_vox(model, vengi_dir / "model_py.vox", prefer_lua=False)
    matrix["vengi"]["generate_python"] = py_result
    checker.add("vengi.generate.python", py_result["ok"] and py_result["method"] == "python-stdlib",
                f"method={py_result['method']} voxels={py_result.get('voxels')}")

    if (vengi_dir / "model_lua.vox").is_file() and (vengi_dir / "model_py.vox").is_file():
        lua_parsed = vengi.parse_vox(vengi_dir / "model_lua.vox")
        py_parsed = vengi.parse_vox(vengi_dir / "model_py.vox")
        same = voxel_set(lua_parsed) == voxel_set(py_parsed) and lua_parsed["size"] == py_parsed["size"]
        matrix["vengi"]["lua_vs_python_identical"] = {
            "identical": same,
            "lua": {"size": lua_parsed["size"], "voxels": lua_parsed["voxels"]},
            "python": {"size": py_parsed["size"], "voxels": py_parsed["voxels"]},
        }
        checker.add("vengi.lua_equals_python", same,
                    f"Lua/Python 两路生成逐格一致={same}（{lua_parsed['voxels']} voxels, size={lua_parsed['size']}）")

    validate = vengi.validate_vox(vengi_dir / "model_lua.vox")
    matrix["vengi"]["validate"] = validate
    checker.add("vengi.validate_vox", validate["ok"] and validate["size"] == [8, 6, 4] and validate["voxels"] == 72,
                f"size={validate['size']} voxels={validate['voxels']} backend={validate['backend']} "
                f"voxconvert_readback={validate.get('voxconvert', {}).get('ok')}")

    readback = vengi.readback_scene(vengi_dir / "model_lua.vox")
    matrix["vengi"]["readback_json"] = {k: readback.get(k) for k in ("ok", "size", "voxels", "mesh", "model_name")}
    checker.add("vengi.readback", readback.get("ok") and readback.get("size") == [8, 6, 4] and readback.get("voxels") == 72,
                f"voxconvert --json all -> size={readback.get('size')} voxels={readback.get('voxels')} mesh={readback.get('mesh')}")

    # 回归检查：纯黑 #000000 是有效色号（RGBA=(0,0,0,255)），不能被当成空调色板槽
    black_model = {
        "size": {"w": 2, "h": 1, "d": 1},
        "palette": [{"code": "H7", "hex": "#000000"}, {"code": "A1", "hex": "#FFFFFF"}],
        "voxels": [[0, 0, 0, 0], [1, 0, 0, 1]],
    }
    black_out = vengi_dir / "black_palette.vox"
    black_gen = vengi.generate_vox(black_model, black_out, prefer_lua=True)
    black_val = vengi.validate_vox(black_out)
    matrix["vengi"]["black_palette"] = {
        "generate": {k: black_gen.get(k) for k in ("ok", "method", "verified", "warnings")},
        "validate": {k: black_val.get(k) for k in ("ok", "palette_colors", "voxels", "size")},
    }
    checker.add("vengi.black_palette_count",
                black_gen["ok"] and black_val["ok"] and black_val["palette_colors"] == 2,
                f"纯黑 #000000 计为有效色号: palette_colors={black_val.get('palette_colors')} (期望 2), "
                f"method={black_gen.get('method')}, ok={black_val.get('ok')}")

    roundtrip = vengi.roundtrip(vengi_dir / "model_lua.vox", vengi_dir / "roundtrip", formats=("obj", "gltf"))
    matrix["vengi"]["roundtrip"] = roundtrip
    checker.add("vengi.convert_roundtrip", roundtrip["ok"],
                f"obj={roundtrip['conversions'][0]['ok']}({roundtrip['conversions'][0].get('bytes')}B) "
                f"gltf={roundtrip['conversions'][1]['ok']}({roundtrip['conversions'][1].get('bytes')}B, "
                f"meshes={roundtrip['conversions'][1].get('gltf_meshes')}) "
                f"back_vox={roundtrip['back_to_vox'] and roundtrip['back_to_vox'].get('voxels')}")

    # 失败路径必须如实返回 ok=False（不吞异常、不假成功）
    checker.add("vengi.validate_missing_file", vengi.validate_vox(out_dir / "no_such_model.vox")["ok"] is False,
                "不存在的 .vox -> ok=False")
    checker.add("vengi.convert_missing_input", vengi.convert(out_dir / "no_such_model.vox", out_dir / "x.obj")["ok"] is False,
                "不存在的输入 -> ok=False")

    # ---------------------------------------------------------------- 2. blender
    blender_probe = blender.probe(force=True)
    matrix["blender"] = {"probe": blender_probe}
    checker.add("blender.probe.found", blender_probe["found"],
                f"version={blender_probe['version']} path={blender_probe['path']}")

    if not args.skip_render and blender_probe["found"]:
        views = [v.strip() for v in args.views.split(",") if v.strip()]
        render = blender.render_views(model_path, parts_path, out_dir / "render",
                                      views=views, engine=args.engine)
        matrix["blender"]["render"] = render
        matrix["blender"]["png_sizes"] = {
            view: blender.png_size(path) for view, path in (render.get("outputs") or {}).items()
        }
        checker.add("blender.render_views",
                    render["ok"] and len(render["outputs"]) == len(views),
                    f"engine_used={render.get('engine_used')} duration_ms={render.get('duration_ms')} "
                    f"outputs={list(render.get('outputs') or {})} png={matrix['blender']['png_sizes']} "
                    f"error={render.get('error')}")

        wb = blender.render_views(model_path, parts_path, out_dir / "render_workbench",
                                  views=["front", "iso"], engine="WORKBENCH")
        matrix["blender"]["render_workbench"] = {k: v for k, v in wb.items() if k != "log_tail"}
        checker.add("blender.render_workbench", wb["ok"],
                    f"engine_used={wb.get('engine_used')} error={wb.get('error')}", critical=False)

        cyc = blender.render_views(model_path, parts_path, out_dir / "render_cycles",
                                   views=["front"], engine="CYCLES", timeout=600)
        matrix["blender"]["render_cycles"] = {k: v for k, v in cyc.items() if k != "log_tail"}
        checker.add("blender.render_cycles", cyc["ok"],
                    f"engine_used={cyc.get('engine_used')} error={cyc.get('error')}", critical=False)

        bad = blender.render_views(model_path, parts_path, out_dir / "render_bad",
                                   views=["front"], engine="BOGUS", allow_engine_fallback=False)
        matrix["blender"]["bad_engine"] = {k: v for k, v in bad.items() if k != "log_tail"}
        checker.add("blender.bad_engine_returns_error", bad["ok"] is False,
                    f"未知 engine -> ok=False error={bad.get('error')}")
        checker.add("blender.missing_model_returns_error",
                    blender.render_views(out_dir / "no_such_model.json", None, out_dir / "x")["ok"] is False,
                    "不存在的 model.json -> ok=False")
    else:
        matrix["blender"]["render"] = {"skipped": True, "reason": "probe 未找到 Blender 或 --skip-render"}

    # ---------------------------------------------------------------- 3. v2 盒式壳体拆件（CONTRACT §3.5a）
    v2_fixtures = v2_checks.write_fixtures()
    matrix["v2_fixture"] = v2_fixtures["info"]
    for item in v2_checks.geometry_checks(v2_fixtures):
        checker.add(item["name"], item["ok"], item["detail"])
    if not args.skip_render and blender_probe["found"]:
        v2_render_checks, v2_render_meta = v2_checks.render_checks(v2_fixtures)
        matrix["v2_render"] = v2_render_meta
        for item in v2_render_checks:
            checker.add(item["name"], item["ok"], item["detail"])
    else:
        checker.add("v2.render_views", False,
                    "跳过 v2 渲染检查（Blender 未安装或 --skip-render）", critical=False)

    # ---------------------------------------------------------------- 4. 报告
    duration_ms = int((time.time() - started) * 1000)
    matrix["duration_ms"] = duration_ms
    matrix["checks"] = checker.checks
    matrix["ok"] = checker.ok()
    matrix["free_software"] = "全部免费本地软件（vengi MIT / Blender GPL-2.0-or-later），无需登录、无需联网运行"
    matrix["failures"] = [c["name"] for c in checker.checks if not c["ok"]]
    report_path = out_dir / "smoke_report.json"
    report_path.write_text(json.dumps(matrix, ensure_ascii=False, indent=1), encoding="utf-8")
    (out_dir / "smoke.log").write_text("\n".join(RUN_LOGS) + "\n", encoding="utf-8")

    if args.json:
        print(json.dumps(matrix, ensure_ascii=False, indent=1))
    else:
        log("")
        log(f"==== 能力矩阵 {out_dir / 'smoke_report.json'} ====")
        log(f"vengi   : found={vengi_probe['found']} version={vengi_probe['version']} "
            f"script_support={vengi_probe['script_support']} formats={len(vengi_probe['formats'])}")
        log(f"blender : found={blender_probe['found']} version={blender_probe['version']} "
            f"render={matrix['blender'].get('render', {}).get('ok') if isinstance(matrix['blender'].get('render'), dict) else None}")
        v2_meta = matrix.get("v2_render") or {}
        log(f"v2      : planes={matrix['v2_fixture'].get('planes')} "
            f"offset_axes={matrix['v2_fixture'].get('offset_axes')} "
            f"render_ok={v2_meta.get('ok')} duration_ms={v2_meta.get('duration_ms')}")
        passed = sum(1 for c in checker.checks if c["ok"])
        log(f"checks  : {passed}/{len(checker.checks)} pass, duration={duration_ms}ms, ok={matrix['ok']}")
        if matrix["failures"]:
            log(f"FAILURES: {matrix['failures']}")
    return 0 if matrix["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
