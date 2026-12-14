"""步骤1：AI 主体解析 · 六视图生成（Codex 方案）。

输入：用户上传的原始图片（项目 source_front.png / source.png 等）。
处理：调用本机 Codex CLI 的内置 image_generation（gpt-image-2，走订阅额度，无需 API Key）：
  1) 视觉理解参考图：识别主体（如兔子）、忽略背景/文字；
  2) 生成同一角色的六视图（front/back/left/right/top/bottom，正交、白底、全身、风格一致）；
  3) 输出结构化分析 JSON（主体/部件/配色/比例/注意事项）；
产物（step1/ai/）：
  - views/front.png … views/bottom.png
  - analysis.json（主体/部件/配色/比例）
  - kit.json（本步汇总，供步骤2建模消费）
  - prompt.txt / codex.log

也支持：
  - ai_provider="mock"：从 docs/fixtures/multi-view 拷贝六视图（测试/验收用，不调 Codex）；
  - ai_provider="off"：跳过 AI，写空 kit，步骤2回退用户手动上传的视图。

安全：subprocess 参数列表调用，不经 shell；工作目录固定在项目 step1/ai；超时保护。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CODEX_DEFAULT = "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex"
VIEW_ROLES = ("front", "back", "left", "right", "top", "bottom")
ROLE_LABEL = {
    "front": "正面（角色面向观众，-Y）",
    "back": "背面（+Y）",
    "left": "左侧（角色左侧，-X）",
    "right": "右侧（角色右侧，+X）",
    "top": "俯视（+Z 从上往下）",
    "bottom": "仰视（-Z 从下往上）",
}
MOCK_DEFAULT = ROOT / "docs" / "fixtures" / "multi-view"


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _load_meta(project_dir: Path) -> dict:
    try:
        return json.loads((project_dir / "meta.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def _pick_sources(project_dir: Path, meta: dict) -> tuple[dict[str, Path], Path | None]:
    """收集所有主体照片（front/back/left/right/top/bottom）+ 可选参考成品图。"""
    sources = meta.get("sources") or {}
    subject: dict[str, Path] = {}
    order = ["front", "back", "left", "right", "top", "bottom"]
    for role in order:
        entry = sources.get(role) or {}
        f = str(entry.get("file") or "")
        if f and (project_dir / f).is_file():
            subject[role] = project_dir / f
    if not subject:
        legacy = meta.get("source") or {}
        f = str(legacy.get("file") or "")
        if f and (project_dir / f).is_file():
            subject["front"] = project_dir / f
        else:
            for p in sorted(project_dir.glob("source.*")):
                if p.is_file():
                    subject["front"] = p
                    break
    ref_path = None
    entry = sources.get("reference") or {}
    f = str(entry.get("file") or "")
    if f and (project_dir / f).is_file():
        ref_path = project_dir / f
    return subject, ref_path


def _split_stdout_lines(text: str) -> list[str]:
    return [ln for ln in (text or "").splitlines() if ln.strip()]


def _build_prompt(subjects: dict[str, Path], reference: Path | None, ai_dir: Path) -> str:
    photos = "\n".join(f"  - {r.upper()}: {p}" for r, p in subjects.items())
    ref_line = (f"\nREFERENCE FINISHED MODEL PHOTO (attached): {reference}\n"
                "This is a photo of an existing perler-bead toy. Use it ONLY to learn the toy\n"
                "proportions, blocky construction, face layout and how features are simplified\n"
                "into beads; do NOT copy its species/colors if the subject photos differ.\n"
                if reference else "\nNo reference finished-model photo was uploaded.\n")
    views = "\n".join(f"  {r}.png  ← {ROLE_LABEL[r]}" for r in VIEW_ROLES)
    return f"""You are preparing assets for a perler-bead (拼豆) voxel modeling pipeline.

SUBJECT PHOTOS (all attached; use ALL of them, not only the front one):
{photos}
{ref_line}
The user wants the MAIN SUBJECT in these photos turned into a small blocky perler-bead figurine
(like the reference finished-model photo when provided). Ignore background, UI chrome, text,
watermarks, and anything that is not part of the subject.

