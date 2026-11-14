# MARD 291 chart — extraction notes

Short engineering log for `server/palettes/mard291.json`. For the user-facing
description see `server/palettes/README.md`; for the raw numbers see
`.cache/work/extract_report.json` (regenerated on every extraction).

## Image / grid

* Source: `docs/reference/mard-291-color-chart.png`, **1448 × 5236 px** RGB.
  The task brief mentioned 1077 × 3894; that is the same artwork at 0.744×
  (1448 / 1077 = 1.3444, 5236 / 3894 = 1.3446).
* Geometry is probed from the image (card-border colour, then card rows), but
  the colour tolerance is tuned to this lossless render. A test on a LANCZOS
  downscale to 1077 × 3894 broke the border probe (one antialiased border line
  fell outside tolerance), so if the reference file is replaced by a re-encoded
  or rescaled copy, re-tune the threshold and re-run; do not assume the same
  pixel offsets.
* Layout: 5 columns of cards. Card pitch 276 px horizontally, 86 px vertically;
  card size 264 × 74 px; the colour swatch is a 2 px-outlined rounded square of
  ~67 × 65 px at card-local (8, 8).
* Rows per column: **59 / 59 / 59 / 59 / 55** = 291 cards. Column 5 ends at the
  page bottom four cards early.
* Order: column-major; inside a column codes ascend lexicographically
  (`A1, A10 … A19, A2, A20 …`). Used as a validation invariant.
* Colour fills are perfectly flat (1.00 identical-pixel share in every swatch),
  so the median pixel equals the printed HEX exactly.

## OCR

* Tool: macOS Vision via `xcrun swift`, `VNRecognizeTextRequest`,
  `recognitionLevel = .accurate`, `usesLanguageCorrection = false`,
  `recognitionLanguages = ["en-US"]`.
* One crop per card (three text lines: bold code, grey code, `#HEX`), 3×
  upscale. Whole-page OCR merges the small grey text into garbage, so per-cell
  crops were required.
* **Codes: 291 / 291 read.** 290 cells had the bold and grey copies of the code
  agreeing on the first pass; 1 cell needed a second crop at 2× (first crop
  unreadable/mismatched), after which all 291 cells had both code lines
  agreeing.
* **Independent second pass:** 4× grayscale, different padding — 291 / 291 same
  code. (One reading differed only by a Cyrillic `Е` codepoint instead of Latin
  `E` in cell E3, i.e. the same glyph.)
* **HEX: 291 / 291 read**, of which 284 parsed exactly, 6 needed look-alike
  repair, 1 had a spurious trailing glyph:

| code | OCR text | repaired | sampled colour |
| --- | --- | --- | --- |
| C10 | `#ЗЕВСЕ2` | `#3EBCE2` | `#3EBCE2` |
| E2 | `#FECODF` | `#FEC0DF` | `#FEC0DF` |
| F22 | `#FDCODO` | `#FDC0D0` | `#FDC0D0` |
| M5 | `#DOCCAA` | `#D0CCAA` | `#D0CCAA` |
| Y3 | `#D7FAAO` | `#D7FAA0` | `#D7FAA0` |
| H10 | `#EEЕ9EA` | `#EEE9EA` | `#EEE9EA` |
| H1 | `#FDFBFFR` | `#FDFBFF` | `#FDFBFF` |

  (The repairs normalise `O→0`, Cyrillic `З/Е/В`, and drop a trailing `R`. Valid
  HEX digits are never rewritten.)

## How unreliable cells were fixed

* No code was ever generated from the expected sequence. The two independent
  OCR readings (bold/grey lines, then a second pass at another scale) had to
  agree; the extractor aborts instead of inventing a code.
* Colours never depend on OCR: they are median pixel samples. OCR HEX was used
  only as a cross-check — and it agreed with the sampled colour at ΔE76 = 0.00
  for all 291 entries after the repairs above.

## Verification

`scripts/verify_palette.py` (independent grid + swatch detection):

* Structure: 291 entries, unique codes, `#RRGGBB`, `rgb` consistent with `hex`,
  lexicographic order — all pass.
* 15 random entries (seed 291): ΔE76 mean 0.000, max 0.000 (threshold 6.0).
* `--all` (291 entries): ΔE76 mean 0.000, max 0.000.

## Residual uncertainty

* Only the 7 HEX labels listed above were ambiguous to OCR; their colours were
  confirmed by pixel sampling, so the palette data itself has no unresolved
  entries.
* `Q4` and `R11` share the same colour (`#FFEBFA`) in the source chart; codes
  remain unique.
* No entry is missing or duplicated: 291 = 26 A + 32 B + 29 C + 26 D + 24 E +
  25 F + 21 G + 23 H + 15 M + 23 P + 5 Q + 28 R + 1 T + 5 Y + 8 ZG.

## Reproduce

```bash
python3 server/palettes/extract_mard291.py   # rewrites the JSON + report
python3 scripts/verify_palette.py --all      # independent pixel check
```

Intermediate crops and the JSON report are written to `.cache/work/` and can be
deleted at any time.
