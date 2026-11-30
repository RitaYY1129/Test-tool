import { useEffect, useState, type FormEvent } from 'react'
import { api, errorMessage, pretty } from './api'
import { Empty, JsonView, Notice, ViewTabs, useEditorFocus } from './components'
import { Modal } from './Modal'
import { QualityGate } from './QualityGate'
import type { Gate } from './tasks'
import { useUnsavedChanges } from './unsaved'

type Metric = { covered: number; total: number; percent: number | null }
type TraceEntry = { id: string; title: string; owner: string; cases: string[]; description?: string; source?: string }
type Trace = TraceEntry & { links: {
  id: string; name: string; latest: { run_id: number; status: string } | null
}[] }
type CoverageResult = {
  release: string
  releases: string[]
  metrics: Record<'requirements' | 'api' | 'pages' | 'code', Metric>
  combined_percent: number | null
  catalog: Record<string, unknown>
  requirements: Trace[]
  defects: Trace[]
  uncovered_requirements: Trace[]
  untested_endpoints: unknown[]
  uncovered_pages: unknown[]
  orphan_cases: unknown[]
  unverified_defects: Trace[]
  available_cases: { id: string; name: string }[]
  failure_clusters: { kind: string; count: number; reason: string; examples: { run_id: number; case: string; step: string }[] }[]
}

