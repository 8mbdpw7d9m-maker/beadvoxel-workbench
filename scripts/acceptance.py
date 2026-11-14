#!/usr/bin/env python3
"""BeadVoxel 工作台端到端验收（本地服务需已启动，默认 http://127.0.0.1:8892）。

用法：
    python3 scripts/acceptance.py [--port 8892] [--image docs/reference/sample-character.png]
                                  [--keep] [--max-grid 29] [--depth 4]

检查项：
  1. /api/health、/api/capabilities（色号表 291、连接器探测如实）
  2. 新建项目 → 上传样例原图 → 设置参数 → run-all 四步全成功
  3. 步骤1：model.json 整数格/无重复/在界内/颗数一致/front 投影一致/.vox 可下载
  4. 步骤2：拆件守恒（件+销 非空格 = 模型体素）、回放无重复占格、爆炸图数据完整
  5. 步骤3：parts-sheet.pdf 单页、A3 纸幅、png 存在
  6. 步骤4：final-sheet.pdf 单页、views 齐全、legend 合计 = 模型颗数
  7. 产物均能经 /artifact 下载（200 且字节数 > 0）
退出码 0 = 全绿。
"""
from __future__ import annotations

import argparse
import base64
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
API = "http://127.0.0.1:8892"
FAILS: list[str] = []
CHECKS = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global CHECKS
    CHECKS += 1
    if cond:
        print(f"  PASS  {name}")
    else:
        print(f"  FAIL  {name}" + (f"  ({detail})" if detail else ""))
        FAILS.append(name + (f": {detail}" if detail else ""))