IMPORTANT SAFETY CONSTRAINT:
Use the attached photos ONLY to understand the subject, colors and proportions.
Do NOT pass, attach or feed the photos into the image_gen tool. Generate all six views as
text-to-image from your written analysis, not as an edit of the photos.

STEP A — UNDERSTAND (use every subject photo)
Identify the main subject and write a structured JSON analysis:
- subject_name, subject_description (Chinese OK), style, species/anatomy cues
- palette: list of {{role, hex, where}} for the main colors actually used by the subject
- parts: list of {{name, description, approximate_size, color}} (ears/head/muzzle/eyes/body/limbs/tail/...)
- proportions: {{height_to_width, depth_to_width, head_ratio, body_ratio}} and ear_style
  (lop/hanging vs upright), posture (seated/standing), face_layout, muzzle_style
- asymmetry: anything that differs between left and right (state whether it is a photo-angle
  artifact instead of a structural difference)
- notes: what is visible in which photo, and what must be inferred. Do not claim a body part is
  invisible if one of the uploaded photos shows it (e.g. a back photo shows the tail).
- toy_reference: if a reference finished-model photo was provided, extract
  {{grid_scale: height_cells/width_cells, head_ratio, ear_style, body_style,
  face_layout, construction_notes, palette}}. If not, set found=false.
- voxel_spec: a compact part plan for a blocky toy, normalized to heights (0..1):
  list of {{part, role_color, shape, center:[x,y,z], size:[w,d,h], rounded, notes}},
  plus {{target_height_cells, head_ratio, ear_style, eye_layout, nose_cells}}.
  Coordinates are relative to the final box: x centered at 0, y front=0, z bottom=0.
  Keep the subject's identity: for a lop-eared rabbit the muzzle must be small and flush with
  the cheeks, eyes set laterally, ears hang along the head; never add a protruding dog muzzle.

STEP B — GENERATE SIX CONSISTENT ORTHOGRAPHIC VIEWS (same character)
{views}
ORIENTATION RULES (must follow exactly; these are the natural front/side profiles):
- front: subject faces the viewer; image left = subject's right side.
- back: viewed from behind; image left = subject's left side.
- left: subject's LEFT side profile, nose points toward the LEFT edge of the image.
- right: subject's RIGHT side profile, nose points toward the RIGHT edge of the image.
- top: looking down; nose/face points toward the BOTTOM edge of the image.
- bottom: looking up; nose/face points toward the TOP edge of the image.
Requirements for every view:
- the same character, same colors/patterns/proportions as the analysis;
- orthographic / no perspective, full body, centered, plain pure white background;
- no shadows, no text, no watermark, no extra objects, no frame;
- clean flat 2D game-art / chibi style with a simple readable silhouette, suitable for pixelization;
- preserve the identity cues listed in the analysis (do not genericize into a dog/cat mascot);
  infer unseen sides conservatively from the design, do not invent protruding features.
Use your built-in image_gen tool with text-to-image (no reference image input). One call per view.
Request 1024x1024 square. If a generation is refused by safety, rephrase neutrally and retry.
After each generation, copy the PNG to exactly:
  {ai_dir}/views/{'{role}'}.png
Write the exact prompt used for each view to {ai_dir}/generation_prompts.json.
If one generation fails or looks wrong, retry once; never leave a role missing.

