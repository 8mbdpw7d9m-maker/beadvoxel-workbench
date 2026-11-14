#!/usr/bin/env python3
"""步骤2 v3「分带压平 + 六面壳板」几何核心自测（server/pipeline/decompose.py）。

用法::

    PY=/Users/bytedance/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/python/bin/python3
    $PY scripts/test_decompose.py

两个真实 fixture：
  * data/fixtures/step1-demo/step1/model.json           27×29×4，846 体素（薄模型）
  * data/fixtures/step1-demo-threeview/step1/model.json  24×30×10，2924 体素（深模型）

v3 验收口径（Lead 2026-11-14 拍板）：
  - 两 fixture `ok=true`；件数 薄 ≤30 / 深 ≤70（v5 覆盖优先口径）；无 1 颗件（所有件 ≥2 颗，4 连通、单平面）；
  - 正视投影与原模型逐格一致（含颜色）= 0 差；右/俯视偏差 ≤8%（如实记录在 assemble_stats）；
  - 最大片 薄 ≥120 / 深 ≥200；前 3 片合计 ≥30%（v5 覆盖优先口径）；前后壳 both_ratio ≥80%；
  - 全壳层覆盖：shell_coverage_ok / six_face_ok / left_right_ok / bottom_ok（v5，示例B 左侧缺面修复）；
  - 互锁图全连通、每件 ≥1 互锁、装入路径可行、无重复格、assembled_model 与件矩阵一致；
  - 确定性：两次输出完全一致。

退出码 0/1。
"""
from __future__ import annotations

import json
import sys
import time
from collections import Counter, deque
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "server"
if str(SERVER) not in sys.path:
    sys.path.insert(0, str(SERVER))

from pipeline.decompose import build_box_parts  # noqa: E402

FIXTURES = [
    ("step1-demo", ROOT / "data/fixtures/step1-demo/step1/model.json", False),
    ("step1-demo-threeview", ROOT / "data/fixtures/step1-demo-threeview/step1/model.json", True),
]
CHECKS: list[tuple[str, bool, str]] = []


def check(name: str, cond, detail: str = "") -> bool:
    ok = bool(cond)
    CHECKS.append((name, ok, detail if not ok else ""))
    print(("[PASS] " if ok else "[FAIL] ") + name + ("" if ok else f"\n       {detail}"))
    return ok


def grid_to_world(part: dict, row: int, col: int) -> tuple[int, int, int]:
    """契约 §3.5a 坐标映射（独立实现，用于交叉校验）。"""
    ox, oy, oz = part["origin"]
    plane = part["plane"]
    if plane == "XZ":
        return (ox + col, oy, oz - row)
    if plane == "YZ":
        return (ox, oy + col, oz - row)
    if plane == "XY":
        return (ox + col, oy + row, oz)
    raise ValueError(plane)


def part_cells(part: dict) -> set[tuple[int, int, int]]:
    out = set()
    for row, cols in enumerate(part["grid"]):
        for col, v in enumerate(cols):
            if isinstance(v, int) and v >= 0:
                out.add(grid_to_world(part, row, col))
    return out


def adj4_ok(cells: set[tuple[int, int, int]], plane: str, layer: int) -> bool:
    axis = {"XZ": 1, "YZ": 0, "XY": 2}[plane]
    if len({c[axis] for c in cells}) != 1:
        return False
    if len(cells) <= 1:
        return True
    seen = set()
    start = min(cells)
    dq = deque([start])
    while dq:
        c = dq.popleft()
        if c in seen:
            continue
        seen.add(c)
        for i in (0, 1, 2):
            if i == axis:
                continue
            for s in (1, -1):
                n = list(c)
                n[i] += s
                n = tuple(n)
                if n in cells and n not in seen:
                    dq.append(n)
    return len(seen) == len(cells)


def projection(model_voxels: dict, kind: str) -> dict:
    best = {}
    for (x, y, z), p in model_voxels.items():
        if kind == "front":
            k, v, want_max = (x, z), y, False
        elif kind == "right":
            k, v, want_max = (y, z), x, True
        elif kind == "top":
            k, v, want_max = (x, y), z, True
        else:
            raise ValueError(kind)
        if k not in best or (v > best[k][0] if want_max else v < best[k][0]):
            best[k] = (v, p)
    return {k: val[1] for k, val in best.items()}


