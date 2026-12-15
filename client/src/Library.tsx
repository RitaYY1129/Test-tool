import { useEffect, useState } from 'react'
import { api, errorMessage, writesData, type Case, type Endpoint, type Environment, type Json, type Run, type StepResult } from './api'
import { Checks, Empty, Icon, JsonView, Method, MoreItem, MoreMenu, Notice, Pager, ViewTabs } from './components'
import { host } from './host'
import { Modal } from './Modal'
import { cancelTask, listTasks, readTask, submitTask, type TaskDetail } from './tasks'
import { QualityGate } from './QualityGate'
import { PerformanceComparison } from './PerformanceComparison'
import { uiActions } from './uiActions'
import { formatReportTime, formatRunDuration, reportTimestamp } from './reportTime'
import { resultBadge, resultStatus, runStatus, statusLabels, statusTones } from './status'

const reviewLabels: Record<string, string> = { draft: '待审核', confirmed: '已确认', archived: '已归档' }
const caseScenarios = [
  { id: 'positive', label: '正向', description: '正常请求、合法枚举' },
  { id: 'negative', label: '负向', description: '必填缺失、类型或格式错误' },
  { id: 'boundary', label: '边界', description: '最小值、最大值、空值' },
] as const

type CaseScenario = typeof caseScenarios[number]['id']
type DeleteScope = 'checked' | 'filtered' | 'project'
const reportTypes: Record<string, string> = {
  api: '接口测试报告', web: 'UI 自动化报告', compatibility: '兼容性测试报告', visual: '视觉回归报告', accessibility: '无障碍测试报告',
  erp: '数据对账报告', industrial: '工业仿真报告', performance: '性能测试报告', mixed: '全链路混编报告',
  suite: '测试套件报告', fault: '故障注入报告', reliability: '可靠性探测报告',
}
type AdditionalReport = { id: number; source: 'workflow' | 'evidence' | 'runner'; type: string; title: string;
  environment: string; status: string; created_at?: string; downloadable: boolean }

function reportKind(run: Run) {
  if (run.summary.task_kind === 'scenario') {
    // 视觉/无障碍等专项报告保留自己的类型；其余按用例步骤类型归类，
    // 纯 UI 用例归 UI 报告，只有多类型步骤（domain=mixed）才算全链路混编。
    if (run.summary.report_kind && !['mixed', 'compatibility'].includes(run.summary.report_kind)) return run.summary.report_kind
    if (run.summary.compatibility) return 'compatibility'
    return run.summary.domain && run.summary.domain !== 'api' ? run.summary.domain : 'mixed'
  }
  return run.summary.report_kind ?? (run.summary.compatibility ? 'compatibility' : run.summary.domain ?? 'api')
}

export function rateTone({ passed, executed }: { passed: number; executed: number }) {
  if (!executed) return 'rate-muted'
  if (!passed) return 'rate-bad'
  return passed === executed ? 'rate-good' : 'rate-mid'
}

const reportSections: Record<string, string> = { api: 'api-reports', web: 'ui-workbench', performance: 'perf-reports', compatibility: 'compat-runs', mixed: 'scenario-reports' }

function reportTotals(runs: Run[]) {
  const totals = { passed: 0, failed: 0, skipped: 0 }
  for (const run of runs) {
    const counts = run.result_counts
    if (!counts) continue
    totals.passed += counts.passed ?? 0
    totals.failed += (counts.failed ?? 0) + (counts.error ?? 0)
    totals.skipped += counts.skipped ?? 0
  }
  return { ...totals, executed: totals.passed + totals.failed }
}

function passRate({ passed, executed }: ReturnType<typeof reportTotals>) {
  return executed ? `${(100 * passed / executed).toLocaleString('zh-CN', { maximumFractionDigits: 1 })}%` : '—'
}

