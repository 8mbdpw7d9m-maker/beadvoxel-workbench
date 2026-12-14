/**
 * BeadVoxel 立体拼豆工作台 · 前端主程序
 *
 * 原生 ES module，无构建、无 CDN：
 *  - three.js 由 index.html 的 importmap 指向 /vendor/three.module.js
 *  - 所有 API 请求走同源相对路径 /api/...（iframe 内嵌与直接打开通用）
 *
 * 数据全部来自后端（CONTRACT.md 第 4 节），前端不编造任何统计数字。
 */

import { createApi, errorMessage } from './js/api.js';
import {
  STEPS,
  STEP_BY_N,
  SOURCE_ROLES,
  SOURCE_ROLE_MAP,
  THREE_VIEW_ROLES,
  MULTI_VIEW_ROLES,
  MULTI_VIEW_MAX,
  autoMultiView,
  aiViewEntries,
  inferredViewLabel,
  sourceRoleLabel,
  uploadModeOf,
  DEFAULT_SETTINGS,
  artifactsForStep,
  artifactUrl,
  buildExplodeParts,
  checkInterlockGraph,
  checkPartsAssembly,
  countPartKinds,
  decompInfo,
  partKindLabel,
  doneDownstreamSteps,
  downloadEntries,
  firstIncompleteStep,
  formatDuration,
  formatNumber,
  getStatus,
  getStep,
  modelingDisplayState,
  modelingInfo,
  modelingSourceInfo,
  normalizeSequence,
  sequenceDirLabel,
  projectSources,
  sourceModeHint,
  VIEW_FILE_LABELS,
  artifactBasename,
  parsePaletteText,
  normalizePalette,
  runAllGate,
  safeJsonParse,
  stepArtifactUrl,
  stepGate,
  withCacheBust,
} from './js/core.js';

const REFERENCE_META = { role: 'reference', label: '参考成品图', required: false, orientation: '' };
import { VoxelViewer, ExplodeViewer } from './js/viewer3d.js';

const api = createApi('');
const STEP_IDS = { 1: 'step1', 2: 'step2', 3: 'step3', 4: 'step4', 5: 'step5', 6: 'step6' };

/* ------------------------------------------------------------------ */
/* DOM 缓存与基础工具                                                  */
/* ------------------------------------------------------------------ */

const els = {};

function el(id) {
  if (!els[id]) els[id] = document.getElementById(id);
  return els[id];
}

function qs(sel, root = document) {
  return root.querySelector(sel);
}

function qsa(sel, root = document) {
  return Array.from(root.querySelectorAll(sel));
}

function h(tag, className, html) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (html != null) node.innerHTML = html;
  return node;
}

function clear(node) {
  if (node) node.innerHTML = '';
}

function escapeHtml(value) {
  return String(value == null ? '' : value)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function cssEscape(value) {
  const s = String(value == null ? '' : value);
  if (window.CSS && typeof window.CSS.escape === 'function') return window.CSS.escape(s);
  return s.replace(/["\\]/g, '\\$&');
}

function readFileAsDataURL(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ''));
    reader.onerror = () => reject(new Error('读取文件失败'));
    reader.readAsDataURL(file);
  });
}

function readFileAsText(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ''));
    reader.onerror = () => reject(new Error('读取文件失败'));
    reader.readAsText(file);
  });
}

function pct(scale) {
  return `${Math.round(scale * 100)}%`;
}

function dedupeStrings(list) {
  const seen = new Set();
  const out = [];
  for (const item of list) {
    if (item == null) continue;
    const text = String(item);
    if (!text || seen.has(text)) continue;
    seen.add(text);
    out.push(text);
  }
  return out;
}

/* ------------------------------------------------------------------ */
/* 运行状态（全局）                                                    */
/* ------------------------------------------------------------------ */

const state = {
  health: null,
  capabilities: null,
  defaultPalette: null,
  paletteBusy: false,
  projects: [],
  projectId: null,
  project: null,
  settings: { ...DEFAULT_SETTINGS },
  selectedStep: 1,
  openingProject: false,
  running: null, // {mode:'all'|'step', step?:n, startedAt}
  lastRun: null, // {mode, finishedAt, failedAt}
  step2Mode: '3d',
  aiKit: null,
  aiAnalysis: null,
  aiAnalysisMd: '',
  aiLogText: '',
  aiViews: [],
  aiSelectedRole: 'front',
  aiFetching: false,
  model: null,
  modelLoad: 'idle',
  modelRenderWarnings: [],
  partsDoc: null,
  explodedDoc: null,
  sequenceDoc: null,
  sequenceUrl: null,
  sequenceError: null,
  sequenceFetching: false,
  sequenceStageIndex: null,
  layoutDoc: null,
  legendDoc: null,
  sourcePreviewUrls: { front: null, right: null, top: null, reference: null },
  uploadRole: 'front',
  multiAddRole: 'front',
  uploadBusy: false,
  staleSteps: new Set(),
  errors: {}, // {[n]: {kind:'run'|'load', message}}
  selectedPartId: null,
  viewers: { voxel: null, explode: null },
  viewerCreating: false,
  imageViewers: {},
  frontViewer: null,
  polling: false,
  statusSnapshot: {},
  downloadBusy: false,
  modalResolve: null,
  settingsTimer: 0,
  paletteParse: null,
  paletteTimer: 0,
};

/* ------------------------------------------------------------------ */
/* 状态栏 / Toast / 日志 / 顶部横幅                                    */
/* ------------------------------------------------------------------ */

function setStatus(text, tone = 'idle') {
  const textEl = el('status-text');
  if (textEl) textEl.textContent = text;
  const dot = qs('#status-msg .status-dot');
  if (dot) dot.dataset.tone = tone;
}

function toast(message, tone = 'info', timeout = 4200) {
  const host = el('toast-host');
  if (!host) return;
  const node = h('div', `toast ${tone}`, escapeHtml(message));
  host.appendChild(node);
  while (host.children.length > 4) host.firstElementChild.remove();
  window.setTimeout(() => {
    node.style.opacity = '0';
    window.setTimeout(() => node.remove(), 220);
  }, Math.max(1200, timeout));
}

function showBanner(message) {
  const banner = el('app-banner');
  const text = el('app-banner-text');
  if (!banner || !text) return;
  text.textContent = message;
  banner.hidden = false;
}

function hideBanner() {
  if (el('app-banner')) el('app-banner').hidden = true;
}

function resetRunLog() {
  const log = el('run-log');
  if (log) clear(log);
}

function logLine(message, tone = 'info') {
  const log = el('run-log');
  if (!log) return;
  const time = new Date().toLocaleTimeString('zh-CN', { hour12: false });
  const line = h('p', `log-line wrap ${tone}`);
  line.innerHTML = `<span class="log-time">${escapeHtml(time)}</span><span class="log-msg"></span>`;
  line.querySelector('.log-msg').textContent = message;
  log.appendChild(line);
  while (log.children.length > 120) log.firstElementChild.remove();
  log.scrollTop = log.scrollHeight;
}

function errText(err) {
  return errorMessage(err);
}

/* ------------------------------------------------------------------ */
/* 项目选择 / 刷新                                                     */
/* ------------------------------------------------------------------ */

const PROJECT_STORAGE_KEY = 'beadvoxel:project-id';

function rememberProject(id) {
  try {
    if (id) window.localStorage.setItem(PROJECT_STORAGE_KEY, id);
  } catch {
    /* iframe/隐私模式下 localStorage 可能不可用，忽略 */
  }
}

function recalledProject() {
  try {
    return window.localStorage.getItem(PROJECT_STORAGE_KEY);
  } catch {
    return null;
  }
}

function resetProjectData() {
  state.model = null;
  state.modelLoad = 'idle';
  state.modelRenderWarnings = [];
  state.partsDoc = null;
  state.explodedDoc = null;
  state.sequenceDoc = null;
  state.sequenceUrl = null;
  state.sequenceError = null;
  state.sequenceFetching = false;
  state.sequenceStageIndex = null;
  state.layoutDoc = null;
  state.legendDoc = null;
  state.layoutUrl = null;
  state.legendUrl = null;
  state.layoutError = null;
  state.legendError = null;
  state.layoutFetching = false;
  state.legendFetching = false;
  state.sourcePreviewUrls = { front: null, right: null, top: null, reference: null };
  state.uploadRole = 'front';
  state.multiAddRole = 'front';
  state.uploadBusy = false;
  state.staleSteps = new Set();
  state.errors = {};
  state.selectedPartId = null;
  state.lastRun = null;
  if (state.viewers.explode) {
    state.viewers.explode.stop();
    state.viewers.explode.clearContent();
  }
  if (state.viewers.voxel) {
    state.viewers.voxel.stop();
    state.viewers.voxel.clearContent();
  }
  for (const key of Object.keys(state.imageViewers)) {
    state.imageViewers[key].clear();
  }
  if (el('step6-views-card')) el('step6-views-card').hidden = true;
  if (el('step6-views')) clear(el('step6-views'));
  resetRunLog();
  updateProgress(0, false);
}

function renderProjectSelect() {
  const select = el('project-select');
  const hint = el('project-empty-hint');
  if (!select) return;
  const current = state.project;
  const list = [...state.projects];
  if (current && !list.some((p) => p.id === current.id)) list.unshift(current);
  clear(select);
  updateDeleteProjectButton();
  if (!list.length) {
    select.hidden = true;
    if (hint) hint.hidden = false;
    return;
  }
  select.hidden = false;
  if (hint) hint.hidden = true;
  for (const project of list) {
    const option = document.createElement('option');
    option.value = project.id;
    option.textContent = project.name || project.id;
    if (current && project.id === current.id) option.selected = true;
    select.appendChild(option);
  }
}

/** 删除项目按钮状态：无项目/运行中/上传中禁用。 */
function updateDeleteProjectButton() {
  const btn = el('btn-delete-project');
  if (!btn) return;
  const busy = Boolean(state.running || state.uploadBusy);
  btn.disabled = !state.projectId || busy;
  const name = state.project ? state.project.name || state.project.id : '';
  btn.title = state.projectId
    ? `删除当前项目「${name}」（二次确认，不可恢复）`
    : '当前没有可删除的项目';
}

async function deleteProjectFlow() {
  if (!state.projectId || !state.project) {
    toast('当前没有可删除的项目', 'warn');
    return;
  }
  if (state.running) {
    toast('正在运行，请等待完成后再删除项目', 'warn');
    return;
  }
  if (state.uploadBusy) {
    toast('正在上传/删除原图，请稍候再删除项目', 'warn');
    return;
  }
  const deletedId = state.projectId;
  const name = state.project.name || deletedId;
  const confirmed = await showConfirm({
    title: `删除项目「${name}」？`,
    desc: '将删除该项目目录及全部产物（原图/模型/爆炸图/顺序图/排版/总图），不可恢复。',
    confirmText: '删除项目',
  });
  if (!confirmed) return;
  setStatus(`正在删除项目「${name}」…`, 'busy');
  try {
    await api.deleteProject(deletedId);
    state.projectId = null;
    state.project = null;
    try {
      window.localStorage.removeItem(PROJECT_STORAGE_KEY);
    } catch {
      /* 忽略 localStorage 不可用 */
    }
    toast(`项目「${name}」已删除`, 'ok', 5000);
    logLine(`已删除项目：${name}`, 'warn');
    await loadProjects();
    if (!state.project && !state.projects.length) {
      renderProjectlessState();
      toast('暂无项目，上传原图会自动新建项目', 'info', 6000);
    }
    setStatus('项目已删除', 'ok');
  } catch (err) {
    toast(`删除项目失败：${errText(err)}`, 'error', 7000);
    setStatus('删除项目失败', 'error');
  } finally {
    updateDeleteProjectButton();
  }
}

async function refreshProject({ quiet = true } = {}) {
  if (!state.projectId) return null;
  try {
    const res = await api.getProject(state.projectId);
    state.project = res.project || state.project;
    state.settings = { ...DEFAULT_SETTINGS, ...((state.project && state.project.settings) || {}) };
    updateProjectEntryInList(state.project);
    renderProjectSelect();
    renderSourceCard();
    renderStepNav();
    renderParamPanel();
    updateDownloadMenu();
    return state.project;
  } catch (err) {
    if (!quiet) {
      toast(`刷新项目失败：${errText(err)}`, 'error');
      setStatus('刷新项目失败', 'error');
    }
    return null;
  }
}

function updateProjectEntryInList(project) {
  if (!project || !project.id) return;
  const index = state.projects.findIndex((p) => p.id === project.id);
  const brief = {
    id: project.id,
    name: project.name,
    updated_at: project.updated_at,
    source: project.source,
    steps: project.steps,
  };
  if (index >= 0) state.projects[index] = { ...state.projects[index], ...brief };
  else state.projects.unshift(brief);
}

