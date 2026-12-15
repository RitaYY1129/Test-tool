import { useEffect, useState, type FormEvent, type ReactNode } from 'react'
import { api, errorMessage, type Environment } from './api'
import { Empty, Notice } from './components'
import { Modal } from './Modal'
import { host } from './host'
import { resultStatus, statusLabels } from './status'

type Schedule = { id: number; suite: string; environment: string; interval_minutes: number; enabled: number;
  next_run_at: string; last_run_id?: number; last_status?: string; last_error?: string }
const stateLabel = (value?: string) => value ? statusLabels[resultStatus(value)] : '查看记录'

function date(value: string) {
  return new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'short' }).format(new Date(value.replace(' ', 'T') + 'Z'))
}

export function SuiteSchedules({ projectId, environments, toolbar }: { projectId: number; environments: Environment[]; toolbar?: ReactNode }) {
  const root = '/projects/' + projectId
  const [rows, setRows] = useState<Schedule[]>()
  const [suites, setSuites] = useState<{ id: number; name: string }[]>([])
  const [suite, setSuite] = useState('')
  const [environment, setEnvironment] = useState('')
  const [interval, setIntervalMinutes] = useState(60)
  const [busy, setBusy] = useState(false)
  const [adding, setAdding] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const path = root + '/suite-schedules'

  useEffect(() => {
    const controller = new AbortController()
    Promise.all([api<{ schedules: Schedule[] }>(path, undefined, controller.signal),
      api<{ suites: { id: number; name: string }[] }>(root + '/suites', undefined, controller.signal)])
      .then(([data, catalog]) => { if (!controller.signal.aborted) { setRows(data.schedules); setSuites(catalog.suites) } })
      .catch(err => { if (!controller.signal.aborted) setError(errorMessage(err)) })
    return () => controller.abort()
  }, [root, path])

  async function mutate(payload: unknown, message: string) {
    setBusy(true); setNotice(''); setError('')
    try { setRows((await api<{ schedules: Schedule[] }>(path, payload)).schedules); setNotice(message); setAdding(false) }
    catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  function create(event: FormEvent) {
    event.preventDefault()
    void mutate({ action: 'create', suite_id: Number(suite), environment, interval }, '定时任务已保存，当前为暂停状态。')
  }

  async function toggle(row: Schedule) {
    try {
      if (!row.enabled && !await host.confirm('启用后，本地引擎运行期间会按间隔自动提交此套件。是否启用？')) return
      await mutate({ action: 'toggle', id: row.id, enabled: !row.enabled }, row.enabled ? '已暂停定时任务。' : '已启用定时任务。')
    } catch (err) { setError(errorMessage(err)) }
  }

  return <section className="panel">
    {toolbar && <div className="panel-tabbar">{toolbar}</div>}
    <div className="panel-heading"><div><h3>套件定时执行</h3><span className="subtle">本地引擎运行时触发，套件不得包含写入操作。</span></div>
      <button className="button primary" disabled={busy} onClick={() => { setError(''); setAdding(true) }}>新增定时任务</button></div>
    {!adding && <Notice text={error} error />}<Notice text={notice} />
    {adding && <Modal title="新增定时任务" busy={busy} close={() => { setError(''); setAdding(false) }}>
    <form className="environment-form" onSubmit={create}>
      <label className="field">套件<select aria-label="定时执行套件" value={suite} onChange={event => setSuite(event.target.value)} required>
        <option value="">选择套件</option>{suites.map(item => <option value={item.id} key={item.id}>{item.name}</option>)}
      </select></label>
      <label className="field">环境<select aria-label="定时运行环境" value={environment} onChange={event => setEnvironment(event.target.value)} required>
        <option value="">选择已授权环境</option>{environments.filter(item => item.authorized).map(item => <option key={item.name}>{item.name}</option>)}
      </select></label>
      <label className="field">间隔（分钟）<input type="number" value={interval} min={5} max={10080} required
        onChange={event => setIntervalMinutes(Number(event.target.value))} /></label>
      <Notice text={error} error />
      <div className="modal-form-footer"><button className="button primary" disabled={busy || !suite || !environment}>保存定时任务</button></div>
    </form></Modal>}
    {rows?.length ? <div className="table-scroll"><table><thead><tr><th>套件</th><th>环境 / 间隔</th><th>下次执行</th><th>最近执行</th><th>操作</th></tr></thead>
      <tbody>{rows.map(row => <tr key={row.id}><td>{row.suite}</td><td>{row.environment} / {row.interval_minutes} 分钟</td>
        <td>{row.enabled ? date(row.next_run_at) : '已暂停'}</td>
        <td>{row.last_error || (row.last_run_id ? <a className="table-link" href={'#runs?project=' + projectId + '&run=' + row.last_run_id}>
          {stateLabel(row.last_status)} #{row.last_run_id}</a> : '—')}</td>
        <td><button type="button" className="button secondary" disabled={busy} onClick={() => void toggle(row)}>{row.enabled ? '暂停' : '启用'}</button></td>
      </tr>)}</tbody>
    </table></div> : <Empty title={error ? '无法读取定时任务' : rows ? '暂无定时任务' : '正在加载定时任务…'} />}
  </section>
}
