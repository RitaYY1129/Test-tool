import { useEffect, useRef, useState, type FormEvent } from 'react'
import { Modal } from './Modal'
import { api, errorMessage, pretty, type Assertion, type Request } from './api'
import { Empty, Icon, JsonInput, Notice, Pager, useEditorFocus } from './components'
import { useUnsavedChanges } from './unsaved'

const typeLabels = { api: '接口', web: 'UI', mixed: '混编', legacy: '旧版 UI', erp: '数据', performance: '性能', industrial: '联锁仿真' }
// 统一用例库里接口用例动辄上千条，把混编/UI/数据等场景用例排在前面，避免混编用例被挤到末页。
const typeOrder: Record<keyof typeof typeLabels, number> = { mixed: 0, web: 1, erp: 2, performance: 3, industrial: 4, legacy: 5, api: 6 }
type CatalogItem = { id: number | string; name: string; type: keyof typeof typeLabels; detail?: string; status?: string; legacy_project?: string }
const review = { draft: '待审核', confirmed: '已确认', archived: '已归档' }

export function CaseCatalog({ projectId, uiOnly = false, workbench = false }: { projectId: number; uiOnly?: boolean; workbench?: boolean }) {
  const [catalog, setCatalog] = useState<CatalogItem[]>()
  const [query, setQuery] = useState('')
  const [type, setType] = useState('')
  const [page, setPage] = useState(0)
  const [error, setError] = useState('')
  const params = '?project=' + projectId
  const source = catalog?.filter(item => !uiOnly || item.type === 'web' || item.type === 'legacy')
    .sort((left, right) => typeOrder[left.type] - typeOrder[right.type])
  const matching = source?.filter(item => (!type || item.type === type) &&
    [item.name, item.detail].join(' ').toLowerCase().includes(query.trim().toLowerCase())) ?? []
  const pageSize = 20

  useEffect(() => {
    const controller = new AbortController()
    api<{ cases: CatalogItem[] }>('/projects/' + projectId + '/case-catalog', undefined, controller.signal)
      .then(result => { if (!controller.signal.aborted) setCatalog(result.cases) })
      .catch(err => { if (!controller.signal.aborted) setError(errorMessage(err)) })
    return () => controller.abort()
  }, [projectId])

  function editor(item: CatalogItem) {
    const route = { api: 'api-case-edit', web: 'ui-case-edit', mixed: 'scenario-edit', legacy: 'ui-case-edit',
      erp: 'erp', industrial: 'industrial', performance: 'performance' }[item.type]
    return '#' + route + params + (item.type === 'legacy'
      ? '&legacy-project=' + encodeURIComponent(item.legacy_project ?? '') + '&legacy-case=' + encodeURIComponent(item.id)
      : '&case=' + item.id)
  }

  if (workbench) return <section className="panel workbench-overview ui-workbench">
    <div className="ui-workbench-heading"><h3>UI 概览</h3><a className="button primary" href={'#ui-case-edit' + params}><Icon name="plus" size={16} />新建 UI 用例</a></div>
    <Notice text={error} error />
    <div className="project-statistics">
      <a className="panel project-stat" href={'#web' + params}><span className="project-stat-icon"><Icon name="browser" size={18} /></span><span><span className="subtle">当前 UI 用例</span><strong>{catalog ? catalog.filter(item => item.type === 'web').length : '—'}</strong></span><Icon name="chevron" size={15} /></a>
      <a className="panel project-stat" href={'#web' + params}><span className="project-stat-icon"><Icon name="history" size={18} /></span><span><span className="subtle">已关联旧版 UI 用例</span><strong>{catalog ? catalog.filter(item => item.type === 'legacy').length : '—'}</strong></span><Icon name="chevron" size={15} /></a>
    </div>
    <div className="workbench-shortcuts" role="group" aria-label="UI 快捷入口">
      <a className="workbench-shortcut" href={'#ui-case-edit' + params + '&view=path'}><span className="workbench-shortcut-icon"><Icon name="cases" size={19} /></span><span className="workbench-shortcut-text"><strong>填写操作路径</strong></span><Icon name="chevron" size={15} /></a>
      <a className="workbench-shortcut" href={'#ui-case-edit' + params + '&view=recording'}><span className="workbench-shortcut-icon"><Icon name="browser" size={19} /></span><span className="workbench-shortcut-text"><strong>浏览器录制</strong></span><Icon name="chevron" size={15} /></a>
    </div>
  </section>

  return <section className="panel">
    <div className="panel-heading"><div><h3>用例列表</h3><span className="subtle">{source ? matching.length + ' 条用例' : ''}</span></div>
      <div className="heading-filters">
        <label className="search"><Icon name="search" size={16} /><input aria-label="搜索用例库" placeholder="搜索用例名称或路径"
          value={query} onChange={event => { setQuery(event.target.value); setPage(0) }} /></label>
        <select aria-label="用例类型" value={type} onChange={event => { setType(event.target.value); setPage(0) }}>
          <option value="">全部类型</option>{Object.entries(typeLabels).filter(([value]) => !uiOnly || ['web', 'legacy'].includes(value))
            .map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
      </div>
      <div className="actions"><a className="button primary" href={'#' + (uiOnly ? 'ui-case-edit' : 'scenario-edit') + params}>
        <Icon name="plus" size={16} />{uiOnly ? '新建 UI 用例' : '新建混编用例'}</a></div>
    </div>
    <Notice text={error} error />
    {matching.length ? <div className="table-scroll"><table><thead><tr><th>用例</th><th>类型</th><th>接口 / 步骤</th><th>审核状态</th><th>操作</th></tr></thead>
      <tbody>{matching.slice(page * pageSize, (page + 1) * pageSize).map(item => <tr key={editor(item)}>
        <td><a className="table-link" href={editor(item)}>{item.name}</a></td><td>{typeLabels[item.type]}</td>
        <td>{item.detail || '—'}</td><td>{item.status ? review[item.status as keyof typeof review] ?? item.status : '—'}</td>
        <td><div className="actions"><a className="button quiet" href={editor(item)}>{item.type === 'legacy' ? '载入草稿' : '编辑用例'}</a>
          {uiOnly && item.type === 'web' && <a className="button quiet" href={'#ui-case-edit' + params + '&case=' + item.id + '&view=settings'}>采集基线</a>}</div></td>
      </tr>)}</tbody></table></div> : <Empty title={error ? '无法读取用例' : catalog ? '没有匹配的用例' : '正在加载用例…'} />}
    {matching.length > pageSize && <Pager page={page} pageSize={pageSize} total={matching.length} onChange={setPage} />}
  </section>
}

type ApiCase = { name: string; priority: string; request: Request; assertions: Assertion[] }
const blank = { name: '', priority: 'P1', request: { method: 'GET', path: '/', query: {}, headers: {}, path_parameters: {}, body: null,
  content_type: 'application/json' }, assertions: [{ type: 'status_code', expected: 200 }] }
const requestFields = [['path_parameters', '路径参数'], ['query', '查询参数'], ['headers', '请求头'], ['body', '请求体']] as const

export function ApiCaseEditor({ projectId, caseId, onTitle, close }: { projectId: number; caseId?: number; onTitle: (name: string) => void; close: () => void }) {
  const path = '/projects/' + projectId + '/cases' + (caseId ? '/' + caseId : '') + '/editor'
  const [saved, setSaved] = useState<ApiCase>(blank)
  const [draft, setDraft] = useState<ApiCase>(blank)
  const [jsonFields, setJsonFields] = useState(() => formJson(blank))
  const [loading, setLoading] = useState(!!caseId)
  const [busy, setBusy] = useState(false)
  const [nameInput] = useEditorFocus(loading || busy, !caseId)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const loadedPath = useRef<string | undefined>(undefined)
  const initial = formJson(saved)
  useUnsavedChanges(draft !== saved || Object.keys(initial).some(key => initial[key as keyof typeof initial] !== jsonFields[key as keyof typeof initial]))

  function formJson(value: ApiCase) {
    return { path_parameters: pretty(value.request.path_parameters ?? {}), query: pretty(value.request.query ?? {}),
      headers: pretty(value.request.headers ?? {}), body: pretty(value.request.body), assertions: pretty(value.assertions ?? []) }
  }

  useEffect(() => {
    if (!caseId || loadedPath.current === path) return
    const controller = new AbortController()
    api<{ case: ApiCase }>(path, undefined, controller.signal).then(({ case: value }) => {
      if (controller.signal.aborted) return
      loadedPath.current = path
      const record = { ...blank, ...value, request: { ...blank.request, ...value.request } }
      setDraft(record); setSaved(record); setJsonFields(formJson(record)); onTitle(record.name); setLoading(false)
    }).catch(err => { if (!controller.signal.aborted) setError(errorMessage(err)) })
    return () => controller.abort()
  }, [path, caseId, onTitle])

  async function save(event: FormEvent) {
    event.preventDefault()
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const parse = (key: keyof typeof jsonFields, label: string) => {
        try { return JSON.parse(jsonFields[key]) } catch { throw new Error(label + '的 JSON 格式有误。') }
      }
      const request = { ...draft.request, ...Object.fromEntries(requestFields.map(([key, label]) => [key, parse(key, label)])) }
      const record = { ...draft, name: draft.name.trim(), request, assertions: parse('assertions', '断言') }
      const { id } = await api<{ id: number }>(path, { ...record,
        request: caseId && pretty(request) === pretty(saved.request) ? undefined : request,
        assertions: caseId && jsonFields.assertions === initial.assertions ? undefined : record.assertions })
      setSaved(record); setDraft(record); setJsonFields(formJson(record)); onTitle(record.name)
      if (!caseId) location.replace('#api-case-edit?project=' + projectId + '&case=' + id)
      else setNotice('已保存用例，等待重新审核。')
    } catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  return <Modal title={caseId ? '编辑接口用例' : '新建接口用例'} close={close} busy={busy} wide><form className="panel asset-editor" onSubmit={event => void save(event)}>
    <Notice text={error} error /><Notice text={notice} />
    {loading ? <Empty title={error ? '无法加载用例' : '正在加载用例…'} /> : <fieldset className="domain-fields" disabled={busy}>
      <label className="field">用例名称<input ref={nameInput} required maxLength={120} value={draft.name} onChange={event => setDraft({ ...draft, name: event.target.value })} /></label>
      <label className="field">优先级<select value={draft.priority} onChange={event => setDraft({ ...draft, priority: event.target.value })}>
        {['P0', 'P1', 'P2', 'P3'].map(value => <option key={value}>{value}</option>)}
      </select></label>
      <label className="field">请求方法<select value={draft.request.method} onChange={event => setDraft({ ...draft, request: { ...draft.request, method: event.target.value } })}>
        {['GET', 'HEAD', 'OPTIONS', 'POST', 'PUT', 'PATCH', 'DELETE'].map(value => <option key={value}>{value}</option>)}
      </select></label>
      <label className="field">接口路径<input required value={draft.request.path} onChange={event => setDraft({ ...draft, request: { ...draft.request, path: event.target.value } })} /></label>
      <label className="field">内容类型<input required value={draft.request.content_type}
        onChange={event => setDraft({ ...draft, request: { ...draft.request, content_type: event.target.value } })} /></label>
      {requestFields.map(([key, label]) => <JsonInput key={key} label={label} value={jsonFields[key]} onChange={value => setJsonFields({ ...jsonFields, [key]: value })} />)}
      <h3>断言</h3><JsonInput label="断言 JSON" value={jsonFields.assertions} onChange={value => setJsonFields({ ...jsonFields, assertions: value })} />
    </fieldset>}
    <div className="modal-form-footer">
      <a className="button secondary" href={'#cases?project=' + projectId}>返回接口用例</a>
      <button className="button primary" disabled={loading || busy || !draft.name.trim()}>保存用例</button>
    </div>
  </form></Modal>
}