/** 支持 ?project=<id>&step=2 / #step=2 的深链（联调、截图、iframe 直达用）。 */
function urlIntent() {
  let project = null;
  let step = null;
  try {
    const params = new URLSearchParams(window.location.search || '');
    project = params.get('project') || null;
    const stepRaw = params.get('step');
    if (stepRaw != null && stepRaw !== '') step = Number(stepRaw);
    if (step == null) {
      const hash = String(window.location.hash || '');
      const hashMatch = /(?:^|[#&])step=(\d+)/.exec(hash);
      if (hashMatch) step = Number(hashMatch[1]);
    }
  } catch {
    /* 忽略 URL 解析异常 */
  }
  return {
    project: project && project.trim() ? project.trim() : null,
    step: Number.isInteger(step) && step >= 1 && step <= STEPS.length ? step : null,
  };
}

async function loadProjects() {
  try {
    const res = await api.listProjects();
    state.projects = Array.isArray(res.projects) ? res.projects : [];
    renderProjectSelect();
    if (!state.projects.length) {
      state.project = null;
      state.projectId = null;
      renderProjectlessState();
      return;
    }
    const intent = urlIntent();
    const saved = recalledProject();
    let pick = null;
    if (intent.project) pick = state.projects.find((p) => p.id === intent.project) || { id: intent.project };
    else if (saved) pick = state.projects.find((p) => p.id === saved) || null;
    if (!pick) pick = state.projects.find((p) => p.source && p.source.file) || state.projects[0];
    await openProject(pick.id, { initialStep: intent.step });
  } catch (err) {
    showBanner(`读取项目列表失败：${errText(err)}`);
    setStatus('无法读取项目列表', 'error');
  }
}

function renderProjectlessState() {
  state.project = null;
  state.projectId = null;
  state.settings = { ...DEFAULT_SETTINGS };
  resetProjectData();
  renderProjectSelect();
  renderSourceCard();
  renderStepNav();
  renderParamPanel();
  updateDownloadMenu();
  selectStep(1);
  setStatus('请上传角色原图开始', 'idle');
}

async function openProject(projectId, { initialStep = null } = {}) {
  if (!projectId || state.openingProject) return;
  state.openingProject = true;
  setStatus('正在打开项目…', 'busy');
  try {
    const res = await api.getProject(projectId);
    state.projectId = projectId;
    state.project = res.project || null;
    state.settings = { ...DEFAULT_SETTINGS, ...((state.project && state.project.settings) || {}) };
    rememberProject(projectId);
    resetProjectData();
    renderProjectSelect();
    renderSourceCard();
    renderStepNav();
    renderParamPanel();
    updateDownloadMenu();
    renderPaletteSummary();
    const requested = Number(initialStep);
    const target = STEP_BY_N[requested] ? requested : firstIncompleteStep(state.project);
    await selectStep(target);
    if (getStatus(state.project, 2) === 'done' && !state.model) {
      // 深链直达步骤 4/4 等场景：后台补拉 model，让原图卡片能显示实际建模模式
      loadModelData({ background: true });
    }
    setStatus('就绪', 'ok');
    if (el('btn-retry-connection')) el('btn-retry-connection').hidden = true;
    hideBanner();
  } catch (err) {
    toast(`打开项目失败：${errText(err)}`, 'error', 6000);
    setStatus('打开项目失败', 'error');
    showBanner(`打开项目失败：${errText(err)}`);
  } finally {
    state.openingProject = false;
  }
}

async function createProject(name) {
  const res = await api.createProject(name);
  const project = res.project;
  updateProjectEntryInList(project);
  renderProjectSelect();
  return project;
}

function defaultProjectName() {
  const now = new Date();
  const pad = (n) => String(n).padStart(2, '0');
  return `拼豆项目 ${pad(now.getMonth() + 1)}-${pad(now.getDate())} ${pad(now.getHours())}:${pad(now.getMinutes())}`;
}

async function newProjectFlow() {
  if (state.running) {
    toast('正在运行，请等待完成后再新建项目', 'warn');
    return;
  }
  const name = await showPrompt({
    title: '新建项目',
    desc: '给项目起个名字；创建后即可上传角色原画。',
    value: defaultProjectName(),
    confirmText: '创建',
  });
  if (!name) return;
  try {
    setStatus('正在创建项目…', 'busy');
    const project = await createProject(name.trim());
    await openProject(project.id);
    toast('项目已创建，请上传原图', 'ok');
    setStatus('项目已创建', 'ok');
  } catch (err) {
    toast(`新建项目失败：${errText(err)}`, 'error', 6000);
    setStatus('新建项目失败', 'error');
  }
}

/* ------------------------------------------------------------------ */
/* 原图三视图上传（front 必填 / right、top 可选，见 CONTRACT §3.2a）     */
/* ------------------------------------------------------------------ */

function sourcesOfProject(project = state.project) {
  return projectSources(project);
}

function sourcePreviewUrlFor(role, source) {
  const local = state.sourcePreviewUrls ? state.sourcePreviewUrls[role] : null;
  if (local) return local;
  if (!state.projectId || !source || !source.file) return '';
  const version = source.uploaded_at || (state.project && state.project.updated_at) || '';
  return withCacheBust(artifactUrl(state.projectId, source.file), version);
}

function setImageWithFallback(img, url) {
  if (!img || !url) return;
  img.onerror = () => {
    if (url.includes('?')) {
      img.onerror = null;
      img.src = url.split('?')[0];
    }
  };
  img.src = url;
}

function sourceDimsText(source) {
  const dims = source && source.w && source.h ? `${formatNumber(source.w)} × ${formatNumber(source.h)} px` : '尺寸未知';
  const format = source && source.format ? String(source.format).toUpperCase() : '';
  return [dims, format].filter(Boolean).join(' · ');
}

function modelingLabel(info) {
  if (!info) return null;
  const viewNames = info.views.map((role) => (SOURCE_ROLE_MAP[role] ? SOURCE_ROLE_MAP[role].short : role));
  const modeText =
    info.mode === 'three_view'
      ? '三视图交集（three_view）'
      : info.mode === 'multi_view'
        ? '多视图重建（multi_view）'
        : info.mode === 'partwise'
          ? '部件化建模（partwise · 参考成品摆件）'
          : '单图浮雕（single）';
  return {
    modeText,
    viewsText: viewNames.length ? viewNames.join(' + ') : '—',
    countText: info.mode === 'multi_view' ? `（${info.views.length}/6 面）` : '' ,
    inferredText:
      info.mode === 'three_view' && Array.isArray(info.inferredViews) && info.inferredViews.length
        ? `推定视图：${info.inferredViews.map((value) => inferredViewLabel(value)).join('、')}`
        : '',
    gridText: info.grid && info.grid.w ? `${info.grid.w}×${info.grid.h}×${info.grid.d}` : '',
  };
}

function renderSourceCard() {
  const project = state.project;
  const sources = sourcesOfProject();
  const modeInfo = sourceModeHint(project, state.settings);
  const uploadMode = effectiveUploadMode(sources, state.settings);
  const multiMode = uploadMode === 'multi_view';
  const filledRoles = (multiMode ? MULTI_VIEW_ROLES : THREE_VIEW_ROLES).filter((role) => sources[role]);
  const count = filledRoles.length;

  // 上传模式切换按钮
  qsa('#source-mode-switch [data-upload-mode]').forEach((btn) => {
    const active = btn.dataset.uploadMode === uploadMode;
    btn.classList.toggle('active', active);
    btn.setAttribute('aria-pressed', active ? 'true' : 'false');
  });
  const threeSlots = el('source-slots');
  const multiSlots = el('multi-slots');
  if (threeSlots) threeSlots.hidden = multiMode;
  if (multiSlots) multiSlots.hidden = !multiMode;

  const badge = el('source-badge');
  if (badge) {
    if (state.uploadBusy) {
      badge.textContent = '上传中…';
      badge.dataset.tone = 'busy';
    } else if (!count) {
      badge.textContent = '未上传';
      badge.dataset.tone = '';
    } else if (multiMode) {
      badge.textContent = `任意传图 · ${count}/${MULTI_VIEW_MAX}`;
      badge.dataset.tone = 'ok';
    } else if (!sources.front) {
      badge.textContent = `${count}/3 视图`;
      badge.dataset.tone = '';
    } else if (count >= 2) {
      badge.textContent = `三视图 · ${count}/3`;
      badge.dataset.tone = 'ok';
    } else {
      badge.textContent = '单图';
      badge.dataset.tone = 'ok';
    }
  }

  // 三视图模式：固定 front/right/top 三列
  for (const role of THREE_VIEW_ROLES) {
    const roleMeta = SOURCE_ROLE_MAP[role];
    if (!roleMeta) continue;
    const slot = qs(`.source-slot[data-role="${roleMeta.role}"]`);
    if (!slot) continue;
    const source = sources[roleMeta.role] || null;
    const filled = Boolean(source && source.file);
    slot.dataset.filled = filled ? 'true' : 'false';
    slot.classList.toggle('uploading', Boolean(state.uploadBusy && state.uploadRole === roleMeta.role));
    slot.setAttribute('aria-label', filled ? `${roleMeta.label}（已上传，点击替换）` : `上传${roleMeta.label}${roleMeta.required ? '（必填）' : '（可选）'}`);
    const empty = qs('.slot-empty', slot);
    const preview = qs('.slot-preview', slot);
    if (empty) empty.hidden = filled;
    if (preview) preview.hidden = !filled;
    if (filled) {
      const thumb = qs('.slot-thumb', slot);
      setImageWithFallback(thumb, sourcePreviewUrlFor(roleMeta.role, source));
      if (thumb) thumb.alt = `${roleMeta.label}缩略图`;
      const fileEl = qs('.slot-file', slot);
      if (fileEl) fileEl.textContent = source.filename || source.file || roleMeta.label;
      const dimsEl = qs('.slot-dims', slot);
      if (dimsEl) dimsEl.textContent = sourceDimsText(source);
      slot.title = `${roleMeta.label} · ${roleMeta.orientation} · 点击或拖拽可替换`;
    } else {
      const suggest = qs('.slot-suggest', slot);
      if (suggest) {
        if (roleMeta.role === 'right') {
          suggest.textContent = sources.front && sources.front.h ? `建议与正面同高：${formatNumber(sources.front.h)} px` : '建议与正面同高';
        } else if (roleMeta.role === 'top') {
          suggest.textContent = sources.front && sources.front.w ? `建议与正面同宽：${formatNumber(sources.front.w)} px` : '建议与正面同宽';
        } else {
          suggest.textContent = '';
        }
      }
      slot.title = `${roleMeta.label} · ${roleMeta.orientation}`;
    }
  }

  // 任意传图模式：最多 6 张、方向唯一
  if (multiMode) renderMultiSlots();

  // 模式提示
  const hint = el('source-mode-hint');
  const hintText = el('source-mode-text');
  if (hint && hintText) {
    let mode = modeInfo.intended;
    const names = filledRoles.map((role) => sourceRoleLabel(role)).join(' + ');
    let text = '';
    if (mode === 'none') {
      text = multiMode
        ? '任意传图模式：最多 6 张不同方向照片，至少 1 张即可运行（建议 ≥2 张，多视图重建更立体）。'
        : '三视图模式：请上传正面原图（必填）；右视/俯视为可选，补充后模型更立体。';
    } else if (mode === 'multi_view') {
      text = `任意传图模式：${names} 共 ${count} 张 → 多视图重建（按所给面推断立体形状）。`;
    } else if (mode === 'multi_view_single') {
      text = `任意传图模式：仅 1 张（${names}）→ 单图浮雕；再补充其它方向可多视图重建，更立体。`;
    } else if (mode === 'single') {
      text = '单图模式：仅正面原图，浮雕立体。补充右视图 / 俯视图可改为三视图交集体素，更立体。';
    } else if (mode === 'three_view') {
      text = `三视图模式：${names} 交集体素，更立体。`;
    } else {
      text = '已设置「强制三视图」，但当前缺少右视图 / 俯视图；运行步骤 2 时会回退为单图浮雕，并在 warnings 说明。';
    }
    hint.dataset.mode = mode;
    hintText.textContent = text;
  }

  const modelingEl = el('source-modeling');
  if (modelingEl) {
    const step2Done = Boolean(project) && getStatus(project, 2) === 'done';
    const display = modelingDisplayState({ model: state.model, modelLoad: state.modelLoad, step2Done });
    if (display.kind === 'actual') {
      const label = modelingLabel(display.info);
      modelingEl.hidden = false;
      modelingEl.dataset.mode = display.info.mode;
      modelingEl.textContent = `实际建模：${label.modeText} · 视图 ${label.viewsText}${label.countText}${label.gridText ? ` · 网格 ${label.gridText}` : ''}${label.inferredText ? ` · ${label.inferredText}` : ''}`;
    } else if (display.kind === 'loading') {
      modelingEl.hidden = false;
      modelingEl.dataset.mode = 'loading';
      modelingEl.textContent = '实际建模：正在读取模型信息…';
    } else if (display.kind === 'unloaded') {
      modelingEl.hidden = false;
      modelingEl.dataset.mode = 'loading';
      modelingEl.textContent = '实际建模：模型信息未加载（打开步骤 2 后显示）。';
    } else if (display.kind === 'error') {
      modelingEl.hidden = false;
      modelingEl.dataset.mode = 'error';
      modelingEl.textContent = '实际建模：模型信息读取失败（打开步骤 2 可重试）。';
    } else if (display.kind === 'legacy') {
      modelingEl.hidden = false;
      modelingEl.dataset.mode = '';
      modelingEl.textContent = '实际建模：旧版产物未标注 modeling，重跑步骤 2 后可显示。';
    } else {
      modelingEl.hidden = true;
      modelingEl.textContent = '';
    }
  }
  renderReferenceCard();
  updateDeleteProjectButton();
}

function renderReferenceCard() {
  const sources = sourcesOfProject();
  const projectSources = (state.project && state.project.sources) || {};
  const ref = projectSources.reference || sources.reference || null;
  const empty = el('ref-empty');
  const preview = el('ref-preview');
  if (empty) empty.hidden = Boolean(ref && ref.file);
  if (preview) preview.hidden = !(ref && ref.file);
  if (!ref || !ref.file) return;
  const thumb = el('ref-thumb');
  setImageWithFallback(thumb, sourcePreviewUrlFor('reference', ref));
  if (thumb) thumb.alt = '参考成品图缩略图';
  const fileEl = el('ref-file');
  if (fileEl) fileEl.textContent = ref.filename || ref.file || '参考成品图';
  const dimsEl = el('ref-dims');
  if (dimsEl) dimsEl.textContent = sourceDimsText(ref);
}

/** 任意传图模式：已上传视图卡片（方向可改）+ 「添加一张」卡片。 */
function renderMultiSlots() {
  const box = el('multi-slots');
  if (!box) return;
  clear(box);
  const sources = sourcesOfProject();
  const used = MULTI_VIEW_ROLES.filter((role) => sources[role]);

  for (const role of used) {
    const source = sources[role];
    const card = h('div', 'multi-card');
    card.dataset.filled = 'true';
    card.dataset.role = role;

    const head = h('div', 'multi-head');
    const select = document.createElement('select');
    select.className = 'multi-dir';
    select.dataset.multiSelect = 'move';
    select.dataset.fromRole = role;
    select.setAttribute('aria-label', '选择该图方向');
    for (const roleMeta of SOURCE_ROLES) {
      const option = document.createElement('option');
      option.value = roleMeta.role;
      const occupiedByOther = roleMeta.role !== role && Boolean(sources[roleMeta.role]);
      option.textContent = `${roleMeta.label}${occupiedByOther ? '（已占用）' : ''}`;
      option.disabled = occupiedByOther;
      if (roleMeta.role === role) option.selected = true;
      select.appendChild(option);
    }
    head.appendChild(select);
    card.appendChild(head);

    const img = document.createElement('img');
    img.className = 'multi-thumb';
    img.alt = `${sourceRoleLabel(role)}缩略图`;
    img.title = '点击替换这张图';
    img.dataset.multiReplace = role;
    setImageWithFallback(img, sourcePreviewUrlFor(role, source));
    card.appendChild(img);

    card.appendChild(h('div', 'multi-file', escapeHtml(source.filename || source.file || '')));
    card.appendChild(h('div', 'multi-dims', escapeHtml(sourceDimsText(source))));
    const actions = h('div', 'multi-actions');
    actions.appendChild(
      h(
        'button',
        'btn icon-only',
        '<svg class="icon"><use href="#i-upload"></use></svg>',
      ),
    );
    actions.lastElementChild.type = 'button';
    actions.lastElementChild.dataset.multiReplace = role;
    actions.lastElementChild.title = `替换${sourceRoleLabel(role)}图`;
    actions.appendChild(
      h(
        'button',
        'btn icon-only',
        '<svg class="icon"><use href="#i-close"></use></svg>',
      ),
    );
    actions.lastElementChild.type = 'button';
    actions.lastElementChild.dataset.multiRemove = role;
    actions.lastElementChild.title = `删除${sourceRoleLabel(role)}图`;
    card.appendChild(actions);
    box.appendChild(card);
  }

  if (used.length < MULTI_VIEW_MAX) {
    const remaining = MULTI_VIEW_ROLES.filter((role) => !sources[role]);
    const preferred = remaining.includes(state.multiAddRole) ? state.multiAddRole : remaining[0];
    state.multiAddRole = preferred;
    const card = h('div', 'multi-card multi-add');
    card.dataset.filled = 'false';
    const head = h('div', 'multi-head');
    const select = document.createElement('select');
    select.className = 'multi-dir';
    select.dataset.multiSelect = 'add';
    select.setAttribute('aria-label', '选择要添加的视图方向');
    for (const roleMeta of SOURCE_ROLES) {
      const option = document.createElement('option');
      option.value = roleMeta.role;
      const occupied = Boolean(sources[roleMeta.role]);
      option.textContent = `${roleMeta.label}${occupied ? '（已占用）' : ''}`;
      option.disabled = occupied;
      if (roleMeta.role === preferred) option.selected = true;
      select.appendChild(option);
    }
    head.appendChild(select);
    card.appendChild(head);
    card.appendChild(
      h(
        'div',
        'multi-empty',
        `<svg class="icon"><use href="#i-plus"></use></svg><p>点击上传</p><span>${escapeHtml(sourceRoleLabel(preferred))} · 剩余 ${MULTI_VIEW_MAX - used.length} 个方向</span>`,
      ),
    );
    box.appendChild(card);
  }
}

/** 上传模式切换：three_view / multi_view（保留已上传图，提示重跑步骤1）。 */
function setUploadMode(mode) {
  const next = mode === 'multi_view' ? 'multi_view' : 'three_view';
  if (state.settings.views_mode === next) return;
  if (state.running) {
    toast('正在运行，请等待完成后再切换上传模式', 'warn');
    return;
  }
  if (state.uploadBusy) {
    toast('正在上传，请稍候再切换上传模式', 'warn');
    return;
  }
  state.settings.views_mode = next;
  if (state.project) {
    state.project.settings = { ...(state.project.settings || {}), views_mode: next };
  }
  saveSetting('views_mode', next);
  renderSourceCard();
  renderParamPanel();
  // 已完成的步骤会被新模式影响 → 标记过时，提示重跑
  const doneSteps = state.project ? STEPS.filter((step) => getStatus(state.project, step.n) === 'done') : [];
  for (const step of doneSteps) state.staleSteps.add(step.n);
  renderStepNav();
  const msg =
    next === 'multi_view'
      ? '已切换为任意传图模式（最多 6 张），请重跑步骤 2'
      : '已切换为三视图模式（front/right/top），请重跑步骤 2';
  toast(msg, 'ok', 6500);
  logLine(msg, 'warn');
  if (state.selectedStep === 2 && state.project && getStatus(state.project, 2) !== 'done') renderEmptyState(2);
}

async function blobToBase64(blob) {
  const buffer = new Uint8Array(await blob.arrayBuffer());
  let binary = '';
  const chunk = 0x8000;
  for (let i = 0; i < buffer.length; i += chunk) {
    binary += String.fromCharCode.apply(null, buffer.subarray(i, i + chunk));
  }
  return btoa(binary);
}

/** UI 有效上传模式：显式 multi_view，或 auto 下出现 back/left/bottom/≥4 视图时自动走多视图。 */
function effectiveUploadMode(sources = sourcesOfProject(), settings = state.settings) {
  if (uploadModeOf(settings) === 'multi_view') return 'multi_view';
  if (settings && settings.views_mode === 'auto' && autoMultiView(sources)) return 'multi_view';
  return 'three_view';
}

function preferredUploadRole() {
  if (effectiveUploadMode() !== 'multi_view') return 'front';
  const sources = sourcesOfProject();
  return MULTI_VIEW_ROLES.find((role) => !sources[role]) || 'front';
}

/** 任意传图：把一张已上传图从一个方向移动到另一个未占用方向（后端无 rename，重新上传+删除）。 */
async function moveSourceRole(fromRole, toRole) {
  if (!state.projectId || !state.project) return;
  if (fromRole === toRole) return;
  if (state.running || state.uploadBusy) {
    toast('正在运行/上传，请稍后再调整方向', 'warn');
    renderSourceCard();
    return;
  }
  const sources = sourcesOfProject();
  const source = sources[fromRole];
  if (!source) return;
  if (sources[toRole]) {
    toast(`方向「${sourceRoleLabel(toRole)}」已被占用，请先删除或替换那张图`, 'warn');
    renderSourceCard();
    return;
  }
  state.uploadBusy = true;
  state.uploadRole = toRole;
  setStatus(`正在调整方向：${sourceRoleLabel(fromRole)} → ${sourceRoleLabel(toRole)}…`, 'busy');
  renderSourceCard();
  try {
    const blob = await api.downloadArtifact(state.projectId, source.file);
    const base64 = await blobToBase64(blob);
    await api.uploadSource(state.projectId, source.filename || source.file, base64, { role: toRole });
    await api.removeSource(state.projectId, fromRole);
    await afterSourceChanged(`已将「${sourceRoleLabel(fromRole)}」图调整为${sourceRoleLabel(toRole)}`);
  } catch (err) {
    toast(`调整方向失败：${errText(err)}`, 'error', 7000);
    setStatus('调整方向失败', 'error');
  } finally {
    state.uploadBusy = false;
    renderSourceCard();
    renderStepNav();
    updateRunControls();
  }
}

function openUploadPicker(role = 'front') {
  if (state.running) {
    toast('正在运行，请等待完成后再上传原图', 'warn');
    return;
  }
  if (state.uploadBusy) {
    toast('正在上传，请稍候…', 'warn');
    return;
  }
  const roleMeta = role === 'reference' ? REFERENCE_META : (SOURCE_ROLE_MAP[role] || SOURCE_ROLE_MAP.front);
  state.uploadRole = roleMeta.role;
  const input = el('file-input');
  if (input) input.click();
}

function hasFileDrag(event) {
  const dt = event.dataTransfer;
  if (!dt) return false;
  return Array.from(dt.types || []).includes('Files');
}

function bindSourceSlot(roleMeta) {
  const slot = qs(`.source-slot[data-role="${roleMeta.role}"]`);
  if (!slot) return;
  slot.addEventListener('click', (event) => {
    if (event.target.closest('button')) return;
    openUploadPicker(roleMeta.role);
  });
  slot.addEventListener('keydown', (event) => {
    if (event.target instanceof Element && event.target.closest('button')) return;
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      openUploadPicker(roleMeta.role);
    }
  });
  slot.addEventListener('dragenter', (event) => {
    if (!hasFileDrag(event)) return;
    event.preventDefault();
    slot.classList.add('dragover');
  });
  slot.addEventListener('dragover', (event) => {
    if (!hasFileDrag(event)) return;
    event.preventDefault();
    if (event.dataTransfer) event.dataTransfer.dropEffect = 'copy';
    slot.classList.add('dragover');
  });
  slot.addEventListener('dragleave', (event) => {
    if (!slot.contains(event.relatedTarget)) slot.classList.remove('dragover');
  });
  slot.addEventListener('drop', (event) => {
    if (!hasFileDrag(event)) return;
    event.preventDefault();
    event.stopPropagation();
    slot.classList.remove('dragover');
    const file = event.dataTransfer.files && event.dataTransfer.files[0];
    if (file) handleUploadFile(file, roleMeta.role);
  });
}

function setupUpload() {
  const input = el('file-input');
  el('btn-upload').addEventListener('click', () => openUploadPicker(preferredUploadRole()));

  // 上传模式切换（三视图 / 任意传图）
  qsa('#source-mode-switch [data-upload-mode]').forEach((btn) => {
    btn.addEventListener('click', () => setUploadMode(btn.dataset.uploadMode));
  });

  // 任意传图六方向卡片：方向切换 / 上传 / 替换 / 删除（动态 DOM 用委托）
  const multiBox = el('multi-slots');
  if (multiBox) {
    multiBox.addEventListener('change', (event) => {
      const select = event.target.closest('[data-multi-select]');
      if (!select) return;
      const role = select.value;
      if (select.dataset.multiSelect === 'add') {
        state.multiAddRole = role;
        renderMultiSlots();
        return;
      }
      const fromRole = select.dataset.fromRole;
      if (!fromRole || fromRole === role) return;
      moveSourceRole(fromRole, role);
    });
    multiBox.addEventListener('click', (event) => {
      if (event.target instanceof Element && event.target.closest('select')) return;
      const replaceBtn = event.target.closest('[data-multi-replace]');
      if (replaceBtn) {
        event.stopPropagation();
        openUploadPicker(replaceBtn.dataset.multiReplace);
        return;
      }
      const removeBtn = event.target.closest('[data-multi-remove]');
      if (removeBtn) {
        event.stopPropagation();
        removeSource(removeBtn.dataset.multiRemove);
        return;
      }
      const card = event.target.closest('.multi-card');
      if (!card || card.dataset.filled === 'true') return;
      const select = card.querySelector('[data-multi-select]');
      const role = select ? select.value : state.multiAddRole;
      openUploadPicker(role);
    });
  }
  input.addEventListener('change', (event) => {
    const file = event.target.files && event.target.files[0];
    const role = state.uploadRole || 'front';
    event.target.value = '';
    if (file) handleUploadFile(file, role);
  });

  for (const roleMeta of SOURCE_ROLES) bindSourceSlot(roleMeta);
  if (el('btn-ref-upload')) el('btn-ref-upload').addEventListener('click', () => openUploadPicker('reference'));
  if (el('btn-ref-replace')) el('btn-ref-replace').addEventListener('click', () => openUploadPicker('reference'));
  if (el('btn-ref-remove')) el('btn-ref-remove').addEventListener('click', () => removeSource('reference'));

  qsa('[data-replace-role]').forEach((btn) => {
    btn.addEventListener('click', (event) => {
      event.stopPropagation();
      openUploadPicker(btn.dataset.replaceRole);
    });
  });
  qsa('[data-remove-role]').forEach((btn) => {
    btn.addEventListener('click', (event) => {
      event.stopPropagation();
      removeSource(btn.dataset.removeRole);
    });
  });

  // 整页拖拽兜底：拖到页面其它位置按「正面原图」处理；拖到具体槽位由槽位自身处理
  window.addEventListener('dragenter', (event) => {
    if (!hasFileDrag(event)) return;
    event.preventDefault();
  });
  window.addEventListener('dragover', (event) => {
    if (!hasFileDrag(event)) return;
    event.preventDefault();
  });
  window.addEventListener('drop', (event) => {
    if (!hasFileDrag(event)) return;
    event.preventDefault();
    const insideSlot = event.target instanceof Element && event.target.closest('.source-slot');
    if (insideSlot) return;
    const file = event.dataTransfer.files && event.dataTransfer.files[0];
    if (file) handleUploadFile(file, 'front');
  });
}

/** 上传/删除视图后：清空步骤状态、缓存与选中态，提示重跑步骤 1–6。 */
async function afterSourceChanged(message) {
  invalidateStepData(1);
  state.errors = {};
  state.staleSteps = new Set();
  state.selectedPartId = null;
  state.lastRun = null;
  await refreshProject({ quiet: true });
  updateProgress(progressFromProject(), false);
  renderSourceCard();
  renderStepNav();
  renderParamPanel();
  updateDownloadMenu();
  await selectStep(1, { reload: true });
  toast(`${message}；六步状态已清空，请重新运行步骤 1–6`, 'ok', 7000);
  logLine(`${message}，步骤状态已清空`, 'warn');
  setStatus(`${message}，等待重跑`, 'ok');
}

async function handleUploadFile(file, role = 'front') {
  if (state.running) {
    toast('正在运行，请等待完成后再上传', 'warn');
    return;
  }
  if (state.uploadBusy) {
    toast('正在上传，请稍候…', 'warn');
    return;
  }
  if (!file) return;
  const roleMeta = role === 'reference' ? REFERENCE_META : (SOURCE_ROLE_MAP[role] || SOURCE_ROLE_MAP.front);
  const isImage = /^image\//.test(file.type || '') || /\.(png|jpe?g|webp|gif|bmp)$/i.test(file.name || '');
  if (!isImage) {
    toast('请上传图片文件（PNG / JPG / WEBP）', 'warn');
    return;
  }
  if (file.size > 30 * 1024 * 1024) {
    toast('图片超过 30MB，请压缩后再上传', 'warn', 6000);
    return;
  }

  state.uploadBusy = true;
  state.uploadRole = roleMeta.role;
  el('btn-upload').disabled = true;
  for (const id of ['btn-run-all', 'btn-run-all-side']) if (el(id)) el(id).disabled = true;
  setStatus(`正在上传${roleMeta.label}…`, 'busy');
  renderSourceCard();
  try {
    let dataUrl = '';
    try {
      dataUrl = await readFileAsDataURL(file);
    } catch (err) {
      throw new Error(`读取图片失败：${errText(err)}`);
    }
    const base64 = dataUrl.includes(',') ? dataUrl.split(',')[1] : '';
    if (!base64) throw new Error('无法读取图片内容');

    // 没有项目时先创建（名字取文件名）；若当前处于任意传图模式，创建后立即落 settings
    if (!state.projectId) {
      const fallback = (file.name || '角色原图').replace(/\.[^.]+$/, '') || '角色原图';
      const project = await createProject(fallback);
      state.projectId = project.id;
      state.project = project;
      rememberProject(project.id);
      if (uploadModeOf(state.settings) === 'multi_view') {
        try {
          const settingsRes = await api.updateSettings(project.id, { views_mode: 'multi_view' });
          if (settingsRes && settingsRes.settings) {
            project.settings = settingsRes.settings;
            state.settings = { ...DEFAULT_SETTINGS, ...settingsRes.settings };
          }
        } catch {
          /* 设置失败不阻塞上传，步骤1 会按后端实际设置执行并展示 */
        }
      }
    }

    const res = await api.uploadSource(state.projectId, file.name || `${roleMeta.role}.png`, base64, { role: roleMeta.role });
    if (res.project) state.project = res.project;
    updateProjectEntryInList(state.project);
    if (state.sourcePreviewUrls) state.sourcePreviewUrls[roleMeta.role] = dataUrl;
    rememberProject(state.projectId);
    const source = (res.sources && res.sources[roleMeta.role]) || res.source || {};
    const dims = source.w && source.h ? `（${source.w}×${source.h}）` : '';
    await afterSourceChanged(`${roleMeta.label}已上传${dims}`);
  } catch (err) {
    const message = errText(err);
    toast(`上传${roleMeta.label}失败：${message}`, 'error', 7000);
    setStatus('上传失败', 'error');
  } finally {
    state.uploadBusy = false;
    el('btn-upload').disabled = false;
    renderSourceCard();
    renderStepNav();
    updateRunControls();
  }
}

async function removeSource(role) {
  const roleMeta = role === 'reference' ? REFERENCE_META : SOURCE_ROLE_MAP[role];
  if (!roleMeta) return;
  if (!state.projectId || !state.project) {
    toast('请先创建项目', 'warn');
    return;
  }
  if (state.running) {
    toast('正在运行，请等待完成后再修改原图', 'warn');
    return;
  }
  if (state.uploadBusy) {
    toast('正在处理上传/删除，请稍候…', 'warn');
    return;
  }
  const sources = sourcesOfProject();
  if (!sources[role]) return;
  const confirmed = await showConfirm({
    title: `删除${roleMeta.label}？`,
    desc:
      role === 'front'
        ? '正面原图是步骤 2 的必填依据。删除后需要重新上传才能运行，现有六步产物会失效。'
        : role === 'reference'
          ? '删除参考成品图后，步骤 2 会退回通用部件/六视图建模，现有六步产物会失效。'
          : `删除${roleMeta.label}后，三视图模式将不再使用该视图；现有六步产物会失效，需要重新运行。`,
    confirmText: '删除',
  });
  if (!confirmed) return;
  state.uploadBusy = true;
  state.uploadRole = role;
  setStatus(`正在删除${roleMeta.label}…`, 'busy');
  renderSourceCard();
  try {
    await api.removeSource(state.projectId, role);
    if (state.sourcePreviewUrls) state.sourcePreviewUrls[role] = null;
    await afterSourceChanged(`${roleMeta.label}已删除`);
  } catch (err) {
    toast(`删除${roleMeta.label}失败：${errText(err)}`, 'error', 7000);
    setStatus('删除失败', 'error');
  } finally {
    state.uploadBusy = false;
    renderSourceCard();
    renderStepNav();
    updateRunControls();
  }
}

/* ------------------------------------------------------------------ */
/* 连接器徽标 / 健康检查 / 默认色号表                                  */
/* ------------------------------------------------------------------ */

async function loadHealth() {
  try {
    const res = await api.health();
    state.health = res;
    el('health-info').textContent = `本地服务 v${res.version || '?'} · 正常`;
    el('btn-retry-connection').hidden = true;
    hideBanner();
    return true;
  } catch (err) {
    state.health = null;
    el('health-info').textContent = '本地服务未连接';
    el('btn-retry-connection').hidden = false;
    showBanner(`无法连接本地服务：${errText(err)}`);
    setStatus('本地服务未连接', 'error');
    return false;
  }
}

function renderConnector(key, label) {
  const node = el(`connector-${key}`);
  if (!node) return;
  const info = state.capabilities ? state.capabilities[key] : null;
  if (!info) {
    node.dataset.state = 'unknown';
    node.title = `${label} 连接器状态未知（无法读取 /api/capabilities）`;
    return;
  }
  if (info.found) {
    node.dataset.state = 'found';
    node.title = `${label} 已安装\n路径：${info.path || '—'}\n版本：${info.version || '—'}${info.script_support === false ? '\n脚本生成：不支持' : ''}`;
  } else {
    node.dataset.state = 'missing';
    node.title = `${label} 未安装 / 未探测到，将自动降级内置能力。${info.error ? `\n原因：${info.error}` : ''}`;
  }
}

async function loadCapabilities() {
  try {
    const res = await api.capabilities();
    state.capabilities = res;
    renderConnector('vengi', 'Vengi voxconvert');
    renderConnector('blender', 'Blender');
    renderPaletteSummary();
  } catch (err) {
    state.capabilities = null;
    renderConnector('vengi', 'Vengi voxconvert');
    renderConnector('blender', 'Blender');
  }
}

async function loadDefaultPalette() {
  try {
    const res = await api.getPalette('mard291');
    state.defaultPalette = normalizePalette(res.palette);
  } catch {
    state.defaultPalette = null;
  }
  renderPaletteSummary();
}

function currentPaletteInfo() {
  const used = state.project && state.project.palette_used;
  if (used && used.count) {
    return {
      name: used.name || '项目色号表',
      count: used.count,
      custom: Boolean(used.custom),
      source: used.file || '',
    };
  }
  if (state.defaultPalette) {
    return {
      name: state.defaultPalette.name,
      count: state.defaultPalette.colors.length,
      custom: false,
      source: state.defaultPalette.source || '',
    };
  }
  const capsPalette = state.capabilities && state.capabilities.palette;
  if (capsPalette && capsPalette.count) {
    return { name: capsPalette.name || 'MARD 291', count: capsPalette.count, custom: false, source: '' };
  }
  return { name: '—', count: 0, custom: false, source: '' };
}

function renderPaletteSummary() {
  const info = currentPaletteInfo();
  const pill = el('palette-count');
  if (pill) pill.textContent = info.count ? `${formatNumber(info.count)} 色` : '—';
  const nameEl = el('palette-name');
  if (nameEl) nameEl.textContent = info.count ? `${info.name}${info.custom ? '（自定义）' : ''}` : '—';
  const totalEl = el('palette-total');
  if (totalEl) totalEl.textContent = info.count ? `${formatNumber(info.count)} 色` : '—';
  const sourceEl = el('palette-source');
  if (sourceEl) sourceEl.textContent = info.source || (info.custom ? '项目自定义色号表' : '服务端默认色号表');

  const swatches = el('palette-swatches');
  if (!swatches) return;
  clear(swatches);
  if (!state.defaultPalette || !state.defaultPalette.colors.length) {
    swatches.appendChild(h('div', 'rail-empty muted', '无法读取默认色号表（/api/palettes/mard291）'));
    return;
  }
  const colors = state.defaultPalette.colors.slice(0, 60);
  for (const color of colors) {
    const cell = h('div', 'swatch-cell');
    cell.style.background = color.hex;
    cell.title = `${color.code} ${color.hex}`;
    cell.appendChild(h('span', null, escapeHtml(color.code)));
    swatches.appendChild(cell);
  }
  if (state.defaultPalette.colors.length > colors.length) {
    swatches.appendChild(
      h('div', 'rail-empty muted swatches-note', `仅展示前 ${colors.length} 色 · 共 ${state.defaultPalette.colors.length} 色`),
    );
  }
}

/* ------------------------------------------------------------------ */
/* 色号表抽屉                                                          */
/* ------------------------------------------------------------------ */

function openPaletteDrawer() {
  renderPaletteSummary();
  const drawer = el('palette-drawer');
  if (!drawer) return;
  drawer.hidden = false;
  el('btn-close-palette').focus();
  updatePaletteApplyState();
}

function closePaletteDrawer() {
  const drawer = el('palette-drawer');
  if (drawer) drawer.hidden = true;
}

function updatePaletteApplyState() {
  const parsed = state.paletteParse;
  const btn = el('btn-apply-palette');
  const hint = el('palette-project-hint');
  if (!btn) return;
  const hasProject = Boolean(state.projectId);
  btn.disabled = !hasProject || !parsed || parsed.total === 0 || state.paletteBusy;
  btn.textContent = parsed && parsed.total > 0 ? `应用 ${parsed.total} 个色号` : '应用到当前项目';
  if (hint) {
    hint.textContent = hasProject
      ? '应用后需重新运行步骤 1–6，所有产物会按新色号表重算。'
      : '先创建 / 选择项目后才能应用。';
  }
}

function parsePaletteInput() {
  const textarea = el('palette-text');
  if (!textarea) return;
  const parsed = parsePaletteText(textarea.value);
  state.paletteParse = parsed;
  const info = el('palette-parse-info');
  if (info) {
    info.textContent = textarea.value.trim() ? `解析到 ${parsed.total} 个有效色号` : '可粘贴或导入色号表';
  }
  const errorsBox = el('palette-parse-errors');
  if (errorsBox) {
    clear(errorsBox);
    const items = [...parsed.errors, ...parsed.warnings].slice(0, 8);
    errorsBox.hidden = items.length === 0;
    for (const item of items) errorsBox.appendChild(h('div', 'warn-item', escapeHtml(item)));
  }
  updatePaletteApplyState();
}

function setupPaletteDrawer() {
  el('btn-palette').addEventListener('click', openPaletteDrawer);
  el('btn-close-palette').addEventListener('click', closePaletteDrawer);
  qsa('[data-close-drawer]').forEach((node) => node.addEventListener('click', closePaletteDrawer));

  const textarea = el('palette-text');
  textarea.addEventListener('input', () => {
    window.clearTimeout(state.paletteTimer);
    state.paletteTimer = window.setTimeout(parsePaletteInput, 180);
  });

  el('btn-palette-file').addEventListener('click', () => el('palette-file-input').click());
  el('palette-file-input').addEventListener('change', async (event) => {
    const file = event.target.files && event.target.files[0];
    event.target.value = '';
    if (!file) return;
    try {
      const text = await readFileAsText(file);
      textarea.value = text.trim();
      parsePaletteInput();
      toast(`已读取 ${file.name}，确认后点「应用」`, 'info');
    } catch (err) {
      toast(`读取色号表失败：${errText(err)}`, 'error');
    }
  });

  el('btn-apply-palette').addEventListener('click', applyPalette);
}

async function applyPalette() {
  if (!state.projectId) {
    toast('请先创建 / 选择项目', 'warn');
    return;
  }
  const parsed = state.paletteParse;
  if (!parsed || parsed.total === 0) {
    toast('先粘贴或导入有效色号（格式 A1,#FFF4AC）', 'warn');
    return;
  }
  if (state.running) {
    toast('正在运行，请等待完成后再修改色号表', 'warn');
    return;
  }
  const confirmed = await showConfirm({
    title: '应用自定义色号表',
    desc: `将用 ${parsed.total} 个色号覆盖项目色号表；应用后需要重跑步骤 1–6。`,
    confirmText: '应用',
  });
  if (!confirmed) return;
  state.paletteBusy = true;
  updatePaletteApplyState();
  try {
    await api.updatePalette(state.projectId, '自定义色号表', parsed.colors);
    // 已完成的步骤都会被新色号表影响 → 标记为过时
    const affected = STEPS.filter((s) => getStatus(state.project, s.n) === 'done').map((s) => s.n);
    for (const n of affected) state.staleSteps.add(n);
    await refreshProject({ quiet: true });
    renderPaletteSummary();
    toast(`色号表已更新（${parsed.total} 色），请重跑步骤 1–6`, 'ok', 7000);
    logLine(`已应用自定义色号表：${parsed.total} 色，需重跑步骤 1–6`, 'warn');
    closePaletteDrawer();
  } catch (err) {
    toast(`应用色号表失败：${errText(err)}`, 'error', 7000);
  } finally {
    state.paletteBusy = false;
    updatePaletteApplyState();
  }
}

/* ------------------------------------------------------------------ */
/* 参数面板                                                            */
/* ------------------------------------------------------------------ */

function saveSetting(key, value) {
  state.settings[key] = value;
  window.clearTimeout(state.settingsTimer);
  state.settingsTimer = window.setTimeout(async () => {
    if (!state.projectId) return;
    try {
      const res = await api.updateSettings(state.projectId, { [key]: value });
      if (res && res.settings) state.settings = { ...DEFAULT_SETTINGS, ...res.settings };
      if (state.project) {
        state.project.settings = { ...(state.project.settings || {}), [key]: state.settings[key] };
      }
      if (key === 'views_mode' || key === 'right_flip' || key === 'top_flip') {
        renderSourceCard();
        if (state.selectedStep === 2 && state.project && getStatus(state.project, 2) !== 'done') {
          renderEmptyState(2);
        }
      }
      setStatus('参数已保存，重跑对应步骤后生效', 'ok');
    } catch (err) {
      toast(`参数保存失败：${errText(err)}`, 'error', 6000);
      setStatus('参数保存失败', 'error');
    }
  }, 350);
}

function fieldRange({ key, label, min, max, step = 1, unit = '', format }) {
  const row = h('div', 'param-row');
  const labelRow = h('div', 'param-label');
  const labelText = h('span', null, escapeHtml(label));
  const valueText = h('span', 'param-value');
  labelRow.append(labelText, valueText);
  const input = document.createElement('input');
  input.type = 'range';
  input.min = String(min);
  input.max = String(max);
  input.step = String(step);
  const current = Number(state.settings[key]);
  const safe = Number.isFinite(current) ? Math.min(max, Math.max(min, current)) : min;
  input.value = String(safe);
  const read = () => (step < 1 ? Number(input.value) : Math.round(Number(input.value)));
  const render = (value) => {
    valueText.textContent = format ? format(value) : `${value}${unit}`;
  };
  render(read());
  input.addEventListener('input', () => {
    const value = read();
    render(value);
    saveSetting(key, value);
  });
  input.setAttribute('aria-label', label);
  row.append(labelRow, input);
  return row;
}

function fieldSelect({ key, label, options, numeric = false }) {
  const row = h('div', 'param-row');
  const labelRow = h('div', 'param-label');
  labelRow.appendChild(h('span', null, escapeHtml(label)));
  const select = document.createElement('select');
  select.className = 'param-select';
  select.setAttribute('aria-label', label);
  const current = state.settings[key];
  for (const option of options) {
    const opt = document.createElement('option');
    opt.value = String(option.value);
    opt.textContent = option.label;
    if (String(current) === String(option.value)) opt.selected = true;
    select.appendChild(opt);
  }
  select.addEventListener('change', () => saveSetting(key, numeric ? Number(select.value) : select.value));
  row.append(labelRow, select);
  return row;
}

function fieldToggle({ key, label }) {
  const row = h('label', 'param-toggle');
  const input = document.createElement('input');
  input.type = 'checkbox';
  input.checked = Boolean(state.settings[key]);
  input.addEventListener('change', () => saveSetting(key, input.checked));
  row.append(input, h('span', null, escapeHtml(label)));
  return row;
}

function fieldNote(text) {
  return h('p', 'param-note', escapeHtml(text));
}

function renderParamPanel() {
  const n = state.selectedStep;
  const label = el('param-step-label');
  if (label) label.textContent = `步骤 ${n}`;
  const form = el('param-form');
  if (!form) return;
  clear(form);

  const stepMeta = STEP_BY_N[n];
  if (!state.project) {
    form.appendChild(h('p', 'param-empty', '先创建 / 选择项目，上传原图后即可配置参数。'));
    return;
  }
  form.appendChild(h('p', 'param-desc', escapeHtml(stepMeta.desc)));

  if (n === 1) {
    form.append(
      fieldSelect({
        key: 'ai_provider',
        label: 'AI 解析器',
        options: [
          { value: 'codex', label: 'Codex（真实解析，约 2–8 分钟）' },
          { value: 'mock', label: 'Mock（测试用六视图）' },
          { value: 'off', label: '关（跳过 AI，手动传图建模）' },
        ],
      }),
      fieldNote(
        'Codex 会调用本机 ChatGPT.app 自带 codex CLI 识别主体并生成六视图；耗时约 2–8 分钟，请勿关闭页面。「跳过 AI」= ai_provider=off，步骤②将使用你手动上传的视图。',
      ),
    );
    return;
  }
  if (n === 2) {
    form.append(
      fieldSelect({
        key: 'model_mode',
        label: '建模方式',
        options: [
          { value: 'auto', label: '自动（有 AI 分析 → 部件化建模）' },
          { value: 'part', label: '部件化建模（推荐：先搭头/身/耳/脚，再拼豆）' },
          { value: 'spec', label: 'AI 部件规格（6.x 的 voxel_spec 直接决定体块）' },
          { value: 'hull', label: '六视图交集（旧版）' },
        ],
      }),
      fieldRange({ key: 'part_height', label: '摆件高度', min: 10, max: 28, step: 1, unit: ' 格' }),
      fieldRange({ key: 'max_grid', label: '目标格数', min: 12, max: 48, step: 1, unit: ' 格' }),
      fieldRange({ key: 'depth', label: '深度层数（仅单图）', min: 2, max: 8, step: 1, unit: ' 层' }),
      fieldRange({
        key: 'relief',
        label: '浮雕强度',
        min: 0,
        max: 1,
        step: 0.05,
        format: (v) => Number(v).toFixed(2),
      }),
      fieldSelect({
        key: 'mode',
        label: '建模模式',
        options: [
          { value: 'relief', label: '浮雕（边缘薄、中心厚）' },
          { value: 'flat', label: '平板（全深度等厚）' },
        ],
      }),
      fieldRange({ key: 'max_colors', label: '最大色数', min: 6, max: 48, step: 1, unit: ' 色' }),
      fieldSelect({
        key: 'bg_mode',
        label: '去背景',
        options: [
          { value: 'auto', label: '自动（四边 flood fill）' },
          { value: 'white', label: '按白色去底' },
          { value: 'alpha', label: '仅透明通道' },
          { value: 'none', label: '不去背景' },
        ],
      }),
      fieldRange({ key: 'bg_tolerance', label: '背景容差', min: 0, max: 100, step: 1 }),
      fieldRange({ key: 'merge_delta', label: '近色合并 ΔE00', min: 0, max: 30, step: 0.5, format: (v) => Number(v).toFixed(1) }),
      fieldSelect({
        key: 'bead_mm',
        label: '豆径',
        numeric: true,
        options: [
          { value: '2.6', label: '2.6 mm（mini）' },
          { value: '5', label: '5.0 mm（midi，MARD 常见）' },
          { value: '10', label: '10 mm（maxi）' },
        ],
      }),
      fieldToggle({ key: 'trim', label: '自动裁剪到内容外接框' }),
      fieldSelect({
        key: 'views_mode',
        label: '建模依据',
        options: [
          { value: 'auto', label: '自动（有右/俯视则三视图）' },
          { value: 'three_view', label: '三视图（交集体素）' },
          { value: 'single', label: '单图（浮雕立体）' },
          { value: 'multi_view', label: '任意传图（多视图重建，≤6张）' },
        ],
      }),
      fieldToggle({ key: 'right_flip', label: '右视图左右翻转（左=后脸 · 右=前脸）' }),
      fieldToggle({ key: 'top_flip', label: '俯视图上下翻转（上=前脸 · 下=后脸）' }),
      fieldNote(
        '参数保存到项目设置；重跑「步骤 2」后生效。建模依据「自动」= 有右视/俯视时按三视图交集体素，否则单图浮雕；方向与默认约定相反时打开对应翻转。色号表变化会影响全部步骤。',
      ),
    );
    const modeInfo = sourceModeHint(state.project, state.settings);
    const modeling = modelingInfo(state.model);
    if (modeInfo.intended === 'three_view_missing') {
      form.appendChild(fieldNote('当前设置为「三视图」但缺少右视图/俯视图；运行步骤 2 会回退单图并在 warnings 说明。'));
    }
    if (modeInfo.intended === 'multi_view' || modeInfo.intended === 'multi_view_single' || (modeling && modeling.mode === 'multi_view')) {
      const viewNames = modeInfo.views.map((role) => sourceRoleLabel(role)).join(' + ') || '—';
      form.appendChild(
        fieldNote(
          `任意传图模式：按所给 ${viewNames} 做多视图视觉外壳交集；缺失维度按已有视图比例推断并写入 warnings。至少 1 张可运行，建议 ≥2 张。`,
        ),
      );
    }
    if (modeInfo.intended === 'three_view' || (modeling && modeling.mode === 'three_view')) {
      const modelDepth =
        (modeling && modeling.grid && modeling.grid.d) ||
        (state.model && state.model.size && state.model.size.d) ||
        null;
      form.appendChild(
        fieldNote(
          `三视图模式下深度由右视图/俯视图决定${modelDepth ? `（当前模型 ${modelDepth} 层）` : ''}；「深度层数」与「浮雕强度」仅用于单图浮雕模式。`,
        ),
      );
    }
  } else if (n === 3) {
    form.append(
      fieldSelect({
        key: 'pin_count',
        label: '贯穿销数量',
        options: [
          { value: 'auto', label: '自动（宽 ≥10 用 2 根）' },
          { value: '1', label: '1 根' },
          { value: '2', label: '2 根' },
          { value: '3', label: '3 根' },
        ],
      }),
      fieldNote('销在「全深度列」中自动选取，影响拆件孔位与装配顺序；修改后需重跑步骤 3–5。爆炸滑杆只改显示位移，不改变整数格几何。'),
    );
  } else if (n === 4) {
    form.append(
      fieldNote(
        '拼接顺序由后端按「物理不可穿透反向拆卸法」自动计算：从装配体出发逐步移除可沿法向/轴向无碰撞抽出的零件，倒序即装配顺序；顺序原则是先内部/锁条骨架 → 主板（后→侧→前）→ 封边 → 卡子。没有可调参数。',
      ),
      fieldNote('不可行时 sequence.json 会如实给出 feasible=false 与 warnings，前端不会伪造顺序。'),
    );
  } else if (n === 5) {
    form.append(
      fieldSelect({
        key: 'paper',
        label: '纸幅',
        options: [
          { value: 'A4', label: 'A4' },
          { value: 'A3', label: 'A3（默认）' },
          { value: 'A2', label: 'A2' },
          { value: 'A1', label: 'A1' },
        ],
      }),
      fieldSelect({
        key: 'paper_orientation',
        label: '纸张方向',
        options: [
          { value: 'landscape', label: '横向' },
          { value: 'portrait', label: '纵向' },
        ],
      }),
      fieldSelect({
        key: 'dpi',
        label: '导出 DPI',
        numeric: true,
        options: [
          { value: '150', label: '150' },
          { value: '200', label: '200' },
          { value: '300', label: '300（默认）' },
        ],
      }),
      fieldSelect({
        key: 'bead_mm',
        label: '豆径（打印比例）',
        numeric: true,
        options: [
          { value: '2.6', label: '2.6 mm' },
          { value: '5', label: '5.0 mm' },
          { value: '10', label: '10 mm' },
        ],
      }),
      fieldNote('单页货架装箱；放不下会自动升纸幅并写入 warnings。请按 100% 比例打印。'),
    );
  } else if (n === 6) {
    form.append(
      fieldSelect({
        key: 'paper',
        label: '纸幅',
        options: [
          { value: 'A4', label: 'A4' },
          { value: 'A3', label: 'A3（默认）' },
          { value: 'A2', label: 'A2' },
          { value: 'A1', label: 'A1' },
        ],
      }),
      fieldSelect({
        key: 'paper_orientation',
        label: '纸张方向',
        options: [
          { value: 'landscape', label: '横向' },
          { value: 'portrait', label: '纵向' },
        ],
      }),
      fieldSelect({
        key: 'dpi',
        label: '导出 DPI',
        numeric: true,
        options: [
          { value: '150', label: '150' },
          { value: '200', label: '200' },
          { value: '300', label: '300（默认）' },
        ],
      }),
      fieldSelect({
        key: 'render_engine',
        label: '三视图渲染',
        options: [
          { value: 'builtin', label: '内置 Pillow 渲染器' },
          { value: 'blender', label: 'Blender（连接器可用时）' },
        ],
      }),
      fieldToggle({ key: 'trim', label: '自动裁剪到内容外接框' }),
      fieldNote('Blender 不可用时自动降级内置渲染并写入 warnings；总图所有数字由同一份 model/parts 数据生成。'),
    );
  }

  const gate = stepGate(state.project, n);
  if (!gate.ok) form.appendChild(fieldNote(`当前不可运行：${gate.reason}`));
}

/* ------------------------------------------------------------------ */
/* 步骤导航                                                            */
/* ------------------------------------------------------------------ */

function displayStatus(n) {
  if (state.running) {
    if (state.running.mode === 'step' && state.running.step === n) return 'running';
    if (state.running.mode === 'all' && getStatus(state.project, n) === 'running') return 'running';
  }
  return getStatus(state.project, n);
}

function stepErrorText(n) {
  const local = state.errors[n];
  if (local && local.message) return local.message;
  const step = getStep(state.project, n);
  return step.error || '';
}

function renderStepNav() {
  const nav = el('step-nav');
  if (!nav) return;
  clear(nav);
  for (const stepMeta of STEPS) {
    const n = stepMeta.n;
    const status = displayStatus(n);
    const step = getStep(state.project, n);
    const gate = stepGate(state.project, n);
    const running = Boolean(state.running);
    const errorText = stepErrorText(n);
    const item = h('div', `step-item${state.selectedStep === n ? ' active' : ''}`);
    item.dataset.step = String(n);
    item.dataset.status = status;

    const head = h('button', 'step-head');
    head.type = 'button';
    head.dataset.selectStep = String(n);
    head.title = `查看步骤 ${n} 预览`;
    head.innerHTML = `
      <span class="step-no">${n}</span>
      <span class="step-titles">
        <span class="step-title">${escapeHtml(stepMeta.title)}</span>
        <span class="step-sub">${escapeHtml(stepMeta.sub)}</span>
      </span>
      <span class="step-badge" data-status="${status}">${escapeHtml(stepBadgeLabel(status))}</span>
    `;
    item.appendChild(head);

    const line = h('div', 'step-line');
    const runBtn = document.createElement('button');
    runBtn.type = 'button';
    runBtn.className = 'btn sm';
    runBtn.dataset.runStep = String(n);
    runBtn.textContent = state.running && state.running.mode === 'step' && state.running.step === n ? '运行中…' : '运行本步';
    runBtn.disabled = running || !gate.ok;
    runBtn.title = gate.ok ? `运行步骤 ${n}` : gate.reason;
    line.appendChild(runBtn);

    const previewBtn = document.createElement('button');
    previewBtn.type = 'button';
    previewBtn.className = 'btn sm ghost';
    previewBtn.dataset.selectStep = String(n);
    previewBtn.textContent = '预览';
    line.appendChild(previewBtn);

    if (step.duration_ms != null) {
      line.appendChild(h('span', 'step-duration', formatDuration(step.duration_ms)));
    }
    item.appendChild(line);

    if (!gate.ok && !running) {
      item.appendChild(h('div', 'step-gate', escapeHtml(gate.reason)));
    }
    if (errorText) {
      const errNode = h('div', 'step-error', escapeHtml(errorText));
      errNode.title = errorText;
      item.appendChild(errNode);
    }
    if (state.staleSteps.has(n) && status === 'done') {
      item.appendChild(h('div', 'step-warn', '上游步骤已重新运行，本步产物可能过时，建议重跑。'));
    }
    if (step.warnings && step.warnings.length) {
      item.appendChild(h('div', 'step-warn', `提示：${escapeHtml(step.warnings[0])}`));
    }
    nav.appendChild(item);
  }
  updateRunControls();
}

function stepBadgeLabel(status) {
  return { idle: '未运行', running: '运行中', done: '成功', error: '失败' }[status] || '未运行';
}

function updateRunControls() {
  const busy = Boolean(state.running);
  const gate = runAllGate(state.project);
  const allGate = gate;
  for (const id of ['btn-run-all', 'btn-run-all-side']) {
    const btn = el(id);
    if (!btn) continue;
    btn.disabled = busy || !allGate.ok;
    btn.title = allGate.ok ? '顺序运行步骤 1–6，失败停在该步' : allGate.reason;
  }
  const runState = el('run-state');
  if (runState) {
    let text = '就绪';
    let tone = '';
    if (busy) {
      text = state.running.mode === 'all' ? '运行中（1–6）' : `运行中（步骤 ${state.running.step}）`;
      tone = 'busy';
    } else if (state.lastRun && state.lastRun.failedAt) {
      text = `失败于步骤 ${state.lastRun.failedAt}`;
      tone = 'error';
    } else if (state.project && STEPS.every((s) => getStatus(state.project, s.n) === 'done')) {
      text = '全部完成';
      tone = 'ok';
    }
    runState.textContent = text;
    runState.dataset.tone = tone;
  }
  const sideBtnLabel = el('btn-run-all-side');
  if (sideBtnLabel) {
    sideBtnLabel.innerHTML = busy
      ? '<span>运行中…</span>'
      : '<svg class="icon"><use href="#i-play"></use></svg><span>运行全部 6 步</span>';
  }
  updateDeleteProjectButton();
}

/* ------------------------------------------------------------------ */
/* 主视图切换                                                          */
/* ------------------------------------------------------------------ */

function setViewVisibility() {
  for (const stepMeta of STEPS) {
    const view = el(`${STEP_IDS[stepMeta.n]}-view`);
    if (view) view.hidden = state.selectedStep !== stepMeta.n;
  }
  qsa('.toolbar-group[data-step-group]').forEach((group) => {
    group.hidden = Number(group.dataset.stepGroup) !== state.selectedStep;
  });
  qsa('.step-item').forEach((item) => {
    item.classList.toggle('active', Number(item.dataset.step) === state.selectedStep);
  });
  const stepMeta = STEP_BY_N[state.selectedStep];
  if (stepMeta) {
    el('view-title').textContent = `步骤 ${state.selectedStep} · ${stepMeta.title}`;
    el('view-sub').textContent = stepMeta.desc;
  }
}

function applyViewerActivity() {
  const threeActive = state.selectedStep;
  const voxel = state.viewers.voxel;
  if (voxel) {
    if (state.selectedStep === 2 && state.step2Mode === '3d' && state.model && voxel.available) voxel.start();
    else voxel.stop();
  }
  const explode = state.viewers.explode;
  if (explode) {
    if (state.selectedStep === 3 && state.partsDoc && explode.available) explode.start();
    else explode.stop();
  }
}

async function selectStep(n, { reload = false } = {}) {
  const stepNo = Number(n);
  if (!STEP_BY_N[stepNo]) return;
  state.selectedStep = stepNo;
  setViewVisibility();
  renderParamPanel();
  renderStepNav();
  applyViewerActivity();
  try {
    await ensureStepData(stepNo, { force: reload });
  } catch (err) {
    // ensureStepData 内部已渲染错误态
  }
  applyViewerActivity();
}

/**
 * 确保当前步骤的数据已加载并渲染。数据永远来自后端；失败显示重试。
 */
async function ensureStepData(n, { force = false } = {}) {
  if (!state.project) {
    renderEmptyState(n);
    return;
  }
  const status = getStatus(state.project, n);
  if (status !== 'done') {
    renderEmptyState(n);
    if (status === 'error') showViewError(n, stepErrorText(n) || '该步骤运行失败', 'run');
    return;
  }
  hideViewError(n);
  if (n === 1) {
    if (force || !state.aiKit) {
      await loadAiData();
    } else {
      renderAiStep();
    }
    return;
  }
  if (n === 2) {
    if (force || !state.model) {
      const ok = await loadModelData();
      if (!ok) return;
    } else {
      renderStep1();
    }
    return;
  }
  if (n === 3) {
    if (force || !state.partsDoc) {
      const ok = await loadPartsData();
      if (!ok) return;
    } else {
      renderStep2();
    }
    return;
  }
  if (n === 4) {
    await loadSequenceData(n, { force });
    return;
  }
  if (n === 5 || n === 6) {
    await loadSheetData(n, { force });
  }
}

/* ------------------------------------------------------------------ */
/* 空态 / 错误态                                                       */
/* ------------------------------------------------------------------ */

function emptyParts(n) {
  const root = el(`step${n}-empty`);
  return {
    root,
    title: el(`step${n}-empty-title`),
    text: el(`step${n}-empty-text`),
    actions: root ? qs('.empty-actions', root) : null,
    button: root ? qs('.empty-actions button', root) : null,
    spinner: root ? qs('.spinner', root) : null,
  };
}

function setEmptyState(n, { title, text, actionLabel, action, loading = false }) {
  const parts = emptyParts(n);
  if (!parts.root) return;
  parts.root.hidden = false;
  if (parts.title) parts.title.textContent = title;
  if (parts.text) parts.text.textContent = text || '';
  if (parts.spinner) parts.spinner.hidden = !loading;
  if (parts.actions) parts.actions.hidden = loading || !actionLabel;
  if (parts.button) {
    parts.button.removeAttribute('data-run-step');
    parts.button.disabled = false;
    parts.button.innerHTML = actionLabel
      ? `<svg class="icon"><use href="#${action && action.icon ? action.icon : 'i-play'}"></use></svg><span>${escapeHtml(actionLabel)}</span>`
      : '';
    parts.button.onclick = action && action.handler ? action.handler : null;
  }
}

function setEmptyLoading(n, title) {
  setEmptyState(n, { title, text: '正在从本地服务读取数据…', loading: true });
}

function hideEmptyState(n) {
  const parts = emptyParts(n);
  if (parts.root) parts.root.hidden = true;
}

function renderEmptyState(n) {
  const project = state.project;
  const stepTitles = {
    1: { title: 'AI 主体解析 · 六视图', text: '上传原图后运行步骤①：Codex 识别主体并生成正/背/左/右/俯/仰六视图（约 2–8 分钟）；也可跳过我手动传图。', action: 'AI 解析并生成六视图' },
    2: { title: '还没有 3D 模型', text: '先完成步骤 1（AI 主体解析·六视图），再运行步骤 2 生成整数体素 3D 模型。', action: '运行步骤 2' },
    3: { title: '还没有拆件数据', text: '先完成步骤 2（3D 立体建模），再运行步骤 3：挖空中空，生成六面主板 + 锁条/卡子/封边/键互锁件与多方向爆炸图。', action: '运行步骤 3' },
    4: { title: '还没有拼接顺序图', text: '先完成步骤 3（拆件/爆炸图），再运行步骤 4：按物理不可穿透反向拆卸计算装配顺序。', action: '运行步骤 4' },
    5: { title: '还没有零件排版图', text: '先完成步骤 4（拼接顺序图），再运行步骤 5：把全部零件排到单页图纸上。', action: '运行步骤 5' },
    6: { title: '还没有标准总图', text: '先完成步骤 5（零件排版图），再运行步骤 6：生成含三视图、爆炸图、摆豆区与色号用量表的单页总图。', action: '运行步骤 6' },
  };
  const meta = stepTitles[n] || stepTitles[1];
  if (!project) {
    if (n === 1) {
      const multiMode = effectiveUploadMode(sourcesOfProject(), state.settings) === 'multi_view';
      setEmptyState(1, {
        title: '上传角色原画开始',
        text: multiMode
          ? '任意传图模式：最多 6 张不同方向照片，至少 1 张即可作为步骤① AI 输入。没有项目时会自动创建。'
          : '三视图模式：上传正面原图（必填）；右视图 / 俯视图可选。没有项目时会自动创建。',
        actionLabel: multiMode ? '上传第 1 张' : '上传正面原图',
        action: { icon: 'i-upload', handler: () => openUploadPicker(preferredUploadRole()) },
      });
      return;
    }
    setEmptyState(n, meta);
    return;
  }
  if (n === 1) {
    const sources = sourcesOfProject();
    const hasAny = Object.keys(sources).length > 0;
    if (!hasAny) {
      setEmptyState(1, {
        title: '还没有上传原图',
        text: '步骤① AI 解析需要至少 1 张上传原图（优先使用正面）。上传后即可运行 AI 解析，或直接「跳过我手动传图」。',
        actionLabel: '上传原图',
        action: { icon: 'i-upload', handler: () => openUploadPicker(preferredUploadRole()) },
      });
      return;
    }
    if (state.running) {
      setEmptyState(1, { title: '正在调用 AI 解析…', loading: true });
      return;
    }
    const status = getStatus(project, 1);
    const gate = stepGate(project, 1);
    setEmptyState(1, {
      title: status === 'error' ? '步骤 1 运行失败' : '原图已就绪，等待 AI 解析',
      text: gate.ok
        ? `运行步骤①：Codex 识别主体并生成六视图（约 2–8 分钟，请勿关闭页面）；也可点「跳过我手动传图」让步骤② 直接用上传图建模。`
        : gate.reason,
      actionLabel: 'AI 解析并生成六视图',
      action: { handler: () => runStep(1) },
    });
    return;
  }
  // 步骤 2–6：前置完成则直接运行本步，否则先跑前置步
  const prereq = n - 1;
  const preDone = getStatus(project, prereq) === 'done';
  const status = getStatus(project, n);
  setEmptyState(n, {
    title: status === 'error' ? `步骤 ${n} 运行失败` : meta.title,
    text: status === 'error' ? (state.errors[n] && state.errors[n].message) || `步骤 ${n} 运行失败，可重试。` : meta.text,
    actionLabel: preDone ? meta.action : `先运行步骤 ${prereq}`,
    action: { handler: () => runStep(preDone ? n : prereq) },
  });
}

function showViewError(n, message, kind = 'run') {
  state.errors[n] = { kind, message };
  const box = el(`step${n}-error`);
  const text = el(`step${n}-error-text`);
  if (text) text.textContent = message;
  if (box) box.hidden = false;
  const empty = emptyParts(n);
  if (empty.root) empty.root.hidden = true;
}

function hideViewError(n) {
  const box = el(`step${n}-error`);
  if (box) box.hidden = true;
}

/* ------------------------------------------------------------------ */
/* 图片查看器（缩放/平移）                                              */
/* ------------------------------------------------------------------ */

class ImageViewer {
  constructor(container, img, { pixelated = false, onZoom = null, onError = null } = {}) {
    this.container = container;
    this.img = img;
    this.scale = 1;
    this.tx = 0;
    this.ty = 0;
    this._url = '';
    this._loaded = false;
    this._userMoved = false;
    this.onZoom = onZoom;
    this.onError = onError;
    container.classList.toggle('pixelated', Boolean(pixelated));
    this._bindEvents();
    this._ro = new ResizeObserver(() => {
      if (!this._userMoved && this._loaded) this.fit();
    });
    this._ro.observe(container);
  }

  _bindEvents() {
    const c = this.container;
    c.addEventListener(
      'wheel',
      (event) => {
        if (!this._loaded) return;
        event.preventDefault();
        const rect = c.getBoundingClientRect();
        const factor = Math.exp(-event.deltaY * 0.0016);
        this.zoomAt(this.scale * factor, event.clientX - rect.left, event.clientY - rect.top);
      },
      { passive: false },
    );

    let drag = null;
    c.addEventListener('pointerdown', (event) => {
      if (!this._loaded || event.button !== 0) return;
      drag = { x: event.clientX, y: event.clientY, tx: this.tx, ty: this.ty, moved: false };
      c.classList.add('dragging');
      if (c.setPointerCapture) c.setPointerCapture(event.pointerId);
    });
    c.addEventListener('pointermove', (event) => {
      if (!drag) return;
      const dx = event.clientX - drag.x;
      const dy = event.clientY - drag.y;
      if (Math.abs(dx) + Math.abs(dy) > 2) drag.moved = true;
      this.tx = drag.tx + dx;
      this.ty = drag.ty + dy;
      if (drag.moved) this._userMoved = true;
      this.apply();
    });
    const endDrag = () => {
      if (!drag) return;
      drag = null;
      c.classList.remove('dragging');
    };
    c.addEventListener('pointerup', endDrag);
    c.addEventListener('pointercancel', endDrag);
    c.addEventListener('pointerleave', endDrag);
    c.addEventListener('dblclick', (event) => {
      if (!this._loaded) return;
      if (this.scale > 1.2) {
        this.fit();
      } else {
        const rect = c.getBoundingClientRect();
        this.zoomAt(2, event.clientX - rect.left, event.clientY - rect.top);
      }
    });
  }

  setSrc(url, { force = false } = {}) {
    if (!url) return;
    if (!force && url === this._url && this._loaded) return;
    this._url = url;
    this._loaded = false;
    this.img.onload = () => {
      this._loaded = true;
      this._userMoved = false;
      this.fit();
    };
    this.img.onerror = () => {
      if (url.includes('?')) {
        this.img.onerror = null;
        this.img.src = url.split('?')[0];
        return;
      }
      this._loaded = false;
      if (this.onError) this.onError(url);
    };
    this.img.src = url;
  }

  clear() {
    this._url = '';
    this._loaded = false;
    this.img.removeAttribute('src');
    this.scale = 1;
    this.tx = 0;
    this.ty = 0;
  }

  isLoaded() {
    return this._loaded && this.img.naturalWidth > 0;
  }

  fit() {
    if (!this.isLoaded()) return;
    const cw = this.container.clientWidth;
    const ch = this.container.clientHeight;
    if (!cw || !ch) return;
    const iw = this.img.naturalWidth;
    const ih = this.img.naturalHeight;
    const scale = Math.min(cw / iw, ch / ih) * 0.96;
    this.scale = scale;
    this.tx = (cw - iw * scale) / 2;
    this.ty = (ch - ih * scale) / 2;
    this._userMoved = false;
    this.apply();
  }

  actualSize() {
    if (!this.isLoaded()) return;
    const cw = this.container.clientWidth;
    const ch = this.container.clientHeight;
    this.scale = 1;
    this.tx = (cw - this.img.naturalWidth) / 2;
    this.ty = (ch - this.img.naturalHeight) / 2;
    this._userMoved = true;
    this.apply();
  }

  zoomAt(nextScale, px, py) {
    if (!this.isLoaded()) return;
    const scale = Math.min(24, Math.max(0.02, nextScale));
    const wx = (px - this.tx) / this.scale;
    const wy = (py - this.ty) / this.scale;
    this.tx = px - wx * scale;
    this.ty = py - wy * scale;
    this.scale = scale;
    this._userMoved = true;
    this.apply();
  }

  zoomBy(factor) {
    const cw = this.container.clientWidth;
    const ch = this.container.clientHeight;
    this.zoomAt(this.scale * factor, cw / 2, ch / 2);
  }

  apply() {
    this.img.style.transform = `translate3d(${this.tx}px, ${this.ty}px, 0) scale(${this.scale})`;
    if (this.onZoom) this.onZoom(this.scale);
  }

  destroy() {
    this._ro.disconnect();
  }
}

function ensureAiViewer() {
  if (state.aiViewer) return state.aiViewer;
  state.aiViewer = new ImageViewer(el('ai-viewer'), el('ai-img'), {
    onError: () => showViewError(1, 'AI 六视图加载失败（检查 step1/ai/views 产物）', 'load'),
  });
  return state.aiViewer;
}

function ensureFrontViewer() {
  if (state.frontViewer) return state.frontViewer;
  state.frontViewer = new ImageViewer(el('front-view-wrap'), el('front-img'), {
    pixelated: true,
    onError: () => showViewError(2, '格稿 PNG 加载失败（服务端未提供 step2/front.png？）', 'load'),
  });
  return state.frontViewer;
}

function sheetViewerEls(n) {
  if (n === 4) return { container: 'sequence-viewer', img: 'sequence-img' };
  if (n === 5) return { container: 'sheet-parts-viewer', img: 'sheet-parts-img' };
  return { container: 'sheet-final-viewer', img: 'sheet-final-img' };
}

function ensureSheetViewer(n) {
  if (state.imageViewers[n]) return state.imageViewers[n];
  const elsForStep = sheetViewerEls(n);
  const container = el(elsForStep.container);
  const img = el(elsForStep.img);
  const viewer = new ImageViewer(container, img, {
    onZoom: (scale) => {
      const level = el(`zoom-level-${n}`);
      if (level) level.textContent = pct(scale);
    },
    onError: () => {
      showViewError(n, '图片加载失败，请重试或检查后端产物。', 'load');
      container.hidden = true;
    },
  });
  state.imageViewers[n] = viewer;
  return viewer;
}

function zoomSheet(n, action) {
  const viewer = ensureSheetViewer(n);
  if (!viewer.isLoaded()) return;
  if (action === 'in') viewer.zoomBy(1.25);
  else if (action === 'out') viewer.zoomBy(0.8);
  else if (action === 'fit') viewer.fit();
  else if (action === '100') viewer.actualSize();
}

/* ------------------------------------------------------------------ */
/* 步骤 2：3D 模型                                                     */
/* ------------------------------------------------------------------ */

function ensureVoxelViewer() {
  if (state.viewers.voxel) return state.viewers.voxel;
  // 防重入：WebGL 初始化失败时构造器会同步回调 onError；
  // 如果回调里再次 renderStep1 → ensureVoxelViewer 会无限递归（Maximum call stack size exceeded）。
  if (state.viewerCreating) return null;
  state.viewerCreating = true;
  try {
    const viewer = new VoxelViewer(el('viewer-3d'), {
      onError: (err) => {
        // 延迟到构造器返回、viewer 实例已写入 state 之后，再走降级逻辑
        window.setTimeout(() => {
          showViewError(2, `3D 视图初始化失败：${errText(err)}。可切换到「格稿 PNG」查看。`, 'load');
          if (hasFrontArtifact()) {
            toast('当前环境 WebGL 不可用，已切换到格稿 PNG', 'warn', 6000);
            setStep1Mode('front');
          }
        }, 0);
      },
    });
    state.viewers.voxel = viewer;
    return viewer;
  } finally {
    state.viewerCreating = false;
  }
}

/* ------------------------------------------------------------------ */
/* 步骤① AI 主体解析 · 六视图                                          */
/* ------------------------------------------------------------------ */

async function fetchArtifactText(project, projectId, n, key) {
  const url = stepArtifactUrl(project, projectId, n, key);
  if (!url) return { ok: false, error: '后端没有返回该产物路径' };
  try {
    const res = await fetch(url, { cache: 'no-store' });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return { ok: true, value: await res.text() };
  } catch (err) {
    return { ok: false, error: errText(err) };
  }
}

async function loadAiData() {
  if (!state.projectId || !state.project) return false;
  state.aiFetching = true;
  setEmptyLoading(1, '正在加载 AI 解析产物…');
  try {
    const project = state.project;
    state.aiViews = aiViewEntries(project);
    if (!state.aiSelectedRole || !state.aiViews.some((item) => item.role === state.aiSelectedRole)) {
      state.aiSelectedRole = state.aiViews[0] ? state.aiViews[0].role : 'front';
    }
    const [kitRes, analysisRes, mdRes, logRes] = await Promise.all([
      fetchArtifactText(project, state.projectId, 1, 'kit'),
      fetchArtifactText(project, state.projectId, 1, 'analysis'),
      fetchArtifactText(project, state.projectId, 1, 'analysis_md'),
      fetchArtifactText(project, state.projectId, 1, 'log'),
    ]);
    const kitParsed = kitRes.ok ? safeJsonParse(kitRes.value) : null;
    state.aiKit = kitParsed && kitParsed.ok ? kitParsed.value : null;
    const analysisParsed = analysisRes.ok ? safeJsonParse(analysisRes.value) : null;
    state.aiAnalysis =
      (analysisParsed && analysisParsed.ok ? analysisParsed.value : null) ||
      (state.aiKit && state.aiKit.analysis) || null;
    state.aiAnalysisMd = mdRes.ok ? mdRes.value : '';
    state.aiLogText = logRes.ok ? logRes.value : '';
    state.aiFetching = false;
    hideViewError(1);
    renderAiStep();
    return true;
  } catch (err) {
    state.aiFetching = false;
    showViewError(1, `AI 产物加载失败：${errText(err)}`, 'load');
    return false;
  }
}

function aiViewUrl(role) {
  const entry = state.aiViews.find((item) => item.role === role);
  if (!entry || !state.projectId) return '';
  const version =
    (state.project && state.project.steps && state.project.steps['1'] && (state.project.steps['1'].finished_at || state.project.steps['1'].duration_ms)) ||
    (state.project && state.project.updated_at) ||
    '';
  return withCacheBust(artifactUrl(state.projectId, entry.path), version);
}

function renderAiStep() {
  const project = state.project;
  if (!project) {
    renderEmptyState(1);
    return;
  }
  const status = getStatus(project, 1);
  if (status !== 'done') {
    renderEmptyState(1);
    if (status === 'error') showViewError(1, stepErrorText(1) || 'AI 解析失败', 'run');
    return;
  }
  hideEmptyState(1);
  hideViewError(1);
  const viewer = el('ai-viewer');
  const img = el('ai-img');
  const selected = state.aiViews.some((item) => item.role === state.aiSelectedRole)
    ? state.aiSelectedRole
    : state.aiViews[0] && state.aiViews[0].role;
  if (viewer && img && selected) {
    viewer.hidden = false;
    img.alt = `AI 六视图 · ${sourceRoleLabel(selected)}`;
    // 用统一的 ImageViewer 做 fit / 缩放 / 拖拽（Mac 高 DPI/浏览器缩放下自动适配容器）
    ensureAiViewer().setSrc(aiViewUrl(selected), { force: true });
  }
  el('step1-overlay').hidden = false;
  const badge = el('step1-badge');
  if (badge) {
    badge.hidden = false;
    const kit = state.aiKit || {};
    badge.textContent = `AI 六视图 · ${state.aiViews.length} 张 · ${kit.provider || (state.settings.ai_provider || '—')}`;
  }
  renderAiRail();
}

function renderAiRail() {
  const project = state.project;
  const step = getStep(project, 1);
  const stats = (step && step.stats) || (state.aiKit && state.aiKit.stats) || {};
  const kit = state.aiKit || {};
  const analysis = state.aiAnalysis || {};
  const provider = kit.provider || stats.provider || (state.settings.ai_provider || '—');
  const providerEl = el('step1-provider');
  if (providerEl) providerEl.textContent = `· ${provider}`;

  const analysisBox = el('step1-analysis');
  if (analysisBox) {
    clear(analysisBox);
    if (kit.skipped) {
      analysisBox.appendChild(h('div', 'rail-empty muted', '已跳过 AI：步骤② 将使用你手动上传的视图建模。'));
    } else if (!state.aiAnalysis && !state.aiKit) {
      analysisBox.appendChild(h('div', 'rail-empty muted', 'AI 产物读取失败或无产物。'));
    } else {
      const palette = Array.isArray(analysis.palette) ? analysis.palette : [];
      const parts = Array.isArray(analysis.parts) ? analysis.parts : [];
      const proportions = analysis.proportions && typeof analysis.proportions === 'object' ? analysis.proportions : {};
      const pctText = Object.entries(proportions)
        .slice(0, 4)
        .map(([key, value]) => `${key}=${value}`)
        .join(' · ');
      analysisBox.append(
        statRow('主体', analysis.subject_name || kit.subject || stats.subject || '—'),
        statRow('描述', analysis.subject_description || '—'),
        statRow('风格', analysis.style || '—'),
        statRow('部件', `${parts.length} 个${parts.length ? `（${parts.slice(0, 4).map((p) => p.name || p.description || '—').join('、')}）` : ''}`),
        statRow('配色', `${palette.length} 色${palette.length ? `（${palette.slice(0, 6).map((c) => c.hex || c.color || '—').join(' ')}）` : ''}`),
      );
      if (pctText) analysisBox.appendChild(statRow('比例', pctText));
      if (analysis.asymmetry) analysisBox.appendChild(statRow('非对称', analysis.asymmetry));
      if (analysis.notes) analysisBox.appendChild(statRow('备注', analysis.notes));
    }
  }

  const viewsBox = el('step1-views');
  const viewsCount = el('step1-views-count');
  if (viewsCount) viewsCount.textContent = state.aiViews.length ? `· ${state.aiViews.length}/6` : '';
  if (viewsBox) {
    clear(viewsBox);
    if (!state.aiViews.length) {
      viewsBox.appendChild(h('div', 'rail-empty muted', '暂无视图'));
    } else {
      for (const entry of state.aiViews) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = `ai-thumb${entry.role === state.aiSelectedRole ? ' active' : ''}`;
        btn.dataset.aiRole = entry.role;
        btn.title = `预览${sourceRoleLabel(entry.role)}`;
        const thumb = document.createElement('img');
        thumb.alt = sourceRoleLabel(entry.role);
        thumb.loading = 'lazy';
        setImageWithFallback(thumb, aiViewUrl(entry.role));
        const label = document.createElement('span');
        label.textContent = sourceRoleLabel(entry.role);
        btn.append(thumb, label);
        viewsBox.appendChild(btn);
      }
    }
  }

  const runInfo = el('step1-run-info');
  if (runInfo) {
    clear(runInfo);
    runInfo.append(
      statRow('提供者', provider),
      statRow('视图数', String(state.aiViews.length || stats.views || 0)),
      statRow('主体', kit.subject || stats.subject || '—'),
      statRow('耗时', stats.duration_ms != null ? formatDuration(stats.duration_ms) : '—'),
      statRow('输入图', stats.source_image || kit.source_image || '—'),
    );
  }
  const logEl = el('step1-log');
  if (logEl) {
    const logText = state.aiLogText || (state.aiKit && Array.isArray(state.aiKit.warnings) ? state.aiKit.warnings.join('\n') : '');
    if (logText) {
      logEl.hidden = false;
      logEl.textContent = logText.slice(-4000);
    } else {
      logEl.hidden = true;
      logEl.textContent = '';
    }
  }

  const warnCard = el('step1-warn-card');
  const warnBox = el('step1-warnings');
  const warnings = dedupeStrings([
    ...(kit.warnings || []),
    ...(step && Array.isArray(step.warnings) ? step.warnings : []),
    ...(state.aiAnalysis && state.aiAnalysis.notes ? [] : []),
  ]);
  if (warnCard && warnBox) {
    clear(warnBox);
    warnCard.hidden = warnings.length === 0;
    for (const warning of warnings.slice(0, 6)) warnBox.appendChild(h('li', '', escapeHtml(warning)));
  }

  renderDownloadList(el('step1-downloads'), 1, artifactsForStep(project, 1));
}

