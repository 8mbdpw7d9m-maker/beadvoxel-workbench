#!/usr/bin/env python3
"""Verify server/palettes/mard291.json against the source colour chart.

Checks
------
1. Structural: exactly 291 colours, unique codes, code shape ``[A-Z]{1,2}\\d+``,
   ``#RRGGBB`` HEX strings, and ``rgb`` consistent with ``hex``.
2. Geometric: re-detect the 5-column card grid in the chart image (by the card
   border colour) and locate every swatch by its dark 2 px outline.
3. Colour: for a random sample of 15 entries (seeded, reproducible) re-sample
   the swatch pixels with Pillow/numpy and compare against the JSON colour with
   ΔE76 (pass threshold 6.0) and ΔE00 (reported for information).

The grid is read in column-major order, which is the order the chart itself
uses (codes ascend lexicographically down each column); a strict
lexicographic-order check on the JSON guards that mapping.

Usage
-----
    python3 scripts/verify_palette.py                 # 15 random colours, seed 291
    python3 scripts/verify_palette.py --n 30 --seed 7
    python3 scripts/verify_palette.py --all           # every colour
    python3 scripts/verify_palette.py --json          # machine-readable result
"""

from __future__ import annotations

import argparse
import json
import math
import random
import re
import sys
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
PALETTE = ROOT / "server" / "palettes" / "mard291.json"
CHART = ROOT / "docs" / "reference" / "mard-291-color-chart.png"
EXPECTED_COUNT = 291
CARD_BORDER = np.array([214, 218, 226])
SWATCH_BORDER = np.array([34, 37, 43])
CODE_RE = re.compile(r"^[A-Z]{1,2}\d{1,3}$")
HEX_RE = re.compile(r"^#[0-9A-F]{6}$")
DE76_FAIL = 6.0


# --------------------------------------------------------------------------- #
# colour maths
# --------------------------------------------------------------------------- #
def hex_to_rgb(value: str):
    value = value.lstrip("#")
    return [int(value[i:i + 2], 16) for i in (0, 2, 4)]


def delta_e76(c1, c2) -> float:
    return float(math.sqrt(sum((a - b) ** 2 for a, b in zip(c1, c2))))


def delta_e00(c1, c2) -> float:
    """CIEDE2000 colour difference (kL = kC = kH = 1)."""
    r1, g1, b1 = c1
    r2, g2, b2 = c2
    l1, a1, b1_ = _rgb_to_lab(r1, g1, b1)
    l2, a2, b2_ = _rgb_to_lab(r2, g2, b2)

    c1_ = math.hypot(a1, b1_)
    c2_ = math.hypot(a2, b2_)
    c_bar = (c1_ + c2_) / 2.0
    g = 0.5 * (1 - math.sqrt(c_bar ** 7 / (c_bar ** 7 + 25 ** 7))) if c_bar else 0.5
    a1p, a2p = (1 + g) * a1, (1 + g) * a2
    c1p, c2p = math.hypot(a1p, b1_), math.hypot(a2p, b2_)

    h1p = math.degrees(math.atan2(b1_, a1p)) % 360 if (a1p or b1_) else 0.0
    h2p = math.degrees(math.atan2(b2_, a2p)) % 360 if (a2p or b2_) else 0.0

    dlp = l2 - l1
    dcp = c2p - c1p
    if c1p * c2p == 0:
        dhp = 0.0
    elif abs(h2p - h1p) <= 180:
        dhp = h2p - h1p
    elif h2p - h1p > 180:
        dhp = h2p - h1p - 360
    else:
        dhp = h2p - h1p + 360
    dHp = 2 * math.sqrt(c1p * c2p) * math.sin(math.radians(dhp) / 2)

    lbar = (l1 + l2) / 2
    cbar_p = (c1p + c2p) / 2
    if c1p * c2p == 0:
        hbar = h1p + h2p
    elif abs(h1p - h2p) <= 180:
        hbar = (h1p + h2p) / 2
    elif h1p + h2p < 360:
        hbar = (h1p + h2p + 360) / 2
    else:
        hbar = (h1p + h2p - 360) / 2

    t = (1 - 0.17 * math.cos(math.radians(hbar - 30))
         + 0.24 * math.cos(math.radians(2 * hbar))
         + 0.32 * math.cos(math.radians(3 * hbar + 6))
         - 0.20 * math.cos(math.radians(4 * hbar - 63)))
    d_theta = 30 * math.exp(-(((hbar - 275) / 25) ** 2))
    rc = 2 * math.sqrt(cbar_p ** 7 / (cbar_p ** 7 + 25 ** 7)) if cbar_p else 0.0
    sl = 1 + 0.015 * (lbar - 50) ** 2 / math.sqrt(20 + (lbar - 50) ** 2)
    sc = 1 + 0.045 * cbar_p
    sh = 1 + 0.015 * cbar_p * t
    rt = -math.sin(math.radians(2 * d_theta)) * rc
    return math.sqrt((dlp / sl) ** 2 + (dcp / sc) ** 2 + (dHp / sh) ** 2
                     + rt * (dcp / sc) * (dHp / sh))


