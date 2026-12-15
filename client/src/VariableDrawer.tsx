import { useEffect, useState, type FormEvent } from 'react'
import { api, errorMessage, pretty, type Environment } from './api'
import { Icon, Notice } from './components'
import { fetchVariables, type VariableEntry } from './EnvironmentVariables'

/**
 * 接口调试侧的环境变量窗口。
 * 变量只在接口测试场景生效，这里提供查看、新增、删除与一键复制 ${VAR}。
 */
export function VariableDrawer({ projectId, environment, used, close }: {
  projectId: number; environment?: Environment; used: string[]; close: () => void
}) {
  const path = '/projects/' + projectId + '/environment/variables'
  const [entries, setEntries] = useState<VariableEntry[]>()
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const [draft, setDraft] = useState({ key: '', value: '', secret: false })
  const name = environment?.name

  useEffect(() => {
    if (!name) return
    const controller = new AbortController()
    fetchVariables(projectId, name, controller.signal)
      .then(result => { if (!controller.signal.aborted) setEntries(result) })
      .catch(err => { if (!controller.signal.aborted) setError(errorMessage(err)) })
    return () => controller.abort()
  }, [projectId, name])

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (!name || !draft.key.trim()) return
    setBusy(true); setError(''); setNotice('')
    try {
      const result = await api<{ variables: VariableEntry[] }>(path, { action: 'save', environment: name, ...draft, key: draft.key.trim() })
      setEntries(result.variables)
      setDraft({ key: '', value: '', secret: false })
      setNotice('已保存变量。')
    } catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  async function remove(entry: VariableEntry) {
    if (!name) return
    setBusy(true); setError(''); setNotice('')
    try {
      const result = await api<{ variables: VariableEntry[] }>(path, { action: 'delete', environment: name, key: entry.key })
      setEntries(result.variables)
      setNotice('已删除 ' + entry.key + '。')
    } catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  async function copy(key: string) {
    try {
      await navigator.clipboard.writeText('${' + key + '}')
      setNotice('已复制 ${' + key + '}，可直接粘贴到请求参数中。')
    } catch (err) { setError(errorMessage(err)) }
  }

  const missing = used.filter(key => entries && !entries.some(entry => entry.key === key))

  return <>
    <div className="variable-drawer-scrim" onClick={close} />
    <aside className="variable-drawer" aria-label="环境变量">
      <header className="variable-drawer-head">
        <div><h3>环境变量</h3><span className="subtle">{name || '未选择环境'} · 仅接口测试使用</span></div>
        <button type="button" className="button quiet" aria-label="关闭环境变量" onClick={close}>×</button>
      </header>
      <div className="variable-drawer-body">
        <Notice text={error} error />
        <Notice text={notice} />
        {missing.length > 0 && <p className="variable-missing">
          <Icon name="request" size={14} />当前请求引用了未定义的变量：{missing.map(key => <code className="mono" key={key}>{'${' + key + '}'}</code>)}
        </p>}
        {entries?.length ? <ul className="variable-list">
          {entries.map(entry => <li key={entry.key} className={'variable-row' + (used.includes(entry.key) ? ' is-used' : '')}>
            <button type="button" className="variable-key mono" title="复制 ${' + entry.key + '}" onClick={() => void copy(entry.key)}>
              {entry.key}
            </button>
            <span className="variable-value">{entry.secret ? '已加密' : typeof entry.value === 'string' ? entry.value : pretty(entry.value)}</span>
            <span className="variable-row-actions">
              <button type="button" className="button quiet" disabled={busy} onClick={() => void copy(entry.key)}><Icon name="copy" size={13} /></button>
              <button type="button" className="button quiet danger-text" disabled={busy} onClick={() => void remove(entry)}>删除</button>
            </span>
          </li>)}
        </ul> : <p className="variable-empty">{!name ? '请先在运行环境中登记环境。'
          : entries ? '当前环境还没有变量，可直接在下方新增。' : '正在读取变量…'}</p>}
        <form className="variable-form" onSubmit={event => void submit(event)}>
          <p className="variable-form-title">新增变量</p>
          <label className="field">变量名<input required maxLength={80} value={draft.key} placeholder="例如 ORDER_ID"
            onChange={event => setDraft({ ...draft, key: event.target.value })} /></label>
          <label className="field">变量值<input required maxLength={4096} type={draft.secret ? 'password' : 'text'} autoComplete="off"
            value={draft.value} onChange={event => setDraft({ ...draft, value: event.target.value })} /></label>
          <label className="checkbox-label"><input type="checkbox" checked={draft.secret}
            onChange={event => setDraft({ ...draft, secret: event.target.checked })} />加密存储</label>
          <button className="button primary" disabled={busy || !name || !draft.key.trim() || !draft.value}>保存变量</button>
        </form>
      </div>
    </aside>
  </>
}
