import { useEffect, useId, useRef, useState, type FormEvent } from 'react'
import { Modal } from './Modal'
import { resultStatus, statusLabels } from './status'
import { api, errorMessage, type Environment } from './api'
import { AssetTable, Icon, Notice, useEditorFocus } from './components'
import { host } from './host'
import { submitTask, type BrowserTarget, type ReplayMode } from './tasks'
import { useUnsavedChanges } from './unsaved'
import { LocatorFields, type Locator, type WebElement } from './WebElements'
import { uiActions as actions } from './uiActions'

export type Domain = 'web' | 'erp' | 'industrial' | 'performance'
type Frame = { at_ms: number; signals: Record<string, boolean>; expect_enabled: boolean }
type Step = {
  kind: 'ui' | 'sql' | 'simulation' | 'performance'
  name: string
  action?: string
  path?: string
  locator?: Locator
  element_id?: number
  value?: string
  input_type?: string
  data_variants?: string[]
  data_variant_labels?: string[]
  variable?: string
  key?: string
  max_changed_ratio?: number
  selector?: string
  mask?: string[]
  max_issues?: number
  axe_profile?: 'basic' | 'wcag21aa' | 'wcag22aa'
  query?: string
  params?: unknown[]
  decimal?: { expected: string; tolerance: string }
  equals?: unknown
  row_count?: number
  required_signals?: string[]
  frames?: Frame[]
  request?: { method: string; path: string }
  samples?: number
  max_p95_ms?: number
  k6?: { vus: number; duration: number; p99_ms: number; error_percent: number; mode?: 'constant' | 'stepped' }
}
type Item = { id: number; name: string }
type RecordItem = Item & {
  step_count: number
  latest: { id: number; status: string; environment: string; started_at: string; passed: number | null; total: number } | null
}
type Catalog = { cases: RecordItem[]; databases: Item[] }
type LegacyCatalog = { projects: { id: string; name: string }[]; cases: { id: string; project: string; name: string }[] }
type DraftStep = { key: string; value: Step }
type Recording = { state: string; steps: Step[] }
type EditorView = 'steps' | 'creation' | 'data' | 'settings'
const pathExample = '填写 #username | ${TEST_USERNAME}\n填写 #password | ${TEST_PASSWORD}\n点击 #sign-in\n校验可见 #dashboard'
const initialSteps: Record<Domain, Step> = {
  web: { kind: 'ui', name: '打开页面', action: 'goto', path: '/' },
  erp: { kind: 'sql', name: '核对金额', query: '', params: [], decimal: { expected: '0.00', tolerance: '0.00' } },
  performance: { kind: 'performance', name: '测量接口响应时间', request: { method: 'GET', path: '/health' }, samples: 5, max_p95_ms: 800 },
  industrial: { kind: 'simulation', name: '检查联锁', required_signals: ['ready'], frames: [
    { at_ms: 0, signals: { ready: true }, expect_enabled: true },
    { at_ms: 100, signals: { powered: false }, expect_enabled: false },
    { at_ms: 200, signals: { powered: true }, expect_enabled: false },
  ] },
}
const wrap = (value: Step): DraftStep => ({ key: crypto.randomUUID(), value })

function lastStatus(latest: RecordItem['latest']) {
  if (!latest) return '阻塞'
  if (latest.status === 'completed' && latest.passed !== null && latest.total > 0) return latest.passed > 0 ? '通过' : '失败'
  return statusLabels[resultStatus(latest.status)]
}

