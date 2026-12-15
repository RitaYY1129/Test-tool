type OpenApiFile = { name: string; content: string }
type HostResponse = { ok: boolean; data: unknown }

interface DesktopBridge {
  request(path: string, body?: string): Promise<HostResponse>
  pickOpenApi(): Promise<OpenApiFile | undefined>
  confirm(message: string): Promise<boolean>
}

declare global {
  interface Window {
    testPilotHost?: DesktopBridge
  }
}

interface Host {
  request(path: string, body?: string, signal?: AbortSignal): Promise<HostResponse>
  pickOpenApi(): Promise<OpenApiFile | undefined>
  confirm(message: string): Promise<boolean>
  reportUrl(projectId: number, reportId: number, source?: 'workflow' | 'evidence' | 'runner'): string
  artifactUrl(projectId: number, taskId: number, name: string): string
  attachmentUrl(projectId: number, id: string): string
  junitUrl(projectId: number, taskId: number): string
}

const apiPrefix = '/api'
const reportUrl: Host['reportUrl'] = (projectId, reportId, source) =>
  apiPrefix + '/projects/' + projectId + '/reports/' + (source ? source + '/' : '') + reportId
const artifactUrl = (projectId: number, taskId: number, name: string) =>
  apiPrefix + '/projects/' + projectId + '/tasks/' + taskId + '/artifacts/' + encodeURIComponent(name)
const attachmentUrl = (projectId: number, id: string) => apiPrefix + '/projects/' + projectId + '/attachments/' + encodeURIComponent(id)
const junitUrl = (projectId: number, taskId: number) => apiPrefix + '/projects/' + projectId + '/tasks/' + taskId + '/junit'

function pickBrowserOpenApi(): Promise<OpenApiFile | undefined> {
  return new Promise((resolve, reject) => {
    const input = document.createElement('input')
    input.type = 'file'
    input.accept = '.json,.yaml,.yml'
    input.hidden = true
    input.addEventListener('cancel', () => { input.remove(); resolve(undefined) }, { once: true })
    input.addEventListener('change', () => {
      const file = input.files?.[0]
      input.remove()
      if (!file) {
        resolve(undefined)
      } else if (file.size > 10 * 1024 * 1024) {
        reject(new Error('文件不能超过 10 MB。'))
      } else {
        file.text().then(content => resolve({ name: file.name, content }), reject)
      }
    }, { once: true })
    document.body.append(input)
    try { input.showPicker() } catch (error) { input.remove(); reject(error) }
  })
}

const browserHost: Host = {
  async request(path, body, signal) {
    const response = await fetch(apiPrefix + path, body === undefined ? { signal } : {
      method: 'POST',
      signal,
      headers: { 'Content-Type': 'application/json', 'X-TestPilot-Request': '1' },
      body,
    })
    return { ok: response.ok, data: await response.json() }
  },
  pickOpenApi: pickBrowserOpenApi,
  async confirm(message) { return window.confirm(message) },
  reportUrl,
  artifactUrl,
  attachmentUrl,
  junitUrl,
}

function desktopHost(bridge: DesktopBridge): Host {
  return {
    async request(path, body, signal) {
      signal?.throwIfAborted()
      const response = await bridge.request(path, body)
      signal?.throwIfAborted()
      return response
    },
    pickOpenApi: () => bridge.pickOpenApi(),
    confirm: message => bridge.confirm(message),
    reportUrl,
    artifactUrl,
    attachmentUrl,
    junitUrl,
  }
}

const bridge = window.testPilotHost
export const host = bridge ? desktopHost(bridge) : browserHost
