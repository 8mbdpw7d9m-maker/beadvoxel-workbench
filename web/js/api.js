/**
 * BeadVoxel 工作台 · API 客户端
 *
 * 只在浏览器里指向同源相对路径（`/api/...`），保证 DSH 插件 iframe 内嵌、
 * 以及本地工作台页面直接打开两种场景都不写死域名。
 * createApi(baseUrl) 可注入绝对地址，便于 scripts/test_web.mjs 在 node
 * 里对 mock HTTP server 做端到端逻辑自测。
 */

export class ApiError extends Error {
  constructor(message, { status = 0, payload = null, path = '', cause = null } = {}) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.payload = payload;
    this.path = path;
    this.cause = cause;
  }
}

function encodeId(id) {
  return encodeURIComponent(String(id == null ? '' : id));
}

function encodeRelPath(relpath) {
  return String(relpath || '')
    .split('/')
    .filter((s) => s !== '' && s !== '.' && s !== '..')
    .map(encodeURIComponent)
    .join('/');
}

export function createApi(baseUrl = '') {
  const root = String(baseUrl || '').replace(/\/+$/, '');

  function url(path) {
    return `${root}${path}`;
  }

  async function request(path, { method = 'GET', body = null, timeoutMs = 30_000, signal = null } = {}) {
    const controller = new AbortController();
    let timedOut = false;
    const timer =
      timeoutMs > 0
        ? setTimeout(() => {
            timedOut = true;
            controller.abort();
          }, timeoutMs)
        : null;
    const onAbort = () => controller.abort();
    if (signal) {
      if (signal.aborted) controller.abort();
      else signal.addEventListener('abort', onAbort, { once: true });
    }
    let res;
    try {
      res = await fetch(url(path), {
        method,
        headers: body != null ? { 'Content-Type': 'application/json' } : undefined,
        body: body != null ? JSON.stringify(body) : undefined,
        cache: 'no-store',
        signal: controller.signal,
      });
    } catch (err) {
      if (err && err.name === 'AbortError') {
        throw new ApiError(timedOut ? `请求超时（${path}）` : '请求已取消', { path, cause: err });
      }
      throw new ApiError(`无法连接本地服务：${err && err.message ? err.message : err}`, { path, cause: err });
    } finally {
      if (timer) clearTimeout(timer);
      if (signal) signal.removeEventListener('abort', onAbort);
    }

    const text = await res.text();
    let data = null;
    if (text) {
      try {
        data = JSON.parse(text);
      } catch {
        throw new ApiError(`接口返回的内容不是 JSON（HTTP ${res.status}，${path}）`, {
          status: res.status,
          payload: text.slice(0, 300),
          path,
        });
      }
    }
    if (!res.ok) {
      const msg = (data && (data.error || data.message)) || `HTTP ${res.status}（${path}）`;
      throw new ApiError(msg, { status: res.status, payload: data, path });
    }
    if (data && data.ok === false) {
      throw new ApiError(data.error || '后端返回失败（ok:false）', { status: res.status, payload: data, path });
    }
    return data;
  }

  async function requestBlob(path, { timeoutMs = 120_000 } = {}) {
    const controller = new AbortController();
    let timedOut = false;
    const timer =
      timeoutMs > 0
        ? setTimeout(() => {
            timedOut = true;
            controller.abort();
          }, timeoutMs)
        : null;
    let res;
    try {
      res = await fetch(url(path), { cache: 'no-store', signal: controller.signal });
    } catch (err) {
      if (err && err.name === 'AbortError') {
        throw new ApiError(timedOut ? `下载超时（${path}）` : '下载已取消', { path, cause: err });
      }
      throw new ApiError(`下载失败：${err && err.message ? err.message : err}`, { path, cause: err });
    } finally {
      if (timer) clearTimeout(timer);
    }
    if (!res.ok) {
      let detail = '';
      try {
        const t = await res.text();
        const j = JSON.parse(t);
        detail = (j && j.error) || '';
      } catch {
        /* 忽略：非 JSON 错误体 */
      }
      throw new ApiError(detail || `下载失败（HTTP ${res.status}）`, { status: res.status, path });
    }
    return res.blob();
  }

  return {
    baseUrl: root,

    health: () => request('/api/health', { timeoutMs: 8000 }),
    capabilities: () => request('/api/capabilities', { timeoutMs: 10_000 }),
    listPalettes: () => request('/api/palettes', { timeoutMs: 10_000 }),
    getPalette: (paletteId = 'mard291') => request(`/api/palettes/${encodeId(paletteId)}`, { timeoutMs: 15_000 }),

    listProjects: () => request('/api/projects', { timeoutMs: 10_000 }),
    /** 删除项目（含项目目录与全部产物）；后端 DELETE /api/project/<id>。 */
    deleteProject: (projectId) =>
      request(`/api/project/${encodeId(projectId)}`, { method: 'DELETE', timeoutMs: 30_000 }),
    createProject: (name) => request('/api/projects', { method: 'POST', body: { name } }),
    getProject: (projectId) => request(`/api/project/${encodeId(projectId)}`, { timeoutMs: 15_000 }),
    /**
     * 上传/替换单个视图。
     * role = 'front' | 'right' | 'top'（默认 front）；三视图语义见 CONTRACT §3.2a。
     */
    uploadSource: (projectId, filename, dataBase64, { role = 'front' } = {}) =>
      request(`/api/project/${encodeId(projectId)}/upload`, {
        method: 'POST',
        body: { filename, data_base64: dataBase64, role },
        timeoutMs: 120_000,
      }),
    /** 删除某个视图：POST /upload {remove:true, role}。 */
    removeSource: (projectId, role) =>
      request(`/api/project/${encodeId(projectId)}/upload`, {
        method: 'POST',
        body: { remove: true, role },
        timeoutMs: 30_000,
      }),
    updateSettings: (projectId, settings) =>
      request(`/api/project/${encodeId(projectId)}/settings`, { method: 'POST', body: { settings }, timeoutMs: 20_000 }),
    updatePalette: (projectId, name, colors) =>
      request(`/api/project/${encodeId(projectId)}/palette`, { method: 'POST', body: { name, colors }, timeoutMs: 30_000 }),

    // 步骤执行可能很久（Blender/大图），不设超时。
    runStep: (projectId, n) =>
      request(`/api/project/${encodeId(projectId)}/step/${Number(n)}`, { method: 'POST', timeoutMs: 0 }),
    runAll: (projectId) => request(`/api/project/${encodeId(projectId)}/run-all`, { method: 'POST', timeoutMs: 0 }),

    getModel: (projectId) => request(`/api/project/${encodeId(projectId)}/model`, { timeoutMs: 30_000 }),
    getParts: (projectId) => request(`/api/project/${encodeId(projectId)}/parts`, { timeoutMs: 30_000 }),

    artifactUrl: (projectId, relpath) => `/api/project/${encodeId(projectId)}/artifact/${encodeRelPath(relpath)}`,
    /** 取文本产物（layout.json / legend.json 等）。 */
    async getArtifactText(projectId, relpath, { timeoutMs = 30_000 } = {}) {
      const blob = await requestBlob(`/api/project/${encodeId(projectId)}/artifact/${encodeRelPath(relpath)}`, { timeoutMs });
      return blob.text();
    },
    /** 取二进制产物（下载用），返回 Blob。 */
    downloadArtifact: (projectId, relpath) =>
      requestBlob(`/api/project/${encodeId(projectId)}/artifact/${encodeRelPath(relpath)}`),
  };
}

/** 把异常统一成一句人类可读的中文提示。 */
export function errorMessage(err) {
  if (!err) return '未知错误';
  if (err instanceof ApiError) return err.message;
  if (err instanceof Error) return err.message || String(err);
  return String(err);
}
