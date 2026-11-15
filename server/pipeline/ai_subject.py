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


def _pick_source(project_dir: Path, meta: dict) -> Path | None:
    sources = meta.get("sources") or {}
    # 优先正面，其次任意已上传文件；兼容旧版 source.*
    order = ["front"] + [r for r in VIEW_ROLES if r != "front"]
    for role in order:
        entry = sources.get(role) or {}
        f = str(entry.get("file") or "")
        if f and (project_dir / f).is_file():
            return project_dir / f
    legacy = meta.get("source") or {}
    f = str(legacy.get("file") or "")
    if f and (project_dir / f).is_file():
        return project_dir / f
    for p in sorted(project_dir.glob("source.*")):
        if p.is_file():
            return p
    return None


def _split_stdout_lines(text: str) -> list[str]:
    return [ln for ln in (text or "").splitlines() if ln.strip()]


def _build_prompt(source: Path, ai_dir: Path) -> str:
    views = "\n".join(f"  {r}.png  ← {ROLE_LABEL[r]}" for r in VIEW_ROLES)
    return f"""You are preparing assets for a perler-bead (拼豆) voxel modeling pipeline.

REFERENCE IMAGE (attached): {source}
The user wants the MAIN SUBJECT in the image turned into a voxel 3D model. Ignore background,
UI chrome, text, watermarks, and anything that is not part of the subject (for example, if the
image contains a rabbit character, the subject is the rabbit, not the photo frame).

IMPORTANT PRIVACY/SAFETY CONSTRAINT:
Use the attached reference image ONLY to understand the subject, colors and proportions.
Do NOT pass, attach or feed the reference image into the image_gen tool. Generate all six
views as text-to-image from your written description (an original simplified character design
inspired by the subject), not as an edit of the reference image. This is required for the
pipeline to stay within image generation safety policy.

STEP A — UNDERSTAND
Analyze the reference image and identify the main subject. Write a structured JSON analysis with:
- subject_name, subject_description (Chinese OK), style
- palette: list of {{role, hex, where}} for the main colors actually used by the subject
- parts: list of {{name, description, approximate_size, color}} (ears/head/body/arms/legs/tail/...)
- proportions: {{height_to_width, depth_to_width, head_ratio}} approximate
- asymmetry: anything that differs between left and right
- notes: what is NOT visible in the reference and must be inferred (e.g. the back side)

STEP B — GENERATE SIX CONSISTENT ORTHOGRAPHIC VIEWS
Generate exactly SIX images of the SAME character, one image per view:
{views}
Requirements for every view:
- the same character, same colors/patterns/proportions in all six views;
- orthographic / no perspective, full body, centered, plain pure white background;
- no shadows, no text, no watermark, no extra objects, no frame;
- clean flat 2D game-art / chibi style with a simple readable silhouette, suitable for pixelization;
- keep the character design from the reference image; infer unseen sides plausibly from the design.
Use your built-in image_gen tool with text-to-image (no reference image input). Call it once per
view (six separate calls). Request 1024x1024 square. If any generation is refused by a safety
check, rephrase the prompt to be more neutral and generic (e.g. "a cute cartoon animal mascot
character, flat colors, white background") while keeping the same colors/proportions, and retry;
do not give up on a view while retries remain. Never include real people, logos, brands or
copyrighted characters in the prompt.
After each generation, copy the resulting PNG to exactly:
  {ai_dir}/views/{'{role}'}.png   (create views/ first; one file per role above)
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
        "source_image": "mock",
        "provider": "mock",
    }
    return analysis, found, []


def _run_codex(project_dir: Path, source: Path, settings: dict,
               ai_dir: Path, log_lines: list[str]) -> tuple[dict, dict, list[str]]:
    cli = str(settings.get("ai_cli") or CODEX_DEFAULT)
    if not Path(cli).is_file():
        # 兼容 PATH 上的 codex
        cli = shutil.which("codex") or cli
    if not Path(cli).is_file():
        raise RuntimeError(
            "未找到 Codex CLI。请安装/确认 ChatGPT.app（自带 "
            f"Contents/Resources/codex-cli/bin/codex）或设置 settings.ai_cli。当前：{cli}")
    timeout = int(settings.get("ai_timeout") or 1200)
    ai_dir = ai_dir
    views_dir = ai_dir / "views"
    views_dir.mkdir(parents=True, exist_ok=True)
    prompt = _build_prompt(source, ai_dir)
    (ai_dir / "prompt.txt").write_text(prompt, encoding="utf-8")
    cmd = [cli, "exec", "--enable", "image_generation", "--skip-git-repo-check",
           "--sandbox", "workspace-write", "-i", str(source), "--", prompt]
    log_lines.append(f"[{_now()}] 调用 Codex CLI：{cli} exec --enable image_generation ...")
    log_lines.append(f"[{_now()}] 参考图：{source}；超时 {timeout}s；工作目录：{ai_dir}")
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
    analysis = _normalize_analysis(raw, source.name)
    analysis["provider"] = "codex"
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
    source = _pick_source(project_dir, meta)
    if source is None:
        raise RuntimeError("步骤1需要原图：请先上传至少一张图片")
    if provider == "mock":
        analysis, found, warnings = _run_mock(project_dir, settings)
        log_lines.append(f"[{_now()}] mock 提供者：拷贝 {len(found)} 张六视图")
    else:
        analysis, found, warnings = _run_codex(project_dir, source, settings, ai_dir, log_lines)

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
        "source_image": source.name,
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
        "source_image": source.name,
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
