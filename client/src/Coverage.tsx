import { useEffect, useState, type FormEvent } from 'react'
import { api, errorMessage, pretty } from './api'
import { Empty, Icon, JsonView, MoreItem, MoreMenu, Notice, ViewTabs, useEditorFocus } from './components'
import { Modal } from './Modal'
import { host } from './host'
import { QualityGate } from './QualityGate'
import type { Gate } from './tasks'
import { useUnsavedChanges } from './unsaved'

type Metric = { covered: number; total: number; percent: number | null }
type Attachment = { id: string; name: string; size: number; type: string }
type TraceEntry = { id: string; title: string; owner: string; cases: string[]; description?: string; source?: string;
  kind?: string; attachments?: Attachment[] }
const defectKinds = ['接口', 'UI', '性能', '无障碍', '兼容性', '视觉', '数据', '工业', '混编', '套件', '故障', '可靠性', '功能']
const kindTone = (kind?: string) => ({ 接口: 'blue', UI: 'blue', 性能: 'amber', 无障碍: 'amber', 兼容性: 'amber',
  视觉: 'amber', 数据: 'amber', 工业: 'amber', 混编: 'slate', 套件: 'slate', 故障: 'red', 可靠性: 'red' } as Record<string, string>)[kind ?? ''] ?? 'slate'
/** 与后端一致的自然序取最新版本，避免 V1.10 被 V1.9 覆盖。 */
const latestRelease = (releases: string[]) => releases.slice()
  .sort((left, right) => left.localeCompare(right, 'zh-CN', { numeric: true })).at(-1) ?? ''
const attachmentTypes = 'image/png,image/jpeg,image/gif,image/webp'
const attachmentLimit = 2 * 1024 * 1024
const attachmentMax = 8