function selectAiView(role) {
  if (!role) return;
  state.aiSelectedRole = role;
  renderAiStep();
}

async function skipAiAndRun() {
  if (!state.projectId || !state.project) {
    toast('请先上传原图创建项目', 'warn');
    return;
  }
  if (state.running) {
    toast('正在运行，请等待完成', 'warn');
    return;
  }
  try {
    if (state.settings.ai_provider !== 'off') {
      const res = await api.updateSettings(state.projectId, { ai_provider: 'off' });
      if (res && res.settings) state.settings = { ...DEFAULT_SETTINGS, ...res.settings };
      state.settings.ai_provider = 'off';
      if (state.project) state.project.settings = { ...(state.project.settings || {}), ai_provider: 'off' };
      renderAiStep();
      renderParamPanel();
    }
    toast('已跳过 AI：步骤① 生成空 kit，步骤② 将使用手动上传视图', 'ok', 6000);
    await runStep(1);
  } catch (err) {
    toast(`跳过 AI 失败：${errText(err)}`, 'error', 7000);
  }
}

function hasFrontArtifact() {
  if (!state.project) return false;
  return Boolean(artifactsForStep(state.project, 2).front);
}

async function loadModelData({ background = false } = {}) {
  if (!state.projectId) return false;
  state.modelLoad = 'loading';
  renderSourceCard();
  if (!background) setEmptyLoading(2, '正在加载 3D 模型…');
  try {
    const res = await api.getModel(state.projectId);
    state.model = res.model || null;
    if (!state.model) throw new Error('后端返回的 model 为空');
    state.modelLoad = 'loaded';
    hideViewError(2);
    state.errors[2] = state.errors[2] && state.errors[2].kind === 'run' ? state.errors[2] : null;
    renderStep1();
    // model 到位后刷新原图卡片「实际建模」行（此前可能仍是加载中/未加载状态）
    renderSourceCard();
    return true;
  } catch (err) {
    state.modelLoad = 'error';
    if (!background) {
      showViewError(2, `模型加载失败：${errText(err)}`, 'load');
      setStatus('模型加载失败', 'error');
    }
    renderSourceCard();
    return false;
  }
}

