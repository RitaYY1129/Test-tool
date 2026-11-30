import { useEffect, useState, type FormEvent } from 'react'
import { api, errorMessage, pretty } from './api'
import { Empty, Notice } from './components'

const labels = { left_only: '仅左侧', right_only: '仅右侧', changed: '字段差异', matched: '一致' }
type HistoryRow = { id: number; label: string; created_at: string; counts: Record<keyof typeof labels, number> }
type Snapshot = Pick<HistoryRow, 'id' | 'counts'> & { left_rows: number; right_rows: number; truncated: boolean;
  differences: { key: Record<string, unknown>; status: keyof typeof labels;
    changes: { field: string; left: unknown; right: unknown; delta: string | null }[] }[] }
type Report = Snapshot & HistoryRow & { previous: Snapshot | null }
type Database = { id: number; name: string }

export function Reconciliation({ projectId }: { projectId: number }) {
  const path = '/projects/' + projectId + '/data-reconcile'
  const [databases, setDatabases] = useState<Database[]>()
  const [inputs, setInputs] = useState({ label: '', left: '', right: '', left_query: '', right_query: '', keys: '', amount_fields: '', tolerance: '0.00' })
  const [history, setHistory] = useState<HistoryRow[]>()
  const [report, setReport] = useState<Report>()
  const [filter, setFilter] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [gate, setGate] = useState<{ id: number | null; count: number | null; label: string } | null>()
  useEffect(() => {
    const controller = new AbortController()
    api<{ databases: Database[]; history: HistoryRow[] }>(path, undefined, controller.signal)
      .then(data => { if (!controller.signal.aborted) { setDatabases(data.databases); setHistory(data.history) } })
      .catch(err => { if (!controller.signal.aborted) setError(errorMessage(err)) })
    api<{ evidence: typeof gate }>(path + '/gate', undefined, controller.signal)
      .then(data => { if (!controller.signal.aborted) setGate(data.evidence) })
      .catch(err => { if (!controller.signal.aborted) setError(errorMessage(err)) })
    return () => controller.abort()
  }, [path])

  function edit(key: keyof typeof inputs, value: string) {
    setInputs(current => ({ ...current, [key]: value }))
    setReport(undefined)
  }
  async function submit(event: FormEvent) {
    event.preventDefault()
    setBusy(true); setError(''); setReport(undefined)
    const columns = (value: string) => value.split(/[,，]/).map(item => item.trim()).filter(Boolean)
    try {
      const row = await api<Report>(path, { ...inputs, left: Number(inputs.left), right: Number(inputs.right),
        keys: columns(inputs.keys), amount_fields: columns(inputs.amount_fields) })
      const { id, label, created_at, counts } = row
      setHistory(previous => [{ id, label, created_at, counts }, ...(previous ?? []).slice(0, 49)])
      setReport(row)
      setFilter('')
      setGate((await api<{ evidence: typeof gate }>(path + '/gate')).evidence)
    } catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  async function view(id: number) {
    setBusy(true); setError('')
    try { setReport(await api<Report>(path + '/' + id)); setFilter('') }
    catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  async function useForGate(id?: number) {
    setBusy(true); setError('')
    try { setGate((await api<{ evidence: typeof gate }>(path + '/gate', id ? { run_id: id } : { clear: true })).evidence) }
    catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  const delta = report?.previous && !report.truncated && !report.previous.truncated
    ? differenceSince(report, report.previous) : null
  const visibleDifferences = report?.differences.filter(row => !filter || row.status === filter)

  return <div className="workbench-columns">
    <div className="request-content">
    <form className="panel" onSubmit={event => void submit(event)}>
      <div className="panel-heading"><div><h3>对账配置</h3><span className="subtle">两侧用同名列与非空唯一关联键。每侧最多 5000 行。</span></div>
        <button className="button primary" disabled={busy || !inputs.left || !inputs.right}>执行只读对账</button></div>
      <Notice text={error} error />
      {databases?.length ? <fieldset className="domain-fields" disabled={busy}>
        <label className="field">对账任务名称<input value={inputs.label} maxLength={120} placeholder="留空时使用数据源名称"
          onChange={event => edit('label', event.target.value)} /></label>
        <div className="editor-pair">{(['left', 'right'] as const).map(side => <div className="domain-step" key={side}>
          <label className="field">{side === 'left' ? '左侧数据源' : '右侧数据源'}
            <select aria-label={side === 'left' ? '左侧数据源' : '右侧数据源'} required value={inputs[side]} onChange={event => edit(side, event.target.value)}>
              <option value="">选择 SQLite 测试库</option>{databases.map(item => <option value={item.id} key={item.id}>{item.name}</option>)}
            </select></label>
          <label className="field">{side === 'left' ? '左侧查询' : '右侧查询'}<textarea required
            value={inputs[side === 'left' ? 'left_query' : 'right_query']}
            onChange={event => edit(side === 'left' ? 'left_query' : 'right_query', event.target.value)} /></label>
        </div>)}</div>
        <div className="domain-inline">
          <label className="field">关联键（逗号分隔）<input required value={inputs.keys} onChange={event => edit('keys', event.target.value)} /></label>
          <label className="field">容差字段（可选）<input value={inputs.amount_fields} onChange={event => edit('amount_fields', event.target.value)} /></label>
          <label className="field">金额容差<input value={inputs.tolerance} onChange={event => edit('tolerance', event.target.value)} /></label>
        </div>
      </fieldset> : <Empty title={databases ? '请先登记测试库' : error ? '无法读取数据源' : '正在读取测试库…'}>
        {databases && <a className="table-link" href={'#erp?project=' + projectId}>登记只读 SQLite 测试库</a>}
      </Empty>}
    </form>
    {report && <section className="panel">
      <div className="panel-heading"><div><h3>{report.label}</h3><p className="subtle">对账记录 #{report.id} · 左侧 {report.left_rows} 行 / 右侧 {report.right_rows} 行</p></div>
        <div className="actions">
          <select aria-label="差异类型" value={filter} onChange={event => setFilter(event.target.value)}>
            <option value="">全部差异</option><option value="left_only">仅左侧</option>
            <option value="right_only">仅右侧</option><option value="changed">字段差异</option>
          </select>
          <button className="button secondary" type="button" onClick={() => exportReport(report)}>导出 JSON</button>
          <button className="button secondary" type="button" disabled={busy} onClick={() => void useForGate(report.id)}>关联质量门禁</button>
        </div>
      </div>
      <div className="run-summary">{Object.entries(labels).map(([key, label]) => <span key={key}>{label}
        <strong>{report.counts[key as keyof typeof labels]}</strong></span>)}</div>
      {delta && <p className="reconciliation-note">相对记录 #{report.previous?.id}：新增或变化 {delta.added} 条，消除或替换 {delta.resolved} 条</p>}
      {gate && <p className="reconciliation-note" role="status">门禁已关联 {gate.label} 的同配置最新结果（#{gate.id}，{gate.count} 条差异）</p>}
      {report.truncated && <p className="reconciliation-note">明细保存前 200 条，统计覆盖全部差异。</p>}
      {visibleDifferences?.length ? <div className="table-scroll"><table><thead><tr><th>关联键</th><th>差异类型</th><th>字段差异</th></tr></thead>
        <tbody>{visibleDifferences.map((item, index) => <tr key={index}><td className="mono">{compact(item.key)}</td><td>{labels[item.status]}</td>
          <td>{item.changes.map(change => <div key={change.field}>{change.field}：{compact(change.left)} → {compact(change.right)}
            {change.delta != null && <span className="subtle">　差额 {change.delta}</span>}</div>)}</td></tr>)}</tbody>
      </table></div> : <Empty title={filter ? '当前类型没有差异' : '两侧数据一致'} />}
    </section>}
    </div>
    <section className="panel">
      <div className="panel-heading"><h3>对账历史</h3></div>
      {gate && <div className="reconciliation-note">
        <p>已关联质量门禁 · {gate.label} · {gate.count ?? '—'} 条差异</p>
        <button type="button" className="button quiet" disabled={busy} onClick={() => void useForGate()}>取消关联</button>
      </div>}
      {history?.length ? <div className="reconciliation-history">{history.map(row => <button key={row.id} type="button" disabled={busy}
        className={'endpoint-row' + (row.id === report?.id ? ' selected' : '')} onClick={() => void view(row.id)}>
        <span className="endpoint-text"><strong>{row.label}</strong><small>#{row.id} · {row.created_at}</small></span>
        <span className="badge slate">{row.counts.left_only + row.counts.right_only + row.counts.changed} 条差异</span>
      </button>)}</div> : <Empty title={history ? '暂无对账记录' : '正在读取历史…'} />}
    </section>
  </div>
}

function differenceSince(current: Snapshot, previous: Snapshot) {
  const now = new Set(current.differences.map(item => JSON.stringify(item)))
  const before = new Set(previous.differences.map(item => JSON.stringify(item)))
  return { added: [...now].filter(item => !before.has(item)).length, resolved: [...before].filter(item => !now.has(item)).length }
}

function exportReport(report: Report) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(report, null, 2)], { type: 'application/json' }))
  const link = document.createElement('a')
  link.href = url
  link.download = '对账差异-' + report.id + '.json'
  link.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function compact(value: unknown) {
  return typeof value === 'string' ? value : value && typeof value === 'object' ? JSON.stringify(value) : pretty(value)
}