export function CaseLibrary({ projectId, endpoints, environment, openRun, caseId, draftOnly }: {
  projectId: number
  environment?: Environment
  endpoints: Endpoint[]
  openRun: (id: number) => void
  caseId?: number
  draftOnly?: boolean
}) {
  const path = '/projects/' + projectId
  const [cases, setCases] = useState<Case[]>([])
  const [deleting, setDeleting] = useState<DeleteScope | ''>()
  const [deleteError, setDeleteError] = useState('')
  const [confirmScope, setConfirmScope] = useState<'selected' | 'filtered'>()
  const [confirmError, setConfirmError] = useState('')
  const [generation, setGeneration] = useState<{ module: string; scenarios: CaseScenario[]; limit: string }>()
  const [generationError, setGenerationError] = useState('')
  const [search, setSearch] = useState('')
  const [filter, setFilter] = useState(draftOnly ? 'draft' : '')
  const [page, setPage] = useState(0)
  const [selected, setSelected] = useState<Set<number>>(new Set())
  const [detail, setDetail] = useState<{ name: string; value: unknown }>()
  const [busy, setBusy] = useState(true)
  const [timeout, setTimeoutSeconds] = useState('900')
  const [message, setMessage] = useState({ text: '', error: false })
  const pageSize = 15
  const keyword = search.trim().toLowerCase()
  const visible = cases.filter(item => (!filter || item.review_status === filter) && (item.name + ' ' + item.path).toLowerCase().includes(keyword))
  const pageRows = visible.slice(page * pageSize, (page + 1) * pageSize)
  const allChecked = pageRows.length > 0 && pageRows.every(item => selected.has(item.id))
  const chosen = pageRows.filter(item => selected.has(item.id))
  const filteredDrafts = visible.filter(item => item.review_status === 'draft')
  const selectedDrafts = filteredDrafts.filter(item => selected.has(item.id))
  const confirmationRows = confirmScope === 'selected' ? selectedDrafts : filteredDrafts
  const confirmationHasWrites = confirmationRows.some(item => item.risk === 'high' || writesData(item.method))
  const deleteScopes = [
    { id: 'checked', label: '本页已勾选', rows: chosen },
    { id: 'filtered', label: '当前筛选结果（跨页）', rows: keyword || filter ? visible : [] },
    { id: 'project', label: '当前项目全部接口用例', rows: cases },
  ] as const
  const deleteRows = deleteScopes.find(scope => scope.id === deleting)?.rows ?? []
  const modules = [...new Set(endpoints.map(item => item.module).filter(Boolean))].sort((a, b) => a.localeCompare(b, 'zh-CN'))

  useEffect(() => {
    const controller = new AbortController()
    api<{ cases: Case[] }>(path + '/cases', undefined, controller.signal).then(result => {
      setCases(result.cases)
      setBusy(false)
    }).catch(error => {
      if (!controller.signal.aborted) {
        setMessage({ text: errorMessage(error), error: true })
        setBusy(false)
      }
    })
    return () => controller.abort()
  }, [path])

  useEffect(() => {
    if (!caseId) return
    const item = cases.find(value => value.id === caseId)
    if (!item) return
    const controller = new AbortController()
    api<{ case: unknown }>(path + '/cases/' + caseId, undefined, controller.signal).then(result => {
      if (!controller.signal.aborted) setDetail({ name: item.name, value: result.case })
    }).catch(error => {
      if (!controller.signal.aborted) setMessage({ text: errorMessage(error), error: true })
    })
    return () => controller.abort()
  }, [caseId, cases, path])

  function resetSelection() {
    setPage(0)
    setSelected(new Set())
  }

  async function generate() {
    if (!generation || busy) return
    setBusy(true)
    setGenerationError('')
    try {
      const { module, scenarios, limit } = generation
      const result = await api<{ endpoints: number; saved: number; duplicates: number }>(path + '/cases/generate',
        { module, scenarios, limit: limit ? Number(limit) : undefined })
      setGeneration(undefined)
      setFilter('draft')
      setSearch('')
      resetSelection()
      const text = `处理 ${result.endpoints} 个接口，新增 ${result.saved} 条待审核用例，跳过 ${result.duplicates} 条重复用例。`
      try {
        setCases((await api<{ cases: Case[] }>(path + '/cases')).cases)
        setMessage({ text, error: false })
      } catch (err) { setMessage({ text: text + ' 列表刷新失败。' + errorMessage(err), error: true }) }
    } catch (err) { setGenerationError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  async function removeCases() {
    if (busy || !deleteRows.length) return
    const ids = new Set(deleteRows.map(item => item.id))
    setBusy(true)
    setDeleteError('')
    try {
      const result = await api<{ deleted: number }>(path + '/cases/delete', { ids: [...ids], confirmed: true })
      setCases(current => current.filter(item => !ids.has(item.id)))
      setDeleting(undefined)
      setMessage({ text: '已删除 ' + result.deleted + ' 条用例。', error: false })
      resetSelection()
    } catch (error) { setDeleteError(errorMessage(error)) }
    finally { setBusy(false) }
  }

  async function confirmCases() {
    if (busy || !confirmationRows.length) return
    setBusy(true)
    setConfirmError('')
    try {
      const result = await api<{ confirmed: number; ids: number[] }>(path + '/cases/confirm', {
        ids: confirmationRows.map(item => item.id), allow_write: confirmationHasWrites, draft_only: true,
      })
      const confirmed = new Set(result.ids)
      setCases(current => current.map(item => confirmed.has(item.id) ? { ...item, review_status: 'confirmed' } : item))
      setConfirmScope(undefined)
      setMessage({ text: '已确认 ' + result.confirmed + ' 条用例。', error: false })
      resetSelection()
    } catch (error) { setConfirmError(errorMessage(error)) }
    finally { setBusy(false) }
  }

  async function runChosen() {
    const allowWrite = chosen.some(item => item.risk === 'high' || writesData(item.method))
    setBusy(true)
    const ids = chosen.map(item => item.id)
    try {
      const confirmation = allowWrite ? '所选用例包含可能修改测试数据的操作。是否继续？' : ''
      if (confirmation && !(await host.confirm(confirmation))) return
      setMessage({ text: '', error: false })
      if (!environment) return
      const timeoutSeconds = Number(timeout)
      if (!Number.isInteger(timeoutSeconds) || timeoutSeconds < 1 || timeoutSeconds > 86400) {
        throw new Error('任务超时须为 1–86400 秒。')
      }
      const result = await submitTask(projectId, { ids, environment: environment.name, allow_write: allowWrite,
        timeout_seconds: timeoutSeconds })
      openRun(result.task_id)
    } catch (error) { setMessage({ text: errorMessage(error), error: true }) }
    finally { setBusy(false) }
  }

  async function view(item: Case) {
    try {
      const result = await api<{ case: unknown }>(path + '/cases/' + item.id)
      setDetail({ name: item.name, value: result.case })
    } catch (error) { setMessage({ text: errorMessage(error), error: true }) }
  }

  return <section className="panel case-library">
    <div className="panel-heading case-library-heading"><div><h3>用例列表</h3><span className="subtle">{visible.length} 条用例</span></div>
      <div className="heading-filters">
        <label className="search"><Icon name="search" size={16} /><input aria-label="搜索用例" placeholder="搜索用例名称或接口路径" value={search} onChange={event => { setSearch(event.target.value); resetSelection() }} /></label>
        <select aria-label="审核状态" value={filter} onChange={event => { setFilter(event.target.value); resetSelection() }}>
          <option value="">全部状态</option><option value="draft">待审核</option><option value="confirmed">已确认</option><option value="archived">已归档</option>
        </select>
      </div>
      <div className="actions case-library-actions">
        <label className="task-timeout">超时（秒）<input type="number" min={1} max={86400} value={timeout} onChange={event => setTimeoutSeconds(event.target.value)} /></label>
        <MoreMenu disabled={busy}>
          <MoreItem disabled={!endpoints.length} onSelect={() => {
            setGenerationError(''); setGeneration({ module: '', scenarios: caseScenarios.map(scenario => scenario.id), limit: '' })
          }}>批量生成用例</MoreItem>
          <MoreItem disabled={!filteredDrafts.length} onSelect={() => {
            setConfirmError(''); setConfirmScope(selectedDrafts.length ? 'selected' : 'filtered')
          }}>批量确认</MoreItem>
          <MoreItem danger disabled={!cases.length} onSelect={() => {
            setDeleteError('')
            if (chosen.length) setDeleting('checked')
            else if ((keyword || filter) && visible.length) setDeleting('filtered')
            else setDeleting('')
          }}>批量删除</MoreItem>
        </MoreMenu>
        <a className="button secondary" href={'#api-case-edit?project=' + projectId}>手动新建</a>
        <button className="button primary" disabled={busy || !environment?.authorized || !chosen.length || chosen.some(item => item.review_status !== 'confirmed')} onClick={() => void runChosen()}><Icon name="play" size={16} />运行本页勾选{chosen.length ? ' (' + chosen.length + ')' : ''}</button>
      </div>
    </div>
    <Notice text={message.text} error={message.error} />
    {!environment?.authorized && <Notice text="运行前请在工作台保存并确认授权测试环境。" />}
    {!pageRows.length ? <Empty title={busy ? '正在加载用例' : '没有符合条件的用例'}>在接口调试中保存新的用例草稿。</Empty>
      : <div className="table-scroll"><table>
        <thead><tr><th><input aria-label="勾选本页用例" type="checkbox" checked={allChecked}
          ref={node => { if (node) node.indeterminate = !allChecked && chosen.length > 0 }}
          onChange={event => {
            const next = new Set(selected)
            pageRows.forEach(item => { if (event.target.checked) next.add(item.id); else next.delete(item.id) })
            setSelected(next)
          }} /></th>
          <th>用例名称 / 接口</th><th>优先级</th><th>状态</th><th>风险</th><th>操作</th></tr></thead>
        <tbody>{pageRows.map(item => <tr key={item.id}>
          <td><input aria-label={'勾选 ' + item.name} type="checkbox" checked={selected.has(item.id)} onChange={event => {
            const next = new Set(selected)
            if (event.target.checked) next.add(item.id)
            else next.delete(item.id)
            setSelected(next)
          }} /></td>
          <td><button className="button quiet" onClick={() => void view(item)}>{item.name}</button><div className="case-path"><Method value={item.method} /><span className="mono">{item.path}</span></div></td>
          <td>{item.priority}</td><td><span className={'badge ' + (item.review_status === 'confirmed' ? 'green' : 'slate')}>{reviewLabels[item.review_status] ?? item.review_status}</span></td>
          <td>{item.risk === 'high' ? '高' : '低'}</td>
          <td><a className="button quiet" href={'#api-case-edit?project=' + projectId + '&case=' + item.id}>编辑</a></td>
        </tr>)}</tbody>
      </table></div>}
    <Pager page={page} pageSize={pageSize} total={visible.length} onChange={setPage}>
      <span className="subtle">本页已选 {chosen.length} 条{selected.size !== chosen.length && ` · 跨页共选 ${selected.size} 条`}</span>
    </Pager>
    {confirmScope && <Modal title="批量确认接口用例" busy={busy} close={() => setConfirmScope(undefined)}>
      <form className="environment-form" onSubmit={event => { event.preventDefault(); void confirmCases() }}>
        <label className="field">确认范围<select value={confirmScope} disabled={busy} onChange={event => setConfirmScope(event.target.value === 'selected' ? 'selected' : 'filtered')}>
          <option value="selected" disabled={!selectedDrafts.length}>已勾选的待审核用例（跨页，{selectedDrafts.length} 条）</option>
          <option value="filtered">{keyword || filter ? '当前筛选范围' : '当前项目'}的待审核用例（跨页，{filteredDrafts.length} 条）</option>
        </select></label>
        <p className="subtle">确认后用例可加入执行任务，本次操作只更新审核状态。{confirmationHasWrites && ' 所选用例中含有执行时可能修改数据的操作。'}</p>
        <Notice text={confirmError} error />
        <div className="modal-form-footer"><button className="button secondary" type="button" disabled={busy} onClick={() => setConfirmScope(undefined)}>取消</button>
          <button className="button primary" disabled={busy || !confirmationRows.length}>确认 {confirmationRows.length} 条用例</button></div>
      </form>
    </Modal>}
    {generation && <Modal title="批量生成接口用例" close={() => setGeneration(undefined)} busy={busy}>
      <form className="environment-form" onSubmit={event => { event.preventDefault(); void generate() }}>
        <p className="subtle">从已导入的 OpenAPI 提取请求样例和基础断言，保存到待审核用例库。</p>
        <label className="field">接口范围<select value={generation.module} disabled={busy} onChange={event => setGeneration({ ...generation, module: event.target.value })}>
          <option value="">全部接口（{endpoints.length}）</option>{modules.map(module => <option key={module} value={module}>{module}</option>)}
        </select></label>
        <fieldset className="case-option-group" disabled={busy}>
          <legend>生成场景</legend>
          <div className="case-scenario-options">{caseScenarios.map(scenario => <label className="case-option" key={scenario.id}>
            <input type="checkbox" checked={generation.scenarios.includes(scenario.id)} onChange={event => setGeneration({
              ...generation, scenarios: event.target.checked ? [...generation.scenarios, scenario.id] : generation.scenarios.filter(id => id !== scenario.id),
            })} />
            <span><strong>{scenario.label}</strong><small className="subtle">{scenario.description}</small></span>
          </label>)}</div>
        </fieldset>
        <label className="field">生成数量（可选）
          <input type="number" min={1} max={Number.MAX_SAFE_INTEGER} step={1} value={generation.limit} disabled={busy} placeholder="留空使用默认数量"
            onChange={event => setGeneration({ ...generation, limit: event.target.value })} />
          <small className="subtle">填写本批次的总条数上限。留空时按接口定义生成所选场景，重复用例会跳过。</small>
        </label>
        <Notice text={generationError} error />
        <div className="modal-form-footer"><button type="button" className="button secondary" disabled={busy} onClick={() => setGeneration(undefined)}>取消</button>
          <button className="button primary" disabled={busy || !generation.scenarios.length}>{busy ? '正在生成…' : '生成并保存草稿'}</button></div>
      </form>
    </Modal>}
    {deleting !== undefined && <Modal title="批量删除接口用例" close={() => setDeleting(undefined)} busy={busy}>
      <div className="environment-form">
        <fieldset className="case-option-group" disabled={busy}>
          <legend>删除范围</legend>
          {deleteScopes.map(scope => <label className="case-option case-delete-option" key={scope.id}>
            <input type="radio" name="api-case-delete-scope" checked={deleting === scope.id} disabled={!scope.rows.length}
              onChange={() => { setDeleting(scope.id); setDeleteError('') }} />
            <span>{scope.label}</span><small className="subtle">{scope.rows.length} 条</small>
          </label>)}
        </fieldset>
        <p className="subtle">删除后无法恢复。确认前请核对范围和条数。</p>
        <Notice text={deleteError} error />
        <div className="modal-form-footer"><button className="button secondary" disabled={busy} onClick={() => setDeleting(undefined)}>取消</button>
          <button className="button danger" disabled={busy || !deleteRows.length} onClick={() => void removeCases()}>
            {busy ? '正在删除…' : deleting === 'project' ? '确认删除全部 ' + deleteRows.length + ' 条' : '确认删除 ' + deleteRows.length + ' 条'}
          </button></div>
      </div>
    </Modal>}
    {detail && <Modal title={detail.name} close={() => setDetail(undefined)} wide><JsonView value={detail.value} /></Modal>}
  </section>
}

export function RunHistory({ projectId, runId, selectRun, view, initialModule = '', path = 'runs' }: {
  projectId: number
  runId?: number
  selectRun: (id: number, module?: string, view?: string) => void
  view: string
  initialModule?: string
  path?: string
}) {
  const [runs, setRuns] = useState<Run[]>([])
  const [additionalReports, setAdditionalReports] = useState<AdditionalReport[]>([])
  const [externalDetail, setExternalDetail] = useState<{ title: string; content: Json }>()
  const [detail, setDetail] = useState<TaskDetail>()
  const [query, setQuery] = useState('')
  const [moduleFilter, setModuleFilter] = useState(initialModule)
  const [period, setPeriod] = useState(7)
  const [picked, setPicked] = useState(0)
  const [pickedStep, setPickedStep] = useState(0)
  const [tab, setTab] = useState<'assertions' | 'request' | 'response'>('assertions')
  const [notice, setNotice] = useState('')
  const [action, setAction] = useState('')
  const [gateRevision, setGateRevision] = useState(0)
  const active = view === 'active' || (!view && runs.some(run => run.id === runId && run.status === 'running'))
  const archive = path === 'runs' && !active
  const moduleKind = path === 'ui-workbench' ? 'web' : path === 'api-reports' ? 'api' : path === 'scenario-reports' ? 'mixed' : ''
  const showOverview = archive || (moduleKind === 'web' && !active)
  const scopedRuns = runs.filter(run => (run.status === 'running') === active && (path !== 'compat-runs' || run.summary.compatibility)
    && (path !== 'perf-reports' || run.summary.domain === 'performance') && (!moduleKind || reportKind(run) === moduleKind))
  const end = Date.now()
  const inPeriod = (date?: string) => !period || (reportTimestamp(date) >= end - period * 86400000 && reportTimestamp(date) <= end)
  const periodRuns = showOverview ? scopedRuns.filter(run => inPeriod(run.started_at)) : scopedRuns
  const total = reportTotals(periodRuns.filter(run => !moduleFilter || reportKind(run) === moduleFilter))
  const groups = [...new Set(['api', 'web', ...periodRuns.map(reportKind)])].map(kind => {
    const groupRuns = periodRuns.filter(run => reportKind(run) === kind)
    return { kind, count: groupRuns.length, totals: reportTotals(groupRuns) }
  })
  const shownId = runId
  const running = runs.some(run => run.status === 'running')
  const rows = [...scopedRuns.map(run => {
    const totals = reportTotals([run])
    const key = runStatus(run)
    return {
      id: run.id, key: 'task-' + run.id, title: run.label || '接口回归测试', environment: run.environment,
      createdAt: run.started_at, status: statusLabels[key], tone: statusTones[key], type: reportTypes[reportKind(run)] ?? '执行报告',
      filter: reportKind(run), reportId: run.report_id, names: run.case_names ?? [], source: undefined, totals,
    }
  }), ...(!active && (archive || moduleKind) ? additionalReports.filter(report =>
    (archive || report.type === reportTypes[moduleKind])).map(report => {
    const key = resultStatus(report.status)
    return {
      id: report.id, key: report.source + '-' + report.id, title: report.title, environment: report.environment,
      createdAt: report.created_at, status: statusLabels[key], tone: statusTones[key], type: report.type,
      filter: Object.keys(reportTypes).find(key => reportTypes[key] === report.type) ?? report.type,
      reportId: report.downloadable ? report.id : null, names: [], source: report.source, totals: undefined,
    }
  }) : [])].sort((left, right) => (right.createdAt ?? '').localeCompare(left.createdAt ?? ''))
  const types = Array.from(new Map(rows.map(row => [row.filter, row.type])))
  const matches = rows.filter(row => (!archive || !moduleFilter || row.filter === moduleFilter)
    && [row.title, row.type, row.environment, row.id, ...row.names].join(' ').toLowerCase().includes(query.trim().toLowerCase()))

  useEffect(() => {
    const controller = new AbortController()
    const refresh = () => listTasks(projectId, controller.signal).then(value => setRuns(value.runs)).catch(error => {
      if (!controller.signal.aborted) setNotice(errorMessage(error))
    })
    void refresh()
    const timer = running ? window.setInterval(refresh, 1500) : undefined
    return () => { controller.abort(); window.clearInterval(timer) }
  }, [projectId, running, runId])

  useEffect(() => {
    if (path !== 'runs' && !moduleKind) return
    const controller = new AbortController()
    api<{ reports: AdditionalReport[] }>('/projects/' + projectId + '/report-catalog', undefined, controller.signal)
      .then(result => setAdditionalReports(result.reports)).catch(error => {
        if (!controller.signal.aborted) setNotice(errorMessage(error))
      })
    return () => controller.abort()
  }, [path, projectId, moduleKind])

  useEffect(() => {
    if (shownId === undefined) return
    const controller = new AbortController()
    const refresh = () => readTask(projectId, shownId, controller.signal).then(setDetail).catch(error => {
      if (!controller.signal.aborted) setNotice(errorMessage(error))
    })
    void refresh()
    const timer = running ? window.setInterval(refresh, 1500) : undefined
    return () => { controller.abort(); window.clearInterval(timer) }
  }, [projectId, shownId, running, gateRevision])

  const current = detail?.run.id === shownId ? detail : undefined
  const result = current?.results[picked]
  const reportId = runs.find(item => item.id === shownId)?.report_id

  async function stop() {
    if (!current) return
    setAction('stop')
    try {
      const result = await cancelTask(projectId, current.task.id)
      setAction(result.state === 'stopping' ? 'stopping' : '')
    } catch (error) {
      setNotice(errorMessage(error))
      setAction('')
    }
  }

  async function rerun() {
    if (!current) return
    const ids = [...new Set(current.results.flatMap(item => item.case_id === null ? [] : [item.case_id]))]
    const allowWrite = current.results.some(item => item.request && writesData(item.request.method))
    setAction('rerun')
    try {
      if (allowWrite && !(await host.confirm('所选任务可能修改测试数据。是否继续重跑？'))) return
      const result = await submitTask(projectId, { ids, environment: current.run.environment, allow_write: allowWrite,
        timeout_seconds: current.task.timeout_seconds ?? undefined })
      setPicked(0)
      selectRun(result.task_id, moduleFilter, 'active')
    } catch (error) { setNotice(errorMessage(error)) }
    finally { setAction('') }
  }

  const listUrl = '#' + path + '?project=' + projectId + '&view=' + (active ? 'active' : 'archive') + (archive && moduleFilter ? '&module=' + encodeURIComponent(moduleFilter) : '')
  if (shownId === undefined) return <>
    <Notice text={notice} error />
    {showOverview && <section className="panel report-overview" aria-label="执行报告总览">
      <div className="panel-heading"><div><h3>{moduleKind === 'web' ? 'UI 执行概况' : '执行报告总览'}</h3><span className="subtle">{moduleFilter ? reportTypes[moduleFilter] ?? moduleFilter : moduleKind === 'web' ? 'UI 自动化' : '各类测试'} · 按执行开始时间统计（北京时间）</span></div>
        <select aria-label="报告统计周期" value={period} onChange={event => setPeriod(Number(event.target.value))}>
          <option value={7}>近一周</option><option value={30}>近 30 天</option><option value={0}>全部时间</option>
        </select>
      </div>
      <dl className="report-totals">
        <div><dt>执行批次</dt><dd>{periodRuns.filter(run => !moduleFilter || reportKind(run) === moduleFilter).length}</dd></div>
        <div><dt>已执行用例</dt><dd>{total.executed}</dd></div>
        <div><dt>失败 / 跳过</dt><dd className={total.failed ? 'rate-bad' : undefined}>{total.failed} / {total.skipped}</dd></div>
        <div><dt>通过率</dt><dd className={rateTone(total)}>{passRate(total)}</dd></div>
      </dl>
      <p className="subtle report-rate-note">通过率按已记录的通过、失败和出错结果计算，跳过单列。</p>
      {archive && <div className="report-type-list" aria-label="查看报告分类明细">{groups.map(group => <button key={group.kind} type="button"
        className="report-type-option" aria-pressed={moduleFilter === group.kind} onClick={() => setModuleFilter(moduleFilter === group.kind ? '' : group.kind)}>
        <strong>{reportTypes[group.kind] ?? group.kind}</strong><span>{group.count} 批 · {group.totals.executed} 条 · 通过率 {passRate(group.totals)}</span>
        <Icon name="chevron" size={15} />
      </button>)}</div>}
    </section>}
    <section className="panel">
      <div className="panel-heading workspace-list-toolbar"><h3>{active ? '进行中的任务' : moduleFilter && archive ? (reportTypes[moduleFilter] ?? moduleFilter) + '明细' : moduleKind === 'web' ? 'UI 报告列表' : '报告列表'}</h3><div className="actions">
      {path !== 'runs' && <ViewTabs label="执行与报告视图" selected={active ? 'active' : 'archive'} options={[
        { value: 'active', label: '进行中' }, { value: 'archive', label: '已归档' },
      ].map(item => ({ ...item, href: '#' + path + '?project=' + projectId + '&view=' + item.value }))} />}
      {path === 'runs' && active && <a className="button secondary" href={'#runs?project=' + projectId + '&view=archive'}>执行报告</a>}
      <label className="search"><Icon name="search" size={16} /><input aria-label={active ? '搜索运行任务' : '搜索报告'} placeholder={active ? '搜索任务、用例或环境' : '搜索报告、用例或环境'} value={query} onChange={event => setQuery(event.target.value)} /></label>
      {archive && <select className="run-module-filter" aria-label="筛选报告类型" value={moduleFilter}
        onChange={event => { setModuleFilter(event.target.value); setPicked(0); setPickedStep(0); setAction('') }}>
        <option value="">全部报告类型</option>{moduleFilter && !types.some(([key]) => key === moduleFilter) && <option value={moduleFilter}>{reportTypes[moduleFilter] ?? moduleFilter}</option>}
        {types.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select>}
      </div></div>
      {matches.length ? <div className="table-scroll"><table><thead><tr><th>{active ? '任务' : '报告名称'}</th><th>{active ? '任务类型' : '报告类型'}</th><th>环境</th><th>状态</th>{!active && <th>执行量 / 通过率</th>}<th>时间（北京时间）</th>{!active && <th>操作</th>}</tr></thead>
        <tbody>{matches.map(row => <tr key={row.key}><td>{row.source
          ? row.reportId ? <button type="button" className="table-link workspace-row-link" onClick={() => {
            setNotice('')
            void api<Json>(`/projects/${projectId}/reports/${row.source}/${row.id}`).then(content => setExternalDetail({ title: row.title, content }))
              .catch(error => setNotice(errorMessage(error)))
          }}>{row.title}</button> : <strong>{row.title}</strong>
          : archive && reportSections[row.filter]
          ? <a className="table-link workspace-row-link" href={`#${reportSections[row.filter]}?project=${projectId}&run=${row.id}&view=archive`}>{row.title}</a>
          : <button type="button" className="table-link workspace-row-link" onClick={() => {
          setNotice(''); setAction(''); setPicked(0); setPickedStep(0); setTab('assertions'); selectRun(row.id, archive ? moduleFilter : '', active ? 'active' : 'archive')
        }}>{row.title}</button>} <span className="subtle">#{row.id}</span>
          {archive && !!row.names.length && <details className="report-case-names"><summary>执行内容（{row.names.length} 项）</summary><ul>{row.names.map(name => <li key={name}>{name}</li>)}</ul></details>}
          </td>
          <td><span className="badge blue">{row.type}</span></td><td>{row.environment || '—'}</td>
          <td><span className={'badge ' + row.tone}>{row.status || '—'}</span></td>
          {!active && <td>{row.totals ? <>{row.totals.executed} 条 / <strong className={rateTone(row.totals)}>{passRate(row.totals)}</strong></> : '—'}</td>}
          <td>{formatReportTime(row.createdAt)}</td>
          {!active && <td>{row.reportId ? <a className="table-link" href={host.reportUrl(projectId, row.reportId, row.source)} download>下载报告</a> : '—'}</td>}
        </tr>)}</tbody></table></div>
        : <Empty title={query || (archive && moduleFilter) ? '暂无匹配的记录' : active ? '当前没有进行中的任务' : '暂无已归档报告'}>
          {!query && !active && moduleKind === 'mixed' && <a className="table-link" href={'#scenarios?project=' + projectId}>去统一用例库运行混编用例</a>}
        </Empty>}
    </section>
    {externalDetail && <Modal title={externalDetail.title} close={() => setExternalDetail(undefined)} wide><JsonView value={externalDetail.content} /></Modal>}
  </>
  return <>
    <nav className="workspace-return"><a href={listUrl}><Icon name="chevron" size={12} />{active ? '返回任务列表' : '返回报告列表'}</a></nav>
    <div className="request-content">
      <Notice text={notice} error />
      {path === 'compat-runs' && current?.run.summary.compatibility && <section className="panel">
        <div className="panel-heading"><h3>组合对比</h3>
          {current.run.status !== 'running' && current.results.some(item => item.status === 'passed') &&
            current.results.some(item => item.status === 'failed' || item.status === 'error') && <span className="badge red">部分组合失败</span>}
        </div>
        <div className="table-scroll"><table><thead><tr><th>浏览器</th><th>视口</th><th>结果</th></tr></thead>
          <tbody>{current.results.map((item, index) => <tr key={index}><td>{item.browser_target?.browser ?? '—'}</td>
            <td>{item.browser_target ? item.browser_target.width + '×' + item.browser_target.height : '—'}</td>
            <td><button type="button" className="button quiet" onClick={() => { setPicked(index); setPickedStep(0) }}>
              {resultBadge(item.status).label}
            </button></td></tr>)}</tbody>
        </table></div>
      </section>}
      {current ? <section className="panel">
        <div className="panel-heading">
          <div><div className="report-title-line"><h3>{current.run.label || '接口回归测试'}</h3>
            <span className={'badge ' + statusTones[runStatus(current.run)]}>{statusLabels[runStatus(current.run)]}</span></div>
            <span className="subtle">{current.run.environment || '未指定环境'} · {formatReportTime(current.run.started_at)}（北京时间）
              {current.run.finished_at && <> · 耗时 {formatRunDuration(current.run.started_at, current.run.finished_at)}</>}
              {current.task.environment_version && ' · ' + current.task.environment_version}</span>
          </div>
          <div className="actions">
            {current.task.scenario_id && current.task.domain && ['web', 'erp', 'industrial', 'performance', 'mixed'].includes(current.task.domain) &&
              <a className="button secondary" href={'#' + (current.task.domain === 'mixed' ? 'scenario-edit' : current.task.domain)
                + '?project=' + projectId + '&case=' + current.task.scenario_id}>返回用例</a>}
            {current.task.suite_id && <a className="button secondary" href={'#suites?project=' + projectId + '&suite=' + current.task.suite_id}>返回套件</a>}
            {path !== 'perf-reports' && current.task.domain === 'performance' && current.run.status === 'completed' &&
              <a className="button secondary" href={'#perf-reports?project=' + projectId + '&run=' + current.run.id + '&view=archive'}>性能基线对比</a>}
            {current.run.status === 'running'
              ? <button className="button secondary" disabled={!!action || !current.task.can_cancel} onClick={() => void stop()}>
                  {current.task.state === 'finalizing' ? '正在归档…' : action || current.task.state === 'stopping' ? '正在停止…' : '停止任务'}</button>
              : !archive && current.task.kind === 'api'
                && <button className="button secondary" disabled={action === 'rerun' || !current.results.some(item => item.case_id !== null)}
                  onClick={() => void rerun()}>在原环境重跑</button>}
            {reportId && <a className="button secondary" href={host.reportUrl(projectId, reportId)} download>下载报告</a>}
            {current.run.status !== 'running' && current.task.domain !== 'reliability' &&
              <a className="button secondary" href={host.junitUrl(projectId, current.task.id)} download>下载 JUnit</a>}
          </div>
        </div>
        <div className="run-summary">
          <span>结果已记录 <strong>{current.task.progress.recorded} / {current.task.progress.total}</strong></span>
          {current.task.step_progress && <span>已执行步骤 <strong>{current.task.step_progress.finished} / {current.task.step_progress.total}</strong></span>}
          <span>{current.task.domain === 'reliability' ? '健康样本' : '通过'} <strong>{current.task.domain === 'reliability'
            ? current.results.filter(item => item.status === 'passed').length
            : current.run.summary.passed ?? current.results.filter(item => item.status === 'passed').length}</strong></span>
          <span>{current.task.domain === 'reliability' ? '异常样本' : '失败'} <strong>{current.results.filter(item => ['failed', 'error'].includes(item.status)).length}</strong></span>
          {current.run.summary.recovery_ms != null && <span>观测恢复耗时 <strong>{current.run.summary.recovery_ms} ms</strong></span>}
          {!!current.task.progress.skipped && <span>跳过 <strong>{current.task.progress.skipped}</strong></span>}
          {current.task.timeout_seconds !== null && <span>超时设置 <strong>{current.task.timeout_seconds} 秒</strong></span>}
          {current.task.heartbeat_at && <span>引擎心跳 <strong>{formatReportTime(current.task.heartbeat_at)}</strong></span>}
        </div>
        {current.run.summary.message && <Notice text={current.run.summary.message} error />}
        <div className="table-scroll"><table><thead><tr><th>{current.task.domain === 'reliability' ? '样本' : '用例'}</th><th>结果</th><th>状态码</th><th>耗时</th>
          {current.task.domain === 'reliability' && <th>采样时间</th>}</tr></thead><tbody>
          {current.results.map((item, index) => <tr key={index} className={picked === index ? 'highlight' : ''}>
            <td><button className="button quiet" onClick={() => { setPicked(index); setPickedStep(0); setTab('assertions') }}>{item.name}</button></td>
            <td><span className={'badge ' + resultBadge(item.status).color}>{resultBadge(item.status).label}</span></td>
            <td>{item.status_code ?? '—'}</td><td>{item.elapsed_ms === undefined ? '—' : item.elapsed_ms + ' ms'}</td>
            {current.task.domain === 'reliability' && <td>{formatReportTime(item.sampled_at)}</td>}
          </tr>)}
        </tbody></table></div>
      </section> : !notice && <section className="panel"><Empty title="正在加载执行详情…" /></section>}
      {current && !archive && current.task.domain !== 'reliability' && current.task.domain !== 'fault' &&
        <QualityGate projectId={projectId} gate={current.gate} onSaved={() => setGateRevision(value => value + 1)} />}
      {path === 'perf-reports' && current?.run.status === 'completed' && current.task.domain === 'performance' && current.task.scenario_id &&
        <PerformanceComparison key={current.run.id} projectId={projectId} current={current} runs={runs} />}
      {result?.fault_injection && <section className="panel">
        <div className="panel-heading"><h3>故障注入记录</h3><span className="badge blue">浏览器模拟</span></div>
        <dl className="step-facts"><div><dt>请求路径</dt><dd>{result.fault_injection.path}</dd></div>
          <div><dt>模拟类型</dt><dd>{result.fault_injection.effect === 'offline' ? '请求断网' : 'HTTP 503'}</dd></div>
          <div><dt>自动解除</dt><dd>{result.fault_injection.seconds} 秒</dd></div>
          <div><dt>命中次数</dt><dd>{result.fault_injection.hits}</dd></div></dl>
      </section>}
      {result && current.task.kind !== 'api' && current.task.domain !== 'reliability' && result.case_id == null && <section className="panel">
        <div className="panel-heading"><h3>{current.task.domain === 'web' || current.task.domain === 'fault' ? 'Web UI 执行步骤' : current.task.domain === 'erp'
          ? '对账执行步骤' : current.task.domain === 'industrial' ? '仿真执行步骤'
            : current.task.domain === 'performance' ? '性能采样步骤' : current.task.kind === 'suite' ? '套件用例步骤' : '混编步骤'}</h3>
          <div className="actions">{result.artifacts?.map(artifact =>
            <a className="button secondary" key={artifact.name} href={host.artifactUrl(projectId, current.task.id, artifact.name)} download>
              {artifact.name.endsWith('trace.zip') ? '下载 Trace' : artifact.name.endsWith('-diff.png') ? '下载视觉差异'
                : artifact.name.endsWith('-current.png') ? '下载当前截图' : artifact.name.endsWith('.webm') ? '下载失败视频'
                  : artifact.name.endsWith('completed.png') ? '下载完成截图' : '下载截图'}
            </a>)}</div>
        </div>
        {result.error && <Notice text={result.error} error />}
        {(result.data_row || result.browser_target) && <div className="run-summary">
          {result.data_row && <span>数据行 <strong>{result.data_row}{result.data_scenario && ' · ' + result.data_scenario}</strong></span>}
          {result.browser_target && <span>浏览器 <strong>{result.browser_target.browser} · {result.browser_target.width}×{result.browser_target.height}</strong></span>}
        </div>}
        <div className="table-scroll"><table><thead><tr><th>步骤</th><th>类型</th>{current.task.domain === 'web' && <th>使用数据</th>}<th>结果</th><th>耗时</th></tr></thead><tbody>
          {result.steps?.map((step, index) => <tr key={index} className={pickedStep === index ? 'highlight' : ''}>
            <td><button className="button quiet" onClick={() => setPickedStep(index)}>{step.name}</button></td>
            <td>{step.action ? uiActions[step.action] ?? step.action : step.kind.toUpperCase()}</td>
            {current.task.domain === 'web' && <td className="report-step-input">{step.input_hidden ? <span className="subtle">已隐藏</span>
              : step.input_value === undefined ? '—' : <code>{step.input_value === '' ? '空字符串' : step.input_value}</code>}</td>}
            <td><span className={'badge ' + resultBadge(step.status).color}>{resultBadge(step.status).label}</span></td>
            <td>{step.elapsed_ms === undefined ? '—' : step.elapsed_ms + ' ms'}</td>
          </tr>)}
        </tbody></table></div>
        {result.steps?.[pickedStep] && <StepEvidence value={result.steps[pickedStep]} />}
      </section>}
      {result && current.task.domain === 'web' && <section className="panel">
        <div className="panel-heading"><h3>UI 截图</h3></div>
        {result.artifacts?.some(artifact => artifact.content_type === 'image/png') ?
          <div className="report-screenshots">{result.artifacts.filter(artifact => artifact.content_type === 'image/png').map(artifact =>
            <ReportScreenshot key={artifact.name} url={host.artifactUrl(projectId, current.task.id, artifact.name)} name={artifact.name} />)}</div>
          : <p className="subtle report-rate-note">这次执行没有保存截图。</p>}
      </section>}
      {result && (current.task.kind === 'api' || result.case_id != null) && <section className="panel">
        <div className="panel-heading"><h3>执行详情</h3></div>
        {result.error && <Notice text={result.error} error />}
        <div className="tabbar">
          {([['assertions', '断言'], ['request', '请求'], ['response', '响应']] as const).map(([key, text]) =>
            <button key={key} className={tab === key ? 'active' : ''} onClick={() => setTab(key)}>{text}</button>)}
        </div>
        {tab === 'assertions' ? <Checks checks={result.assertions ?? []} /> : <JsonView value={tab === 'request' ? result.request : { headers: result.response_headers, body: result.response_body }} />}
      </section>}
    </div>
  </>
}

function ReportScreenshot({ url, name }: { url: string; name: string }) {
  const [unavailable, setUnavailable] = useState(false)
  const caption = name.endsWith('completed.png') ? '执行完成' : name.endsWith('failure.png') ? '失败现场' : name
  return <figure className="report-screenshot">
    {unavailable ? <p className="subtle">截图文件无法读取。</p> : <img src={url + '?preview=1'} alt={caption} loading="lazy" onError={() => setUnavailable(true)} />}
    <figcaption><span>{caption}</span><a className="table-link" href={url} download>下载原图</a></figcaption>
  </figure>
}

function StepEvidence({ value }: { value: StepResult }) {
  const fields: [string, React.ReactNode][] = []
  if (value.target_path) fields.push(['目标页面', value.target_path])
  if (value.page_path) fields.push(['到达页面', value.page_path])
  if (value.locator) fields.push(['操作对象', value.locator.name || value.locator.value])
  if (value.input_hidden) fields.push(['使用数据', '已隐藏敏感输入或变量'])
  else if (value.input_value !== undefined) fields.push(['使用数据', value.input_value === '' ? '空字符串' : <code>{value.input_value}</code>])
  else if (value.status === 'passed' && (value.action === 'fill' || value.action === 'select')) fields.push(['使用数据', '这次执行未记录输入值'])
  if (value.expected !== undefined) fields.push(['期望值', value.expected === null ? '空值' : JSON.stringify(value.expected)])
  if (value.actual !== undefined) fields.push(['实际值', value.actual === null ? '空值' : JSON.stringify(value.actual)])
  if (value.difference !== undefined) fields.push(['差额', value.difference])
  if (value.tolerance !== undefined) fields.push(['允许差额', value.tolerance])
  if (value.observations) fields.push(['实测 P95', value.p95_ms === null ? '无响应' : value.p95_ms + ' ms'],
    ['P95 门槛', value.max_p95_ms + ' ms'], ['采样次数', value.observations.length])
  if (value.performance) {
    const stats = value.performance
    fields.push(['执行引擎', value.engine], ['P50', stats.p50_ms.toFixed(2) + ' ms'],
      ['P99 / 门槛', stats.p99_ms.toFixed(2) + ' / ' + stats.max_p99_ms + ' ms'],
      ['错误率 / 门槛', stats.error_percent.toFixed(2) + '% / ' + stats.max_error_percent + '%'],
      ['每秒请求', stats.requests_per_second.toFixed(2)])
  }
  if (value.issues) fields.push(['无障碍问题', value.issues.length])
  return <>
    {value.message && <Notice text={value.message} error={value.status !== 'passed'} />}
    {!!fields.length && <dl className="step-facts">{fields.map(([label, content]) =>
      <div key={label}><dt>{label}</dt><dd>{content}</dd></div>)}</dl>}
    {!!value.performance?.stages?.length && <div className="table-scroll"><table aria-label="阶梯负载结果">
      <thead><tr><th>并发用户</th><th>秒数</th><th>请求数</th><th>P95</th><th>P99</th><th>错误率</th></tr></thead>
      <tbody>{value.performance.stages.map(stage => <tr key={stage.vus}><td>{stage.vus}</td><td>{stage.duration}</td>
        <td>{stage.requests}</td><td>{stage.p95_ms.toFixed(2)} ms</td><td>{stage.p99_ms.toFixed(2)} ms</td>
        <td>{stage.error_percent.toFixed(2)}%</td></tr>)}</tbody>
    </table></div>}
    {value.frames && <div className="table-scroll"><table>
      <thead><tr><th>时间（毫秒）</th><th>实际状态</th><th>预期状态</th></tr></thead>
      <tbody>{value.frames.map(frame => <tr key={frame.at_ms}><td>{frame.at_ms}</td>
        <td>{frame.enabled ? '启用' : '停用'}</td><td>{frame.expected ? '启用' : '停用'}</td></tr>)}</tbody>
    </table></div>}
    {value.issues?.map((issue, index) => <div className="coverage-details" key={index}>{issue.rule} · {issue.element}</div>)}
    <details className="coverage-details"><summary>原始证据</summary><JsonView value={value} /></details>
  </>
}
