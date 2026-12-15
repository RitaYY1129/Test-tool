import { useEffect, useState, type FormEvent } from 'react'
import { api, errorMessage } from './api'
import { Notice } from './components'
import { Modal } from './Modal'
import { host } from './host'

type Finding = { id: string; title: string; target: string; severity: string; version: string; owner: string; state: string; reason: string }
type Result = { sample: number; passed: boolean; issues: { path: string; rule: string }[] }
type Rule = { id: string; name: string }
const states: Record<string, string> = { open: '待修复', fixing: '修复中', ready: '待复核', accepted: '接受风险' }
const severities: Record<string, string> = { high: '高', medium: '中', low: '低', info: '信息' }

export function ValidationWorkspace({ projectId, view }: { projectId: number; view: 'contract' | 'security' | 'extensions' }) {
  const root = '/projects/' + projectId
  const [rules, setRules] = useState<Rule[]>([])
  const [findings, setFindings] = useState<Finding[]>([])
  const [schema, setSchema] = useState('')
  const [samples, setSamples] = useState('')
  const [preset, setPreset] = useState('')
  const [ruleId, setRuleId] = useState('')
  const [ruleName, setRuleName] = useState('')
  const [results, setResults] = useState<{ results: Result[]; passed: number; total: number }>()
  const [version, setVersion] = useState('')
  const [file, setFile] = useState<File>()
  const [filter, setFilter] = useState('')
  const [finding, setFinding] = useState<Finding>()
  const [importing, setImporting] = useState(false)
  const [addingRule, setAddingRule] = useState(false)
  const [token, setToken] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')

  useEffect(() => {
    const controller = new AbortController()
    const loading = view === 'security'
      ? api<{ findings: Finding[] }>(root + '/security-evidence', undefined, controller.signal).then(data => setFindings(data.findings))
      : api<{ presets: Rule[] }>(root + '/contract-check', undefined, controller.signal).then(data => setRules(data.presets))
    void loading.catch(err => { if (!controller.signal.aborted) setError(errorMessage(err)) })
    return () => controller.abort()
  }, [root, view])

  async function perform(event: FormEvent, action: () => Promise<void>) {
    event.preventDefault()
    setBusy(true); setError(''); setMessage('')
    try { await action() }
    catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  if (view === 'security') return <div className="request-content">
    {importing && <Modal title="导入安全报告" busy={busy} close={() => { setImporting(false); setError('') }}>
    <form className="panel asset-editor" onSubmit={event => void perform(event, async () => {
      if (!file) return
      if (file.size > 3_000_000) throw new Error('报告最大为 3 MB。')
      const response = await api<{ findings: Finding[]; imported: number }>(root + '/security-evidence',
        { version, report: JSON.parse(await file.text()) })
      setFindings(response.findings); setFinding(undefined); setImporting(false); setFile(undefined); setMessage('已导入 ' + response.imported + ' 条发现。')
    })}>
      <Notice text={error} error />
      <div className="editor-content domain-inline">
        <label className="field">被测版本<input required maxLength={120} value={version} onChange={event => setVersion(event.target.value)} /></label>
        <label className="field">已有报告<input type="file" accept=".json,application/json" required onChange={event => setFile(event.target.files?.[0])} /></label>
      </div>
      <div className="modal-form-footer">
        <button type="button" className="button secondary" disabled={busy} onClick={() => { setImporting(false); setError('') }}>取消</button>
        <button className="button primary" disabled={busy || !file || !version.trim()}>导入 ZAP JSON</button>
      </div>
    </form></Modal>}
    {!importing && !finding && <Notice text={error} error />}<Notice text={message} />
    <section className="panel">
      <div className="panel-heading"><h3>安全发现</h3><div className="actions">
        <select aria-label="发现等级" value={filter} onChange={event => setFilter(event.target.value)}>
          <option value="">全部风险等级</option>{Object.entries(severities).map(([key, label]) => <option value={key} key={key}>{label}</option>)}</select>
        <button className="button primary" onClick={() => { setFile(undefined); setError(''); setImporting(true) }}>导入安全报告</button></div></div>
      <div className="table-scroll"><table><thead><tr><th>发现</th><th>等级</th><th>站点 / 版本</th><th>负责人</th><th>状态</th></tr></thead><tbody>
        {findings.filter(row => !filter || row.severity === filter).map(row => <tr key={row.id}>
          <td><button type="button" className="button quiet" onClick={() => setFinding(row)}>{row.title}</button></td>
          <td>{severities[row.severity]}</td><td>{row.target} / {row.version}</td><td>{row.owner || '—'}</td><td>{states[row.state]}</td>
        </tr>)}
        {!findings.some(row => !filter || row.severity === filter) && <tr><td colSpan={5} className="asset-empty">暂无匹配发现</td></tr>}
      </tbody></table></div>
    </section>
    {finding && <Modal title="编辑发现" busy={busy} close={() => { setFinding(undefined); setError('') }}><form className="panel asset-editor" onSubmit={event => void perform(event, async () => {
      const data = await api<{ findings: Finding[] }>(root + '/security-evidence', { action: 'triage',
        id: finding.id, owner: finding.owner, reason: finding.reason, state: finding.state })
      setFindings(data.findings); setFinding(undefined); setMessage('已保存处理状态。')
    })}>
      <Notice text={error} error /><div className="editor-content domain-inline">
        <label className="field">负责人<input value={finding.owner} onChange={event => setFinding({ ...finding, owner: event.target.value })} /></label>
        <label className="field">处理状态<select value={finding.state} onChange={event => setFinding({ ...finding, state: event.target.value })}>
          {Object.entries(states).map(([key, label]) => <option value={key} key={key}>{label}</option>)}</select></label>
        <label className="field">理由<input required={finding.state === 'accepted'} value={finding.reason} onChange={event => setFinding({ ...finding, reason: event.target.value })} /></label>
      </div>
      <div className="modal-form-footer">
        <button type="button" className="button secondary" disabled={busy} onClick={() => setFinding(undefined)}>取消</button>
        <button className="button primary" disabled={busy}>保存处理状态</button>
      </div>
    </form></Modal>}
  </div>

  const ruleActions = <>
    {view === 'contract' && <button type="button" className="button secondary" disabled={busy || !samples.trim() || (!preset && !schema.trim())}
      onClick={event => void perform(event, async () => {
        const { samples: cases } = await api<{ samples: unknown[] }>(root + '/contract-check',
          { action: 'boundaries', ...(preset ? { preset } : { schema: JSON.parse(schema) }), samples: JSON.parse(samples) })
        setSamples(JSON.stringify(cases, null, 2)); setResults(undefined)
        setMessage('已用首条样本生成 ' + cases.length + ' 条离线边界样本。')
      })}>生成边界样本</button>}
    <button className="button primary" disabled={busy}>{view === 'extensions' ? '登记规则' : '校验样本'}</button>
  </>
  const ruleEditor = <form className="panel asset-editor" onSubmit={event => void perform(event, async () => {
      if (view === 'extensions') {
        await api(root + '/contract-check', { action: 'register', id: ruleId, name: ruleName, schema: JSON.parse(schema) })
        setRules((await api<{ presets: Rule[] }>(root + '/contract-check')).presets)
        setMessage('已登记校验规则。')
        setAddingRule(false)
      } else {
        setResults(await api<typeof results>(root + '/contract-check',
          { ...(preset ? { preset } : { schema: JSON.parse(schema) }), samples: JSON.parse(samples) }))
      }
    })}>
      {!addingRule && <div className="panel-heading"><h3>{view === 'extensions' ? '项目校验规则' : '离线契约校验'}</h3>
        <div className="actions">{ruleActions}</div></div>}
      <Notice text={error} error /><Notice text={message} />
      <div className="editor-content">
        {view === 'extensions' ? <div className="domain-inline">
          <label className="field">规则编号<input required pattern="[a-z][a-z0-9-]{1,47}" value={ruleId} onChange={event => setRuleId(event.target.value)} /></label>
          <label className="field">规则名称<input required maxLength={120} value={ruleName} onChange={event => setRuleName(event.target.value)} /></label>
        </div> : <label className="field">使用规则<select value={preset} onChange={event => { setPreset(event.target.value); setResults(undefined) }}>
          <option value="">临时 JSON Schema</option>{rules.map(rule => <option value={rule.id} key={rule.id}>{rule.name}</option>)}</select></label>}
        <div className={view === 'contract' && !preset ? 'editor-pair' : 'request-content'}>
          {(view === 'extensions' || !preset) && <label className="field">JSON Schema 2020-12<textarea required spellCheck={false} value={schema}
            onChange={event => { setSchema(event.target.value); setResults(undefined) }} /></label>}
          {view === 'contract' && <label className="field">样本 JSON 数组<textarea required spellCheck={false} value={samples}
            onChange={event => { setSamples(event.target.value); setResults(undefined) }} /></label>}
        </div>
      </div>
      {addingRule && <div className="modal-form-footer">{ruleActions}</div>}
    </form>
  return <div className="request-content">
    {view === 'contract' ? ruleEditor : <section className="panel">
      <div className="panel-heading"><h3>项目校验规则</h3><button className="button primary" onClick={() => { setError(''); setAddingRule(true) }}>登记规则</button></div>
      {!addingRule && <Notice text={message} />}
      {addingRule && <Modal title="登记校验规则" busy={busy} close={() => { setAddingRule(false); setError('') }} wide>{ruleEditor}</Modal>}
    </section>}
    {results && <section className="panel">
      <div className="panel-heading"><h3>校验结果</h3><span>{results.passed} / {results.total} 通过</span></div>
      <div className="table-scroll"><table><thead><tr><th>样本</th><th>结论</th><th>位置及规则</th></tr></thead><tbody>
        {results.results.map(row => <tr key={row.sample}><td>#{row.sample}</td><td>{row.passed ? '通过' : '违反契约'}</td>
          <td>{row.issues.map((issue, index) => <div key={index} className="mono">{issue.path} · {issue.rule}</div>)}</td></tr>)}
      </tbody></table></div>
    </section>}
    {view === 'extensions' && <section className="panel">
      <div className="panel-heading"><h3>项目只读 API</h3>
        <button type="button" className="button secondary" disabled={busy} onClick={async event => {
          await perform(event, async () => {
            if (!await host.confirm('生成令牌会替换该项目原有的 API 令牌。是否继续？')) return
            setToken((await api<{ token: string }>(root + '/public-api-token', { rotate: true })).token)
          })
        }}>生成项目令牌</button></div>
      <div className="editor-content">
        <code>GET /api/public/v1/projects/{projectId}/quality</code>
        {token && <label className="field">Bearer 令牌（仅显示一次）<input readOnly value={token} /></label>}
        <p className="subtle">已登记 {rules.length} 套声明式规则。契约校验可直接选用。</p>
      </div>
    </section>}
  </div>
}
