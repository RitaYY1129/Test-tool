/// <reference types="vite/client" />
import { Modal } from './Modal'
import { useEffect, useState } from 'react'
import github from '../../examples/ci/github-actions.yml?raw'
import gitlab from '../../examples/ci/gitlab-ci.yml?raw'
import jenkins from '../../examples/ci/Jenkinsfile?raw'
import { api, errorMessage } from './api'
import { Empty, Notice } from './components'
import { host } from './host'

const templates = [
  { platform: 'GitHub Actions', file: '.github/workflows/testpilot.yml', source: github },
  { platform: 'GitLab CI', file: '.gitlab-ci.yml', source: gitlab },
  { platform: 'Jenkins', file: 'Jenkinsfile', source: jenkins },
]

type RunnerOverview = {
  runners: { id: number; name: string; kind: string; version: string; enabled: boolean }[]
  runs: { id: number; run_key: string; runner_name: string; environment_name?: string; status: string; finished_at?: string }[]
}
const runnerStatus: Record<string, string> = { queued: '排队中', running: '执行中', passed: '通过', failed: '失败',
  error: '出错', cancelled: '已取消', completed: '已完成' }

function useRunnerOverview(projectId?: number) {
  const [state, setState] = useState<{ data?: RunnerOverview; error?: string }>({})
  useEffect(() => {
    if (!projectId) return
    const controller = new AbortController()
    api<RunnerOverview>('/projects/' + projectId + '/runner-overview', undefined, controller.signal)
      .then(data => { if (!controller.signal.aborted) setState({ data }) })
      .catch(error => { if (!controller.signal.aborted) setState({ error: errorMessage(error) }) })
    return () => controller.abort()
  }, [projectId])
  return state
}

