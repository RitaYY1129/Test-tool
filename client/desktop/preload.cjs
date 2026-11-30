const { contextBridge, ipcRenderer } = require('electron')

contextBridge.exposeInMainWorld('testPilotHost', {
  request: (path, body) => ipcRenderer.invoke('testpilot:request', path, body),
  pickOpenApi: () => ipcRenderer.invoke('testpilot:pick-openapi'),
  confirm: message => ipcRenderer.invoke('testpilot:confirm', message),
})