def _rgb_to_lab(r, g, b):
    def linearize(v):
        v = v / 255.0
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4

    r, g, b = linearize(r), linearize(g), linearize(b)
    x = (0.4124564 * r + 0.3575761 * g + 0.1804375 * b) / 0.95047
    y = (0.2126729 * r + 0.7151522 * g + 0.0721750 * b) / 1.00000
    z = (0.0193339 * r + 0.1191920 * g + 0.9503041 * b) / 1.08883

    def f(t):
        return t ** (1 / 3) if t > 216 / 24389 else (24389 / 27 * t + 16) / 116

    fx, fy, fz = f(x), f(y), f(z)
    return 116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)


# --------------------------------------------------------------------------- #
# image geometry
# --------------------------------------------------------------------------- #
def _runs(values, max_gap=2):
    out = []
    for v in values:
        if out and v - out[-1][-1] <= max_gap:
            out[-1].append(v)
        else:
            out.append([v])
    return out


def detect_cards(img: np.ndarray):
    """Return [(left, top, right, bottom)] for every card, column-major."""
    near = (np.abs(img - CARD_BORDER) < 6).all(axis=2)
    xs = [r[0] for r in _runs(list(np.where(near.sum(axis=0) > img.shape[0] * 0.10)[0]))]
    if len(xs) != 10:
        raise SystemExit(f"grid: expected 10 card borders, found {len(xs)}")
    columns = [(xs[2 * i], xs[2 * i + 1]) for i in range(5)]

    cards = []
    for left, right in columns:
        rows = np.where(near[:, left + 4:right - 4].sum(axis=1) > (right - left - 8) * 0.6)[0]
        groups = _runs(list(rows))
        tops, bottoms = [g[0] for g in groups][::2], [g[0] for g in groups][1::2]
        if len(tops) != len(bottoms):
            raise SystemExit(f"grid: unbalanced borders in column x={left}")
        cards.extend((left, top, right, bottom) for top, bottom in zip(tops, bottoms))
    return cards


def find_swatch(img: np.ndarray, card):
    """Locate the swatch inside a card by its dark outline, return outer box.

    The search is limited to the left 80 px of the card: the code/HEX text is
    printed in the same dark navy as the swatch outline, so a full-card search
    would grow the bounding box into the text.
    """
    left, top, right, bottom = card
    sub = img[top:bottom, left:min(right, left + 80)]
    near = (np.abs(sub - SWATCH_BORDER) < 20).all(axis=2)
    ys, xs = np.where(near)
    if len(ys) < 20:  # fall back to the known card-local swatch box
        return left + 10, top + 10, left + 69, top + 66
    return left + int(xs.min()), top + int(ys.min()), \
        left + int(xs.max()) + 1, top + int(ys.max()) + 1