function renderStep1() {
  const project = state.project;
  if (!project || getStatus(project, 2) !== 'done' || !state.model) {
    renderEmptyState(2);
    return;
  }
  hideEmptyState(2);
  hideViewError(2);

  const mode = state.step2Mode;
  const frontAvailable = hasFrontArtifact();
  qsa('[data-step2-mode="front"]').forEach((btn) => {
    btn.disabled = !frontAvailable;
    btn.title = frontAvailable ? '切换正视格稿 PNG' : '服务端没有提供 step2/front.png';
  });

  const viewer = ensureVoxelViewer();
  if (!viewer) {
    // 正在构造中（不会发生在正常路径），下一帧重试
    window.setTimeout(() => renderStep1(), 50);
    return;
  }
  if (mode === 'front' && frontAvailable) {
    el('viewer-3d').hidden = true;
    el('front-view-wrap').hidden = false;
    el('step2-overlay').hidden = true;
    viewer.stop();
    const url = stepArtifactUrl(project, state.projectId, 2, 'front');
    ensureFrontViewer().setSrc(url);
    const badge = el('step2-badge');
    badge.hidden = false;
    badge.textContent = '格稿 PNG';
    applyViewerActivity();
    renderStep1Rail([]);
    return;
  }

  if (!viewer.available) {
    if (frontAvailable) {
      toast('当前环境 WebGL 不可用，已切换到格稿 PNG', 'warn', 6000);
      setStep1Mode('front');
      return;
    }
    showViewError(2, '当前环境不支持 WebGL，且后端没有提供格稿 PNG。', 'load');
    renderEmptyState(2);
    return;
  }

  el('front-view-wrap').hidden = true;
  el('viewer-3d').hidden = false;
  el('step2-overlay').hidden = false;
  const built = viewer.setModel(state.model);
  state.modelRenderWarnings = built.warnings || [];
  const badge = el('step2-badge');
  badge.hidden = false;
  badge.textContent = `3D 体素 · ${formatNumber(built.voxels.length)} 格`;
  applyViewerActivity();
  renderStep1Rail(built.warnings || []);
}

