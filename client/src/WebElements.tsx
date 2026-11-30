import { useEffect, useState, type FormEvent } from 'react'
import { Modal } from './Modal'
import { api, errorMessage } from './api'
import { AssetTable, Notice, useEditorFocus } from './components'
import { host } from './host'
import { useUnsavedChanges } from './unsaved'

export type Locator = { by: string; value: string; name?: string }
export type WebElement = { id: number; name: string; locator: Locator }
const blank: WebElement = { id: 0, name: '', locator: { by: 'testid', value: '' } }

export function LocatorFields({ locator, update }: { locator: Locator; update: (value: Locator) => void }) {
  return <div className="domain-inline">
    <label className="field">定位方式<select aria-label="定位方式" value={locator.by} onChange={event => update({ by: event.target.value, value: '' })}>
      <option value="testid">测试 ID</option><option value="label">表单标签</option>
      <option value="role">元素角色</option><option value="css">CSS 选择器</option>
    </select></label>
    <label className="field">{locator.by === 'role' ? '元素角色' : '定位值'}<input value={locator.value} maxLength={300} required
      placeholder={locator.by === 'role' ? 'button' : undefined} onChange={event => update({ ...locator, value: event.target.value })} /></label>
    {locator.by === 'role' && <label className="field">可访问名称<input value={locator.name ?? ''} maxLength={300} required
      onChange={event => update({ ...locator, name: event.target.value })} /></label>}
  </div>
}

export function WebElements({ projectId }: { projectId: number }) {
  const path = '/projects/' + projectId + '/web-elements'
  const [items, setItems] = useState<WebElement[]>()
  const [edit, setEdit] = useState(blank)
  const [editing, setEditing] = useState(false)
  const [query, setQuery] = useState('')
  const [dirty, setDirty] = useState(false)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState({ text: '', error: false })
  const [nameInput, focusName] = useEditorFocus(busy || !items)
  useUnsavedChanges(dirty)

  useEffect(() => {
    const controller = new AbortController()
    api<{ elements: WebElement[] }>(path, undefined, controller.signal).then(value => setItems(value.elements)).catch(err => {
      if (!controller.signal.aborted) setNotice({ text: errorMessage(err), error: true })
    })
    return () => controller.abort()
  }, [path])

  async function perform(action: () => Promise<void>) {
    setBusy(true)
    setNotice({ text: '', error: false })
    try { await action() }
    catch (err) { setNotice({ text: errorMessage(err), error: true }) }
    finally { setBusy(false) }
  }

  function open(value: WebElement) {
    void perform(async () => {
      if (dirty && !(await host.confirm('元素修改尚未保存。是否切换？'))) return
      setEdit(value)
      setEditing(true)
      setDirty(false)
      if (!value.id) focusName()
    })
  }

  function save(event: FormEvent) {
    event.preventDefault()
    void perform(async () => {
      const { id } = await api<{ id: number }>(path + (edit.id ? '/' + edit.id : ''), edit)
      const updated = await api<{ elements: WebElement[] }>(path)
      setItems(updated.elements)
      setEdit(updated.elements.find(item => item.id === id) ?? blank)
      setDirty(false)
      setNotice({ text: '已保存页面元素。', error: false })
    })
  }

  const visible = items?.filter(item => (item.name + ' ' + item.locator.value).toLowerCase().includes(query.trim().toLowerCase()))
  async function closeEditor() {
    if (dirty && !await host.confirm('元素修改尚未保存。是否关闭窗口？')) return
    setEdit(blank); setDirty(false); setEditing(false)
  }
  return <><AssetTable heading="页面元素列表" createLabel="新建元素"
    rows={visible?.map(item => ({ id: item.id, name: item.name, detail: item.locator.by + ' · ' + item.locator.value })) ?? []}
    total={items?.length ?? 0} loading={!items && !notice.error} busy={busy || !items}
    empty={query.trim() ? '没有匹配的记录' : '当前项目暂无元素'}
    search={{ label: '搜索元素', placeholder: '搜索名称或定位值', value: query, update: setQuery }}
    onCreate={() => open(blank)} onOpen={id => { const item = items?.find(row => row.id === id); if (item) open(item) }}>
    <Notice text={notice.text} error={notice.error} />
  </AssetTable>

  {editing && <Modal title={edit.id ? '编辑页面元素' : '新建页面元素'} close={() => void perform(closeEditor)} busy={busy}>
    <form className="panel asset-editor" onSubmit={save}>
      <div className="panel-heading"><h3>{edit.id ? edit.name : '新建页面元素'}</h3><div className="actions">
        <button type="button" className="button quiet" disabled={busy} onClick={() => void perform(closeEditor)}>返回列表</button>
        {!!edit.id && <button className="button quiet" type="button" disabled={busy} onClick={() => void perform(async () => {
          if (!(await host.confirm('确定删除这个页面元素？'))) return
          await api(path + '/' + edit.id + '/delete', { confirmed: true })
          setItems(current => current?.filter(item => item.id !== edit.id))
          setEdit(blank)
          setEditing(false)
          setDirty(false)
        })}>删除</button>}
        <button className="button primary" disabled={busy || !items || !edit.name.trim()}>保存元素</button>
      </div></div>
      <Notice text={notice.text} error={notice.error} />
      <fieldset className="domain-fields" disabled={busy}>
        <label className="field">元素名称<input ref={nameInput} value={edit.name} maxLength={120} required onChange={event => {
          setEdit({ ...edit, name: event.target.value }); setDirty(true)
        }} /></label>
        <LocatorFields locator={edit.locator} update={locator => { setEdit({ ...edit, locator }); setDirty(true) }} />
      </fieldset>
    </form></Modal>}</>
}