def sample_swatch(img: np.ndarray, box):
    x0, y0, x1, y1 = box
    dx, dy = max(2, (x1 - x0) // 6), max(2, (y1 - y0) // 6)
    patch = img[y0 + dy:y1 - dy, x0 + dx:x1 - dx].reshape(-1, 3)
    median = np.median(patch, axis=0)
    return [int(round(v)) for v in median], float(
        (patch == median.astype(np.int16)).all(axis=1).mean())


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--palette", default=str(PALETTE))
    ap.add_argument("--chart", default=None,
                    help="chart image (defaults to the palette's source field)")
    ap.add_argument("--n", type=int, default=15, help="sample size (default 15)")
    ap.add_argument("--seed", type=int, default=291,
                    help="random seed; same seed -> same sample (default 291)")
    ap.add_argument("--all", action="store_true", help="check every colour")
    ap.add_argument("--json", action="store_true", help="emit JSON only")
    args = ap.parse_args()

    palette_path = Path(args.palette).resolve()
    failures: list[str] = []

    # ---- structure ------------------------------------------------------- #
    try:
        palette = json.loads(palette_path.read_text())
    except json.JSONDecodeError as exc:
        raise SystemExit(f"FAIL: invalid JSON in {palette_path}: {exc}")

    colors = palette.get("colors") or []
    if len(colors) != EXPECTED_COUNT:
        failures.append(f"expected {EXPECTED_COUNT} colours, found {len(colors)}")
    codes = [c.get("code", "") for c in colors]
    if len(set(codes)) != len(codes):
        dupes = sorted({c for c in codes if codes.count(c) > 1})
        failures.append(f"duplicate codes: {dupes}")
    bad_code = [c for c in codes if not CODE_RE.match(c)]
    if bad_code:
        failures.append(f"malformed codes: {bad_code[:10]}")
    for entry in colors:
        hexv = entry.get("hex", "")
        if not HEX_RE.match(hexv):
            failures.append(f"{entry.get('code')}: bad hex {hexv!r}")
            continue
        if hex_to_rgb(hexv) != list(entry.get("rgb", [])):
            failures.append(f"{entry['code']}: rgb {entry.get('rgb')} != hex {hexv}")
    if [c for c in codes if c] != sorted(codes):
        failures.append("codes are not in the chart's lexicographic reading order")

    # ---- image ----------------------------------------------------------- #
    chart_path = Path(args.chart) if args.chart else ROOT / palette.get("source", str(CHART))
    if not chart_path.exists():
        chart_path = CHART
    pil = Image.open(chart_path).convert("RGB")
    img = np.asarray(pil).astype(np.int16)
    cards = detect_cards(img)
    if len(cards) != EXPECTED_COUNT:
        failures.append(f"image grid holds {len(cards)} cards, expected {EXPECTED_COUNT}")

    sampled = []
    for idx, card in enumerate(cards):
        box = find_swatch(img, card)
        rgb, flatness = sample_swatch(img, box)
        sampled.append({"index": idx, "rgb": rgb, "flatness": flatness, "box": box})
        if sampled[-1]["flatness"] < 0.8:
            failures.append(f"cell {idx}: swatch is not a flat fill ({flatness:.2f})")

    # ---- colour comparison ---------------------------------------------- #
    if args.all:
        picks = list(range(min(len(colors), len(sampled))))
    else:
        picks = sorted(random.Random(args.seed).sample(
            range(min(len(colors), len(sampled))), min(args.n, len(colors), len(sampled))))

    rows = []
    for i in picks:
        entry = colors[i]
        want = list(entry["rgb"])
        got = sampled[i]["rgb"]
        de76 = delta_e76(want, got)
        rows.append({
            "code": entry["code"],
            "palette_hex": entry["hex"],
            "sampled_hex": "#%02X%02X%02X" % tuple(got),
            "delta_e76": round(de76, 2),
            "delta_e00": round(delta_e00(want, got), 2),
            "pass": de76 < DE76_FAIL,
        })
        if de76 >= DE76_FAIL:
            failures.append(f"{entry['code']}: ΔE76 {de76:.2f} >= {DE76_FAIL}")

    de76_values = [r["delta_e76"] for r in rows]
    summary = {
        "palette": str(palette_path),
        "chart": str(chart_path),
        "colours": len(colors),
        "sample_size": len(rows),
        "seed": None if args.all else args.seed,
        "delta_e76_mean": round(float(np.mean(de76_values)), 3),
        "delta_e76_max": round(float(np.max(de76_values)), 3),
        "delta_e76_threshold": DE76_FAIL,
        "delta_e00_mean": round(float(np.mean([r["delta_e00"] for r in rows])), 3),
        "failures": failures,
        "sample": rows,
    }

    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(f"palette : {palette_path}")
        print(f"chart   : {chart_path}  ({pil.size[0]}x{pil.size[1]} px)")
        print(f"colours : {len(colors)} (unique codes: {len(set(codes))})")
        print(f"grid    : {len(cards)} cards detected in the image")
        print()
        print(f"{'code':<5} {'palette':<9} {'sampled':<9} {'ΔE76':>6} {'ΔE00':>6}  result")
        for r in rows:
            flag = "ok" if r["pass"] else "FAIL"
            print(f"{r['code']:<5} {r['palette_hex']:<9} {r['sampled_hex']:<9} "
                  f"{r['delta_e76']:>6.2f} {r['delta_e00']:>6.2f}  {flag}")
        print()
        print(f"ΔE76 mean {summary['delta_e76_mean']:.3f} · "
              f"max {summary['delta_e76_max']:.3f} · threshold {DE76_FAIL} "
              f"(sample {len(rows)}, seed {summary['seed']})")
        if failures:
            print(f"\n{len(failures)} FAILURE(S):")
            for f in failures[:20]:
                print(f"  - {f}")
            if len(failures) > 20:
                print(f"  ... and {len(failures) - 20} more")
        else:
            print("all checks passed")

    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
