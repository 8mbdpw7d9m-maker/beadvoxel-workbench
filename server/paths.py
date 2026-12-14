#!/usr/bin/env python3
"""BeadVoxel 立体拼豆图纸工作台 — 路径/常量。

只监听 127.0.0.1；数据目录默认 <repo>/data/projects；端口 BEADVOXEL_PORT（默认 8892）。
"""
from __future__ import annotations

import os
from pathlib import Path

VERSION = "0.1.0"
APP_NAME = "BeadVoxel 立体拼豆图纸工作台"

SERVER_DIR = Path(__file__).resolve().parent
ROOT = SERVER_DIR.parent
WEB_DIR = ROOT / "web"
DOCS_DIR = ROOT / "docs"
TOOLS_DIR = ROOT / "tools"
DEFAULT_PALETTE = SERVER_DIR / "palettes" / "mard291.json"

_data_root = Path(os.environ.get("BEADVOXEL_DATA", str(ROOT / "data")))
DATA_ROOT = _data_root
PROJECTS_DIR = DATA_ROOT / "projects"
LOG_FILE = DATA_ROOT / "server.log"
SERVER_JSON = DATA_ROOT / "server.json"

HOST = "127.0.0.1"
PORT = int(os.environ.get("BEADVOXEL_PORT", "8892"))

MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_BODY_BYTES = 30 * 1024 * 1024

DEFAULT_SETTINGS = {
    "max_grid": 29,
    "depth": 4,
    "relief": 0.6,
    "mode": "relief",
    "max_colors": 24,
    "merge_delta": 12.0,
    "bg_mode": "auto",
    "bg_tolerance": 28,
    "bead_mm": 5.0,
    "board_cols": 29,
    "board_rows": 29,
    "paper": "A3",
    "paper_orientation": "landscape",
    "dpi": 300,
    "pin_count": "auto",
    "render_engine": "builtin",
    "trim": True,
    "views_mode": "auto",
    "ai_provider": "codex",
    "ai_cli": "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex",
    # AI 主体解析用的模型（Codex CLI -m）；默认走当前 GPT-6.3
    "ai_model": "gpt-6.3-astra",
    "ai_timeout": 1200,
    "ai_mock_dir": "",
    "model_mode": "auto",
    "part_height": 16,
    "right_flip": False,
    "top_flip": False,
}

PAPER_SIZES_MM = {
    "A4": (210, 297),
    "A3": (297, 420),
    "A2": (420, 594),
    "A1": (594, 841),
}

STEP_MODULES = {
    1: ("pipeline.ai_subject", "run_step1"),
    2: ("pipeline.model_build", "run_step2"),
    3: ("pipeline.parts_build", "run_step3"),
    4: ("pipeline.sequence_build", "run_step4"),
    5: ("pipeline.sheet_parts", "run_step5"),
    6: ("pipeline.sheet_final", "run_step6"),
}

STEP_TITLES = {
    1: "AI 主体解析 · 六视图生成",
    2: "原图/六视图 → 3D 立体模型",
    3: "3D 拆件 / 爆炸图",
    4: "拼接顺序图",
    5: "零件排版图",
    6: "标准拼豆总图",
}


def ensure_dirs() -> None:
    PROJECTS_DIR.mkdir(parents=True, exist_ok=True)


def paper_mm(name: str, orientation: str) -> tuple[float, float]:
    """返回 (宽mm, 高mm)，按 orientation 旋转。"""
    name = (name or "A3").upper()
    w, h = PAPER_SIZES_MM.get(name, PAPER_SIZES_MM["A3"])
    if (orientation or "landscape").lower() == "landscape":
        if h > w:
            w, h = h, w
    else:
        if w > h:
            w, h = h, w
    return float(w), float(h)