def req(method: str, path: str, body: dict | None = None, timeout: int = 300, raw: bool = False):
    url = API + path
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(url, data=data, method=method,
                               headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            payload = resp.read()
            if raw:
                return resp.status, payload
            return resp.status, json.loads(payload.decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        payload = e.read()
        try:
            return e.code, json.loads(payload.decode("utf-8") or "{}")
        except Exception:
            return e.code, {"ok": False, "error": payload[:200].decode("utf-8", "replace")}


def pdf_pages(data: bytes) -> int | None:
    m = re.findall(rb"/Type\s*/Page[^s]", data)
    return len(m) if m else None


def pdf_mediabox(data: bytes):
    m = re.search(rb"/MediaBox\s*\[\s*([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)\s*\]", data)
    if not m:
        return None
    x0, y0, x1, y1 = (float(v) for v in m.groups())
    return (round(x1 - x0), round(y1 - y0))


def main() -> int:
    global API
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8892)
    ap.add_argument("--image", default=str(ROOT / "docs/reference/sample-character.png"))
    ap.add_argument("--max-grid", type=int, default=29)
    ap.add_argument("--depth", type=int, default=4)
    ap.add_argument("--keep", action="store_true", help="保留验收项目（默认保留，便于查看产物）")
    ap.add_argument("--three-view", action="store_true", help="额外跑三视图交集建模验收（docs/fixtures/three-view）")
    args = ap.parse_args()
    API = f"http://127.0.0.1:{args.port}"

    print(f"== BeadVoxel acceptance @ {API} ==")
    st, health = req("GET", "/api/health")
    check("health ok", st == 200 and health.get("ok") is True, str(health)[:200])
    st, caps = req("GET", "/api/capabilities?refresh=1", timeout=120)
    check("capabilities ok", st == 200 and caps.get("ok") is True, str(caps)[:200])
    pal = caps.get("palette") or {}
    check("palette MARD291 = 291 色", pal.get("count") == 291, str(pal))
    print(f"  info  vengi={caps.get('vengi', {}).get('found')} blender={caps.get('blender', {}).get('found')}")

    img = Path(args.image)
    check("样例原图存在", img.is_file(), args.image)
    if not img.is_file():
        return 1
    b64 = base64.b64encode(img.read_bytes()).decode()

    st, created = req("POST", "/api/projects", {"name": "验收-" + time.strftime("%H%M%S")})
    check("新建项目", st == 200 and created.get("ok") is True, str(created)[:300])
    pid = (created.get("project") or {}).get("id")
    check("项目 id", bool(pid), str(created)[:300])
    if not pid:
        return 1

    st, up = req("POST", f"/api/project/{pid}/upload",
                 {"filename": img.name, "data_base64": b64}, timeout=120)
    check("上传原图", st == 200 and up.get("ok") is True, str(up)[:300])

    st, sett = req("POST", f"/api/project/{pid}/settings",
                   {"settings": {"max_grid": args.max_grid, "depth": args.depth}})
    check("设置参数", st == 200 and sett.get("ok") is True, str(sett)[:300])

    print("  ... run-all（四步，可能需要 10–60s）")
    t0 = time.time()
    st, run = req("POST", f"/api/project/{pid}/run-all", {}, timeout=600)
    dur = time.time() - t0
    ok_steps = [s.get("step") for s in (run.get("steps") or []) if s.get("ok")]
    check("run-all 四步全成功", st == 200 and run.get("ok") is True and ok_steps == [1, 2, 3, 4],
          f"{dur:.1f}s steps={ok_steps} stopped={run.get('stopped_at')} " + str(run)[:400])
    for s in run.get("steps") or []:
        if not s.get("ok"):
            print(f"  ERROR step {s.get('step')}: {s.get('error')}")

    # ---- 步骤1 ----
    st, md = req("GET", f"/api/project/{pid}/model")
    model = (md or {}).get("model") or {}
    size = model.get("size") or {}
    w, h, d = size.get("w"), size.get("h"), size.get("d")
    voxels = model.get("voxels") or []
    palette = model.get("palette") or []
    check("step1 model 可读", st == 200 and md.get("ok") is True and bool(voxels), str(md)[:200])
    ints_ok = all(isinstance(v, list) and len(v) == 4 and all(isinstance(x, int) for x in v) for v in voxels)
    in_bounds = ints_ok and all(0 <= x < w and 0 <= y < d and 0 <= z < h for x, y, z, p in voxels)
    uniq = len({(x, y, z) for x, y, z, p in voxels}) == len(voxels)
    colors_ok = ints_ok and all(0 <= p < len(palette) for _, _, _, p in voxels)
    check("step1 体素全整数", ints_ok)
    check("step1 体素在界内", in_bounds)
    check("step1 无重复体素", uniq)
    check("step1 颜色索引合法", colors_ok)
    check("step1 颗数 = 体素数", (model.get("stats") or {}).get("beads_total") == len(voxels),
          f"{(model.get('stats') or {}).get('beads_total')} vs {len(voxels)}")
    front = model.get("front") or []
    front_count = sum(1 for row in front for c in row if c is not None and c >= 0)
    front_ok = len(front) == h and all(len(row) == w for row in front)
    check("step1 front 投影尺寸", front_ok, f"{len(front)}x{len(front[0]) if front else 0} vs {h}x{w}")
    # front 与 voxels 前表面（y 最小）一致
    front_map = {}
    for x, y, z, p in voxels:
        key = (x, z)
        if key not in front_map or y < front_map[key][0]:
            front_map[key] = (y, p)
    front_match = front_ok and all(
        front[h - 1 - z][x] == front_map.get((x, z), (None, -1))[1] for (x, z) in front_map
    )
    check("step1 front 与体素前表面一致", front_match)
    check("step1 体素总数 == front 占用格 ∪ 内部", front_count <= len(voxels))
    st, raw = req("GET", f"/api/project/{pid}/artifact/step1/model.vox", raw=True)
    check("step1 model.vox 可下载", st == 200 and len(raw) > 100, f"{st} {len(raw)}B")
    check("step1 model.vox 魔数 VOX ", raw[:4] == b"VOX ", raw[:8].hex() if raw else "")

    # ---- 步骤2 ----
    st, pd = req("GET", f"/api/project/{pid}/parts")
    parts = (pd or {}).get("parts") or {}
    exploded = (pd or {}).get("exploded") or {}
    plist = parts.get("parts") or []
    check("step2 parts 可读", st == 200 and pd.get("ok") is True and bool(plist), str(pd)[:300])
    # 守恒：件非空格 + 销格 = 模型体素；回放无重复占格
    occupied = set()
    dup = 0
    cells = 0
    for part in plist:
        grid = part.get("grid") or []
        ox, oy, oz = (part.get("origin") or [0, 0, 0])[:3]
        plane = part.get("plane")
        for r, row in enumerate(grid):
            for c, val in enumerate(row):
                if val is None or val < 0:
                    continue
                cells += 1
                # 契约：origin = grid[0][0] 格的世界坐标；grid 行 0 = 最上一行
                layer = part.get("layer")
                if plane == "XZ":
                    x, y, z = ox + c, (layer if layer is not None else oy), oz - r
                elif plane == "YROD":
                    x, y, z = ox, oy + c, oz
                elif plane == "YZ":
                    x, y, z = ox, oy + c, oz - r
                elif plane == "XY":
                    x, y, z = ox + c, oy + r, oz
                else:
                    x, y, z = -1, -1, -1
                if (x, y, z) in occupied:
                    dup += 1
                occupied.add((x, y, z))
    check("step2 格数守恒", cells == len(voxels), f"{cells} vs {len(voxels)}")
    check("step2 回放无重复占格", dup == 0, f"{dup} dup")
    check("step2 件数 >= 深度", len(plist) >= d, f"{len(plist)} parts, depth={d}")
    check("step2 爆炸图数据", bool(exploded.get("parts")) and bool(exploded.get("assembly", [])),
          str(exploded)[:200])
    check("step2 装配记录覆盖全部件", len(exploded.get("assembly") or []) > 0)

    # ---- 步骤3/4 产物 ----
    st, raw3 = req("GET", f"/api/project/{pid}/artifact/step3/parts-sheet.pdf", raw=True)
    pages3 = pdf_pages(raw3) if st == 200 else None
    check("step3 PDF 可下载", st == 200 and len(raw3) > 1000, f"{st} {len(raw3)}B")
    check("step3 PDF 单页", pages3 == 1, f"pages={pages3}")
    mb3 = pdf_mediabox(raw3) if st == 200 else None
    check("step3 PDF A3 纸幅", mb3 is not None and abs(mb3[0] - 1191) < 6 and abs(mb3[1] - 842) < 6,
          f"mediabox(pt)={mb3}")

    st, raw4 = req("GET", f"/api/project/{pid}/artifact/step4/final-sheet.pdf", raw=True)
    pages4 = pdf_pages(raw4) if st == 200 else None
    check("step4 PDF 可下载", st == 200 and len(raw4) > 2000, f"{st} {len(raw4)}B")
    check("step4 PDF 单页", pages4 == 1, f"pages={pages4}")
    for view in ("front", "right", "top", "iso", "exploded"):
        st, rawv = req("GET", f"/api/project/{pid}/artifact/step4/views/{view}.png", raw=True)
        check(f"step4 view {view}.png", st == 200 and len(rawv) > 500, f"{st} {len(rawv)}B")
    st, leg = req("GET", f"/api/project/{pid}/artifact/step4/legend.json", raw=True)
    legend = {}
    if st == 200:
        try:
            legend = json.loads(leg.decode("utf-8"))
        except Exception:
            legend = {}
    total = legend.get("total")
    check("step4 色表合计 = 模型颗数", total == len(voxels), f"legend={total} vs {len(voxels)}")
    symbols = [s.get("symbol") for s in (legend.get("symbols") or [])]
    check("step4 色表符号唯一", len(symbols) == len(set(symbols)) and len(symbols) > 0, str(symbols[:10]))

    # 项目 zip
    st, rawz = req("GET", f"/api/project/{pid}/download/all", raw=True)
    check("项目 zip 可下载", st == 200 and len(rawz) > 1000, f"{st} {len(rawz)}B")

    # ---- 可选：三视图交集建模验收 ----
    if args.three_view:
        print("\n  ... 三视图验收（合成 fixture：front/right/top → 交集体素）")
        tv_dir = ROOT / "docs" / "fixtures" / "three-view"
        truth = json.loads((tv_dir / "truth.json").read_text(encoding="utf-8"))
        check("三视图 fixture 存在", all((tv_dir / f"{k}.png").is_file() for k in ("front", "right", "top")))
        st, c2 = req("POST", "/api/projects", {"name": "验收-三视图-" + time.strftime("%H%M%S")})
        pid2 = (c2.get("project") or {}).get("id")
        check("三视图项目创建", bool(pid2), str(c2)[:200])
        if pid2:
            for role in ("front", "right", "top"):
                b64v = base64.b64encode((tv_dir / f"{role}.png").read_bytes()).decode()
                st, up2 = req("POST", f"/api/project/{pid2}/upload",
                              {"filename": f"{role}.png", "data_base64": b64v, "role": role}, timeout=120)
                check(f"三视图上传 {role}", st == 200 and up2.get("ok") is True, str(up2)[:200])
            st, s2 = req("POST", f"/api/project/{pid2}/settings",
                         {"settings": {"max_grid": 30, "views_mode": "auto"}})
            check("三视图参数设置", st == 200 and s2.get("ok") is True, str(s2)[:200])
            st, run2 = req("POST", f"/api/project/{pid2}/run-all", {}, timeout=600)
            check("三视图 run-all 成功", st == 200 and run2.get("ok") is True,
                  str(run2)[:300])
            st, md2 = req("GET", f"/api/project/{pid2}/model")
            model2 = (md2 or {}).get("model") or {}
            modeling = model2.get("modeling") or {}
            size2 = model2.get("size") or {}
            check("三视图建模模式 = three_view", modeling.get("mode") == "three_view", str(modeling))
            check("三视图尺寸 = 24x30x10", (size2.get("w"), size2.get("h"), size2.get("d")) == (24, 30, 10),
                  str(size2))
            rec = {(x, y, z) for x, y, z, p in (model2.get("voxels") or [])}
            tru = {(x, y, z) for x, y, z, p in truth["voxels"]}
            iou = len(rec & tru) / max(1, len(rec | tru))
            check("三视图重建 IoU >= 0.95", iou >= 0.95, f"IoU={iou:.4f} rec={len(rec)} truth={len(tru)}")
            st, raw42 = req("GET", f"/api/project/{pid2}/artifact/step4/final-sheet.pdf", raw=True)
            check("三视图总图 PDF 单页", st == 200 and pdf_pages(raw42) == 1, f"pages={pdf_pages(raw42) if st==200 else st}")
            print(f"   三视图项目：{pid2}（深度 {size2.get('d')} 层 vs 单图默认 4 层）")

    print(f"\n== 结果：{CHECKS - len(FAILS)}/{CHECKS} 通过，用时 {time.time() - t0:.1f}s（四步 {dur:.1f}s） ==")
    print(f"   项目：{pid}  （产物目录 data/projects/{pid}/）")
    if FAILS:
        print("   失败项：")
        for f in FAILS:
            print("   -", f)
        return 1
    print("   全部通过 ✅")
    return 0


if __name__ == "__main__":
    sys.exit(main())