function statRow(label, value) {
  const row = h('div', 'stat-row');
  row.append(h('span', 'stat-label', escapeHtml(label)), h('span', 'stat-val', escapeHtml(String(value))));
  return row;
}

function renderStep1Rail(extraWarnings = []) {
  const container = el('step2-stats');
  const project = state.project;
  clear(container);
  const step = getStep(project, 2);
  if (!state.model) {
    container.appendChild(h('div', 'rail-empty muted', '暂无模型数据'));
    clear(el('step2-colors'));
    el('step2-colors').appendChild(h('div', 'rail-empty muted', '暂无数据'));
    el('step2-color-count').textContent = '';
    el('step2-warn-card').hidden = true;
    return;
  }
  const stats = state.model.stats || step.stats || {};
  const size = state.model.size || {};
  const grid = state.model.grid || {};
  const modeling = modelingInfo(state.model);
  const modelingLabelInfo = modelingLabel(modeling);
  container.append(
    statRow('建模依据', modelingLabelInfo ? modelingLabelInfo.modeText : '未标注（旧版产物）'),
    statRow(
      '使用视图',
      modeling && modeling.views.length
        ? modeling.views.map((role) => (SOURCE_ROLE_MAP[role] ? SOURCE_ROLE_MAP[role].short : role)).join(' + ')
        : '—',
    ),
    statRow('建模图源', modelingSourceInfo(state.model).label),
    ...(modeling && modeling.mode === 'three_view' && modeling.inferredViews.length
      ? [statRow('推定视图', modeling.inferredViews.map((value) => inferredViewLabel(value)).join('、'))]
      : []),
    statRow('体素总数', stats.beads_total != null ? formatNumber(stats.beads_total) : formatNumber((state.model.voxels || []).length)),
    ...(Array.isArray(stats.view_checks) && stats.view_checks.length
      ? [
          statRow(
            '视图校验',
            (() => {
              const checked = stats.view_checks
                .map((item) => {
                  const role = item && item.role ? sourceRoleLabel(item.role) : '?';
                  const diff = Number.isFinite(Number(item && item.diff_ratio)) ? `${(Number(item.diff_ratio) * 100).toFixed(1)}%` : '—';
                  const color = Number.isFinite(Number(item && item.color_match_ratio)) ? `${(Number(item.color_match_ratio) * 100).toFixed(0)}%色` : '';
                  return `${role}${diff}${color ? `/${color}` : ''}`;
                })
                .join(' · ');
              const checkedRoles = stats.view_checks.map((item) => item && item.role).filter(Boolean);
              const unused = Object.keys(sourcesOfProject(project)).filter((role) => !checkedRoles.includes(role));
              return `${checked}${unused.length ? ` · 未使用：${unused.map((role) => sourceRoleLabel(role)).join('、')}` : ''}`;
            })(),
          ),
        ]
      : []),
    statRow('尺寸 W×H×D', `${formatNumber(size.w)} × ${formatNumber(size.h)} × ${formatNumber(size.d)}`),
    statRow('目标格数', grid.max_grid != null ? `${formatNumber(grid.max_grid)} 格` : '—'),
    statRow('建模模式', grid.mode === 'flat' ? '平板' : grid.mode === 'relief' ? '浮雕' : '—'),
    statRow('使用色数', stats.colors_used != null ? `${formatNumber(stats.colors_used)} 色` : '—'),
    statRow('豆板估算', stats.boards_estimate != null ? `${formatNumber(stats.boards_estimate)} 块（29×29）` : '—'),
    statRow('豆径', stats.bead_mm != null ? `${Number(stats.bead_mm)} mm` : '—'),
  );

  const colorsBox = el('step2-colors');
  clear(colorsBox);
  const byColor = Array.isArray(stats.by_color) ? stats.by_color : [];
  el('step2-color-count').textContent = byColor.length ? `${byColor.length} 色` : '';
  if (!byColor.length) {
    colorsBox.appendChild(h('div', 'rail-empty muted', '暂无逐色统计'));
  } else {
    for (const color of byColor.slice(0, 40)) {
      const row = h('div', 'color-row');
      const swatch = h('span', 'swatch');
      swatch.style.background = color.hex || '#666';
      row.append(
        swatch,
        h('span', 'color-code', escapeHtml(color.code || '—')),
        h('span', 'color-count', formatNumber(color.count || 0)),
      );
      colorsBox.appendChild(row);
    }
    if (byColor.length > 40) colorsBox.appendChild(h('div', 'rail-empty muted', `仅显示前 40 色（共 ${byColor.length} 色）`));
  }

  // 后端会把同一批 warnings 同时写进 model.json 与 meta.steps[1]，这里去重
  const warnings = dedupeStrings([...(Array.isArray(state.model.warnings) ? state.model.warnings : []), ...(step.warnings || []), ...extraWarnings]);
  const warnCard = el('step2-warn-card');
  const warnList = el('step2-warnings');
  clear(warnList);
  if (warnings.length) {
    warnCard.hidden = false;
    for (const warning of warnings.slice(0, 12)) warnList.appendChild(h('li', null, escapeHtml(warning)));
  } else {
    warnCard.hidden = true;
  }
}

