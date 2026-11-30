const { app, BrowserWindow, dialog } = require('electron')
const { spawn } = require('node:child_process')
const { existsSync, mkdirSync, watch } = require('node:fs')
const { join, resolve, delimiter } = require('node:path')
const readline = require('node:readline')
const { registerHost } = require('./host.cjs')

let engine
let closing = false
let shutdownComplete = false
let vite
let sourceWatcher
let restartTimer
let restarting = false
const root = resolve(__dirname, '..', '..')
const clientRoot = join(root, 'client')
const devWeb = !app.isPackaged && process.argv.includes('--dev-web')
const dev = devWeb || (!app.isPackaged && process.argv.includes('--dev'))
const devData = join(root, '.testpilot-dev')
const assets = app.isPackaged ? join(process.resourcesPath, 'dist') : join(__dirname, '..', 'dist')

if (dev) {
  const profile = join(devData, 'profile')
  mkdirSync(profile, { recursive: true })
  if (!app.commandLine.hasSwitch('user-data-dir')) app.setPath('userData', profile)
}

function startEngine(port = 0) {
  const standalone = join(process.resourcesPath, 'engine', process.platform === 'win32' ? 'engine.exe' : 'engine')
  const workspace = app.isPackaged && existsSync(join(process.resourcesPath, 'workspace-engine.enabled'))
    ? resolve(process.resourcesPath, '..', '..', '..', '..') : root
  const local = process.platform === 'win32' ? join(workspace, '.venv-1', 'Scripts', 'python.exe') : join(workspace, '.venv', 'bin', 'python')
  const workspaceMode = app.isPackaged && workspace !== root
  if (workspaceMode && (!existsSync(local) || !existsSync(join(workspace, 'src', 'testpilot', 'web.py')))) {
    throw new Error('当前工作区的 Python 引擎或虚拟环境不存在。')
  }
  const bundled = app.isPackaged && !workspaceMode
  if (bundled && !existsSync(standalone)) throw new Error('安装目录缺少 Python 执行服务。')
  const executable = bundled ? standalone : workspaceMode ? local : process.env.TESTPILOT_PYTHON || (existsSync(local) ? local : 'python')
  const cwd = app.isPackaged ? app.getPath('userData') : workspace
  const bundledBrowsers = join(app.isPackaged ? process.resourcesPath : workspace, '.playwright-browsers')
  if (app.isPackaged) mkdirSync(cwd, { recursive: true })
  const engineArgs = bundled ? [] : ['-m', 'testpilot.web']
  engineArgs.push('--desktop')
  if (dev) engineArgs.push('--api-only')
  else engineArgs.push('--assets', assets)
  if (port) engineArgs.push('--port', String(port))
  const database = process.env.TESTPILOT_DB || (dev ? join(devData, 'testpilot.db') : undefined)
  if (database) engineArgs.push('--db', database)
  return new Promise((resolve, reject) => {
    engine = spawn(executable, engineArgs, {
      cwd,
      env: { ...process.env,
        ...(existsSync(bundledBrowsers) && !process.env.PLAYWRIGHT_BROWSERS_PATH ? { PLAYWRIGHT_BROWSERS_PATH: bundledBrowsers } : {}),
        PYTHONPATH: [join(workspace, 'src'), process.env.PYTHONPATH].filter(Boolean).join(delimiter) },
      stdio: ['pipe', 'pipe', 'pipe'],
      windowsHide: true,
    })
    const reader = readline.createInterface({ input: engine.stdout })
    let diagnostics = ''
    const timer = setTimeout(() => reject(new Error('Python 服务启动超时。')), 60000)
    engine.stderr.on('data', chunk => { diagnostics = (diagnostics + chunk).slice(-2000) })
    engine.once('error', error => { clearTimeout(timer); reject(error) })
    engine.once('exit', code => {
      clearTimeout(timer)
      reject(new Error(diagnostics.trim() || 'Python 服务退出，退出码 ' + code))
    })
    reader.on('line', line => {
      try {
        const value = JSON.parse(line)
        const url = new URL(value.url)
        if (url.protocol === 'http:' && url.hostname === '127.0.0.1' && url.port) {
          clearTimeout(timer)
          resolve(url.origin)
        }
      } catch {
        // 服务诊断输出可能包含普通文本。
      }
    })
  })
}

