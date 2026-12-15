import { useEffect, useState, type FormEvent } from 'react'
import { api, errorMessage, pretty, type Environment } from './api'
import { Empty, Icon, Notice } from './components'
import { Modal } from './Modal'
import { useUnsavedChanges } from './unsaved'

export type VariableEntry = { key: string; secret: boolean; value: unknown }

/** 读取指定运行环境的环境变量，供变量管理页与接口调试抽屉共用。 */
export async function fetchVariables(projectId: number, environment: string, signal?: AbortSignal) {
  return api<{ variables: VariableEntry[] }>('/projects/' + projectId + '/environment/variables',
    { environment }, signal).then(result => result.variables)
}

export function EnvironmentVariables({ projectId, environment }: { projectId: number; environment?: Environment }) {
  const path = '/projects/' + projectId + '/environment/variables'
  const [entries, setEntries] = useState<VariableEntry[]>()
  const [draft, setDraft] = useState<{ key: string; value: string; secret: boolean; editing?: boolean }>()
  const [removing, setRemoving] = useState<VariableEntry>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const name = environment?.name
  useUnsavedChanges(!!draft && !!(draft.key || draft.value))

  useEffect(() => {
    if (!name) return
    const controller = new AbortController()
    fetchVariables(projectId, name, controller.signal)
      .then(result => { if (!controller.signal.aborted) setEntries(result) })
      .catch(err => { if (!controller.signal.aborted) setError(errorMessage(err)) })
    return () => controller.abort()
  }, [path, name, projectId])

  async function save(event: FormEvent) {
    event.preventDefault()
    if (!draft || !name) return
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const result = await api<{ variables: VariableEntry[] }>(path, { action: 'save', environment: name, ...draft })
      setEntries(result.variables)
      setDraft(undefined)
      setNotice('已保存环境变量。')
    } catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  async function remove() {
    if (!removing || !name) return
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const result = await api<{ variables: VariableEntry[] }>(path, { action: 'delete', environment: name, key: removing.key })
      setEntries(result.variables)
      setRemoving(undefined)
      setNotice('已删除变量 ' + removing.key + '。')
    } catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  return <section className="panel">
    <div className="panel-heading"><div><h3>接口变量</h3><span className="subtle">{name || '暂无运行环境'}</span></div>
      <button className="button primary" disabled={!entries || !!draft} onClick={() => setDraft({ key: '', value: '', secret: false })}>添加变量</button></div>
    <p className="variable-scope"><Icon name="request" size={15} />
      变量仅在接口调试与接口用例中按 <code className="mono">{'${变量名}'}</code> 展开，UI 自动化与数据模板不使用这里的值。
    </p>
    {!draft && <Notice text={error} error />}<Notice text={notice} />
    {draft && <Modal title={draft.editing ? '编辑变量' : '添加变量'} close={() => { setDraft(undefined); setError('') }} busy={busy}>
      <form className="environment-form" onSubmit={event => void save(event)}>
      <label className="field">变量名<input required readOnly={draft.editing} maxLength={80} value={draft.key}
        onChange={event => setDraft({ ...draft, key: event.target.value })} /></label>
      <label className="field">变量值<input required type={draft.secret ? 'password' : 'text'} autoComplete="off" maxLength={4096}
        value={draft.value} onChange={event => setDraft({ ...draft, value: event.target.value })} /></label>
      <label className="checkbox-label"><input type="checkbox" checked={draft.secret} disabled={draft.editing && draft.secret}
        onChange={event => setDraft({ ...draft, secret: event.target.checked })} />加密存储</label>
      <Notice text={error} error />
      <div className="modal-form-footer"><button className="button primary" disabled={busy}>保存变量</button>
        <button type="button" className="button secondary" disabled={busy} onClick={() => setDraft(undefined)}>取消</button></div>
    </form></Modal>}
    {removing && <Modal title="删除变量" close={() => setRemoving(undefined)} busy={busy}>
      <div className="environment-form">
        <p>确认删除变量 <code className="mono">{removing.key}</code>？引用该变量的接口用例将无法再解析。</p>
        <Notice text={error} error />
        <div className="modal-form-footer"><button type="button" className="button secondary" disabled={busy}
          onClick={() => setRemoving(undefined)}>取消</button>
          <button type="button" className="button danger" disabled={busy} onClick={() => void remove()}>确认删除</button></div>
      </div>
    </Modal>}
    {entries?.length ? <div className="table-scroll"><table><thead><tr><th>变量名</th><th>变量值</th><th>操作</th></tr></thead>
      <tbody>{entries.map(item => <tr key={item.key}><td className="mono">{item.key}</td>
        <td>{item.secret ? '已加密' : typeof item.value === 'string' ? item.value : pretty(item.value)}</td>
        <td><div className="actions"><button className="button quiet" disabled={busy || !!draft} onClick={() => setDraft({ key: item.key,
          value: !item.secret && typeof item.value === 'string' ? item.value : '', secret: item.secret, editing: true })}>更新</button>
          <button className="button quiet danger-text" disabled={busy || !!draft} onClick={() => { setError(''); setNotice(''); setRemoving(item) }}>删除</button>
        </div></td>
      </tr>)}</tbody></table></div> : <Empty title={!name ? '请先登记运行环境' : error ? '无法读取环境变量' : entries ? '暂无环境变量' : '正在读取变量…'} />}
  </section>
}