function setStep1Mode(mode) {
  state.step2Mode = mode === 'front' ? 'front' : '3d';
  qsa('[data-step2-mode]').forEach((btn) => {
    btn.classList.toggle('active', btn.dataset.step2Mode === state.step2Mode);
  });
  renderStep1();
  applyViewerActivity();
}

/* ------------------------------------------------------------------ */
/* 步骤 3：爆炸图                                                      */
/* ------------------------------------------------------------------ */

function ensureExplodeViewer() {
  if (state.viewers.explode) return state.viewers.explode;
  const viewer = new ExplodeViewer(el('viewer-explode'), {
    onSelect: (partId) => selectPart(partId, { fromViewer: true }),
    onError: (err) => showViewError(3, `3D 爆炸图初始化失败：${errText(err)}`, 'load'),
  });
  state.viewers.explode = viewer;
  return viewer;
}

async function loadPartsData() {
  if (!state.projectId) return false;
  setEmptyLoading(3, '正在加载拆件数据…');
  try {
    const res = await api.getParts(state.projectId);
    state.partsDoc = res.parts || null;
    state.explodedDoc = res.exploded || null;
    if (!state.partsDoc && !state.explodedDoc) throw new Error('后端返回的 parts 为空');
    if (!state.model) {
      try {
        const modelRes = await api.getModel(state.projectId);
        state.model = modelRes.model || null;
        state.modelLoad = state.model ? 'loaded' : 'error';
      } catch {
        state.modelLoad = 'error';
        /* 爆炸图颜色可退回零件 localPalette */
      }
      renderSourceCard();
    }
    hideViewError(3);
    renderStep2();
    return true;
  } catch (err) {
    showViewError(3, `拆件数据加载失败：${errText(err)}`, 'load');
    setStatus('拆件数据加载失败', 'error');
    return false;
  }
}

function builtParts() {
  if (!state.partsDoc) return [];
  return buildExplodeParts(state.partsDoc, state.explodedDoc, state.model);
}

function renderStep2() {
  const project = state.project;
  if (!project || getStatus(project, 3) !== 'done' || (!state.partsDoc && !state.explodedDoc)) {
    renderEmptyState(3);
    return;
  }
  hideEmptyState(3);
  hideViewError(3);
  el('step3-overlay').hidden = false;
  const viewer = ensureExplodeViewer();
  if (!viewer.available) {
    showViewError(3, '当前环境不支持 WebGL，无法显示可旋转爆炸图；可查看零件清单与下载步骤 4 排版图。', 'load');
    renderStep2Rail();
    return;
  }
  const parts = viewer.setData(state.partsDoc, state.explodedDoc, state.model, { explode: 1 });
  state.selectedPartId = null;
  const badge = el('step3-badge');
  badge.hidden = false;
  badge.textContent = `爆炸图 · ${parts.length} 件`;
  el('explode-slider').value = '1';
  el('explode-value').textContent = '100%';
  el('explode-labels').checked = viewer.getLabelsVisible();
  applyViewerActivity();
  renderStep2Rail(parts);
}

function renderStep2Rail(parts = null) {
  const built = parts || builtParts();
  const project = state.project;
  const step = getStep(project, 3);
  const stats = (state.partsDoc && state.partsDoc.stats) || step.stats || {};
  const decomp = decompInfo(state.partsDoc);
  const kindCounts = countPartKinds(built);
  const statsBox = el('step3-stats');
  clear(statsBox);
  const totalBeads = built.reduce((sum, part) => sum + part.beads, 0);
  const interlockSum = built.reduce((sum, part) => sum + (part.interlockCount || 0), 0);
  const interlockEdges = decomp && decomp.interlock_edges != null ? decomp.interlock_edges : interlockSum;

  if (decomp) {
    // v2 盒式壳体：decomp 优先，缺失的单项用实际零件数兜底
    const kindCount = (key) => (decomp[key] != null ? decomp[key] : kindCounts[key] || 0);
    statsBox.append(
      statRow('零件总数', formatNumber(decomp.total_parts != null ? decomp.total_parts : built.length)),
      statRow('壳层颗数', decomp.shell_beads != null ? formatNumber(decomp.shell_beads) : formatNumber(totalBeads)),
      statRow('挖空中空', decomp.hollow_removed != null ? `${formatNumber(decomp.hollow_removed)} 颗` : '—'),
      statRow('主板 / 锁条', `${formatNumber(kindCount('panels'))} / ${formatNumber(kindCount('ties'))}`),
      statRow('卡子 / 封边 / 键', `${formatNumber(kindCount('clips'))} / ${formatNumber(kindCount('edges'))} / ${formatNumber(kindCount('keys'))}`),
      statRow('互锁连接', `${formatNumber(interlockEdges)} 处`),
      statRow('使用色数', Array.isArray(stats.by_color) ? `${formatNumber(stats.by_color.length)} 色` : '—'),
    );
    const hollow = decomp.hollow_removed || 0;
    statsBox.appendChild(
      h(
        'div',
        'rail-note',
        escapeHtml(
          hollow > 0
            ? `内部中空已挖掉 ${formatNumber(hollow)} 颗（中空不留豆，仅按 shell 表面计颗数）。`
            : '盒式壳体拆件：模型过薄时中空/互锁会自动降级，详见 warnings。',
        ),
      ),
    );
  } else {
    // v1 旧数据优雅降级
    const pins = built.filter((part) => part.kind === 'pin');
    const plates = built.filter((part) => part.kind !== 'pin');
    statsBox.append(
      statRow('零件总数', stats.parts_total != null ? formatNumber(stats.parts_total) : formatNumber(built.length)),
      statRow('平面件 / 销', `${formatNumber(plates.length)} / ${formatNumber(pins.length)}`),
      statRow('零件颗数合计', stats.beads_total != null ? formatNumber(stats.beads_total) : formatNumber(totalBeads)),
      statRow('使用色数', Array.isArray(stats.by_color) ? `${formatNumber(stats.by_color.length)} 色` : '—'),
    );
    statsBox.appendChild(h('div', 'rail-note', '旧版拆件数据（v1 逐层切片）；运行步骤 3 可升级为盒式壳体 v2。'));
  }

  // 零件清单：kind 徽标 / 尺寸 / 颗数 / 互锁数
  const list = el('parts-list');
  clear(list);
  el('parts-count').textContent = built.length ? `${built.length} 件` : '';
  if (!built.length) {
    list.appendChild(h('div', 'rail-empty muted', '暂无零件'));
  } else {
    for (const part of built) {
      const kind = part.kind || 'plate';
      const card = document.createElement('button');
      card.type = 'button';
      card.className = 'part-card';
      card.dataset.partId = part.id;
      const dirText = Array.isArray(part.insertDir) ? ` · 装入方向 [${part.insertDir.join(',')}]` : '';
      const lockText = part.interlockCount ? ` · 互锁 ${part.interlockCount} 处` : '';
      card.title = `${part.id} ${part.name} · ${part.kindLabel || partKindLabel(kind)} · ${part.plane} · ${part.cols}×${part.rows} · ${part.beads} 颗${lockText}${dirText}`;

      const name = h('span', 'part-meta');
      name.append(
        h('span', 'part-name', escapeHtml(part.name || part.id)),
        h(
          'span',
          'part-dims',
          `${escapeHtml(part.plane)} · ${part.cols}×${part.rows}${part.layer != null ? ` · 层 ${part.layer}` : ''}${part.qty > 1 ? ` · ×${part.qty}` : ''}`,
        ),
      );
      card.append(
        h('span', 'part-id', escapeHtml(part.id)),
        h('span', `part-kind kind-${escapeHtml(kind)}`, escapeHtml(part.kindLabel || partKindLabel(kind))),
        name,
      );
      if (part.interlockCount > 0) {
        const partners = (part.interlocks || []).map((link) => link.with).filter(Boolean);
        const lockChip = h('span', 'part-lock', escapeHtml(`锁 ${part.interlockCount}`));
        lockChip.title = partners.length ? `互锁：${partners.join('、')}` : `互锁 ${part.interlockCount} 处`;
        card.appendChild(lockChip);
      }
      card.appendChild(h('span', 'part-beads', formatNumber(part.beads)));
      card.addEventListener('click', () => selectPart(part.id, { toggle: true }));
      list.appendChild(card);
    }
  }

  // 装配顺序（v2 assembly 可带 dir 方向）
  const assembly = el('assembly-list');
  clear(assembly);
  const assemblySteps = (state.explodedDoc && Array.isArray(state.explodedDoc.assembly) && state.explodedDoc.assembly) || [];
  if (!assemblySteps.length) {
    assembly.appendChild(h('li', 'rail-empty muted', '暂无装配说明'));
  } else {
    for (const item of assemblySteps) {
      const li = h('li', null, escapeHtml(item.text || ''));
      const chips = h('span', 'assembly-parts');
      for (const pid of Array.isArray(item.parts) ? item.parts : []) chips.appendChild(h('span', 'assembly-chip', escapeHtml(pid)));
      if (Array.isArray(item.dir) && item.dir.length === 3) {
        chips.appendChild(h('span', 'assembly-chip', `方向 [${item.dir.join(',')}]`));
      }
      li.appendChild(chips);
      assembly.appendChild(li);
    }
  }

  // 前端自检
  const checksBox = el('step3-checks');
  clear(checksBox);
  if (!state.partsDoc) {
    checksBox.appendChild(h('div', 'rail-empty muted', '暂无数据'));
  } else {
    const check = checkPartsAssembly(state.partsDoc, state.model);
    if (check.expectedSource === 'shell') {
      checksBox.appendChild(
        checkRow(
          check.matches === true ? 'ok' : check.matches === false ? 'bad' : 'muted',
          `壳层覆盖：${formatNumber(check.beads)} / ${formatNumber(check.expected)}${check.matches ? ' ✓' : ' ✗'}`,
        ),
      );
      if (check.hollowRemoved != null) {
        checksBox.appendChild(checkRow('muted', `中空已挖掉 ${formatNumber(check.hollowRemoved)} 颗（不计入零件，不留豆）`));
      }
    } else {
      checksBox.appendChild(
        checkRow(
          check.matches === true ? 'ok' : check.matches === false ? 'bad' : 'muted',
          check.expected == null
            ? `零件颗数 ${formatNumber(check.beads)}（模型颗数未知）`
            : `颗数守恒：${formatNumber(check.beads)} / ${formatNumber(check.expected)}${check.matches ? ' ✓' : ' ✗'}`,
        ),
      );
    }
    checksBox.appendChild(
      checkRow(check.duplicates.length ? 'bad' : 'ok', check.duplicates.length ? `发现 ${check.duplicates.length} 处重复占格` : '无重复占格'),
    );
    checksBox.appendChild(
      checkRow(check.outside.length ? 'bad' : 'ok', check.outside.length ? `发现 ${check.outside.length} 个越界格` : '所有零件都在模型尺寸内'),
    );
    if (decomp && built.length > 1) {
      const graph = checkInterlockGraph(built);
      if (graph.edges > 0) {
        checksBox.appendChild(
          checkRow(
            graph.connected ? 'ok' : 'bad',
            graph.connected
              ? `互锁图连通：${formatNumber(graph.parts)} 件 / ${formatNumber(graph.edges)} 条连接`
              : `互锁图不连通：孤立件 ${graph.isolated.join('、')}`,
          ),
        );
      } else {
        checksBox.appendChild(checkRow('warn', '未找到互锁连接记录（interlocks 为空）'));
      }
    }
    if (Array.isArray(stats.fragile) && stats.fragile.length) {
      checksBox.appendChild(checkRow('warn', `易碎件提示：${stats.fragile.slice(0, 3).join('；')}`));
    }
    const paletteWarnings = built.flatMap((part) => part.paletteWarnings || []);
    for (const warning of paletteWarnings.slice(0, 3)) checksBox.appendChild(checkRow('warn', warning));
    const warnings = dedupeStrings([
      ...((state.partsDoc && state.partsDoc.warnings) || []),
      ...((state.explodedDoc && state.explodedDoc.warnings) || []),
      ...(step.warnings || []),
    ]);
    for (const warning of warnings.slice(0, 4)) checksBox.appendChild(checkRow('warn', warning));
  }

  syncPartSelection();
}

function checkRow(tone, text) {
  const row = h('div', 'check-row');
  const icon = tone === 'ok' ? 'i-check' : tone === 'bad' ? 'i-alert' : 'i-alert';
  const cls = tone === 'ok' ? 'check-ok' : tone === 'bad' ? 'check-bad' : tone === 'warn' ? 'check-warn' : 'check-muted';
  row.innerHTML = `<svg class="icon ${cls}"><use href="#${icon}"></use></svg><span class="${tone === 'ok' ? '' : cls}"></span>`;
  row.lastElementChild.textContent = text;
  return row;
}

function selectPart(partId, { fromViewer = false, toggle = false } = {}) {
  const id = partId == null ? null : String(partId);
  if (toggle && state.selectedPartId === id) {
    state.selectedPartId = null;
  } else {
    state.selectedPartId = id;
  }
  const viewer = state.viewers.explode;
  if (viewer) viewer.select(state.selectedPartId);
  syncPartSelection({ scroll: !fromViewer });
}

function syncPartSelection({ scroll = false } = {}) {
  const id = state.selectedPartId;
  qsa('#parts-list .part-card').forEach((card) => {
    const selected = id != null && card.dataset.partId === id;
    card.classList.toggle('selected', selected);
    if (selected && scroll) card.scrollIntoView({ block: 'nearest' });
  });
}

/* ------------------------------------------------------------------ */
/* 步骤 4 / 4：图片预览与信息                                          */
/* ------------------------------------------------------------------ */

async function loadArtifactJson(n, key) {
  const relpath = artifactsForStep(state.project, n)[key];
  if (!relpath) return { ok: false, error: `后端未返回 ${key} 产物路径` };
  try {
    const text = await api.getArtifactText(state.projectId, relpath);
    const parsed = safeJsonParse(text);
    if (!parsed.ok) return { ok: false, error: `${relpath} 解析失败：${parsed.error}` };
    return { ok: true, value: parsed.value, relpath };
  } catch (err) {
    return { ok: false, error: `${relpath} 读取失败：${errText(err)}` };
  }
}

/* ---- 步骤3：拼接顺序图 ---- */

function sequenceArtifactUrl(relpath) {
  if (!relpath || !state.projectId) return '';
  const version =
    (state.project.steps && state.project.steps['3'] && state.project.steps['3'].finished_at) ||
    state.project.updated_at ||
    '';
  return withCacheBust(artifactUrl(state.projectId, relpath), version);
}

function renderSequenceViewer() {
  const project = state.project;
  if (!project || getStatus(project, 4) !== 'done') return;
  const viewer = ensureSheetViewer(3);
  const { container } = sheetViewerEls(3);
  const containerEl = el(container);
  const seq = state.sequenceDoc;
  const stage = seq && state.sequenceStageIndex != null
    ? seq.stages.find((item) => item.index === state.sequenceStageIndex)
    : null;
  let url = '';
  let label = '拼接顺序图';
  if (stage && stage.image) {
    url = sequenceArtifactUrl(stage.image);
    label = `阶段 ${stage.index}/${seq.stages.length} · ${stage.title}`;
  } else {
    const artifacts = artifactsForStep(project, 4);
    url = stepArtifactUrl(project, state.projectId, 4, 'png');
    if (!url && artifacts.png) url = sequenceArtifactUrl(artifacts.png);
  }
  if (!url) {
    showViewError(4, '步骤已完成，但后端没有返回拼接顺序图 PNG 产物路径。', 'load');
    renderEmptyState(4);
    return;
  }
  hideEmptyState(4);
  hideViewError(4);
  if (containerEl) containerEl.hidden = false;
  const overlay = el('step4-overlay');
  if (overlay) overlay.hidden = false;
  viewer.setSrc(url);
  const badge = el('step4-badge');
  if (badge) {
    badge.hidden = false;
    badge.textContent = label;
  }
  // 阶段列表高亮
  qsa('#sequence-stages .stage-card').forEach((card) => {
    card.classList.toggle('active', Number(card.dataset.stageIndex) === state.sequenceStageIndex);
  });
}

function renderSequenceStages() {
  const list = el('sequence-stages');
  if (!list) return;
  clear(list);
  const seq = state.sequenceDoc;
  const countEl = el('sequence-count');
  if (!seq) {
    if (countEl) countEl.textContent = '';
    list.appendChild(h('div', 'rail-empty muted', escapeHtml(state.sequenceError || '正在读取 sequence.json…')));
    return;
  }
  if (countEl) countEl.textContent = `${seq.stages.length} 阶段 · ${formatNumber(seq.totalParts)} 件`;
  if (!seq.stages.length) {
    list.appendChild(h('div', 'rail-empty muted', 'sequence.json 没有阶段数据'));
    return;
  }
  for (const stage of seq.stages) {
    const card = document.createElement('button');
    card.type = 'button';
    card.className = 'stage-card';
    card.dataset.stageIndex = String(stage.index);
    if (state.sequenceStageIndex === stage.index) card.classList.add('active');
    card.title = stage.parts.map((part) => `${part.id}${part.dir ? ` ${part.dir}` : ''}`).join('、') || stage.title;
    const no = h('span', 'stage-no', escapeHtml(String(stage.index).padStart(2, '0')));
    const body = h('span', 'stage-body');
    const title = h('span', 'stage-title', escapeHtml(stage.title));
    const partChips = h('span', 'stage-parts');
    for (const part of stage.parts) {
      const dir = part.dir ? sequenceDirLabel(part.dir) : '';
      const chip = h('span', 'stage-part', escapeHtml(part.id || part.kind || '?'));
      if (dir) chip.title = `装入方向：${dir}`;
      partChips.appendChild(chip);
      if (part.dir) partChips.appendChild(h('span', 'stage-dir', escapeHtml(part.dir)));
    }
    const stageTexts = stage.parts.map((part) => part.text).filter(Boolean);
    const progressTotal = Math.max(seq.totalParts, 1);
    const percent = Math.min(100, Math.round((stage.assembledCount / progressTotal) * 100));
    const meta = h(
      'span',
      'stage-meta',
      escapeHtml(`已装 ${formatNumber(stage.assembledCount)}/${formatNumber(progressTotal)}${stage.parts.length > 1 ? ` · 本步 ${stage.parts.length} 件` : ''}`),
    );
    const bar = h('span', 'stage-bar');
    const fill = h('span', 'stage-bar-fill');
    fill.style.width = `${percent}%`;
    bar.appendChild(fill);
    body.append(title, partChips);
    if (stageTexts.length) {
      const note = h('span', 'stage-note', escapeHtml(stageTexts.slice(0, 2).join('；')));
      note.title = stageTexts.join('\n');
      body.appendChild(note);
    }
    body.append(meta, bar);
    card.append(no, body);
    card.addEventListener('click', () => {
      state.sequenceStageIndex = state.sequenceStageIndex === stage.index ? null : stage.index;
      renderSequenceViewer();
    });
    list.appendChild(card);
  }
}

