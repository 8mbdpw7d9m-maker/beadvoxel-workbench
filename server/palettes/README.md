# MARD 291 palette

`mard291.json` is the digitised MARD Bead Color Chart — 291 bead colours, each
with its code, HEX value and RGB triplet, sampled directly from the swatches in
the reference image.

```json
{
  "name": "MARD 291",
  "source": "docs/reference/mard-291-color-chart.png",
  "colors": [
    {"code": "A1", "hex": "#FAF4C8", "rgb": [250, 244, 200]},
    ...
  ]
}
```

| field | rule |
| --- | --- |
| `code` | `^[A-Z]{1,2}\d{1,3}$`, unique; series A B C D E F G H M P Q R T Y ZG |
| `hex` | uppercase `#RRGGBB` |
| `rgb` | `[r, g, b]`, 0–255, always consistent with `hex` |

Entry order is the chart's reading order: column by column, top to bottom.

## Source

`docs/reference/mard-291-color-chart.png` — the MARD chart with 5 columns of
cards. The shipped PNG is **1448 × 5236 px** (the artwork also circulates at
1077 × 3894 px, i.e. the same layout at 0.744× scale; the task brief quoted
those numbers). All geometry in this pipeline is probed from the image rather
than hard-coded in absolute pixels, and extraction was validated on the shipped
file. If the reference image is ever replaced by a re-encoded/rescaled copy,
re-run the extractor and check the reported grid counts before trusting the
result.

Row counts per column are **59 / 59 / 59 / 59 / 55**, which is exactly 291 cards;
column 5 simply stops four cards short of the page bottom.

Codes are sorted **lexicographically** inside the chart (`A1, A10, A11 … A19, A2,
A20 …`), not numerically. That property is used as a consistency check during
extraction: the 291-code stream read in column-major order must be strictly
increasing, which it is.

## Extraction

`extract_mard291.py` (this directory) plus `vision_ocr.swift` (macOS Vision):

1. **Grid detection** — the card borders are a flat `#D6DAE2`; projecting that
   colour finds the 5 card columns and 59/59/59/59/55 card rows. Nothing is
   hard-coded beyond the reference card width, which only sets the px scale.
2. **Colour sampling** — each swatch is a flat fill inside a 2 px `#22252B`
   rounded outline. The script samples the median RGB of a window inset from
   that outline (card-local 16,16 → 62,58), so borders and rounded corners never
   contribute. The sampled fill is 100 % uniform in all 291 swatches
   (`min flat-fill share = 1.00`).
3. **Text OCR** — each card's text block (bold code, grey code, `#HEX`) is
   cropped and upscaled 3×, then read with Vision
   (`recognitionLevel = .accurate`, `usesLanguageCorrection = false`,
   `recognitionLanguages = ["en-US"]`). One card = one crop, so OCR output maps
   back to exactly one palette cell.
4. **Reconciliation** — no code is inferred from the order:
   * the bold code and the grey code must agree (same label printed twice at
     different sizes);
   * an independent second read (4×, grayscale, different padding) must return
     the same code;
   * HEX text is compared with the sampled pixel colour, after repairing the
     usual OCR look-alike glyphs (`O→0`, Cyrillic `З/Е/В`, stray trailing `R`,
     …). Sample colour always wins on disagreement;
   * the run aborts if any cell still lacks a code or if two cells share one;
     the lexicographic-order check is reported alongside (currently 0
     violations, i.e. the chart's own ordering is preserved).

Extraction results (`.cache/work/extract_report.json`):

| check | result |
| --- | --- |
| cells found | 291 (5 columns × 59/59/59/59/55 rows) |
| codes read by OCR | 291 / 291 (1 cell needed a 2× re-crop) |
| bold code = grey code | 291 / 291 |
| independent 2nd OCR pass agrees | 291 / 291 |
| HEX text read | 291 / 291 (284 exact, 6 look-alike repairs, 1 spurious trailing glyph) |
| sample colour vs OCR HEX, ΔE76 | 0.00 for all 291 |
| lexicographic-order violations | 0 |
| uniform swatch fill | 291 / 291 |

## Verification

`scripts/verify_palette.py` is independent of the extractor: it re-detects the
grid, re-locates every swatch from its dark outline, re-samples the pixels and
compares them with the JSON.

```bash
# 15 random colours (seed 291 -> reproducible), pass threshold ΔE76 < 6
python3 scripts/verify_palette.py

# different sample / larger sample / every colour
python3 scripts/verify_palette.py --seed 7
python3 scripts/verify_palette.py --n 30
python3 scripts/verify_palette.py --all

# machine-readable
python3 scripts/verify_palette.py --json
```

Latest result (seed 291, 15 entries):

```
ΔE76 mean 0.000 · max 0.000 · threshold 6.0
all checks passed
```

`--all` (291 entries) also reports mean 0.000 / max 0.000. This is expected
rather than lucky: the chart prints the exact HEX of each fill, so a correctly
sampled pixel is bit-identical to the printed value — all 284 cleanly read HEX
strings match the sampled RGB exactly, and the 7 strings that needed repair
(`O`/`0`, Cyrillic glyphs, one trailing `R`) resolve to the same sampled colour.

The script fails (exit code 1) on a wrong entry count, duplicate/malformed
codes, HEX ↔ RGB mismatch, non-increasing code order, a non-flat swatch, or
any sampled ΔE76 ≥ 6.

## Known issues and limitations

* **OCR HEX strings need repair, not the colours.** Vision misreads `0` as `O`
  or a Latin letter as its Cyrillic twin in 7 of 291 HEX labels (`C10`, `E2`,
  `F22`, `H10`, `M5`, `Y3`, and `H1` which gained a trailing `R`). The stored
  colours come from the pixels, so these do not affect the output; they only
  mean the OCR cross-check needed normalisation. All seven still agree with the
  sampled colour at ΔE76 = 0 after repair.
* **Near-white / near-black swatches are the hardest to read visually.** `H2`
  is `#FEFFFF`, `T1` is `#FFFFFF`, `H7` is `#000000`, `H16` is `#1D1414`. Their
  fills are still flat and unambiguous in the PNG, so sampling is exact; only
  eye-checking is unreliable.
* **One colour appears twice.** `Q4` and `R11` are both `#FFEBFA`. This is in
  the source chart, not a duplication bug — codes are unique, colours are not
  required to be.
* **ΔE thresholds are trivially satisfied** here because the chart is a digital
  render with exact fills. If the palette is ever re-derived from a re-encoded
  JPEG or a photo, expect compression noise in the swatch fill and use the
  median-of-region sampling as implemented.
* The `rgb` values are the literal sRGB bytes of the chart; no colour-management
  conversion was applied, matching the printed HEX.

## Files

| path | purpose |
| --- | --- |
| `server/palettes/mard291.json` | the palette (291 entries) |
| `server/palettes/extract_mard291.py` | extraction pipeline |
| `server/palettes/vision_ocr.swift` | macOS Vision OCR helper used by the pipeline |
| `scripts/verify_palette.py` | independent structural + pixel verification |
| `docs/palette-notes.md` | short engineering log of the extraction |

## Reproduce

```bash
# extraction (requires Pillow, numpy and the macOS Swift toolchain)
python3 server/palettes/extract_mard291.py

# verification
python3 scripts/verify_palette.py --all
```

Both commands are idempotent: re-running overwrites `mard291.json` with the same
bytes and rewrites the intermediate crops under `.cache/work/`.
