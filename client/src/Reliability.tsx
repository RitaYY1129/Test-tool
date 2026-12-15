import { useEffect, useState, type FormEvent } from 'react'
import { api, errorMessage, type Environment, type Run } from './api'
import { Empty, Notice } from './components'
import { Modal } from './Modal'
import { host } from './host'
import { executionResult } from './Workbench'
import { formatReportTime } from './reportTime'

export function Reliability({ page, projectId, environment, openRun }: {
  page: 'fault-injection' | 'reliability-runs'; projectId: number; environment?: Environment; openRun: (id: number) => void
}) {
  const path = '/projects/' + projectId + '/' + page
  const fault = page === 'fault-injection'
  const [data, setData] = useState<{ cases: { id: number; name: string }[]; runs: Run[] }>()
  const [target, setTarget] = useState(fault ? '' : '/health')
  const [scenario, setScenario] = useState('')
  const [effect, setEffect] = useState('unavailable')
  const [seconds, setSeconds] = useState(20)
  const [mode, setMode] = useState('stability')
  const [samples, setSamples] = useState(5)
  const [interval, setIntervalSeconds] = useState(5)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [adding, setAdding] = useState(false)
  const [revision, setRevision] = useState(0)
  const active = data?.runs.some(run => run.status === 'running') ?? false

  useEffect(() => {
    const controller = new AbortController()
    const load = () => {
      void api<NonNullable<typeof data>>(path, undefined, controller.signal).then(setData)
        .catch(err => { if (!controller.signal.aborted) setError(errorMessage(err)) })
    }
    load()
    const timer = active ? window.setInterval(load, 2000) : undefined
    return () => { controller.abort(); window.clearInterval(timer) }
  }, [path, revision, active])

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (!environment?.authorized || busy) return
    setBusy(true)
    setError('')
    try {
      if (!await host.confirm(fault ? '仅在本次浏览器执行中模拟指定请求的故障。是否继续？' : '将向选定测试环境发出定时 GET 健康探测。是否继续？')) return
      const { run_id } = await api<{ run_id: number }>(path, { path: target.trim(),
        ...(fault ? { scenario_id: Number(scenario), effect, seconds } : { mode, samples, interval }),
        environment: environment.name, confirmed: true })
      openRun(run_id)
    } catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  const title = fault ? '新建故障演练' : '新建健康探测'
  return <div className="request-content">
    {adding && <Modal title={title} busy={busy} close={() => { setAdding(false); setError('') }} wide>
    <form className="panel" onSubmit={event => void submit(event)}>
      <div className="panel-heading"><div>
        <p className="subtle">{fault ? '故障限于本次 UI 用例的浏览器，从首次命中指定 GET 请求开始计时。' : '定时读取健康接口，记录异常时间和可观测到的恢复耗时。'}</p></div>
      </div>
      <Notice text={error} error />
      <fieldset className="domain-fields" disabled={busy}>
        <div className="domain-inline">
          {fault && <label className="field">UI 用例<select required value={scenario} onChange={event => setScenario(event.target.value)}>
            <option value="">选择浏览器用例</option>
            {data?.cases.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
          </select></label>}
          <label className="field">{fault ? '故障请求路径' : '健康检查路径'}
            <input required value={target} maxLength={500} placeholder={fault ? '/api/orders' : '/health'}
              onChange={event => setTarget(event.target.value)} /></label>
          {fault ? <>
            <label className="field">模拟类型<select value={effect} onChange={event => setEffect(event.target.value)}>
              <option value="unavailable">HTTP 503</option><option value="offline">请求断网</option>
            </select></label>
            <label className="field">自动解除（秒）<input type="number" min="1" max="120" value={seconds}
              onChange={event => setSeconds(event.target.valueAsNumber)} required /></label>
          </> : <>
            <label className="field">探测模式<select value={mode} onChange={event => setMode(event.target.value)}>
              <option value="stability">持续监测</option><option value="recovery">恢复验证</option>
            </select></label>
            <label className="field">最大采样次数<input type="number" min="2" max="2500" value={samples}
              onChange={event => setSamples(event.target.valueAsNumber)} required /></label>
            <label className="field">间隔（秒）<input type="number" min="1" max="3600" value={interval}
              onChange={event => setIntervalSeconds(event.target.valueAsNumber)} required /></label>
          </>}
        </div>
        {!fault && mode === 'recovery' && <p className="subtle">检测到请求先失败再恢复到 HTTP 2xx 时完成。结果精度取决于采样间隔。</p>}
      </fieldset>
      <div className="modal-form-footer"><button type="button" className="button secondary" disabled={busy} onClick={() => { setAdding(false); setError('') }}>取消</button>
        <button className="button primary" disabled={busy || !environment?.authorized || !target.trim() || (fault && !scenario)}>
          {fault ? '运行故障演练' : '开始健康探测'}</button></div>
    </form></Modal>}
    <section className="panel">
      <div className="panel-heading"><h3>执行记录</h3>
        <div className="actions"><button type="button" className="button secondary" onClick={() => setRevision(value => value + 1)}>刷新</button>
          <button type="button" className="button primary" onClick={() => { setAdding(true); setError('') }}>{title}</button></div>
      </div>
      {!adding && <Notice text={error} error />}
      {data?.runs.length ? <div className="table-scroll"><table>
        <thead><tr><th>执行任务</th><th>环境</th><th>结论</th><th>开始时间</th>{!fault && <th>恢复耗时</th>}</tr></thead>
        <tbody>{data.runs.map(run => {
          const result = executionResult(run)
          return <tr key={run.id}><td><button className="button quiet" onClick={() => openRun(run.id)}>{run.label}</button></td>
            <td>{run.environment}</td><td><span className={'badge ' + result.color}>{result.label}</span></td><td>{formatReportTime(run.started_at)}</td>
            {!fault && <td>{run.summary.recovery_ms == null ? '—' : run.summary.recovery_ms + ' ms'}</td>}
          </tr>
        })}</tbody>
      </table></div> : <Empty title={data ? '暂无执行记录' : '正在读取执行记录…'} />}
    </section>
  </div>
}