function renderStep3Rail() {
  const seq = state.sequenceDoc;
  const project = state.project;
  const step = getStep(project, 4);
  const artifacts = artifactsForStep(project, 4);

  const principleBox = el('step4-principle');
  clear(principleBox);
  if (seq) {
    if (seq.feasible === true) principleBox.appendChild(checkRow('ok', '物理可行：按反向拆卸法计算装配顺序'));
    else if (seq.feasible === false) principleBox.appendChild(checkRow('bad', '不可行：后端如实标注 feasible=false（见提示）'));
    else principleBox.appendChild(checkRow('muted', '可行性：未知'));
    if (seq.principle) principleBox.appendChild(h('div', 'rail-note', escapeHtml(seq.principle)));
    if (seq.order.length) {
      principleBox.appendChild(h('div', 'rail-note', `装配顺序：${seq.order.join(' → ')}`));
    }
    const stepStats = step.stats || {};
    const statBits = [];
    if (stepStats.stages != null) statBits.push(`${formatNumber(stepStats.stages)} 阶段`);
    if (stepStats.steps != null) statBits.push(`${formatNumber(stepStats.steps)} 插入步`);
    else if (seq.validation.insertionSteps.length) statBits.push(`${formatNumber(seq.validation.insertionSteps.length)} 插入步`);
    if (stepStats.paper) statBits.push(`纸幅 ${stepStats.paper}`);
    if (stepStats.pdf_pages != null) statBits.push(`PDF ${formatNumber(stepStats.pdf_pages)} 页`);
    if (statBits.length) principleBox.appendChild(h('div', 'rail-note', statBits.join(' · ')));
    if (stepStats.caption_fit_ok === false) principleBox.appendChild(checkRow('warn', '图纸说明文字可能超出版面（caption_fit_ok=false）'));
  } else {
    principleBox.appendChild(h('div', 'rail-empty muted', escapeHtml(state.sequenceError || '正在读取 sequence.json…')));
  }

  renderSequenceStages();

  const checksBox = el('step4-checks');
  clear(checksBox);
  if (seq) {
    const checkMeta = [
      [seq.validation.orderOk, '顺序覆盖全部零件（order_ok）'],
      [seq.validation.noCollision, '插入路径无碰撞（no_collision）'],
      [seq.validation.allPartsCovered, '零件全部出现在顺序中（all_parts_covered）'],
    ];
    for (const [value, label] of checkMeta) {
      if (value === true) checksBox.appendChild(checkRow('ok', label));
      else if (value === false) checksBox.appendChild(checkRow('bad', label));
      else checksBox.appendChild(checkRow('muted', `${label}：未知`));
    }
    const insertionSteps = seq.validation.insertionSteps;
    if (insertionSteps.length) {
      const failed = insertionSteps.filter((item) => item.ok === false);
      checksBox.appendChild(
        failed.length
          ? checkRow('bad', `逐件插入校验：${insertionSteps.length} 步，${failed.length} 步受阻（${failed.map((item) => `${item.id}${item.blocker ? `（${item.blocker}）` : ''}`).join('、')}）`)
          : checkRow('ok', `逐件插入校验：${insertionSteps.length} 步全部可无碰撞插入`),
      );
    }
    if (Array.isArray(seq.dirVecIssues) && seq.dirVecIssues.length) {
      const sample = seq.dirVecIssues
        .slice(0, 3)
        .map((item) => `${item.id} ${item.dir || ''} [${(item.dirVec || []).join(',')}]`)
        .join('、');
      checksBox.appendChild(checkRow('warn', `方向向量异常：${seq.dirVecIssues.length} 件（${sample}…）`));
    }
    const validationWarnings = seq.validation.warnings;
    for (const warning of validationWarnings.slice(0, 3)) checksBox.appendChild(checkRow('warn', warning));
  } else {
    checksBox.appendChild(h('div', 'rail-empty muted', state.sequenceError || '暂无数据'));
  }

  const warnings = dedupeStrings([...(seq ? [...seq.warnings, ...seq.validation.warnings] : []), ...(step.warnings || [])]);
  const warnCard = el('step4-warn-card');
  const warnList = el('step4-warnings');
  clear(warnList);
  if (warnings.length) {
    warnCard.hidden = false;
    for (const warning of warnings.slice(0, 8)) warnList.appendChild(h('li', null, escapeHtml(warning)));
  } else {
    warnCard.hidden = true;
  }

  renderDownloadList(el('step4-downloads'), 4, artifacts);
}

async function loadSequenceData(n = 4, { force = false } = {}) {
  const project = state.project;
  const step = getStep(project, n);
  if (!project || step.status !== 'done') {
    renderEmptyState(n);
    return;
  }
  hideViewError(n);
  hideEmptyState(n);
  setSequenceStage(null);
  renderSequenceViewer();

  const artifacts = artifactsForStep(project, n);
  const relpath = artifacts.sequence;
  if (!relpath) {
    state.sequenceDoc = null;
    state.sequenceError = '后端没有返回 sequence.json 产物路径';
    renderStep3Rail();
    return;
  }
  if (force || state.sequenceUrl !== relpath || (!state.sequenceDoc && !state.sequenceError && !state.sequenceFetching)) {
    state.sequenceFetching = true;
    state.sequenceError = null;
    if (force || state.sequenceUrl !== relpath) state.sequenceDoc = null;
    const res = await loadArtifactJson(n, 'sequence');
    state.sequenceFetching = false;
    state.sequenceUrl = relpath;
    if (res.ok) state.sequenceDoc = normalizeSequence(res.value);
    else state.sequenceError = res.error;
    if (res.ok && !state.sequenceDoc) state.sequenceError = 'sequence.json 结构无法识别';
  }
  renderStep3Rail();
  renderSequenceViewer();
}

function setSequenceStage(index) {
  state.sequenceStageIndex = index == null ? null : Number(index);
}

/* ---- 步骤4/5：图片型产物（零件排版图 / 标准总图） ---- */

function sheetStepConfig(n) {
  if (n === 5) {
    return {
      jsonKey: 'layout',
      jsonName: 'layout.json',
      docKey: 'layoutDoc',
      fetchKey: 'layoutFetching',
      urlKey: 'layoutUrl',
      errorKey: 'layoutError',
      container: 'sheet-parts-viewer',
      overlay: 'step5-overlay',
    };
  }
  return {
    jsonKey: 'legend',
    jsonName: 'legend.json',
    docKey: 'legendDoc',
    fetchKey: 'legendFetching',
    urlKey: 'legendUrl',
    errorKey: 'legendError',
    container: 'sheet-final-viewer',
    overlay: 'step6-overlay',
  };
}

async function loadSheetData(n, { force = false } = {}) {
  const project = state.project;
  const step = getStep(project, n);
  if (!project || step.status !== 'done') {
    renderEmptyState(n);
    return;
  }
  const cfg = sheetStepConfig(n);
  hideViewError(n);
  hideEmptyState(n);
  const viewer = ensureSheetViewer(n);
  const container = el(cfg.container);
  const url = stepArtifactUrl(project, state.projectId, n, 'png');
  if (!url) {
    showViewError(n, '步骤已完成，但后端没有返回 PNG 产物路径。', 'load');
    renderEmptyState(n);
    return;
  }
  container.hidden = false;
  viewer.setSrc(url, { force });
  const overlay = el(cfg.overlay);
  if (overlay) overlay.hidden = false;

  const relpath = artifactsForStep(project, n)[cfg.jsonKey];
  if (!relpath) {
    state[cfg.docKey] = null;
    state[cfg.errorKey] = `后端没有返回 ${cfg.jsonName} 产物路径`;
  } else if (force || state[cfg.urlKey] !== relpath || (!state[cfg.docKey] && !state[cfg.errorKey] && !state[cfg.fetchKey])) {
    state[cfg.fetchKey] = true;
    state[cfg.errorKey] = null;
    if (force || state[cfg.urlKey] !== relpath) state[cfg.docKey] = null;
    const res = await loadArtifactJson(n, cfg.jsonKey);
    state[cfg.fetchKey] = false;
    state[cfg.urlKey] = relpath;
    if (res.ok) state[cfg.docKey] = res.value;
    else state[cfg.errorKey] = res.error;
  }
  renderSheet(n);
}

function renderSheet(n) {
  const project = state.project;
  if (!project || getStatus(project, n) !== 'done') {
    renderEmptyState(n);
    return;
  }
  const cfg = sheetStepConfig(n);
  hideEmptyState(n);
  const container = el(cfg.container);
  if (container) container.hidden = false;
  const overlay = el(cfg.overlay);
  if (overlay) overlay.hidden = false;
  if (n === 5) renderStep4Rail();
  else renderStep5Rail();
}

function renderStep4Rail() {
  const box = el('step5-info');
  clear(box);
  const step = getStep(state.project, 5);
  const layout = state.layoutDoc;
  const artifacts = artifactsForStep(state.project, 5);
  if (layout) {
    const paper = layout.paper || {};
    box.append(
      statRow('纸幅', `${paper.name || '—'} ${paper.orientation === 'portrait' ? '纵向' : '横向'}`),
      statRow('纸张尺寸', paper.w_mm && paper.h_mm ? `${paper.w_mm} × ${paper.h_mm} mm` : '—'),
      statRow('DPI', paper.dpi != null ? String(paper.dpi) : '—'),
      statRow('格距', layout.cell_mm != null ? `${layout.cell_mm} mm` : '—'),
      statRow('零件数', Array.isArray(layout.pieces) ? formatNumber(layout.pieces.length) : '—'),
      statRow('页数', layout.pages != null ? formatNumber(layout.pages) : '—'),
    );
    const warnings = dedupeStrings([...(Array.isArray(layout.warnings) ? layout.warnings : []), ...(step.warnings || [])]);
    for (const warning of warnings.slice(0, 5)) box.appendChild(h('div', 'rail-empty', `⚠ ${escapeHtml(warning)}`));
  } else {
    box.appendChild(h('div', 'rail-empty muted', escapeHtml(state.layoutError || '正在读取 layout.json…')));
  }
  renderDownloadList(el('step5-downloads'), 5, artifacts);
}

/** step6.artifacts.view_files = {front,right,top,iso,exploded} → 可点击下载的缩略图。 */
function renderStepViewFiles() {
  const card = el('step6-views-card');
  const box = el('step6-views');
  if (!card || !box) return;
  clear(box);
  const artifacts = state.project ? artifactsForStep(state.project, 6) : {};
  const viewFiles = artifacts.view_files;
  if (!viewFiles || typeof viewFiles !== 'object' || Array.isArray(viewFiles) || !Object.keys(viewFiles).length) {
    card.hidden = true;
    return;
  }
  card.hidden = false;
  const version =
    (state.project.steps && state.project.steps['6'] && state.project.steps['6'].finished_at) ||
    state.project.updated_at ||
    '';
  for (const [view, relpath] of Object.entries(viewFiles)) {
    if (!relpath || typeof relpath !== 'string') continue;
    const label = VIEW_FILE_LABELS[view] || view;
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'view-thumb';
    btn.dataset.downloadArtifact = relpath;
    btn.dataset.downloadLabel = `三视图 · ${label}`;
    btn.title = `下载${label}（${relpath}）`;
    const img = document.createElement('img');
    const url = artifactUrl(state.projectId, relpath);
    img.alt = label;
    img.loading = 'lazy';
    img.onerror = () => {
      img.onerror = null;
      img.src = url;
    };
    img.src = withCacheBust(url, version);
    btn.appendChild(img);
    btn.appendChild(h('span', 'view-thumb-label', escapeHtml(label)));
    box.appendChild(btn);
  }
}

function renderStep5Rail(symbolsFallback = []) {
  const checksBox = el('step6-checks');
  const legendBox = el('step6-legend');
  const totalEl = el('step6-total');
  const warnCard = el('step6-warn-card');
  const warnList = el('step6-warnings');
  const step = getStep(state.project, 6);
  clear(checksBox);
  clear(legendBox);
  if (totalEl) totalEl.textContent = '';

  renderStepViewFiles();
  const legend = state.legendDoc;
  if (!legend && state.legendError) {
    checksBox.appendChild(h('div', 'rail-empty muted', escapeHtml(state.legendError)));
  }
  const checks = (legend && legend.checks) || {};
  const checkMeta = [
    ['geometry_verified', '几何校验（整数格/无重叠）'],
    ['grid_verified', '格数校验（与模型一致）'],
    ['assembly_path_verified', '装配路径校验'],
  ];
  for (const [key, label] of checkMeta) {
    const value = checks[key];
    if (value === true) checksBox.appendChild(checkRow('ok', label));
    else if (value === false) checksBox.appendChild(checkRow('bad', label));
    else checksBox.appendChild(checkRow('muted', `${label}：${value == null ? '未知' : String(value)}`));
  }
  // v5 新增结构/互锁/投影校验（有字段才展示，不伪造）
  const extraChecks = [
    ['single_plane_ok', '单平面校验'],
    ['six_face_ok', '六面完整'],
    ['comb_ok', '梳齿互锁'],
    ['edge_lock_ok', '封边锁定'],
    ['front_projection_ok', '正视投影与模型一致'],
    ['side_projection_ok', '侧/俯视投影偏差 ≤ 容差'],
    ['interlock_graph_ok', '互锁图连通'],
    ['coverage_ok', '壳体覆盖'],
    ['planar_ok', '零件平面性'],
    ['connected_ok', '零件连通性'],
    ['insertion_ok', '装入路径可行'],
    ['assembled_ok', '装配体一致'],
  ];
  for (const [key, label] of extraChecks) {
    const value = checks[key];
    if (value === true) checksBox.appendChild(checkRow('ok', label));
    else if (value === false) checksBox.appendChild(checkRow('bad', label));
  }
  if (checks.legend_total_matches_model === true) checksBox.appendChild(checkRow('ok', '色号表合计 = 模型颗数'));
  else if (checks.legend_total_matches_model === false) checksBox.appendChild(checkRow('bad', '色号表合计与模型颗数不一致'));
  else if (checks.legend_total_matches_shell === true) checksBox.appendChild(checkRow('ok', '色号表合计 = 装配体颗数'));
  if (checks.conservation === true) checksBox.appendChild(checkRow('ok', '拆件颗数守恒'));
  else if (checks.conservation === false) checksBox.appendChild(checkRow('bad', '拆件颗数不守恒'));
  const details = checks.details && typeof checks.details === 'object' ? checks.details : null;
  if (details) {
    const partsBeads = details.beads_parts != null ? formatNumber(details.beads_parts) : '—';
    const pinBeads = details.beads_pins != null ? formatNumber(details.beads_pins) : '—';
    const totalBeads = details.beads_total != null ? formatNumber(details.beads_total) : '—';
    const modelBeads = details.beads_model != null ? formatNumber(details.beads_model) : '—';
    checksBox.appendChild(
      checkRow('muted', `颗数明细：零件 ${partsBeads} + 销 ${pinBeads} = ${totalBeads}（模型 ${modelBeads}；重复 ${formatNumber(details.duplicates || 0)} / 缺失 ${formatNumber(details.missing || 0)}）`),
    );
  }
  if (Array.isArray(checks.assembly_problems) && checks.assembly_problems.length) {
    for (const problem of checks.assembly_problems.slice(0, 3)) checksBox.appendChild(checkRow('warn', `装配校验：${problem}`));
  }
  if (checks.shell_coverage_ratio != null) {
    const ratio = Number(checks.shell_coverage_ratio);
    checksBox.appendChild(
      checkRow('muted', `壳体覆盖率：${Number.isFinite(ratio) ? `${(ratio * 100).toFixed(1)}%` : '—'}${checks.hollow_removed != null ? ` · 挖空 ${formatNumber(checks.hollow_removed)} 颗` : ''}`),
    );
  }
  if (checks.comb && typeof checks.comb === 'object') {
    checksBox.appendChild(
      checkRow('muted', `梳齿：${formatNumber(checks.comb.pairs || 0)} 对 / ${formatNumber(checks.comb.teeth || 0)} 齿 / ${formatNumber(checks.comb.slots || 0)} 槽 / ${formatNumber(checks.comb.edges || 0)} 条缝`),
    );
  }
  if (checks.right_deviation != null || checks.top_deviation != null) {
    const pct = (v) => (Number.isFinite(Number(v)) ? `${(Number(v) * 100).toFixed(1)}%` : '—');
    checksBox.appendChild(
      checkRow('muted', `侧/俯视投影偏差：右视 ${pct(checks.right_deviation)} · 俯视 ${pct(checks.top_deviation)}`),
    );
  }
  if (Array.isArray(checks.inferred_views) && checks.inferred_views.length) {
    checksBox.appendChild(checkRow('warn', `推定视图：${checks.inferred_views.join('、')}（见 warnings）`));
  }
  if (checks.physical_test) checksBox.appendChild(checkRow('muted', `实物测试：${checks.physical_test}`));
  if (checks.bead_calc) checksBox.appendChild(checkRow('muted', `颗数计算：${checks.bead_calc}`));
  const warnings = dedupeStrings([...(legend && Array.isArray(legend.warnings) ? legend.warnings : []), ...(step.warnings || [])]);
  if (warnings.length) {
    warnCard.hidden = false;
    clear(warnList);
    for (const warning of warnings.slice(0, 8)) warnList.appendChild(h('li', null, escapeHtml(warning)));
  } else {
    warnCard.hidden = true;
  }

  const symbols = (legend && Array.isArray(legend.symbols) && legend.symbols) || symbolsFallback;
  const total = legend ? (legend.total != null ? legend.total : symbols.reduce((sum, item) => sum + (item.count || 0), 0)) : null;
  if (totalEl) totalEl.textContent = total != null ? `共 ${formatNumber(total)} 颗` : '';
  if (!symbols.length) {
    legendBox.appendChild(h('div', 'rail-empty muted', '暂无色号用量数据'));
  } else {
    for (const item of symbols) {
      const row = h('div', 'legend-row');
      row.append(h('span', 'legend-symbol', escapeHtml(item.symbol || '?')), h('span', 'swatch'));
      row.lastElementChild.style.background = item.hex || '#666';
      row.append(h('span', 'legend-code', escapeHtml(item.code || '—')), h('span', 'legend-count', formatNumber(item.count || 0)));
      legendBox.appendChild(row);
    }
  }
  renderDownloadList(el('step6-downloads'), 5, artifactsForStep(state.project, 6));
}

function renderDownloadList(container, n, artifacts) {
  if (!container) return;
  clear(container);
  const labels = {
    3: { png: '拼接顺序图 PNG', pdf: '拼接顺序图 PDF', sequence: '顺序数据 sequence.json' },
    4: { png: '零件排版图 PNG', pdf: '零件排版图 PDF', layout: '排版数据 layout.json' },
    5: { png: '标准总图 PNG', pdf: '标准总图 PDF', legend: '色号表 legend.json' },
  }[n] || {};
  const items = Object.entries(artifacts || {}).filter(([key, path]) => path && key !== 'views');
  const usable = items.filter(([key]) => labels[key]);
  if (!usable.length) {
    container.appendChild(h('div', 'rail-empty muted', '暂无产物'));
    return;
  }
  for (const [key, path] of usable) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'download-item';
    btn.dataset.downloadArtifact = path;
    btn.dataset.downloadLabel = labels[key];
    btn.innerHTML = `<svg class="icon"><use href="#i-download"></use></svg><span>${escapeHtml(labels[key])}</span><span class="download-ext">${escapeHtml((path.split('.').pop() || '').toUpperCase())}</span>`;
    container.appendChild(btn);
  }
}

/* ------------------------------------------------------------------ */
/* 下载                                                                */
/* ------------------------------------------------------------------ */

function triggerBlobDownload(blob, filename) {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename || 'download';
  anchor.rel = 'noopener';
  anchor.style.display = 'none';
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 30_000);
}

async function downloadArtifact(relpath, label) {
  if (!state.projectId || !relpath) {
    toast('没有可下载的产物', 'warn');
    return;
  }
  if (state.downloadBusy) return;
  state.downloadBusy = true;
  const filename = artifactBasename(relpath);
  setStatus(`正在下载 ${filename}…`, 'busy');
  try {
    const blob = await api.downloadArtifact(state.projectId, relpath);
    triggerBlobDownload(blob, filename);
    toast(`已开始下载 ${label || filename}`, 'ok');
    setStatus('下载已开始', 'ok');
  } catch (err) {
    toast(`下载失败：${errText(err)}`, 'error', 7000);
    setStatus('下载失败', 'error');
  } finally {
    state.downloadBusy = false;
  }
}

function updateDownloadMenu() {
  const menu = el('download-menu');
  if (!menu) return;
  clear(menu);
  const groups = state.project ? downloadEntries(state.project) : [];
  if (!groups.length) {
    menu.appendChild(h('div', 'menu-empty', state.project ? '运行步骤后，产物会出现在这里。' : '先创建项目并运行步骤。'));
    return;
  }
  for (const group of groups) {
    menu.appendChild(h('div', 'menu-group-title', escapeHtml(group.title)));
    for (const item of group.items) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'menu-item';
      btn.dataset.downloadArtifact = item.path;
      btn.dataset.downloadLabel = item.label;
      btn.innerHTML = `<svg class="icon"><use href="#i-download"></use></svg><span>${escapeHtml(item.label)}</span>`;
      menu.appendChild(btn);
    }
  }
}

function toggleDownloadMenu(force) {
  const menu = el('download-menu');
  const btn = el('btn-download');
  if (!menu || !btn) return;
  const show = typeof force === 'boolean' ? force : menu.hidden;
  if (show) updateDownloadMenu();
  menu.hidden = !show;
  btn.setAttribute('aria-expanded', show ? 'true' : 'false');
}

/* ------------------------------------------------------------------ */
/* 运行步骤 / 运行全部                                                 */
/* ------------------------------------------------------------------ */

