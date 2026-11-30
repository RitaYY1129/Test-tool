import { useEffect, useState, type FormEvent } from 'react'
import { Modal } from './Modal'
import { api, errorMessage, type Environment } from './api'
import { AssetTable, Notice, useEditorFocus } from './components'
import { host } from './host'
import { submitTask, type BrowserTarget } from './tasks'
import { useUnsavedChanges } from './unsaved'

type Asset = { id: number; name: string }
type Suite = Asset & { api_ids: number[]; scenario_ids: number[] }
type Catalog = { suites: Suite[]; api_cases: Asset[]; scenarios: Asset[]; databases: Asset[] }
const blank = { id: 0, name: '', api_ids: [], scenario_ids: [] }

export function Suites({ projectId, environment, suiteId, openRun }: {
  projectId: number
  environment?: Environment
  suiteId?: number
  openRun: (id: number) => void
}) {
  const path = '/projects/' + projectId + '/suites'
  const [catalog, setCatalog] = useState<Catalog>()
  const [item, setItem] = useState<Suite>(blank)
  const [editing, setEditing] = useState(Boolean(suiteId))
  const [search, setSearch] = useState('')
  const [catalogQuery, setCatalogQuery] = useState('')
  const [database, setDatabase] = useState('')
  const [allowWrite, setAllowWrite] = useState(false)
  const [matrix, setMatrix] = useState(false)
  const [recordVideo, setRecordVideo] = useState(false)
  const [busy, setBusy] = useState(false)
  const [dirty, setDirty] = useState(false)
  const [notice, setNotice] = useState({ text: '', error: false })
  const [nameInput, focusName] = useEditorFocus(busy || !catalog)
  useUnsavedChanges(dirty)

  useEffect(() => {
    const controller = new AbortController()
    api<Catalog>(path, undefined, controller.signal).then(value => {
      setCatalog(value)
      if (suiteId) {
        const selected = value.suites.find(suite => suite.id === suiteId)
        if (selected) setItem(selected)
        else setNotice({ text: '这条执行对应的套件已不存在。', error: true })
      }
    }).catch(error => {
      if (!controller.signal.aborted) setNotice({ text: errorMessage(error), error: true })
    })
    return () => controller.abort()
  }, [path, suiteId])

  async function perform(action: () => Promise<void>) {
    setBusy(true)
    setNotice({ text: '', error: false })
    try { await action() }
    catch (error) { setNotice({ text: errorMessage(error), error: true }) }
    finally { setBusy(false) }
  }

  function open(suite: Suite) {
    void perform(async () => {
      if (dirty && !(await host.confirm('套件修改尚未保存。是否切换？'))) return
      setItem(suite)
      setEditing(true)
      setSearch('')
      setDatabase('')
      setMatrix(false)
      setRecordVideo(false)
      setAllowWrite(false)
      setDirty(false)
      if (!suite.id) focusName()
    })
  }

  function save(event: FormEvent) {
    event.preventDefault()
    void perform(async () => {
      const saved = await api<{ id: number }>(item.id ? path + '/' + item.id : path, item)
      setItem({ ...item, id: saved.id, name: item.name.trim() })
      setDirty(false)
      setCatalog(await api<Catalog>(path))
      setNotice({ text: '已保存测试套件。', error: false })
    })
  }

  function run() {
    if (!item.id || dirty || !environment?.authorized) return
    void perform(async () => {
      if (allowWrite && !(await host.confirm('允许该套件修改当前测试环境的数据。是否运行？'))) return
      const response = await submitTask(projectId, { kind: 'suite', suite_id: item.id, environment: environment.name,
        allow_write: allowWrite, database_id: database ? Number(database) : undefined, record_failure_video: recordVideo,
        browser_targets: matrix ? (['chromium', 'firefox', 'webkit'] as const).flatMap(browser =>
          [[1280, 720], [1920, 1080], [800, 600], [1024, 768]].map(([width, height]): BrowserTarget => ({ browser, width, height }))) : undefined })
      openRun(response.task_id)
    })
  }

  const groups = [
    { key: 'api_ids' as const, title: '已确认接口用例', cases: catalog?.api_cases ?? [] },
    { key: 'scenario_ids' as const, title: '场景用例', cases: catalog?.scenarios ?? [] },
  ]
  const rows = catalog?.suites.filter(suite => suite.name.toLocaleLowerCase().includes(catalogQuery.trim().toLocaleLowerCase())) ?? []
  async function closeEditor() {
    if (dirty && !await host.confirm('套件修改尚未保存。是否关闭窗口？')) return
    setItem(blank); setDirty(false); setEditing(false)
    if (suiteId) location.hash = 'suites?project=' + projectId
  }
  return <><AssetTable heading="测试套件列表" createLabel="新建套件"
      rows={rows.map(suite => ({ id: suite.id, name: suite.name, detail: (suite.api_ids.length + suite.scenario_ids.length) + ' 条用例' }))}
      total={catalog?.suites.length ?? 0} loading={!catalog && !notice.error} busy={busy || !catalog}
      empty={catalogQuery.trim() ? '没有匹配的记录' : '当前项目暂无套件'}
      search={{ label: '搜索套件', placeholder: '搜索套件名称', value: catalogQuery, update: setCatalogQuery }}
      onCreate={() => open(blank)} onOpen={id => { const suite = rows.find(row => row.id === id); if (suite) open(suite) }}>
      <Notice text={notice.text} error={notice.error} />
    </AssetTable>
  {editing && <Modal title={item.id ? '编辑套件' : '新建套件'} close={() => void perform(closeEditor)} busy={busy} wide>
    <form className="panel asset-editor" onSubmit={save}>
      <div className="panel-heading"><h3>{item.id ? item.name : '新建套件'}</h3><div className="actions">
        <button type="button" className="button quiet" disabled={busy} onClick={() => void perform(closeEditor)}>返回列表</button>
        {!!item.id && <button type="button" className="button quiet" disabled={busy} onClick={() => void perform(async () => {
          if (!(await host.confirm('删除该套件？历史执行记录会保留。'))) return
          await api(path + '/' + item.id + '/delete', { confirmed: true })
          setItem(blank); setDirty(false); setEditing(false); setCatalog(await api<Catalog>(path))
          setNotice({ text: '已删除测试套件。', error: false })
        })}>删除套件</button>}
        <button className="button secondary" disabled={busy || !catalog || !item.name.trim() || !(item.api_ids.length + item.scenario_ids.length)}>保存套件</button>
        <button type="button" className="button primary" disabled={busy || dirty || !item.id || !environment?.authorized} onClick={run}>运行套件</button>
      </div></div>
      <Notice text={notice.text} error={notice.error} />
      {!environment?.authorized && <Notice text="运行前请在项目设置里确认测试环境。" />}
      <fieldset className="domain-fields" disabled={busy || !catalog}>
        <label className="field">套件名称<input ref={nameInput} required maxLength={120} value={item.name}
          onChange={event => { setItem({ ...item, name: event.target.value }); setDirty(true) }} /></label>
        <label className="field">搜索可加入的用例<input value={search} onChange={event => setSearch(event.target.value)} /></label>
        <div className="suite-groups">{groups.map(group => <fieldset key={group.key}>
          <legend>{group.title}（已选 {item[group.key].length}）</legend>
          {(group.cases.filter(asset => asset.name.toLowerCase().includes(search.trim().toLowerCase()))).map(asset =>
            <label className="checkbox-label" key={asset.id}><input type="checkbox" checked={item[group.key].includes(asset.id)}
              onChange={event => {
                setItem({ ...item, [group.key]: event.target.checked ? [...item[group.key], asset.id] : item[group.key].filter(id => id !== asset.id) })
                setDirty(true)
              }} />{asset.name}</label>)}
          {item[group.key].filter(id => !group.cases.some(asset => asset.id === id)).map(id =>
            <label className="checkbox-label" key={id}><input type="checkbox" checked
              onChange={() => { setItem({ ...item, [group.key]: item[group.key].filter(value => value !== id) }); setDirty(true) }} />
              用例 #{id} 已删除或未确认，取消勾选后保存</label>)}
        </fieldset>)}</div>
        {!!catalog?.databases.length && <label className="field">场景的只读测试库<select value={database} onChange={event => setDatabase(event.target.value)}>
          <option value="">无需数据库</option>{catalog.databases.map(asset => <option key={asset.id} value={asset.id}>{asset.name}</option>)}
        </select></label>}
        <label className="checkbox-label"><input type="checkbox" checked={allowWrite} onChange={event => setAllowWrite(event.target.checked)} />本次运行允许修改测试数据</label>
        {!!item.scenario_ids.length && <label className="checkbox-label"><input type="checkbox" checked={matrix}
          onChange={event => setMatrix(event.target.checked)} />Web 步骤使用三内核 × 四种分辨率</label>}
        {!!item.scenario_ids.length && <label className="checkbox-label"><input type="checkbox" checked={recordVideo}
          onChange={event => setRecordVideo(event.target.checked)} />失败时保留 Web 视频</label>}
      </fieldset>
    </form></Modal>}</>
}
