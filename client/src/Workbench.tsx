import { useEffect, useRef, useState, type FormEvent } from 'react'
import { api, errorMessage, type Run } from './api'
import { Icon, Notice } from './components'
import { formatReportTime } from './reportTime'

type ProjectRun = Run & { project_id: number; project_name: string }
export type WorkbenchData = {
  recent: ProjectRun[]
  active: Record<number, number>
  reviews: { project_id: number; project_name: string; count: number }[]
}

export function executionResult(run: Run) {
  if (run.status === 'running') return { label: '执行中', color: 'blue' }
  if (run.summary.stop_reason === 'timed_out') return { label: '已超时', color: 'red' }
  if (run.summary.stopped || run.summary.stop_reason === 'cancelled') return { label: '已完成', color: 'slate' }
  if (run.status === 'failed' || Number(run.summary.failed ?? 0) + Number(run.summary.error ?? 0) > 0)
    return { label: '有失败', color: 'red' }
  return { label: '已完成', color: 'green' }
}

const quickActions = [
  { route: 'requests', label: '调试接口', summary: '发送请求，检查响应与断言', icon: 'request' },
  { route: 'web', label: '管理 UI 用例', summary: '编辑和运行浏览器用例', icon: 'browser' },
  { route: 'suites', label: '准备测试计划', summary: '编排套件和定时任务', icon: 'cases' },
  { route: 'coverage', label: '查看质量门禁', summary: '查看覆盖与发布条件', icon: 'history' },
]

export function Workbench({ data, projectId, createProject }: { data?: WorkbenchData; projectId?: number; createProject: () => void }) {
  const projectQuery = projectId ? '?project=' + projectId : ''
  const projectActive = projectId ? data?.active[projectId] ?? 0 : 0
  const [filter, setFilter] = useState<'all' | 'active' | 'failed' | 'review'>('all')
  const failures = data?.recent.filter(run => executionResult(run).label === '有失败')
  const activeCount = data && Object.values(data.active).reduce((total, count) => total + count, 0)
  const visible = filter === 'failed' ? failures : filter === 'active' ? data?.recent.filter(run => run.status === 'running') : data?.recent
  const pending = data?.reviews.reduce((total, row) => total + row.count, 0)
  const metrics = [
    { id: 'all', label: '最近执行', value: data?.recent.length, icon: 'history' },
    { id: 'active', label: '进行中', value: activeCount, icon: 'play' },
    { id: 'failed', label: '有失败', value: failures?.length, icon: 'request' },
    { id: 'review', label: '待审核', value: pending, icon: 'cases' },
  ] as const
  return <div className="request-content">
    <section className="panel workbench-overview" aria-label="工作台概览">
    <div className="workbench-tools" role="group" aria-label="工作台操作">
      <WorkspaceSearch key={projectId} projectId={projectId} />
      <div className="actions">
        <a className="button secondary task-entry" href={'#runs' + (projectId ? projectQuery + '&' : '?') + 'view=active'}>
          <Icon name="history" size={16} />任务中心{projectActive > 0 && <span className="badge blue">{projectActive}</span>}
        </a>
        <button className="button primary" type="button" onClick={createProject}><Icon name="plus" size={16} />新建项目</button>
      </div>
    </div>
    <div className="workbench-cards" role="group" aria-label="项目执行与待办概览">
      {metrics.map(metric => <button className="panel workbench-card" key={metric.id} type="button"
        aria-pressed={filter === metric.id} aria-controls="workbench-details" onClick={() => setFilter(metric.id)}>
        <span className="workbench-card-label"><Icon name={metric.icon} size={16} />{metric.label}</span>
        <strong>{metric.value ?? '—'}</strong>
      </button>)}
    </div>
    {projectId && <div className="workbench-shortcuts" role="group" aria-label="当前项目快捷入口">
      {quickActions.map(action => <a key={action.route} className="workbench-shortcut"
        href={'#' + action.route + projectQuery}>
        <span className="workbench-shortcut-icon"><Icon name={action.icon} size={19} /></span>
        <span className="workbench-shortcut-text"><strong>{action.label}</strong><small>{action.summary}</small></span>
        <Icon name="chevron" size={15} />
      </a>)}
    </div>}
    </section>
    <section className="panel workbench-surface" id="workbench-details" aria-labelledby="workbench-detail-title">
    <div className="panel-heading"><h3 id="workbench-detail-title">{metrics.find(metric => metric.id === filter)?.label}</h3></div>
    {filter === 'review' ? <div className="table-scroll"><table aria-label="待审核用例">
      <thead><tr><th>项目</th><th>待审核接口用例</th><th>操作</th></tr></thead>
      <tbody>{data?.reviews.map(row => <tr key={row.project_id}><td>{row.project_name}</td><td>{row.count} 条</td>
        <td><a className="table-link" href={'#cases?project=' + row.project_id + '&view=draft'}>审核用例</a></td></tr>)}
        {!data?.reviews.length && <tr><td colSpan={3} className="table-empty">{data ? '没有待审核接口用例' : '正在加载待办…'}</td></tr>}
      </tbody>
    </table></div> : <section aria-label="执行列表">
        <div className="table-scroll"><table>
          <thead><tr><th>任务</th><th>项目</th><th>环境</th><th>结论</th><th>开始时间</th></tr></thead>
          <tbody>{visible?.map(run => {
            const result = executionResult(run)
            return <tr key={run.id}><td><a className="table-link" href={'#runs?project=' + run.project_id + '&run=' + run.id}>{run.label || '接口回归测试'}</a></td>
              <td>{run.project_name}</td><td>{run.environment || '—'}</td>
              <td><span className={'badge ' + result.color}>{result.label}</span></td><td className="workbench-time">{formatReportTime(run.started_at)}</td></tr>
          })}
          {!visible?.length && <tr><td colSpan={5} className="table-empty">
            {data ? filter === 'all' ? '暂无执行记录' : '暂无符合条件的执行' : '正在加载执行记录…'}
          </td></tr>}</tbody>
        </table></div>
      </section>}
    </section>
  </div>
}

