/**
 * BeadVoxel 工作台 · 纯数据逻辑（core）
 *
 * 这里只放「不依赖 DOM / three.js」的函数，便于用 node 直接单测。
 * 数据结构以 CONTRACT.md 为准：
 *  - 步骤 1 产物 model.json：3.4
 *  - 步骤 2 产物 parts.json / exploded.json：3.5 / 3.6
 *  - 步骤 3 产物 sequence.json：3.5b；步骤 4/5 产物 layout.json / legend.json。
 *
 * 渲染坐标约定（与数据坐标的映射，全局唯一）：
 *   数据 (x, y, z)：x 右、y 前→后（深度）、z 上
 *   渲染 (rx, ry, rz)：rx = x, ry = z（three 的 Y 轴向上）, rz = y
 * 于是「正视」= 从渲染 -Z 方向看。
 */

/** 上传视图角色：三视图用 front/right/top；任意传图模式用六方向（CONTRACT §3.2b）。 */
export const SOURCE_ROLES = [
  {
    role: 'front',
    label: '正面原图',
    short: '正面',
    required: false,
    orientation: '左→右 = -X→+X · 上→下 = +Z→-Z',
    tip: '决定 W×H 与正面颜色',
    suggestion: 'width',
  },
  {
    role: 'back',
    label: '背面原图',
    short: '背面',
    required: false,
    orientation: '左→右 = +X→-X（镜像） · 上→下 = +Z→-Z',
    tip: '决定背面颜色，纵深取 y 最大',
    suggestion: 'width',
  },
  {
    role: 'left',
    label: '左视图',
    short: '左视',
    required: false,
    orientation: '左 = 后脑 · 右 = 前脸 · 上→下 = +Z→-Z',
    tip: '决定深度 D（左=后脑）',
    suggestion: 'height',
  },
  {
    role: 'right',
    label: '右视图',
    short: '右视',
    required: false,
    orientation: '左 = 前脸 · 右 = 后脑 · 上→下 = +Z→-Z',
    tip: '决定深度 D（右=后脑）',
    suggestion: 'height',
  },
  {
    role: 'top',
    label: '俯视图',
    short: '俯视',
    required: false,
    orientation: '上 = 后脑 · 下 = 前脸 · 左→右 = -X→+X',
    tip: '决定深度 D（上=后脑）',
    suggestion: 'width',
  },
  {
    role: 'bottom',
    label: '仰视图',
    short: '仰视',
    required: false,
    orientation: '上 = 前脸 · 下 = 后脑 · 左→右 = -X→+X',
    tip: '决定深度 D（上=前脸）',
    suggestion: 'width',
  },
];

/** 三视图模式/任意传图模式的角色集合与顺序。 */
export const THREE_VIEW_ROLES = ['front', 'right', 'top'];
export const MULTI_VIEW_ROLES = ['front', 'back', 'left', 'right', 'top', 'bottom'];
export const MULTI_VIEW_MAX = 6;

export function sourceRoleLabel(role) {
  const meta = SOURCE_ROLES.find((item) => item.role === role);
  return meta ? meta.short : role || '—';
}

/** 当前上传模式：multi_view（任意传图）或 three_view（三视图，含 auto/single）。 */
export function uploadModeOf(settings) {
  return settings && settings.views_mode === 'multi_view' ? 'multi_view' : 'three_view';
}

export const SOURCE_ROLE_MAP = Object.fromEntries(SOURCE_ROLES.map((r) => [r.role, r]));

/** 六个步骤（CONTRACT：步骤① AI 主体解析）。 */
export const STEPS = [
  {
    n: 1,
    title: 'AI 主体解析 · 六视图',
    short: 'AI 解析',
    sub: 'Codex 识别主体 · 生成正/背/左/右/俯/仰',
    desc: '调用 Codex 识别角色主体、拆解部件/配色/比例并生成六视图；耗时约 2–8 分钟，也可跳过 AI 手动传图。',
  },
  {
    n: 2,
    title: '3D 立体建模',
    short: '3D 建模',
    sub: 'AI 六视图优先 · 整数体素 · 可旋转',
    desc: '优先消费步骤① 的 AI 六视图（或手动上传视图）生成整数体素 3D 模型，可旋转缩放预览并导出 .vox。',
  },
  {
    n: 3,
    title: '拆件 · 爆炸图',
    short: '拆件',
    sub: '盒式壳体 · 互锁件 · 多方向爆炸',
    desc: '盒式壳体拆解：挖空中空，六面主板 + 锁条/卡子/封边/键互锁，三维多方向爆炸预览装配顺序。',
  },
  {
    n: 4,
    title: '拼接顺序图',
    short: '顺序',
    sub: '先拼哪个 · 插入方向 · 物理不可穿透',
    desc: '按物理不可穿透的反向拆卸法计算装配顺序：每一步装入哪些件、从哪个方向插入、已装进度。',
  },
  {
    n: 5,
    title: '零件排版图',
    short: '排版',
    sub: '单页 PDF · 货架装箱 · 100% 打印',
    desc: '把所有零件排在一张纸上，标注件号、尺寸、孔位与每格色号。',
  },
  {
    n: 6,
    title: '标准拼豆总图',
    short: '总图',
    sub: '三视图 · 爆炸 · 摆豆区 · 色号用量',
    desc: '成品三视图 + 爆炸装配 + 二维摆豆区 + 颜色用量表，单页 PDF 出图。',
  },
];

export const STEP_BY_N = Object.fromEntries(STEPS.map((s) => [s.n, s]));

/** 与 CONTRACT.md 3.2 完全一致的默认设置（仅作为显示兜底，实际以后端返回为准）。 */
export const DEFAULT_SETTINGS = {
  max_grid: 29,
  depth: 4,
  relief: 0.6,
  mode: 'relief',
  max_colors: 24,
  merge_delta: 12.0,
  bg_mode: 'auto',
  bg_tolerance: 28,
  bead_mm: 5.0,
  board_cols: 29,
  board_rows: 29,
  paper: 'A3',
  paper_orientation: 'landscape',
  dpi: 300,
  pin_count: 'auto',
  render_engine: 'builtin',
  trim: true,
  views_mode: 'auto',
  right_flip: false,
  top_flip: false,
  ai_provider: 'codex',
};

/** 每步前置步骤（步骤 1 无前置，但需要已上传原图）：3←2，4←3，5←4。 */
export const PREREQ = { 1: null, 2: 1, 3: 2, 4: 3, 5: 4, 6: 5 };

/** 契约里 step1..4 的 artifacts key 约定（后端没给 artifacts 时的兜底路径）。 */
export const DEFAULT_ARTIFACTS = {
  1: {
    kit: 'step1/ai/kit.json',
    analysis: 'step1/ai/analysis.json',
    analysis_md: 'step1/ai/analysis.md',
    prompt: 'step1/ai/prompt.txt',
    log: 'step1/ai/codex.log',
    views: 'step1/ai/views',
  },
  2: { model: 'step2/model.json', front: 'step2/front.png', vox: 'step2/model.vox', stats: 'step2/stats.json' },
  3: { parts: 'step3/parts.json', exploded: 'step3/exploded.json', assembled: 'step3/assembled_model.json', preview: 'step3/parts-preview.png' },
  4: { png: 'step4/sequence-sheet.png', pdf: 'step4/sequence-sheet.pdf', sequence: 'step4/sequence.json' },
  5: { png: 'step5/parts-sheet.png', pdf: 'step5/parts-sheet.pdf', layout: 'step5/layout.json' },
  6: { png: 'step6/final-sheet.png', pdf: 'step6/final-sheet.pdf', legend: 'step6/legend.json', views: 'step6/views/front.png' },
};