function readImage(file: File) {
  return new Promise<string>((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => {
      const result = String(reader.result ?? '')
      const comma = result.indexOf(',')
      if (comma < 0) reject(new Error('无法读取图片内容。'))
      else resolve(result.slice(comma + 1))
    }
    reader.onerror = () => reject(new Error('无法读取图片内容。'))
    reader.readAsDataURL(file)
  })
}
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
  const [catalogRelease, setCatalogRelease] = useState(initialRelease)
  const [catalog, setCatalog] = useState('')
  const [format, setFormat] = useState('cobertura')
  const [report, setReport] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [traceNotice, setTraceNotice] = useState('')
  const [queryText, setQueryText] = useState('')
  const [selected, setSelected] = useState(initialItem)
  const [gaps, setGaps] = useState(false)
  const [kindFilter, setKindFilter] = useState('')
  const [draft, setDraft] = useState<TraceEntry>()
  const [importing, setImporting] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const [document, setDocument] = useState<File>()
  const [caseQuery, setCaseQuery] = useState('')
  const [uploading, setUploading] = useState(false)
  const [previewId, setPreviewId] = useState('')
  const traceMode = mode === 'requirements' || mode === 'defects'
  const label = mode === 'defects' ? '缺陷' : '需求'
  const [entryInput, focusEntry] = useEditorFocus(busy)
  useUnsavedChanges(!!draft)

  useEffect(() => {
    const controller = new AbortController()
    async function load() {
      const base = await api<CoverageResult>(path, undefined, controller.signal)
      const release = initialRelease || (traceMode ? latestRelease(base.releases) : '')
      const data = release ? await api<CoverageResult>(path + '/query', { release }, controller.signal) : base
      if (!controller.signal.aborted) { setResult(data); setRelease(release) }
    }
    void load().catch(err => {
      if (!controller.signal.aborted) setError(errorMessage(err))
    })
    return () => controller.abort()
  }, [path, initialRelease, traceMode])

  /** 切换版本即查询：与需求/缺陷、套件等页面一致，不再单独摆一个「查询」按钮。 */
  async function selectRelease(value: string) {
    setRelease(value)
    setBusy(true)
    setError('')
    try { setResult(await api<CoverageResult>(path + '/query', { release: value })) }
    catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  async function registerCatalog() {
    setBusy(true)
    setError('')
    try {
      let data: Record<string, unknown> = {}
      if (catalog.trim()) {
        data = JSON.parse(catalog)
        if (!data || typeof data !== 'object' || Array.isArray(data)) throw new Error('覆盖目录须为 JSON 对象。')
      }
      const response = await api<CoverageResult>(path, {
        ...data, release: catalogRelease.trim(), ...(report.trim() ? { coverage_report: { format, content: report } } : {}),
      })
      setResult(response)
      setRelease(response.release)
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
    setSelected(''); setDraft(undefined); setDeleting(false); setImporting(false); setDocument(undefined); setError(''); setTraceNotice('')
    setPreviewId(''); setUploading(false)
  }

  async function backfillDefects() {
    setBusy(true)
    setError('')
    setTraceNotice('')
    try {
      const outcome = await api<{ created: number }>(path + '/defects/backfill', {})
      const updated = await api<CoverageResult>(path + '/query', { release: result?.release ?? '' })
      setResult(updated)
      setTraceNotice('已从历史执行录入 ' + outcome.created + ' 条缺陷；重复执行不会重复生成。')
    } catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  async function uploadImages(files: FileList | File[] | null) {
    if (!files || !draft) return
    const picked = Array.from(files)
    if (!picked.length) return
    const room = attachmentMax - (draft.attachments?.length ?? 0)
    if (room <= 0) { setError('每条记录最多附加 ' + attachmentMax + ' 张图片。'); return }
    setUploading(true)
    setError('')
    try {
      for (const file of picked.slice(0, room)) {
        if (!/^image\/(png|jpeg|gif|webp)$/.test(file.type)) throw new Error(file.name + ' 不是支持的图片格式（PNG/JPEG/GIF/WebP）。')
        if (file.size > attachmentLimit) throw new Error(file.name + ' 超过 2 MB。')
        const saved = await api<Attachment>('/projects/' + projectId + '/attachments',
          { name: file.name, type: file.type, content: await readImage(file) })
        setDraft(current => current ? { ...current, attachments: [...(current.attachments ?? []), saved] } : current)
      }
      if (picked.length > room) setError('最多附加 ' + attachmentMax + ' 张图片，多余的图片未上传。')
    } catch (err) { setError(errorMessage(err)) }
    finally { setUploading(false) }
  }

  function removeAttachment(id: string) {
    setDraft(current => current ? { ...current, attachments: (current.attachments ?? []).filter(item => item.id !== id) } : current)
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
      (!kindFilter || (entry.kind ?? '功能') === kindFilter) &&
      (!gaps || !entry.links.length || entry.links.some(link => link.latest?.status !== 'passed')))
    const kinds = [...new Set(entries.map(entry => entry.kind ?? '功能'))]
    return <div className="request-content">
      <section className="panel trace-panel">
        {mode === 'requirements' && <div className="panel-tabbar"><ViewTabs label="需求管理视图" selected={view} options={[
              { value: '', label: '需求列表', href: href + releaseParam },
              { value: 'matrix', label: '追溯矩阵', href: href + '&view=matrix' + releaseParam },
          ]} /></div>}
        <div className="panel-heading trace-toolbar">
          <div className="asset-heading"><h3>{label}列表</h3>{result && <span className="subtle">
            {rows.length === entries.length ? '共 ' + entries.length + ' 条' : rows.length + ' / ' + entries.length + ' 条'}</span>}</div>
          <div className="heading-filters">
            {mode === 'defects' && !!entries.length && <select aria-label="缺陷类型" value={kindFilter}
              onChange={event => setKindFilter(event.target.value)}>
              <option value="">全部类型</option>
              {kinds.map(kind => <option key={kind} value={kind}>{kind}</option>)}
            </select>}
            {!!entries.length && <>
              <label className="search"><input aria-label={'搜索' + label} placeholder="搜索编号、标题或负责人" value={queryText} onChange={event => setQueryText(event.target.value)} /></label>
              <label className="checkbox-label"><input type="checkbox" checked={gaps} onChange={event => setGaps(event.target.checked)} />只看验证缺口</label>
            </>}
          </div>
          <div className="actions">
            <select className="trace-release-picker" aria-label="追溯版本" value={result?.release ?? ''} disabled={!!draft}
              onChange={event => {
                location.hash = href + '&release=' + encodeURIComponent(event.target.value) + (view === 'matrix' ? '&view=matrix' : '')
              }}>
              {!result?.release && <option value="">请选择版本</option>}
              {result?.releases.map(value => <option key={value} value={value}>{value}</option>)}
            </select>
            {mode === 'requirements' && view !== 'matrix' && <button className="button secondary" disabled={!result?.release || !!draft}
              onClick={() => { closeTrace(); setImporting(true) }}>导入需求文档</button>}
            {mode === 'defects' && <button className="button secondary" disabled={!result?.release || busy || !!draft}
              onClick={() => void backfillDefects()}>从历史执行录入</button>}
            {view === 'matrix' && <button className="button secondary" disabled={!result?.release} onClick={exportMatrix}>导出追溯报告</button>}
            {view !== 'matrix' && <button className="button primary" disabled={!result?.release || !!draft} onClick={() => {
              setSelected('')
              setCaseQuery('')
              setDraft({ id: '', title: '', owner: '', cases: [], ...(mode === 'defects' ? { kind: '功能' } : {}) })
              focusEntry()
            }}>新建{label}</button>}
          </div>
        </div>
        {!current && !draft && !importing && <Notice text={error} error />}
        {!current && !draft && <Notice text={traceNotice} />}
        {rows.length ? <div className="table-scroll"><table>
          <thead><tr><th scope="col" className="record-key">编号</th><th scope="col">标题</th>
            {mode === 'defects' && <th scope="col">类型</th>}
            <th>负责人</th><th>关联用例</th><th>最近验证</th><th>操作</th></tr></thead><tbody>
            {rows.map(entry => <tr key={entry.id}>
              <td className="record-key"><span className="mono">{entry.id}</span></td>
              <td><strong>{entry.title}</strong>{(entry.attachments?.length ?? 0) > 0 &&
                <span className="badge slate attachment-count">{entry.attachments?.length} 图</span>}</td>
              {mode === 'defects' && <td><span className={'badge ' + kindTone(entry.kind)}>{entry.kind || '功能'}</span></td>}
              <td>{entry.owner || '未指定'}</td><td>{entry.links.length}</td>
              <td><span className={'badge ' + (isVerified(entry) ? 'green' : 'slate')}>{isVerified(entry) ? '已验证' : entry.links.length ? '待验证' : '未关联'}</span></td>
              <td><div className="actions trace-row-actions">
                <button type="button" className="button quiet" disabled={!!draft} onClick={() => { setPreviewId(''); setError(''); setSelected(entry.id) }}>详情</button>
                <MoreMenu variant="quiet" disabled={!!draft}>
                  <MoreItem onSelect={() => {
                    const { links, ...rest } = entry
                    setPreviewId(''); setCaseQuery(''); setError(''); setSelected(entry.id); setDraft(rest)
                  }}>编辑</MoreItem>
                  <MoreItem danger onSelect={() => { setPreviewId(''); setError(''); setSelected(entry.id); setDeleting(true) }}>删除</MoreItem>
                </MoreMenu>
              </div></td>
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
          {mode === 'defects' && <label className="field">缺陷类型<select required value={draft.kind ?? '功能'}
            onChange={event => setDraft({ ...draft, kind: event.target.value })}>
            {defectKinds.map(kind => <option key={kind} value={kind}>{kind}</option>)}
          </select></label>}
          <label className="field">负责人<input maxLength={200} value={draft.owner} onChange={event => setDraft({ ...draft, owner: event.target.value })} /></label>
          <label className="field">正文<textarea rows={7} maxLength={30000} value={draft.description ?? ''} onChange={event => setDraft({ ...draft, description: event.target.value })} /></label>
          <fieldset className="trace-attachments">
            <legend>截图与附件（已附 {draft.attachments?.length ?? 0} / {attachmentMax} 张）</legend>
            <label className="attachment-drop" onDragOver={event => event.preventDefault()}
              onDrop={event => { event.preventDefault(); void uploadImages(event.dataTransfer.files) }}>
              <input type="file" accept={attachmentTypes} multiple disabled={busy || uploading}
                onChange={event => { void uploadImages(event.target.files); event.target.value = '' }} />
              <Icon name="upload" size={18} />
              <span>{uploading ? '正在上传图片…' : '点击选择或拖拽图片到此，支持 PNG / JPEG / GIF / WebP，单张不超过 2 MB'}</span>
            </label>
            {!!draft.attachments?.length && <div className="attachment-grid">
              {draft.attachments.map(item => <figure className="attachment-item" key={item.id}>
                <button type="button" className="attachment-thumb" onClick={() => setPreviewId(item.id)} title="点击放大">
                  <img src={host.attachmentUrl(projectId, item.id)} alt={item.name} loading="lazy" />
                </button>
                <figcaption title={item.name}>{item.name}</figcaption>
                <button type="button" className="button quiet danger-text" disabled={busy}
                  onClick={() => removeAttachment(item.id)}>移除</button>
              </figure>)}
            </div>}
          </fieldset>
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
          <p className="subtle">{current?.id} / {result?.release} / {current?.owner || '未指定负责人'}
            {mode === 'defects' && <> · <span className={'badge ' + kindTone(current?.kind)}>{current?.kind || '功能'}</span></>}
          </p>
          {current?.source && <p className="subtle">来源：{current.source}</p>}
          {current?.description && <p className="trace-document">{current.description}</p>}
          {previewId ? <div className="attachment-preview">
            <div className="attachment-preview-bar">
              <button type="button" className="button secondary" onClick={() => setPreviewId('')}>返回图片列表</button>
              <span className="subtle">{current?.attachments?.find(item => item.id === previewId)?.name}</span>
            </div>
            <img src={host.attachmentUrl(projectId, previewId)} alt="缺陷截图" />
          </div> : (current?.attachments?.length ?? 0) > 0 && <div className="attachment-grid">
            {current?.attachments?.map(item => <figure className="attachment-item" key={item.id}>
              <button type="button" className="attachment-thumb" onClick={() => setPreviewId(item.id)} title="点击放大">
                <img src={host.attachmentUrl(projectId, item.id)} alt={item.name} loading="lazy" />
              </button>
              <figcaption title={item.name}>{item.name}</figcaption>
            </figure>)}
          </div>}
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

  const traceRows = result ? [
    ...result.requirements.map(item => ({ ...item, kind: '需求' as const })),
    ...result.defects.map(item => ({ ...item, kind: '缺陷' as const })),
  ] : []
  const gapSummary = result ? [
    { label: '未关联需求', count: result.uncovered_requirements.length },
    { label: '未实跑接口', count: result.untested_endpoints.length },
    { label: '未到达页面', count: result.uncovered_pages.length },
    { label: '孤儿用例', count: result.orphan_cases.length },
    { label: '缺陷待回归', count: result.unverified_defects.length },
  ] : []

  return <div className="request-content">
    <section className="panel">
      <div className="panel-tabbar"><ViewTabs label="覆盖与质量视图" selected={view} options={coverageViews} /></div>
      <div className="panel-heading"><div><h3>覆盖率与追溯</h3></div>
        <div className="actions">
          <select className="coverage-release-input" aria-label="发版标识" value={release} disabled={busy}
            onChange={event => void selectRelease(event.target.value)}>
            <option value="">全部执行版本</option>
            {!!release && !result?.releases.includes(release) && <option value={release}>{release}</option>}
            {result?.releases.map(item => <option key={item} value={item}>{item}</option>)}
          </select>
        </div>
      </div>
      <Notice text={error} error />
      {result && <div className="coverage-metrics">
        {([['requirements', '需求关联'], ['api', '接口实跑'], ['pages', '页面到达'], ['code', '代码行']] as const)
          .map(([key, label]) => {
            const metric = result.metrics[key]
            const pct = metric.percent
            return <div key={key} className="coverage-metric-card">
              <div className="coverage-metric-head">
                <span>{label}</span>
                {pct !== null && <span className="coverage-metric-count">{metric.covered}/{metric.total}</span>}
              </div>
              <div className="coverage-metric-value">
                {pct === null ? <span className="badge slate">待登记</span> : <strong>{pct}%</strong>}
              </div>
              <div className="coverage-progress" aria-hidden="true">
                <div className="coverage-progress-fill" style={{ width: (pct ?? 0) + '%' }} />
              </div>
            </div>
          })}
        <div className="coverage-metric-card combined" title="需求 35%、接口 25%、页面与功能 25%、代码 15%">
          <div className="coverage-metric-head">
            <span>综合覆盖率</span>
            <span className="coverage-metric-count">加权</span>
          </div>
          <div className="coverage-metric-value">
            {result.combined_percent === null ? <span className="badge blue">数据待齐</span> : <strong>{result.combined_percent}%</strong>}
          </div>
          <div className="coverage-progress" aria-hidden="true">
            <div className="coverage-progress-fill" style={{ width: (result.combined_percent ?? 0) + '%' }} />
          </div>
        </div>
      </div>}
      <details className="coverage-accordion" onToggle={event => {
        if (event.currentTarget.open) setCatalogRelease(result?.release || release)
      }}>
        <summary>
          <span className="coverage-accordion-title">登记发版目录和代码覆盖报告</span>
          <span className="subtle">JSON 目录 / Cobertura / JaCoCo / Istanbul</span>
        </summary>
        <form className="scenario-fields coverage-catalog-form" onSubmit={(event: FormEvent) => { event.preventDefault(); void registerCatalog() }}>
          <div className="new-project-environment">
            <label className="field">发版标识<input value={catalogRelease} disabled={busy} maxLength={100}
              placeholder="例如 V1.4.0" onChange={event => setCatalogRelease(event.target.value)} /></label>
            <label className="field">代码覆盖格式<select value={format} disabled={busy} onChange={event => setFormat(event.target.value)}>
              <option value="cobertura">Cobertura / coverage.py XML</option><option value="jacoco">JaCoCo XML</option>
              <option value="istanbul">Istanbul coverage-summary.json</option>
            </select></label>
          </div>
          <label className="field">目录（JSON）
            <textarea rows={6} disabled={busy} value={catalog} placeholder={'{"requirements":[{"id":"REQ-1","title":"审批","owner":"测试负责人","cases":["api:1"]}],"pages":[],"defects":[]}'}
              onChange={event => setCatalog(event.target.value)} />
          </label>
          <label className="field">代码覆盖报告文本<textarea rows={4} disabled={busy} value={report}
            onChange={event => setReport(event.target.value)} /></label>
          <div><button className="button primary" disabled={busy || !catalogRelease.trim()}>保存发版目录</button></div>
        </form>
      </details>
    </section>
    {result && <>
      <section className="panel">
        <div className="panel-heading">
          <div><h3>需求和缺陷</h3><span className="subtle">{traceRows.length ? `共 ${traceRows.length} 条追踪记录` : '当前版本暂无追踪记录'}</span></div>
        </div>
        {traceRows.length ? <div className="table-scroll"><table><thead><tr><th>条目</th><th>负责人</th><th>关联用例与最近执行</th></tr></thead>
          <tbody>{traceRows.map(row => <tr key={row.kind + row.id}>
            <td><span className={'badge ' + (row.kind === '需求' ? 'blue' : 'red')}>{row.kind}</span> <span className="mono">{row.id}</span> {row.title}</td>
            <td>{row.owner || <span className="subtle">未指定</span>}</td>
            <td>{row.links.length ? <div className="coverage-links">{row.links.map(link => <div className="coverage-link-item" key={link.id}><span>{link.name}</span>{link.latest &&
              <button className="button quiet" onClick={() => openRun(link.latest!.run_id)}>#{link.latest.run_id} · {link.latest.status}</button>}</div>)}</div> : <span className="subtle">待关联</span>}</td>
          </tr>)}</tbody>
        </table></div> : <div className="coverage-empty">当前版本暂无需求和缺陷记录，可在「需求管理」或上方发版目录中登记。</div>}
        <details className="coverage-accordion coverage-gap-accordion">
          <summary>
            <span className="coverage-accordion-title">覆盖缺口</span>
            <span className="coverage-gap-pills">
              {gapSummary.map(item => <span key={item.label} className={'badge ' + (item.count ? 'slate' : 'green')}>{item.label} {item.count}</span>)}
            </span>
          </summary>
          <div className="coverage-accordion-body">
            <JsonView value={{
              未关联需求: result.uncovered_requirements, 未实跑接口: result.untested_endpoints, 未到达页面: result.uncovered_pages,
              孤儿用例: result.orphan_cases, 缺陷待回归: result.unverified_defects,
            }} />
          </div>
        </details>
      </section>
      <section className="panel">
        <div className="panel-heading">
          <div><h3>失败聚类</h3><span className="subtle">{result.failure_clusters.length ? `共 ${result.failure_clusters.length} 类失败模式` : '暂无失败记录'}</span></div>
        </div>
        {result.failure_clusters.length ? <div className="failure-cluster-list">{result.failure_clusters.map((item, index) =>
          <details key={index} className="coverage-accordion failure-cluster-item">
            <summary>
              <span className="failure-cluster-summary">
                <span className="badge red">{item.kind}</span>
                <span className="badge slate">{item.count} 次</span>
                <span className="failure-cluster-reason">{item.reason}</span>
              </span>
            </summary>
            <div className="failure-cluster-examples">
              {item.examples.map((example, exampleIndex) => <div className="failure-cluster-example" key={exampleIndex}>
                <button className="button quiet" onClick={() => openRun(example.run_id)}>#{example.run_id}</button>
                <span>{example.case} · {example.step}</span>
              </div>)}
            </div>
          </details>)}</div> : <div className="coverage-empty">当前筛选范围内没有失败记录。</div>}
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
