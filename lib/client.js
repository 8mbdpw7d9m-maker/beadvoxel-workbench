/**
 * dsh-beadvoxel-workbench — 浏览器半侧（手写 bundle，无需构建）
 * ---------------------------------------------------------------------------
 * 在 DSH Web GUI 左侧栏注册「立体拼豆工作台」入口，并在 main 面板内嵌本地工作台
 * http://127.0.0.1:8892/（host 半侧 lib/index.js 已拉起服务）。
 * 若内嵌页面交互异常，可用面板右上「在浏览器打开」走系统浏览器。
 */
window.__ModuleLoader__.load({
  id: 'dsh-beadvoxel-workbench',
  factory: (require) => {
    var module = { exports: {} }
    var exports = module.exports
    Object.defineProperty(exports, Symbol.toStringTag, { value: 'Module' })

    var React = require('react')
    var h = React.createElement
    var BVX = (window.__BVX__ = window.__BVX__ || {})
    BVX.React = React
    BVX.h = h

    var API = 'http://127.0.0.1:8892'
    var PANEL_KEY = 'beadvoxel-workbench'
    var PANEL_LABEL = '立体拼豆工作台'

    /* ── 样式（注入一次，前缀 bvx-，避免污染宿主） ───────────────────── */
    BVX.injectCss = function () {
      if (document.querySelector('style[data-plugin-css="dsh-beadvoxel-workbench"]')) return
      var css = `
.bvx-root{position:relative;display:flex;flex-direction:column;flex:1 1 0%;min-width:0;min-height:0;
  height:100%;width:100%;box-sizing:border-box;padding-top:var(--dsh-frame-top-clearance,0px);
  background:#0d1017;color:#e6e9ef;border-radius:10px;overflow:hidden;
  font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Hiragino Sans GB",sans-serif;}
.bvx-top{display:flex;align-items:center;gap:10px;padding:8px 14px;border-bottom:1px solid #1f2531;
  background:linear-gradient(180deg,#141924,#10141d);flex:0 0 auto}
.bvx-logo{width:22px;height:22px;border-radius:6px;display:flex;align-items:center;justify-content:center;
  font-size:13px;background:linear-gradient(135deg,#f59e0b,#ef4444);color:#111;font-weight:700}
.bvx-title{font-size:14px;font-weight:600;letter-spacing:.2px}
.bvx-sub{font-size:11.5px;color:#8b94a7;margin-left:2px}
.bvx-spacer{flex:1}
.bvx-badge{display:inline-flex;align-items:center;gap:6px;font-size:11.5px;color:#9aa4b8;
  border:1px solid #232b3a;border-radius:999px;padding:3px 10px;background:#11151f;white-space:nowrap}
.bvx-dot{width:7px;height:7px;border-radius:50%;background:#64748b}
.bvx-dot.ok{background:#22c55e;box-shadow:0 0 6px rgba(34,197,94,.7)}
.bvx-dot.warn{background:#f59e0b}
.bvx-dot.err{background:#ef4444}
.bvx-btn{font-size:12px;color:#dbe2ee;background:#1a2130;border:1px solid #2a3446;border-radius:7px;
  padding:5px 11px;cursor:pointer;transition:all .15s}
.bvx-btn:hover{background:#222c40;border-color:#3a4761}
.bvx-btn.primary{background:#2563eb;border-color:#3b82f6;color:#fff}
.bvx-btn.primary:hover{background:#1d4ed8}
.bvx-frame-wrap{position:relative;flex:1;min-height:0;background:#0b0e14}
.bvx-frame{width:100%;height:100%;border:0;display:block;background:#0d1017}
.bvx-mask{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;
  flex-direction:column;gap:12px;background:rgba(10,13,19,.96);z-index:3;padding:24px}
.bvx-mask h3{margin:0;font-size:15px;color:#e6e9ef}
.bvx-mask p{margin:0;font-size:12.5px;color:#8b94a7;line-height:1.7;text-align:center;max-width:560px}
.bvx-code{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px;background:#0f1420;
  border:1px solid #232b3a;border-radius:6px;padding:6px 10px;color:#93c5fd;user-select:all}
.bvx-actions{display:flex;gap:8px;flex-wrap:wrap;justify-content:center}
.bvx-sidebar-icon{display:flex;align-items:center;justify-content:center;font-size:15px;line-height:1}
.bvx-note{font-size:11px;color:#6b7488}
.bvx-spin{width:18px;height:18px;border-radius:50%;border:2px solid #2a3446;border-top-color:#3b82f6;
  animation:bvxspin .8s linear infinite}
@keyframes bvxspin{to{transform:rotate(360deg)}}
`
      var el = document.createElement('style')
      el.setAttribute('data-plugin-css', 'dsh-beadvoxel-workbench')
      el.textContent = css
      document.head.appendChild(el)
    }

    BVX.Panel = function Panel() {
      var [state, setState] = React.useState('booting') // booting | ok | fail
      var rootRef = React.useRef(null)
      var [health, setHealth] = React.useState(null)
      var [nonce, setNonce] = React.useState(0)
      var [showFrame, setShowFrame] = React.useState(true)

      // 兜底铺满：DSH 主面板容器若未把高度传递下来，这里按「父容器位置 + 窗口剩余高度」
      // 将根节点改为 fixed 贴到主面板区域（而不只是父容器高度），消除底部空白。
      React.useEffect(function () {
        var node = rootRef.current
        if (!node) return
        function normalize() {
          node.style.position = ''
          node.style.top = ''
          node.style.left = ''
          node.style.width = ''
          node.style.height = ''
          node.style.zIndex = ''
        }
        function fill() {
          var parent = node.parentElement
          if (!parent) return
          normalize()
          var pRect = parent.getBoundingClientRect()
          var avail = Math.max(0, (window.innerHeight || 0) - Math.max(0, pRect.top))
          var natural = node.getBoundingClientRect()
          // 原生 flex 已铺满（差值 <6px）就不动
          if (natural.height >= avail - 6) return
          // 兜底：fixed 贴在主面板区域，铺到窗口底部
          node.style.position = 'fixed'
          node.style.top = Math.max(0, pRect.top) + 'px'
          node.style.left = Math.max(0, pRect.left) + 'px'
          node.style.width = Math.max(200, pRect.width) + 'px'
          node.style.height = Math.max(240, avail) + 'px'
          node.style.zIndex = '30'
          node.style.borderRadius = '0'
        }
        var raf = 0
        function schedule() {
          cancelAnimationFrame(raf)
          raf = requestAnimationFrame(fill)
        }
        schedule()
        var t1 = setTimeout(schedule, 250)
        var t2 = setTimeout(schedule, 1200)
        window.addEventListener('resize', schedule)
        var ro = null
        try {
          ro = new ResizeObserver(schedule)
          if (node.parentElement) ro.observe(node.parentElement)
        } catch (e) { /* ignore */ }
        return function () {
          cancelAnimationFrame(raf)
          clearTimeout(t1); clearTimeout(t2)
          window.removeEventListener('resize', schedule)
          if (ro) try { ro.disconnect() } catch (e) { /* ignore */ }
        }
      }, [])

      React.useEffect(function () {
        var alive = true
        var tries = 0
        function check() {
          fetch(API + '/api/health', { cache: 'no-store' })
            .then(function (r) { return r.json() })
            .then(function (j) {
              if (!alive) return
              if (j && j.ok) { setHealth(j); setState('ok') } else { retry() }
            })
            .catch(function () { if (alive) retry() })
        }
        function retry() {
          tries += 1
          if (tries > 20) { if (alive) setState('fail'); return }
          if (alive) setState('booting')
          setTimeout(check, 500)
        }
        check()
        return function () { alive = false }
      }, [nonce])

      var body
      if (state === 'booting') {
        body = h('div', { className: 'bvx-mask' },
          h('div', { className: 'bvx-spin' }),
          h('h3', null, '正在启动本地工作台服务…'),
          h('p', null, '首次加载会拉起 python 服务（127.0.0.1:8892），约需 1–3 秒。'))
      } else if (state === 'fail') {
        body = h('div', { className: 'bvx-mask' },
          h('h3', null, '本地工作台服务未启动'),
          h('p', null, '请重试；若仍失败，查看日志 data/server.log，或在终端手动运行：'),
          h('div', { className: 'bvx-code', style: { userSelect: 'all' } }, 'python3 server/main.py'),
          h('div', { className: 'bvx-actions' },
            h('button', { className: 'bvx-btn primary', onClick: function () { setNonce(nonce + 1) } }, '重试启动'),
            h('button', { className: 'bvx-btn', onClick: function () { window.open(API + '/', '_blank', 'noopener') } }, '尝试浏览器打开')))
      } else {
        body = h('div', { className: 'bvx-frame-wrap' },
          showFrame
            ? h('iframe', {
                key: 'f' + nonce,
                className: 'bvx-frame',
                src: API + '/?embed=1',
                title: 'BeadVoxel 工作台',
                allow: 'clipboard-read; clipboard-write',
                onError: function () { setState('fail') }
              })
            : h('div', { className: 'bvx-mask' },
                h('h3', null, '已切换为外部浏览器模式'),
                h('p', null, '工作台已在系统浏览器打开；点击下方按钮可恢复内嵌。'),
                h('button', { className: 'bvx-btn primary', onClick: function () { setShowFrame(true) } }, '恢复内嵌')))
      }

      return h('div', { ref: rootRef, className: 'bvx-root' },
        h('div', { className: 'bvx-top' },
          h('div', { className: 'bvx-logo' }, '🧩'),
          h('div', { className: 'bvx-title' }, PANEL_LABEL),
          h('div', { className: 'bvx-sub' }, '原画 → 体素 → 拆件 → 拼豆图纸'),
          h('div', { className: 'bvx-spacer' }),
          h('div', { className: 'bvx-badge', title: health ? ('服务 v' + health.version + ' · 端口 ' + health.port) : '检测中' },
            h('span', { className: 'bvx-dot ' + (state === 'ok' ? 'ok' : state === 'fail' ? 'err' : 'warn') }),
            state === 'ok' ? ('服务正常' + (health ? ' · v' + health.version : '')) : state === 'fail' ? '服务离线' : '启动中'),
          h('div', { className: 'bvx-spacer' }),
          state === 'ok'
            ? [
                h('button', {
                  key: 'reload',
                  className: 'bvx-btn',
                  onClick: function () { setShowFrame(true); setNonce(nonce + 1) },
                  title: '重新加载内嵌工作台'
                }, '刷新'),
                h('button', {
                  key: 'open',
                  className: 'bvx-btn primary',
                  onClick: function () { window.open(API + '/', '_blank', 'noopener') }
                }, '浏览器打开'),
                h('button', {
                  key: 'external',
                  className: 'bvx-btn',
                  onClick: function () { setShowFrame(false) },
                  title: '内嵌页面交互异常时，切换为外层提示'
                }, '内嵌切换')
              ]
            : null),
        body)
    }

    BVX.SidebarIcon = function SidebarIcon() {
      return h('span', { className: 'bvx-sidebar-icon' }, '🧩')
    }

    BVX.apply = function (ctx) {
      BVX.ctx = ctx
      BVX.injectCss()
      try {
        ctx.slots.inject('main', function* () {
          yield ctx.slots.register({ name: 'main', key: PANEL_KEY }, BVX.Panel)
        })
      } catch (err) {
        console.error('[beadvoxel] 注册主面板失败', err)
      }
      try {
        ctx.slots.inject('sidebar.panellist', function () {
          return ctx.slots.register(
            { name: 'sidebar.panellist', id: PANEL_KEY, order: 6, label: PANEL_LABEL },
            BVX.SidebarIcon
          )
        })
      } catch (err) {
        console.error('[beadvoxel] 注册侧栏入口失败', err)
      }
    }

    exports.name = 'dsh-beadvoxel-workbench'
    exports.inject = ['slots', 'layout']
    exports.apply = BVX.apply
    exports.Panel = BVX.Panel
    return module.exports
  }
})