/**
 * 产物 key 归一化：兼容后端不同命名（如 sequence / json、layout / 路径后缀），
 * artifactsForStep 会输出规范 key，UI 统一按规范 key 读取。
 */
const ARTIFACT_ALIASES = {
  1: {
    kit: { keys: ['kit'], suffixes: ['kit.json'] },
    analysis: { keys: ['analysis'], suffixes: ['analysis.json'] },
    analysis_md: { keys: ['analysis_md'], suffixes: ['analysis.md'] },
    prompt: { keys: ['prompt'], suffixes: ['prompt.txt'] },
    log: { keys: ['log'], suffixes: ['codex.log'] },
  },
  2: {
    model: { keys: ['model'], suffixes: ['model.json'] },
    front: { keys: ['front'], suffixes: ['front.png'] },
    vox: { keys: ['vox'], suffixes: ['.vox'] },
    stats: { keys: ['stats'], suffixes: ['stats.json'] },
  },
  3: {
    parts: { keys: ['parts'], suffixes: ['parts.json'] },
    exploded: { keys: ['exploded'], suffixes: ['exploded.json'] },
    assembled: { keys: ['assembled'], suffixes: ['assembled_model.json'] },
    preview: { keys: ['preview'], suffixes: ['parts-preview.png'] },
  },
  4: {
    png: { keys: ['png'], suffixes: ['sequence-sheet.png'] },
    pdf: { keys: ['pdf'], suffixes: ['sequence-sheet.pdf'] },
    sequence: { keys: ['sequence', 'json'], suffixes: ['sequence.json'] },
  },
  5: {
    png: { keys: ['png'], suffixes: ['parts-sheet.png'] },
    pdf: { keys: ['pdf'], suffixes: ['parts-sheet.pdf'] },
    layout: { keys: ['layout'], suffixes: ['layout.json'] },
  },
  6: {
    png: { keys: ['png'], suffixes: ['final-sheet.png'] },
    pdf: { keys: ['pdf'], suffixes: ['final-sheet.pdf'] },
    legend: { keys: ['legend'], suffixes: ['legend.json'] },
  },
};

/** 下载菜单里每种产物的人类可读名。dir=true 的目录型产物不直接下载。 */
export const ARTIFACT_LABELS = {
  1: {
    kit: { label: 'AI 汇总 kit.json', ext: 'json' },
    analysis: { label: '主体分析 analysis.json', ext: 'json' },
    analysis_md: { label: '主体分析报告 analysis.md', ext: 'md' },
    prompt: { label: 'Codex 提示词 prompt.txt', ext: 'txt' },
    log: { label: 'Codex 运行日志 codex.log', ext: 'log' },
    views: { label: '六视图目录 views/', dir: true },
  },
  2: {
    model: { label: '模型数据 model.json', ext: 'json' },
    front: { label: '正视格稿 front.png', ext: 'png' },
    vox: { label: 'MagicaVoxel 模型 model.vox', ext: 'vox' },
    stats: { label: '统计 stats.json', ext: 'json' },
  },
  3: {
    parts: { label: '零件数据 parts.json', ext: 'json' },
    exploded: { label: '爆炸数据 exploded.json', ext: 'json' },
    assembled: { label: '装配体 assembled_model.json', ext: 'json' },
    preview: { label: '零件缩略预览 parts-preview.png', ext: 'png' },
  },
  4: {
    png: { label: '拼接顺序图 PNG', ext: 'png' },
    pdf: { label: '拼接顺序图 PDF（100% 打印）', ext: 'pdf' },
    sequence: { label: '顺序数据 sequence.json', ext: 'json' },
  },
  5: {
    png: { label: '零件排版图 PNG', ext: 'png' },
    pdf: { label: '零件排版图 PDF（100% 打印）', ext: 'pdf' },
    layout: { label: '排版数据 layout.json', ext: 'json' },
  },
  6: {
    png: { label: '标准总图 PNG', ext: 'png' },
    pdf: { label: '标准总图 PDF（100% 打印）', ext: 'pdf' },
    legend: { label: '色号表 legend.json', ext: 'json' },
    views: { label: '三视图目录 views/', dir: true },
  },
};

/** step4 真实产物 view_files 的视图中文名。 */
export const VIEW_FILE_LABELS = {
  front: '正视',
  right: '右视',
  top: '俯视',
  iso: '等轴图',
  exploded: '爆炸视图',
};

export const STATUS_LABELS = {
  idle: '未运行',
  running: '运行中',
  done: '成功',
  error: '失败',
};

/** 步骤2 v2 零件类型（CONTRACT §3.5a）；旧 v1 的 plate/pin 兼容保留。 */
export const PART_KIND_LABELS = {
  panel: '主板',
  tie: '锁条',
  clip: '卡子',
  edge: '封边',
  key: '键',
  plate: '平板件',
  pin: '贯穿销',
};

export const PART_KIND_ORDER = ['panel', 'tie', 'clip', 'edge', 'key', 'plate', 'pin'];
const PART_KIND_KNOWN = new Set(PART_KIND_ORDER);

export function partKindLabel(kind) {
  return PART_KIND_LABELS[kind] || (kind ? String(kind) : '零件');
}

/** 解析零件的 kind（v2 优先 part.kind，其次 exploded.kind，最后按 plane 兼容 v1）。 */
export function normalizePartKind(part, explodedEntry) {
  const candidates = [part && part.kind, explodedEntry && explodedEntry.kind];
  for (const raw of candidates) {
    if (typeof raw === 'string' && PART_KIND_KNOWN.has(raw)) return raw;
  }
  return part && part.plane === 'YROD' ? 'pin' : 'plate';
}

/** 归一化 interlocks 数组（v2：with/type/seam/teeth）；缺失返回 []。 */
export function normalizeInterlocks(raw) {
  if (!Array.isArray(raw)) return [];
  const out = [];
  for (const item of raw) {
    if (!item || typeof item !== 'object') continue;
    out.push({
      with: item.with != null ? String(item.with) : '',
      type: typeof item.type === 'string' ? item.type : '',
      seam: Number.isFinite(Number(item.seam)) ? Number(item.seam) : null,
      teeth: Number.isFinite(Number(item.teeth)) ? Number(item.teeth) : null,
    });
  }
  return out;
}

/** 归一化 insert_dir（三向整数/数字数组）；缺失返回 null。 */
export function normalizeInsertDir(raw) {
  if (!Array.isArray(raw) || raw.length !== 3) return null;
  const dir = raw.map((v) => (Number.isFinite(Number(v)) ? Number(v) : 0));
  return dir.some((v) => v !== 0) ? dir : null;
}

/**
 * 解析 parts.json 顶层 decomp（v2 盒式壳体统计）。
 * 缺失（v1 数据）返回 null，前端据此优雅降级。
 */
