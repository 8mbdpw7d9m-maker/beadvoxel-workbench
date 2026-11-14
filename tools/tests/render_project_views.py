#!/usr/bin/env python3
"""用 Blender 连接器渲染任意项目的 step1/model.json + step2/parts.json（联调/自查用）。

用法::

    # 渲染真实项目到项目的 step4/views（覆盖内置视图；一般由 server step4 自动做）
    python3 tools/tests/render_project_views.py --project data/projects/<pid>

    # 只渲染到指定目录（不碰项目产物，推荐联调时用）
    python3 tools/tests/render_project_views.py --project data/projects/<pid> \
        --out tools/evidence/<name>/views

    # 也支持直接给 model/parts 文件
    python3 tools/tests/render_project_views.py --model a/step1/model.json --parts a/step2/parts.json --out /tmp/views

输出：{out}/front.png right.png top.png iso.png exploded.png + render_report.json，
并在 stdout 打印连接器返回的 JSON（ok/outputs/duration_ms/engine_used/warnings/error）。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parents[1]
PROJECT_ROOT = TOOLS_DIR.parent
sys.path.insert(0, str(TOOLS_DIR))

from connectors import blender  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="render a bead-voxel project with Blender")
    parser.add_argument("--project", default="", help="项目目录（含 step1/model.json, step2/parts.json）")
    parser.add_argument("--model", default="")
    parser.add_argument("--parts", default="")
    parser.add_argument("--out", default="")
    parser.add_argument("--engine", default="EEVEE", help="EEVEE(默认)/WORKBENCH/CYCLES")
    parser.add_argument("--views", default="front,right,top,iso,exploded")
    parser.add_argument("--ppv", type=float, default=36.0)
    parser.add_argument("--json", action="store_true", help="stdout 只输出 JSON")
    args = parser.parse_args(argv)

    if args.project:
        project = Path(args.project).resolve()
        model = project / "step1" / "model.json"
        parts = project / "step2" / "parts.json"
        out = Path(args.out).resolve() if args.out else project / "step4" / "views"
    elif args.model:
        model = Path(args.model).resolve()
        parts = Path(args.parts).resolve() if args.parts else None
        out = Path(args.out).resolve() if args.out else model.parent.parent / "step4" / "views"
    else:
        parser.error("需要 --project 或 --model")

    views = [v.strip() for v in args.views.split(",") if v.strip()]
    started = time.time()
    result = blender.render_views(model, parts, out, views=views, engine=args.engine, ppv=args.ppv)
    result["total_wall_ms"] = int((time.time() - started) * 1000)
    result["model"] = str(model)
    result["parts"] = str(parts) if parts else None
    result["out_dir"] = str(out)

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=1))
    else:
        print(json.dumps(result, ensure_ascii=False, indent=1))
        print("\n[render_project_views] ok=%s engine=%s duration_ms=%s wall_ms=%s out=%s"
              % (result["ok"], result.get("engine_used"), result.get("duration_ms"),
                 result["total_wall_ms"], out), file=sys.stderr)
        for name, path in (result.get("outputs") or {}).items():
            size = blender.png_size(path)
            print(f"  {name}: {path} {size[0]}x{size[1]}" if size else f"  {name}: {path}", file=sys.stderr)
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