export function Integrations({ projectId }: { projectId?: number }) {
  const [index, setIndex] = useState(0)
  const [notice, setNotice] = useState({ text: '', error: false })
  const template = templates[index]
  const runners = useRunnerOverview(projectId)
  const [feedback, setFeedback] = useState<{ configured: boolean; runs: { key: string; gate: string; received_at: string;
    environment: string; passed: number; failed: number; error: number }[] }>()
  const [token, setToken] = useState('')
  const [revision, setRevision] = useState(0)
  const [feedbackError, setFeedbackError] = useState('')
  const [rotating, setRotating] = useState(false)
  const [channel, setChannel] = useState<boolean>()
  const [webhook, setWebhook] = useState('')
  const [channelBusy, setChannelBusy] = useState(false)
  const [channelDialog, setChannelDialog] = useState<'edit' | 'clear'>()
  useEffect(() => {
    if (!projectId) return
    const controller = new AbortController()
    api<typeof feedback>('/projects/' + projectId + '/ci-feedback', undefined, controller.signal)
      .then(data => { if (!controller.signal.aborted) setFeedback(data) })
      .catch(error => { if (!controller.signal.aborted) setFeedbackError(errorMessage(error)) })
    api<{ configured: boolean }>('/projects/' + projectId + '/notification-channel', undefined, controller.signal)
      .then(data => { if (!controller.signal.aborted) setChannel(data.configured) })
      .catch(error => { if (!controller.signal.aborted) setFeedbackError(errorMessage(error)) })
    return () => controller.abort()
  }, [projectId, revision])

  async function rotate() {
    if (!projectId || rotating) return
    setRotating(true)
    setFeedbackError('')
    try {
      if (feedback?.configured && !await host.confirm('生成新令牌会使旧 CI 令牌失效。是否继续？')) return
      const result = await api<{ token: string }>('/projects/' + projectId + '/ci-feedback', { rotate: true })
      setToken(result.token); setRevision(value => value + 1)
    } catch (error) { setFeedbackError(errorMessage(error)) }
    finally { setRotating(false) }
  }
  async function updateChannel(clear: boolean) {
    if (!projectId || channelBusy) return
    setChannelBusy(true); setFeedbackError('')
    try {
      const { configured } = await api<{ configured: boolean }>('/projects/' + projectId + '/notification-channel',
        clear ? { action: 'clear' } : { action: 'save', url: webhook })
      setChannel(configured); setWebhook(''); setChannelDialog(undefined)
    } catch (error) { setFeedbackError(errorMessage(error)) }
    finally { setChannelBusy(false) }
  }
  return <div className="request-content"><section className="panel">
    <div className="panel-heading"><div><h3>流水线模板</h3><span className="subtle">{template.file}</span></div>
      <div className="actions">
        <select aria-label="流水线平台" value={index} onChange={event => {
          setIndex(Number(event.target.value))
          setNotice({ text: '', error: false })
        }}>{templates.map((item, position) => <option key={item.platform} value={position}>{item.platform}</option>)}</select>
        <button className="button primary" onClick={async () => {
          try {
            await navigator.clipboard.writeText(template.source)
            setNotice({ text: '已复制 ' + template.platform + ' 模板。', error: false })
          } catch (err) { setNotice({ text: errorMessage(err), error: true }) }
        }}>复制模板</button>
      </div>
    </div>
    <Notice text={notice.text} error={notice.error} />
    <div className="editor-content">
      <p className="subtle">将模板放在所示路径，配置数据库、项目、环境和套件变量。流水线调用仓库中的 examples/ci/run-regression.sh。</p>
      <pre className="code-view">{template.source}</pre>
    </div>
  </section>
    <section className="panel">
      <div className="panel-heading"><div><h3>CI 自动回流</h3><span className="subtle">{feedback?.configured ? '已配置项目令牌' : '未配置项目令牌'}</span></div>
        <div className="actions"><button className="button secondary" disabled={!projectId} onClick={() => setRevision(value => value + 1)}>刷新</button>
          <button className="button primary" disabled={!feedback || rotating} onClick={() => void rotate()}>生成回流令牌</button></div></div>
      <Notice text={feedbackError} error />
      <div className="editor-content">
        <p className="subtle">执行器设置 TESTPILOT_CI_ORIGIN 和 TESTPILOT_CI_TOKEN。远程回流通过 HTTPS 代理转发回流接口。</p>
        {token && <label className="field">新令牌（仅本次显示）<input readOnly value={token} /></label>}
      </div>
      {feedback?.runs.length ? <div className="table-scroll"><table>
        <thead><tr><th>执行标识</th><th>环境</th><th>通过 / 失败</th><th>门禁</th><th>接收时间</th></tr></thead>
        <tbody>{feedback.runs.map(run => <tr key={run.key}><td>{run.key}</td><td>{run.environment || '—'}</td>
          <td>{run.passed} / {run.failed + run.error}</td><td>{({ passed: '通过', blocked: '拦截', pending: '待判定' })[run.gate as 'passed' | 'blocked' | 'pending']}</td>
          <td>{run.received_at}</td></tr>)}</tbody>
      </table></div> : <Empty title="暂无自动回流记录" />}
    </section>
    <section className="panel">
      <div className="panel-heading"><div><h3>项目失败通知</h3>
        <span className="subtle">{channel ? '已启用项目 Webhook' : '未启用'}</span></div>
        <div className="actions">
          {channel && <button type="button" className="button secondary" disabled={channelBusy} onClick={() => setChannelDialog('clear')}>停用</button>}
          <button className="button primary" disabled={!projectId || channelBusy} onClick={() => setChannelDialog('edit')}>配置渠道</button>
        </div></div>
      {channelDialog && <Modal title={channelDialog === 'edit' ? '配置通知渠道' : '停用通知渠道'} busy={channelBusy}
        close={() => { setChannelDialog(undefined); setWebhook(''); setFeedbackError('') }}>
        <form className="environment-form" onSubmit={event => { event.preventDefault(); void updateChannel(channelDialog === 'clear') }}>
          {channelDialog === 'edit' ? <><label className="field">HTTPS Webhook<input type="password" autoComplete="off" maxLength={1800}
            value={webhook} onChange={event => setWebhook(event.target.value)} placeholder="填写钉钉或企业微信 Webhook 地址" /></label>
            <p className="subtle">项目执行失败或 CI 回流拦截时使用同一渠道。地址加密保存。</p></> : <p>确认移除当前项目的通知渠道？</p>}
          <Notice text={feedbackError} error />
          <div className="modal-form-footer"><button className={'button ' + (channelDialog === 'clear' ? 'danger' : 'primary')}
            disabled={channelBusy || (channelDialog === 'edit' && !webhook.trim())}>{channelDialog === 'edit' ? '保存渠道' : '确认停用'}</button></div>
        </form>
      </Modal>}
    </section>
    <section className="panel">
      <div className="panel-heading"><div><h3>外部 Runner 回流记录</h3>
        <span className="subtle">来自当前项目已登记的 Runner 与 CLI 导入记录</span></div></div>
      <Notice text={runners.error ?? ''} error />
      {runners.data?.runs.length ? <div className="table-scroll"><table>
        <thead><tr><th>执行编号</th><th>Runner</th><th>环境</th><th>状态</th><th>完成时间</th></tr></thead>
        <tbody>{runners.data.runs.map(run => <tr key={run.id}><td className="mono">{run.run_key}</td>
          <td>{run.runner_name}</td><td>{run.environment_name || '—'}</td><td>{runnerStatus[run.status] ?? run.status}</td>
          <td>{run.finished_at || '—'}</td></tr>)}</tbody>
      </table></div> : <Empty title={!projectId ? '请先选择项目' : runners.error ? '无法加载回流记录' :
        runners.data ? '暂无外部运行记录' : '正在加载回流记录…'} />}
    </section>
  </div>
}

