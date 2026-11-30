import { useEffect, useState, type FormEvent } from 'react'
import { api, errorMessage, type Environment } from './api'
import { Empty, Notice } from './components'
import { Modal } from './Modal'
import { host } from './host'
import { useUnsavedChanges } from './unsaved'

const labels = { draft: '草稿', testing: '测试中', published: '已发布', archived: '已归档' }
const nextLabel = { draft: '开始测试', testing: '标记为已发布', published: '归档', archived: '' }
type Release = { version: string; name: string; owner: string; environment: string; status: keyof typeof labels; run_id?: number }

export function Releases({ projectId, environments }: { projectId: number; environments: Environment[] }) {
  const path = '/projects/' + projectId + '/releases'
  const [releases, setReleases] = useState<Release[]>()
  const [draft, setDraft] = useState<{ version: string; name: string; owner: string; environment: string; editing?: boolean }>()
  const [deleting, setDeleting] = useState<Release>()
  const [filter, setFilter] = useState('')
  const [working, setWorking] = useState(false)
  const [error, setError] = useState('')
  useUnsavedChanges(!!draft && !!(draft.version || draft.name || draft.owner))

  useEffect(() => {
    const controller = new AbortController()
    api<{ releases: Release[] }>(path, undefined, controller.signal)
      .then(value => { if (!controller.signal.aborted) setReleases(value.releases) })
      .catch(err => { if (!controller.signal.aborted) setError(errorMessage(err)) })
    return () => controller.abort()
  }, [path])

  async function mutate(payload: unknown) {
    setWorking(true)
    setError('')
    try { setReleases((await api<{ releases: Release[] }>(path, payload)).releases); setDraft(undefined); setDeleting(undefined) }
    catch (err) { setError(errorMessage(err)) }
    finally { setWorking(false) }
  }

  async function advance(item: Release) {
    try {
      if (await host.confirm('确认将「' + item.version + '」' + nextLabel[item.status] + '？')) {
        await mutate({ action: 'advance', version: item.version, status: item.status, confirmed: true })
      }
    } catch (err) { setError(errorMessage(err)) }
  }

  const visible = releases?.filter(item => !filter || item.status === filter) ?? []
  return <section className="panel">
    <div className="panel-heading"><div><h3>版本列表</h3><span className="subtle">{visible.length} 个版本</span></div>
      <div className="actions">
        <select aria-label="版本状态" value={filter} onChange={event => setFilter(event.target.value)}>
          <option value="">全部状态</option>{Object.entries(labels).map(([key, value]) => <option key={key} value={key}>{value}</option>)}
        </select>
        <button className="button primary" disabled={!releases || !!draft || working} onClick={() =>
          setDraft({ version: '', name: '', owner: '', environment: environments.find(item => item.authorized)?.name ?? environments[0]?.name ?? '' })}>新建版本</button>
      </div>
    </div>
    {!draft && !deleting && <Notice text={error} error />}
    {draft && <Modal title={draft.editing ? '编辑版本' : '新建版本'} close={() => { setDraft(undefined); setError('') }} busy={working}>
      <form className="environment-form" onSubmit={(event: FormEvent) => {
      event.preventDefault()
      void mutate({ action: draft.editing ? 'edit' : 'create', ...draft })
    }}>
      <label className="field">版本号<input autoFocus required readOnly={draft.editing} maxLength={100} value={draft.version} onChange={event => setDraft({ ...draft, version: event.target.value })} /></label>
      <label className="field">版本名称<input required maxLength={120} value={draft.name} onChange={event => setDraft({ ...draft, name: event.target.value })} /></label>
      <label className="field">负责人<input required maxLength={120} value={draft.owner} onChange={event => setDraft({ ...draft, owner: event.target.value })} /></label>
      <label className="field">基线环境<select required value={draft.environment} onChange={event => setDraft({ ...draft, environment: event.target.value })}>
        <option value="">请选择环境</option>{environments.map(item => <option key={item.name}>{item.name}</option>)}
      </select></label>
      <Notice text={error} error />
      <div className="modal-form-footer"><button className="button primary" disabled={working}>保存版本</button>
        <button type="button" className="button secondary" disabled={working} onClick={() => setDraft(undefined)}>取消</button></div>
    </form></Modal>}
    {deleting && <Modal title="删除版本" busy={working} close={() => { setDeleting(undefined); setError('') }}>
      <div className="environment-form"><p>确认删除草稿版本「{deleting.version}」？</p><Notice text={error} error />
        <div className="modal-form-footer"><button className="button secondary" disabled={working} onClick={() => { setDeleting(undefined); setError('') }}>取消</button>
          <button className="button danger" disabled={working} onClick={() => void mutate({ action: 'delete', version: deleting.version, confirmed: true })}>确认删除</button></div>
      </div>
    </Modal>}
    {visible.length ? <div className="table-scroll"><table>
      <thead><tr><th scope="col" className="record-key">版本号</th><th scope="col">版本名称</th><th>负责人</th><th>基线环境</th><th>状态</th><th className="release-actions-cell">操作</th></tr></thead>
      <tbody>{visible.map(item => <tr key={item.version}>
        <td className="record-key"><span className="badge blue mono">{item.version}</span></td><td><strong>{item.name || '—'}</strong></td>
        <td>{item.owner || '—'}</td><td>{item.environment || '—'}</td>
        <td><span className={'badge ' + (item.status === 'published' ? 'green' : 'slate')}>{labels[item.status]}</span></td>
        <td className="release-actions-cell"><div className="actions release-row-actions">
          {nextLabel[item.status] && <button className="button secondary" disabled={working || !!draft} onClick={() => void advance(item)}>{nextLabel[item.status]}</button>}
          <select aria-label={'更多操作 · ' + item.version} value="" disabled={working} onChange={event => {
            switch (event.currentTarget.value) {
              case 'matrix': location.hash = '#requirements?project=' + projectId + '&view=matrix&release=' + encodeURIComponent(item.version); break
              case 'report': location.hash = '#runs?project=' + projectId + '&run=' + item.run_id; break
              case 'edit': setError(''); setDraft({ ...item, editing: true }); break
              case 'delete': setError(''); setDeleting(item); break
            }
          }}>
            <option value="" disabled>更多操作</option>
            <option value="matrix">查看追溯矩阵</option>
            {item.run_id && <option value="report">查看发布依据</option>}
            {item.status === 'draft' && <><option value="edit">编辑版本</option><option value="delete">删除版本</option></>}
          </select>
        </div></td>
      </tr>)}</tbody>
    </table></div> : <Empty title={releases ? '暂无符合条件的版本' : error ? '无法读取发布版本' : '正在加载版本…'} />}
  </section>
}