export function decompInfo(partsDoc) {
  const raw = partsDoc && partsDoc.decomp;
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const keys = ['hollow_removed', 'shell_beads', 'panels', 'ties', 'clips', 'edges', 'keys', 'interlock_edges'];
  const out = { mode: typeof raw.mode === 'string' && raw.mode ? raw.mode : 'box_shell', hasCounts: false };
  for (const key of keys) {
    const n = Number(raw[key]);
    out[key] = Number.isFinite(n) && n >= 0 ? Math.round(n) : null;
    if (out[key] != null) out.hasCounts = true;
  }
  if (!out.hasCounts) return null;
  const total = ['panels', 'ties', 'clips', 'edges', 'keys'].reduce((sum, key) => sum + (out[key] || 0), 0);
  out.total_parts = total > 0 ? total : null;
  return out;
}

/**
 * 前端自检：按 interlocks 建互锁图，验证所有零件连通（v2 契约要求 ≥2 件不允许孤立件）。
 * parts: buildExplodeParts 结果。
 * 返回 {parts, edges, connected, isolated:[id], missingRefs:[with]}
 */
export function checkInterlockGraph(parts) {
  const list = Array.isArray(parts) ? parts : [];
  const ids = list.map((p) => p && p.id).filter((id) => id != null);
  const idSet = new Set(ids);
  const adjacency = new Map(ids.map((id) => [id, new Set()]));
  const edgeSet = new Set();
  const missingRefs = new Set();
  for (const part of list) {
    if (!part || part.id == null) continue;
    for (const link of part.interlocks || []) {
      const other = link && link.with;
      if (!other || other === part.id) continue;
      if (!idSet.has(other)) {
        missingRefs.add(other);
        continue;
      }
      const key = [String(part.id), String(other)].sort().join('|');
      if (edgeSet.has(key)) continue;
      edgeSet.add(key);
      adjacency.get(part.id).add(other);
      adjacency.get(other).add(part.id);
    }
  }
  const isolated = [];
  let connected = true;
  if (ids.length > 1) {
    const start = ids[0];
    const seen = new Set([start]);
    const queue = [start];
    while (queue.length) {
      const current = queue.shift();
      for (const next of adjacency.get(current) || []) {
        if (!seen.has(next)) {
          seen.add(next);
          queue.push(next);
        }
      }
    }
    for (const id of ids) if (!seen.has(id)) isolated.push(id);
    connected = isolated.length === 0;
  }
  return { parts: ids.length, edges: edgeSet.size, connected, isolated, missingRefs: [...missingRefs] };
}

/** 统计 buildExplodeParts 结果里的 kind 数量（decomp 缺失时兜底）。 */
export function countPartKinds(parts) {
  const counts = { total: 0 };
  for (const part of Array.isArray(parts) ? parts : []) {
    const kind = part && part.kind ? part.kind : 'plate';
    counts[kind] = (counts[kind] || 0) + 1;
    counts.total += 1;
  }
  return counts;
}

/* ------------------------------------------------------------------ */
/* 通用小工具                                                          */
/* ------------------------------------------------------------------ */

export function clamp(v, min, max) {
  const n = Number(v);
  if (!Number.isFinite(n)) return min;
  return Math.min(max, Math.max(min, n));
}

/** 整数千分位，避免依赖宿主 locale（node / 浏览器结果一致）。 */
export function formatNumber(v) {
  const n = Number(v);
  if (!Number.isFinite(n)) return '—';
  const sign = n < 0 ? '-' : '';
  const s = String(Math.abs(Math.trunc(n)));
  return sign + s.replace(/\B(?=(\d{3})+(?!\d))/g, ',');
}

export function formatDuration(ms) {
  if (ms == null || ms === '') return '—';
  const n = Number(ms);
  if (!Number.isFinite(n) || n < 0) return '—';
  if (n < 1000) return `${Math.round(n)} ms`;
  if (n < 60_000) return `${(n / 1000).toFixed(1)} s`;
  const m = Math.floor(n / 60_000);
  const s = Math.round((n % 60_000) / 1000);
  return `${m} 分 ${s} 秒`;
}

export function normalizeStatus(status) {
  return status === 'running' || status === 'done' || status === 'error' ? status : 'idle';
}

export function safeJsonParse(text) {
  if (typeof text !== 'string' || text.trim() === '') return { ok: false, value: null, error: '内容为空' };
  try {
    return { ok: true, value: JSON.parse(text), error: null };
  } catch (err) {
    return { ok: false, value: null, error: err && err.message ? err.message : 'JSON 解析失败' };
  }
}

/* ------------------------------------------------------------------ */
/* 步骤状态 / 门禁                                                      */
/* ------------------------------------------------------------------ */

/** 读取某步状态对象（永远返回结构化结果，不抛错）。 */
export function getStep(meta, n) {
  const raw = meta && meta.steps && meta.steps[String(n)];
  const step = raw && typeof raw === 'object' ? raw : {};
  return {
    n,
    status: normalizeStatus(step.status),
    error: step.error || null,
    duration_ms: Number.isFinite(step.duration_ms) ? step.duration_ms : null,
    artifacts: step.artifacts && typeof step.artifacts === 'object' ? step.artifacts : {},
    stats: step.stats && typeof step.stats === 'object' ? step.stats : {},
    warnings: Array.isArray(step.warnings) ? step.warnings : [],
    started_at: step.started_at || null,
    finished_at: step.finished_at || null,
  };
}

export function getStatus(meta, n) {
  return getStep(meta, n).status;
}

/**
 * 归一化项目三视图来源（兼容旧项目：只有 meta.source 时视为 front）。
 * 返回 {front?:{file,w,h,...}, right?, top?}
 */
export function projectSources(meta) {
  const out = {};
  if (!meta) return out;
  const sources = meta.sources && typeof meta.sources === 'object' ? meta.sources : {};
  for (const role of MULTI_VIEW_ROLES) {
    const entry = sources[role];
    if (entry && entry.file) out[role] = entry;
  }
  if (!out.front && meta.source && meta.source.file) out.front = meta.source;
  return out;
}

/**
 * 根据「已上传视图 + settings.views_mode」推断下一次步骤1 的建模模式（仅是预告，
 * 实际以 model.modeling 为准）。
 * intended: 'none' | 'single' | 'three_view' | 'three_view_missing'（强制三视图但缺右/俯视）
 */
/** auto 模式下后端会自动切多视图的条件：出现 back/left/bottom 或 ≥4 个视图。 */
export function autoMultiView(sources) {
  const views = MULTI_VIEW_ROLES.filter((role) => sources && sources[role]);
  return views.some((role) => role === 'back' || role === 'left' || role === 'bottom') || views.length >= 4;
}

export function sourceModeHint(meta, settings) {
  const sources = projectSources(meta);
  const views = MULTI_VIEW_ROLES.filter((role) => Boolean(sources[role]));
  const hasFront = views.includes('front');
  const hasSide = views.includes('right') || views.includes('top');
  const viewsMode = settings && typeof settings.views_mode === 'string' ? settings.views_mode : 'auto';
  const uploadMode = uploadModeOf(settings);
  let intended = 'none';
  if (uploadMode === 'multi_view') {
    // 任意传图：至少 1 张可运行；≥2 张走多视图重建
    if (views.length === 0) intended = 'none';
    else if (views.length >= 2) intended = 'multi_view';
    else intended = 'multi_view_single';
  } else if (views.length > 0) {
    if (viewsMode === 'single') intended = hasFront ? 'single' : 'none';
    else if (viewsMode === 'three_view') intended = hasFront ? (hasSide ? 'three_view' : 'three_view_missing') : 'none';
    else if (autoMultiView(sources)) intended = 'multi_view';
    else intended = hasFront ? (hasSide ? 'three_view' : 'single') : 'none';
  }
  return {
    sources,
    views,
    viewCount: views.length,
    intended,
    hasFront,
    hasSide,
    viewsMode,
    uploadMode,
  };
}

