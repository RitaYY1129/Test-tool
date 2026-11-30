const { dialog, ipcMain } = require('electron')
const { open } = require('node:fs/promises')
const { basename } = require('node:path')

const maxBytes = 10 * 1024 * 1024
const projectPath = /^\/projects(?:\/[0-9]+(?:\/[a-z0-9-]+)*)?$/
const readOnlyPaths = new Set(['/workbench', '/system/status'])

function registerHost(window, origin, apiOrigin = origin) {
  function assertSender(event) {
    const frame = event.senderFrame
    if (event.sender !== window.webContents || !frame || frame.parent || new URL(frame.url).origin !== origin) {
      throw new Error('请求来源无效。')
    }
  }

  ipcMain.handle('testpilot:request', async (event, path, body) => {
    assertSender(event)
    if (typeof path !== 'string' || (!projectPath.test(path) && !(body === undefined && readOnlyPaths.has(path)))) {
      throw new Error('接口路径无效。')
    }
    if (body !== undefined && (typeof body !== 'string' || Buffer.byteLength(body) > maxBytes)) {
      throw new Error('请求格式无效或超过 10 MB。')
    }
    const response = await fetch(apiOrigin + '/api' + path, body === undefined ? { redirect: 'error' } : {
      method: 'POST',
      redirect: 'error',
      headers: { 'Content-Type': 'application/json', 'X-TestPilot-Request': '1' },
      body,
    })
    return { ok: response.ok, data: await response.json() }
  })

  ipcMain.handle('testpilot:pick-openapi', async event => {
    assertSender(event)
    const { canceled, filePaths } = await dialog.showOpenDialog(window, {
      title: '导入 OpenAPI',
      properties: ['openFile'],
      filters: [{ name: 'OpenAPI 文档', extensions: ['json', 'yaml', 'yml'] }],
    })
    if (canceled || !filePaths.length) return undefined
    const path = filePaths[0]
    const file = await open(path, 'r')
    try {
      const info = await file.stat()
      if (!info.isFile() || info.size > maxBytes) throw new Error('请选择不超过 10 MB 的文件。')
      const contents = await file.readFile()
      if (contents.length > maxBytes) throw new Error('文件不能超过 10 MB。')
      return { name: basename(path), content: contents.toString('utf8').replace(/^\uFEFF/, '') }
    } finally {
      await file.close()
    }
  })

  ipcMain.handle('testpilot:confirm', async (event, message) => {
    assertSender(event)
    if (typeof message !== 'string' || !message || message.length > 500) throw new Error('确认内容无效。')
    const { response } = await dialog.showMessageBox(window, {
      type: 'question',
      title: 'TestPilot AI',
      message,
      buttons: ['取消', '确认'],
      defaultId: 0,
      cancelId: 0,
    })
    return response === 1
  })
}

module.exports = { registerHost }
