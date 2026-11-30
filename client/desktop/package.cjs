const { packager } = require('@electron/packager')
const { existsSync } = require('node:fs')
const { join, resolve } = require('node:path')

const appDirectory = resolve(__dirname, '..')
const [engineDirectory, outputDirectory] = process.argv.slice(2)
const frontend = join(appDirectory, 'dist')
const browserCache = process.env.TESTPILOT_PACK_BROWSER_CACHE === '1' ? join(appDirectory, '..', '.playwright-browsers') : undefined
if (!engineDirectory || !outputDirectory || !existsSync(join(engineDirectory, 'engine.exe')) || !existsSync(join(frontend, 'index.html'))) {
  throw new Error('请先构建 React 前端和 Python 执行服务。')
}
if (existsSync(join(outputDirectory, 'TestPilotAI-win32-x64'))) {
  throw new Error('目标目录已有构建，请选择新的输出目录。')
}
if (browserCache && !existsSync(browserCache)) throw new Error('未找到项目 Playwright 浏览器缓存。')

packager({
  dir: appDirectory,
  name: 'TestPilotAI',
  platform: 'win32',
  arch: 'x64',
  out: outputDirectory,
  asar: true,
  ignore: [/^\/(?:node_modules|src|dist|build)(?:\/|$)/, /^\/desktop\/package\.cjs$/],
  extraResource: [frontend, engineDirectory, ...(browserCache ? [browserCache] : [])],
  electronZipDir: process.env.TESTPILOT_ELECTRON_ZIP_DIRECTORY,
  download: { cacheRoot: process.env.electron_config_cache },
}).then(paths => console.log(paths.join('\n'))).catch(error => {
  console.error(error)
  process.exitCode = 1
})
