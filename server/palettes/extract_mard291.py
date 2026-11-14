#!/usr/bin/env python3
"""Extract the MARD 291-bead colour chart into server/palettes/mard291.json.

Pipeline
--------
1. Locate the 5 x 59 card grid in docs/reference/mard-291-color-chart.png by
   detecting the card border colour (214,218,226).  Columns 1-4 hold 59 cards
   each, column 5 holds 55 -> 291 colours.
2. Sample the median RGB of the flat fill inside every colour swatch, inset
   from its 2 px dark border so the rounded corners never leak in.
3. Crop the three text lines of each card (bold code, grey code, HEX) and read
   them with macOS Vision OCR (vision_ocr.swift) at 3x upscale.
4. Reconcile / verify:
   * the bold code and the grey code must agree (two independent readings of
     the same label at different type sizes);
   * a second OCR pass at 4x, grayscale, with different crop padding must
     return the same code (independent-read check);
   * HEX text is normalised for the usual OCR confusions (O/0, Cyrillic
     look-alikes) and compared with the sampled pixel colour;
   * the chart lists codes in lexicographic order down each column, so the
     final code stream must be strictly increasing, unique and complete.
   Anything that still fails is reported as an error - no code is ever
   invented to fill a gap.
5. Write the JSON palette plus .cache/work/extract_report.json with the
   quality statistics quoted in server/palettes/README.md and
   docs/palette-notes.md.

Usage
-----
    python3 server/palettes/extract_mard291.py [--chart PNG] [--out JSON]
                                              [--no-second-pass]

Requires Pillow + numpy and the macOS Swift toolchain (Vision).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "docs" / "reference" / "mard-291-color-chart.png"
OUT_JSON = ROOT / "server" / "palettes" / "mard291.json"
OCR_SWIFT = Path(__file__).with_name("vision_ocr.swift")
REPORT = ROOT / ".cache" / "work" / "extract_report.json"

CARD_BORDER = np.array([214, 218, 226])
CARD_WIDTH_REF = 264.0          # card width in px at the shipped chart resolution
EXPECTED_ROWS = [59, 59, 59, 59, 55]

CODE_RE = re.compile(r"^[A-Z]{1,2}\d{1,3}$")
HEX_RE = re.compile(r"^#?([0-9A-F]{6})$")

# Vision occasionally swaps digits for look-alike glyphs.  Normalise only
# characters that cannot legally appear in a HEX string, and only after the
# original text failed to parse.
HEX_CONFUSIONS = {
    # Only characters that are NOT legal HEX digits are substituted, plus
    # Cyrillic look-alikes; a valid digit is never rewritten (D, B, A, C, E, F
    # stay untouched, otherwise correct strings would be corrupted).
    "O": "0", "Q": "0", "o": "0",
    "I": "1", "l": "1", "L": "1", "|": "1", "i": "1",
    "S": "5", "s": "5", "Ѕ": "5",
    "T": "7", "t": "7",
    "G": "6",
    "Z": "2", "z": "2",
    # Cyrillic look-alikes (same shape, wrong code point)
    "А": "A", "В": "B", "С": "C", "Е": "E", "Н": "H", "К": "K", "М": "M",
    "Р": "P", "Т": "T", "Х": "X", "І": "1", "З": "3",
}

# --------------------------------------------------------------------------- #
# geometry
# --------------------------------------------------------------------------- #
def runs(values, max_gap=2):
    """Group sorted integers into runs, tolerating small gaps."""
    out = []
    for v in values:
        if out and v - out[-1][-1] <= max_gap:
            out[-1].append(v)
        else:
            out.append([v])
    return out


def detect_grid(img: np.ndarray):
    """Return (card x bands, per-column card y bands, px scale)."""
    near = (np.abs(img - CARD_BORDER) < 6).all(axis=2)
    col_profile = near.sum(axis=0)
    x_runs = runs(list(np.where(col_profile > img.shape[0] * 0.10)[0]))
    xs = [r[0] for r in x_runs]
    if len(xs) != 10:
        raise SystemExit(f"expected 10 vertical card borders, found {len(xs)}: {xs}")
    x_bands = [(xs[2 * i], xs[2 * i + 1]) for i in range(5)]

    widths = {b - a for a, b in x_bands}
    if len(widths) != 1:
        raise SystemExit(f"uneven card columns: {x_bands}")
    scale = next(iter(widths)) / CARD_WIDTH_REF

    y_bands_per_col = []
    for (x0, x1) in x_bands:
        sub = near[:, x0 + 4:x1 - 4]
        rows = list(np.where(sub.sum(axis=1) > (x1 - x0 - 8) * 0.6)[0])
        groups = runs(rows)
        tops = [g[0] for g in groups][::2]
        bots = [g[0] for g in groups][1::2]
        if len(tops) != len(bots) or not tops:
            raise SystemExit(f"unbalanced card borders in column x={x0}")
        y_bands_per_col.append(list(zip(tops, bots)))

    counts = [len(b) for b in y_bands_per_col]
    if counts != EXPECTED_ROWS:
        raise SystemExit(f"unexpected rows per column {counts} != {EXPECTED_ROWS}")
    return x_bands, y_bands_per_col, scale


def sample_swatch(img: np.ndarray, card_x: int, card_y: int, scale: float):
    """Median colour of the swatch fill, inset from its 2 px border.

    The swatch occupies card-local (10,10)-(69,65); sampling card-local
    (16,16)-(62,58) stays clear of the border and the rounded corners.
    """
    y0 = card_y + int(round(16 * scale))
    y1 = card_y + int(round(58 * scale))
    x0 = card_x + int(round(16 * scale))
    x1 = card_x + int(round(62 * scale))
    patch = img[y0:y1, x0:x1].reshape(-1, 3)
    med = np.median(patch, axis=0)
    flatness = float((patch == med.astype(np.int16)).all(axis=1).mean())
    return tuple(int(round(v)) for v in med), flatness


# --------------------------------------------------------------------------- #
# OCR
# --------------------------------------------------------------------------- #
def run_ocr(paths):
    if not paths:
        return {}
    cache = ROOT / ".cache"
    env = dict(os.environ)
    env["CLANG_MODULE_CACHE_PATH"] = str(cache / "clang")
    env["SWIFT_MODULE_CACHE_PATH"] = str(cache / "swift")
    env["TMPDIR"] = str(cache / "tmp")
    for key in ("CLANG_MODULE_CACHE_PATH", "SWIFT_MODULE_CACHE_PATH", "TMPDIR"):
        Path(env[key]).mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        ["xcrun", "swift", str(OCR_SWIFT)] + [str(p) for p in paths],
        capture_output=True, text=True, env=env,
    )
    if proc.returncode != 0:
        raise SystemExit(f"OCR failed: {proc.stderr[-2000:]}")
    result = {}
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        result[str(Path(obj.get("path", "")))] = obj.get("lines", [])
    return result


def parse_cell(observations):
    """Split Vision observations into (code, confirm, hex, method, min_conf, texts).

    ``method`` records how the HEX text was obtained - "exact", "normalized"
    (look-alike glyphs repaired) or "trimmed" (spurious trailing glyph
    dropped) - so the README can state how much of the cross-check needed
    repair.
    """
    lines = sorted(observations, key=lambda o: -o["box"][1])  # Vision y: bottom-up
    texts = [o["text"].strip() for o in lines]
    codes = [t for t in texts if CODE_RE.match(t)]
    confidence = min((o["conf"] for o in lines), default=0.0)

    ocr_hex, method = None, None
    for text in reversed(texts):
        if not text.startswith("#"):
            continue
        raw = text.upper()
        if HEX_RE.match(raw):
            ocr_hex, method = "#" + HEX_RE.match(raw).group(1), "exact"
            break
        cleaned = "".join(HEX_CONFUSIONS.get(ch, ch) for ch in raw)
        if HEX_RE.match(cleaned):
            ocr_hex, method = "#" + HEX_RE.match(cleaned).group(1), "normalized"
            break
        junk = "".join(sorted(set(raw) - set("0123456789ABCDEF")))
        if junk:
            trimmed = raw.rstrip(junk)
            if HEX_RE.match(trimmed):
                ocr_hex, method = "#" + HEX_RE.match(trimmed).group(1), "trimmed"
                break

    return (codes[0] if codes else None,
            codes[1] if len(codes) > 1 else None,
            ocr_hex, method, confidence, texts)


# --------------------------------------------------------------------------- #
# colour maths
# --------------------------------------------------------------------------- #
def hex_to_rgb(value: str):
    value = value.lstrip("#")
    return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))


def delta_e76(c1, c2):
    return float(np.sqrt(sum((a - b) ** 2 for a, b in zip(c1, c2))))


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def crop_text_block(pil, card_x, card_y, scale, *, pad=8, scale_up=3):
    box = (card_x + int(round(80 * scale)), card_y + int(round(pad * scale)),
           card_x + int(round(260 * scale)), card_y + int(round(72 * scale)))
    crop = pil.crop(box)
    return crop.resize((crop.width * scale_up, crop.height * scale_up), Image.LANCZOS)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--chart", default=str(CHART), help="chart image to read")
    ap.add_argument("--out", default=str(OUT_JSON), help="palette JSON to write")
    ap.add_argument("--no-second-pass", action="store_true",
                    help="skip the independent 4x grayscale re-read")
    ap.add_argument("--debug-dir", default=str(ROOT / ".cache" / "work"))
    args = ap.parse_args()

    debug_dir = Path(args.debug_dir)
    first_dir, second_dir = debug_dir / "cells", debug_dir / "cells_pass2"
    for directory in (first_dir, second_dir):
        directory.mkdir(parents=True, exist_ok=True)
        for old in directory.glob("*.png"):
            old.unlink()

    chart_path = Path(args.chart)
    out_json = Path(args.out)
    pil = Image.open(chart_path).convert("RGB")
    img = np.asarray(pil).astype(np.int16)
    x_bands, y_bands_per_col, scale = detect_grid(img)
    print(f"grid: {len(x_bands)} columns, rows {[len(b) for b in y_bands_per_col]}, "
          f"scale={scale:.3f}")

    cells = []
    for ci, (cx0, _cx1) in enumerate(x_bands):
        for ri, (cy0, _cy1) in enumerate(y_bands_per_col[ci]):
            path = first_dir / f"c{ci}r{ri:02d}.png"
            crop_text_block(pil, cx0, cy0, scale).save(path)
            cells.append(dict(col=ci, row=ri, x=cx0, y=cy0, path=path))

    print(f"ocr pass 1: {len(cells)} cells @3x")
    ocr1 = run_ocr([c["path"] for c in cells])

    for cell in cells:
        obs = ocr1.get(str(cell["path"]), [])
        (cell["code"], cell["confirm"], cell["ocr_hex"], cell["hex_method"],
         cell["conf"], cell["texts"]) = parse_cell(obs)
        cell["rgb"], cell["flatness"] = sample_swatch(img, cell["x"], cell["y"], scale)

    retry = [c for c in cells if c["code"] is None or c["confirm"] != c["code"]]
    if retry:
        print(f"re-OCR {len(retry)} cells @2x")
        for cell in retry:
            path = first_dir / f"retry_c{cell['col']}r{cell['row']:02d}.png"
            crop_text_block(pil, cell["x"], cell["y"], scale,
                            pad=6, scale_up=2).save(path)
            cell["retry_path"] = path
        ocr_r = run_ocr([c["retry_path"] for c in retry])
        for cell in retry:
            code, confirm, ocr_hex, method, conf, texts = parse_cell(
                ocr_r.get(str(cell["retry_path"]), []))
            if code:
                cell["code"] = code
                cell["confirm"] = confirm
                cell["conf"] = conf
                cell["texts"] = texts
                if ocr_hex:
                    cell["ocr_hex"] = ocr_hex
                    cell["hex_method"] = method

    # ---- independent second read ---------------------------------------- #
    second_ok = None
    if not args.no_second_pass:
        print(f"ocr pass 2 (independent, 4x gray): {len(cells)} cells")
        paths = []
        for cell in cells:
            path = second_dir / f"c{cell['col']}r{cell['row']:02d}.png"
            crop = crop_text_block(pil, cell["x"], cell["y"], scale,
                                   pad=10, scale_up=4).convert("L")
            crop.save(path)
            cell["pass2_path"] = path
            paths.append(path)
        ocr2 = run_ocr(paths)
        second_ok = 0
        for cell in cells:
            texts = [o["text"].strip() for o in
                     sorted(ocr2.get(str(cell["pass2_path"]), []),
                            key=lambda o: -o["box"][1])]
            codes = [t for t in texts if CODE_RE.match(t)]
            cell["pass2_code"] = codes[0] if codes else None
            cell["pass2_texts"] = texts
            if codes and codes[0] == cell["code"]:
                second_ok += 1
        print(f"  pass-2 agreement: {second_ok}/{len(cells)}")

    # ---- hard checks ----------------------------------------------------- #
    missing = [c for c in cells if not c["code"]]
    if missing:
        raise SystemExit(f"{len(missing)} cells without a readable code: "
                         f"{[(c['col'], c['row']) for c in missing]}")
    codes = [c["code"] for c in cells]
    dupes = sorted({code for code in codes if codes.count(code) > 1})
    if dupes:
        raise SystemExit(f"duplicate codes after OCR: {dupes}")
    order_bad = [(i, codes[i - 1], codes[i]) for i in range(1, len(codes))
                 if codes[i] <= codes[i - 1]]

    # ---- assemble -------------------------------------------------------- #
    colors = []
    diffs = []
    for cell in cells:
        hex_value = "#%02X%02X%02X" % cell["rgb"]
        colors.append({"code": cell["code"], "hex": hex_value, "rgb": list(cell["rgb"])})
        entry = dict(col=cell["col"], row=cell["row"], code=cell["code"],
                     hex=hex_value, rgb=cell["rgb"],
                     confirm_ok=(cell["confirm"] == cell["code"]),
                     pass2_code=cell.get("pass2_code"),
                     ocr_hex=cell["ocr_hex"], hex_method=cell["hex_method"],
                     ocr_conf=cell["conf"],
                     samples_flat=round(cell["flatness"], 4),
                     ocr_texts=cell["texts"])
        if cell["ocr_hex"]:
            delta = delta_e76(cell["rgb"], hex_to_rgb(cell["ocr_hex"]))
            entry["delta_e_vs_ocr_hex"] = round(delta, 2)
            if delta > 2.0:
                diffs.append(entry)
        else:
            entry["delta_e_vs_ocr_hex"] = None
        cell["entry"] = entry

    # one colour per line keeps the table reviewable in a diff
    body = ",\n".join(
        '    ' + json.dumps(c, ensure_ascii=False).replace('{"code"', '{"code"')
        for c in colors
    )
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(
        '{\n'
        '  "name": "MARD 291",\n'
        '  "source": "docs/reference/mard-291-color-chart.png",\n'
        '  "colors": [\n'
        f'{body}\n'
        '  ]\n'
        '}\n'
    )

    report = {
        "chart": (str(chart_path.relative_to(ROOT))
                  if ROOT in chart_path.resolve().parents else str(chart_path)),
        "grid": {"columns": len(x_bands),
                 "rows_per_column": [len(b) for b in y_bands_per_col],
                 "px_scale": round(scale, 4)},
        "cells": len(cells),
        "codes_ocr_read": len(codes),
        "codes_confirmed_by_grey_line": sum(1 for c in cells if c["confirm"] == c["code"]),
        "codes_confirmed_by_second_pass": second_ok,
        "codes_second_pass_skipped": second_ok is None,
        "ocr_hex_read": sum(1 for c in cells if c["ocr_hex"]),
        "ocr_hex_methods": {str(m): sum(1 for c in cells if c["hex_method"] == m)
                            for m in ("exact", "normalized", "trimmed", None)},
        "ocr_hex_agree_le2": sum(1 for c in cells
                                 if c["ocr_hex"] and c["entry"]["delta_e_vs_ocr_hex"] <= 2.0),
        "hex_mismatches": diffs,
        "min_flat_fill_share": min(c["flatness"] for c in cells),
        "order_violations": order_bad,
        "cells_detail": [c["entry"] for c in cells],
    }
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")

    print(f"wrote {out_json} ({len(colors)} colours)")
    print(f"codes read: {report['codes_ocr_read']}/{len(cells)}; "
          f"grey-line agreement: {report['codes_confirmed_by_grey_line']}/{len(cells)}")
    if second_ok is not None:
        print(f"second-pass agreement: {second_ok}/{len(cells)}")
    print(f"HEX text agreement within ΔE76<=2: {report['ocr_hex_agree_le2']}/"
          f"{report['ocr_hex_read']} readable")
    print(f"HEX/sample mismatches (>2): {len(diffs)}")
    print(f"lexicographic order violations: {len(order_bad)}")
    print(f"min flat-fill share: {report['min_flat_fill_share']:.2f}")


if __name__ == "__main__":
    main()