const searchKinds = { requests: '接口', cases: '接口用例', web: 'Web 用例', mixed: '混编用例', erp: 'ERP 用例',
  industrial: '工业仿真', performance: '性能用例', requirements: '需求', defects: '缺陷' } as const
type SearchHit = { kind: keyof typeof searchKinds; id: number | string; title: string; detail?: string }

function WorkspaceSearch({ projectId }: { projectId?: number }) {
  const [query, setQuery] = useState('')
  const [hits, setHits] = useState<SearchHit[]>()
  const [open, setOpen] = useState(false)
  const [error, setError] = useState('')
  const request = useRef<AbortController | undefined>(undefined)
  const input = useRef<HTMLInputElement>(null)

  useEffect(() => () => request.current?.abort(), [])

  async function search(event: FormEvent) {
    event.preventDefault()
    if (!projectId || !query.trim()) return
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    setHits(undefined)
    setError('')
    setOpen(true)
    try {
      const result = await api<{ results: SearchHit[] }>('/projects/' + projectId + '/search', { query }, controller.signal)
      if (!controller.signal.aborted) setHits(result.results)
    } catch (err) {
      if (!controller.signal.aborted) setError(errorMessage(err))
    }
  }

  return <div className="global-search" onBlur={event => {
    if (!event.currentTarget.contains(event.relatedTarget)) setOpen(false)
  }} onKeyDown={event => {
    if (event.key === 'Escape' && open) { setOpen(false); input.current?.focus() }
  }}>
    <form className="search" role="search" onSubmit={event => void search(event)}>
      <Icon name="search" size={17} />
      <input ref={input} aria-label="搜索当前项目" placeholder="搜索接口、用例、需求、缺陷" maxLength={120}
        disabled={!projectId} value={query} onChange={event => {
          setQuery(event.target.value)
          setOpen(false)
          request.current?.abort()
        }} />
      <button className="search-submit" disabled={!projectId || !query.trim()}>搜索</button>
    </form>
    {open && <section className="search-results panel" aria-label="项目搜索结果">
      <Notice text={error} error />
      {hits?.length ? hits.map(hit => {
        const params = new URLSearchParams({ project: String(projectId) })
        if (hit.kind === 'requests') params.set('endpoint', String(hit.id))
        else if (hit.kind === 'requirements' || hit.kind === 'defects') {
          params.set('release', hit.detail ?? '')
          params.set('item', String(hit.id))
        } else params.set('case', String(hit.id))
        return <a className="endpoint-row" key={JSON.stringify([hit.kind, hit.id, hit.detail])}
          href={'#' + ({ mixed: 'scenario-edit', web: 'ui-case-edit', cases: 'api-case-edit' }[hit.kind as 'mixed' | 'web' | 'cases'] ?? hit.kind) + '?' + params}
          onClick={event => { if (!event.defaultPrevented) setOpen(false) }}>
          <span className="badge slate">{searchKinds[hit.kind]}</span>
          <span className="endpoint-text"><strong>{hit.title}</strong>{hit.detail && <small>{hit.detail}</small>}</span>
        </a>
      }) : !error && <p className="search-feedback" role="status">{hits ? '没有匹配的结果' : '正在搜索…'}</p>}
    </section>}
  </div>
}
