/// <reference types="vite/client" />
import { Modal } from './Modal'
import { useEffect, useState } from 'react'
import github from '../../examples/ci/github-actions.yml?raw'
import gitlab from '../../examples/ci/gitlab-ci.yml?raw'
import jenkins from '../../examples/ci/Jenkinsfile?raw'
import { api, errorMessage } from './api'
import { Empty, Icon, Notice } from './components'
import { resultStatus, statusLabels, statusTones } from './status'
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
const gateTone: Record<string, string> = { passed: 'green', blocked: 'red', pending: 'amber' }
const gateLabel: Record<string, string> = { passed: '通过', blocked: '拦截', pending: '待判定' }

function CodeBlock({ file, source }: { file: string; source: string }) {
  const [copied, setCopied] = useState(false)
  const lines = source.replace(/\n+$/, '').split('\n')
  return <div className="code-block">
    <div className="code-block-bar">
      <span className="code-block-file mono">{file}</span>
      <span className="subtle">{lines.length} 行</span>
      <button type="button" className="button quiet" onClick={() => {
        void navigator.clipboard.writeText(source).then(() => {
          setCopied(true)
          window.setTimeout(() => setCopied(false), 1600)
        })
      }}><Icon name="copy" size={15} />{copied ? '已复制' : '复制'}</button>
    </div>
    <div className="code-block-body" role="region" aria-label={file + ' 代码内容'} tabIndex={0}>
      <pre className="code-block-gutter" aria-hidden="true">{lines.map((_, index) => <span key={index}>{index + 1}</span>)}</pre>
      <pre className="code-block-source">{source}</pre>
    </div>
  </div>
}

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
  return <div className="request-content">
    <section className="ci-steps" aria-label="CI 接入步骤">
      {[
        { title: '复制流水线模板', detail: '按平台选择模板，放到仓库对应路径' },
        { title: '生成回流令牌', detail: '把 TESTPILOT_CI_TOKEN 写入流水线变量' },
        { title: '查看回流结果', detail: '执行完成后门禁结论自动回传平台' },
      ].map((step, position) => <article className="ci-step" key={step.title}>
        <span className="ci-step-index">{position + 1}</span>
        <div><strong>{step.title}</strong><p>{step.detail}</p></div>
      </article>)}
    </section>
    <section className="panel">
      <div className="panel-heading"><div><h3>流水线模板</h3>
        <span className="subtle">放到 {template.file}，并配置数据库、项目、环境和套件变量</span></div>
        <div className="ci-platform-tabs" role="group" aria-label="流水线平台">
          {templates.map((item, position) => <button key={item.platform} type="button" aria-pressed={index === position}
            onClick={() => { setIndex(position); setNotice({ text: '', error: false }) }}>{item.platform}</button>)}
        </div>
      </div>
      <Notice text={notice.text} error={notice.error} />
      <div className="ci-panel-body">
        <CodeBlock file={template.file} source={template.source} />
        <p className="ci-hint"><Icon name="request" size={15} />流水线调用仓库中的 <code className="mono">examples/ci/run-regression.sh</code>，执行结果通过回流接口写回平台。</p>
      </div>
    </section>
    <section className="panel">
      <div className="panel-heading"><div><h3>CI 自动回流</h3>
        <span className="subtle">执行器设置 TESTPILOT_CI_ORIGIN 和 TESTPILOT_CI_TOKEN，远程回流通过 HTTPS 代理转发</span></div>
        <div className="actions">
          <span className={'badge ' + (feedback?.configured ? 'green' : 'slate')}>{feedback?.configured ? '已配置令牌' : '未配置令牌'}</span>
          <button className="button secondary" disabled={!projectId} onClick={() => setRevision(value => value + 1)}>刷新</button>
          <button className="button primary" disabled={!feedback || rotating} onClick={() => void rotate()}>
            {feedback?.configured ? '重新生成令牌' : '生成回流令牌'}</button>
        </div></div>
      <Notice text={feedbackError} error />
      {token && <div className="ci-token">
        <label className="field">新令牌（仅本次显示）<input readOnly value={token} /></label>
        <button type="button" className="button secondary" onClick={() => void navigator.clipboard.writeText(token)}>
          <Icon name="copy" size={15} />复制令牌</button>
      </div>}
      {feedback?.runs.length ? <div className="table-scroll"><table>
        <thead><tr><th>执行标识</th><th>环境</th><th>通过 / 失败</th><th>门禁</th><th>接收时间</th></tr></thead>
        <tbody>{feedback.runs.map(run => <tr key={run.key}><td className="mono">{run.key}</td><td>{run.environment || '—'}</td>
          <td>{run.passed} / <span className={run.failed + run.error ? 'rate-bad' : undefined}>{run.failed + run.error}</span></td>
          <td><span className={'badge ' + (gateTone[run.gate] ?? 'slate')}>{gateLabel[run.gate] ?? run.gate}</span></td>
          <td>{run.received_at}</td></tr>)}</tbody>
      </table></div> : <p className="ci-empty">还没有回流记录。流水线首次执行后，这里会显示执行标识、通过与失败数量和门禁结论。</p>}
    </section>
    <section className="panel">
      <div className="panel-heading"><div><h3>项目失败通知</h3>
        <span className="subtle">{channel ? '执行失败或回流拦截时推送到已配置的 Webhook' : '未启用，执行失败时不会主动推送'}</span></div>
        <div className="actions">
          {channel && <button type="button" className="button secondary" disabled={channelBusy} onClick={() => setChannelDialog('clear')}>停用</button>}
          <button className="button primary" disabled={!projectId || channelBusy} onClick={() => setChannelDialog('edit')}>
            {channel ? '更新渠道' : '配置渠道'}</button>
        </div></div>
      <div className="ci-channel-state">
        <span className={'badge ' + (channel ? 'green' : 'slate')}>{channel ? '已启用' : '未启用'}</span>
        <p className="subtle">{channel ? '地址已加密保存，项目执行失败或 CI 回流拦截时使用同一渠道。'
          : '支持钉钉、企业微信等 HTTPS Webhook，配置后无需再逐条查看报告。'}</p>
      </div>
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
          <td>{run.runner_name}</td><td>{run.environment_name || '—'}</td>
          <td><span className={'badge ' + statusTones[resultStatus(run.status)]}>{statusLabels[resultStatus(run.status)]}</span></td>
          <td>{run.finished_at || '—'}</td></tr>)}</tbody>
      </table></div> : <p className="ci-empty">{!projectId ? '请先选择项目' : runners.error ? '无法加载回流记录'
        : runners.data ? '暂无外部运行记录，使用 CLI 或外部 Runner 执行后会出现在这里。' : '正在加载回流记录…'}</p>}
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
  const megabytes = status ? status.storage.bytes / 1024 / 1024 : 0
  return <div className="request-content">
    <section className="panel">
      <div className="panel-heading"><div><h3>引擎与存储</h3>
        <span className="subtle">本地 Python 引擎与 SQLite 主库的实时状态</span></div>
        <div className="actions"><button className="button secondary" disabled={connection !== 'online'}
          onClick={() => setRevision(previous => previous + 1)}>刷新状态</button>
          {connection === 'online' && <a className="button primary" href="/api/system/backup" download>
            <Icon name="upload" size={15} />下载数据库备份</a>}
        </div>
      </div>
      <Notice text={error} error />
      {status ? <div className="system-metrics">
        <div className="system-metric">
          <span className="system-metric-label">本地引擎</span>
          <strong className="mono system-metric-value">{status.engine_url}</strong>
          <span className={'badge ' + (connection === 'online' ? 'green' : 'slate')}>{connection === 'online' ? '在线' : '离线'}</span>
        </div>
        <div className="system-metric">
          <span className="system-metric-label">数据库文件</span>
          <strong className="mono system-metric-value" title={status.storage.database}>
            {status.storage.database.split(/[\\/]/).pop()}</strong>
          <button type="button" className="button quiet" onClick={() => void navigator.clipboard.writeText(status.storage.database)}>
            <Icon name="copy" size={14} />复制路径</button>
        </div>
        <div className="system-metric">
          <span className="system-metric-label">主库大小</span>
          <strong className="system-metric-value">{megabytes.toLocaleString('zh-CN', { maximumFractionDigits: 2 })} MB</strong>
          <span className="subtle">{status.storage.bytes.toLocaleString()} B</span>
        </div>
        <div className="system-metric">
          <span className="system-metric-label">SQLite 日志模式</span>
          <strong className="system-metric-value">{status.storage.journal_mode.toUpperCase()}</strong>
          <span className="subtle">{status.storage.journal_mode.toUpperCase() === 'WAL' ? '读写并发更稳定' : '单写入模式'}</span>
        </div>
      </div> : <Empty title={connection === 'online' ? error ? '无法读取系统状态' : '正在读取系统状态…' : '等待引擎连接'} />}
    </section>
    <section className="panel">
      <div className="panel-heading"><div><h3>备份与恢复</h3>
        <span className="subtle">备份包含 SQLite 快照与附件；本地密钥独立保管，恢复会创建独立工作区</span></div></div>
      <div className="settings-body">
        <label className={'file-drop' + (backup ? ' has-file' : '')}>
          <input type="file" accept=".zip,application/zip" disabled={checking}
            onChange={event => { setBackup(event.target.files?.[0]); setRestore(undefined); setError('') }} />
          <span className="file-drop-icon"><Icon name="upload" size={20} /></span>
          {backup ? <span className="file-drop-text">
            <strong>{backup.name}</strong>
            <small>{(backup.size / 1024 / 1024).toLocaleString('zh-CN', { maximumFractionDigits: 2 })} MB · 点击可重新选择</small>
          </span> : <span className="file-drop-text">
            <strong>选择 ZIP 备份文件</strong>
            <small>仅支持平台导出的 .zip 备份包，最大 64 MB</small>
          </span>}
        </label>
        <div className="actions settings-actions">
          <button className="button secondary" disabled={!backup || checking || connection !== 'online'}
            onClick={() => void applyBackup('preview')}>{checking ? '校验中…' : '校验备份'}</button>
          <button className="button primary" disabled={!backup || !restore || !!restore.database || checking || connection !== 'online'}
            onClick={() => void applyBackup('restore')}>恢复为独立工作区</button>
          <span className="subtle">恢复前建议先下载当前数据库备份。</span>
        </div>
        {restore && <div className="settings-result" role="status">
          <div className="settings-result-facts">
            <span>项目 <strong>{restore.projects}</strong></span>
            <span>用例 <strong>{restore.cases}</strong></span>
            <span>执行 <strong>{restore.runs}</strong></span>
            <span>附件 <strong>{restore.attachments}</strong></span>
          </div>
          {restore.database && <p className="mono subtle">已恢复到 {restore.database}</p>}
        </div>}
      </div>
    </section>
  </div>
}