def proj_diff(model_voxels: dict, assembled: dict, kind: str) -> tuple[int, int]:
    a = projection(model_voxels, kind)
    b = projection(assembled, kind)
    miss = len(set(a) - set(b))
    extra = len(set(b) - set(a))
    color = sum(1 for k in set(a) & set(b) if a[k] != b[k])
    return miss + extra + color, len(a)


def run_fixture(name: str, path: Path, deep: bool) -> dict:
    model = json.loads(path.read_text())
    W, H, D = model["size"]["w"], model["size"]["h"], model["size"]["d"]
    t0 = time.time()
    res = build_box_parts(model, {})
    dt = (time.time() - t0) * 1000
    parts = res.get("parts") or []
    decomp = res.get("decomp") or {}
    stats = res.get("stats") or {}
    validation = res.get("validation") or {}
    assembled = res.get("assembled_model") or {}
    label = f"{name}"

    # 基础 ok / 结构
    check(f"{label}: 返回 ok=true", res.get("ok") is True, str(res.get("error")))
    check(f"{label}: error 为 None", not res.get("error"))
    check(f"{label}: 耗时 < 5s", dt < 5000, f"{dt:.0f}ms")

    # 件数 / kind
    max_parts = 70 if deep else 30
    kind_n = Counter(p["kind"] for p in parts)
    check(f"{label}: 件数 ≤{max_parts}", len(parts) <= max_parts, f"{len(parts)} 件 {dict(kind_n)}")
    check(f"{label}: panel ≥4", kind_n["panel"] >= 4, str(dict(kind_n)))
    check(f"{label}: tie 2–3", 2 <= kind_n["tie"] <= 3, str(dict(kind_n)))
    check(f"{label}: clip 2–4", 2 <= kind_n["clip"] <= 4, str(dict(kind_n)))
    check(f"{label}: edge 4–8", 4 <= kind_n["edge"] <= 8, str(dict(kind_n)))

    # 每件：≥2 颗、单平面、4 连通、id 唯一
    cell_sets = {p["id"]: part_cells(p) for p in parts}
    sizes = {pid: len(cs) for pid, cs in cell_sets.items()}
    min_beads = min(sizes.values()) if sizes else 0
    check(f"{label}: 所有件 ≥2 颗（无 1 颗件）", min_beads >= 2, f"最小 {min_beads}，{[(p['id'], sizes[p['id']]) for p in parts if sizes[p['id']] < 2]}")
    check(f"{label}: 全部件 4 连通", all(adj4_ok(cs, p["plane"], p["layer"]) for p, cs in ((p, cell_sets[p["id"]]) for p in parts)))
    check(f"{label}: id 唯一", len({p["id"] for p in parts}) == len(parts))
    check(f"{label}: 每件 qty=1 且有 insert_dir", all(p.get("qty") == 1 and len(p.get("insert_dir") or []) == 3 for p in parts))

    # 覆盖：件无重复、件并集 == assembled_model
    all_cells: list[tuple[int, int, int]] = []
    for cs in cell_sets.values():
        all_cells.extend(cs)
    dup = len(all_cells) - len(set(all_cells))
    check(f"{label}: 件之间无重复格", dup == 0, f"{dup} 个重复格")
    asm_vox = {(int(x), int(y), int(z)): int(p) for x, y, z, p in assembled.get("voxels") or []}
    check(f"{label}: assembled_model 非空且与件并集一致", bool(asm_vox) and set(asm_vox) == set(all_cells),
          f"asm={len(asm_vox)} parts={len(set(all_cells))}")
    check(f"{label}: decomp.shell_beads == 装配体颗数", decomp.get("shell_beads") == len(asm_vox),
          f"{decomp.get('shell_beads')} vs {len(asm_vox)}")
    check(f"{label}: assembled_model size 与 model 一致",
          (assembled.get("size") or {}).get("w") == W and (assembled.get("size") or {}).get("h") == H
          and (assembled.get("size") or {}).get("d") == D)
    check(f"{label}: 调色板下标有效", all(0 <= v < len(assembled.get("palette") or []) for v in asm_vox.values()))

    # 三向投影
    model_vox = {(int(x), int(y), int(z)): int(p) for x, y, z, p in model["voxels"]}
    f_diff, _ = proj_diff(model_vox, asm_vox, "front")
    r_diff, r_total = proj_diff(model_vox, asm_vox, "right")
    t_diff, t_total = proj_diff(model_vox, asm_vox, "top")
    a_stats = decomp.get("assemble_stats") or {}
    check(f"{label}: 正视投影逐格一致（含颜色）", f_diff == 0, f"diff={f_diff}")
    r_ratio = r_diff / max(1, r_total)
    t_ratio = t_diff / max(1, t_total)
    check(f"{label}: 右视偏差 ≤8%", r_ratio <= 0.08, f"{r_ratio:.2%}")
    check(f"{label}: 俯视偏差 ≤8%", t_ratio <= 0.08, f"{t_ratio:.2%}")
    check(f"{label}: assemble_stats 如实记录 front/right/top",
          a_stats.get("front_proj_diff") == f_diff
          and abs((a_stats.get("right_proj_diff") or 0) - round(r_ratio, 4)) <= 0.001
          and abs((a_stats.get("top_proj_diff") or 0) - round(t_ratio, 4)) <= 0.001,
          str({k: a_stats.get(k) for k in ("front_proj_diff", "right_proj_diff", "top_proj_diff")}))

    # 强度 / 多层
    layer = decomp.get("layer_stats") or {}
    largest_min = 200 if deep else 120
    check(f"{label}: 最大片 ≥{largest_min}", layer.get("largest_panel", 0) >= largest_min, str(layer))
    check(f"{label}: 前3片占比 ≥30%（v5）", (layer.get("top3_panel_ratio") or 0) >= 0.30, str(layer))
    check(f"{label}: 前后壳 both_ratio ≥80%", (layer.get("front_back_both_ratio") or 0) >= 0.80, str(layer))
    check(f"{label}: front/back 层都在", layer.get("front_cells", 0) > 0 and layer.get("back_cells", 0) > 0, str(layer))

    # v3 集成字段（parts_build 直接信任）
    th = decomp.get("thresholds") or {}
    check(f"{label}: decomp.thresholds.projection_tolerance == 0.08", th.get("projection_tolerance") == 0.08, str(th))
    check(f"{label}: decomp.thresholds.max_parts 正确", th.get("max_parts") == (70 if deep else 30), str(th))
    check(f"{label}: decomp.assemble_stats.min_piece_beads == 真实最小件",
          a_stats.get("min_piece_beads") == min_beads, f"{a_stats.get('min_piece_beads')} vs {min_beads}")
    check(f"{label}: decomp.assemble_stats.assembled_beads == shell_beads",
          a_stats.get("assembled_beads") == decomp.get("shell_beads"), str(a_stats.get("assembled_beads")))
    check(f"{label}: v5 全壳覆盖/六面校验位全 true",
          all(validation.get(k) is True for k in ("shell_coverage_ok", "six_face_ok", "left_right_ok", "bottom_ok")),
          str({k: validation.get(k) for k in ("shell_coverage_ok", "six_face_ok", "left_right_ok", "bottom_ok")}))
    check(f"{label}: decomp.face_cells 六面都有格", isinstance(decomp.get("face_cells"), dict)
          and all(decomp["face_cells"].get(k, 0) > 0 for k in ("F", "B", "L", "R", "T", "D")), str(decomp.get("face_cells")))
    check(f"{label}: shell_coverage_ratio ≥0.997 且 dropped 极少",
          (decomp.get("shell_coverage_ratio") or 0) >= 0.997 and len(decomp.get("dropped_cells") or []) <= 3,
          f"ratio={decomp.get('shell_coverage_ratio')} dropped={len(decomp.get('dropped_cells') or [])}")
    check(f"{label}: decomp.thresholds 与 assemble_stats.thresholds 一致",
          (a_stats.get("thresholds") or {}) == th, str({k: (a_stats.get("thresholds") or {}).get(k) for k in th}))
    check(f"{label}: decomp.validation 存在且关键位为 true",
          isinstance(decomp.get("validation"), dict) and all(
              decomp["validation"].get(k) is True for k in ("projection_ok", "interlock_graph_ok",
                                                            "insertion_ok", "assembled_model_ok",
                                                            "front_projection_ok", "no_duplicate_cells_ok")),
          str(decomp.get("validation")))
    check(f"{label}: 件间无重复世界格（validation.duplicate_world_cells==0）",
          validation.get("duplicate_world_cells") == 0, f"dup={validation.get('duplicate_world_cells')}")
    check(f"{label}: assembly 覆盖全部件（含后加/兜底件）", validation.get("assembly_complete_ok") is True
          and set(x for st in res.get("assembly") or [] for x in st.get("parts") or []) == {p["id"] for p in parts},
          str([st["parts"] for st in res.get("assembly") or []]))
    # v4：单平面 + 真梳齿/槽 + 封边锁
    plane_norm = {"XZ": "Y", "YZ": "X", "XY": "Z"}
    sp_bad = []
    for p in parts:
        cs = cell_sets[p["id"]]
        if not cs:
            continue
        ai = {"X": 0, "Y": 1, "Z": 2}[p["normal"]]
        if len({c[ai] for c in cs}) != 1 or plane_norm.get(p["plane"]) != p["normal"]:
            sp_bad.append(p["id"])
    check(f"{label}: 每件严格单平面（单法向坐标 + plane↔normal 一致）", not sp_bad, f"bad={sp_bad}")
    check(f"{label}: parts[].single_plane 全部为 true", all(p.get("single_plane") is True for p in parts))
    comb_ils = [(p["id"], it) for p in parts for it in (p.get("interlocks") or []) if it.get("type") == "comb"]
    comb_pairs = len(comb_ils) // 2
    check(f"{label}: 真梳齿 comb 对数 ≥4", comb_pairs >= 4, f"{comb_pairs}")
    check(f"{label}: comb 互锁带 teeth/slots/seam 字段",
          all(("teeth" in it and "slots" in it and isinstance(it.get("seam"), list)) for _, it in comb_ils))
    # comb 槽在 grid 中体现为 -1（至少一个 slot_cells 是洞）
    slot_ok = False
    for p in parts:
        cs = cell_sets[p["id"]]
        grid_cells = set(cs)
        for it in p.get("interlocks") or []:
            if it.get("type") != "comb":
                continue
            for sc in it.get("slot_cells") or []:
                if tuple(sc) not in grid_cells:
                    slot_ok = True
                    break
        if slot_ok:
            break
    check(f"{label}: 梳齿槽在件 grid 中体现为洞（-1）", slot_ok)
    # 每对相邻面板都有 comb（有相邻件却无 comb 的面板 = 不合格）
    owner_of = {}
    for p in parts:
        for c in cell_sets[p["id"]]:
            owner_of[c] = p["id"]
    missing_comb = []
    for p in parts:
        if p["kind"] != "panel":
            continue
        if any(it.get("type") == "comb" for it in p.get("interlocks") or []):
            continue
        cs = cell_sets[p["id"]]
        if any(owner_of.get(nb) not in (None, p["id"]) for c in cs for nb in
               ((c[0]+dx, c[1]+dy, c[2]+dz) for dx, dy, dz in
                ((1,0,0),(-1,0,0),(0,1,0),(0,-1,0),(0,0,1),(0,0,-1)))):
            missing_comb.append(p["id"])
    check(f"{label}: 有相邻件的面板都有 comb（每对相邻面板至少 1 真梳齿）", not missing_comb, f"missing={missing_comb}")
    # edge ≥3 颗且与两侧错位互补（有 comb/slot 互锁）；clip ≥5 颗且 ≥2 槽
    edge_bad = [(p["id"], sizes[p["id"]]) for p in parts if p["kind"] == "edge"
                and "拆分件" not in (p.get("note") or "")
                and (sizes[p["id"]] < 3 or not any(it.get("type") in ("comb", "slot") for it in p.get("interlocks") or []))]
    clip_bad = []
    for p in parts:
        if p["kind"] != "clip" or "拆分件" in (p.get("note") or ""):
            continue
        combs = [it for it in p.get("interlocks") or [] if it.get("type") == "comb"]
        _sl = sum(int(it.get("slots", 0)) for it in combs)
        _te = sum(int(it.get("teeth", 0)) for it in combs)
        if sizes[p["id"]] < 5 or (_sl < 2 and _te < 2):
            clip_bad.append((p["id"], sizes[p["id"]], _sl, _te))
    check(f"{label}: edge ≥3 颗且与面板错位咬合", not edge_bad, f"bad={edge_bad}")
    check(f"{label}: H 卡 ≥5 颗且 ≥2 槽/凸齿咬合", not clip_bad, f"bad={clip_bad}")
    check(f"{label}: validation.single_plane_ok/comb_ok/edge_lock_ok 全 true",
          all(validation.get(k) is True for k in ("single_plane_ok", "comb_ok", "edge_lock_ok")))
    check(f"{label}: decomp.comb 统计存在且 pairs≥4", (decomp.get("comb") or {}).get("pairs", 0) >= 4, str(decomp.get("comb")))
    check(f"{label}: 装配步骤写明梳齿对齐", any("梳齿" in (st.get("text") or "") or "齿" in (st.get("text") or "")
                                                  for st in res.get("assembly") or []))
    # v6：物理可行装配顺序（反向拆卸法）
    seq = decomp.get("sequence") or {}
    seq_order = list(seq.get("order") or [])
    seq_dirs = seq.get("insert_dir") or {}
    all_ids = {p["id"] for p in parts}
    check(f"{label}: sequence.order 覆盖全件恰好一次",
          len(seq_order) == len(parts) and len(set(seq_order)) == len(parts) and set(seq_order) == all_ids,
          f"order={len(seq_order)} parts={len(parts)}")
    check(f"{label}: sequence.feasible=true 且无 blocked",
          seq.get("feasible") is True and not (seq.get("removal_check") or {}).get("blocked"),
          str(seq.get("removal_check", {}).get("blocked") or seq.get("validation")))
    check(f"{label}: sequence.validation.no_collision=true", (seq.get("validation") or {}).get("no_collision") is True)
    check(f"{label}: validation.insertion_ok 与 sequence 自洽",
          validation.get("insertion_ok") is True and (seq.get("validation") or {}).get("order_ok") is True)
    check(f"{label}: 每件 insert_dir 为单位轴向整数",
          set(seq_dirs) == all_ids and all(
              isinstance(d, list) and len(d) == 3 and sum(1 for v in d if v != 0) == 1
              and all(v in (-1, 0, 1) for v in d) for d in seq_dirs.values()),
          str({k: seq_dirs.get(k) for k in list(seq_dirs)[:3]}))
    stages = list(seq.get("stages") or [])
    check(f"{label}: sequence.stages 6–12 段", 6 <= len(stages) <= 12, f"{len(stages)} 段")
    stage_ids = [x["id"] for st in stages for x in (st.get("parts") or [])]
    check(f"{label}: stages 覆盖全件且顺序与 order 一致",
          len(stage_ids) == len(set(stage_ids)) == len(parts) and stage_ids == seq_order,
          f"stages {len(stage_ids)} vs order {len(seq_order)}")
    check(f"{label}: 每段有 title/parts/assembled_parts 且累计正确",
          all(st.get("title") and st.get("parts") and isinstance(st.get("assembled_parts"), list) for st in stages)
          and stages[-1].get("assembled_parts") and set(stages[-1]["assembled_parts"]) == all_ids)
    check(f"{label}: sequence.principle 非空", bool(seq.get("principle")))
    # 独立复核：按 order 的逆序（拆卸）逐件沿 -insert_dir 抽出，扫掠不得与其余件相交
    remaining = {p["id"]: set(cell_sets[p["id"]]) for p in parts}
    removal_ok = True
    bad_step = None
    dims = (W, D, H)
    nbr6 = ((1,0,0),(-1,0,0),(0,1,0),(0,-1,0),(0,0,1),(0,0,-1))
    for pid in reversed(seq_order):
        d = [-v for v in seq_dirs[pid]]  # 抽出方向 = -insert_dir
        cells = remaining[pid]
        # 沿 d 平移直到所有格离开包围盒
        kmax = 0
        for (x, y, z) in cells:
            for i, di in enumerate(d):
                if di > 0:
                    kmax = max(kmax, dims[i] - (x, y, z)[i])
                elif di < 0:
                    kmax = max(kmax, (x, y, z)[i] + 1)
        hit = None
        for k in range(1, kmax + 1):
            for (x, y, z) in cells:
                pp = (x + d[0] * k, y + d[1] * k, z + d[2] * k)
                if not (0 <= pp[0] < dims[0] and 0 <= pp[1] < dims[1] and 0 <= pp[2] < dims[2]):
                    continue
                for qid, qcells in remaining.items():
                    if qid != pid and pp in qcells:
                        hit = (pid, qid, k)
                        break
                if hit:
                    break
            if hit:
                break
        if hit:
            removal_ok = False
            bad_step = hit
            break
        del remaining[pid]
    check(f"{label}: 反向拆卸独立复核无碰撞", removal_ok, f"blocked at {bad_step}")
    print(f"       [seq] order[:8]={seq_order[:8]} stages={len(stages)} feasible={seq.get('feasible')} "
          f"insertion_ok={validation.get('insertion_ok')}")
    # 结构校验位
    for key in ("coverage_ok", "planar_ok", "connected_ok", "interlock_graph_ok", "projection_ok",
                "insertion_ok", "strength_ok", "layer_ok", "part_count_ok", "min_beads_ok", "connector_count_ok"):
        check(f"{label}: validation.{key}", validation.get(key) is True, str({k: v for k, v in validation.items() if k != "warnings"}))

    # 互锁图连通 & 每件 ≥1
    graph = {p["id"]: set() for p in parts}
    no_il = []
    for p in parts:
        if not p.get("interlocks"):
            no_il.append(p["id"])
        for it in p.get("interlocks") or []:
            w = it.get("with")
            if w in graph:
                graph[p["id"]].add(w)
                graph[w].add(p["id"])
    seen = set()
    if graph:
        dq = deque([next(iter(graph))])
        while dq:
            v = dq.popleft()
            if v in seen:
                continue
            seen.add(v)
            dq.extend(graph[v] - seen)
    check(f"{label}: 互锁图全连通且每件 ≥1 互锁", len(seen) == len(graph) and not no_il, f"无互锁={no_il}")

    # 装配 / 爆炸 / 平面种类
    check(f"{label}: assembly 非空", bool(res.get("assembly")))
    check(f"{label}: explode 覆盖所有件且方向非零", set(res.get("explode") or {}) == set(graph) and all(any(abs(v) > 0 for v in d) for d in (res.get("explode") or {}).values()))
    planes = {p["plane"] for p in parts}
    check(f"{label}: 平面种类 ≥2（混合切割）", len(planes) >= 2, str(planes))

    # 爆炸/装配 step 文本
    check(f"{label}: assembly steps 连续编号", [s.get("step") for s in res.get("assembly") or []] == list(range(1, len(res.get("assembly") or []) + 1)))
    return {"name": name, "ok": res.get("ok"), "parts": len(parts), "kinds": dict(kind_n),
            "min": min_beads, "largest": layer.get("largest_panel"), "top3": layer.get("top3_panel_ratio"),
            "both": layer.get("front_back_both_ratio"), "front": f_diff, "right": round(r_ratio, 4),
            "top": round(t_ratio, 4), "ms": round(dt, 1)}


