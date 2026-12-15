import { useEffect, useRef, useState, type ReactNode } from 'react'
import { api, errorMessage, pretty, writesData, type Assertion, type Draft, type Endpoint, type Environment, type JsonObject, type Request, type Response } from './api'
import { Modal } from './Modal'
import { Checks, Icon, JsonInput, JsonView, Method, Notice } from './components'
import { VariableDrawer } from './VariableDrawer'

type RequestTab = 'parameters' | 'headers' | 'body' | 'assertions'
type ResponseTab = 'body' | 'headers' | 'assertions'

const requestTabs: [RequestTab, string][] = [['parameters', '参数'], ['headers', '请求头'], ['body', '请求体'], ['assertions', '断言']]
const responseTabs: [ResponseTab, string][] = [['body', '响应体'], ['headers', '响应头'], ['assertions', '断言']]

function parse(text: string, label: string) {
  try { return JSON.parse(text) }
  catch { throw new Error(label + '中的 JSON 格式有误。') }
}

function endpointGroup(item: Endpoint) {
  const tag = item.module?.trim()
  if (tag && !['未分组', '未分类', 'default'].includes(tag.toLowerCase())) return tag
  const segments = item.path.split('/').filter(Boolean)
  while (segments.length && /^(?:api|v\d+(?:\.\d+)*)$/i.test(segments[0])) segments.shift()
  return segments.length > 1 && !segments[0].startsWith('{') ? '/' + segments[0] : '未分组'
}

export function RequestPanel({ projectId, endpoints, environment, templates, initialEndpoint, importAction, refresh }: {
  projectId: number
  endpoints: Endpoint[]
  environment?: Environment
  templates: string[]
  initialEndpoint?: number
  importAction: ReactNode
  refresh: () => Promise<void>
}) {
  const [endpointId, setEndpointId] = useState(initialEndpoint)
  const [variablesOpen, setVariablesOpen] = useState(false)
  const [search, setSearch] = useState('')
  const [expanded, setExpanded] = useState(new Map<string, boolean>())
  const [searchExpanded, setSearchExpanded] = useState(new Map<string, boolean>())
  const query = search.trim().toLowerCase()
  const groups = new Map<string, { total: number; matches: Endpoint[] }>()
  for (const item of endpoints) {
    const group = endpointGroup(item)
    const bucket = groups.get(group) ?? { total: 0, matches: [] }
    bucket.total++
    if ([item.method, item.path, item.summary, group].join(' ').toLowerCase().includes(query)) bucket.matches.push(item)
    groups.set(group, bucket)
  }
  const filtered = [...groups.entries()].filter(([, group]) => group.matches.length > 0)
  const matchedCount = filtered.reduce((total, [, group]) => total + group.matches.length, 0)
  const endpoint = endpoints.find(item => item.id === endpointId)
  return <div className={'interface-workspace' + (endpoint ? ' has-endpoint' : '')}>
    <section className={'panel interface-directory' + (endpoints.length ? '' : ' directory-empty')}>
    <header className="directory-heading">
      <div className="directory-title">
        <h3>接口目录</h3>
        {!!endpoints.length && <p>{groups.size} 个模块 · {endpoints.length} 个接口{query && ` · 匹配 ${matchedCount} 个`}</p>}
      </div>
      {endpoints.length ? <label className="search directory-search">
        <Icon name="search" size={16} />
        <input type="search" placeholder="搜索模块、接口或路径" aria-label="搜索接口" value={search} onChange={event => {
          setSearch(event.target.value); setSearchExpanded(new Map())
        }} />
      </label> : <div className="directory-intro">
        <span className="directory-intro-icon" aria-hidden="true"><Icon name="folder" size={24} /></span>
        <div><h3>还没有接口</h3><p>导入 OpenAPI 的 JSON 或 YAML 文件，按模块查看和调试接口。</p></div>
      </div>}
      <div className="directory-import">{importAction}
        <button type="button" className="button secondary" onClick={() => setVariablesOpen(true)}>环境变量</button>
      </div>
    </header>
    {filtered.length ? <ul className="endpoint-tree" aria-label="接口模块">{filtered.map(([name, group], index) => {
      const open = query ? searchExpanded.get(name) ?? true : expanded.get(name) ?? (endpoint ? endpointGroup(endpoint) === name : index === 0)
      const groupId = 'endpoint-module-' + projectId + '-' + index
      return <li className="endpoint-branch" key={name}>
        <button type="button" className="endpoint-folder" aria-expanded={open} aria-controls={groupId}
          onClick={() => (query ? setSearchExpanded : setExpanded)(previous => new Map(previous).set(name, !open))}>
          <Icon name="chevron" size={14} /><Icon name="folder" size={17} />
          <strong>{name}</strong><span className="badge slate">{query ? `${group.matches.length} / ${group.total}` : group.total}</span>
        </button>
        <ul className="endpoint-leaves" id={groupId} hidden={!open}>{open && group.matches.map(item => <li key={item.id}>
          <button className="endpoint-leaf" type="button" aria-current={item.id === endpoint?.id ? true : undefined} onClick={() => {
            setExpanded(previous => new Map(previous).set(name, true))
            setEndpointId(item.id)
          }}>
            <Method value={item.method} />
            <span className="endpoint-leaf-text"><strong>{item.summary || item.path}</strong>
              {item.summary && <small className="mono">{item.path}</small>}</span>
            <Icon name="chevron" size={14} />
          </button>
        </li>)}</ul>
      </li>
    })}</ul>
      : !!endpoints.length && <div className="directory-no-results">
        <p>没有匹配的接口</p>
        <button type="button" className="button quiet" onClick={() => { setSearch(''); setSearchExpanded(new Map()) }}>清除搜索</button>
      </div>}
    </section>
    {endpoint && <RequestEditor key={endpoint.id} projectId={projectId} route={'/projects/' + projectId + '/endpoints/' + endpoint.id}
      endpoint={endpoint} environment={environment} templates={templates} refresh={refresh}
      back={() => setEndpointId(undefined)} />}
    {variablesOpen && <VariableDrawer projectId={projectId} environment={environment} used={[]}
      close={() => setVariablesOpen(false)} />}
  </div>
}

