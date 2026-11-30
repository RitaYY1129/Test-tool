import { useEffect, useState, type FormEvent } from 'react'
import { Modal } from './Modal'
import { api, errorMessage, pretty, type Environment } from './api'
import { Notice, useEditorFocus } from './components'
import { host } from './host'
import { submitTask, type BrowserTarget } from './tasks'
import { useUnsavedChanges } from './unsaved'

type Item = { id: number; name: string }
type Catalog = { cases: Item[]; databases: Item[] }
const sample = [
  { kind: 'ui', name: '打开订单页面', action: 'goto', path: '/orders' },
  { kind: 'ui', name: '读取订单号', action: 'extract_text', locator: { by: 'testid', value: 'order-id' }, variable: 'order_id' },
  { kind: 'api', name: '查询订单', request: { method: 'GET', path: '/api/orders', query: { id: '${order_id}' } },
    assertions: [{ type: 'status_code', expected: 200 }] },
  { kind: 'sql', name: '核对落库状态', query: 'SELECT status FROM orders WHERE id = ?', params: ['${order_id}'], equals: 'confirmed' },
]

export function Scenarios({ projectId, environment, openRun, caseId, onTitle, close }: {
  projectId: number
  environment?: Environment
  openRun: (id: number) => void
  caseId?: number
  onTitle?: (name: string) => void
  close: () => void
}) {
  const route = '/projects/' + projectId + '/scenarios'
  const [catalog, setCatalog] = useState<Catalog>({ cases: [], databases: [] })
  const [selected, setSelected] = useState<number>()
  const [name, setName] = useState('')
  const [steps, setSteps] = useState(pretty(sample))
  const [database, setDatabase] = useState('')
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [dirty, setDirty] = useState(false)
  useUnsavedChanges(dirty)
  const [hasSql, setHasSql] = useState(true)
  const [hasUi, setHasUi] = useState(true)
  const [hasVisual, setHasVisual] = useState(false)
  const [browsers, setBrowsers] = useState<BrowserTarget['browser'][]>(['chromium'])
  const [viewports, setViewports] = useState(['1280x720'])
  const [capture, setCapture] = useState(false)
  const [notice, setNotice] = useState({ text: '', error: false })
  const waiting = loading || busy
  const [nameInput] = useEditorFocus(waiting, !caseId)
  const savedName = catalog.cases.find(item => item.id === selected)?.name
  useEffect(() => { onTitle?.(savedName ?? '') }, [onTitle, savedName])

  function setStepKinds(items: { kind: string; action?: string }[]) {
    setHasSql(items.some(step => step.kind === 'sql'))
    setHasUi(items.some(step => step.kind === 'ui'))
    setHasVisual(items.some(step => step.kind === 'ui' && step.action === 'visual'))
    setCapture(false)
  }

  useEffect(() => {
    const controller = new AbortController()
    const detail = caseId ? api<Item & { steps: { kind: string; action?: string }[] }>(route + '/' + caseId, undefined, controller.signal) : undefined
    Promise.all([api<Catalog>(route, undefined, controller.signal), detail]).then(([list, value]) => {
      if (controller.signal.aborted) return
      setCatalog(list)
      if (value) {
        setSelected(value.id)
        setName(value.name)
        setSteps(pretty(value.steps))
        setStepKinds(value.steps)
      }
    }).catch(error => {
      if (!controller.signal.aborted) setNotice({ text: errorMessage(error), error: true })
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false)
    })
    return () => controller.abort()
  }, [route, caseId])

  async function perform(action: () => Promise<void>) {
    setBusy(true)
    setNotice({ text: '', error: false })
    try { await action() }
    catch (error) { setNotice({ text: errorMessage(error), error: true }) }
    finally { setBusy(false) }
  }

  function save(event: FormEvent) {
    event.preventDefault()
    void perform(async () => {
      let parsed: { kind: string; action?: string }[]
      try { parsed = JSON.parse(steps) }
      catch { throw new Error('请检查步骤 JSON 格式。') }
      const { id } = await api<{ id: number }>(selected ? route + '/' + selected : route, { name, steps: parsed })
      setSelected(id)
      setDirty(false)
      setStepKinds(parsed)
      setCatalog(value => ({ ...value, cases: [{ id, name: name.trim() }, ...value.cases.filter(item => item.id !== id)] }))
      setNotice({ text: '已保存混编用例。', error: false })
    })
  }

  function run() {
    if (!selected || !environment?.authorized || dirty) return
    void perform(async () => {
      const actions = JSON.parse(steps) as { kind: string; action?: string; request?: { method: string } }[]
      const writes = actions.some(step => step.kind === 'ui' && ['click', 'fill', 'select', 'press_enter'].includes(step.action ?? '')
        || step.kind === 'api' && !['GET', 'HEAD', 'OPTIONS'].includes(step.request?.method ?? ''))
      if (writes && !(await host.confirm('混编用例可能修改当前环境的测试数据。是否继续？'))) return
      if (capture && !(await host.confirm('采集会替换所选浏览器与视口的视觉基线。是否继续？'))) return
      const targets = hasUi ? browsers.flatMap(browser => viewports.map(viewport => {
        const [width, height] = viewport.split('x').map(Number)
        return { browser, width, height }
      })) : undefined
      const { task_id } = await submitTask(projectId, { kind: 'scenario', scenario_id: selected, environment: environment.name,
        database_id: database ? Number(database) : undefined, allow_write: writes,
        browser_targets: targets, capture_baselines: capture })
      openRun(task_id)
    })
  }

  function remove() {
    if (!selected) return
    void perform(async () => {
      if (!(await host.confirm('确定删除这条混编用例？'))) return
      await api(route + '/' + selected + '/delete', { confirmed: true })
      setCatalog(value => ({ ...value, cases: value.cases.filter(item => item.id !== selected) }))
      setSelected(undefined)
      setName('')
      setSteps(pretty(sample))
      setStepKinds(sample)
      setDirty(false)
      setNotice({ text: '已删除混编用例。', error: false })
    })
  }

  return <Modal title={selected ? '编辑混编用例' : '新建混编用例'} close={close} busy={waiting} wide>
    <form className="panel scenario-editor asset-editor" onSubmit={save}>
      <div className="panel-heading"><h3>{selected ? '编辑混编用例' : '新建混编用例'}</h3>
        <div className="actions">
          <a className="button secondary" href={'#scenarios?project=' + projectId}>返回统一用例库</a>
          {selected && <button type="button" className="button secondary" disabled={waiting} onClick={remove}>删除</button>}
          <button className="button secondary" disabled={waiting || !name.trim()}>保存用例</button>
          <button type="button" className="button primary" onClick={run}
            disabled={waiting || dirty || !selected || !environment?.authorized || (hasSql && !database)
              || (hasUi && (!browsers.length || !viewports.length))}>运行用例</button>
        </div>
      </div>
      <Notice text={notice.text} error={notice.error} />
      <div className="scenario-fields">
        <label className="field">用例名称<input ref={nameInput} value={name} maxLength={120} disabled={waiting}
          onChange={event => { setName(event.target.value); setDirty(true) }} /></label>
        <label className="field">SQLite 测试库<select value={database} disabled={waiting} onChange={event => setDatabase(event.target.value)}>
          <option value="">选择已登记的测试库</option>{catalog.databases.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select></label>
        {hasSql && !catalog.databases.length && <p className="subtle">含 SQL 的用例需要先在系统中登记当前项目的 SQLite 测试库。</p>}
        {hasUi && <fieldset className="matrix-controls" disabled={waiting}>
          <legend>浏览器矩阵</legend>
          {(['chromium', 'firefox', 'webkit'] as const).map(browser => <label key={browser}>
            <input type="checkbox" checked={browsers.includes(browser)} onChange={event => setBrowsers(current =>
              event.target.checked ? [...current, browser] : current.filter(item => item !== browser))} />{browser}
          </label>)}
          {['1280x720', '1920x1080', '800x600', '1024x768'].map(viewport => <label key={viewport}>
            <input type="checkbox" checked={viewports.includes(viewport)} onChange={event => setViewports(current =>
              event.target.checked ? [...current, viewport] : current.filter(item => item !== viewport))} />{viewport.replace('x', '×')}
          </label>)}
          {hasVisual && <label><input type="checkbox" checked={capture} onChange={event => setCapture(event.target.checked)} />采集视觉基线</label>}
        </fieldset>}
        <label className="field">有序步骤（JSON）
          <textarea className="mono" rows={22} spellCheck={false} value={steps} disabled={waiting}
            onChange={event => { setSteps(event.target.value); setDirty(true) }} />
        </label>
      </div>
    </form>
  </Modal>
}