function invalidateStepData(n) {
  if (n <= 1) {
    state.aiKit = null;
    state.aiAnalysis = null;
    state.aiAnalysisMd = '';
    state.aiLogText = '';
    state.aiViews = [];
  }
  if (n <= 2) {
    state.model = null;
    state.modelLoad = 'idle';
    state.modelRenderWarnings = [];
    if (state.viewers.voxel) state.viewers.voxel.clearContent();
    renderSourceCard();
  }
  if (n <= 3) {
    state.partsDoc = null;
    state.explodedDoc = null;
    state.selectedPartId = null;
    if (state.viewers.explode) state.viewers.explode.clearContent();
  }
  if (n <= 4) {
    state.sequenceDoc = null;
    state.sequenceUrl = null;
    state.sequenceError = null;
    state.sequenceFetching = false;
    state.sequenceStageIndex = null;
    const seqViewer = state.imageViewers[4];
    if (seqViewer) seqViewer.clear();
  }
  if (n <= 5) {
    state.layoutDoc = null;
    state.layoutUrl = null;
    state.layoutError = null;
    state.layoutFetching = false;
  }
  if (n <= 6) {
    state.legendDoc = null;
    state.legendUrl = null;
    state.legendError = null;
    state.legendFetching = false;
  }
}

function markStaleDownstream(n) {
  const affected = doneDownstreamSteps(state.project, n);
  for (const m of affected) state.staleSteps.add(m);
  return affected;
}

function setRunning(running) {
  state.running = running;
  if (running) state.statusSnapshot = {};
  // 运行期间锁住会改变项目/原图/色号表的入口，避免状态竞争
  const lock = Boolean(running);
  for (const id of ['project-select', 'btn-new-project', 'btn-upload', 'btn-palette']) {
    const node = el(id);
    if (node) node.disabled = lock;
  }
  updateDeleteProjectButton();
  const slots = el('source-slots');
  if (slots) slots.setAttribute('aria-disabled', lock ? 'true' : 'false');
  renderStepNav();
  updateRunControls();
}

function showRunningPlaceholder(n, text) {
  if (state.selectedStep !== n) return;
  if (n === 2) {
    setEmptyLoading(2, text);
    el('front-view-wrap').hidden = true;
    if (state.viewers.voxel) state.viewers.voxel.stop();
  } else if (n === 3) {
    setEmptyLoading(3, text);
    if (state.viewers.explode) state.viewers.explode.stop();
  } else if (n === 4) {
    setEmptyLoading(4, text);
  }
}

async function runStep(n) {
  if (!state.project || !state.projectId) {
    toast('请先创建项目并上传原图', 'warn');
    return;
  }
  if (state.running) return;
  if (state.uploadBusy) {
    toast('正在上传原图，请等待上传完成后再运行', 'warn');
    return;
  }
  const gate = stepGate(state.project, n);
  if (!gate.ok) {
    toast(gate.reason, 'warn');
    return;
  }
  state.errors[n] = null;
  hideViewError(n);
  invalidateStepData(n);
  setRunning({ mode: 'step', step: n, startedAt: Date.now() });
  state.statusSnapshot = {};
  for (const meta of STEPS) state.statusSnapshot[meta.n] = getStatus(state.project, meta.n);
  const aiLongRun = n === 1 && (state.settings.ai_provider || 'codex') !== 'off';
  const runningText = aiLongRun
    ? '正在调用 Codex 解析主体并生成六视图（约 2–8 分钟），请勿关闭页面…'
    : `正在运行步骤 ${n}…`;
  logLine(aiLongRun ? 'AI 解析可能需要 2–8 分钟，请勿关闭页面；完成后自动刷新。' : `开始运行步骤 ${n}…`, 'info');
  setStatus(runningText, 'busy');
  updateProgress(0, true);
  showRunningPlaceholder(n, runningText);
  if (aiLongRun) toast('AI 解析约需 2–8 分钟，请勿关闭页面', 'warn', 8000);
  const poll = aiLongRun ? window.setInterval(pollDuringRun, 2000) : 0;
  let success = false;
  try {
    const res = await api.runStep(state.projectId, n);
    if (res && res.ok === false) throw new Error(res.error || `步骤 ${n} 失败`);
    success = true;
    const duration = res && res.duration_ms != null ? ` · ${formatDuration(res.duration_ms)}` : '';
    logLine(`步骤 ${n} 完成${duration}`, 'ok');
    setStatus(`步骤 ${n} 完成`, 'ok');
    if (res && Array.isArray(res.warnings)) {
      for (const warning of res.warnings.slice(0, 3)) logLine(`提示：${warning}`, 'warn');
    }
  } catch (err) {
    const message = errText(err);
    state.errors[n] = { kind: 'run', message };
    logLine(`步骤 ${n} 失败：${message}`, 'error');
    setStatus(`步骤 ${n} 失败`, 'error');
    toast(`步骤 ${n} 失败：${message}`, 'error', 8000);
  } finally {
    if (poll) window.clearInterval(poll);
    setRunning(null);
    logLine(`—— 步骤 ${n} 运行结束 ——`, 'muted');
    await refreshProject({ quiet: true });
    updateProgress(progressFromProject(), true);
    if (success) {
      state.errors[n] = null;
      const affected = markStaleDownstream(n);
      if (affected.length) {
        logLine(`上游已更新，步骤 ${affected.join('、')} 的产物可能过时，建议重跑。`, 'warn');
        toast(`步骤 ${n} 已更新，建议重跑步骤 ${affected.join('、')}`, 'warn', 6500);
      }
      await selectStep(n, { reload: true });
    } else {
      renderStepNav();
      renderEmptyState(n);
      showViewError(n, state.errors[n] ? state.errors[n].message : `步骤 ${n} 失败`, 'run');
    }
    applyViewerActivity();
  }
}

function progressFromProject(_unused) {
  if (!state.project) return 0;
  return STEPS.filter((s) => getStatus(state.project, s.n) === 'done').length / STEPS.length;
}

function updateProgress(ratio, visible) {
  const wrap = el('run-progress-wrap');
  const bar = el('run-progress-bar');
  const global = el('global-progress');
  const globalBar = el('global-progress-bar');
  const value = Math.max(0, Math.min(1, Number(ratio) || 0));
  // 全流程底栏只保留一条进度条：不管是否在运行都展示（0% 也可见）
  if (wrap) wrap.hidden = false;
  if (bar) bar.style.width = `${value * 100}%`;
  if (global) global.hidden = !visible;
  if (globalBar) globalBar.style.width = `${value * 100}%`;
}

async function pollDuringRun() {
  if (!state.projectId || !state.running || state.polling) return;
  state.polling = true;
  try {
    const res = await api.getProject(state.projectId);
    if (!state.running) return;
    state.project = res.project || state.project;
    // 实况步骤状态（服务端支持并发请求时可看到 running/done 变化）
    const snapshot = {};
    for (const s of STEPS) snapshot[s.n] = getStatus(state.project, s.n);
    const changed = Object.entries(snapshot).some(([n, status]) => state.statusSnapshot[n] && state.statusSnapshot[n] !== status);
    state.statusSnapshot = snapshot;
    if (changed) {
      renderStepNav();
      for (const s of STEPS) {
        const status = snapshot[s.n];
        if (status === 'running') logLine(`服务端：步骤 ${s.n} 运行中…`, 'info');
        else if (status === 'done') logLine(`服务端：步骤 ${s.n} 已完成`, 'ok');
      }
    }
    updateProgress(progressFromProject(), true);
  } catch {
    /* 单线程 HTTP server 在跑步骤时会阻塞轮询，忽略 */
  } finally {
    state.polling = false;
  }
}

async function runAll({ sequentialFallback = true } = {}) {
  if (!state.project || !state.projectId) {
    toast('请先创建项目并上传原图', 'warn');
    return;
  }
  if (state.running) return;
  if (state.uploadBusy) {
    toast('正在上传原图，请等待上传完成后再运行', 'warn');
    return;
  }
  const gate = runAllGate(state.project);
  if (!gate.ok) {
    toast(gate.reason, 'warn');
    return;
  }
  state.errors = {};
  state.staleSteps = new Set();
  invalidateStepData(1);
  state.lastRun = { mode: 'all', finishedAt: null, failedAt: null };
  setRunning({ mode: 'all', startedAt: Date.now() });
  state.statusSnapshot = {};
  for (const s of STEPS) state.statusSnapshot[s.n] = getStatus(state.project, s.n);
  resetRunLog();
  logLine('开始运行全部 6 步…', 'info');
  setStatus('正在运行全部 6 步…', 'busy');
  updateProgress(progressFromProject(), true);
  if (state.selectedStep === 2 || state.selectedStep === 3) {
    showRunningPlaceholder(state.selectedStep, '正在运行全部 6 步…');
  }
  const pollTimer = window.setInterval(pollDuringRun, 1200);
  let failedAt = null;
  let thrown = null;
  try {
    let steps = [];
    try {
      const res = await api.runAll(state.projectId);
      steps = Array.isArray(res.steps) ? res.steps : [];
      if (res && res.ok === false && !steps.length) {
        throw new Error(res.error || '运行全部失败');
      }
      for (const item of steps) {
        const ok = item && item.ok !== false;
        const duration = item && item.duration_ms != null ? ` · ${formatDuration(item.duration_ms)}` : '';
        const error = item && item.error ? `：${item.error}` : '';
        logLine(`步骤 ${item.step} ${ok ? '完成' : '失败'}${duration}${error}`, ok ? 'ok' : 'error');
        if (!ok && failedAt == null) failedAt = item.step;
      }
      if (res && res.stopped_at != null) failedAt = res.stopped_at;
    } catch (err) {
      const status = err && err.status ? err.status : 0;
      if (sequentialFallback && (status === 404 || status === 405)) {
        logLine('后端没有 /run-all 接口，改为逐步骤运行…', 'warn');
        steps = [];
        for (const s of STEPS) {
          logLine(`运行步骤 ${s.n}…`, 'info');
          const res = await api.runStep(state.projectId, s.n);
          if (res && res.ok === false) {
            failedAt = s.n;
            logLine(`步骤 ${s.n} 失败：${res.error || '未知错误'}`, 'error');
            break;
          }
          logLine(`步骤 ${s.n} 完成${res && res.duration_ms != null ? ` · ${formatDuration(res.duration_ms)}` : ''}`, 'ok');
        }
      } else {
        throw err;
      }
    }

    state.lastRun.failedAt = failedAt;
    if (failedAt) {
      const failed = steps.find((s) => s && s.step === failedAt && s.ok === false);
      const message = (failed && failed.error) || '运行失败';
      state.errors[failedAt] = { kind: 'run', message };
      logLine(`运行在步骤 ${failedAt} 停止：${message}`, 'error');
      setStatus(`运行在步骤 ${failedAt} 停止`, 'error');
      toast(`步骤 ${failedAt} 失败：${message}`, 'error', 8500);
    } else {
      logLine('全部 6 步完成 ✓', 'ok');
      setStatus('全部完成', 'ok');
      toast('4 个步骤全部完成', 'ok');
    }
  } catch (err) {
    thrown = err;
    const message = errText(err);
    state.lastRun.failedAt = failedAt;
    logLine(`运行全部失败：${message}`, 'error');
    setStatus('运行全部失败', 'error');
    toast(`运行全部失败：${message}`, 'error', 8500);
  } finally {
    window.clearInterval(pollTimer);
    state.lastRun.finishedAt = Date.now();
    setRunning(null);
    invalidateStepData(1);
    await refreshProject({ quiet: true });
    updateProgress(progressFromProject(), true);
    if (failedAt) {
      // 失败步骤的错误信息来自服务端，刷新后重新渲染一次
      const failedMessage = state.errors[failedAt] ? state.errors[failedAt].message : null;
      if (!failedMessage) {
        const failedStepMeta = getStep(state.project, failedAt);
        if (failedStepMeta.error) state.errors[failedAt] = { kind: 'run', message: failedStepMeta.error };
      }
    }
    updateDownloadMenu();
    renderSourceCard();
    renderParamPanel();
    const target = failedAt || (thrown ? state.selectedStep : 6);
    await selectStep(target, { reload: true });
    updateRunControls();
  }
}

/* ------------------------------------------------------------------ */
/* 弹窗                                                                */
/* ------------------------------------------------------------------ */

let modalKeyHandler = null;

function closeModal(value = null) {
  const modal = el('modal');
  if (!modal) return;
  modal.hidden = true;
  if (modalKeyHandler) {
    document.removeEventListener('keydown', modalKeyHandler);
    modalKeyHandler = null;
  }
  const resolve = state.modalResolve;
  state.modalResolve = null;
  if (resolve) resolve(value);
}

function bindModalKeys({ allowText = true, getValue = () => null } = {}) {
  if (modalKeyHandler) document.removeEventListener('keydown', modalKeyHandler);
  modalKeyHandler = (event) => {
    if (event.key === 'Enter') {
      event.preventDefault();
      closeModal(allowText ? getValue() : true);
    } else if (event.key === 'Escape') {
      event.preventDefault();
      closeModal(null);
    }
  };
  document.addEventListener('keydown', modalKeyHandler);
}

function showPrompt({ title, desc = '', value = '', confirmText = '确定' }) {
  return new Promise((resolve) => {
    const modal = el('modal');
    state.modalResolve = resolve;
    el('modal-title').textContent = title;
    el('modal-desc').textContent = desc;
    const input = el('modal-input');
    input.value = value;
    input.hidden = false;
    el('modal-confirm').textContent = confirmText;
    modal.hidden = false;
    input.focus();
    input.select();
    bindModalKeys({ allowText: true, getValue: () => input.value.trim() || null });
  });
}

function showConfirm({ title, desc = '', confirmText = '确定' }) {
  return new Promise((resolve) => {
    const modal = el('modal');
    state.modalResolve = resolve;
    el('modal-title').textContent = title;
    el('modal-desc').textContent = desc;
    el('modal-input').hidden = true;
    el('modal-confirm').textContent = confirmText;
    modal.hidden = false;
    el('modal-confirm').focus();
    bindModalKeys({ allowText: false });
  });
}

/* ------------------------------------------------------------------ */
/* 事件绑定                                                            */
/* ------------------------------------------------------------------ */

function setupStaticEvents() {
  el('btn-upload').addEventListener('click', () => el('file-input').click());
  el('btn-new-project').addEventListener('click', newProjectFlow);
  el('btn-delete-project').addEventListener('click', deleteProjectFlow);
  el('btn-run-all').addEventListener('click', () => runAll());
  el('btn-run-all-side').addEventListener('click', () => runAll());
  el('btn-download').addEventListener('click', (event) => {
    event.stopPropagation();
    toggleDownloadMenu();
  });

  el('btn-reset-view1').addEventListener('click', () => state.viewers.voxel && state.viewers.voxel.resetCamera());
  el('btn-reset-view2').addEventListener('click', () => state.viewers.explode && state.viewers.explode.resetCamera());
  for (const id of ['btn-ai-skip', 'step1-empty-skip']) {
    const node = el(id);
    if (node) node.addEventListener('click', () => skipAiAndRun());
  }

  el('btn-sequence-overview').addEventListener('click', () => {
    state.sequenceStageIndex = null;
    renderSequenceViewer();
  });

  el('explode-slider').addEventListener('input', (event) => {
    const value = Number(event.target.value);
    el('explode-value').textContent = `${Math.round(value * 100)}%`;
    if (state.viewers.explode) {
      state.viewers.explode.setExplode(value);
    }
  });
  el('explode-labels').addEventListener('change', (event) => {
    if (state.viewers.explode) state.viewers.explode.setLabelsVisible(event.target.checked);
  });

  el('project-select').addEventListener('change', (event) => {
    if (event.target.value) openProject(event.target.value);
  });

  el('btn-retry-connection').addEventListener('click', bootstrapConnection);
  el('app-banner-retry').addEventListener('click', bootstrapConnection);

  el('modal-cancel').addEventListener('click', () => closeModal(null));
  el('modal-confirm').addEventListener('click', () => {
    const input = el('modal-input');
    closeModal(input.hidden ? true : input.value.trim() || null);
  });
  qsa('[data-close-modal]').forEach((node) => node.addEventListener('click', () => closeModal(null)));

  // 点击外部关闭下载菜单
  document.addEventListener('click', (event) => {
    const anchor = qs('.menu-anchor');
    const menu = el('download-menu');
    if (menu && !menu.hidden && anchor && !anchor.contains(event.target)) toggleDownloadMenu(false);
  });

  // 键盘：Esc 关闭浮层
  document.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape') return;
    if (el('modal') && !el('modal').hidden) closeModal(null);
    else if (el('palette-drawer') && !el('palette-drawer').hidden) closePaletteDrawer();
    else toggleDownloadMenu(false);
  });

  document.addEventListener('click', handleDelegatedClick);
  window.addEventListener('hashchange', () => {
    const intent = urlIntent();
    if (intent.step && state.project) selectStep(intent.step);
  });
  window.addEventListener('beforeunload', () => {
    for (const viewer of Object.values(state.viewers)) if (viewer) viewer.dispose();
    for (const viewer of Object.values(state.imageViewers)) if (viewer) viewer.destroy();
  });
}

function handleDelegatedClick(event) {
  const target = event.target;
  if (!(target instanceof Element)) return;

  const aiThumb = target.closest('[data-ai-role]');
  if (aiThumb) {
    event.preventDefault();
    selectAiView(aiThumb.dataset.aiRole);
    return;
  }
  const modeBtn = target.closest('[data-step2-mode]');
  if (modeBtn) {
    event.preventDefault();
    if (modeBtn.disabled) return;
    setStep1Mode(modeBtn.dataset.step2Mode);
    return;
  }
  const zoomBtn = target.closest('[data-zoom-in],[data-zoom-out],[data-zoom-fit],[data-zoom-100]');
  if (zoomBtn) {
    event.preventDefault();
    const n = Number(zoomBtn.dataset.zoomIn || zoomBtn.dataset.zoomOut || zoomBtn.dataset.zoomFit || zoomBtn.dataset.zoom100);
    const action = zoomBtn.dataset.zoomIn ? 'in' : zoomBtn.dataset.zoomOut ? 'out' : zoomBtn.dataset.zoomFit ? 'fit' : '100';
    zoomSheet(n, action);
    return;
  }
  const downloadStep = target.closest('[data-download-step]');
  if (downloadStep) {
    event.preventDefault();
    const n = Number(downloadStep.dataset.downloadStep);
    const key = downloadStep.dataset.downloadKey;
    const path = artifactsForStep(state.project, n)[key];
    if (path) downloadArtifact(path);
    else toast('该步骤还没有可用产物', 'warn');
    return;
  }
  const downloadBtn = target.closest('[data-download-artifact]');
  if (downloadBtn) {
    event.preventDefault();
    toggleDownloadMenu(false);
    downloadArtifact(downloadBtn.dataset.downloadArtifact, downloadBtn.dataset.downloadLabel);
    return;
  }
  const runBtn = target.closest('[data-run-step]');
  if (runBtn) {
    event.preventDefault();
    if (runBtn.disabled) return;
    runStep(Number(runBtn.dataset.runStep));
    return;
  }
  const retryBtn = target.closest('[data-retry-step]');
  if (retryBtn) {
    event.preventDefault();
    const n = Number(retryBtn.dataset.retryStep);
    const localError = state.errors[n];
    if (localError && localError.kind === 'load') {
      hideViewError(n);
      if (n === 2) loadModelData();
      else if (n === 3) loadPartsData();
      else if (n === 4) loadSequenceData(3, { force: true });
      else loadSheetData(n, { force: true });
    } else {
      runStep(n);
    }
    return;
  }
  const stepSelect = target.closest('[data-select-step]');
  if (stepSelect) {
    event.preventDefault();
    selectStep(Number(stepSelect.dataset.selectStep));
    return;
  }
  const partCard = target.closest('[data-part-id]');
  if (partCard) {
    event.preventDefault();
    selectPart(partCard.dataset.partId, { toggle: true });
  }
}

/* ------------------------------------------------------------------ */
/* 初始化                                                              */
/* ------------------------------------------------------------------ */

async function bootstrapConnection() {
  hideBanner();
  setStatus('正在连接本地服务…', 'busy');
  const [healthOk] = await Promise.all([loadHealth(), loadCapabilities(), loadDefaultPalette()]);
  if (healthOk) {
    await loadProjects();
    if (!state.project && state.projects.length === 0) {
      setStatus('请上传角色原图开始', 'idle');
    }
  } else if (el('btn-retry-connection')) {
    el('btn-retry-connection').hidden = false;
  }
}

async function init() {
  setupStaticEvents();
  setupUpload();
  setupPaletteDrawer();
  el('api-info').textContent = `同源 API · ${location.host || 'local'}`;
  setViewVisibility();
  renderStepNav();
  renderParamPanel();
  updateRunControls();
  renderProjectSelect();
  renderConnector('vengi', 'Vengi voxconvert');
  renderConnector('blender', 'Blender');
  renderEmptyState(2);
  setStatus('正在连接本地服务…', 'busy');

  const [healthOk] = await Promise.all([loadHealth(), loadCapabilities(), loadDefaultPalette()]);
  if (healthOk) {
    await loadProjects();
    if (!state.project && state.projects.length === 0) {
      setStatus('请上传角色原图开始', 'idle');
    }
  } else {
    renderProjectlessState();
  }
}

init().catch((err) => {
  showBanner(`工作台初始化失败：${errText(err)}`);
  setStatus('工作台初始化失败', 'error');
});