def main() -> int:
    summaries = []
    results = {}
    for name, path, deep in FIXTURES:
        print("=" * 82)
        print(f"### {name}  {'(深模型)' if deep else '(薄模型)'}")
        print("=" * 82)
        try:
            summaries.append(run_fixture(name, path, deep))
            results[name] = build_box_parts(json.loads(path.read_text()), {})
        except Exception as exc:  # noqa: BLE001
            check(f"{name}: 无异常", False, repr(exc))

    # 确定性：两次输出完全一致
    for name, path, deep in FIXTURES:
        print("=" * 82)
        model = json.loads(path.read_text())
        r1 = json.dumps(build_box_parts(model, {}), sort_keys=True, ensure_ascii=False)
        r2 = json.dumps(build_box_parts(model, {}), sort_keys=True, ensure_ascii=False)
        check(f"{name}: 确定性（两次输出完全一致）", r1 == r2)

    print("\n" + "=" * 82)
    print("v3 指标汇总：")
    for s in summaries:
        print(f"  {s['name']}: ok={s['ok']} parts={s['parts']} {s['kinds']} min={s['min']} "
              f"largest={s['largest']} top3={s['top3']} both={s['both']} "
              f"front={s['front']} right={s['right']} top={s['top']} ({s['ms']}ms)")
    failed = [c for c in CHECKS if not c[1]]
    total = len(CHECKS)
    print("=" * 82)
    if failed:
        print(f"结果：{total - len(failed)}/{total} 通过，{len(failed)} 失败，{sum(s['ms'] for s in summaries):.0f}ms")
        print("失败项：")
        for name, _, detail in failed:
            print(f" - {name}: {detail}")
        return 1
    print(f"结果：{total}/{total} 全部通过，{sum(s['ms'] for s in summaries):.0f}ms")
    return 0


if __name__ == "__main__":
    sys.exit(main())