/**
 * 原图卡片「实际建模」行的展示状态（纯函数，便于状态错乱回归）。
 * modelLoad: 'idle' | 'loading' | 'loaded' | 'error'
 * 返回 {kind, info}：
 *   actual   已拿到 model.modeling
 *   idle     步骤1 未完成
 *   loading  步骤1 已完成但模型还在加载
 *   unloaded 步骤1 已完成但模型信息尚未加载（如深链直达步骤3/4）
 *   legacy   模型已加载但没有 modeling 字段（旧版产物）
 *   error    模型加载失败
 */
export function modelingDisplayState({ model, modelLoad, step1Done }) {
  const info = modelingInfo(model);
  if (info) return { kind: 'actual', info };
  if (!step1Done) return { kind: 'idle', info: null };
  if (modelLoad === 'loading') return { kind: 'loading', info: null };
  if (modelLoad === 'error') return { kind: 'error', info: null };
  if (modelLoad === 'loaded') return { kind: 'legacy', info: null };
  return { kind: 'unloaded', info: null };
}

/** 推定视图（inferred_views）中文标签；未来新增取值时在此扩展。 */
export const INFERRED_VIEW_LABELS = {
  left_from_right: '左视←右视',
};

export function inferredViewLabel(value) {
  return INFERRED_VIEW_LABELS[value] || String(value || '');
}

/** 归一化 model.modeling（旧产物可能没有该字段，返回 null）。 */
export function modelingInfo(model) {
  const raw = model && model.modeling;
  if (!raw || typeof raw !== 'object') return null;
  const mode =
    raw.mode === 'three_view' || raw.mode === 'multi_view' || raw.mode === 'single' || raw.mode === 'partwise'
      ? raw.mode : null;
  if (!mode) return null;
  const validViews = Array.isArray(raw.views) ? raw.views.filter((v) => MULTI_VIEW_ROLES.includes(v)) : [];
  const grid = raw.grid && typeof raw.grid === 'object' ? raw.grid : null;
  const inferredViews = Array.isArray(raw.inferred_views)
    ? raw.inferred_views.filter((value) => typeof value === 'string' && value)
    : [];
  return {
    mode,
    views: validViews,
    inferredViews,
    grid: grid
      ? {
          w: Number.isFinite(Number(grid.w)) ? Number(grid.w) : null,
          h: Number.isFinite(Number(grid.h)) ? Number(grid.h) : null,
          d: Number.isFinite(Number(grid.d)) ? Number(grid.d) : null,
        }
      : null,
  };
}

/**
 * 某步是否能运行。返回 {ok, reason, missingStep}。
 * 门禁规则见 CONTRACT.md 3.1：step2←step1，step3←step2，step4←step2。
 */
export function stepGate(meta, n) {
  if (!meta) return { ok: false, reason: '尚未创建项目，请先上传原图', missingStep: null };
  const prereq = PREREQ[n];
  if (prereq == null) {
    // 步骤①：至少 1 张上传原图（AI 解析输入；off 模式则回退手动视图）
    if (Object.keys(projectSources(meta)).length === 0) {
      return { ok: false, reason: '请先上传至少 1 张原图（步骤① AI 解析输入）', missingStep: null };
    }
    return { ok: true, reason: '', missingStep: null };
  }
  const pre = getStep(meta, prereq);
  if (pre.status !== 'done') {
    const preStep = STEP_BY_N[prereq];
    return {
      ok: false,
      reason: `需要先完成步骤 ${prereq}（${preStep ? preStep.title : ''}）`,
      missingStep: prereq,
    };
  }
  return { ok: true, reason: '', missingStep: null };
}

export function runAllGate(meta) {
  if (!meta) return { ok: false, reason: '尚未创建项目，请先上传原图', missingStep: null };
  const sources = projectSources(meta);
  if (Object.keys(sources).length === 0) {
    return { ok: false, reason: '请先上传至少 1 张原图（步骤① AI 解析输入）', missingStep: null };
  }
  return { ok: true, reason: '', missingStep: null };
}

/** 第一个未完成的步骤（全部完成时返回 1）。 */
export function firstIncompleteStep(meta) {
  if (meta) {
    for (const s of STEPS) {
      if (getStatus(meta, s.n) !== 'done') return s.n;
    }
  }
  return 1;
}

/** 下游已完成的步骤（用于提示“上游已重跑，下游可能过时”）。 */
export function doneDownstreamSteps(meta, n) {
  const out = [];
  for (const step of STEPS) {
    if (step.n > n && getStatus(meta, step.n) === 'done') out.push(step.n);
  }
  return out;
}

/** 每步状态徽标文案与色调。 */
export function badgeOf(status) {
  const s = normalizeStatus(status);
  return { status: s, label: STATUS_LABELS[s], tone: s };
}

/* ------------------------------------------------------------------ */
/* 色号表                                                              */
/* ------------------------------------------------------------------ */

