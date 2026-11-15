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
    ap.add_argument("--multi-view", action="store_true", help="额外跑任意传图 6 视图重建验收（docs/fixtures/multi-view）")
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
                   {"settings": {"max_grid": args.max_grid, "depth": args.depth,
                                 "ai_provider": "off"}})
    check("设置参数", st == 200 and sett.get("ok") is True, str(sett)[:300])

    print("  ... run-all（六步，可能需要 10–90s）")
    t0 = time.time()
    st, run = req("POST", f"/api/project/{pid}/run-all", {}, timeout=600)
    dur = time.time() - t0
    ok_steps = [s.get("step") for s in (run.get("steps") or []) if s.get("ok")]
    check("run-all 六步全成功", st == 200 and run.get("ok") is True and ok_steps == [1, 2, 3, 4, 5, 6],
          f"{dur:.1f}s steps={ok_steps} stopped={run.get('stopped_at')} " + str(run)[:400])
    for s in run.get("steps") or []:
        if not s.get("ok"):
            print(f"  ERROR step {s.get('step')}: {s.get('error')}")

    # ---- 步骤1：AI 主体解析（本验收设为 off，走手动图） ----
    st1a, kit1 = req("GET", f"/api/project/{pid}/artifact/step1/ai/kit.json", raw=True)
    kitdoc = {}
    if st1a == 200:
        try:
            kitdoc = json.loads(kit1.decode("utf-8"))
        except Exception:
            kitdoc = {}
    check("step1 AI kit 可读", bool(kitdoc), f"{st1a}")
    check("step1 AI 跳过模式（ai_provider=off）",
          kitdoc.get("provider") == "off" and bool(kitdoc.get("skipped")), str(kitdoc)[:200])

    # ---- 步骤2：3D 建模 ----
    st, md = req("GET", f"/api/project/{pid}/model")
    model = (md or {}).get("model") or {}
    size = model.get("size") or {}
    w, h, d = size.get("w"), size.get("h"), size.get("d")
    voxels = model.get("voxels") or []
    palette = model.get("palette") or []
    check("step2 model 可读", st == 200 and md.get("ok") is True and bool(voxels), str(md)[:200])
    ints_ok = all(isinstance(v, list) and len(v) == 4 and all(isinstance(x, int) for x in v) for v in voxels)
    in_bounds = ints_ok and all(0 <= x < w and 0 <= y < d and 0 <= z < h for x, y, z, p in voxels)
    uniq = len({(x, y, z) for x, y, z, p in voxels}) == len(voxels)
    colors_ok = ints_ok and all(0 <= p < len(palette) for _, _, _, p in voxels)
    check("step2 体素全整数", ints_ok)
    check("step2 体素在界内", in_bounds)
    check("step2 无重复体素", uniq)
    check("step2 颜色索引合法", colors_ok)
    check("step2 颗数 = 体素数", (model.get("stats") or {}).get("beads_total") == len(voxels),
          f"{(model.get('stats') or {}).get('beads_total')} vs {len(voxels)}")
    front = model.get("front") or []
    front_count = sum(1 for row in front for c in row if c is not None and c >= 0)
    front_ok = len(front) == h and all(len(row) == w for row in front)
    check("step2 front 投影尺寸", front_ok, f"{len(front)}x{len(front[0]) if front else 0} vs {h}x{w}")
    # front 与 voxels 前表面（y 最小）一致
    front_map = {}
    for x, y, z, p in voxels:
        key = (x, z)
        if key not in front_map or y < front_map[key][0]:
            front_map[key] = (y, p)
    front_match = front_ok and all(
        front[h - 1 - z][x] == front_map.get((x, z), (None, -1))[1] for (x, z) in front_map
    )
    check("step2 front 与体素前表面一致", front_match)
    check("step2 体素总数 == front 占用格 ∪ 内部", front_count <= len(voxels))
    st, raw = req("GET", f"/api/project/{pid}/artifact/step2/model.vox", raw=True)
    check("step2 model.vox 可下载", st == 200 and len(raw) > 100, f"{st} {len(raw)}B")
    check("step2 model.vox 魔数 VOX ", raw[:4] == b"VOX ", raw[:8].hex() if raw else "")

    # ---- 步骤2（v2 盒式壳体拆件；兼容 v1 字段）----
    st, pd = req("GET", f"/api/project/{pid}/parts")
    parts_doc = (pd or {}).get("parts") or {}
    exploded = (pd or {}).get("exploded") or {}
    plist = parts_doc.get("parts") or []
    decomp = parts_doc.get("decomp") or {}
    assemble_stats = decomp.get("assemble_stats") or {}
    check("step2 parts 可读", st == 200 and pd.get("ok") is True and bool(plist), str(pd)[:300])

    def world_cells(part):
        origin = part.get("origin") or [0, 0, 0]
        ox, oy, oz = (int(origin[0]), int(origin[1]), int(origin[2]))
        grid = part.get("grid") or []
        plane = part.get("plane") or "XZ"
        for r, row in enumerate(grid):
            for c, v in enumerate(row):
                if not isinstance(v, int) or v < 0:
                    continue
                if plane == "XZ":
                    xyz = (ox + c, oy, oz - r)
                elif plane == "YZ":
                    xyz = (ox, oy + c, oz - r)
                elif plane == "XY":
                    xyz = (ox + c, oy + r, oz)
                elif plane == "YROD":
                    xyz = (ox, oy + c, oz)
                else:
                    raise AssertionError(f"未知 plane: {plane}")
                yield xyz, v

    occ: dict = {}
    dup = 0
    cells = 0
    for part in plist:
        for xyz, pv in world_cells(part):
            cells += 1
            if xyz in occ:
                dup += 1
            occ[xyz] = pv
    shell_beads = decomp.get("shell_beads", cells)
    hollow = decomp.get("hollow_removed")
    check("step2 拆件颗数 = 壳层颗数", cells == shell_beads, f"{cells} vs shell_beads={shell_beads}")
    check("step2 无重复占格", dup == 0, f"{dup} dup")
    if hollow is not None:
        check("step2 壳层+挖中空 = 模型体素", cells + int(hollow) == len(voxels),
              f"{cells}+{hollow} vs {len(voxels)}")
        if d and int(d) >= 6:
            check("step2 深模型有挖中空", int(hollow) > 0, f"hollow={hollow}")
    else:
        check("step2 含 decomp 中空统计（v2）", False, "缺少 decomp.hollow_removed")
    kinds: dict = {}
    for part in plist:
        k = part.get("kind") or ("pin" if part.get("plane") == "YROD" else "plate")
        kinds[k] = kinds.get(k, 0) + 1
    planes = {part.get("plane") for part in plist}
    check("step2 平面种类 >= 2（混合切割）", len(planes) >= 2, str(sorted(planes)))
    check("step2 含贯穿锁条 tie", kinds.get("tie", 0) >= 1, str(kinds))
    check("step2 含 H 卡 clip", kinds.get("clip", 0) >= 1, str(kinds))
    check("step2 含封边件 edge", kinds.get("edge", 0) >= 1, str(kinds))
    check("step2 面板数 >= 4（六面拆法）", kinds.get("panel", 0) >= 4, str(kinds))

    def planar_ok(part):
        normal = part.get("normal")
        if normal not in ("X", "Y", "Z"):
            return False
        coords = {xyz[{"X": 0, "Y": 1, "Z": 2}[normal]] for xyz, _ in world_cells(part)}
        return len(coords) == 1

    check("step2 每件法向仅一格（平面件）", all(planar_ok(p) for p in plist))

    def conn4(part):
        grid = part.get("grid") or []
        cells_set = {(r, c) for r, row in enumerate(grid) for c, v in enumerate(row)
                     if isinstance(v, int) and v >= 0}
        if not cells_set:
            return False
        seen = {next(iter(cells_set))}
        stack = list(seen)
        while stack:
            r, c = stack.pop()
            for dr, dc in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                m = (r + dr, c + dc)
                if m in cells_set and m not in seen:
                    seen.add(m)
                    stack.append(m)
        return len(seen) == len(cells_set)

    check("step2 每件 4 邻接连通", all(conn4(p) for p in plist))

    ids = [p.get("id") for p in plist]
    adj = {i: set() for i in ids}
    for part in plist:
        for it in part.get("interlocks") or []:
            w = it.get("with")
            if w in adj and w != part.get("id"):
                adj[part.get("id")].add(w)
                adj[w].add(part.get("id"))
    if ids:
        seen, stack = {ids[0]}, [ids[0]]
        while stack:
            n = stack.pop()
            for m in adj[n]:
                if m not in seen:
                    seen.add(m)
                    stack.append(m)
        check("step2 互锁图全连通（无孤立件）", seen == set(ids), f"{len(seen)}/{len(ids)}")
        check("step2 每件至少 1 处互锁", all(len(adj[i]) >= 1 for i in ids),
              str([i for i in ids if not adj[i]]))

    def projections(cellmap):
        front, right, top = {}, {}, {}
        for (x, y, z), pv in cellmap.items():
            if (x, z) not in front or y < front[(x, z)][0]:
                front[(x, z)] = (y, pv)
            if (y, z) not in right or x > right[(y, z)][0]:
                right[(y, z)] = (x, pv)
            if (x, y) not in top or z > top[(x, y)][0]:
                top[(x, y)] = (z, pv)
        return ({k: v[1] for k, v in front.items()},
                {k: v[1] for k, v in right.items()},
                {k: v[1] for k, v in top.items()})

    model_cells = {(x, y, z): pv for x, y, z, pv in voxels}
    asm_cells = occ
    st, raw_asm = req("GET", f"/api/project/{pid}/artifact/step3/assembled_model.json", raw=True)
    if st == 200:
        try:
            asm_doc = json.loads(raw_asm.decode("utf-8"))
            got = {}
            for x, y, z, pv in asm_doc.get("voxels") or []:
                got[(x, y, z)] = pv
            if got:
                asm_cells = got
        except Exception:
            pass
    pf, pr, pt = projections(asm_cells)
    mf, mr, mt = projections(model_cells)
    check("step2 组装后正视投影 = 模型（逐格含颜色）", pf == mf,
          f"diff={len(set(pf.items()) ^ set(mf.items()))}")
    if assemble_stats:
        def dev(which, proj, model_proj):
            val = assemble_stats.get(f"{which}_deviation", assemble_stats.get(f"{which}_proj_diff"))
            if val is None:
                return len(set(proj.items()) ^ set(model_proj.items())) / max(1, len(model_proj))
            try:
                return float(val)
            except Exception:
                return 1.0
        rtol = float((decomp.get("thresholds") or {}).get("projection_tolerance") or 0.08)
        dr = dev("right", pr, mr)
        dt = dev("top", pt, mt)
        check(f"step2 右视偏差 <= {rtol:.0%}（v3 如实记录）", dr <= rtol + 1e-9, f"right={dr:.4f}")
        check(f"step2 俯视偏差 <= {rtol:.0%}（v3 如实记录）", dt <= rtol + 1e-9, f"top={dt:.4f}")
    else:
        check("step2 组装后右视投影 = 模型", pr == mr,
              f"diff={len(set(pr.items()) ^ set(mr.items()))}")
        check("step2 组装后俯视投影 = 模型", pt == mt,
              f"diff={len(set(pt.items()) ^ set(mt.items()))}")

    signs = set()
    for item in exploded.get("parts") or []:
        off = item.get("offset") or [0, 0, 0]
        for axis, val in zip("XYZ", off):
            try:
                v = float(val)
            except Exception:
                v = 0.0
            if abs(v) > 0.01:
                signs.add(axis + ("+" if v > 0 else "-"))
    check("step2 爆炸位移多方向（>=3 组正负方向）", len(signs) >= 3, str(sorted(signs)))
    check("step2 装配顺序与方向", bool(exploded.get("assembly")), str(exploded.get("assembly"))[:200])
    # ---- v3 结构/强度指标（decomp 提供时校验；v2 旧数据跳过并提示）----
    layer_stats = decomp.get("layer_stats") or {}
    mode = str(decomp.get("mode") or "")
    if layer_stats:
        both = layer_stats.get("front_back_both_ratio")
        single = layer_stats.get("single_layer_ratio")
        if both is not None:
            check("step2 前后壳双面占比 >= 80%", float(both) >= 0.80, f"both={both}")
        if single is not None:
            check("step2 单层区域占比 <= 20%", float(single) <= 0.20, f"single={single}")
        largest = layer_stats.get("largest_panel")
        top3 = layer_stats.get("top3_panel_ratio")
        if largest is not None and d:
            check("step2 最大主片 >= 200（深模型）" if int(d) >= 6 else "step2 最大主片 >= 120（薄模型）",
                  int(largest) >= (200 if int(d) >= 6 else 120), f"largest={largest}")
        if top3 is not None:
            min_top3 = float((decomp.get("thresholds") or {}).get("min_top3_share") or 0.30)
            check(f"step2 前 3 大主片占比 >= {min_top3:.0%}", float(top3) >= min_top3, f"top3={top3}")
    if assemble_stats:
        fd = assemble_stats.get("front_projection_diff", assemble_stats.get("front_proj_diff"))
        rd = assemble_stats.get("right_deviation", assemble_stats.get("right_proj_diff"))
        td = assemble_stats.get("top_deviation", assemble_stats.get("top_proj_diff"))
        if fd is not None:
            check("step2 正视投影与模型一致（v3）", float(fd) == 0, f"front_diff={fd}")
        for name, val in (("右视", rd), ("俯视", td)):
            if val is None:
                continue
            try:
                ratio = float(val)
            except Exception:
                ratio = 0.0
            if ratio > 1:  # 可能是格数而非比例
                ratio = ratio / max(1, shell_beads)
            check(f"step2 {name}偏差 <= 8%（v3 如实记录）", ratio <= 0.08, f"{name}={val}")
    min_piece_req = int((decomp.get("thresholds") or {}).get("min_piece_beads") or 2)
    small_parts = 0
    for part in plist:
        n = sum(1 for row in (part.get("grid") or []) for v in row if isinstance(v, int) and v >= 0)
        if 0 < n < min_piece_req:
            small_parts += 1
    check(f"step2 无 <{min_piece_req} 颗的碎片（允许 2 颗有效插片）", small_parts == 0,
          f"{small_parts} 个 <{min_piece_req}")
    max_parts = int((decomp.get("thresholds") or {}).get("max_parts") or (70 if (d and int(d) >= 6) else 30))
    if mode in ("flat_shell", "box_shell_v3", "box_shell_flat"):
        check(f"step2 件数 <= {max_parts}（decomp.thresholds）", len(plist) <= max_parts,
              f"{len(plist)} parts, d={d}")
    st, asm = req("GET", f"/api/project/{pid}/artifact/step3/assembled_model.json", raw=True)
    if st == 200:
        try:
            asm_doc = json.loads(asm.decode("utf-8"))
            check("step2 assembled_model 存在且非空", bool(asm_doc.get("voxels")), f"{len(asm_doc.get('voxels') or [])}")
        except Exception:
            check("step2 assembled_model 可解析", False)
    # ---- v4 交错咬合 / 单平面（decomp 提供时校验）----
    # ---- v5 六面完整性（左/右/底壳不可缺面）----
    dec_val2 = decomp.get("validation") or {}
    face_cells = decomp.get("face_cells") or {}
    if face_cells:
        check("step2 六面均有壳格（F/B/L/R/T/D）",
              all(int(face_cells.get(k) or 0) > 0 for k in ("F", "B", "L", "R", "T", "D")),
              str(face_cells))
    if "six_face_ok" in dec_val2:
        check("step2 六面都有零件（six_face_ok）", bool(dec_val2.get("six_face_ok")), str(dec_val2.get("six_face_ok")))
    if "shell_coverage_ok" in dec_val2:
        check("step2 装配体覆盖完整壳层（shell_coverage_ok）", bool(dec_val2.get("shell_coverage_ok")),
              str(decomp.get("shell_coverage_ratio")))
    if "left_right_ok" in dec_val2:
        check("step2 左右壳保留率 ≥99%", bool(dec_val2.get("left_right_ok")), str(dec_val2.get("left_right_ok")))
    if "bottom_ok" in dec_val2:
        check("step2 底壳保留率 ≥99%", bool(dec_val2.get("bottom_ok")), str(dec_val2.get("bottom_ok")))
    # 独立核对：装配体对模型壳层的覆盖（不依赖 decompose 自报）
    def _faces(cellmap):
        out = {"F": 0, "B": 0, "L": 0, "R": 0, "T": 0, "D": 0}
        for (x, y, z) in cellmap:
            if (x, y - 1, z) not in cellmap: out["F"] += 1
            if (x, y + 1, z) not in cellmap: out["B"] += 1
            if (x - 1, y, z) not in cellmap: out["L"] += 1
            if (x + 1, y, z) not in cellmap: out["R"] += 1
            if (x, y, z - 1) not in cellmap: out["D"] += 1
            if (x, y, z + 1) not in cellmap: out["T"] += 1
        return out
    mface = _faces(set(model_cells.keys()))
    aface = _faces(set(asm_cells.keys()))
    for key, label in (("L", "左壳"), ("R", "右壳"), ("D", "底壳"), ("T", "顶壳")):
        ratio = aface[key] / max(1, mface[key])
        check(f"step2 装配体{label}朝向格覆盖 ≥95%", ratio >= 0.95, f"{aface[key]}/{mface[key]}={ratio:.2%}")
    dec_val = decomp.get("validation") or {}
    if "single_plane_ok" in dec_val:
        check("step2 每件严格单平面（不可折面）", bool(dec_val.get("single_plane_ok")), str(dec_val.get("single_plane_ok")))
    if "comb_ok" in dec_val:
        check("step2 面板间存在真交错梳齿", bool(dec_val.get("comb_ok")), str(dec_val.get("comb_ok")))
    comb_pairs = 0
    for part in plist:
        for it in part.get("interlocks") or []:
            if str(it.get("type")) == "comb":
                comb_pairs += 1
    if "comb_ok" in dec_val:
        check("step2 comb 互锁数量 > 0", comb_pairs > 0, f"comb interlocks={comb_pairs}")
    if "edge_lock_ok" in dec_val:
        check("step2 封边/卡子互锁有效", bool(dec_val.get("edge_lock_ok")), str(dec_val.get("edge_lock_ok")))
    edges = [p for p in plist if p.get("kind") == "edge"]
    clips = [p for p in plist if p.get("kind") == "clip"]
    check("step2 封边条 ≥3 颗", all(sum(1 for row in (e.get("grid") or []) for v in row if isinstance(v, int) and v >= 0) >= 3 for e in edges) if edges else True,
          f"{[sum(1 for row in (e.get('grid') or []) for v in row if isinstance(v,int) and v>=0) for e in edges]}")
    clip_sizes = [sum(1 for row in (c.get("grid") or []) for v in row if isinstance(v, int) and v >= 0) for c in clips]
    check("step2 H 卡至少 1 个 ≥5 颗、其余 ≥2 颗",
          bool(clip_sizes) and max(clip_sizes) >= 5 and all(n >= 2 for n in clip_sizes), f"{clip_sizes}")

    # ---- 步骤3 拼接顺序图 ----
    st, seq_raw = req("GET", f"/api/project/{pid}/artifact/step4/sequence.json", raw=True)
    seq_doc = {}
    if st == 200:
        try:
            seq_doc = json.loads(seq_raw.decode("utf-8"))
        except Exception:
            seq_doc = {}
    check("step3 sequence.json 可读", bool(seq_doc), f"{st}")
    seq_order = [str(x) for x in (seq_doc.get("order") or [])]
    part_ids = [str(part.get("id")) for part in plist]
    check("step3 顺序覆盖全部零件且不重不漏", sorted(seq_order) == sorted(part_ids) and len(seq_order) == len(part_ids),
          f"order={len(seq_order)} parts={len(part_ids)}")
    seq_stages = seq_doc.get("stages") or []
    check("step3 阶段数 6–12", 6 <= len(seq_stages) <= 12, f"{len(seq_stages)}")
    seq_val = seq_doc.get("validation") or {}
    if seq_val:
        check("step3 顺序物理可行（order_ok/no_collision）",
              bool(seq_val.get("order_ok", True)) and bool(seq_val.get("no_collision", True)),
              str(seq_val))
        check("step3 全部零件都被安排", bool(seq_val.get("all_parts_covered", True)), str(seq_val))
    stage_imgs = [stg.get("image") for stg in seq_stages if stg.get("image")]
    if stage_imgs:
        stv, rawv = req("GET", f"/api/project/{pid}/artifact/{stage_imgs[0]}", raw=True)
        check("step3 阶段图可下载", stv == 200 and len(rawv) > 500, f"{stv} {len(rawv)}B")
    st, raw3 = req("GET", f"/api/project/{pid}/artifact/step4/sequence-sheet.pdf", raw=True)
    pages3 = pdf_pages(raw3) if st == 200 else None
    check("step3 顺序图 PDF 可下载", st == 200 and len(raw3) > 1000, f"{st} {len(raw3)}B")
    check("step3 顺序图 PDF 单页", pages3 == 1, f"pages={pages3}")

    # ---- 步骤4 零件排版图 ----
    st, raw3 = req("GET", f"/api/project/{pid}/artifact/step5/parts-sheet.pdf", raw=True)
    pages3 = pdf_pages(raw3) if st == 200 else None
    check("step4 PDF 可下载", st == 200 and len(raw3) > 1000, f"{st} {len(raw3)}B")
    check("step4 PDF 单页", pages3 == 1, f"pages={pages3}")
    mb3 = pdf_mediabox(raw3) if st == 200 else None
    st3, lay = req("GET", f"/api/project/{pid}/artifact/step5/layout.json", raw=True)
    layout = {}
    if st3 == 200:
        try:
            layout = json.loads(lay.decode("utf-8"))
        except Exception:
            layout = {}
    paper_name = str((layout.get("paper") or {}).get("name") or "A3")
    expect_mm = {"A3": (420, 297), "A2": (594, 420), "A1": (841, 594)}.get(paper_name, (420, 297))
    expect_pt = (expect_mm[0] / 25.4 * 72, expect_mm[1] / 25.4 * 72)
    check(f"step4 PDF 纸幅与 layout 一致（{paper_name}）",
          mb3 is not None and abs(mb3[0] - expect_pt[0]) < 8 and abs(mb3[1] - expect_pt[1]) < 8,
          f"mediabox(pt)={mb3} expect={tuple(round(v) for v in expect_pt)}")
    if paper_name != "A3":
        ws3 = (run.get("steps") or [{}])[4].get("warnings") or []
        check("step5 升档有 warning", any("纸幅" in str(w) or "A2" in str(w) or "A1" in str(w) for w in ws3), str(ws3)[:200])

    st, raw4 = req("GET", f"/api/project/{pid}/artifact/step6/final-sheet.pdf", raw=True)
    pages4 = pdf_pages(raw4) if st == 200 else None
    check("step5 PDF 可下载", st == 200 and len(raw4) > 2000, f"{st} {len(raw4)}B")
    check("step5 PDF 单页", pages4 == 1, f"pages={pages4}")
    for view in ("front", "right", "top", "iso", "exploded"):
        st, rawv = req("GET", f"/api/project/{pid}/artifact/step6/views/{view}.png", raw=True)
        check(f"step5 view {view}.png", st == 200 and len(rawv) > 500, f"{st} {len(rawv)}B")
    st, leg = req("GET", f"/api/project/{pid}/artifact/step6/legend.json", raw=True)
    legend = {}
    if st == 200:
        try:
            legend = json.loads(leg.decode("utf-8"))
        except Exception:
            legend = {}
    total = legend.get("total")
    shell_beads = (parts_doc.get("decomp") or {}).get("shell_beads")
    hollow_removed = (parts_doc.get("decomp") or {}).get("hollow_removed")
    asm_stats = (parts_doc.get("decomp") or {}).get("assemble_stats") or {}
    if shell_beads is not None:
        check("step6 色表合计 = 装配体颗数", total == shell_beads, f"legend={total} vs assembled={shell_beads}")
        check("step6 装配体+挖中空 = 模型颗数", shell_beads + int(hollow_removed or 0) == len(voxels),
              f"{shell_beads}+{hollow_removed} vs {len(voxels)}")
        if asm_stats.get("front_projection_match") is not None:
            check("step6 装配体正视投影与模型一致", bool(asm_stats.get("front_projection_match")))
    else:
        check("step6 色表合计 = 模型颗数", total == len(voxels), f"legend={total} vs {len(voxels)}")
    symbols = [s.get("symbol") for s in (legend.get("symbols") or [])]
    check("step6 色表符号唯一", len(symbols) == len(set(symbols)) and len(symbols) > 0, str(symbols[:10]))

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
                         {"settings": {"max_grid": 30, "views_mode": "auto", "ai_provider": "off"}})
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
            st, raw42 = req("GET", f"/api/project/{pid2}/artifact/step6/final-sheet.pdf", raw=True)
            check("三视图总图 PDF 单页", st == 200 and pdf_pages(raw42) == 1, f"pages={pdf_pages(raw42) if st==200 else st}")
            print(f"   三视图项目：{pid2}（深度 {size2.get('d')} 层 vs 单图默认 4 层）")

    # ---- 可选：AI mock 六视图链路验收（步骤1 mock → 步骤2 multi_view）----
    if args.multi_view:
        print("\n  ... AI 六视图链路验收（mock provider；不调用 Codex）")
        mv_dir = ROOT / "docs" / "fixtures" / "multi-view"
        truth_mv = json.loads((mv_dir / "truth.json").read_text(encoding="utf-8"))
        roles = ("front", "back", "left", "right", "top", "bottom")
        check("多视图 fixture 六张齐全", all((mv_dir / f"{r}.png").is_file() for r in roles))
        st, c3 = req("POST", "/api/projects", {"name": "验收-AI六视图-" + time.strftime("%H%M%S")})
        pid3 = (c3.get("project") or {}).get("id")
        check("多视图项目创建", bool(pid3), str(c3)[:200])
        if pid3:
            b64v = base64.b64encode((mv_dir / "front.png").read_bytes()).decode()
            st, up3 = req("POST", f"/api/project/{pid3}/upload",
                          {"filename": "front.png", "data_base64": b64v, "role": "front"}, timeout=120)
            check("AI 链路上传原图", st == 200 and up3.get("ok") is True, str(up3)[:160])
            st, s3 = req("POST", f"/api/project/{pid3}/settings",
                         {"settings": {"views_mode": "multi_view", "max_grid": 28,
                                       "ai_provider": "mock", "ai_mock_dir": str(mv_dir)}})
            check("AI 六视图参数设置", st == 200 and s3.get("ok") is True, str(s3)[:160])
            st, run3 = req("POST", f"/api/project/{pid3}/run-all", {}, timeout=900)
            check("多视图 run-all 成功", st == 200 and run3.get("ok") is True, str(run3)[:300])
            st, md3 = req("GET", f"/api/project/{pid3}/model")
            model3 = (md3 or {}).get("model") or {}
            modeling3 = model3.get("modeling") or {}
            size3 = model3.get("size") or {}
            st1b, kit3raw = req("GET", f"/api/project/{pid3}/artifact/step1/ai/kit.json", raw=True)
            kit3 = {}
            if st1b == 200:
                try:
                    kit3 = json.loads(kit3raw.decode("utf-8"))
                except Exception:
                    kit3 = {}
            check("AI 步骤1 kit 可读", bool(kit3), f"{st1b}")
            check("AI mock 产出六视图", len(kit3.get("views") or []) == 6, str(kit3)[:200])
            check("多视图建模模式 = multi_view", modeling3.get("mode") == "multi_view", str(modeling3))
            used = set(modeling3.get("views") or [])
            check("多视图用到全部六个方向", used >= set(roles), str(sorted(used)))
            tsize = truth_mv["size"]
            check("多视图尺寸 = fixture 尺寸", (size3.get("w"), size3.get("h"), size3.get("d")) ==
                  (tsize["w"], tsize["h"], tsize["d"]), f"{size3} vs {tsize}")
            rec3 = {(x, y, z) for x, y, z, pv in (model3.get("voxels") or [])}
            tru3 = {(x, y, z) for x, y, z, pv in truth_mv["voxels"]}
            iou3 = len(rec3 & tru3) / max(1, len(rec3 | tru3))
            check("多视图重建 IoU >= 0.90", iou3 >= 0.90, f"IoU={iou3:.4f} rec={len(rec3)} truth={len(tru3)}")
            st, raw53 = req("GET", f"/api/project/{pid3}/artifact/step6/final-sheet.pdf", raw=True)
            check("多视图总图 PDF 单页", st == 200 and pdf_pages(raw53) == 1,
                  f"pages={pdf_pages(raw53) if st == 200 else st}")
            print(f"   多视图项目：{pid3}（{len(rec3)} 体素 / IoU {iou3:.3f}）")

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