function RequestEditor({ projectId, route, endpoint, environment, templates, refresh, back }: {
  projectId: number
  route: string
  endpoint: Endpoint
  environment?: Environment
  templates: string[]
  refresh: () => Promise<void>
  back: () => void
}) {
  const [request, setRequest] = useState<Request>()
  const [query, setQuery] = useState('{}')
  const [pathValues, setPathValues] = useState('{}')
  const [headers, setHeaders] = useState('{}')
  const [body, setBody] = useState('null')
  const [expectedStatus, setExpectedStatus] = useState('200')
  const [assertionPath, setAssertionPath] = useState('')
  const [expectedValue, setExpectedValue] = useState('')
  const [requestTab, setRequestTab] = useState<RequestTab>('parameters')
  const [responseTab, setResponseTab] = useState<ResponseTab>('body')
  const [response, setResponse] = useState<Response>()
  const [template, setTemplate] = useState('')
  const [rows, setRows] = useState<JsonObject[]>([])
  const [dataIndex, setDataIndex] = useState(0)
  const [drafts, setDrafts] = useState<Draft[]>([])
  const [selected, setSelected] = useState<Set<number>>(new Set())
  const [status, setStatus] = useState({ text: '', error: false })
  const [savedId, setSavedId] = useState<number>()
  const [variablesOpen, setVariablesOpen] = useState(false)
  const [draftName, setDraftName] = useState<string>()
  const [busy, setBusy] = useState('')
  const [bodyKeys, setBodyKeys] = useState<string[]>([])
  const loadedRoute = useRef<string | undefined>(undefined)
  const responseBody = response?.body
  const businessFailure = responseBody && typeof responseBody === 'object' && !Array.isArray(responseBody)
    && (responseBody.isSuccess === false || responseBody.success === false)

  function load(value: Request) {
    setRequest(value)
    setQuery(pretty(value.query))
    setPathValues(pretty(value.path_parameters))
    setHeaders(pretty(value.headers))
    setBody(pretty(value.body))
  }

  useEffect(() => {
    if (loadedRoute.current === route) return
    const controller = new AbortController()
    api<{ request: Request; assertions: Assertion[] }>(route, undefined, controller.signal).then(({ request, assertions }) => {
      if (controller.signal.aborted) return
      loadedRoute.current = route
      load(request)
      if (request.body && typeof request.body === 'object' && !Array.isArray(request.body)) {
        setBodyKeys(Object.keys(request.body).filter(key => !(key in request.query)))
      }
      if (request.content_type && !Object.keys(request.query).length && !request.path.includes('{')) setRequestTab('body')
      const statusRule = assertions.find(rule => rule.type === 'status_code')
      if (statusRule) setExpectedStatus(String(statusRule.expected))
    }).catch(error => {
      if (!controller.signal.aborted) setStatus({ text: errorMessage(error), error: true })
    })
    return () => controller.abort()
  }, [route])

  function fields(): Request {
    if (!request) throw new Error('接口尚未加载。')
    return { ...request, query: parse(query, '查询参数'), headers: parse(headers, '请求头'),
      path_parameters: parse(pathValues, '路径参数'), body: parse(body, '请求体') }
  }

  function assertions(): Assertion[] {
    const checks: Assertion[] = []
    if (expectedStatus) {
      const codes = expectedStatus.split(',').map(Number)
      checks.push({ type: 'status_code', expected: codes.length === 1 ? codes[0] : codes, operator: codes.length === 1 ? 'equals' : 'in' })
    }
    if (assertionPath || expectedValue) {
      if (!assertionPath || !expectedValue) throw new Error('请同时填写 JSON 字段路径和期望值。')
      let value = expectedValue
      try { value = JSON.parse(expectedValue) } catch { /* 未加引号时按文本匹配。 */ }
      checks.push({ type: 'json_path', path: assertionPath, expected: value })
    }
    return checks
  }

  async function perform(label: string, action: () => Promise<void>) {
    setBusy(label)
    setStatus({ text: '', error: false })
    try { await action() }
    catch (error) { setStatus({ text: errorMessage(error), error: true }) }
    finally { setBusy('') }
  }

  async function authorize() {
    if (!environment?.name || !environment.base_url) return
    void perform('authorize', async () => {
      await api('/projects/' + projectId + '/environment', {
        name: environment.name, base_url: environment.base_url, ui_base_url: environment.ui_base_url ?? '',
        authorized: true,
      })
      await refresh()
      setStatus({ text: '已确认该测试环境，系统会自动完成登录与鉴权，直接发送请求即可。', error: false })
    })
  }

  function send() {
    if (!environment?.authorized || !environment.base_url || busy) return
    try {
      const request = fields()
      if (bodyKeys.some(key => Object.hasOwn(request.query, key))) {
        setRequestTab('parameters')
        setStatus({ text: '查询参数含有请求体字段。请将这些字段移到请求体后再发送。', error: true })
        return
      }
      const submission = { environment: environment.name, request, assertions: assertions(),
        auth_mode: 'auto', allow_write: writesData(endpoint.method) }
      void perform('send', async () => {
        setResponse(undefined)
        const result = await api<Response>(route + '/send', submission)
        setResponse(result)
        setResponseTab(result.assertions.some(check => !check.passed) ? 'assertions' : 'body')
      })
    } catch (error) { setStatus({ text: errorMessage(error), error: true }) }
  }

  function moveBodyFields() {
    try {
      const request = fields()
      if (request.body !== null && (typeof request.body !== 'object' || Array.isArray(request.body))) {
        throw new Error('请先将请求体修改为 JSON 对象。')
      }
      const remaining = { ...request.query }
      const nextBody = { ...request.body }
      for (const key of bodyKeys) if (Object.hasOwn(remaining, key)) {
        nextBody[key] = remaining[key]
        delete remaining[key]
      }
      setBody(pretty(nextBody)); setQuery(pretty(remaining)); setRequestTab('body')
      setStatus({ text: '已将匹配的字段移到请求体，请核对后发送。', error: false })
    } catch (error) { setStatus({ text: errorMessage(error), error: true }) }
  }

  function prepare() {
    if (!environment || !template) return
    void perform('prepare', async () => {
      const result = await api<{ rows: JsonObject[] }>(route + '/prepare', { environment: environment.name, template })
      setRows(result.rows)
      setDataIndex(0)
      setStatus({ text: '已准备 ' + result.rows.length + ' 行数据。请选择要应用的一行。', error: false })
    })
  }

  function preview(useData: boolean) {
    void perform('preview', async () => {
      const payload = { request: fields(), ...(useData ? { data: rows[dataIndex] } : {}) }
      const result = await api<{ cases: Draft[] }>(route + '/trials', payload)
      if (useData && result.cases[0]) load(result.cases[0].request)
      setDrafts(result.cases)
      setSelected(new Set(result.cases.length ? [0] : []))
    })
  }

  function save(cases: () => Draft[]) {
    void perform('save', async () => {
      const result = await api<{ saved: number; duplicates: number; ids: number[] }>(route + '/save', { cases: cases() })
      setSavedId(result.ids.length === 1 ? result.ids[0] : undefined)
      setDraftName(undefined)
      setStatus({ text: '已保存 ' + result.saved + ' 条草稿' + (result.duplicates ? '，跳过 ' + result.duplicates + ' 条重复用例。' : '。'), error: false })
    })
  }

  function applyDraft(draft: Draft) {
    load(draft.request)
    const statusRule = draft.assertions.find(rule => rule.type === 'status_code')
    const jsonRule = draft.assertions.find(rule => rule.type === 'json_path')
    setExpectedStatus(statusRule ? String(statusRule.expected) : '')
    setAssertionPath(jsonRule?.path ?? '')
    setExpectedValue(jsonRule ? pretty(jsonRule.expected) : '')
    setResponse(undefined)
  }

  const referencedVariables = [...new Set([query, headers, body, pathValues].join(' ')
    .match(/\$\{[A-Za-z_][A-Za-z0-9_]*\}/g) ?? [])].map(item => item.slice(2, -1))
  const websocketOnly = endpoint.websocket === true
  return <div className="request-content">
    {draftName !== undefined && <Modal title="保存为接口用例" busy={!!busy} close={() => setDraftName(undefined)}>
      <form className="environment-form" onSubmit={event => {
        event.preventDefault()
        save(() => [{ name: draftName.trim(), request: fields(), assertions: assertions() }])
      }}>
        <label className="field">用例名称<input autoFocus required maxLength={120} value={draftName} onChange={event => setDraftName(event.target.value)} /></label>
        <Notice text={status.error ? status.text : ''} error />
        <div className="modal-form-footer"><button type="button" className="button secondary" disabled={!!busy} onClick={() => setDraftName(undefined)}>取消</button>
          <button className="button primary" disabled={!!busy || !draftName.trim()}>保存用例</button></div>
      </form>
    </Modal>}
    <section className="panel request-console-pane">
      <header className="request-console-header" aria-label="接口调试操作">
        <div className="console-hero-line">
          <button type="button" className="button quiet request-back" title="返回接口目录" onClick={back}><Icon name="chevron" size={14} />接口目录</button>
          <div className="console-hero-title">
            <h3>{endpoint.summary || endpoint.path}</h3>
            <span className="console-crumb">{endpointGroup(endpoint)}</span>
          </div>
          <div className="console-hero-command">
          <div className="request-console-path">
            <Method value={endpoint.method} />
            <code className="mono">{endpoint.path}</code>
            <button type="button" className="button quiet console-copy" title="复制接口路径"
              onClick={() => void navigator.clipboard.writeText(endpoint.path)}><Icon name="copy" size={13} /></button>
          </div>
          <div className="actions console-hero-actions">
            {savedId && <a className="button quiet" href={'#api-case-edit?project=' + projectId + '&case=' + savedId}>打开用例编辑</a>}
            <button type="button" className="button secondary" disabled={!request || !!busy} onClick={() => {
              setStatus({ text: '', error: false }); setDraftName(endpoint.summary || endpoint.path)
            }}>保存为用例</button>
            <button type="button" className="button primary" disabled={!request || !environment?.authorized || !environment.base_url || !!busy}
              onClick={send}><Icon name="play" size={16} />{busy === 'send' ? '发送中…' : '发送请求'}</button>
          </div>
          </div>
        </div>
        <div className="console-hero-meta">
          <span>API 地址 <code className="mono">{environment?.base_url || '未配置'}</code></span>
          <span className="meta-divider" aria-hidden="true">·</span>
          <span className={'auth-state ' + (environment?.authorized ? 'is-ready' : 'is-pending')}
            title="系统自动识别登录接口并完成鉴权，无需手工先调登录">
            自动鉴权 {environment?.authorized ? '已启用' : '待确认'}
          </span>
          {!environment?.authorized && <button type="button" className="button quiet" disabled={!!busy || !environment?.base_url}
            onClick={() => void authorize()}>确认授权</button>}
        </div>
        {websocketOnly && <p className="console-inline-notice"><Icon name="request" size={14} />
          WebSocket 101 升级接口，普通 HTTP 调试会返回 400；请在「全链路混编」或 WebSocket 客户端验证。</p>}
        {!environment?.base_url && <Notice text="请先在运行环境中配置 API 测试地址。" />}
        <Notice text={status.text} error={status.error} />
      </header>
        <div className="panel-heading"><h3>请求</h3><button className="button quiet" disabled={!request || !!busy} onClick={() => preview(false)}>生成试跑数据</button></div>
        <div className="console-tabs" role="group" aria-label="请求内容">
          {requestTabs.map(([key, label]) => <button key={key} type="button" aria-pressed={requestTab === key} onClick={() => setRequestTab(key)}>{label}</button>)}
        </div>
        <div className="editor-content">
          {requestTab === 'parameters' && <>
            <JsonInput label="查询参数" value={query} onChange={setQuery} />
            {!!bodyKeys.length && <div className="request-body-guide">
              <span className="subtle">请求体字段为 {bodyKeys.join('、')}。</span>
              <button type="button" className="button quiet" onClick={moveBodyFields}>将匹配字段移到请求体</button>
            </div>}
            {request?.path.includes('{') && <JsonInput label="路径参数" value={pathValues} onChange={setPathValues} />}
          </>}
          {requestTab === 'headers' && <JsonInput label="请求头" value={headers} onChange={setHeaders} />}
          {requestTab === 'body' && <>
            <label className="field">内容类型<input value={request?.content_type ?? ''} onChange={event => setRequest(current => current ? { ...current, content_type: event.target.value } : current)} /></label>
            <JsonInput label="请求体" value={body} onChange={setBody} />
          </>}
          {requestTab === 'assertions' && <>
            <label className="field">期望 HTTP 状态码<input value={expectedStatus} onChange={event => setExpectedStatus(event.target.value)} placeholder="200，多个状态码用逗号分隔" /></label>
            <label className="field">JSON 字段路径<input value={assertionPath} onChange={event => setAssertionPath(event.target.value)} placeholder="$.data.status" /></label>
            <label className="field">字段期望值<input value={expectedValue} onChange={event => setExpectedValue(event.target.value)} /></label>
          </>}
        </div>
        {templates.length > 0 && <div className="template-tools">
          <select aria-label="项目数据模板" value={template} onChange={event => { setTemplate(event.target.value); setRows([]) }}>
            <option value="">选择项目数据模板</option>{templates.map(name => <option key={name}>{name}</option>)}
          </select>
          <button className="button secondary" disabled={!template || !environment?.authorized || !!busy} onClick={prepare}>准备数据</button>
          {rows.length > 0 && <>
            <select aria-label="数据行" value={dataIndex} onChange={event => setDataIndex(Number(event.target.value))}>
              {rows.map((row, index) => <option value={index} key={index}>{String(row.data_id || '第 ' + (index + 1) + ' 行')}</option>)}
            </select>
            <button className="button secondary" disabled={!!busy} onClick={() => preview(true)}>应用数据</button>
          </>}
        </div>}
      </section>
      <section className="panel request-console-pane" aria-busy={busy === 'send'}>
        <div className="panel-heading"><h3>响应</h3>{response && <div className="response-metrics">
          <span className={'badge ' + (response.status_code < 400 ? 'green' : 'red')}>HTTP {response.status_code}</span>
          {businessFailure && <span className="badge red">业务失败{typeof responseBody.code === 'number' || typeof responseBody.code === 'string' ? ' · ' + responseBody.code : ''}</span>}
          <span className="subtle">{response.elapsed_ms} ms</span>
        </div>}</div>
        <div className="console-tabs" role="group" aria-label="响应内容">
          {responseTabs.map(([key, label]) => <button key={key} type="button" aria-pressed={responseTab === key} onClick={() => setResponseTab(key)}>{label}{key === 'assertions' && response ? ' ' + response.assertions.length : ''}</button>)}
        </div>
        {!response ? <p className="request-response-empty" role="status"><Icon name="history" size={18} />{busy === 'send' ? '正在等待响应' : '等待发送请求'}</p>
          : <div className="request-response-content">{responseTab === 'assertions' ? <Checks checks={response.assertions} /> : <JsonView value={response[responseTab]} />}</div>}
      </section>
    {drafts.length > 0 && <section className="panel">
      <div className="panel-heading"><h3>试跑数据</h3><button className="button secondary" disabled={!selected.size || !!busy} onClick={() => save(() => drafts.filter((_, index) => selected.has(index)))}>保存勾选 ({selected.size})</button></div>
      <div className="table-scroll"><table><thead><tr><th>勾选</th><th>场景</th><th>期望状态</th><th>操作</th></tr></thead><tbody>
        {drafts.map((draft, index) => <tr key={draft.id || draft.name}>
          <td><input aria-label={'勾选 ' + draft.name} type="checkbox" checked={selected.has(index)}
            onChange={event => setSelected(current => {
              const next = new Set(current)
              if (event.target.checked) next.add(index)
              else next.delete(index)
              return next
            })} /></td>
          <td>{draft.name}</td><td className="mono">{String(draft.assertions[0]?.expected ?? '—')}</td>
          <td><button className="button quiet" disabled={!!busy} onClick={() => applyDraft(draft)}>载入请求</button></td>
        </tr>)}
      </tbody></table></div>
    </section>}
  </div>
}