function stopEngine() {
  const process = engine
  if (!process?.pid || process.exitCode !== null || process.signalCode !== null) return Promise.resolve()
  return new Promise(resolve => {
    const timer = setTimeout(() => process.kill(), 35000)
    process.once('exit', () => { clearTimeout(timer); resolve() })
    process.stdin.on('error', () => {})
    process.stdin.end()
  })
}

function watchEngine(port) {
  function restartSoon() {
    clearTimeout(restartTimer)
    if (closing) return
    restartTimer = setTimeout(async () => {
      if (restarting) { restartSoon(); return }
      restarting = true
      try {
        await stopEngine()
        if (!closing) {
          await startEngine(port)
          console.info('[TestPilot] Python 引擎已重新加载')
        }
      } catch (error) {
        console.error('[TestPilot] Python 引擎重启失败', error.message)
      } finally {
        restarting = false
      }
    }, 300)
  }
  sourceWatcher = watch(join(root, 'src', 'testpilot'), { recursive: true }, (_event, file) => {
    if (file && /\.(py|mjs)$/i.test(file)) restartSoon()
  })
  sourceWatcher.on('error', error => console.error('[TestPilot] Python 文件监听结束', error.message))
}

async function startDevServer(apiOrigin) {
  const [{ createServer }, { default: react }] = await Promise.all([import('vite'), import('@vitejs/plugin-react')])
  let rendererOrigin
  vite = await createServer({
    root: clientRoot,
    configFile: false,
    plugins: [react()],
    server: { host: '127.0.0.1', cors: false, fs: { allow: [clientRoot] },
      proxy: { '/api/': { target: apiOrigin, changeOrigin: true,
        configure(proxy) {
          proxy.on('proxyReq', (outgoing, request) => {
            // Python 仍校验请求来源，只转换当前开发页面的同源请求。
            if (request.headers.origin === rendererOrigin && rendererOrigin) outgoing.setHeader('origin', apiOrigin)
          })
        },
      } } },
  })
  await vite.listen()
  rendererOrigin = 'http://127.0.0.1:' + vite.httpServer.address().port
  console.info(`[TestPilot] ${devWeb ? '网页调试' : '桌面调试'} ${rendererOrigin}`)
  watchEngine(new URL(apiOrigin).port)
  return rendererOrigin
}

async function openWindow() {
  const apiOrigin = await startEngine()
  const origin = dev ? await startDevServer(apiOrigin) : apiOrigin
  if (devWeb) return
  const window = new BrowserWindow({
    width: 1320,
    height: 860,
    minWidth: 720,
    minHeight: 540,
    title: dev ? 'TestPilot AI · 开发调试' : 'TestPilot AI',
    autoHideMenuBar: true,
    show: false,
    webPreferences: {
      preload: join(__dirname, 'preload.cjs'),
      nodeIntegration: false,
      contextIsolation: true,
      sandbox: true,
    },
  })
  registerHost(window, origin, apiOrigin)
  if (dev) {
    window.on('page-title-updated', event => event.preventDefault())
    window.webContents.on('before-input-event', (event, input) => {
      if (input.type === 'keyDown' && input.key === 'F12') {
        event.preventDefault()
        window.webContents.toggleDevTools()
      }
    })
  }
  window.webContents.setWindowOpenHandler(() => ({ action: 'deny' }))
  window.webContents.on('will-navigate', (event, url) => {
    if (new URL(url).origin !== origin) event.preventDefault()
  })
  window.once('ready-to-show', () => window.show())
  await window.loadURL(origin)
}

app.whenReady().then(openWindow).catch(error => {
  if (devWeb) {
    console.error('[TestPilot] 网页调试启动失败', error.message)
    process.exitCode = 1
  } else dialog.showErrorBox('TestPilot AI 无法启动', error.message)
  app.quit()
})

if (devWeb) process.on('SIGINT', () => app.quit())
app.on('window-all-closed', () => app.quit())
app.on('before-quit', event => {
  if (shutdownComplete) return
  event.preventDefault()
  if (closing) return
  closing = true
  clearTimeout(restartTimer)
  sourceWatcher?.close()
  void Promise.allSettled([stopEngine(), vite?.close()]).then(() => {
    shutdownComplete = true
    if (process.exitCode) app.exit(process.exitCode)
    else app.quit()
  })
})