export function normalizeHex(raw) {
  if (typeof raw !== 'string') return null;
  const s = raw.trim().replace(/^['"]|['"]$/g, '');
  const m = /^#?([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/.exec(s);
  if (!m) return null;
  let hex = m[1].toUpperCase();
  if (hex.length === 3) hex = hex.split('').map((c) => c + c).join('');
  return `#${hex}`;
}

function isPaletteHeader(cells) {
  const first = String(cells[0] || '').toLowerCase();
  const second = String(cells[1] || '').toLowerCase();
  const headWords = ['code', '色号', '编号', 'symbol'];
  const hexWords = ['hex', 'color', 'colour', '颜色', '色值'];
  return headWords.includes(first) && (hexWords.includes(second) || second === '');
}

/**
 * 解析用户粘贴/导入的色号表。
 * 支持：
 *   A1,#FFF4AC
 *   A1 #FFF4AC
 *   code,hex 表头 + CSV（多余列忽略，全角逗号/分号也行）
 * 返回 {colors:[{code,hex}], errors:[], warnings:[], total}
 */
export function parsePaletteText(text) {
  const colors = [];
  const errors = [];
  const warnings = [];
  const seen = new Set();
  const lines = String(text == null ? '' : text)
    .replace(/^\uFEFF/, '')
    .split(/\r?\n/);
  lines.forEach((rawLine, idx) => {
    const lineNo = idx + 1;
    const line = rawLine
      .replace(/[，]/g, ',')
      .replace(/[；]/g, ';')
      .replace(/\t/g, ',')
      .trim();
    if (line === '') return;
    if (line.startsWith('#') || line.startsWith('//')) return;
    const cells = line.split(/[;,]+|\s{2,}/).map((c) => c.trim()).filter((c) => c !== '');
    const fallbackCells = cells.length >= 2 ? cells : line.split(/\s+/).filter(Boolean);
    const parts = fallbackCells.length >= 2 ? fallbackCells : cells;
    if (parts.length < 2) {
      errors.push(`第 ${lineNo} 行：需要「色号,HEX」两列（${rawLine.trim()}）`);
      return;
    }
    if (isPaletteHeader(parts)) return;
    const code = parts[0].replace(/^['"]|['"]$/g, '').trim();
    const hex = normalizeHex(parts[1]);
    if (!code) {
      errors.push(`第 ${lineNo} 行：色号为空`);
      return;
    }
    if (!hex) {
      errors.push(`第 ${lineNo} 行：HEX 不合法（${parts[1]}）`);
      return;
    }
    if (seen.has(code)) {
      warnings.push(`第 ${lineNo} 行：色号 ${code} 重复，已跳过`);
      return;
    }
    seen.add(code);
    colors.push({ code, hex });
  });
  if (colors.length === 0) {
    errors.push('未解析到有效色号，示例：A1,#FFF4AC');
  } else if (colors.length < 2) {
    warnings.push('只解析到 1 个色号，量化结果会只有一种颜色');
  }
  return { colors, errors, warnings, total: colors.length };
}

/** 色号表统一结构（后端 /api/palettes/mard291 与项目 palette.json 同构）。 */
export function normalizePalette(raw) {
  const palette = raw && typeof raw === 'object' ? raw : {};
  const colors = Array.isArray(palette.colors) ? palette.colors : [];
  return {
    name: typeof palette.name === 'string' && palette.name ? palette.name : '未命名色号表',
    source: typeof palette.source === 'string' ? palette.source : '',
    colors: colors
      .map((c) => ({
        code: c && c.code != null ? String(c.code) : '',
        hex: c ? normalizeHex(c.hex) : null,
        rgb: c && Array.isArray(c.rgb) ? c.rgb : null,
      }))
      .filter((c) => c.code && c.hex),
  };
}

/* ------------------------------------------------------------------ */
/* 步骤 1：model.json → three.js 实例数据                              */
/* ------------------------------------------------------------------ */

/** 数据坐标 → 渲染坐标（格心）。 */
export function dataToRender(x, y, z) {
  return [x + 0.5, z + 0.5, y + 0.5];
}

/** 数据偏移 [dx,dy,dz] → 渲染偏移 [dx,dz,dy]（爆炸图只改显示位移）。 */
export function dataOffsetToRender(offset) {
  const [dx, dy, dz] = Array.isArray(offset) ? offset : [0, 0, 0];
  return [Number(dx) || 0, Number(dz) || 0, Number(dy) || 0];
}

/**
 * 把 model.json 转成渲染实例。
 * 返回 {voxels:[{x,y,z,hex,p}], bounds:{min,max}, skipped, warnings}
 * x/y/z 是渲染坐标（格心，three 坐标系）。
 */
export function buildVoxelScene(model) {
  const warnings = [];
  const voxels = [];
  let skipped = 0;
  if (!model || !Array.isArray(model.voxels)) {
    return { voxels, bounds: null, skipped, warnings: ['模型数据为空或缺少 voxels'] };
  }
  const palette = Array.isArray(model.palette) ? model.palette : [];
  const size = model.size || {};
  const maxX = Number.isInteger(size.w) ? size.w - 1 : Infinity;
  const maxY = Number.isInteger(size.d) ? size.d - 1 : Infinity;
  const maxZ = Number.isInteger(size.h) ? size.h - 1 : Infinity;
  let outside = 0;
  for (const item of model.voxels) {
    if (!Array.isArray(item) || item.length < 4) {
      skipped += 1;
      continue;
    }
    const [x, y, z, p] = item;
    if (!Number.isInteger(x) || !Number.isInteger(y) || !Number.isInteger(z)) {
      skipped += 1;
      continue;
    }
    if (x < 0 || y < 0 || z < 0 || x > maxX || y > maxY || z > maxZ) outside += 1;
    const entry = palette[p];
    const hex = entry && normalizeHex(entry.hex);
    if (!hex) skipped += 1;
    const [rx, ry, rz] = dataToRender(x, y, z);
    voxels.push({ x: rx, y: ry, z: rz, hex: hex || '#B0B4BC', p, ix: x, iy: y, iz: z });
  }
  if (outside) warnings.push(`有 ${outside} 个体素超出模型尺寸声明`);
  if (skipped) warnings.push(`有 ${skipped} 个体素无法渲染（索引或调色板异常）`);
  let bounds = null;
  if (voxels.length) {
    // 用显式循环求包围盒：体素数量可达数万，避免 Math.min(...arr) 的大参数展开
    let minX = Infinity;
    let minY = Infinity;
    let minZ = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    let maxZ = -Infinity;
    for (const v of voxels) {
      if (v.x < minX) minX = v.x;
      if (v.y < minY) minY = v.y;
      if (v.z < minZ) minZ = v.z;
      if (v.x > maxX) maxX = v.x;
      if (v.y > maxY) maxY = v.y;
      if (v.z > maxZ) maxZ = v.z;
    }
    bounds = {
      min: [minX - 0.5, minY - 0.5, minZ - 0.5],
      max: [maxX + 0.5, maxY + 0.5, maxZ + 0.5],
    };
  }
  return { voxels, bounds, skipped, warnings };
}

/* ------------------------------------------------------------------ */
/* 步骤 2：parts.json / exploded.json                                  */
/* ------------------------------------------------------------------ */

/**
 * 解析零件的调色板映射。
 * parts.json 里 grid 的数值可能是：
 *   a) part.localPalette 的局部下标（契约语义，优先）
 *   b) 全局 palette 的下标（某些实现）
 * 这里做启发式判定：先看局部下标是否完整 + 逐色数量是否吻合，再看全局是否吻合，
 * 最后按「下标是否越界局部表」兜底。返回 {mode, palette, warnings}，
 * palette 是「grid 数值 → {code,hex}」的数组。
 */
export function resolvePartPalette(part, modelPalette) {
  const local = Array.isArray(part && part.localPalette) ? part.localPalette : [];
  const globalPalette = Array.isArray(modelPalette) ? modelPalette : [];
  const warnings = [];
  const grid = Array.isArray(part && part.grid) ? part.grid : [];
  const toEntry = (e) => {
    if (!e) return null;
    const hex = normalizeHex(e.hex);
    return hex ? { code: e.code != null ? String(e.code) : '', hex } : null;
  };
  const localPalette = local.map(toEntry);
  const globalEntries = globalPalette.map(toEntry);

  // grid 直方图 & 最大下标
  const hist = new Map();
  let maxIdx = -1;
  for (const row of grid) {
    if (!Array.isArray(row)) continue;
    for (const v of row) {
      if (typeof v !== 'number' || v < 0 || !Number.isInteger(v)) continue;
      hist.set(v, (hist.get(v) || 0) + 1);
      if (v > maxIdx) maxIdx = v;
    }
  }

  // 后端实现（server/pipeline/parts_build.py）在 localPalette 里给出 p = 全局调色板下标，
  // 且 grid 存的是全局下标。有 p 时直接按 p 建映射，避免「局部表顺序」误判颜色。
  const hasGlobalP = local.length > 0 && local.every((e) => e && Number.isInteger(e.p) && e.p >= 0);
  if (hasGlobalP) {
    let maxP = -1;
    const mapped = [];
    for (const entry of local) {
      const idx = entry.p;
      mapped[idx] = toEntry(entry);
      if (idx > maxP) maxP = idx;
    }
    let palette;
    if (globalEntries.some((e) => e !== null) && maxP < globalEntries.length) {
      palette = globalEntries;
    } else {
      palette = [];
      for (let i = 0; i <= maxP; i += 1) palette[i] = mapped[i] || null;
    }
    return { mode: 'global', palette, warnings: [] };
  }

  const candidateLocal = localPalette.some((e) => e !== null) && maxIdx < localPalette.length;
  const candidateGlobal = globalEntries.some((e) => e !== null) && maxIdx < globalEntries.length;

  // 数量交叉校验：localPalette 逐项 count 是否等于 grid 直方图
  const localHasCounts = local.length > 0 && local.every((e) => e && typeof e.count === 'number');
  const localCountsMatch =
    localHasCounts &&
    local.every((e, i) => e.count === (hist.get(i) || 0)) &&
    [...hist.keys()].every((i) => i < local.length);
  // 全局校验：把 grid 下标按全局调色板映射后，逐色数量是否与 localPalette 的 code/count 吻合
  const globalCountsMatch =
    localHasCounts &&
    globalEntries.length > 0 &&
    [...hist.entries()].every(([i, c]) => globalEntries[i] && local[i] && globalEntries[i].code === local[i].code && c === local[i].count) &&
    local.length === hist.size;

  let mode;
  if (!candidateLocal && !candidateGlobal) {
    mode = 'fallback';
    warnings.push('grid 下标无法映射到调色板，颜色将使用占位灰');
  } else if (candidateLocal && candidateGlobal) {
    if (localHasCounts && !localCountsMatch && globalCountsMatch) {
      mode = 'global';
      warnings.push('按全局调色板解析零件颜色（localPalette 计数与局部下标不吻合）');
    } else {
      mode = 'local';
      if (localHasCounts && !localCountsMatch) {
        warnings.push('localPalette 的逐色数量与 grid 不一致（仍按局部下标渲染）');
      }
    }
  } else if (candidateLocal) {
    mode = 'local';
    if (localHasCounts && !localCountsMatch) {
      warnings.push('localPalette 的逐色数量与 grid 不一致（仍按局部下标渲染）');
    }
  } else {
    mode = 'global';
    warnings.push('grid 下标超出 localPalette，按全局调色板解析');
  }

  const palette = mode === 'global' ? globalEntries : mode === 'local' ? localPalette : [];
  return { mode, palette, warnings };
}

/** 零件 grid → 装配世界整数坐标 [{x,y,z,idx}]。 */
export function partVoxels(part) {
  const grid = Array.isArray(part && part.grid) ? part.grid : [];
  const plane = (part && part.plane) || 'XZ';
  const origin = Array.isArray(part && part.origin) ? part.origin : [0, 0, 0];
  const x0 = Number.isInteger(origin[0]) ? origin[0] : 0;
  const y0 = Number.isInteger(origin[1]) ? origin[1] : 0;
  const z0 = Number.isInteger(origin[2]) ? origin[2] : 0;
  const out = [];
  grid.forEach((row, r) => {
    if (!Array.isArray(row)) return;
    row.forEach((v, c) => {
      if (typeof v !== 'number' || v < 0) return;
      let x;
      let y;
      let z;
      switch (plane) {
        case 'YROD':
          // 销：1×1×D。兼容 grid 横向（1 行 D 列）与纵向（D 行 1 列）两种写法。
          x = x0;
          z = z0;
          y = y0 + (grid.length === 1 ? c : r);
          break;
        case 'YZ':
          x = x0;
          y = y0 + c;
          z = z0 - r;
          break;
        case 'XY':
          x = x0 + c;
          y = y0 + r;
          z = z0;
          break;
        case 'XZ':
        default:
          x = x0 + c;
          y = y0;
          z = z0 - r;
          break;
      }
      out.push({ x, y, z, idx: v });
    });
  });
  return out;
}

/** 整数体素集合的包围盒（数据坐标，单位=格）。 */
export function voxelBounds(voxels) {
  if (!Array.isArray(voxels) || voxels.length === 0) return null;
  let minX = Infinity;
  let minY = Infinity;
  let minZ = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  let maxZ = -Infinity;
  for (const v of voxels) {
    if (v.x < minX) minX = v.x;
    if (v.y < minY) minY = v.y;
    if (v.z < minZ) minZ = v.z;
    if (v.x > maxX) maxX = v.x;
    if (v.y > maxY) maxY = v.y;
    if (v.z > maxZ) maxZ = v.z;
  }
  return { min: [minX, minY, minZ], max: [maxX, maxY, maxZ], size: [maxX - minX + 1, maxY - minY + 1, maxZ - minZ + 1] };
}

/** 爆炸偏移（数据单位，已乘系数 t）。 */
export function explodeShift(explodedDoc, partId, t = 1) {
  const list = (explodedDoc && Array.isArray(explodedDoc.parts) && explodedDoc.parts) || [];
  const entry = list.find((p) => p && p.id === partId);
  const offset = entry && Array.isArray(entry.offset) ? entry.offset : [0, 0, 0];
  const k = Number.isFinite(Number(t)) ? Number(t) : 1;
  return offset.map((v) => {
    const n = Number.isFinite(Number(v)) ? Number(v) * k : 0;
    return n === 0 ? 0 : n; // 归一化 -0，保证滑杆 0 时严格等于 [0,0,0]
  });
}

/** 拼接顺序方向（±X/±Y/±Z）中文提示。 */
export const SEQUENCE_DIR_LABELS = {
  '+X': '右（+X）',
  '-X': '左（-X）',
  '+Y': '后（+Y）',
  '-Y': '前（-Y）',
  '+Z': '上（+Z）',
  '-Z': '下（-Z）',
};

export function sequenceDirLabel(dir) {
  const key = String(dir == null ? '' : dir).trim().toUpperCase();
  return SEQUENCE_DIR_LABELS[key] || (key || '—');
}

/**
 * 归一化 step3/sequence.json（CONTRACT §3.5b）。
 * 缺失返回 null；字段容错，stages[].parts / assembled_parts 会做结构清理。
 */
/** 判断 dir_vec 是否是单位轴向整数向量（如 [0,-1,0]/[1,0,0]，三轴绝对值和=1）。 */
export function isUnitAxisVector(vec) {
  if (!Array.isArray(vec) || vec.length !== 3) return false;
  const nums = vec.map((v) => Number(v));
  if (nums.some((v) => !Number.isFinite(v) || !Number.isInteger(v))) return false;
  return Math.abs(nums[0]) + Math.abs(nums[1]) + Math.abs(nums[2]) === 1;
}

/** 归一化 sequence.validation.insertion_steps（逐件按插入方向扫掠校验结果）。 */
export function normalizeInsertionSteps(raw) {
  if (!Array.isArray(raw)) return [];
  const out = [];
  for (const item of raw) {
    if (!item || typeof item !== 'object') continue;
    out.push({
      id: item.id != null ? String(item.id) : '',
      dir: Array.isArray(item.dir) && item.dir.length === 3
        ? item.dir.map((v) => (Number.isFinite(Number(v)) ? Number(v) : 0))
        : null,
      ok: item.ok === true ? true : item.ok === false ? false : null,
      blocker: item.blocker != null ? String(item.blocker) : null,
    });
  }
  return out;
}

export function normalizeSequence(raw) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const orderRaw = Array.isArray(raw.order) ? raw.order : [];
  const order = orderRaw.map((id) => (id == null ? '' : String(id))).filter(Boolean);
  const stagesRaw = Array.isArray(raw.stages) ? raw.stages : [];
  const stages = stagesRaw.map((stage, index) => {
    const item = stage && typeof stage === 'object' ? stage : {};
    const parts = Array.isArray(item.parts)
      ? item.parts
          .filter((part) => part && typeof part === 'object')
          .map((part) => ({
            id: part.id != null ? String(part.id) : '',
            kind: typeof part.kind === 'string' ? part.kind : '',
            dir: typeof part.dir === 'string' ? part.dir : '',
            dirVec: Array.isArray(part.dir_vec) && part.dir_vec.length === 3
              ? part.dir_vec.map((v) => (Number.isFinite(Number(v)) ? Number(v) : 0))
              : null,
            text: typeof part.text === 'string' ? part.text : '',
          }))
      : [];
    const assembled = Array.isArray(item.assembled_parts)
      ? item.assembled_parts.map((id) => (id == null ? '' : String(id))).filter(Boolean)
      : [];
    const stageIndex = Number.isFinite(Number(item.index)) ? Number(item.index) : index + 1;
    return {
      index: stageIndex,
      title: typeof item.title === 'string' && item.title ? item.title : `第 ${stageIndex} 步`,
      parts,
      image: typeof item.image === 'string' ? item.image : '',
      assembledParts: assembled,
      assembledCount: assembled.length,
    };
  });
  // order 缺失时用 stages 的 parts 并集兜底
  if (!order.length) {
    const seen = new Set();
    for (const stage of stages) {
      for (const part of stage.parts) {
        if (part.id && !seen.has(part.id)) {
          seen.add(part.id);
          order.push(part.id);
        }
      }
    }
  }
  const validationRaw = raw.validation && typeof raw.validation === 'object' ? raw.validation : {};
  const boolOrNull = (value) => (value === true ? true : value === false ? false : null);
  const warnings = Array.isArray(raw.warnings) ? raw.warnings.filter((w) => typeof w === 'string') : [];
  const validationWarnings = Array.isArray(validationRaw.warnings)
    ? validationRaw.warnings.filter((w) => typeof w === 'string')
    : [];
  // dir_vec 非单位轴向时记录问题（有 dirVec 但非法才报，老数据缺失不算）
  const dirVecIssues = [];
  for (const stage of stages) {
    for (const part of stage.parts) {
      if (part.dirVec && !isUnitAxisVector(part.dirVec)) {
        dirVecIssues.push({ stage: stage.index, id: part.id, dir: part.dir, dirVec: part.dirVec });
      }
    }
  }
  return {
    feasible: boolOrNull(raw.feasible),
    principle: typeof raw.principle === 'string' ? raw.principle : '',
    order,
    stages,
    dirVecIssues,
    totalParts: order.length,
    validation: {
      orderOk: boolOrNull(validationRaw.order_ok),
      noCollision: boolOrNull(validationRaw.no_collision),
      allPartsCovered: boolOrNull(validationRaw.all_parts_covered),
      insertionSteps: normalizeInsertionSteps(validationRaw.insertion_steps),
      warnings: validationWarnings,
    },
    warnings,
  };
}

/** exploded.json 的 camera（数据坐标）→ 渲染坐标。 */
export function explodedCamera(explodedDoc) {
  const cam = explodedDoc && explodedDoc.camera;
  if (!cam || !Array.isArray(cam.target)) return null;
  const [x, y, z] = cam.target;
  const distance = Number(cam.distance);
  return {
    target: [Number(x) || 0, Number(z) || 0, Number(y) || 0],
    distance: Number.isFinite(distance) && distance > 0 ? distance : 0,
  };
}

/**
 * parts + exploded → 渲染所需的零件数组。
 * 每个零件：id/name/plane/cols/rows/qty/beads/palette/paletteMode/voxels/
 *          bounds/offset(数据单位)/order/kind/warnings
 */
export function buildExplodeParts(partsDoc, explodedDoc, model) {
  const parts = partsDoc && Array.isArray(partsDoc.parts) ? partsDoc.parts : [];
  const explodedList = explodedDoc && Array.isArray(explodedDoc.parts) ? explodedDoc.parts : [];
  const explodedMap = new Map(explodedList.map((p) => [p && p.id, p]));
  const modelPalette = model && Array.isArray(model.palette) ? model.palette : [];
  return parts.map((part, index) => {
    const resolved = resolvePartPalette(part, modelPalette);
    const voxels = partVoxels(part);
    const bounds = voxelBounds(voxels);
    const ex = explodedMap.get(part.id) || null;
    const offset = explodeShift(explodedDoc, part.id, 1);
    const qty = Number.isFinite(Number(part.qty)) && Number(part.qty) > 0 ? Number(part.qty) : 1;
    const kind = normalizePartKind(part, ex);
    const interlocks = normalizeInterlocks(part.interlocks);
    const insertDir = normalizeInsertDir(part.insert_dir) || normalizeInsertDir(ex && ex.insert_dir) || null;
    return {
      id: part.id != null ? String(part.id) : `#${index + 1}`,
      name: part.name || part.id || `零件 ${index + 1}`,
      plane: part.plane || 'XZ',
      layer: Number.isInteger(part.layer) ? part.layer : null,
      qty,
      cols: Number.isInteger(part.cols) ? part.cols : Array.isArray(part.grid) && Array.isArray(part.grid[0]) ? part.grid[0].length : 0,
      rows: Number.isInteger(part.rows) ? part.rows : Array.isArray(part.grid) ? part.grid.length : 0,
      beads: voxels.length,
      palette: resolved.palette,
      paletteMode: resolved.mode,
      paletteWarnings: resolved.warnings,
      voxels,
      bounds,
      offset,
      order: ex && Number.isFinite(Number(ex.order)) ? Number(ex.order) : Number.isFinite(Number(part.assembleOrder)) ? Number(part.assembleOrder) : index,
      kind,
      kindLabel: partKindLabel(kind),
      interlocks,
      interlockCount: interlocks.length,
      insertDir,
      holes: Array.isArray(part.holes) ? part.holes : [],
      warnings: [],
    };
  });
}

/**
 * 前端自检：所有零件（含销）的非空格数是否等于模型体素数、是否重复占格、是否越界。
 * 全部用后端返回的数据实时算，不填假数。
 */
export function checkPartsAssembly(partsDoc, model) {
  const parts = partsDoc && Array.isArray(partsDoc.parts) ? partsDoc.parts : [];
  const seen = new Map();
  const duplicates = [];
  const outside = [];
  let beads = 0;
  const size = model && model.size ? model.size : null;
  for (const part of parts) {
    const pid = part && part.id != null ? String(part.id) : '?';
    for (const v of partVoxels(part)) {
      beads += 1;
      const key = `${v.x},${v.y},${v.z}`;
      if (seen.has(key)) {
        if (duplicates.length < 50) duplicates.push({ cell: [v.x, v.y, v.z], parts: [seen.get(key), pid] });
      } else {
        seen.set(key, pid);
      }
      if (size && (v.x < 0 || v.y < 0 || v.z < 0 || v.x >= size.w || v.y >= size.d || v.z >= size.h)) {
        if (outside.length < 50) outside.push({ part: pid, cell: [v.x, v.y, v.z] });
      }
    }
  }
  const decomp = decompInfo(partsDoc);
  let expected = model
    ? Number.isFinite(Number(model.stats && model.stats.beads_total))
      ? Number(model.stats.beads_total)
      : Array.isArray(model.voxels)
        ? model.voxels.length
        : null
    : null;
  let expectedSource = 'model';
  // v2 盒式壳体挖掉中空后，零件只覆盖 shell 体素；覆盖基准改用 decomp.shell_beads
  if (decomp && decomp.shell_beads != null) {
    expected = decomp.shell_beads;
    expectedSource = 'shell';
  }
  return {
    beads,
    expected,
    expectedSource,
    hollowRemoved: decomp ? decomp.hollow_removed : null,
    decompMode: decomp ? decomp.mode : null,
    matches: expected == null ? null : beads === expected,
    duplicates,
    outside,
    partsCount: parts.length,
    uniqueCells: seen.size,
  };
}

/* ------------------------------------------------------------------ */
/* 产物 / 下载                                                         */
/* ------------------------------------------------------------------ */

/** 某步产物 map（后端没给时用契约默认路径兜底）。 */
export function artifactsForStep(meta, n) {
  const step = meta ? getStep(meta, n) : null;
  const fromServer = step && step.artifacts && Object.keys(step.artifacts).length ? step.artifacts : null;
  const raw = { ...(DEFAULT_ARTIFACTS[n] || {}), ...(fromServer || {}) };
  const aliases = ARTIFACT_ALIASES[n] || {};
  const out = { ...raw };
  const server = fromServer || {};
  const matchSuffix = (source, suffixes) => {
    for (const value of Object.values(source)) {
      if (typeof value !== 'string' || !value) continue;
      if (suffixes.some((suffix) => value.endsWith(suffix))) return value;
    }
    return '';
  };
  for (const [canonical, rule] of Object.entries(aliases)) {
    // 优先后端 artifacts 的 key，其次后端路径后缀；最后才用默认兜底路径
    let found = '';
    for (const key of rule.keys || []) {
      if (typeof server[key] === 'string' && server[key]) {
        found = server[key];
        break;
      }
    }
    if (!found) found = matchSuffix(server, rule.suffixes || []);
    if (!found) {
      for (const key of rule.keys || []) {
        if (typeof raw[key] === 'string' && raw[key]) {
          found = raw[key];
          break;
        }
      }
    }
    if (!found) found = matchSuffix(raw, rule.suffixes || []);
    if (found) out[canonical] = found;
  }
  // view_files 是对象，保持原样
  return out;
}

/**
 * 下载菜单条目。只列「该步已完成」的产物；目录型产物（views）跳过。
 * 返回 [{step, title, items:[{key,label,path,ext}]}]
 */
export function downloadEntries(meta) {
  const groups = [];
  for (const s of STEPS) {
    const step = meta ? getStep(meta, s.n) : null;
    if (!meta || !step || step.status !== 'done') continue;
    const artifacts = artifactsForStep(meta, s.n);
    const labels = ARTIFACT_LABELS[s.n] || {};
    const items = [];
    const seenPaths = new Set();
    for (const [key, relpath] of Object.entries(artifacts)) {
      if (!relpath || typeof relpath !== 'string') continue;
      if (key === 'views' || key === 'view_files') continue; // 三视图单独展开
      const metaInfo = labels[key] || {};
      if (metaInfo.dir) continue;
      const ext = metaInfo.ext || (relpath.split('.').pop() || 'file');
      if (seenPaths.has(relpath)) continue;
      seenPaths.add(relpath);
      items.push({ key, label: metaInfo.label || relpath, path: relpath, ext });
    }
    // 真实后端 step4.artifacts.view_files = {front,right,top,iso,exploded: "<相对路径>"}
    const viewFiles = artifacts.view_files;
    if (viewFiles && typeof viewFiles === 'object' && !Array.isArray(viewFiles)) {
      for (const [view, relpath] of Object.entries(viewFiles)) {
        if (!relpath || typeof relpath !== 'string') continue;
        if (seenPaths.has(relpath)) continue;
        seenPaths.add(relpath);
        items.push({
          key: `views.${view}`,
          label: `三视图 · ${VIEW_FILE_LABELS[view] || view}`,
          path: relpath,
          ext: 'png',
        });
      }
    }
    if (items.length) groups.push({ step: s.n, title: `步骤 ${s.n} · ${s.short}`, items });
  }
  return groups;
}

export function artifactBasename(relpath) {
  const s = String(relpath || '');
  const parts = s.split('/').filter(Boolean);
  return parts.length ? parts[parts.length - 1] : 'download';
}

/** 附件 URL（相对路径，同源）。relpath 逐段编码，禁止 ../。 */
export function artifactUrl(projectId, relpath) {
  if (!projectId || !relpath) return '';
  const segs = String(relpath)
    .split('/')
    .filter((s) => s !== '' && s !== '.' && s !== '..')
    .map(encodeURIComponent);
  return `/api/project/${encodeURIComponent(projectId)}/artifact/${segs.join('/')}`;
}

/** 加缓存戳（避免重跑后浏览器用旧图）；失败时前端会自动退回无参数 URL。 */
export function withCacheBust(url, version) {
  if (!url) return '';
  if (version == null || version === '') return url;
  return `${url}${url.includes('?') ? '&' : '?'}v=${encodeURIComponent(String(version))}`;
}

/** 步骤① AI 六视图角色顺序（CONTRACT §3.5a-ai）。 */
export const AI_VIEW_ROLES = ['front', 'back', 'left', 'right', 'top', 'bottom'];

/** 步骤① AI 六视图条目：优先用后端 artifacts.views 数组，缺失时回退契约默认路径。 */
export function aiViewEntries(meta) {
  const artifacts = artifactsForStep(meta, 1);
  const raw = Array.isArray(artifacts.views) ? artifacts.views.filter((p) => typeof p === 'string' && p) : [];
  const paths = raw.length ? raw : AI_VIEW_ROLES.map((role) => `step1/ai/views/${role}.png`);
  return paths.map((path, index) => {
    const lower = path.toLowerCase();
    const role =
      AI_VIEW_ROLES.find((r) => lower.includes(`/${r}.`) || lower.endsWith(`${r}.png`) || lower.endsWith(`${r}.jpg`)) ||
      AI_VIEW_ROLES[index] ||
      `view_${index + 1}`;
    return { role, path };
  });
}

/** 步骤② 建模图源：AI 六视图（step1/ai）优先，否则手动上传。 */
export function modelingSourceInfo(model) {
  const info = modelingInfo(model);
  const views = model && model.source && model.source.views && typeof model.source.views === 'object' ? model.source.views : {};
  const roles = Object.keys(views).filter((role) => typeof views[role] === 'string' && views[role]);
  const aiViews = roles.filter((role) => String(views[role]).startsWith('step1/ai/'));
  return {
    mode: info ? info.mode : null,
    views: roles,
    aiViews: aiViews.length,
    manualViews: roles.length - aiViews.length,
    kind: aiViews.length ? 'ai' : roles.length ? 'manual' : 'unknown',
    label: info && info.mode === 'partwise'
      ? '部件化建模（参考成品摆件比例）'
      : aiViews.length ? `AI 六视图（${aiViews.length} 视图）` : roles.length ? `手动上传（${roles.length} 视图）` : '—',
  };
}

/** 步骤产物按类型取图片 URL。 */
export function stepArtifactUrl(meta, projectId, n, key) {
  if (!meta || !projectId) return '';
  const artifacts = artifactsForStep(meta, n);
  const relpath = artifacts[key];
  if (!relpath) return '';
  const version =
    (meta.steps && meta.steps[String(n)] && (meta.steps[String(n)].finished_at || meta.steps[String(n)].duration_ms)) ||
    meta.updated_at ||
    '';
  return withCacheBust(artifactUrl(projectId, relpath), version);
}