export function DomainCases({ domain, projectId, environment, caseId, openRun, editorOnly, entry, legacySource,
  environments = [], refreshEnvironment, selectEnvironment }: {
  domain: Domain; projectId: number; environment?: Environment; caseId?: number; openRun: (id: number) => void
  editorOnly?: boolean; entry?: string; legacySource?: { project: string; case_id: string }
  environments?: Environment[]; refreshEnvironment?: () => Promise<void>; selectEnvironment?: (name: string) => void
}) {
  const route = '/projects/' + projectId + '/' + domain + '-cases'
  const formId = useId()
  const webEditor = domain === 'web'
  const [catalog, setCatalog] = useState<Catalog>({ cases: [], databases: [] })
  const [elements, setElements] = useState<WebElement[]>([])
  const [id, setId] = useState<number>()
  const [editing, setEditing] = useState(Boolean(editorOnly || caseId))
  const [name, setName] = useState('')
  const [steps, setSteps] = useState(() => [wrap(initialSteps[domain])])
  const [dataSelection, setDataSelection] = useState<Record<string, boolean>>({})
  const [editorView, setEditorView] = useState<EditorView>(caseId ? (entry === 'settings' ? 'settings' : 'steps') : 'creation')
  const [expandedStep, setExpandedStep] = useState<string>()
  const [stepFilter, setStepFilter] = useState('')
  const [retainInputs, setRetainInputs] = useState(true)
  const [query, setQuery] = useState('')
  const [loading, setLoading] = useState(true)
  const [working, setWorking] = useState(false)
  const [dirty, setDirty] = useState(false)
  const loadedEditor = useRef<string | undefined>(undefined)
  useUnsavedChanges(dirty)
  const [database, setDatabase] = useState('')
  const [databaseDraft, setDatabaseDraft] = useState<{ name: string; path: string }>()
  const [legacy, setLegacy] = useState<LegacyCatalog>()
  const [legacyProject, setLegacyProject] = useState('')
  const [legacyCase, setLegacyCase] = useState('')
  const [recorded, setRecorded] = useState('')
  const [recordedPath, setRecordedPath] = useState('/')
  const [entryMode, setEntryMode] = useState(entry === 'recording' ? 'recording' : 'path')
  const [startPath, setStartPath] = useState('/')
  const [instructions, setInstructions] = useState('')
  const [liveRecording, setLiveRecording] = useState<Recording>()
  const [browsers, setBrowsers] = useState<BrowserTarget['browser'][]>(['chromium'])
  const [viewports, setViewports] = useState(['1280x720'])
  const [capture, setCapture] = useState(false)
  const [recordVideo, setRecordVideo] = useState(false)
  const [replayMode, setReplayMode] = useState<ReplayMode>('visible')
  const [editingEnvironment, setEditingEnvironment] = useState<Environment>()
  const [confirmRun, setConfirmRun] = useState(false)
  const runDecision = useRef<(approved: boolean) => void>(undefined)
  useEffect(() => () => { runDecision.current?.(false) }, [])
  const [notice, setNotice] = useState({ text: '', error: false })
  const busy = loading || working
  const [nameInput, focusName] = useEditorFocus(busy, Boolean(editorOnly && !caseId))
  const label = domain === 'performance' ? '性能场景' : domain === 'industrial' ? '联锁用例' : domain === 'erp' ? '数据用例' : 'UI 用例'
  const selected = catalog.cases.find(item => item.id === id)
  const matching = catalog.cases.filter(item => item.name.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()))
  const hasVisual = steps.some(({ value }) => value.action === 'visual')
  const dataRows = Math.max(1, ...steps.map(({ value }) => 1 + (value.data_variants?.length ?? 0)))
  const sourceProject = legacySource?.project
  const sourceId = legacySource?.case_id
  const recordingActive = ['starting', 'recording'].includes(liveRecording?.state ?? '')
  const recordingRoute = '/projects/' + projectId + '/web-recording'
  useEffect(() => {
    if (domain !== 'web') return
    const controller = new AbortController()
    const refresh = () => api<Recording>(recordingRoute, undefined, controller.signal)
      .then(result => { if (!controller.signal.aborted) setLiveRecording(result) })
      .catch(() => {})
    void refresh()
    const timer = recordingActive ? window.setInterval(refresh, 1000) : undefined
    return () => { controller.abort(); window.clearInterval(timer) }
  }, [domain, recordingRoute, recordingActive])

  async function allowReplace() {
    return (!dirty && !id) || await host.confirm('生成草稿会替换编辑器中的执行步骤。是否继续？')
  }

  function applyGenerated(values: Step[], defaultName: string, message: string) {
    setSteps(values.map(wrap))
    setDataSelection({})
    setEditorView('steps')
    setExpandedStep(undefined)
    setStepFilter('')
    setName(current => current.trim() ? current : defaultName)
    setDirty(true)
    setNotice({ text: message, error: false })
  }

  function generateFromPath() {
    if (!(environment?.ui_base_url || environment?.base_url) || !startPath.trim() || !instructions.trim()) return
    void perform(async () => {
      if (!await allowReplace()) return
      const result = await api<{ steps: Step[] }>(route + '/from-path', {
        environment: environment.name, path: startPath.trim(), instructions,
      })
      applyGenerated(result.steps, '操作路径用例', '已生成 ' + result.steps.length + ' 步，请核对后保存用例。')
    })
  }

  function applyRecording(result: Recording) {
    if (result.steps.length < 2) {
      setNotice({ text: '本次录制只有起始页面。请操作页面后重新录制。', error: true })
      return
    }
    applyGenerated(result.steps, '浏览器录制用例', '已生成 ' + result.steps.length + ' 步。可在「测试数据」批量生成数据，保存前请核对步骤和结果断言。')
  }

  function controlRecording(action: 'start' | 'stop') {
    void perform(async () => {
      if (action === 'start') {
        const message = dirty || id
          ? '将打开独立测试浏览器。结束后录制草稿会替换当前执行步骤。是否开始？'
          : '将打开独立测试浏览器。是否开始录制？'
        if (!await host.confirm(message)) return
      }
      const result = await api<Recording>(recordingRoute, { action, environment: environment?.name, path: recordedPath.trim(), retain_inputs: retainInputs })
      setLiveRecording(result)
      if (action === 'stop' && result.state === 'finished') applyRecording(result)
    })
  }
  function load(value?: Item & { steps: Step[] }) {
    setId(value?.id)
    setName(value?.name ?? '')
    setSteps((value?.steps ?? [initialSteps[domain]]).map(wrap))
    setDataSelection({})
    setEditorView(value ? 'steps' : 'creation')
    setExpandedStep(undefined)
    setStepFilter('')
    setDirty(false)
    setCapture(false)
  }

  const editorSource = JSON.stringify([route, caseId, sourceProject, sourceId])
  useEffect(() => {
    const controller = new AbortController()
    const detail = caseId ? api<Item & { steps: Step[] }>(route + '/' + caseId, undefined, controller.signal) : undefined
    const legacyDetail = domain === 'web' && sourceProject && sourceId
      ? api<{ name: string; steps: Step[] }>(route + '/legacy', { project: sourceProject, case_id: sourceId, linked: true }, controller.signal) : undefined
    const elementCatalog = domain === 'web' ? api<{ elements: WebElement[] }>('/projects/' + projectId + '/web-elements', undefined, controller.signal) : undefined
    Promise.all([api<Catalog>(route, undefined, controller.signal), detail, elementCatalog, legacyDetail]).then(([list, current, available, imported]) => {
      if (controller.signal.aborted) return
      setCatalog(list)
      setElements(available?.elements ?? [])
      if (loadedEditor.current === editorSource) return
      loadedEditor.current = editorSource
      if (current) load(current)
      else if (imported) {
        applyGenerated(imported.steps, imported.name, '已载入旧版步骤，保存后加入当前项目。')
      }
    }).catch(error => {
      if (!controller.signal.aborted) setNotice({ text: errorMessage(error), error: true })
    }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [route, caseId, domain, projectId, sourceProject, sourceId, editorSource])

  async function perform(action: () => Promise<void>) {
    setWorking(true)
    setNotice({ text: '', error: false })
    try { await action() }
    catch (error) { setNotice({ text: errorMessage(error), error: true }) }
    finally { setWorking(false) }
  }

  async function select(value?: number, duplicate = false) {
    if (dirty && !(await host.confirm('当前修改尚未保存。是否切换用例？'))) return
    const item = value ? await api<Item & { steps: Step[] }>(route + '/' + value) : undefined
    load(item)
    setEditing(true)
    if (!item || duplicate) focusName()
    if (item && duplicate) {
      setId(undefined)
      setName(item.name.slice(0, 116) + ' 副本')
      setDirty(true)
    }
  }

  function update(index: number, value: Step) {
    setSteps(list => list.map((step, position) => position === index ? { ...step, value } : step))
    setDirty(true)
  }

  function setVariants(changes: Map<string, string[]>, labels?: string[]) {
    const existingLabels = steps.find(({ value }) => value.data_variant_labels?.length)?.value.data_variant_labels
    setSteps(current => current.map(step => {
      const variants = changes.get(step.key)
      const nextLabels = labels ?? existingLabels
      return variants ? { ...step, value: { ...step.value, data_variants: variants.length ? variants : undefined,
        data_variant_labels: variants.length && nextLabels?.length === variants.length ? nextLabels : undefined } } : step
    }))
    setDirty(true)
  }

  function move(index: number, direction: -1 | 1) {
    setSteps(current => {
      const next = [...current]
      const other = index + direction
      ;[next[index], next[other]] = [next[other], next[index]]
      return next
    })
    setDirty(true)
  }

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    void perform(async () => {
      const value = steps.map(step => step.value)
      const created = await api<{ id: number }>(id ? route + '/' + id : route, { name, steps: value })
      setCatalog(await api<Catalog>(route))
      setId(created.id)
      setName(name.trim())
      setDirty(false)
      setNotice({ text: '已保存用例。', error: false })
    })
  }

  function run() {
    if (!id || !environment?.authorized || dirty) return
    void perform(async () => {
      const writes = steps.some(({ value }) => ['click', 'fill', 'select', 'press_enter'].includes(value.action ?? ''))
      if (writes) {
        const approved = await new Promise<boolean>(resolve => { runDecision.current = resolve; setConfirmRun(true) })
        if (!approved) return
      }
      const captureBaselines = hasVisual && capture
      if (captureBaselines && !(await host.confirm('本次采集会替换所选浏览器和视口的视觉基线。是否继续？'))) return
      const targets = domain === 'web' ? (replayMode === 'ego' ? ['chromium'] as const : browsers).flatMap(browser => viewports.map(size => {
        const [width, height] = size.split('x').map(Number)
        return { browser, width, height }
      })) : undefined
      const { task_id } = await submitTask(projectId, { kind: 'scenario', scenario_id: id, environment: environment.name,
        allow_write: writes, database_id: domain === 'erp' ? Number(database) : undefined,
        browser_targets: targets, capture_baselines: captureBaselines, replay_mode: webEditor ? replayMode : undefined,
        record_failure_video: webEditor && replayMode !== 'ego' && recordVideo })
      openRun(task_id)
    })
  }

  function settleRun(approved: boolean) {
    setConfirmRun(false)
    runDecision.current?.(approved)
    runDecision.current = undefined
  }

  const legacyImport = domain === 'web' && <div className="domain-import">
        {!legacy ? <button type="button" className="button quiet" disabled={busy} onClick={() => void perform(async () => {
          setLegacy(await api<LegacyCatalog>(route + '/legacy'))
        })}>从旧版导入</button> : <>
          <label className="field">旧版项目<select value={legacyProject} disabled={busy} onChange={event => {
            setLegacyProject(event.target.value); setLegacyCase('')
          }}><option value="">请选择</option>{legacy.projects.map(project => <option key={project.id} value={project.id}>{project.name}</option>)}</select></label>
          <label className="field">旧版用例<select value={legacyCase} disabled={busy || !legacyProject} onChange={event => setLegacyCase(event.target.value)}>
            <option value="">请选择</option>{legacy.cases.filter(item => item.project === legacyProject).map(item =>
              <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
          <div className="actions"><button type="button" className="button secondary" disabled={busy || !legacyCase}
            onClick={() => void perform(async () => {
              if (dirty && !(await host.confirm('当前修改尚未保存。是否导入新草稿？'))) return
              const imported = await api<{ name: string; steps: Step[] }>(route + '/legacy', { project: legacyProject, case_id: legacyCase })
              load()
              setName(imported.name)
              applyGenerated(imported.steps, imported.name, '已载入旧版步骤，保存后加入当前项目。')
            })}>载入为草稿</button>
            <button type="button" className="button quiet" onClick={() => setLegacy(undefined)}>收起</button></div>
        </>}
      </div>

  const list = <AssetTable heading={label + '列表'} createLabel={'新建' + label} statusColumn
    rows={matching.map(item => ({ id: item.id, name: item.name, detail: item.step_count + ' 步', status: lastStatus(item.latest) }))}
    total={catalog.cases.length} loading={loading} busy={working} empty={query.trim() ? '没有匹配的记录' : '当前项目暂无' + label}
    search={{ label: '搜索模块用例', placeholder: '搜索用例名称', value: query, update: setQuery }}
    onCreate={() => void perform(() => select())} onOpen={value => void perform(() => select(value))}>
    {!editing && !editorOnly && <Notice text={notice.text} error={notice.error} />}
  </AssetTable>

  async function closeEditor() {
    if (dirty && !await host.confirm('当前修改尚未保存。是否关闭窗口？')) return
    if (editorOnly || caseId) location.hash = (editorOnly ? 'web' : domain) + '?project=' + projectId
    else { load(); setEditing(false) }
  }

  const controls = <div className="actions editor-toolbar modal-form-footer">
          {selected?.latest && <button type="button" className="button secondary" onClick={() => openRun(selected.latest!.id)}>查看最近执行</button>}
          {!!id && <button type="button" className="button secondary" disabled={busy} onClick={() => void perform(() => select(id, true))}>复制</button>}
          {!!id && <button type="button" className="button secondary" disabled={busy} onClick={() => void perform(async () => {
            if (!(await host.confirm('确定删除这条用例？已有执行记录会保留。'))) return
            await api(route + '/' + id + '/delete', { confirmed: true })
            setCatalog(await api<Catalog>(route))
            load()
            if (!editorOnly) setEditing(false)
            setNotice({ text: '已删除用例。', error: false })
          })}>删除</button>}
          <button type="submit" form={formId} className="button secondary" disabled={busy || !name.trim() || !steps.length}>保存用例</button>
          <button type="button" className="button primary" onClick={run} disabled={busy || !id || dirty || !environment?.authorized
            || (domain === 'erp' && !database) || (webEditor && (!(environment.ui_base_url || environment.base_url) || (!browsers.length && replayMode !== 'ego') || !viewports.length))}>
            <Icon name="play" size={15} />运行用例</button>
        </div>

  return <>{list}{(editing || editorOnly) && <Modal title={(id ? '编辑' : '新建') + label} busy={busy}
    close={() => void perform(closeEditor)} wide>
    <form id={formId} className={'panel asset-editor' + (webEditor ? ' web-case-editor' : '')} onSubmit={save}>
      <Notice text={notice.text} error={notice.error} />
      {!environment?.authorized && <Notice text="运行前请在工作台保存并确认当前项目的测试环境。" />}
      <fieldset className="domain-fields" disabled={busy}>
        <label className="field">用例名称<input ref={nameInput} value={name} maxLength={120} required onChange={event => { setName(event.target.value); setDirty(true) }} /></label>
        {webEditor && <div className="console-tabs editor-views" role="group" aria-label="用例编辑视图">
          {([
            ['steps', '执行步骤（' + steps.length + '）'], ['data', '测试数据（' + dataRows + ' 行）'],
            ['creation', '录制与导入'], ['settings', '运行设置'],
          ] as const).map(([view, title]) => <button key={view} type="button" aria-pressed={editorView === view}
            onClick={() => setEditorView(view)}>{title}</button>)}
        </div>}
        {domain === 'erp' && <><label className="field">项目测试库<select value={database} onChange={event => setDatabase(event.target.value)}>
          <option value="">选择已登记的 SQLite 测试库</option>
          {catalog.databases.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select></label>
          {databaseDraft ? <div className="domain-step">
            <label className="field">测试库名称<input value={databaseDraft.name} maxLength={120}
              onChange={event => setDatabaseDraft({ ...databaseDraft, name: event.target.value })} /></label>
            <label className="field">SQLite 文件路径<input value={databaseDraft.path}
              onChange={event => setDatabaseDraft({ ...databaseDraft, path: event.target.value })} /></label>
            <div className="actions"><button type="button" className="button secondary" disabled={!databaseDraft.name.trim() || !databaseDraft.path.trim()}
              onClick={() => void perform(async () => {
                const { id } = await api<{ id: number }>(route + '/database', databaseDraft)
                setCatalog(await api<Catalog>(route)); setDatabase(String(id)); setDatabaseDraft(undefined)
                setNotice({ text: '已登记项目只读测试库。', error: false })
              })}>登记为只读测试库</button>
              <button type="button" className="button quiet" onClick={() => setDatabaseDraft(undefined)}>取消登记</button></div>
          </div> : <div><button type="button" className="button quiet" onClick={() => setDatabaseDraft({ name: '', path: '' })}>登记 SQLite 测试库</button></div>}
        </>}
        {webEditor && editorView === 'settings' && <>
          <label className="field replay-mode">回放方式<select value={replayMode} onChange={event => setReplayMode(event.target.value as ReplayMode)}>
            <option value="visible">可见窗口（Playwright）</option><option value="background">后台运行（Playwright）</option>
            <option value="ego">ego lite 浏览器</option>
          </select></label>
          {replayMode === 'ego' && <p className="subtle">在 ego lite 的独立任务空间回放，离开授权环境时停止，结束后保留最后一个标签页。视觉、无障碍与失败录像可用 Playwright。</p>}
          {!hasVisual && <p className="subtle">视觉基线来自用例里的「比较截图」步骤。当前用例还没有该步骤，请先到执行步骤中添加，再回来勾选采集。</p>}
          <fieldset className="matrix-controls"><legend>{replayMode === 'ego' ? '窗口尺寸' : '浏览器与窗口尺寸'}</legend>
          {replayMode !== 'ego' && (['chromium', 'firefox', 'webkit'] as const).map(browser => <label key={browser}><input type="checkbox"
            checked={browsers.includes(browser)} onChange={event => setBrowsers(current => event.target.checked ? [...current, browser] : current.filter(item => item !== browser))} />{browser}</label>)}
          {['1280x720', '1920x1080', '800x600', '1024x768'].map(size => <label key={size}><input type="checkbox"
            checked={viewports.includes(size)} onChange={event => setViewports(current => event.target.checked ? [...current, size] : current.filter(item => item !== size))} />{size.replace('x', '×')}</label>)}
          {replayMode !== 'ego' && hasVisual && <label><input type="checkbox" checked={capture} onChange={event => setCapture(event.target.checked)} />采集视觉基线</label>}
          {replayMode !== 'ego' && <label><input type="checkbox" checked={recordVideo} onChange={event => setRecordVideo(event.target.checked)} />失败时保留视频</label>}
        </fieldset></>}
        {webEditor && editorView === 'creation' && <>
        <section className="ui-draft-creation" aria-label="生成用例草稿">
          <div className="console-tabs" role="group" aria-label="生成方式">
            <button type="button" aria-pressed={entryMode === 'path'} disabled={recordingActive} onClick={() => setEntryMode('path')}>填写操作路径</button>
            <button type="button" aria-pressed={entryMode === 'recording'} onClick={() => setEntryMode('recording')}>浏览器录制</button>
          </div>
          <div className="ui-draft-form">
          <div className="ui-draft-environment">
            <div className="draft-environment-facts"><span><small>运行环境</small><strong>{environment?.name ?? '未选择'}</strong></span>
              <span><small>UI 客户端地址</small><strong className="mono">{environment?.ui_base_url || environment?.base_url || '待配置'}</strong></span>
              <span><small>测试账号</small><strong>{environment?.test_username || '待配置'}</strong></span></div>
            <button type="button" className="button secondary" disabled={!environment || recordingActive}
              onClick={() => setEditingEnvironment(environment)}>配置地址与账号</button>
          </div>
          {entryMode === 'path' ? <div className="draft-path-layout"><div className="draft-path-fields">
            <label className="field">起始页面地址<input value={startPath} placeholder="/login 或当前环境下的完整地址"
              onChange={event => setStartPath(event.target.value)} /></label>
            <label className="field">操作路径<textarea rows={5} spellCheck={false} maxLength={16000} value={instructions} placeholder="每行填写一个步骤"
              onChange={event => setInstructions(event.target.value)} /></label>
            <div className="actions">
              <button type="button" className="button secondary" disabled={!!instructions.trim()} onClick={() => setInstructions(pathExample)}>填入登录示例</button>
              <button type="button" className="button primary" disabled={!(environment?.ui_base_url || environment?.base_url) || !startPath.trim() || !instructions.trim()}
                onClick={generateFromPath}>生成用例草稿</button>
            </div>
          </div><aside className="draft-path-example"><strong>登录示例</strong><pre>{pathExample}</pre>
            <p>填写和文本校验用「 | 」分隔目标和值。定位支持 CSS、<code className="mono">testid=</code> 和 <code className="mono">label=</code>，元素角色请在生成后的步骤编辑器中设置；至少添加一条结果校验。</p></aside></div> : <>
          <label className="field">录制起始页面<input value={recordedPath} placeholder="/login 或当前环境下的完整地址" disabled={recordingActive}
            onChange={event => setRecordedPath(event.target.value)} /></label>
          <label className="recording-samples"><input type="checkbox" checked={retainInputs} disabled={recordingActive}
            onChange={event => setRetainInputs(event.target.checked)} />保留普通输入样例，用于生成测试数据</label>
          <div className="actions">
            {recordingActive ? <button type="button" className="button primary" onClick={() => controlRecording('stop')}>结束录制并生成草稿</button> :
              <button type="button" className="button secondary" disabled={!environment?.authorized || !(environment.ui_base_url || environment.base_url) || !recordedPath.trim()}
                onClick={() => controlRecording('start')}>打开浏览器录制</button>}
            {liveRecording?.state === 'finished' && liveRecording.steps.length > 1 && <button type="button" className="button quiet"
              onClick={() => void perform(async () => { if (await allowReplace()) applyRecording(liveRecording) })}>从上次录制生成草稿</button>}
            {liveRecording?.state !== 'idle' && liveRecording && <span className="subtle" role="status">
              {liveRecording.state === 'error' ? '浏览器录制启动或执行失败' : '已记录 ' + liveRecording.steps.length + ' 步'}
            </span>}
          </div>
          <p className="subtle">录制点击、刷新、输入、下拉选择和 Enter。识别出的账号密码使用环境引用，验证码等敏感字段留空。</p>
          </>}
          </div>
        </section>
        <details className="recorded-import">
          <summary>导入 Playwright 录制脚本</summary>
          <label className="field">脚本起始路径<input value={recordedPath} onChange={event => setRecordedPath(event.target.value)} /></label>
          <label className="field">录制的 Python 文本<textarea rows={5} spellCheck={false} value={recorded}
            onChange={event => setRecorded(event.target.value)} /></label>
          <button type="button" className="button secondary" disabled={!recorded.trim()} onClick={() => void perform(async () => {
            if (!(await host.confirm('导入会替换编辑区的执行步骤。是否继续？'))) return
            const imported = await api<{ steps: Step[]; warnings: string[] }>(route + '/codegen', { source: recorded, path: recordedPath })
            applyGenerated(imported.steps, '浏览器录制用例', imported.warnings.length ? imported.warnings.join('。') : '录制步骤已载入，请核对定位和断言后保存。')
          })}>转换为步骤</button>
        </details>
        <details className="recorded-import"><summary>旧版用例转换</summary>{legacyImport}</details>
        </>}
        {webEditor && editorView === 'data' && <RecordedDataPanel steps={steps} count={dataRows} route={route}
          perform={perform} setVariants={setVariants} update={update} selection={dataSelection}
          selectInput={(key, checked) => setDataSelection(previous => ({ ...previous, [key]: checked }))}
          openStep={key => { setExpandedStep(key); setStepFilter(''); setEditorView('steps') }} />}
        {(!webEditor || editorView === 'steps') && <>
        <div className="domain-step-heading"><h3>执行步骤</h3><div className="actions">
          {webEditor && <select className="run-module-filter" aria-label="筛选步骤动作" value={stepFilter} onChange={event => setStepFilter(event.target.value)}>
            <option value="">全部动作</option>{Object.entries(actions).filter(([action]) => steps.some(({ value }) => value.action === action))
              .map(([action, title]) => <option key={action} value={action}>{title}</option>)}
          </select>}
          <button type="button" className="button quiet" disabled={steps.length >= 50} onClick={() => {
            const step = wrap(initialSteps[domain]); setSteps(current => [...current, step]); setExpandedStep(step.key); setStepFilter(''); setDirty(true)
          }}><Icon name="plus" size={15} />新增步骤</button></div></div>
        <div className={webEditor ? 'ui-step-list' : 'domain-step-list'}>
        {steps.map(({ key, value }, index) => (!webEditor || !stepFilter || value.action === stepFilter) && <section
          className={webEditor ? 'ui-step-row' : 'domain-step'} key={key} aria-label={'步骤 ' + (index + 1)}>
          {webEditor && <button type="button" className="ui-step-trigger" aria-expanded={expandedStep === key} onClick={() => setExpandedStep(expandedStep === key ? undefined : key)}>
            <span className="ui-step-index">{index + 1}</span><span className="badge blue">{actions[value.action ?? '']}</span>
            <span className="ui-step-target"><strong>{value.name || '未命名步骤'}</strong>
              <small className="subtle mono">{value.path || value.locator?.name || value.locator?.value || elements.find(item => item.id === value.element_id)?.name}</small></span>
            <Icon name="chevron" size={15} />
          </button>}
          {(!webEditor || expandedStep === key) && <div className={webEditor ? 'ui-step-detail' : 'domain-step-detail'}>
          <div className="domain-step-heading"><strong>{index + 1}. {value.name || '未命名步骤'}</strong><div className="actions">
            <button type="button" className="button quiet" disabled={index === 0} onClick={() => move(index, -1)}>上移</button>
            <button type="button" className="button quiet" disabled={index + 1 === steps.length} onClick={() => move(index, 1)}>下移</button>
            <button type="button" className="button quiet" disabled={steps.length === 1} onClick={() => {
              setSteps(current => current.filter(step => step.key !== key)); setExpandedStep(undefined); setStepFilter(''); setDirty(true)
            }}>移除</button>
          </div></div>
          <label className="field">步骤名称<input required value={value.name} onChange={event => update(index, { ...value, name: event.target.value })} /></label>
          {domain === 'web' && <WebFields value={value} elements={elements} update={next => update(index, next)} />}
          {domain === 'erp' && <SqlFields value={value} update={next => update(index, next)} />}
          {domain === 'industrial' && <SimulationFields value={value} update={next => update(index, next)} />}
          {domain === 'performance' && <PerformanceFields value={value} update={next => update(index, next)} />}
          </div>}
        </section>)}
        </div></>}
      </fieldset>
      {controls}
    </form>
    {editingEnvironment && <CaseEnvironmentEditor key={editingEnvironment.name} projectId={projectId} environment={editingEnvironment}
      environments={environments} close={() => setEditingEnvironment(undefined)} select={setEditingEnvironment}
      saved={async name => { await refreshEnvironment?.(); selectEnvironment?.(name); setEditingEnvironment(undefined)
        setNotice({ text: '已保存并使用当前测试环境。', error: false }) }} />}
    {confirmRun && <Modal title="确认运行用例" close={() => settleRun(false)}>
      <div className="run-confirm-content"><p>回放会操作页面，可能写入测试数据。</p>
        <dl><div><dt>用例</dt><dd>{name}</dd></div><div><dt>环境</dt><dd>{environment?.name}<small className="mono">{domain === 'web' ? environment?.ui_base_url || environment?.base_url : environment?.base_url}</small></dd></div>
          {webEditor && <div><dt>回放</dt><dd>{replayMode === 'ego' ? 'ego lite 浏览器' : replayMode === 'visible' ? '可见窗口' : '后台运行'} · {dataRows} 行数据</dd></div>}</dl>
        <div className="modal-form-footer"><button type="button" className="button secondary" autoFocus onClick={() => settleRun(false)}>取消</button>
          <button type="button" className="button primary" onClick={() => settleRun(true)}><Icon name="play" size={15} />开始回放</button></div>
      </div>
    </Modal>}
  </Modal>}</>
}

function PerformanceFields({ value, update }: { value: Step; update: (value: Step) => void }) {
  const request = value.request ?? { method: 'GET', path: '' }
  const k6 = value.k6
  const stepped = k6?.mode === 'stepped'
  return <div className="performance-fields">
    <div className="domain-inline performance-target">
    <label className="field">执行引擎<select value={k6 ? 'k6' : 'sampling'} onChange={event => update({ ...value,
      k6: event.target.value === 'k6' ? { vus: 1, duration: 10, p99_ms: 1200, error_percent: 0 } : undefined })}>
      <option value="sampling">响应采样</option><option value="k6">k6 本机性能基准</option>
    </select></label>
    <label className="field">请求方法<select value={request.method}
      onChange={event => update({ ...value, request: { ...request, method: event.target.value } })}>
      <option>GET</option><option>HEAD</option></select></label>
    <label className="field">接口路径<input required value={request.path}
      onChange={event => update({ ...value, request: { ...request, path: event.target.value } })} /></label>
    </div>
    <div className="domain-inline">
    {k6 ? <>
      <label className="field">负载方式<select value={k6.mode ?? 'constant'} onChange={event => {
        const stepped = event.target.value === 'stepped'
        const vus = stepped ? Math.max(2, k6.vus) : k6.vus
        update({ ...value, k6: { ...k6, mode: stepped ? 'stepped' : 'constant', vus,
          duration: stepped ? Math.min(k6.duration, Math.floor(120 / vus)) : k6.duration } })
      }}><option value="constant">固定并发</option><option value="stepped">逐档增加并发</option></select></label>
      {([
        ['vus', stepped ? '最高并发用户' : '并发用户', stepped ? 2 : 1, 5],
        ['duration', stepped ? '每档持续时间（秒）' : '持续时间（秒）', 1, stepped ? Math.floor(120 / Math.max(2, k6.vus)) : 120],
        ['p99_ms', 'P99 上限（ms）', 1, 30000], ['error_percent', '错误率上限（%）', 0, 100],
      ] as const).map(([key, label, min, max]) => <label key={key} className="field">{label}
        <input required type="number" min={min} max={max} value={k6[key]}
          onChange={event => update({ ...value, k6: { ...k6, [key]: Number(event.target.value) } })} />
      </label>)}
      <p className="subtle performance-scope">执行节点需要在 PATH 中安装 k6，URL 使用 127.0.0.1。</p>
    </> : <label className="field">采样次数<input required min={2} max={50} type="number" value={value.samples ?? 5}
      onChange={event => update({ ...value, samples: Number(event.target.value) })} /></label>}
    <label className="field">P95 上限（ms）<input required min={1} max={30000} type="number" value={value.max_p95_ms ?? 800}
      onChange={event => update({ ...value, max_p95_ms: Number(event.target.value) })} /></label>
    </div>
  </div>
}

function CaseEnvironmentEditor({ projectId, environment, environments, close, select, saved }: {
  projectId: number; environment: Environment; environments: Environment[]; close: () => void
  select: (environment: Environment) => void; saved: (name: string) => Promise<void>
}) {
  const [address, setAddress] = useState(environment.ui_base_url ?? '')
  const [username, setUsername] = useState(environment.test_username ?? '')
  const [password, setPassword] = useState('')
  const [authorized, setAuthorized] = useState(environment.authorized)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setBusy(true)
    setNotice('')
    try {
      const variables = { ...(username.trim() !== (environment.test_username ?? '') ? { TEST_USERNAME: username.trim() } : {}),
        ...(password ? { TEST_PASSWORD: password } : {}) }
      await api('/projects/' + projectId + '/environment', {
        name: environment.name, ui_base_url: address, authorized,
        ...(Object.keys(variables).length ? { variables } : {}),
      })
      await saved(environment.name)
    } catch (error) { setNotice(errorMessage(error)) }
    finally { setBusy(false) }
  }
  return <Modal title="配置测试环境" close={close} busy={busy}>
    <form className="environment-form" onSubmit={save}>
      {environments.length > 1 ? <label className="field">要配置的运行环境<select value={environment.name} disabled={busy}
        onChange={event => { const next = environments.find(item => item.name === event.target.value); if (next) select(next) }}>
        {environments.map(item => <option key={item.name}>{item.name}</option>)}
      </select></label> : <p className="subtle">{environment.name}</p>}
      <label className="field">UI 客户端地址<input type="url" required={!environment.base_url} value={address} placeholder={environment.base_url ? '留空沿用 API 地址' : 'http://127.0.0.1:5110'}
        onChange={event => { setAddress(event.target.value); setAuthorized(false) }} /></label>
      <label className="checkbox-label"><input type="checkbox" checked={authorized} onChange={event => setAuthorized(event.target.checked)} />确认填写的地址均为授权测试环境</label>
      <div className="new-project-environment"><label className="field">测试用户名<input maxLength={200} value={username}
        onChange={event => setUsername(event.target.value)} autoComplete="off" /></label>
        <label className="field">测试密码<input type="password" maxLength={4096} value={password}
          onChange={event => setPassword(event.target.value)} placeholder="留空保留原密码" autoComplete="new-password" /></label></div>
      <Notice text={notice} error />
      <div className="modal-form-footer"><button type="button" className="button secondary" disabled={busy} onClick={close}>取消</button>
        <button className="button primary" disabled={busy}>{busy ? '正在保存…' : '保存并使用'}</button></div>
    </form>
  </Modal>
}

const dataScenarios = [
  { id: 'normal', label: '正常', hint: '生成与样例格式相近的输入' },
  { id: 'invalid', label: '异常', hint: '单独测试留空或格式错误' },
  { id: 'boundary', label: '边界', hint: '按字段类型探测长度或取值' },
  { id: 'duplicate', label: '重复', hint: '用同一组样例再次执行' },
] as const
type DataScenario = typeof dataScenarios[number]['id']

function RecordedDataPanel({ steps, count, route, perform, setVariants, openStep, update, selection, selectInput }: {
  steps: DraftStep[]; count: number; route: string; perform: (action: () => Promise<void>) => Promise<void>
  setVariants: (changes: Map<string, string[]>, labels?: string[]) => void; openStep: (key: string) => void
  update: (index: number, value: Step) => void
  selection: Record<string, boolean>; selectInput: (key: string, checked: boolean) => void
}) {
  const [requested, setRequested] = useState(String(Math.max(count, 5)))
  const [scenarios, setScenarios] = useState<DataScenario[]>(() => dataScenarios.map(item => item.id))
  const inputs = steps.flatMap(({ key, value }, index) => value.action === 'fill' ? [{ key, value, index }] : [])
  const ordinary = inputs.filter(({ value }) => value.input_type !== 'password' && !value.value?.includes('${'))
  const selected = ordinary.filter(({ key, value }) => selection[key] ?? Boolean(value.value?.trim()))
  const missing = selected.filter(({ value }) => !value.value?.trim()).length
  const columns = inputs.filter(({ value }) => value.data_variants?.length)
  const labels = columns.find(({ value }) => value.data_variant_labels)?.value.data_variant_labels
  const rows = Number(requested)
  return <section className="recorded-data" aria-label="批量测试数据">
    <div className="domain-step-heading"><h3>按场景生成测试数据</h3>{count > 1 && <button type="button" className="button quiet"
      onClick={() => setVariants(new Map(columns.map(({ key }) => [key, []])))}>清除生成行</button>}</div>
    <p className="subtle">第 1 行使用当前样例。异常和边界场景每次只改变一个字段，所有场景均沿用用例的执行步骤和断言。</p>
    {inputs.length ? <div className="recorded-inputs">{inputs.map(({ key, value, index }) => {
      const reference = value.value?.includes('${')
      const password = value.input_type === 'password'
      return <div className="recorded-input" key={key}>
        <label><input type="checkbox" checked={!reference && !password && (selection[key] ?? Boolean(value.value?.trim()))} disabled={reference || password}
          onChange={event => selectInput(key, event.target.checked)} />
          <span>第 {index + 1} 步 · {value.locator?.name || value.locator?.value || value.name}</span></label>
        {reference || password ? <span className="badge slate">{reference ? '运行环境或变量引用' : '密码字段'}</span> : <input className="recorded-sample"
          aria-label={'第 ' + (index + 1) + ' 步输入样例'} value={value.value ?? ''} maxLength={2000} placeholder="填写样例后生成"
          onChange={event => { const sample = event.target.value; update(index, { ...value, value: sample,
            data_variants: sample.includes('${') ? undefined : value.data_variants,
            data_variant_labels: sample.includes('${') ? undefined : value.data_variant_labels }) }} />}
        <button type="button" className="button quiet" onClick={() => openStep(key)}>编辑步骤</button>
      </div>
    })}</div> : <p className="subtle">先录制或添加填写输入框步骤。</p>}
    {!!ordinary.length && <>
    <fieldset className="case-option-group recorded-scenario-options"><legend>生成场景</legend>
      <div className="case-scenario-options">{dataScenarios.map(({ id, label, hint }) => <label className="case-option" key={id}>
        <input type="checkbox" checked={scenarios.includes(id)} onChange={event => {
          const checked = event.target.checked
          setScenarios(current => checked ? [...current, id] : current.filter(value => value !== id))
          if (checked && rows < scenarios.length + 2) setRequested(String(scenarios.length + 2))
        }} /><span><strong>{label}</strong><small className="subtle">{hint}</small></span>
      </label>)}</div>
    </fieldset>
    <div className="actions recorded-data-actions">
      <label className="field">数据总行数<input type="number" min={2} max={20} value={requested} onChange={event => setRequested(event.target.value)} /></label>
      <button type="button" className="button primary" disabled={!scenarios.length || !selected.length || !!missing || !Number.isInteger(rows) || rows <= scenarios.length || rows > 20}
        onClick={() => void perform(async () => {
          if (columns.length && !(await host.confirm('重新生成会替换当前生成行。是否继续？'))) return
          const result = await api<{ variants: string[][]; labels: string[] }>(route + '/data-variants', {
            count: rows, scenarios, fields: selected.map(({ value, index }) => ({ step: index + 1, value: value.value, input_type: value.input_type })),
          })
          const changes = new Map<string, string[]>(columns.map(({ key }) => [key, []]))
          selected.forEach(({ key }, index) => changes.set(key, result.variants[index]))
          setVariants(changes, result.labels)
        })}>生成测试数据</button>
      <span className="subtle">{missing ? `${missing} 个已选输入需要填写样例` : `已选 ${selected.length} 个输入 · 最少 ${scenarios.length + 1} 行`}</span>
    </div></>}
    {columns.length > 0 && <div className="table-scroll"><table className="recorded-data-table"><thead><tr><th>数据行</th><th>测试场景</th>
      {columns.map(({ key, index }) => <th key={key}>第 {index + 1} 步输入</th>)}</tr></thead>
      <tbody>{Array.from({ length: count }, (_, row) => <tr key={row}><th scope="row">{row ? row + 1 : '1 · 样例'}</th>
        <td className="recorded-scenario-label">{row ? labels?.[row - 1] ?? '自定义' : '样例回放'}</td>
        {columns.map(({ key, value, index }) => <td key={key}>{row === 0 ? value.value : <input
          aria-label={'数据行 ' + (row + 1) + ' 第 ' + (index + 1) + ' 步输入'} maxLength={2000}
          value={value.data_variants?.[row - 1] ?? value.value ?? ''} onChange={event => {
            const variants = Array.from({ length: count - 1 }, (_, position) => value.data_variants?.[position] ?? value.value ?? '')
            variants[row - 1] = event.target.value
            setVariants(new Map([[key, variants]]))
          }} />}</td>)}
      </tr>)}</tbody></table></div>}
  </section>
}

function WebFields({ value, elements, update }: { value: Step; elements: WebElement[]; update: (value: Step) => void }) {
  const action = value.action ?? 'goto'
  const locator = value.locator ?? { by: 'testid', value: '' }
  const needsLocator = ['click', 'fill', 'select', 'press_enter', 'expect_visible', 'expect_hidden', 'expect_text', 'extract_text'].includes(action)
  return <>
    <label className="field">动作<select aria-label="动作" value={action} onChange={event => {
      const next = event.target.value
      update({ kind: 'ui', name: value.name === actions[action] ? actions[next] : value.name, action: next,
        ...(next === 'goto' ? { path: '/' } : {}), ...(next === 'visual' ? { key: 'page', max_changed_ratio: 0 } : {}),
        ...(['fill', 'expect_text'].includes(next) ? { value: '' } : {}) })
    }}>{Object.entries(actions).map(([key, label]) => <option value={key} key={key}>{label}</option>)}</select></label>
    {action === 'goto' && <label className="field">页面路径<input required value={value.path ?? ''}
      onChange={event => update({ ...value, path: event.target.value })} /></label>}
    {needsLocator && <>
      {!!elements.length && <label className="field">项目元素<select aria-label="项目元素" value={value.element_id ?? ''}
        onChange={event => update({ ...value, element_id: event.target.value ? Number(event.target.value) : undefined })}>
        <option value="">在本步骤填写定位</option>
        {elements.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
      </select></label>}
      {!value.element_id && <LocatorFields locator={locator} update={next => update({ ...value, locator: next })} />}
    </>}
    {['fill', 'select', 'expect_text', 'expect_title'].includes(action) && <label className="field">{action === 'fill' ? '输入内容' : action === 'select' ? '选项值' : '期望文本'}
      <input required={action === 'expect_title'} value={value.value ?? ''} onChange={event => {
        const next = event.target.value
        update({ ...value, value: next, data_variants: next.includes('${') ? undefined : value.data_variants,
          data_variant_labels: next.includes('${') ? undefined : value.data_variant_labels })
      }} />
      {action === 'fill' && <small className="subtle">可用 {'${TEST_USERNAME}'} 和 {'${TEST_PASSWORD}'} 引用当前环境的账号。</small>}
    </label>}
    {action === 'extract_text' && <label className="field">输出变量名<input required value={value.variable ?? ''}
      onChange={event => update({ ...value, variable: event.target.value })} /></label>}
    {action === 'visual' && <><div className="domain-inline">
      <label className="field">基线标识<input required value={value.key ?? ''} onChange={event => update({ ...value, key: event.target.value })} /></label>
      <label className="field">允许差异（%）<input type="number" min={0} max={100} step="any"
        value={(value.max_changed_ratio ?? 0) * 100} onChange={event => update({ ...value, max_changed_ratio: Number(event.target.value) / 100 })} /></label>
    </div>
      <label className="field">截图元素（CSS，留空截取视口）<input value={value.selector ?? ''}
        onChange={event => update({ ...value, selector: event.target.value })} /></label>
      <VisualMask key={value.name} value={value} update={update} />
    </>}
    {action === 'accessibility' && <><label className="field">扫描规则<select aria-label="扫描规则" value={value.axe_profile ?? 'basic'}
      onChange={event => update({ ...value, axe_profile: event.target.value as Step['axe_profile'] })}>
      <option value="basic">基础规则</option><option value="wcag21aa">WCAG 2.1 AA（axe-core）</option><option value="wcag22aa">WCAG 2.2 AA（axe-core）</option>
    </select></label><label className="field">允许的问题数<input type="number" min={0} max={199}
      value={value.max_issues ?? 0} onChange={event => update({ ...value, max_issues: Number(event.target.value) })} /></label></>}
  </>
}

function VisualMask({ value, update }: { value: Step; update: (next: Step) => void }) {
  const [draft, setDraft] = useState(() => (value.mask ?? []).join('\n'))
  return <label className="field">遮罩元素（CSS，每行一条）<textarea rows={2} value={draft} onChange={event => {
    setDraft(event.target.value)
    update({ ...value, mask: event.target.value.split('\n').map(line => line.trim()).filter(Boolean) })
  }} /></label>
}

function SqlFields({ value, update }: { value: Step; update: (value: Step) => void }) {
  const [params, setParams] = useState(() => JSON.stringify(value.params ?? []))
  const mode = value.decimal ? 'decimal' : value.row_count !== undefined ? 'row_count' : 'equals'
  return <>
    <label className="field">只读 SQL<textarea className="mono" rows={3} required value={value.query ?? ''}
      onChange={event => update({ ...value, query: event.target.value })} /></label>
    <label className="field">查询参数（JSON 数组）<input value={params} onChange={event => {
      const input = event.currentTarget
      setParams(input.value)
      try {
        const parsed: unknown = JSON.parse(input.value)
        if (!Array.isArray(parsed)) throw new Error()
        input.setCustomValidity('')
        update({ ...value, params: parsed })
      } catch { input.setCustomValidity('请输入有效的 JSON 数组。') }
    }} /></label>
    <div className="domain-inline">
      <label className="field">核对方式<select value={mode} onChange={event => {
        const base = { kind: value.kind, name: value.name, query: value.query, params: value.params }
        const picked = event.target.value
        update({ ...base, ...(picked === 'decimal' ? { decimal: { expected: '0.00', tolerance: '0.00' } }
          : picked === 'row_count' ? { row_count: 0 } : { equals: '' }) })
      }}><option value="decimal">十进制金额</option><option value="row_count">行数</option><option value="equals">文本相等</option></select></label>
      {value.decimal ? <>
        <label className="field">期望金额<input required value={value.decimal.expected}
          onChange={event => update({ ...value, decimal: { ...value.decimal!, expected: event.target.value } })} /></label>
        <label className="field">允许差额<input required value={value.decimal.tolerance}
          onChange={event => update({ ...value, decimal: { ...value.decimal!, tolerance: event.target.value } })} /></label>
      </> : mode === 'row_count' ? <label className="field">期望行数<input type="number" min={0}
        value={value.row_count ?? 0} onChange={event => update({ ...value, row_count: Number(event.target.value) })} /></label>
        : <label className="field">期望文本<input value={String(value.equals ?? '')}
          onChange={event => update({ ...value, equals: event.target.value })} /></label>}
    </div>
  </>
}

function SimulationFields({ value, update }: { value: Step; update: (value: Step) => void }) {
  const [signals, setSignals] = useState(() => (value.required_signals ?? []).join(', '))
  const frames = value.frames ?? []
  const keys = ['powered', ...(value.required_signals ?? []).filter(key => key !== 'powered')]
  function edit(index: number, frame: Frame) { update({ ...value, frames: frames.map((item, n) => n === index ? frame : item) }) }

  return <>
    <label className="field">联锁前置信号（逗号分隔）<input value={signals} onChange={event => {
      const names = [...new Set(event.target.value.split(/[,，]/).map(key => key.trim()).filter(key => key && key !== 'powered'))]
      setSignals(event.target.value)
      update({ ...value, required_signals: names, frames: frames.map(frame => ({ ...frame,
        signals: Object.fromEntries(Object.entries(frame.signals).filter(([key]) => key === 'powered' || names.includes(key))) })) })
    }} /></label>
    <div className="table-scroll"><table><thead><tr><th>时间（毫秒）</th>
      {keys.map(key => <th key={key}>{key === 'powered' ? '供电' : key}</th>)}<th>预期启用</th><th>操作</th></tr></thead>
      <tbody>{frames.map((frame, index) => <tr key={index}>
        <td><input aria-label={'时间帧 ' + (index + 1)} type="number" min={0} value={frame.at_ms}
          onChange={event => edit(index, { ...frame, at_ms: Number(event.target.value) })} /></td>
        {keys.map(key => <td key={key}><select aria-label={key + ' 时间帧 ' + (index + 1)}
          value={key in frame.signals ? String(frame.signals[key]) : ''} onChange={event => {
            const signals = { ...frame.signals }
            if (event.target.value) signals[key] = event.target.value === 'true'
            else delete signals[key]
            edit(index, { ...frame, signals })
          }}><option value="">保持</option><option value="true">开启</option><option value="false">关闭</option></select></td>)}
        <td><input aria-label={'预期启用 ' + (index + 1)} type="checkbox" checked={frame.expect_enabled}
          onChange={event => edit(index, { ...frame, expect_enabled: event.target.checked })} /></td>
        <td><button type="button" className="button quiet" disabled={frames.length <= 1}
          onClick={() => update({ ...value, frames: frames.filter((_, n) => n !== index) })}>移除</button></td>
      </tr>)}</tbody>
    </table></div>
    <button type="button" className="button secondary" onClick={() => update({ ...value,
      frames: [...frames, { at_ms: (frames.at(-1)?.at_ms ?? 0) + 100, signals: {}, expect_enabled: false }] })}>添加时间帧</button>
  </>
}