STEP C — WRITE FILES
Write the analysis JSON to: {ai_dir}/analysis.json
Also write {ai_dir}/analysis.md with a short human-readable summary (Chinese, ≤15 lines).
Finally print ONE line of JSON on the last line:
{{"ok": true, "views": ["front","back","left","right","top","bottom"], "analysis": "{ai_dir}/analysis.json"}}
Do not use the OpenAI API/curl/python to call image models; use your built-in image_gen tool only.
"""


def _normalize_analysis(raw: dict, source_name: str) -> dict:
    if not isinstance(raw, dict):
        raw = {}
    palette = raw.get("palette") or []
    if not isinstance(palette, list):
        palette = []
    parts = raw.get("parts") or []
    if not isinstance(parts, list):
        parts = []
    return {
        "subject_name": str(raw.get("subject_name") or raw.get("subject") or "未知主体"),
        "subject_description": str(raw.get("subject_description") or raw.get("description") or ""),
        "style": str(raw.get("style") or ""),
        "palette": palette,
        "parts": parts,
        "proportions": raw.get("proportions") if isinstance(raw.get("proportions"), dict) else {},
        "asymmetry": str(raw.get("asymmetry") or ""),
        "notes": str(raw.get("notes") or ""),
        "toy_reference": raw.get("toy_reference") if isinstance(raw.get("toy_reference"), dict)
                          else {"found": False},
        "voxel_spec": raw.get("voxel_spec") if isinstance(raw.get("voxel_spec"), dict) else {},
        "source_image": source_name,
        "provider": raw.get("provider") or "",
    }


def _collect_views(ai_dir: Path) -> tuple[dict[str, Path], list[str]]:
    """从 views/ 收集六视图；缺失时尝试在 ai_dir 内按文件名猜测。"""
    warnings: list[str] = []
    views_dir = ai_dir / "views"
    found: dict[str, Path] = {}
    for role in VIEW_ROLES:
        p = views_dir / f"{role}.png"
        if p.is_file() and p.stat().st_size > 200:
            found[role] = p
    if len(found) < 6:
        for p in sorted(ai_dir.rglob("*.png")):
            if not p.is_file() or p.stat().st_size < 200:
                continue
            name = p.stem.lower()
            for role in VIEW_ROLES:
                if role in name and role not in found:
                    found[role] = p
    missing = [r for r in VIEW_ROLES if r not in found]
    if missing:
        warnings.append("AI 六视图缺失：" + "、".join(missing))
    return found, warnings


def _run_mock(project_dir: Path, settings: dict) -> tuple[dict, dict, list[str]]:
    mock_dir = Path(str(settings.get("ai_mock_dir") or "") or MOCK_DEFAULT)
    if not mock_dir.is_absolute():
        mock_dir = (ROOT / mock_dir).resolve()
    views_dir = project_dir / "step1" / "ai" / "views"
    views_dir.mkdir(parents=True, exist_ok=True)
    found: dict[str, Path] = {}
    for role in VIEW_ROLES:
        src = mock_dir / f"{role}.png"
        if not src.is_file():
            raise RuntimeError(f"AI mock 目录缺少 {role}.png：{mock_dir}")
        dst = views_dir / f"{role}.png"
        shutil.copyfile(src, dst)
        found[role] = dst
    analysis = {
        "subject_name": "Mock 六视图主体",
        "subject_description": "验收/测试用 mock：来自 docs/fixtures/multi-view 的六视图",
        "style": "synthetic",
        "palette": [],
        "parts": [],
        "proportions": {},
        "asymmetry": "",
        "notes": f"mock provider，视图源 {mock_dir}",
        "toy_reference": {"found": False},
        "voxel_spec": {},
        "source_image": "mock",
        "provider": "mock",
    }
    return analysis, found, []


def _run_codex(project_dir: Path, subjects: dict[str, Path], reference: Path | None,
               settings: dict, ai_dir: Path, log_lines: list[str]) -> tuple[dict, dict, list[str]]:
    cli = str(settings.get("ai_cli") or CODEX_DEFAULT)
    if not Path(cli).is_file():
        # 兼容 PATH 上的 codex
        cli = shutil.which("codex") or cli
    if not Path(cli).is_file():
        raise RuntimeError(
            "未找到 Codex CLI。请安装/确认 ChatGPT.app（自带 "
            f"Contents/Resources/codex-cli/bin/codex）或设置 settings.ai_cli。当前：{cli}")
    timeout = int(settings.get("ai_timeout") or 1200)
    model = str(settings.get("ai_model") or "").strip()
    ai_dir = ai_dir
    views_dir = ai_dir / "views"
    views_dir.mkdir(parents=True, exist_ok=True)
    prompt = _build_prompt(subjects, reference, ai_dir)
    (ai_dir / "prompt.txt").write_text(prompt, encoding="utf-8")
    images = list(subjects.values()) + ([reference] if reference is not None else [])
    cmd = [cli, "exec"]
    if model:
        cmd += ["-m", model]
    cmd += ["--enable", "image_generation", "--skip-git-repo-check",
            "--sandbox", "workspace-write"]
    for image in images:
        cmd += ["-i", str(image)]
    cmd += ["--", prompt]
    log_lines.append(f"[{_now()}] 调用 Codex CLI：{cli} exec -m {model or '(默认)'} --enable image_generation ...")
    log_lines.append(f"[{_now()}] 主体照片：{list(subjects.keys())}；参考成品图：{reference is not None}；"
                     f"超时 {timeout}s；工作目录：{ai_dir}")
    t0 = time.time()
    try:
        proc = subprocess.run(cmd, cwd=str(ai_dir), capture_output=True, text=True,
                              timeout=timeout, env=dict(os.environ))
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or "") if isinstance(e.stdout, str) else ""
        err = (e.stderr or "") if isinstance(e.stderr, str) else ""
        (ai_dir / "codex.log").write_text(
            out + "\n[STDERR]\n" + err + f"\n[TIMEOUT] {timeout}s", encoding="utf-8")
        raise RuntimeError(f"Codex 生图超时（{timeout}s）；请重试或调大 settings.ai_timeout") from e
    elapsed = round(time.time() - t0, 1)
    (ai_dir / "codex.log").write_text(
        f"[CMD] {cmd[:7]} ...\n[EXIT] {proc.returncode}\n[ELAPSED] {elapsed}s\n"
        f"[STDOUT]\n{proc.stdout}\n[STDERR]\n{proc.stderr}", encoding="utf-8")
    log_lines.append(f"[{_now()}] Codex 结束：exit={proc.returncode}，耗时 {elapsed}s")
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-6:]
        raise RuntimeError("Codex 生图失败（exit=" + str(proc.returncode) + "）：" + " | ".join(tail))
    found, warnings = _collect_views(ai_dir)
    if len(found) < 2 or "front" not in found:
        out = (proc.stdout or "")
        reason = ""
        for line in out.splitlines():
            line = line.strip()
            if line.startswith("{") and ("error" in line or "safety" in line):
                reason = line[:400]
        hint = ""
        if "safety" in out.lower() or "安全" in out:
            hint = ("（Codex 的图像安全策略拒绝了生图，可尝试：换一张主体更清晰/中性风格的参考图、"
                    "把 ai_provider 换成 mock 或 off 先用现有图跑通链路、或改用 Seedream/Nano Banana API）")
        raise RuntimeError("Codex 未产出足够的六视图（至少需要 front + 1 张）" + hint +
                           ("；Codex 返回：" + reason if reason else "") +
                           "；详见 step1/ai/codex.log")
    normalized_views: list[str] = []
    try:
        from PIL import Image, ImageOps
        flips = {"left": ImageOps.mirror, "right": ImageOps.mirror, "bottom": ImageOps.flip}
        for role, fn in flips.items():
            path = found.get(role)
            if not path:
                continue
            img = Image.open(path).convert("RGBA")
            img = fn(img)
            white = Image.new("RGBA", img.size, (255, 255, 255, 255))
            white.alpha_composite(img)
            white.convert("RGB").save(path)
            normalized_views.append(role)
        if normalized_views:
            warnings.append("已把 AI 生成视图归一化到建模朝向：" + "、".join(normalized_views))
    except Exception as e:
        warnings.append(f"AI 视图朝向归一化失败（{type(e).__name__}: {e}）")

    analysis_path = ai_dir / "analysis.json"
    if analysis_path.is_file():
        try:
            raw = json.loads(analysis_path.read_text(encoding="utf-8"))
        except Exception:
            raw = {}
            warnings.append("analysis.json 解析失败，已使用兜底分析")
    else:
        raw = {}
        warnings.append("Codex 未写 analysis.json，已使用兜底分析")
    analysis = _normalize_analysis(raw, " + ".join(p.name for p in subjects.values()))
    analysis["provider"] = "codex"
    analysis["model"] = model or "(cli-default)"
    analysis["photos"] = {r: str(p) for r, p in subjects.items()}
    analysis["reference_photo"] = reference.name if reference else None
    return analysis, found, warnings


def run_step1(project_dir, settings: dict = None) -> dict:
    project_dir = Path(project_dir)
    settings = dict(settings or {})
    provider = str(settings.get("ai_provider") or "codex").strip().lower()
    if provider not in ("codex", "mock", "off"):
        provider = "codex"
    ai_dir = project_dir / "step1" / "ai"
    shutil.rmtree(ai_dir, ignore_errors=True)
    ai_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    log_lines: list[str] = []

    if provider == "off":
        kit = {"version": 1, "provider": "off", "skipped": True, "views": [],
               "analysis": {}, "generated_at": _now(),
               "note": "跳过 AI；步骤2将使用用户手动上传的视图建模"}
        (ai_dir / "kit.json").write_text(json.dumps(kit, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"ok": True, "artifacts": {"kit": "step1/ai/kit.json"},
                "stats": {"provider": "off", "views": 0, "subject": "",
                          "duration_ms": int((time.time() - t0) * 1000)},
                "warnings": ["已跳过 AI 主体解析，步骤2使用手动上传的视图"]}

    meta = _load_meta(project_dir)
    subjects, reference = _pick_sources(project_dir, meta)
    if not subjects:
        raise RuntimeError("步骤1需要原图：请先上传至少一张主体照片")
    if provider == "mock":
        analysis, found, warnings = _run_mock(project_dir, settings)
        log_lines.append(f"[{_now()}] mock 提供者：拷贝 {len(found)} 张六视图")
    else:
        analysis, found, warnings = _run_codex(project_dir, subjects, reference, settings,
                                               ai_dir, log_lines)

    normalized_views = ["left", "right", "bottom"] if provider == "codex" else []
    views = [{"role": r, "file": f"step1/ai/views/{r}.png"} for r in VIEW_ROLES if r in found]
    model_params = {
        "views_mode": "multi_view",
        "max_grid_hint": settings.get("max_grid") or 30,
        "proportions": analysis.get("proportions") or {},
        "palette_hint": [p.get("hex") for p in analysis.get("palette") or [] if isinstance(p, dict)][:12],
    }
    kit = {
        "version": 1,
        "provider": provider,
        "source_image": ", ".join(p.name for p in subjects.values()),
        "subject_photos": {r: p.name for r, p in subjects.items()},
        "reference_photo": reference.name if reference else None,
        "normalized_views": normalized_views,
        "subject": analysis.get("subject_name") or "",
        "analysis": analysis,
        "views": views,
        "model_params": model_params,
        "generated_at": _now(),
        "duration_ms": int((time.time() - t0) * 1000),
        "warnings": warnings,
    }
    (ai_dir / "analysis.json").write_text(json.dumps(analysis, ensure_ascii=False, indent=2), encoding="utf-8")
    (ai_dir / "analysis.md").write_text(
        f"# 主体分析\n\n- 主体：{analysis.get('subject_name')}\n"
        f"- 描述：{analysis.get('subject_description')}\n- 风格：{analysis.get('style')}\n"
        f"- 部件：{len(analysis.get('parts') or [])} 个\n- 说明：{analysis.get('notes')}\n",
        encoding="utf-8")
    (ai_dir / "kit.json").write_text(json.dumps(kit, ensure_ascii=False, indent=2), encoding="utf-8")
    log_lines.append(f"[{_now()}] 完成：provider={provider}，视图 {len(views)} 张，主体={kit['subject']}")
    with open(ai_dir / "codex.log", "a", encoding="utf-8") as f:
        f.write("\n" + "\n".join(log_lines) + "\n")
    stats = {
        "provider": provider,
        "views": len(views),
        "subject": kit["subject"],
        "duration_ms": int((time.time() - t0) * 1000),
        "source_image": ", ".join(p.name for p in subjects.values()),
        "subject_photos": len(subjects),
        "reference_photo": 1 if reference else 0,
    }
    artifacts = {
        "kit": "step1/ai/kit.json",
        "analysis": "step1/ai/analysis.json",
        "analysis_md": "step1/ai/analysis.md",
        "prompt": "step1/ai/prompt.txt",
        "log": "step1/ai/codex.log",
        "views": [v["file"] for v in views],
    }
    return {"ok": True, "artifacts": artifacts, "stats": stats, "warnings": warnings}