export function ExecutionNodes({ projectId, connection }: { projectId: number; connection: string }) {
  const state = useRunnerOverview(projectId)
  return <section className="panel">
    <div className="panel-heading"><h3>执行节点</h3></div>
    <Notice text={state.error ?? ''} error />
    <div className="table-scroll"><table><thead><tr><th>名称</th><th>类型</th><th>版本</th><th>当前状态</th></tr></thead>
      <tbody><tr><td><strong>本地 Python 引擎</strong></td><td>本机</td><td>—</td>
        <td><span className={'badge ' + (connection === 'online' ? 'green' : 'slate')}>{connection === 'online' ? '在线' : connection === 'offline' ? '已断开' : '连接中'}</span></td></tr>
        {state.data?.runners.map(row => <tr key={row.id}><td>{row.name}</td><td>{row.kind}</td><td>{row.version || '—'}</td>
          <td><span className="badge slate">{row.enabled ? '已登记' : '已停用'}</span></td></tr>)}
      </tbody></table></div>
  </section>
}

type EngineStatus = { engine_url: string; storage: { database: string; bytes: number; journal_mode: string } }

export function SystemSettings({ connection }: { connection: string }) {
  const [status, setStatus] = useState<EngineStatus>()
  const [error, setError] = useState('')
  const [revision, setRevision] = useState(0)
  const [backup, setBackup] = useState<File>()
  const [restore, setRestore] = useState<{ projects: number; cases: number; runs: number; attachments: number; database?: string }>()
  const [checking, setChecking] = useState(false)
  async function applyBackup(action: 'preview' | 'restore') {
    if (!backup) return
    setChecking(true)
    setError('')
    try {
      if (action === 'restore' && !await host.confirm('将备份恢复为独立工作区，是否继续？')) return
      const response = await fetch('/api/system/restore', { method: 'POST', body: backup,
        headers: { 'Content-Type': 'application/zip', 'X-TestPilot-Request': '1', 'X-TestPilot-Backup-Action': action } })
      const data = await response.json()
      if (!response.ok) throw new Error(data.error || '备份操作失败。')
      setRestore(data)
    } catch (err) { setError(errorMessage(err)) }
    finally { setChecking(false) }
  }
  useEffect(() => {
    if (connection !== 'online') return
    const controller = new AbortController()
    api<EngineStatus>('/system/status', undefined, controller.signal).then(value => {
      if (!controller.signal.aborted) { setStatus(value); setError('') }
    }).catch(err => { if (!controller.signal.aborted) setError(errorMessage(err)) })
    return () => controller.abort()
  }, [connection, revision])
  return <section className="panel">
    <div className="panel-heading"><h3>引擎与存储</h3>
      <div className="actions"><button className="button secondary" disabled={connection !== 'online'}
        onClick={() => setRevision(previous => previous + 1)}>刷新状态</button>
        {connection === 'online' && <a className="button primary" href="/api/system/backup" download>下载数据库备份</a>}
      </div>
    </div>
    <Notice text={error} error />
    {status ? <dl className="step-facts system-facts"><div><dt>本地引擎</dt><dd>{status.engine_url}</dd></div>
      <div><dt>数据库文件</dt><dd>{status.storage.database}</dd></div><div><dt>主库大小</dt><dd>{status.storage.bytes.toLocaleString()} B</dd></div>
      <div><dt>SQLite 日志模式</dt><dd>{status.storage.journal_mode.toUpperCase()}</dd></div></dl>
      : <Empty title={connection === 'online' ? error ? '无法读取系统状态' : '正在读取系统状态…' : '等待引擎连接'} />}
    <div className="editor-content">
      <h3>备份恢复</h3>
      <p className="subtle">下载包包含 SQLite 快照和附件。本地密钥独立保管，恢复会创建独立工作区。</p>
      <label className="field">选择 ZIP 备份<input type="file" accept=".zip,application/zip" disabled={checking}
        onChange={event => { setBackup(event.target.files?.[0]); setRestore(undefined); setError('') }} /></label>
      <div className="actions"><button className="button secondary" disabled={!backup || checking || connection !== 'online'}
        onClick={() => void applyBackup('preview')}>校验备份</button>
        <button className="button primary" disabled={!backup || !restore || !!restore.database || checking || connection !== 'online'}
          onClick={() => void applyBackup('restore')}>恢复为独立工作区</button></div>
      {restore && <div role="status">项目 {restore.projects} 个 · 用例 {restore.cases} 条 · 执行 {restore.runs} 次 · 附件 {restore.attachments} 个
        {restore.database && <p className="mono">已恢复到 {restore.database}</p>}
      </div>}
    </div>
  </section>
}
