/**
 * dsh-beadvoxel-workbench — Host 半侧
 * ---------------------------------------------------------------------------
 * 职责：确保本地工作台服务（server/main.py，127.0.0.1:8892）在 DSH 启动/插件加载时可用。
 * 浏览器半侧（lib/client.js）在主面板内嵌 http://127.0.0.1:8892/。
 * 服务需要 Pillow + numpy：优先使用 DSH 运行时自带的 Python，而不是系统 python3。
 */
import fs from 'node:fs'
import http from 'node:http'
import os from 'node:os'
import path from 'node:path'
import { execFileSync, spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'

const HERE = path.dirname(fileURLToPath(import.meta.url))
const PLUGIN_ROOT = path.resolve(HERE, '..')
const SERVER = path.join(PLUGIN_ROOT, 'server', 'main.py')
const DATA_DIR = path.join(PLUGIN_ROOT, 'data')
const SERVER_JSON = path.join(DATA_DIR, 'server.json')
const LOG_FILE = path.join(DATA_DIR, 'server.log')
const PORT = Number(process.env.BEADVOXEL_PORT || 8892)
const PKG_VERSION = (() => {
  try {
    return JSON.parse(fs.readFileSync(path.join(PLUGIN_ROOT, 'package.json'), 'utf8')).version || '0.1.0'
  } catch {
    return '0.1.0'
  }
})()

function ping(timeout = 1500) {
  return new Promise((resolve) => {
    const req = http.get({ host: '127.0.0.1', port: PORT, path: '/api/health', timeout }, (res) => {
      let body = ''
      res.on('data', (c) => { body += c })
      res.on('end', () => {
        try {
          const j = JSON.parse(body)
          resolve(res.statusCode === 200 && j.ok ? j : false)
        } catch {
          resolve(false)
        }
      })
    })
    req.on('error', () => resolve(false))
    req.on('timeout', () => { req.destroy(); resolve(false) })
  })
}

function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms))
}

function readServerJson() {
  try {
    return JSON.parse(fs.readFileSync(SERVER_JSON, 'utf8'))
  } catch {
    return null
  }
}

function pidAlive(pid) {
  if (!pid || typeof pid !== 'number') return false
  try {
    process.kill(pid, 0)
    return true
  } catch {
    return false
  }
}

/** 找到带 Pillow+numpy 的 Python：env → DSH 运行时 → PATH。 */
function findPython(logger) {
  const candidates = []
  if (process.env.BEADVOXEL_PYTHON) candidates.push(process.env.BEADVOXEL_PYTHON)
  try {
    const rt = path.join(os.homedir(), '.dsh', 'dsh-runtimes')
    for (const name of fs.readdirSync(rt)) {
      const p = path.join(rt, name, 'dependencies', 'python', 'bin', 'python3')
      if (fs.existsSync(p)) candidates.push(p)
    }
  } catch { /* ignore */ }
  candidates.push('python3', '/usr/bin/python3', '/opt/homebrew/bin/python3', '/usr/local/bin/python3')
  for (const py of candidates) {
    try {
      execFileSync(py, ['-c', 'import PIL, numpy'], { timeout: 6000, stdio: 'ignore' })
      return py
    } catch { /* try next */ }
  }
  logger?.warn?.('[beadvoxel] 未找到带 Pillow/numpy 的 Python，退回 python3（步骤执行可能失败）')
  return 'python3'
}

function openLog() {
  try {
    fs.mkdirSync(DATA_DIR, { recursive: true })
    return fs.openSync(LOG_FILE, 'a')
  } catch {
    return 'ignore'
  }
}

let starting = false

async function ensureServer(ctx) {
  const logger = ctx?.logger
  if (!fs.existsSync(SERVER)) {
    logger?.warn?.(`[beadvoxel] 未找到服务入口：${SERVER}`)
    return false
  }
  const health = await ping()
  if (health && health.version === PKG_VERSION) return true
  if (health && health.version !== PKG_VERSION) {
    const info = readServerJson()
    if (info && pidAlive(info.pid)) {
      logger?.info?.(`[beadvoxel] 服务版本不一致（${health.version} → ${PKG_VERSION}），重启 pid ${info.pid}`)
      try { process.kill(info.pid, 'SIGTERM') } catch { /* ignore */ }
      for (let i = 0; i < 20; i += 1) {
        await sleep(150)
        if (!(await ping(600))) break
      }
    }
  }
  if (starting) return false
  starting = true
  try {
    const py = findPython(logger)
    const logFd = openLog()
    const child = spawn(py, [SERVER], {
      cwd: PLUGIN_ROOT,
      detached: true,
      stdio: ['ignore', logFd, logFd],
      env: { ...process.env, BEADVOXEL_PORT: String(PORT) }
    })
    child.unref()
    if (typeof logFd === 'number') { try { fs.closeSync(logFd) } catch { /* ignore */ } }
    logger?.info?.(`[beadvoxel] 启动本地工作台服务：${py} ${SERVER} (pid ${child.pid}, port ${PORT})`)
    for (let i = 0; i < 40; i += 1) {
      await sleep(300)
      const h = await ping(900)
      if (h) {
        logger?.info?.(`[beadvoxel] 服务就绪：v${h.version} http://127.0.0.1:${PORT}/`)
        return true
      }
    }
    logger?.warn?.('[beadvoxel] 服务启动超时，请查看 data/server.log')
    return false
  } catch (e) {
    logger?.warn?.(`[beadvoxel] 服务启动失败：${e?.message || e}`)
    return false
  } finally {
    starting = false
  }
}

export const name = 'dsh-beadvoxel-workbench'
export const inject = []

export function apply(ctx) {
  ensureServer(ctx).catch(() => {})
  if (typeof ctx?.effect === 'function') {
    ctx.effect(() => () => {
      /* 本地服务保持运行，下次打开 DSH 复用；版本不一致时自动重启 */
    })
  }
}

const plugin = { name, inject, apply }
export default plugin