export function Coverage({ projectId, openRun, mode, initialRelease, initialItem, view }: {
  projectId: number; openRun: (id: number) => void; mode: 'coverage' | 'requirements' | 'defects'
  initialRelease: string; initialItem: string; view: string
}) {
  const path = '/projects/' + projectId + '/coverage'
  const [result, setResult] = useState<CoverageResult>()
  const [release, setRelease] = useState(initialRelease)
  const [catalog, setCatalog] = useState('')
  const [format, setFormat] = useState('cobertura')
  const [report, setReport] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [queryText, setQueryText] = useState('')
  const [selected, setSelected] = useState(initialItem)
  const [gaps, setGaps] = useState(false)
  const [draft, setDraft] = useState<TraceEntry>()
  const [importing, setImporting] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const [document, setDocument] = useState<File>()
  const [caseQuery, setCaseQuery] = useState('')
  const traceMode = mode === 'requirements' || mode === 'defects'
  const label = mode === 'defects' ? '缺陷' : '需求'
  const [entryInput, focusEntry] = useEditorFocus(busy)
  useUnsavedChanges(!!draft)

  useEffect(() => {
    const controller = new AbortController()
    async function load() {
      const base = await api<CoverageResult>(path, undefined, controller.signal)
      const release = initialRelease || (traceMode ? base.releases.at(-1) ?? '' : '')
      const data = release ? await api<CoverageResult>(path + '/query', { release }, controller.signal) : base
      if (!controller.signal.aborted) { setResult(data); setRelease(release) }
    }
    void load().catch(err => {
      if (!controller.signal.aborted) setError(errorMessage(err))
    })
    return () => controller.abort()
  }, [path, initialRelease, traceMode])

  async function query(save = false) {
    setBusy(true)
    setError('')
    try {
      let data: Record<string, unknown> = {}
      if (save && catalog.trim()) {
        data = JSON.parse(catalog)
        if (!data || typeof data !== 'object' || Array.isArray(data)) throw new Error('覆盖目录须为 JSON 对象。')
      }
      const response = await api<CoverageResult>(save ? path : path + '/query', {
        ...data, release: release.trim(), ...(save && report.trim() ? { coverage_report: { format, content: report } } : {}),
      })
      setResult(response)
      const { requirements = [], pages = [], defects = [] } = response.catalog
      setCatalog(pretty({ requirements, pages, defects }))
      setReport('')
    } catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  async function saveEntry(event: FormEvent) {
    event.preventDefault()
    if (!draft || !result?.release || !traceMode) return
    setBusy(true)
    setError('')
    try {
      const id = draft.id.trim()
      const entry = { ...draft, id }
      const response = await api<CoverageResult>(path + '/' + mode + '/entry', {
        release: result.release, entry, edit: !!selected,
      })
      setResult(response)
      setDraft(undefined)
      setSelected(id)
    } catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  function closeTrace() {
    setSelected(''); setDraft(undefined); setDeleting(false); setImporting(false); setDocument(undefined); setError('')
  }

  async function readDocument(event: FormEvent) {
    event.preventDefault()
    if (!document) return
    setBusy(true)
    setError('')
    try {
      if (document.size > 2 * 1024 * 1024) throw new Error('需求文档最多 2 MB。')
      const bytes = new Uint8Array(await document.arrayBuffer())
      let binary = ''
      for (let index = 0; index < bytes.length; index += 8192) binary += String.fromCharCode(...bytes.subarray(index, index + 8192))
      const entry = await api<Pick<TraceEntry, 'title' | 'description' | 'source'>>(path + '/requirements/document', {
        name: document.name, content: btoa(binary),
      })
      setImporting(false)
      setDocument(undefined)
      setCaseQuery('')
      setDraft({ id: '', owner: '', cases: [], ...entry })
      focusEntry()
    } catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  async function deleteEntry() {
    if (!result?.release || !selected) return
    setBusy(true)
    setError('')
    try {
      setResult(await api<CoverageResult>(path + '/' + mode + '/delete', { release: result.release, id: selected, confirmed: true }))
      closeTrace()
    } catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  function exportMatrix() {
    if (!result?.release) return
    const document = {
      project_id: projectId, release: result.release,
      requirements: result.requirements.map(entry => ({ ...entry, verified: isVerified(entry) })),
      defects: result.defects.map(entry => ({ ...entry, verified: isVerified(entry) })),
      orphan_cases: result.orphan_cases,
    }
    const url = URL.createObjectURL(new Blob([pretty(document)], { type: 'application/json;charset=utf-8' }))
    const link = window.document.createElement('a')
    link.href = url
    link.download = 'testpilot-traceability.json'
    link.click()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  }

  const href = '#' + mode + '?project=' + projectId
  const releaseParam = result?.release ? '&release=' + encodeURIComponent(result.release) : ''
  const coverageViews = [{ value: '', label: '覆盖分析', href }, { value: 'gate', label: '质量门禁', href: href + '&view=gate' }]
  if (mode === 'coverage' && view === 'gate') return <>
    <div className="view-controls"><ViewTabs label="覆盖与质量视图" selected={view} options={coverageViews} /></div>
    <GateConfiguration projectId={projectId} />
  </>

  if (traceMode) {
    const entries = result?.[mode] ?? []
    const current = entries.find(entry => entry.id === selected)
    const key = queryText.trim().toLowerCase()
    const rows = entries.filter(entry => [entry.id, entry.title, entry.owner].join(' ').toLowerCase().includes(key) &&
      (!gaps || !entry.links.length || entry.links.some(link => link.latest?.status !== 'passed')))
    return <div className="request-content">
      <section className="panel trace-panel">
        <div className="panel-heading trace-toolbar">
          {mode === 'requirements' ? <ViewTabs label="需求管理视图" selected={view} options={[
              { value: '', label: '需求列表', href: href + releaseParam },
              { value: 'matrix', label: '追溯矩阵', href: href + '&view=matrix' + releaseParam },
          ]} /> : <h3>{label}列表</h3>}
          <div className="actions">
            {view !== 'matrix' && <button className="button primary" disabled={!result?.release || !!draft} onClick={() => {
              setSelected('')
              setCaseQuery('')
              setDraft({ id: '', title: '', owner: '', cases: [] })
              focusEntry()
            }}>新建{label}</button>}
            {mode === 'requirements' && view !== 'matrix' && <button className="button secondary" disabled={!result?.release || !!draft}
              onClick={() => { closeTrace(); setImporting(true) }}>导入需求文档</button>}
            {view === 'matrix' && <button className="button secondary" disabled={!result?.release} onClick={exportMatrix}>导出追溯报告</button>}
          </div>
        </div>
        {!current && !draft && !importing && <Notice text={error} error />}
        <div className="trace-filters">
          <select aria-label="追溯版本" value={result?.release ?? ''} disabled={!!draft} onChange={event => {
            location.hash = href + '&release=' + encodeURIComponent(event.target.value) + (view === 'matrix' ? '&view=matrix' : '')
          }}>
            {!result?.release && <option value="">请选择版本</option>}
            {result?.releases.map(value => <option key={value} value={value}>{value}</option>)}
          </select>
          {!!entries.length && <>
            <label className="search"><input aria-label={'搜索' + label} placeholder="搜索编号、标题或负责人" value={queryText} onChange={event => setQueryText(event.target.value)} /></label>
            <label className="checkbox-label"><input type="checkbox" checked={gaps} onChange={event => setGaps(event.target.checked)} />只看验证缺口</label>
            <span className="subtle trace-total">{rows.length} 条{label}</span>
          </>}
        </div>
        {rows.length ? <div className="table-scroll"><table>
          <thead><tr><th scope="col" className="record-key">编号</th><th scope="col">标题</th><th>负责人</th><th>关联用例</th><th>最近验证</th><th>操作</th></tr></thead><tbody>
            {rows.map(entry => <tr key={entry.id}>
              <td className="record-key"><span className="mono">{entry.id}</span></td><td><strong>{entry.title}</strong></td><td>{entry.owner || '未指定'}</td><td>{entry.links.length}</td>
              <td><span className={'badge ' + (isVerified(entry) ? 'green' : 'slate')}>{isVerified(entry) ? '已验证' : entry.links.length ? '待验证' : '未关联'}</span></td>
              <td><button className="button quiet" disabled={!!draft} onClick={() => setSelected(entry.id)}>查看详情</button></td>
            </tr>)}
          </tbody>
        </table></div> : <Empty title={!result ? '正在加载追溯数据…' : !result.release ? '先登记一个发布版本' :
          entries.length ? '没有匹配的条目' : '当前版本暂无' + label}>
          {result && !result.release && <a className="table-link" href={'#releases?project=' + projectId}>打开发布版本</a>}
        </Empty>}
      </section>
      {importing && <Modal title="导入需求文档" busy={busy} close={closeTrace}>
        <form className="environment-form" onSubmit={event => void readDocument(event)}>
          <label className="field">需求文档<input type="file" accept=".docx,.md,.txt" required onChange={event => setDocument(event.target.files?.[0])} /></label>
          <p className="subtle">支持 Word（DOCX）、Markdown 和 UTF-8 文本。每个文件生成一条可编辑的需求草稿。</p>
          <Notice text={error} error />
          <div className="modal-form-footer"><button type="button" className="button secondary" disabled={busy} onClick={closeTrace}>取消</button>
            <button className="button primary" disabled={busy || !document}>读取文档</button></div>
        </form>
      </Modal>}
      {(current || draft) && <Modal title={deleting ? '删除' + label : draft ? (current ? '编辑' : '新建') + label : label + '详情'}
        close={closeTrace} busy={busy} wide>
        <Notice text={error} error />
        {deleting ? <div className="environment-form">
          <p>删除「{current?.title}」会移除当前版本中的{label}和追溯关联。</p>
          <div className="modal-form-footer"><button className="button secondary" disabled={busy} onClick={() => setDeleting(false)}>取消</button>
            <button className="button danger" disabled={busy} onClick={() => void deleteEntry()}>确认删除</button></div>
        </div> : draft ? <form className="environment-form" onSubmit={event => void saveEntry(event)}>
          <label className="field">编号<input ref={entryInput} required readOnly={!!current} maxLength={80} value={draft.id} onChange={event => setDraft({ ...draft, id: event.target.value })} /></label>
          <label className="field">标题<input required maxLength={200} value={draft.title} onChange={event => setDraft({ ...draft, title: event.target.value })} /></label>
          <label className="field">负责人<input maxLength={200} value={draft.owner} onChange={event => setDraft({ ...draft, owner: event.target.value })} /></label>
          <label className="field">正文<textarea rows={7} maxLength={30000} value={draft.description ?? ''} onChange={event => setDraft({ ...draft, description: event.target.value })} /></label>
          {draft.source && <p className="subtle">导入自 {draft.source}</p>}
          <fieldset className="trace-cases"><legend>关联用例（已选 {draft.cases.length} 条）</legend>
            {!!result?.available_cases.length && <label className="field">搜索可关联用例<input value={caseQuery}
              onChange={event => setCaseQuery(event.target.value)} /></label>}
            {result?.available_cases.length ? result.available_cases.filter(item => draft.cases.includes(item.id) ||
              item.name.toLowerCase().includes(caseQuery.trim().toLowerCase())).map(item => <label className="checkbox-label" key={item.id}>
              <input type="checkbox" checked={draft.cases.includes(item.id)} onChange={event => {
                setDraft({ ...draft, cases: event.target.checked ? [...draft.cases, item.id] : draft.cases.filter(id => id !== item.id) })
              }} />{item.name}<small className="subtle">{item.id.startsWith('api:') ? '接口' : '场景'}</small>
            </label>) : <p className="subtle">当前项目还没有用例。</p>}
          </fieldset>
          <div className="modal-form-footer"><button type="button" className="button secondary" disabled={busy} onClick={closeTrace}>取消</button>
            <button className="button primary" disabled={busy || !draft.id.trim() || !draft.title.trim()}>保存{label}</button></div>
        </form> : <div className="editor-content">
          <h3>{current?.title}</h3>
          <p className="subtle">{current?.id} / {result?.release} / {current?.owner || '未指定负责人'}</p>
          {current?.source && <p className="subtle">导入自 {current.source}</p>}
          {current?.description && <p className="trace-document">{current.description}</p>}
          {current?.links.length ? current.links.map(link => <div className="trace-link" key={link.id}>{link.name}
            {link.latest ? <button className="button quiet" onClick={() => openRun(link.latest!.run_id)}>
              查看执行 #{link.latest.run_id} · {link.latest.status === 'passed' ? '通过' : link.latest.status}
            </button> : <span className="subtle">该版本暂无执行记录</span>}</div>) : <p>尚未关联用例</p>}
          {current && <div className="modal-form-footer"><button className="button secondary" onClick={() => {
            const { links, ...entry } = current
            setCaseQuery(''); setDraft(entry)
          }}>编辑</button><button className="button danger" onClick={() => setDeleting(true)}>删除</button></div>}
        </div>}
      </Modal>}
    </div>
  }

  return <div className="request-content">
    <section className="panel">
      <div className="panel-heading"><div><h3>覆盖率与追溯</h3>
        <span className="subtle">{result?.release || '全部执行版本'}</span></div>
        <div className="actions">
          <ViewTabs label="覆盖与质量视图" selected={view} options={coverageViews} />
          <input aria-label="发版标识" list="coverage-releases" placeholder="发版标识" value={release}
            disabled={busy} onChange={event => setRelease(event.target.value)} />
          <datalist id="coverage-releases">{result?.releases.map(item => <option key={item} value={item} />)}</datalist>
          <button className="button secondary" disabled={busy} onClick={() => void query()}>查询</button>
        </div>
      </div>
      <Notice text={error} error />
      {result && <div className="run-summary">
        {([['requirements', '需求关联'], ['api', '接口实跑'], ['pages', '页面到达'], ['code', '代码行']] as const)
          .map(([key, label]) => <span key={key}>{label} <strong>{result.metrics[key].percent === null ? '待登记' :
            result.metrics[key].percent + '% (' + result.metrics[key].covered + '/' + result.metrics[key].total + ')'}</strong></span>)}
        <span title="需求 35%、接口 25%、页面与功能 25%、代码 15%">综合覆盖率 <strong>{result.combined_percent === null ? '数据待齐' : result.combined_percent + '%'}</strong></span>
      </div>}
      <details className="coverage-details">
        <summary>登记发版目录和代码覆盖报告</summary>
        <form className="scenario-fields" onSubmit={(event: FormEvent) => { event.preventDefault(); void query(true) }}>
          <label className="field">目录（JSON）
            <textarea rows={8} disabled={busy} value={catalog} placeholder={'{"requirements":[{"id":"REQ-1","title":"审批","owner":"测试负责人","cases":["api:1"]}],"pages":[],"defects":[]}'}
              onChange={event => setCatalog(event.target.value)} />
          </label>
          <label className="field">代码覆盖格式<select value={format} disabled={busy} onChange={event => setFormat(event.target.value)}>
            <option value="cobertura">Cobertura / coverage.py XML</option><option value="jacoco">JaCoCo XML</option>
            <option value="istanbul">Istanbul coverage-summary.json</option>
          </select></label>
          <label className="field">代码覆盖报告文本<textarea rows={4} disabled={busy} value={report}
            onChange={event => setReport(event.target.value)} /></label>
          <div><button className="button primary" disabled={busy || !release.trim()}>保存发版目录</button></div>
        </form>
      </details>
    </section>
    {result && <>
      <section className="panel">
        <div className="panel-heading"><h3>需求和缺陷</h3></div>
        <div className="table-scroll"><table><thead><tr><th>条目</th><th>负责人</th><th>关联用例与最近执行</th></tr></thead>
          <tbody>{[...result.requirements.map(item => ({ ...item, kind: '需求' })),
            ...result.defects.map(item => ({ ...item, kind: '缺陷' }))].map(row => <tr key={row.kind + row.id}>
            <td>{row.kind} · {row.id} {row.title}</td><td>{row.owner || '未指定'}</td>
            <td>{row.links.length ? row.links.map(link => <div key={link.id}>{link.name}{link.latest &&
              <button className="button quiet" onClick={() => openRun(link.latest!.run_id)}>#{link.latest.run_id} · {link.latest.status}</button>}</div>) : '待关联'}</td>
          </tr>)}</tbody>
        </table></div>
        <details className="coverage-details"><summary>覆盖缺口</summary><JsonView value={{
          未关联需求: result.uncovered_requirements, 未实跑接口: result.untested_endpoints, 未到达页面: result.uncovered_pages,
          孤儿用例: result.orphan_cases, 缺陷待回归: result.unverified_defects,
        }} /></details>
      </section>
      <section className="panel"><div className="panel-heading"><h3>失败聚类</h3></div>
        {result.failure_clusters.length ? result.failure_clusters.map((item, index) =>
          <details key={index} className="coverage-details"><summary>{item.kind} · {item.count} 次 {item.reason}</summary>
            {item.examples.map((example, exampleIndex) => <div key={exampleIndex}>
              <button className="button quiet" onClick={() => openRun(example.run_id)}>#{example.run_id}</button>{example.case} · {example.step}
            </div>)}</details>) : <p className="coverage-details subtle">没有失败记录</p>}
      </section>
    </>}
  </div>
}

function isVerified(entry: Trace) {
  return entry.links.length > 0 && entry.links.every(link => link.latest?.status === 'passed')
}

function GateConfiguration({ projectId }: { projectId: number }) {
  const [gate, setGate] = useState<Gate>()
  const [revision, setRevision] = useState(0)
  const [error, setError] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    api<{ policy: { min_pass_rate: number; max_p95_ms: number; max_accessibility_issues?: number;
      reconciliation?: { id: number | null; count: number | null } } }>(
      '/projects/' + projectId + '/quality-gate', undefined, controller.signal).then(({ policy }) => {
      if (controller.signal.aborted) return
      const checks: Gate['checks'] = [
        { metric: 'pass_rate', actual: null, threshold: policy.min_pass_rate, operator: '>=', state: 'pending' },
        { metric: 'p95_ms', actual: null, threshold: policy.max_p95_ms, operator: '<=', state: 'pending' },
      ]
      if (policy.max_accessibility_issues !== undefined) checks.push({
        metric: 'accessibility_issues', actual: null, threshold: policy.max_accessibility_issues, operator: '<=', state: 'pending',
      })
      if (policy.reconciliation) checks.push({ metric: 'reconciliation_differences', actual: policy.reconciliation.count,
        evidence_id: policy.reconciliation.id, threshold: 0, operator: '<=', state: 'pending' })
      setGate({ state: 'pending', http_samples: 0, checks })
      setError('')
    }).catch(err => { if (!controller.signal.aborted) setError(errorMessage(err)) })
    return () => controller.abort()
  }, [projectId, revision])
  return <><Notice text={error} error />{gate ? <QualityGate projectId={projectId} gate={gate} onSaved={() => setRevision(value => value + 1)} policyOnly />
    : !error && <Empty title="正在加载门禁策略…" />}</>
}
