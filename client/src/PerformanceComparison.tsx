import { useEffect, useState } from 'react'
import { api, errorMessage, type Run, type StepResult } from './api'
import { Notice } from './components'
import { readTask, type TaskDetail } from './tasks'
import { formatReportTime } from './reportTime'

const indicators = [
  { label: 'P95', unit: ' ms', measure: (step: StepResult) => step.p95_ms },
  { label: 'P99', unit: ' ms', measure: (step: StepResult) => step.performance?.p99_ms },
  { label: '错误率', unit: '%', measure: (step: StepResult) => step.performance?.error_percent },
  { label: '每秒请求', unit: '', measure: (step: StepResult) => step.performance?.requests_per_second },
]

const format = (value: number | null | undefined, unit: string) => value == null ? '—' : value.toFixed(2) + unit

export function PerformanceComparison({ projectId, current, runs }: { projectId: number; current: TaskDetail; runs: Run[] }) {
  const path = '/projects/' + projectId + '/performance-baseline/' + current.run.id
  const [saved, setSaved] = useState<number | null>()
  const [selected, setSelected] = useState<number>()
  const [baseline, setBaseline] = useState<TaskDetail>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const candidates = runs.filter(run => run.status === 'completed' && !run.summary.stopped && run.id !== current.run.id
    && run.summary.domain === 'performance' && run.summary.scenario_id === current.task.scenario_id
    && run.environment === current.run.environment)
  const compareId = selected ?? (saved !== current.run.id && saved ? saved : candidates[0]?.id)
  useEffect(() => {
    const controller = new AbortController()
    api<{ run_id: number | null }>(path, undefined, controller.signal).then(value => setSaved(value.run_id))
      .catch(err => { if (!controller.signal.aborted) setError(errorMessage(err)) })
    return () => controller.abort()
  }, [path])

  useEffect(() => {
    if (!compareId) return
    const controller = new AbortController()
    readTask(projectId, compareId, controller.signal).then(setBaseline)
      .catch(err => { if (!controller.signal.aborted) setError(errorMessage(err)) })
    return () => controller.abort()
  }, [projectId, compareId])

  async function setAsBaseline() {
    setBusy(true); setError('')
    try {
      const value = await api<{ run_id: number }>(path, {})
      setSaved(value.run_id)
    } catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  const currentSteps = current.results[0]?.steps?.filter(step => step.kind === 'performance' && step.p95_ms != null) ?? []
  const baselineSteps = baseline?.run.id === compareId
    ? baseline?.results[0]?.steps?.filter(step => step.kind === 'performance') ?? [] : []
  const pairs = currentSteps.flatMap(step => {
    const matching = baselineSteps.filter(item => item.name === step.name && item.engine === step.engine)
    return matching.length === 1 && currentSteps.filter(item => item.name === step.name).length === 1
      ? [{ current: step, previous: matching[0] }] : []
  })
  return <section className="panel">
    <div className="panel-heading"><div><h3>性能基线对比</h3>
      <span className="subtle">{saved === current.run.id ? '当前执行已设为基线' : saved ? '已设置基线 #' + saved : '同一用例、同一环境'}</span></div>
      <div className="actions">
        <select aria-label="对比执行记录" value={compareId ?? ''} disabled={!candidates.length}
          onChange={event => setSelected(Number(event.target.value))}>
          {!candidates.length && <option value="">暂无可对比记录</option>}
          {candidates.map(run => <option key={run.id} value={run.id}>#{run.id} {formatReportTime(run.started_at)}</option>)}
        </select>
        <button type="button" className="button secondary" onClick={() => void setAsBaseline()}
          disabled={busy || saved === current.run.id || !current.run.summary.passed || !currentSteps.length}>设为基线</button>
      </div>
    </div>
    <Notice text={error} error />
    {pairs.length ? <div className="table-scroll"><table>
      <thead><tr><th>步骤</th><th>指标</th><th>对比记录</th><th>本次</th><th>变化</th></tr></thead>
      <tbody>{pairs.flatMap(pair => indicators.map(indicator => {
        const before = indicator.measure(pair.previous)
        const after = indicator.measure(pair.current)
        const change = before == null || after == null ? null : after - before
        return <tr key={pair.current.name + indicator.label}><td>{pair.current.name}</td><td>{indicator.label}</td>
          <td>{format(before, indicator.unit)}</td><td>{format(after, indicator.unit)}</td>
          <td>{change != null && change > 0 ? '+' : ''}{format(change, indicator.unit)}</td></tr>
      }))}</tbody>
    </table></div> : compareId && !error && <p className="reconciliation-note">
      {baseline?.run.id === compareId ? '对比记录没有同名、同引擎的可用采样步骤。' : '正在读取对比记录…'}
    </p>}
  </section>
}
