#!/usr/bin/env python3
"""v2（盒式壳体拆件）Blender 连接器支持自测。

    python3 tools/tests/test_v2_part_geometry.py           # 纯几何断言（快，不需要 Blender）
    python3 tools/tests/test_v2_part_geometry.py --render  # 追加 Blender 5 视图渲染断言

检查内容见 tools/tests/v2_checks.py：
- plane 映射公式（XZ/YZ/XY/YROD，严格按 CONTRACT §3.5a）
- v2 fixture 覆盖/颜色（parts 世界格 = model 体素，一格不重不漏）
- 三维爆炸位移（x/y/z 全轴应用、每格平移=offset、三轴两侧向外扩）
- 缺 exploded.json 时按平面法向的回退位移
- 未知 plane 显式报错
- （--render）5 视图渲染成功、命名严格、无洋红兜底、render_report 正确

退出码：0 全 PASS；1 有 FAIL。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import v2_checks  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="v2 part geometry / render checks")
    parser.add_argument("--render", action="store_true", help="追加 Blender 渲染检查（约 5-10s）")
    parser.add_argument("--engine", default="EEVEE")
    parser.add_argument("--out", default="", help="渲染输出目录（默认 fixture/render）")
    parser.add_argument("--json", action="store_true", help="stdout 只输出 JSON")
    args = parser.parse_args(argv)

    fixtures = v2_checks.write_fixtures()
    checks = v2_checks.geometry_checks(fixtures)
    meta = {}
    if args.render:
        render_result, meta = v2_checks.render_checks(
            fixtures, out_dir=(args.out or None), engine=args.engine)
        checks.extend(render_result)

    result = {
        "ok": all(item["ok"] for item in checks),
        "checks": checks,
        "fixture": fixtures["info"],
        "render": meta,
    }
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=1))
    else:
        for item in checks:
            print(("PASS" if item["ok"] else "FAIL"), item["name"], "-", item["detail"])
        passed = sum(1 for item in checks if item["ok"])
        print(f"\n[{passed}/{len(checks)}] pass, fixture={fixtures['out_dir']}")
        if meta:
            print(f"render: {meta.get('duration_ms')}ms engine={meta.get('engine_used')} dir={meta.get('render_dir')}")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
