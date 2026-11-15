#!/usr/bin/env python3
"""步骤1（原图 → 整数体素 3D 模型）自测脚本。

只用标准库 + Pillow + numpy；不联网、可重复运行。

用法（必须用带 Pillow/numpy 的解释器）::

    PY=/Users/bytedance/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/python/bin/python3
    $PY scripts/test_step1.py            # 全量（默认原图 docs/reference/sample-character.png）
    $PY scripts/test_step1.py --quick    # 跳过 9 组尺寸/深度矩阵中的深度 6（更快）
    $PY scripts/test_step1.py --sample <path> [--keep]

覆盖：
  * CIEDE2000 / sRGB→Lab 颜色科学基准（Sharma 测试向量）；
  * 色号表加载 + 解析优先级（项目 palette.json → MARD291 → fixture）；
  * 合成图全流程（白底/透明 PNG/空白图/缺原图/缺色号表等边界）；
  * 真实原图矩阵：max_grid 12/24/29 × depth 3/4/6：
      体素全整数在界内、无重复、颗数守恒、前视投影一致、
      .vox 独立解析器读回一致（SIZE/体素数/颜色数/坐标/颜色）、
      同输入两次运行 model.json 与 model.vox 字节级一致；
  * 任意面多视图（六视图视觉外壳）：六视图 IoU、子集、单图回退、坏图不崩、mode/views 字段；
  * flat/relief 模式、rebuild、settings 裁剪、目录隔离、错误返回格式；
  * 产物 PNG 尺寸/可打开性；保留 sample front.png 供目视检查。

退出码：0 = 全部通过；1 = 有失败项。
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import shutil
import struct
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "server"
if str(SERVER) not in sys.path:
    sys.path.insert(0, str(SERVER))

from pipeline import imageio, model_build, palette as palette_mod, vox as vox_mod  # noqa: E402

FIXTURE_PALETTE = ROOT / "data" / "fixtures" / "palette_fixture.json"
DEFAULT_SAMPLE = ROOT / "docs" / "reference" / "sample-character.png"
THREE_VIEW_DIR = ROOT / "docs" / "fixtures" / "three-view"
MULTI_VIEW_DIR = ROOT / "docs" / "fixtures" / "multi-view"
LEGACY_SINGLE_DIR = ROOT / "data" / "fixtures" / "step1-legacy-single"
WORK = ROOT / "data" / "fixtures" / "selftest"
CELL_MARGIN = 12  # 与 imageio.render_front_png 的 _MARGIN 一致


# ═══════════════════════════════════════════════════════════ 测试框架 ══
class TestRunner:
    def __init__(self) -> None:
        self.results: list[tuple[str, bool, str, float]] = []
        self.t0 = time.perf_counter()

    def fail(self, name: str, detail: str) -> None:
        self.results.append((name, False, detail, time.perf_counter() - self.t0))
        print(f"[FAIL] {name}\n       {detail}")

    def ok(self, name: str) -> None:
        self.results.append((name, True, "", time.perf_counter() - self.t0))
        print(f"[PASS] {name}")

    def check(self, cond, name: str, detail: str = "") -> bool:
        if cond:
            self.ok(name)
            return True
        self.fail(name, detail or "断言失败")
        return False

    def check_eq(self, actual, expected, name: str) -> bool:
        return self.check(actual == expected, name, f"actual={actual!r} expected={expected!r}")

    def run(self, name: str, fn) -> None:
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            import traceback
            self.fail(name, f"{type(e).__name__}: {e}\n{traceback.format_exc()}")

    @property
    def failed(self) -> int:
        return sum(1 for r in self.results if not r[1])

    def summary(self) -> str:
        total = len(self.results)
        passed = total - self.failed
        dur = time.perf_counter() - self.t0
        return f"{passed}/{total} 通过，{self.failed} 失败，总用时 {dur:.2f}s"


# ═══════════════════════════════════════════════════════════ 工具函数 ══
def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def write_palette(path: Path, colors: list[tuple[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = {
        "name": "TEST 色号表",
        "source": "scripts/test_step1.py",
        "colors": [{"code": c, "hex": h} for c, h in colors],
    }
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")


def make_project(dir_path: Path, source: Path | None = None,
                 palette: list[tuple[str, str]] | None = None,
                 copy_palette_from: Path | None = None) -> Path:
    if dir_path.exists():
        shutil.rmtree(dir_path)
    dir_path.mkdir(parents=True, exist_ok=True)
    if source is not None:
        shutil.copyfile(source, dir_path / "source.png")
    if palette is not None:
        write_palette(dir_path / "palette.json", palette)
    elif copy_palette_from is not None:
        shutil.copyfile(copy_palette_from, dir_path / "palette.json")
    return dir_path


def make_synthetic_character(path: Path, size=(96, 120)) -> Path:
    """画一个确定性的“角色”测试图：白底 + 粉发 + 肤色脸 + 红衣 + 黑腿 + 黄飘带。"""
    w, h = size
    img = Image.new("RGB", (w, h), (255, 255, 255))
    d = ImageDraw.Draw(img)
    cx = w // 2
    d.ellipse([cx - 22, 8, cx + 22, 52], fill=(246, 198, 214))            # 粉发
    d.rectangle([cx - 10, 30, cx + 10, 46], fill=(245, 216, 196))          # 脸
    d.ellipse([cx - 7, 34, cx - 3, 38], fill=(40, 40, 40))                 # 眼
    d.ellipse([cx + 3, 34, cx + 7, 38], fill=(40, 40, 40))
    d.polygon([(cx - 20, 50), (cx + 20, 50), (cx + 14, 84), (cx - 14, 84)],
              fill=(232, 64, 44))                                          # 红衣
    d.rectangle([cx - 12, 84, cx - 2, 112], fill=(26, 26, 26))             # 黑腿
    d.rectangle([cx + 2, 84, cx + 12, 112], fill=(26, 26, 26))
    d.polygon([(cx - 28, 56), (cx - 44, 72), (cx - 38, 80), (cx - 24, 66)],
              fill=(247, 212, 59))                                         # 黄飘带
    d.polygon([(cx + 28, 56), (cx + 44, 72), (cx + 38, 80), (cx + 24, 66)],
              fill=(247, 162, 29))
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path)
    return path


def make_transparent_character(path: Path) -> Path:
    img = Image.new("RGBA", (80, 100), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse([24, 6, 56, 38], fill=(239, 167, 192, 255))
    d.rectangle([30, 38, 50, 70], fill=(232, 64, 44, 255))
    d.rectangle([32, 70, 48, 94], fill=(26, 26, 26, 255))
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path)
    return path


def make_blank_white(path: Path, size=(64, 64)) -> Path:
    Image.new("RGB", size, (255, 255, 255)).save(path)
    return path


def parse_vox_independent(data: bytes) -> dict:
    """独立 .vox 解析器（不复用 pipeline.vox 的读取代码，用于交叉验证）。"""
    if data[:4] != b"VOX ":
        raise ValueError("bad magic")
    version = struct.unpack_from("<i", data, 4)[0]
    pos = 8
    size = None
    voxels: list[tuple[int, int, int, int]] = []
    palette = [(0, 0, 0, 0)] * 256
    chunks: list[str] = []
    while pos + 12 <= len(data):
        cid = data[pos:pos + 4].decode("ascii")
        csize = struct.unpack_from("<i", data, pos + 4)[0]
        content = data[pos + 12:pos + 12 + csize]
        chunks.append(cid)
        if cid == "SIZE":
            size = struct.unpack_from("<iii", content, 0)
        elif cid == "XYZI":
            n = struct.unpack_from("<i", content, 0)[0]
            for i in range(n):
                voxels.append(tuple(content[4 + i * 4:8 + i * 4]))
        elif cid == "RGBA":
            palette = [tuple(content[i * 4:(i + 1) * 4]) for i in range(256)]
        pos += 12 + csize
    return {"version": version, "size": size, "voxels": voxels,
            "palette": palette, "chunks": chunks}


def hex_to_rgb_local(hexv: str) -> tuple[int, int, int]:
    h = hexv.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


# ═════════════════════════════════════════════════ 模型契约校验（核心） ══
def validate_model(model: dict, requested: dict, label: str, runner: TestRunner,
                   step_dir: Path) -> None:
    """按 CONTRACT §3.4 校验一份 model.json + 同目录产物。"""
    W = int(model["size"]["w"])
    H = int(model["size"]["h"])
    D = int(model["size"]["d"])

    runner.check_eq(model.get("version"), 1, f"{label}: version == 1")
    runner.check_eq(model.get("axis"), {"x": "right", "y": "front→back", "z": "up"},
                    f"{label}: axis 约定")
    expected_mode = requested.get("expected_mode", "single")
    expected_views = list(requested.get("views") or (
        ["front"] if expected_mode == "single" else ["front", "right", "top"]))
    d_lo, d_hi = (2, 8) if expected_mode == "single" else (1, 24)
    runner.check(W > 0 and H > 0 and d_lo <= D <= d_hi,
                 f"{label}: size 合理 (w={W},h={H},d={D},mode={expected_mode})",
                 f"size={model['size']}")
    runner.check_eq(model["grid"], {"max_grid": requested["max_grid"],
                                    "mode": requested["mode"],
                                    "depth": requested["depth"]},
                    f"{label}: grid 设置回显")

    # modeling 标签 / source.views 登记（CONTRACT §3.2a/§3.4；v5 允许 inferred_views 镜像推定）
    modeling = model.get("modeling")
    _base = {"mode", "views", "grid"}
    if runner.check(isinstance(modeling, dict) and set(modeling.keys()) in (_base, _base | {"inferred_views"}),
                    f"{label}: modeling = mode/views/grid（+可选 inferred_views）", str(modeling)):
        runner.check_eq(modeling.get("mode"), expected_mode, f"{label}: modeling.mode")
        runner.check_eq(list(modeling.get("views") or []), expected_views,
                        f"{label}: modeling.views")
        runner.check_eq(modeling.get("grid"), model["size"], f"{label}: modeling.grid == size")
        _inferred = list(modeling.get("inferred_views") or [])
        if expected_mode == "three_view" and "right" in expected_views and "left" not in expected_views:
            runner.check_eq(_inferred, ["left_from_right"],
                            f"{label}: modeling.inferred_views = left_from_right（只传右视，无左视槽）")
        else:
            runner.check_eq(_inferred, [], f"{label}: modeling.inferred_views 为空")
    source = model.get("source") or {}
    views_doc = source.get("views") if isinstance(source.get("views"), dict) else {}
    runner.check(expected_views[0] in views_doc, f"{label}: source.views 登记 front")
    source_roles = list(requested.get("source_roles") or expected_views)
    runner.check_eq(sorted(views_doc.keys()), sorted(source_roles),
                    f"{label}: source.views 角色 = {sorted(source_roles)}")
    runner.check_eq(source.get("image"), views_doc.get("front"),
                    f"{label}: source.image == source.views.front")

    voxels = model["voxels"]
    palette = model["palette"]
    runner.check(len(palette) > 0, f"{label}: palette 非空")
    runner.check(all(set(c.keys()) == {"code", "hex"} for c in palette),
                 f"{label}: palette 条目仅 code/hex（契约字段）", str(palette[:1]))
    runner.check(len({c["code"] for c in palette}) == len(palette),
                 f"{label}: palette code 唯一")
    runner.check(all(len(c["hex"]) == 7 and c["hex"].startswith("#") for c in palette),
                 f"{label}: palette hex 合法")
    n_pal = len(palette)

    runner.check(len(voxels) > 0, f"{label}: 体素非空")
    ok_int = ok_bounds = ok_len = ok_pal = True
    ok_dup = True
    seen = set()
    for v in voxels:
        if not (isinstance(v, list) and len(v) == 4 and all(type(t) is int for t in v)):
            ok_int = False
            break
        x, y, z, p = v
        if not (0 <= x < W and 0 <= y < D and 0 <= z < H):
            ok_bounds = False
        if not (0 <= p < n_pal):
            ok_pal = False
        key = (x, y, z)
        if key in seen:
            ok_dup = False
        seen.add(key)
        if len(v) != 4:
            ok_len = False
    runner.check(ok_int and ok_len, f"{label}: 所有体素为 4 个整数 [x,y,z,p]")
    runner.check(ok_bounds, f"{label}: 体素全部在界内 0≤x<W,0≤y<D,0≤z<H")
    runner.check(ok_dup, f"{label}: 体素无重复")
    runner.check(ok_pal, f"{label}: 调色板下标在 palette 范围内")

    stats = model["stats"]
    runner.check_eq(stats["beads_total"], len(voxels), f"{label}: beads_total == 体素数")
    runner.check_eq(sum(c["count"] for c in stats["by_color"]), len(voxels),
                    f"{label}: by_color 合计 == 体素数")
    runner.check_eq(stats["colors_used"], n_pal, f"{label}: colors_used == palette 长度")
    used = {v[3] for v in voxels}
    runner.check_eq(len(used), n_pal, f"{label}: 实际用色数 == palette 长度")
    counts = [c["count"] for c in stats["by_color"]]
    runner.check(counts == sorted(counts, reverse=True), f"{label}: by_color 按 count 降序")
    runner.check_eq([c["code"] for c in stats["by_color"]],
                    [c["code"] for c in palette], f"{label}: by_color 顺序与 palette 对齐")
    runner.check_eq([c["count"] for c in stats["by_color"]],
                    [sum(1 for v in voxels if v[3] == i) for i in range(n_pal)],
                    f"{label}: by_color 逐色颗数 == 体素逐色计数")
    runner.check_eq(stats["grid"], {"w": W, "h": H}, f"{label}: stats.grid")
    runner.check_eq(stats["depth"], D, f"{label}: stats.depth")
    runner.check(isinstance(stats["bead_mm"], (int, float)) and stats["bead_mm"] > 0,
                 f"{label}: bead_mm 为正数")
    runner.check_eq(stats["boards_estimate"],
                    math.ceil(W / requested["board_cols"]) * math.ceil(H / requested["board_rows"]),
                    f"{label}: boards_estimate")

    # 前视格稿矩阵
    front = model["front"]
    runner.check_eq(len(front), H, f"{label}: front 行数 == H")
    runner.check(all(len(row) == W for row in front), f"{label}: front 列数 == W")
    val_ok = all(type(p) is int and (p == -1 or 0 <= p < n_pal) for row in front for p in row)
    runner.check(val_ok, f"{label}: front 元素为 -1 或合法 palette 下标")

    # 前视投影与 voxels 一致：front[row][x] = 该列 y 最小的体素颜色；空列 = -1
    min_y: dict[tuple[int, int], tuple[int, int]] = {}
    for x, y, z, p in voxels:
        key = (x, z)
        if key not in min_y or y < min_y[key][0]:
            min_y[key] = (y, p)
    proj_ok = True
    for row in range(H):
        z = H - 1 - row
        for x in range(W):
            expect = min_y.get((x, z))
            got = front[row][x]
            if expect is None:
                if got != -1:
                    proj_ok = False
            elif got != expect[1]:
                proj_ok = False
    runner.check(proj_ok, f"{label}: front 投影与 voxels 前视一致")
    if expected_mode == "single":
        cols_any = {(v[0], v[2]) for v in voxels}
        cols_y0 = {(v[0], v[2]) for v in voxels if v[1] == 0}
        runner.check_eq(cols_y0, cols_any, f"{label}: 每个占用列都有 y=0 前脸体素（表面完整）")
    else:
        col_colors: dict[tuple[int, int], int] = {}
        uniform = True
        for x, y, z, p in voxels:
            key = (x, z)
            if key in col_colors and col_colors[key] != p:
                uniform = False
            col_colors[key] = p
        runner.check(uniform, f"{label}: 三视图每列颜色一致（正面色投影到整列）")

    # .vox 独立解析器交叉验证
    vox_path = step_dir / "model.vox"
    if runner.check(vox_path.is_file(), f"{label}: model.vox 存在"):
        parsed = parse_vox_independent(vox_path.read_bytes())
        runner.check_eq(parsed["version"], 150, f"{label}: .vox 版本 150")
        runner.check_eq(parsed["size"], (W, D, H), f"{label}: .vox SIZE == (W,D,H)（Z-up）")
        runner.check_eq(len(parsed["voxels"]), len(voxels), f"{label}: .vox 体素数一致")
        mv_back = sorted((x, y, z, ci - 1) for x, y, z, ci in parsed["voxels"])
        runner.check_eq(mv_back, sorted(tuple(v) for v in voxels),
                        f"{label}: .vox 坐标/颜色索引读回一致（世界坐标直存）")
        n_colors = sum(1 for c in parsed["palette"] if c[3] != 0)
        runner.check_eq(n_colors, n_pal, f"{label}: .vox 颜色数 == palette 长度")
        pal_ok = all(parsed["palette"][i][:3] == hex_to_rgb_local(c["hex"]) for i, c in enumerate(palette))
        runner.check(pal_ok, f"{label}: .vox 调色板颜色 == model palette hex")
        used_ci = sorted({ci for *_, ci in parsed["voxels"]})
        runner.check(used_ci == list(range(1, n_pal + 1)),
                     f"{label}: .vox 颜色索引从 1 开始且连续")

    # front.png 尺寸与可读性
    png_path = step_dir / "front.png"
    if runner.check(png_path.is_file(), f"{label}: front.png 存在"):
        with Image.open(png_path) as im:
            cell = max(10, min(28, int(round(640.0 / max(W, H)))))
            expect = (W * cell + CELL_MARGIN * 2, H * cell + CELL_MARGIN * 2)
            runner.check_eq(im.size, expect, f"{label}: front.png 尺寸")
            runner.check(im.mode == "RGB", f"{label}: front.png 为 RGB")

    # 每层 y 至少一个体素（否则步骤2 会出现空件）
    layers = {v[1] for v in voxels}
    runner.check_eq(layers, set(range(D)), f"{label}: 每个深度层都有体素（无空层）")

    # stats.json
    stats_path = step_dir / "stats.json"
    if runner.check(stats_path.is_file(), f"{label}: stats.json 存在"):
        doc = json.loads(stats_path.read_text(encoding="utf-8"))
        runner.check_eq(doc["size"], model["size"], f"{label}: stats.json size")
        runner.check_eq(doc["axis"], model["axis"], f"{label}: stats.json axis")
        for key in ("beads_total", "colors_used", "by_color", "grid", "depth",
                    "boards_estimate", "bead_mm"):
            if not runner.check_eq(doc.get(key), stats.get(key), f"{label}: stats.json.{key}"):
                break

    # step1.log
    log_path = step_dir / "step1.log"
    if runner.check(log_path.is_file(), f"{label}: step1.log 存在"):
        text = log_path.read_text(encoding="utf-8", errors="ignore")
        runner.check("step1 开始" in text and "完成" in text, f"{label}: step1.log 有开始/完成记录")


# ═══════════════════════════════════════════════════════════ 测试用例 ══
def test_color_science(r: TestRunner) -> None:
    def t() -> None:
        vecs = [
            ((50.0, 2.6772, -79.7751), (50.0, 0.0, -82.7485), 2.0425),
            ((50.0, 3.1571, -77.2803), (50.0, 0.0, -82.7485), 2.8615),
            ((50.0, 0.0, 0.0), (50.0, -1.0, 2.0), 2.3669),
            ((50.0, 2.5, 0.0), (73.0, 25.0, -18.0), 27.1492),
            ((60.2574, -34.0099, 36.2677), (60.4626, -34.1751, 39.4387), 1.2644),
        ]
        errs = []
        for l1, l2, expect in vecs:
            got = float(palette_mod.delta_e00(np.array(l1), np.array(l2)))
            errs.append(abs(got - expect))
        r.check(max(errs) < 1e-3, "CIEDE2000 与 Sharma 测试向量一致",
                f"max abs err={max(errs)}")

        lab_white = palette_mod.srgb_to_lab(np.array([255, 255, 255], dtype=float))
        lab_red = palette_mod.srgb_to_lab(np.array([255, 0, 0], dtype=float))
        r.check(abs(lab_white[0] - 100.0) < 1e-3 and abs(lab_white[1]) < 1e-3
                and abs(lab_white[2]) < 1e-3, "sRGB→Lab：白色 = (100,0,0)")
        red_err = max(abs(lab_red[0] - 53.24), abs(lab_red[1] - 80.09), abs(lab_red[2] - 67.20))
        r.check(red_err < 0.05, "sRGB→Lab：红色 ≈ (53.24,80.09,67.20)", f"err={red_err}")

        r.check_eq(palette_mod.hex_to_rgb("#FAF4C8"), (250, 244, 200), "hex→rgb")
        r.check_eq(palette_mod.rgb_to_hex((250, 244, 200)), "#FAF4C8", "rgb→hex")
    r.run("颜色科学", t)


def test_palette_loading(r: TestRunner, tmp: Path) -> None:
    def t() -> None:
        r.check(FIXTURE_PALETTE.is_file(), "fixture 色号表存在",
                str(FIXTURE_PALETTE))
        fix = palette_mod.load_palette_file(FIXTURE_PALETTE)
        r.check(12 <= len(fix["colors"]) <= 20,
                f"fixture 色号数在 12–20（实际 {len(fix['colors'])}）")
        r.check(all(len(c["hex"]) == 7 for c in fix["colors"]), "fixture hex 全部合法")
        r.check_eq(len({c["code"] for c in fix["colors"]}), len(fix["colors"]),
                   "fixture code 唯一")

        # 项目 palette.json 优先
        proj = make_project(tmp / "palette_priority",
                            palette=[("T1", "#FFFFFF"), ("T2", "#000000")])
        pal, warns = palette_mod.resolve_palette(proj)
        r.check_eq([c["code"] for c in pal["colors"]], ["T1", "T2"],
                   "resolve_palette 优先项目 palette.json")
        r.check_eq(warns, [], "项目色号表无 warning")

        # 无项目 palette.json → 默认 MARD291
        proj2 = make_project(tmp / "palette_default")
        pal2, warns2 = palette_mod.resolve_palette(proj2)
        r.check(pal2["name"].startswith("MARD"), "resolve_palette 回退 MARD 291",
                f"got={pal2['name']}")
        r.check_eq(len(pal2["colors"]), 291, "MARD 291 共 291 色")

        # 坏色号表 → 回退 + warning
        proj3 = make_project(tmp / "palette_broken")
        (proj3 / "palette.json").write_text('{"colors": []}', encoding="utf-8")
        pal3, warns3 = palette_mod.resolve_palette(proj3)
        r.check(len(warns3) > 0 and len(pal3["colors"]) > 0,
                "损坏的项目色号表 → warning + 回退默认", str(warns3)[:120])
    r.run("色号表加载与优先级", t)


def test_input_errors(r: TestRunner, tmp: Path) -> None:
    def t() -> None:
        # 缺原图
        proj = make_project(tmp / "no_source")
        res = model_build.run_step1(proj, {})
        r.check(res.get("ok") is False and "缺少原图" in str(res.get("error")),
                "缺原图 → ok:false + 可读错误", str(res))
        r.check((proj / "step1" / "step1.log").is_file(), "失败也写 step1.log")

        # 空白图（全白背景）→ 没有可建模内容
        proj2 = make_project(tmp / "blank", make_blank_white(tmp / "blank.png"))
        res2 = model_build.run_step1(proj2, {})
        r.check(res2.get("ok") is False and "没有可建模内容" in str(res2.get("error")),
                "空白图 → ok:false + 没有可建模内容提示", str(res2))
        log2 = (proj2 / "step1" / "step1.log").read_text(encoding="utf-8")
        r.check("Traceback" in log2, "错误日志含完整 traceback")

        # 不存在的项目目录
        res3 = model_build.run_step1(tmp / "not_exist", {})
        r.check(res3.get("ok") is False, "项目目录不存在 → ok:false")
    r.run("输入边界与错误处理", t)


def test_synthetic(r: TestRunner, tmp: Path) -> None:
    fixture_colors = [("FX01", "#1A1A1A"), ("FX02", "#E8B48C"), ("FX03", "#E8402C"),
                      ("FX04", "#F8CBD8"), ("FX05", "#F7D43B"), ("FX06", "#F2F2F2")]
    white = make_synthetic_character(tmp / "synthetic_white.png")
    transparent = make_transparent_character(tmp / "synthetic_alpha.png")

    def t() -> None:
        # 1) 白底合成图：auto 去背 + 全流程
        proj = make_project(tmp / "syn_white", white, palette=fixture_colors)
        res = model_build.run_step1(proj, {"max_grid": 16, "depth": 3, "max_colors": 6,
                                           "merge_delta": 8.0})
        r.check(res.get("ok") is True, "合成白底图 run_step1 成功", str(res.get("error")))
        step = proj / "step1"
        model = json.loads((step / "model.json").read_text(encoding="utf-8"))
        validate_model(model, {"max_grid": 16, "depth": 3, "mode": "relief",
                               "board_cols": 29, "board_rows": 29,
                               "expected_mode": "single", "views": ["front"]}, "合成", r, step)
        r.check(model["stats"]["colors_used"] <= 6, "合成图 max_colors=6 限色生效",
                f"colors={model['stats']['colors_used']}")

        # 2) none 模式保留白底 → 占用格明显更多
        proj_none = make_project(tmp / "syn_none", white, palette=fixture_colors)
        res_none = model_build.run_step1(proj_none, {"max_grid": 16, "depth": 2,
                                                     "bg_mode": "none"})
        m_none = json.loads((proj_none / "step1" / "model.json").read_text(encoding="utf-8"))
        occ_none = sum(1 for row in m_none["front"] for p in row if p != -1)
        occ_auto = sum(1 for row in model["front"] for p in row if p != -1)
        r.check(res_none.get("ok") and occ_none > occ_auto,
                "bg_mode=none 保留白底（占用格更多）", f"none={occ_none} auto={occ_auto}")

        # 3) 透明 PNG：alpha 模式
        proj_a = make_project(tmp / "syn_alpha", transparent, palette=fixture_colors)
        res_a = model_build.run_step1(proj_a, {"max_grid": 16, "depth": 2, "bg_mode": "alpha"})
        r.check(res_a.get("ok") is True, "透明 PNG bg_mode=alpha 成功", str(res_a.get("error")))
        m_a = json.loads((proj_a / "step1" / "model.json").read_text(encoding="utf-8"))
        cropped = m_a["source"]["cropped"]
        r.check(cropped["w"] <= 80 and cropped["h"] <= 100 and cropped["w"] > 10,
                "透明 PNG 剪裁到内容外接框", str(cropped))

        # 4) 其它图片格式：jpg（有损压缩白底）/ webp
        for ext, fmt in (("jpg", "JPEG"), ("webp", "WEBP")):
            p_img = tmp / f"synthetic_white.{ext}"
            Image.open(white).convert("RGB").save(p_img, format=fmt, quality=92)
            proj_fmt = make_project(tmp / f"syn_{ext}", palette=fixture_colors)
            shutil.copyfile(p_img, proj_fmt / f"source.{ext}")
            res_fmt = model_build.run_step1(proj_fmt, {"max_grid": 14, "depth": 2})
            r.check(res_fmt.get("ok") is True,
                    f"原图格式 {ext} 可读取并建模", str(res_fmt.get("error")))

        # 5) EXIF 方向：orientation=6（需顺时针转 90°）→ 剪裁框宽高互换
        exif_img = Image.new("RGB", (40, 80), (255, 255, 255))
        d2 = ImageDraw.Draw(exif_img)
        d2.rectangle([10, 10, 30, 70], fill=(232, 64, 44))
        exif = Image.Exif()
        exif[274] = 6  # Orientation: rotate 90 CW
        exif_path = tmp / "exif6.jpg"
        exif_img.save(exif_path, format="JPEG", exif=exif)
        loaded = imageio.load_image(exif_path)
        r.check_eq(loaded["work_size"], (80, 40), "EXIF orientation=6 自动转正（宽高互换）")

        # 6) RGB 图用 alpha 模式 → 回退 auto 且给出 warning
        proj_f = make_project(tmp / "syn_force_alpha", white, palette=fixture_colors)
        res_f = model_build.run_step1(proj_f, {"max_grid": 12, "bg_mode": "alpha"})
        r.check(res_f.get("ok") is True and
                any("alpha" in w for w in res_f.get("warnings") or []),
                "RGB 图 bg_mode=alpha → 回退 auto 并 warning", str(res_f.get("warnings")))
    r.run("合成图全流程/背景模式", t)


def test_build_model_pure(r: TestRunner, tmp: Path) -> None:
    def t() -> None:
        pal = palette_mod.load_palette_file(palette_mod.DEFAULT_PALETTE_PATH)
        src = tmp / "pure_src.png"
        make_synthetic_character(src)
        built = model_build.build_model(src, pal, {"max_grid": 20, "depth": 3})
        r.check(isinstance(built, dict) and "model" in built and "warnings" in built,
                "build_model 返回 {model, warnings}")
        r.check(isinstance(built["warnings"], list), "build_model warnings 为 list")
        m = built["model"]
        r.check_eq(m["size"]["d"], 3, "build_model depth 生效")
        r.check_eq(max(m["size"]["w"], m["size"]["h"]), 20, "build_model 最长边 == max_grid")
        m2 = model_build.build_model(src, pal, {"max_grid": 20, "depth": 3})["model"]
        r.check_eq(json.dumps(m, ensure_ascii=False, separators=(",", ":")),
                   json.dumps(m2, ensure_ascii=False, separators=(",", ":")),
                   "build_model 纯函数确定性")
    r.run("build_model 纯函数", t)


def test_settings_clamp(r: TestRunner, tmp: Path) -> None:
    def t() -> None:
        cfg = model_build.normalize_settings({"max_grid": 100, "depth": 20, "relief": 2.0,
                                              "max_colors": 100, "merge_delta": 99,
                                              "bg_tolerance": 999, "bg_mode": "weird",
                                              "mode": "weird"})
        r.check_eq(cfg["max_grid"], 48, "settings: max_grid 裁到 48")
        r.check_eq(cfg["depth"], 8, "settings: depth 裁到 8")
        r.check_eq(cfg["relief"], 1.0, "settings: relief 裁到 1")
        r.check_eq(cfg["max_colors"], 48, "settings: max_colors 裁到 48")
        r.check_eq(cfg["merge_delta"], 30.0, "settings: merge_delta 裁到 30")
        r.check_eq(cfg["bg_tolerance"], 100, "settings: bg_tolerance 裁到 100")
        r.check_eq(cfg["bg_mode"], "auto", "settings: 非法 bg_mode → auto")
        r.check_eq(cfg["mode"], "relief", "settings: 非法 mode → relief")
        cfg2 = model_build.normalize_settings({"max_grid": 1, "depth": 0})
        r.check_eq((cfg2["max_grid"], cfg2["depth"]), (12, 2), "settings: 下限裁剪")
        r.check_eq(model_build.normalize_settings(None), model_build.DEFAULT_SETTINGS,
                   "settings: None → 默认值")
    r.run("settings 规范化", t)


def test_modes(r: TestRunner, tmp: Path) -> None:
    src = tmp / "sample-snapshot.png"

    def t() -> None:
        pal = palette_mod.load_palette_file(palette_mod.DEFAULT_PALETTE_PATH)
        base = {"max_grid": 20, "depth": 4, "max_colors": 24, "merge_delta": 12.0}
        flat = model_build.build_model(src, pal, {**base, "mode": "flat"})["model"]
        relief0 = model_build.build_model(src, pal, {**base, "mode": "relief",
                                                     "relief": 0.0})["model"]
        depth = 4
        r.check_eq({v[1] for v in flat["voxels"]}, set(range(depth)),
                   "flat 模式所有列等厚 D")
        flat_cols = {(v[0], v[2]) for v in flat["voxels"]}
        r.check_eq(len(flat["voxels"]), len(flat_cols) * depth, "flat 体素数 = 占用列×D")
        r.check_eq(sorted(map(tuple, flat["voxels"])), sorted(map(tuple, relief0["voxels"])),
                   "relief=0 等价 flat")

        relief = model_build.build_model(src, pal, {**base, "mode": "relief",
                                                    "relief": 1.0})["model"]
        col_depth: dict[tuple[int, int], int] = {}
        for x, y, z, p in relief["voxels"]:
            col_depth[(x, z)] = max(col_depth.get((x, z), 0), y + 1)
        all_depths = sorted(set(col_depth.values()))
        r.check(min(all_depths) >= 1, "relief 深度至少 1 层")
        r.check(1 in all_depths and depth in all_depths,
                "relief=1 边缘 1 层 + 内部满深 depth", f"depths={all_depths}")
    r.run("flat/relief 模式", t)


def test_real_sample_matrix(r: TestRunner, tmp: Path, sample_snapshot: Path,
                            quick: bool) -> None:
    depths = (3, 4) if quick else (3, 4, 6)

    def run_one(grid: int, depth: int) -> None:
        label = f"样例 {grid}×d{depth}"
        proj = make_project(tmp / f"real_{grid}_d{depth}", sample_snapshot)
        settings = {"max_grid": grid, "depth": depth, "relief": 0.6, "mode": "relief",
                    "max_colors": 24, "merge_delta": 12.0}
        t0 = time.perf_counter()
        res = model_build.run_step1(proj, settings)
        dur = time.perf_counter() - t0
        step = proj / "step1"
        if not r.check(res.get("ok") is True, f"{label}: run_step1 成功", str(res.get("error"))):
            return
        model = json.loads((step / "model.json").read_text(encoding="utf-8"))
        r.check_eq(res["stats"], model["stats"], f"{label}: 返回值 stats == model.stats")
        r.check_eq(res["artifacts"], {"model": "step1/model.json", "front": "step1/front.png",
                                      "vox": "step1/model.vox", "stats": "step1/stats.json"},
                   f"{label}: artifacts 路径")
        req = {"max_grid": grid, "depth": depth, "mode": "relief",
               "board_cols": 29, "board_rows": 29,
               "expected_mode": "single", "views": ["front"]}
        validate_model(model, req, label, r, step)
        if max(model["size"]["w"], model["size"]["h"]) != grid:
            r.fail(f"{label}: 最长边 == max_grid", f"size={model['size']}")
        else:
            r.ok(f"{label}: 最长边 == max_grid")

        # 确定性：同输入再跑一次，model.json / model.vox / front.png 字节级一致
        proj_b = make_project(tmp / f"real_{grid}_d{depth}_b", sample_snapshot)
        res_b = model_build.run_step1(proj_b, settings)
        step_b = proj_b / "step1"
        if r.check(res_b.get("ok") is True, f"{label}: 第二次运行成功"):
            for name in ("model.json", "model.vox", "front.png"):
                a = (step / name).read_bytes()
                b = (step_b / name).read_bytes()
                r.check_eq(a, b, f"{label}: 同输入两次 {name} 字节级一致")
        print(f"       {label}: {dur * 1000:.0f}ms, size={model['size']}, "
              f"beads={model['stats']['beads_total']}, colors={model['stats']['colors_used']}")

    r.run("样例图 12/24/29 × depth 3/4[/6]", lambda: [run_one(g, d) for g in (12, 24, 29)
                                                      for d in depths])


def test_flat_artifact_compare(r: TestRunner, tmp: Path, sample_snapshot: Path) -> None:
    def t() -> None:
        settings = {"max_grid": 12, "depth": 4, "mode": "flat", "max_colors": 12}
        proj = make_project(tmp / "flat_artifact", sample_snapshot)
        res = model_build.run_step1(proj, settings)
        if not r.check(res.get("ok") is True, "flat 模式产物成功", str(res.get("error"))):
            return
        model = json.loads((proj / "step1" / "model.json").read_text(encoding="utf-8"))
        validate_model(model, {"max_grid": 12, "depth": 4, "mode": "flat",
                               "board_cols": 29, "board_rows": 29,
                               "expected_mode": "single", "views": ["front"]}, "flat", r,
                       proj / "step1")
        depths = {v[1] for v in model["voxels"]}
        r.check_eq(depths, {0, 1, 2, 3}, "flat 模式 4 层全部有体素")
    r.run("flat 模式产物契约", t)


def test_bg_tolerance(r: TestRunner, tmp: Path) -> None:
    sample = tmp / "sample-snapshot.png"

    def t() -> None:
        pal = palette_mod.load_palette_file(palette_mod.DEFAULT_PALETTE_PATH)
        counts = {}
        for tol in (0, 28, 80):
            model = model_build.build_model(
                sample, pal, {"max_grid": 16, "depth": 2, "bg_tolerance": tol,
                              "max_colors": 12})["model"]
            counts[tol] = sum(1 for row in model["front"] for p in row if p != -1)
        r.check(counts[28] >= 1 and counts[80] <= counts[28] + 2,
                "bg_tolerance 生效且稳定", f"占用格 tol0/28/80 = {counts}")
    r.run("bg_tolerance 变化", t)


def test_vox_external(r: TestRunner, tmp: Path) -> None:
    """可选：用连接器工具（vengi/voxconvert）独立读回 .vox 做外部校验。

    连接器缺失/未安装时打印 SKIP（不算失败）；存在但不一致则算失败。
    """
    proj = tmp / "real_24_d4"
    vox_path = proj / "step1" / "model.vox"
    model_path = proj / "step1" / "model.json"
    if not (vox_path.is_file() and model_path.is_file()):
        print("[SKIP] 外部 vengi 校验：缺少样例产物")
        return
    try:
        tools_dir = str(ROOT / "tools")
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        from connectors import vengi  # type: ignore
        probe = vengi.probe()
    except Exception as e:  # noqa: BLE001
        print(f"[SKIP] 外部 vengi 校验：连接器不可用（{type(e).__name__}: {e}）")
        return
    if not (isinstance(probe, dict) and probe.get("found")):
        print("[SKIP] 外部 vengi 校验：未安装 vengi-voxconvert")
        return
    model = json.loads(model_path.read_text(encoding="utf-8"))

    def t() -> None:
        val = vengi.validate_vox(vox_path)
        size = [model["size"]["w"], model["size"]["h"], model["size"]["d"]]
        r.check(val.get("ok") is True, "外部 vengi 读回校验 ok", json.dumps(val, ensure_ascii=False)[:300])
        r.check_eq(val.get("size"), size, "外部 vengi 读回 size == model [w,h,d]")
        r.check_eq(val.get("voxels"), model["stats"]["beads_total"],
                   "外部 vengi 读回体素数 == beads_total")
        r.check_eq(val.get("palette_colors"), model["stats"]["colors_used"],
                   "外部 vengi 读回颜色数 == colors_used")
        r.check_eq(val.get("version"), 150, "外部 vengi 读回版本 150")
    r.run("外部 vengi 读回校验（.vox 互操作）", t)


def test_output_isolation(r: TestRunner, tmp: Path, sample_snapshot: Path) -> None:
    def t() -> None:
        proj = make_project(tmp / "isolation", sample_snapshot)
        before = {p.relative_to(proj) for p in proj.rglob("*")}
        res = model_build.run_step1(proj, {"max_grid": 12, "depth": 2})
        after = {p.relative_to(proj) for p in proj.rglob("*")}
        r.check(res.get("ok") is True, "隔离测试运行成功", str(res.get("error")))
        new_names = {str(p) for p in after - before}
        r.check(all(str(p).startswith("step1") for p in new_names),
                "只写 <project>/step1/（无越界写入）", str(sorted(new_names))[:300])
        r.check("step1/model.json" in {str(p) for p in after} or
                (proj / "step1" / "model.json").is_file(), "model.json 落在项目 step1/ 下")
    r.run("输出目录隔离", t)


def test_rebuild(r: TestRunner, tmp: Path, sample_snapshot: Path) -> None:
    def t() -> None:
        proj = make_project(tmp / "rebuild", sample_snapshot)
        res1 = model_build.run_step1(proj, {"max_grid": 12, "depth": 2})
        first = (proj / "step1" / "model.json").read_bytes()
        res2 = model_build.run_step1(proj, {"max_grid": 24, "depth": 3})
        second = (proj / "step1" / "model.json").read_bytes()
        r.check(res1.get("ok") and res2.get("ok"), "重复运行/改参重跑均成功")
        r.check(first != second, "改参数后 model.json 更新")
        m = json.loads(second)
        r.check_eq(m["grid"]["max_grid"], 24, "重跑使用新 max_grid")
    r.run("重复运行/改参重跑", t)



# ═══════════════════════════════════════════════ 三视图交集建模测试 ══
def make_threeview_project(base: Path, roles=("front", "right", "top"),
                           palette: Path | None = None) -> Path:
    """用 docs/fixtures/three-view 构造项目：source_<role>.png + meta.sources + palette.json。"""
    if base.exists():
        shutil.rmtree(base)
    base.mkdir(parents=True)
    for role in roles:
        shutil.copyfile(THREE_VIEW_DIR / f"{role}.png", base / f"source_{role}.png")
    shutil.copyfile(palette or palette_mod.DEFAULT_PALETTE_PATH, base / "palette.json")
    meta = {
        "id": "p-test-" + base.name,
        "name": "三视图测试 " + base.name,
        "sources": {r: {"file": f"source_{r}.png"} for r in roles},
    }
    (base / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    return base


def load_threeview_truth() -> dict:
    return json.loads((THREE_VIEW_DIR / "truth.json").read_text(encoding="utf-8"))


def truth_voxel_set(truth: dict) -> set:
    return {(x, y, z) for x, y, z, _ in truth["voxels"]}


def scale_truth_set(truth: dict, W: int, H: int, D: int) -> set:
    """真值最近中心缩放到目标格网（用于不同 max_grid 的 IoU 断言）。"""
    W0, H0, D0 = truth["size"]["w"], truth["size"]["h"], truth["size"]["d"]
    sx, sy, sz = W / W0, D / D0, H / H0
    out = set()
    for x, y, z in truth_voxel_set(truth):
        nx = int(round((x + 0.5) * sx - 0.5))
        ny = int(round((y + 0.5) * sy - 0.5))
        nz = int(round((z + 0.5) * sz - 0.5))
        out.add((min(W - 1, max(0, nx)), min(D - 1, max(0, ny)), min(H - 1, max(0, nz))))
    return out


def model_voxel_set(model: dict) -> set:
    return {(x, y, z) for x, y, z, _ in model["voxels"]}


def iou(a: set, b: set) -> float:
    return len(a & b) / float(len(a | b)) if (a or b) else 1.0


def truth_front_colors(truth: dict) -> dict:
    """{(x,z): hex} —— 真值正面可见色（y 最小）。"""
    out: dict[tuple[int, int], tuple[int, str]] = {}
    for x, y, z, p in truth["voxels"]:
        hx = truth["palette"][p]["hex"].upper()
        key = (x, z)
        if key not in out or y < out[key][0]:
            out[key] = (y, hx)
    return {k: v[1] for k, v in out.items()}


def check_front_colors(r: TestRunner, label: str, model: dict, truth: dict) -> None:
    H = model["size"]["h"]
    colors = truth_front_colors(truth)
    ok, bad = True, []
    for (x, z), hx in colors.items():
        p = model["front"][H - 1 - z][x]
        got = model["palette"][p]["hex"].upper() if p >= 0 else None
        if got != hx:
            ok = False
            bad.append(((x, z), hx, got))
    r.check(ok, f"{label}: front 投影颜色与真值一致（{len(colors)} 格）", str(bad[:3]))


def test_three_view_fixture(r: TestRunner, tmp: Path) -> None:
    truth = load_threeview_truth()
    tv = truth_voxel_set(truth)

    def t() -> None:
        proj = make_threeview_project(tmp / "tv30")
        res = model_build.run_step1(proj, {"max_grid": 30, "views_mode": "auto",
                                           "max_colors": 24, "merge_delta": 12.0})
        step = proj / "step1"
        if not r.check(res.get("ok") is True, "三视图@30: run_step1 成功", str(res.get("error"))):
            return
        model = json.loads((step / "model.json").read_text(encoding="utf-8"))
        r.check_eq(model["modeling"]["mode"], "three_view", "三视图@30: modeling.mode=three_view")
        r.check_eq(model["size"], {"w": 24, "h": 30, "d": 10}, "三视图@30: size 24×30×10（不重采样）")
        r.check_eq(model["modeling"]["views"], ["front", "right", "top"], "三视图@30: views 三张")
        r.check_eq(model["source"]["views"], {"front": "source_front.png",
                                              "right": "source_right.png",
                                              "top": "source_top.png"},
                   "三视图@30: source.views 登记")
        rec = model_voxel_set(model)
        score = iou(rec, tv)
        r.check(score >= 0.95, "三视图@30: IoU(truth, recovered) >= 0.95",
                f"IoU={score:.4f} rec={len(rec)} truth={len(tv)} extra={len(rec - tv)} missing={len(tv - rec)}")
        r.check_eq(score, 1.0, "三视图@30: IoU == 1.0（fixture 应精确恢复，extra/missing 均为 0）")
        check_front_colors(r, "三视图@30", model, truth)
        validate_model(model, {"max_grid": 30, "depth": 4, "mode": "relief",
                               "board_cols": 29, "board_rows": 29,
                               "expected_mode": "three_view",
                               "views": ["front", "right", "top"]},
                       "三视图@30", r, step)
        log = (step / "step1.log").read_text(encoding="utf-8")
        r.check("三视图交集建模" in log and "D=10" in log, "三视图@30: step1.log 记录交集参数")

        # 确定性：同输入两次 model.json / model.vox 字节级一致
        proj_b = make_threeview_project(tmp / "tv30_b")
        res_b = model_build.run_step1(proj_b, {"max_grid": 30, "views_mode": "auto"})
        if r.check(res_b.get("ok") is True, "三视图@30: 第二次运行成功"):
            for name in ("model.json", "model.vox", "front.png"):
                r.check_eq((step / name).read_bytes(), (proj_b / "step1" / name).read_bytes(),
                           f"三视图@30: 同输入两次 {name} 字节级一致")
    r.run("三视图 fixture 精确重建（max_grid=30）", t)


def test_three_view_scaled(r: TestRunner, tmp: Path) -> None:
    truth = load_threeview_truth()

    def t() -> None:
        proj = make_threeview_project(tmp / "tv29")
        res = model_build.run_step1(proj, {"max_grid": 29, "views_mode": "auto"})
        step = proj / "step1"
        if not r.check(res.get("ok") is True, "三视图@29: run_step1 成功", str(res.get("error"))):
            return
        model = json.loads((step / "model.json").read_text(encoding="utf-8"))
        W, H, D = model["size"]["w"], model["size"]["h"], model["size"]["d"]
        r.check_eq(model["modeling"]["mode"], "three_view", "三视图@29: mode=three_view")
        r.check((W, H, D) == (23, 29, 10), "三视图@29: 缩放后尺寸 23×29×10",
                f"size={model['size']}")
        rec = model_voxel_set(model)
        scaled = scale_truth_set(truth, W, H, D)
        score = iou(rec, scaled)
        r.check(score >= 0.95, "三视图@29: IoU(vs 缩放后 truth) >= 0.95",
                f"IoU={score:.4f} rec={len(rec)} scaled_truth={len(scaled)}")
        # 与缩放后的正面投影一致：使用 model.front 的占用列 == 三视图交集列
        cols = {(v[0], v[2]) for v in model["voxels"]}
        front_cols = {(x, H - 1 - row) for row in range(H) for x in range(W)
                      if model["front"][row][x] >= 0}
        r.check_eq(cols, front_cols, "三视图@29: front 占用列 == 体素占用列")
        validate_model(model, {"max_grid": 29, "depth": 4, "mode": "relief",
                               "board_cols": 29, "board_rows": 29,
                               "expected_mode": "three_view",
                               "views": ["front", "right", "top"]},
                       "三视图@29", r, step)
    r.run("三视图缩放路径（max_grid=29, IoU≥0.95）", t)


def test_three_view_partial(r: TestRunner, tmp: Path) -> None:
    truth = load_threeview_truth()

    def t() -> None:
        for roles, label in ((("front", "right"), "front+right"), (("front", "top"), "front+top")):
            proj = make_threeview_project(tmp / f"tv_{roles[1]}", roles=roles)
            res = model_build.run_step1(proj, {"max_grid": 30, "views_mode": "auto"})
            step = proj / "step1"
            if not r.check(res.get("ok") is True, f"三视图 {label}: run_step1 成功",
                           str(res.get("error"))):
                continue
            model = json.loads((step / "model.json").read_text(encoding="utf-8"))
            r.check_eq(model["modeling"]["mode"], "three_view",
                       f"三视图 {label}: mode=three_view")
            r.check_eq(model["modeling"]["views"], list(roles),
                       f"三视图 {label}: modeling.views")
            r.check_eq((model["size"]["w"], model["size"]["h"], model["size"]["d"]),
                       (24, 30, 10), f"三视图 {label}: 尺寸 24×30×10")
            rec = model_voxel_set(model)
            r.check(len(rec) > 0, f"三视图 {label}: 有体素（{len(rec)}）")
            # 两视图重建的正面投影仍应包含真值正面可见格
            fcols = {(x, z) for x, y, z, p in model["voxels"]}
            truth_f = {(x, z) for (x, z) in truth_front_colors(truth)}
            r.check(truth_f <= fcols, f"三视图 {label}: 正面投影覆盖真值所有可见列")
            validate_model(model, {"max_grid": 30, "depth": 4, "mode": "relief",
                                   "board_cols": 29, "board_rows": 29,
                                   "expected_mode": "three_view", "views": list(roles)},
                           f"三视图 {label}", r, step)
            r.check(not any("回退" in w for w in res.get("warnings") or []),
                    f"三视图 {label}: 未触发回退", str(res.get("warnings")))
    r.run("三视图 2 视图（front+right / front+top）", t)


def test_three_view_flip(r: TestRunner, tmp: Path) -> None:
    truth = load_threeview_truth()
    tv = truth_voxel_set(truth)

    def t() -> None:
        proj = make_threeview_project(tmp / "tv_flip")
        Image.open(THREE_VIEW_DIR / "right.png").transpose(Image.FLIP_LEFT_RIGHT).save(
            proj / "source_right.png")
        Image.open(THREE_VIEW_DIR / "top.png").transpose(Image.FLIP_TOP_BOTTOM).save(
            proj / "source_top.png")
        res = model_build.run_step1(proj, {"max_grid": 30, "right_flip": True,
                                           "top_flip": True})
        if not r.check(res.get("ok") is True, "三视图 flip: run_step1 成功", str(res.get("error"))):
            return
        model = json.loads((proj / "step1" / "model.json").read_text(encoding="utf-8"))
        rec = model_voxel_set(model)
        r.check_eq(rec, tv, "三视图 flip: 翻转图 + right_flip/top_flip 后精确恢复真值")
    r.run("三视图方向翻转（right_flip/top_flip）", t)


def test_three_view_fallback(r: TestRunner, tmp: Path) -> None:
    def t() -> None:
        # A) 右视图全白（无法去背景）→ 侧/俯均不可用 → 回退单图
        proj = make_threeview_project(tmp / "tv_white_side", roles=("front", "right"))
        Image.new("RGB", (120, 360), (255, 255, 255)).save(proj / "source_right.png")
        res = model_build.run_step1(proj, {"max_grid": 30})
        model = json.loads((proj / "step1" / "model.json").read_text(encoding="utf-8"))
        r.check(res.get("ok") is True, "回退 A: run_step1 仍成功")
        r.check_eq(model["modeling"]["mode"], "single", "回退 A: 右视图不可用 → 回退单图")
        r.check(any("回退" in w for w in res.get("warnings") or []),
                "回退 A: warnings 说明回退原因", str(res.get("warnings"))[:200])

        # B) 右视图有效但与正面交集为空 → 回退单图
        proj = make_threeview_project(tmp / "tv_empty_inter", roles=("front", "right"))
        im = Image.new("RGB", (120, 360), (255, 255, 255))
        from PIL import ImageDraw as _ImageDraw
        d = _ImageDraw.Draw(im)
        d.rectangle([0, 336, 119, 359], fill=(232, 64, 44))  # 只在 z=0..1 有内容
        im.save(proj / "source_right.png")
        res = model_build.run_step1(proj, {"max_grid": 30})
        model = json.loads((proj / "step1" / "model.json").read_text(encoding="utf-8"))
        r.check_eq(model["modeling"]["mode"], "single", "回退 B: 交集为空 → 回退单图")
        r.check(any("交集为空" in w for w in res.get("warnings") or []),
                "回退 B: warnings 说明交集为空", str(res.get("warnings"))[:200])

        # C) views_mode=three_view 但只上传 front → 单图 + warning
        proj = make_threeview_project(tmp / "tv_only_front", roles=("front",))
        res = model_build.run_step1(proj, {"max_grid": 30, "views_mode": "three_view"})
        model = json.loads((proj / "step1" / "model.json").read_text(encoding="utf-8"))
        r.check_eq(model["modeling"]["mode"], "single", "回退 C: 缺侧视图 → 单图模式")
        r.check(any("three_view" in w and "单图" in w for w in res.get("warnings") or []),
                "回退 C: warnings 说明缺少侧/俯视图", str(res.get("warnings"))[:200])
    r.run("三视图退化回退（空交集/侧视图不可用/缺视图）", t)


def test_three_view_single_mode(r: TestRunner, tmp: Path) -> None:
    def t() -> None:
        all_roles = make_threeview_project(tmp / "tv_forced_single", roles=("front", "right", "top"))
        front_only = make_threeview_project(tmp / "tv_front_only", roles=("front",))
        res_a = model_build.run_step1(all_roles, {"max_grid": 30, "views_mode": "single"})
        res_b = model_build.run_step1(front_only, {"max_grid": 30, "views_mode": "single"})
        r.check(res_a.get("ok") and res_b.get("ok"), "views_mode=single: 两次运行成功")
        ma = json.loads((all_roles / "step1" / "model.json").read_text(encoding="utf-8"))
        mb = json.loads((front_only / "step1" / "model.json").read_text(encoding="utf-8"))
        r.check_eq(ma["modeling"], {"mode": "single", "views": ["front"],
                                    "grid": ma["modeling"]["grid"]},
                   "views_mode=single: modeling 标签")
        r.check_eq(ma["source"]["views"], {"front": "source_front.png",
                                           "right": "source_right.png",
                                           "top": "source_top.png"},
                   "views_mode=single: source.views 仍登记全部来源")
        r.check_eq(ma["modeling"]["grid"]["d"], 4, "views_mode=single: 用 settings.depth=4（非三视图 D）")
        for key in ("size", "voxels", "front", "stats"):
            r.check_eq(ma[key], mb[key], f"views_mode=single: {key} == 只传 front 的单图结果")
        r.check(any("忽略" in w for w in res_a.get("warnings") or []),
                "views_mode=single: warnings 说明忽略侧/俯视图", str(res_a.get("warnings"))[:200])
    r.run("views_mode=single 强制单图", t)


def test_single_regression(r: TestRunner, tmp: Path, sample_snapshot: Path) -> None:
    """单图模式与 task-3 旧输出回归：剥掉新增 modeling/source.views 后 model 完全相等。"""
    def strip_new(model: dict) -> dict:
        m = copy.deepcopy(model)
        m.pop("modeling", None)
        if isinstance(m.get("source"), dict):
            m["source"].pop("views", None)
        return m

    def t() -> None:
        proj = make_project(tmp / "legacy_single", sample_snapshot)
        shutil.copyfile(palette_mod.DEFAULT_PALETTE_PATH, proj / "palette.json")
        r.check(LEGACY_SINGLE_DIR.is_dir(), "单图回归基线目录存在",
                str(LEGACY_SINGLE_DIR))
        for g, d in ((12, 3), (24, 4), (29, 4), (29, 6)):
            baseline_path = LEGACY_SINGLE_DIR / f"model_g{g}_d{d}.json"
            res = model_build.run_step1(proj, {"max_grid": g, "depth": d, "relief": 0.6,
                                               "mode": "relief", "max_colors": 24,
                                               "merge_delta": 12.0})
            if not r.check(res.get("ok") is True, f"单图回归 {g}/{d}: 运行成功",
                           str(res.get("error"))):
                continue
            new = json.loads((proj / "step1" / "model.json").read_text(encoding="utf-8"))
            old = json.loads(baseline_path.read_text(encoding="utf-8"))
            r.check_eq(strip_new(new), old, f"单图回归 {g}/{d}: 体素/统计/格稿与改动前完全一致")
            r.check_eq(new["modeling"], {"mode": "single", "views": ["front"],
                                         "grid": new["modeling"]["grid"]},
                       f"单图回归 {g}/{d}: 新增 modeling 标签正确")
            r.check_eq(new["source"]["views"], {"front": "source.png"},
                       f"单图回归 {g}/{d}: source.views 登记 front")
    r.run("单图模式回归（与 task-3 输出逐字段一致）", t)


# ══════════════════════════════════════════ 任意面多视图（视觉外壳）测试 ══
def make_multi_project(base: Path, roles=("front", "back", "left", "right", "top", "bottom"),
                       palette: Path | None = None) -> Path:
    """用 docs/fixtures/multi-view 构造项目：source_<role>.png + meta.sources(六槽) + palette.json。"""
    if base.exists():
        shutil.rmtree(base)
    base.mkdir(parents=True)
    for role in roles:
        shutil.copyfile(MULTI_VIEW_DIR / f"{role}.png", base / f"source_{role}.png")
    shutil.copyfile(palette or palette_mod.DEFAULT_PALETTE_PATH, base / "palette.json")
    meta = {"id": "p-test-" + base.name, "name": "多视图测试 " + base.name,
            "sources": {r: {"file": f"source_{r}.png", "role": r} for r in roles}}
    (base / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    return base


def load_multi_truth() -> dict:
    return json.loads((MULTI_VIEW_DIR / "truth.json").read_text(encoding="utf-8"))


def multi_views(roles) -> dict:
    return {r: MULTI_VIEW_DIR / f"{r}.png" for r in roles}


def test_multi_view(r: TestRunner, tmp: Path) -> None:
    truth = load_multi_truth()
    truth_set = truth_voxel_set(truth)
    tW, tH, tD = truth["size"]["w"], truth["size"]["h"], truth["size"]["d"]
    palette = json.loads(Path(palette_mod.DEFAULT_PALETTE_PATH).read_text(encoding="utf-8"))
    all_roles = ("front", "back", "left", "right", "top", "bottom")

    def t_six() -> None:
        built = model_build.build_model_multi_view(
            multi_views(all_roles), palette, {"views_mode": "multi_view", "max_grid": 28})
        m = built["model"]
        r.check_eq(m["modeling"]["mode"], "multi_view", "多视图: modeling.mode = multi_view")
        r.check_eq(m["modeling"]["views"], list(all_roles), "多视图: modeling.views 六角色")
        r.check_eq(m["size"], {"w": tW, "h": tH, "d": tD},
                   f"多视图: size = 真值 {tW}×{tH}×{tD}")
        got = model_voxel_set(m)
        score = iou(got, truth_set)
        r.check(score >= 0.9, f"多视图: 六视图 IoU(truth) ≥ 0.9", f"IoU={score:.4f}")
        checks = m["stats"].get("view_checks") or []
        r.check_eq([c["role"] for c in checks], list(all_roles), "多视图: stats.view_checks 六角色")
        r.check(all(c["diff_ratio"] == 0 for c in checks), "多视图: 六视图投影与输入完全一致",
                str([(c["role"], c["diff_ratio"]) for c in checks]))
        front = next(c for c in checks if c["role"] == "front")
        r.check_eq(front["diff_ratio"], 0, "多视图: 正视投影严格一致（diff=0）")
        r.check(all(c["color_match_ratio"] >= 0.95 for c in checks),
                "多视图: 各视图颜色抽检一致率 ≥95%",
                str([(c["role"], c["color_match_ratio"]) for c in checks]))
        # 正视投影集合与真值一致
        proj = {(x, z) for x, y, z in got}
        truth_proj = {(x, z) for x, y, z in truth_set}
        r.check_eq(proj, truth_proj, "多视图: 正视投影集合 = 真值")
        # source.views 记录全部来源
        r.check_eq(sorted((m["source"].get("views") or {}).keys()), sorted(all_roles),
                   "多视图: source.views 六角色全记录")
        # 确定性
        b2 = model_build.build_model_multi_view(
            multi_views(all_roles), palette, {"views_mode": "multi_view", "max_grid": 28})
        r.check_eq(json.dumps(built["model"], sort_keys=True, ensure_ascii=False),
                   json.dumps(b2["model"], sort_keys=True, ensure_ascii=False),
                   "多视图: 确定性（两次输出一致）")

    r.run("任意面多视图: 六视图重建", t_six)

    def t_run_step1() -> None:
        proj = make_multi_project(tmp / "mv_six")
        out = model_build.run_step1(proj, {"views_mode": "multi_view", "max_grid": 28})
        r.check(out.get("ok") is True, "多视图 run_step1: ok=true", str(out.get("error")))
        m = json.loads((proj / "step1" / "model.json").read_text(encoding="utf-8"))
        r.check_eq(m["modeling"]["mode"], "multi_view", "多视图 run_step1: modeling.mode")
        r.check_eq(m["size"], {"w": tW, "h": tH, "d": tD}, "多视图 run_step1: size=真值")
        r.check(iou(model_voxel_set(m), truth_set) >= 0.9, "多视图 run_step1: IoU ≥0.9")
        r.check(bool(m["stats"].get("view_checks")), "多视图 run_step1: stats.view_checks 已落盘")
        vox = parse_vox_independent((proj / "step1" / "model.vox").read_bytes())
        r.check_eq(tuple(vox["size"]), (tW, tD, tH), "多视图 run_step1: .vox SIZE=(W,D,H)")
        r.check((proj / "step1" / "front.png").is_file(), "多视图 run_step1: front.png 已生成")
        # auto 模式：出现 back/left/bottom 或 ≥4 视图 → 自动走 multi_view
        out_auto = model_build.run_step1(proj, {"views_mode": "auto", "max_grid": 28})
        m_auto = json.loads((proj / "step1" / "model.json").read_text(encoding="utf-8"))
        r.check(out_auto.get("ok") and m_auto["modeling"]["mode"] == "multi_view",
                "多视图: views_mode=auto 且 ≥4 视图 → 自动 multi_view")
        # 显式 three_view：仍走旧三视图路径（忽略 back/left/bottom）
        out3 = model_build.run_step1(proj, {"views_mode": "three_view", "max_grid": 28})
        m3 = json.loads((proj / "step1" / "model.json").read_text(encoding="utf-8"))
        r.check(out3.get("ok") is True, "多视图: views_mode=three_view 仍可运行")
        r.check_eq(m3["modeling"]["mode"], "three_view",
                   "多视图: views_mode=three_view 走旧三视图路径（不切 multi）")
        r.check(list(m3["modeling"]["views"]) == ["front", "right", "top"],
                "多视图: three_view 模式只用 front/right/top",
                str(m3["modeling"]["views"]))
        r.check(any("已忽略非三视图角色" in w for w in (m3.get("warnings") or [])),
                "多视图: three_view 模式忽略多余角色有 warning",
                str(m3.get("warnings") or [])[:3])
        # resolve_sources：meta.sources 六槽全部解析
        src = model_build.resolve_sources(proj)
        r.check_eq(sorted(src["files"].keys()), sorted(all_roles),
                   "多视图: resolve_sources 解析 meta.sources 六角色")
        r.check(all(src.get(r) is not None for r in all_roles),
                "多视图: resolve_sources 返回六个 Path")
        # settings：multi_view 不再被吞
        r.check_eq(model_build.normalize_settings({"views_mode": "multi_view"})["views_mode"],
                   "multi_view", "多视图: normalize_settings 接受 multi_view")
        # run_step1 确定性：同项目同等设置两次 model.json 字节一致
        model_build.run_step1(proj, {"views_mode": "multi_view", "max_grid": 28})
        b1 = (proj / "step1" / "model.json").read_bytes()
        model_build.run_step1(proj, {"views_mode": "multi_view", "max_grid": 28})
        b2 = (proj / "step1" / "model.json").read_bytes()
        r.check(b1 == b2, "多视图: run_step1 两次 model.json 字节一致（确定性）")
        # 仅 1 张视图 + multi_view → 回退单图（run_step1 路径）
        one = make_multi_project(tmp / "mv_one", roles=("front",))
        out_one = model_build.run_step1(one, {"views_mode": "multi_view", "max_grid": 28})
        m_one = json.loads((one / "step1" / "model.json").read_text(encoding="utf-8"))
        r.check(out_one.get("ok") is True and m_one["modeling"]["mode"] == "single",
                "多视图: 仅 1 张 → run_step1 回退单图",
                str(out_one.get("error")))
        r.check(any("回退单图" in w for w in (out_one.get("warnings") or [])),
                "多视图: 仅 1 张回退有 warning")

    r.run("任意面多视图: run_step1 落盘/auto/旧路径回归", t_run_step1)

    def t_subsets() -> None:
        cases = {
            "front+right+left": ("front", "right", "left"),
            "front+top+bottom": ("front", "top", "bottom"),
            "front+left+top+bottom": ("front", "left", "top", "bottom"),
        }
        for label, roles in cases.items():
            built = model_build.build_model_multi_view(
                multi_views(roles), palette, {"views_mode": "multi_view", "max_grid": 28})
            m = built["model"]
            r.check_eq(m["modeling"]["mode"], "multi_view", f"多视图子集 {label}: mode")
            r.check_eq(sorted(m["modeling"]["views"]), sorted(roles), f"多视图子集 {label}: views")
            r.check(len(m["voxels"]) > 0, f"多视图子集 {label}: 有体素")
            front = next((c for c in (m["stats"].get("view_checks") or [])
                          if c["role"] == "front"), None)
            if front is not None:
                r.check_eq(front["diff_ratio"], 0,
                           f"多视图子集 {label}: 正视投影严格一致")
            r.check(iou(model_voxel_set(m), truth_set) > 0.3,
                    f"多视图子集 {label}: IoU>0.3（>=2 视图可用）",
                    f"IoU={iou(model_voxel_set(m), truth_set):.3f}")
        # 仅 front：multi_view 模式回退单图
        b1 = model_build.build_model_multi_view(
            multi_views(("front",)), palette, {"views_mode": "multi_view", "max_grid": 28})
        r.check_eq(b1["model"]["modeling"]["mode"], "single",
                   "多视图: 仅 1 张视图 → 回退单图（mode=single）")
        r.check(any("回退单图" in w for w in (b1["model"].get("warnings") or [])),
                "多视图: 仅 1 张回退有 warning")

    r.run("任意面多视图: 子集(≥2 视图)与单图回退", t_subsets)

    def t_bad_images() -> None:
        proj = make_multi_project(tmp / "mv_bad", roles=("front", "left"))
        (proj / "source_left.png").write_text("not an image", encoding="utf-8")
        out = model_build.run_step1(proj, {"views_mode": "multi_view", "max_grid": 28})
        r.check(out.get("ok") is True, "多视图坏图: 一侧坏图不崩、用有效视图回退",
                str(out.get("error")))
        r.check(any("读取失败" in w for w in (out.get("warnings") or [])),
                "多视图坏图: 坏图有 warning")
        # 全部坏图 → 可预期失败，不抛异常
        proj2 = tmp / "mv_bad_all"
        if proj2.exists():
            shutil.rmtree(proj2)
        proj2.mkdir(parents=True)
        (proj2 / "meta.json").write_text(json.dumps(
            {"sources": {r: {"file": f"source_{r}.png"} for r in ("front", "left")}}),
            encoding="utf-8")
        (proj2 / "source_front.png").write_text("bad", encoding="utf-8")
        (proj2 / "source_left.png").write_text("bad", encoding="utf-8")
        out2 = model_build.run_step1(proj2, {"views_mode": "multi_view", "max_grid": 28})
        r.check(out2.get("ok") is False and bool(out2.get("error")),
                "多视图坏图: 全部坏图 → ok=false + error（不抛异常）", str(out2))

    r.run("任意面多视图: 坏图不崩", t_bad_images)


def test_resolve_sources(r: TestRunner, tmp: Path) -> None:
    def t() -> None:
        # 1) meta.sources 优先；缺失 top 文件给 warning
        proj = make_threeview_project(tmp / "src_meta", roles=("front", "right", "top"))
        meta = json.loads((proj / "meta.json").read_text(encoding="utf-8"))
        meta["sources"]["top"]["file"] = "source_top.png"
        (proj / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        src = model_build.resolve_sources(proj)
        r.check_eq(sorted(src["files"].keys()), ["front", "right", "top"],
                   "resolve_sources: 读 meta.sources 三角色")
        r.check_eq(src["files"]["front"], "source_front.png", "resolve_sources: front 文件名")

        # 2) meta.sources 指向不存在文件 → warning + 回退按文件名找
        meta["sources"]["right"]["file"] = "missing_right.png"
        (proj / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        src = model_build.resolve_sources(proj)
        r.check_eq(src["files"].get("right"), "source_right.png",
                   "resolve_sources: 缺失登记文件时按 source_right.* 回退")
        r.check(any("missing_right.png" in w for w in src["warnings"]),
                "resolve_sources: 登记文件缺失有 warning")

        # 3) 旧项目只有 source.png（无 meta） → front 兼容
        synth = tmp / "synthetic_legacy.png"
        if not synth.is_file():
            make_synthetic_character(synth)
        proj2 = make_project(tmp / "src_legacy", synth)
        src2 = model_build.resolve_sources(proj2)
        r.check_eq(src2["files"], {"front": "source.png"}, "resolve_sources: 旧 source.* 兼容")

        # 4) 只有 source_front.png（无 meta） → 按文件名推断
        proj3 = tmp / "src_front_only"
        if proj3.exists():
            shutil.rmtree(proj3)
        proj3.mkdir(parents=True)
        shutil.copyfile(THREE_VIEW_DIR / "front.png", proj3 / "source_front.png")
        src3 = model_build.resolve_sources(proj3)
        r.check_eq(src3["files"], {"front": "source_front.png"},
                   "resolve_sources: source_front.* 文件名推断")

        # 5) 设置规范化：views_mode/right_flip/top_flip
        cfg = model_build.normalize_settings({"views_mode": "three_view",
                                              "right_flip": 1, "top_flip": True})
        r.check_eq((cfg["views_mode"], cfg["right_flip"], cfg["top_flip"]),
                   ("three_view", True, True), "settings: views_mode/flip 解析")
        cfg2 = model_build.normalize_settings({"views_mode": "weird", "right_flip": None})
        r.check_eq((cfg2["views_mode"], cfg2["right_flip"]), ("auto", False),
                   "settings: 非法 views_mode / 缺省 flip 回默认")
    r.run("meta.sources 解析与设置规范化", t)


# ═══════════════════════════════════════════════════════════ 主入口 ══
def main() -> int:
    ap = argparse.ArgumentParser(description="步骤1自测（原图→整数体素3D模型）")
    ap.add_argument("--sample", type=Path, default=DEFAULT_SAMPLE,
                    help=f"测试原图（默认 {DEFAULT_SAMPLE.relative_to(ROOT)}）")
    ap.add_argument("--quick", action="store_true", help="跳过 depth=6 的组合（更快）")
    ap.add_argument("--keep", action="store_true", help="保留全部测试产物（默认也保留，供目视检查）")
    args = ap.parse_args()

    started = time.perf_counter()
    print("=" * 78)
    print("步骤1自测：原图 → 整数体素 3D 模型")
    print(f"仓库根：{ROOT}")
    print(f"Python：{sys.version.split()[0]}  Pillow={Image.__version__}  numpy={np.__version__}")
    print(f"原图：{args.sample}")
    print("=" * 78)

    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True, exist_ok=True)
    tmp = WORK / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)

    r = TestRunner()
    sample = args.sample
    if not sample.is_file():
        print(f"[FAIL] 测试原图不存在：{sample}")
        return 1
    sample_snapshot = tmp / "sample-snapshot.png"
    shutil.copyfile(sample, sample_snapshot)
    sample_hash = sha256_file(sample_snapshot)
    print(f"原图快照：{sample_snapshot.relative_to(ROOT)}  sha256={sample_hash[:16]}…")
    print("-" * 78)

    test_color_science(r)
    test_palette_loading(r, tmp)
    test_input_errors(r, tmp)
    test_synthetic(r, tmp)
    test_build_model_pure(r, tmp)
    test_settings_clamp(r, tmp)
    test_modes(r, tmp)
    test_real_sample_matrix(r, tmp, sample_snapshot, args.quick)
    test_flat_artifact_compare(r, tmp, sample_snapshot)
    test_bg_tolerance(r, tmp)
    test_vox_external(r, tmp)
    test_output_isolation(r, tmp, sample_snapshot)
    test_rebuild(r, tmp, sample_snapshot)
    test_three_view_fixture(r, tmp)
    test_three_view_scaled(r, tmp)
    test_three_view_partial(r, tmp)
    test_three_view_flip(r, tmp)
    test_three_view_fallback(r, tmp)
    test_three_view_single_mode(r, tmp)
    if MULTI_VIEW_DIR.is_dir():
        test_multi_view(r, tmp)
    else:
        print(f"[SKIP] 多视图 fixture 不存在：{MULTI_VIEW_DIR}")
    test_single_regression(r, tmp, sample_snapshot)
    test_resolve_sources(r, tmp)

    # ── 保留可见产物供人工目视检查 ──
    visual = WORK / "visual"
    visual.mkdir(parents=True, exist_ok=True)
    for name in ("real_12_d3", "real_24_d4", "real_29_d6"):
        src = tmp / name / "step1" / "front.png"
        if src.is_file():
            shutil.copyfile(src, visual / f"front_{name}.png")
    if (tmp / "real_29_d6" / "step1" / "model.json").is_file():
        shutil.copyfile(tmp / "real_29_d6" / "step1" / "model.json", visual / "model_29_d6.json")
    for name in ("tv30", "tv29"):
        src_png = tmp / name / "step1" / "front.png"
        if src_png.is_file():
            shutil.copyfile(src_png, visual / f"front_threeview_{name}.png")
        src_model = tmp / name / "step1" / "model.json"
        if src_model.is_file():
            shutil.copyfile(src_model, visual / f"model_threeview_{name}.json")

    # ── 报告 ──
    total = len(r.results)
    failed = r.failed
    dur = time.perf_counter() - started
    print("-" * 78)
    print(r.summary())
    print(f"产物目录（目视检查）：{visual}")
    report = WORK / "selftest-report.md"
    lines = [
        "# 步骤1 自测报告",
        "",
        f"- 时间：{datetime.now().astimezone().isoformat(timespec='seconds')}",
        f"- 命令：`python3 scripts/test_step1.py {'--quick' if args.quick else ''}`".replace("  ", " "),
        f"- Python：{sys.version.split()[0]}，Pillow {Image.__version__}，numpy {np.__version__}",
        f"- 原图：`{sample}`（sha256 `{sample_hash}`）",
        f"- 结果：**{total - failed}/{total} 通过，{failed} 失败**，总用时 {dur:.2f}s",
        f"- 目视检查产物：`{visual.relative_to(ROOT)}/front_real_*.png`、`front_threeview_tv30.png`、`model_29_d6.json`",
        "",
        "| # | 结果 | 用例 |",
        "|---|---|---|",
    ]
    for i, (name, ok, detail, _) in enumerate(r.results, 1):
        mark = "PASS" if ok else "FAIL"
        safe_name = name.replace("|", "\\|")
        lines.append(f"| {i} | {mark} | {safe_name} |")
    if failed:
        lines += ["", "## 失败详情", ""]
        for name, ok, detail, _ in r.results:
            if not ok:
                lines.append(f"### {name}\n\n```\n{detail}\n```\n")
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"报告：{report}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
