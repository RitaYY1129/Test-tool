import { useEffect, useId, useState, type FormEvent, type ReactNode } from 'react'
import { api, errorMessage, type Environment, type Project } from './api'
import { Empty, Icon, Notice } from './components'
import { Modal } from './Modal'
import { useUnsavedChanges } from './unsaved'

export function Projects({ projects, current, open, onRename, onDelete, create, context, environment, environments, configurationReady, children }: {
  projects: Project[]; current?: number; open: (id: number) => void; onRename: (project: Project) => void
  onDelete: (id: number) => void; create: () => void; context: ReactNode; environment?: Environment; environments: Environment[]; configurationReady: boolean; children: ReactNode
}) {
  const [query, setQuery] = useState('')
  const [expanded, setExpanded] = useState(false)
  const [active, setActive] = useState(-1)
  const [dialog, setDialog] = useState<'edit' | 'delete'>()
  const optionsId = useId()
  const project = projects.find(item => item.id === current)
  const matching = projects.filter(item => item.name.toLowerCase().includes(query.trim().toLowerCase()))
  const option = matching[active]
  function choose(id: number) { setExpanded(false); open(id) }
  return <div className="request-content project-center">
    <section className="panel">
      <div className="panel-heading workspace-list-toolbar"><div><h3>项目列表</h3><span className="subtle">{projects.length} 个项目</span></div><div className="actions">
      {!!projects.length && <div className="project-combobox">
        <div className="search"><Icon name="search" size={16} />
          <input role="combobox" aria-label="选择管理的项目" aria-autocomplete="list" aria-expanded={expanded}
            aria-controls={expanded ? optionsId : undefined} aria-activedescendant={expanded && option ? optionsId + '-' + option.id : undefined}
            value={expanded ? query : project?.name ?? ''} placeholder="输入项目名称" onFocus={() => { setQuery(''); setExpanded(true); setActive(-1) }}
            onClick={() => { if (!expanded) { setQuery(''); setExpanded(true); setActive(-1) } }}
            onBlur={() => setExpanded(false)} onChange={event => { setQuery(event.target.value); setActive(0); setExpanded(true) }}
            onKeyDown={event => {
              if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
                event.preventDefault(); setExpanded(true)
                setActive(index => Math.max(0, Math.min(matching.length - 1, index + (event.key === 'ArrowDown' ? 1 : -1))))
              } else if (event.key === 'Enter' && expanded && option) {
                event.preventDefault(); choose(option.id)
              } else if (event.key === 'Escape') setExpanded(false)
            }} /><Icon name="chevron" size={13} />
        </div>
        {expanded && <div className="panel project-options" role="listbox" id={optionsId}>
          {matching.map((item, index) => <div className={'button quiet project-option' + (active === index ? ' highlight' : '')}
            id={optionsId + '-' + item.id} key={item.id} role="option" aria-selected={item.id === current}
            onMouseDown={event => event.preventDefault()} onClick={() => choose(item.id)}>{item.name}</div>)}
          {!matching.length && <p className="subtle">没有匹配的项目</p>}
        </div>}
      </div>}
      <button className="button primary" onClick={create}><Icon name="plus" size={16} />新建项目</button>
      </div></div>
    </section>
    <div className="request-content project-detail">
      {project ? <>
        <section className="panel project-identity">
          <div className="panel-heading"><div><h3>{project.name}</h3><span className="subtle">项目 #{project.id}</span></div>
            <div className="actions"><button className="button secondary" disabled={!configurationReady} onClick={() => setDialog('edit')}>编辑项目</button>
              <button className="button danger" onClick={() => setDialog('delete')}>删除项目</button></div></div>
          {context}
        </section>
        {children ?? <Empty title="正在加载项目概览…" />}
        {dialog && <ProjectChange key={project.id + dialog} project={project} environment={environment} environments={environments} deleting={dialog === 'delete'} close={() => setDialog(undefined)}
          onRename={onRename} onDelete={onDelete} />}
      </> : <section className="panel"><Empty title="选择项目查看概览" /></section>}
    </div>
  </div>
}

type ReleaseSettings = { version: string; name: string; owner: string; environment: string; status: string }

function ProjectChange({ project, environment, environments, deleting, close, onRename, onDelete }: { project: Project; deleting: boolean;
  environment?: Environment; environments: Environment[];
  close: () => void; onRename: (project: Project) => void; onDelete: (id: number) => void }) {
  const [name, setName] = useState(deleting ? '' : project.name)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState({ text: '', error: false })
  const [address, setAddress] = useState(environment?.base_url ?? '')
  const [uiAddress, setUiAddress] = useState(environment?.ui_base_url ?? '')
  const [authorized, setAuthorized] = useState(environment?.authorized ?? false)
  const [releases, setReleases] = useState<ReleaseSettings[]>()
  const [original, setOriginal] = useState<ReleaseSettings>()
  const [release, setRelease] = useState<ReleaseSettings>({ version: '', name: '', owner: '', environment: environment?.name ?? '', status: 'draft' })
  const envChanged = !!environment && (address !== environment.base_url || uiAddress !== (environment.ui_base_url ?? '') || authorized !== environment.authorized)
  const releaseChanged = original ? ['version', 'name', 'owner', 'environment'].some(key => release[key as keyof ReleaseSettings] !== original[key as keyof ReleaseSettings])
    : !!(release.version.trim() || release.name.trim() || release.owner.trim())
  const dirty = deleting ? !!name : name !== project.name || envChanged || releaseChanged
  useUnsavedChanges(dirty)

  useEffect(() => {
    if (deleting) return
    const controller = new AbortController()
    api<{ releases: ReleaseSettings[] }>('/projects/' + project.id + '/releases', undefined, controller.signal).then(data => {
      if (controller.signal.aborted) return
      setReleases(data.releases)
      const selected = data.releases.find(item => item.status === 'draft') ?? data.releases.at(-1)
      if (selected) { setOriginal(selected); setRelease(selected) }
    }).catch(error => { if (!controller.signal.aborted) setNotice({ text: errorMessage(error), error: true }) })
    return () => controller.abort()
  }, [deleting, project.id])

  async function rename(event: FormEvent) {
    event.preventDefault()
    setBusy(true)
    setNotice({ text: '', error: false })
    try {
      const path = '/projects/' + project.id
      if (deleting) {
        await api(path + '/delete', { name })
        onDelete(project.id)
      } else onRename(await api<Project>(path + '/project-settings', {
        name, ...(envChanged ? { environment: { name: environment?.name, base_url: address, ui_base_url: uiAddress, authorized } } : {}),
        ...(releaseChanged ? { release: { ...release, editing: !!original } } : {}),
      }))
      close()
    } catch (error) { setNotice({ text: errorMessage(error), error: true }) }
    finally { setBusy(false) }
  }

  return <Modal title={deleting ? '删除项目' : '编辑项目'} close={close} busy={busy}>
    <form className="environment-form" onSubmit={event => void rename(event)}>
      {deleting && <p>删除「{project.name}」会移除其环境、用例、版本和执行记录。请输入项目名称确认。</p>}
      <label className="field">{deleting ? '确认项目名称' : '项目名称'}<input autoFocus required maxLength={120} value={name} onChange={event => setName(event.target.value)} /></label>
      {!deleting && <>
        <h3>运行环境</h3>
        <div className="new-project-environment">
          <label className="field">环境名称<input readOnly value={environment?.name ?? ''} /></label>
          <label className="field">API 测试地址<input type="url" required={envChanged && !uiAddress.trim()} disabled={!environment} value={address}
            onChange={event => { setAddress(event.target.value); setAuthorized(false) }} /></label>
          <label className="field">UI 客户端地址<input type="url" disabled={!environment} value={uiAddress} placeholder="留空沿用 API 地址"
            onChange={event => { setUiAddress(event.target.value); setAuthorized(false) }} /></label>
          <label className="checkbox-label"><input type="checkbox" disabled={!(address.trim() || uiAddress.trim())} checked={authorized} onChange={event => setAuthorized(event.target.checked)} />确认填写的地址均为授权测试环境</label>
        </div>
        <h3>发布版本</h3>
        {(releases?.length ?? 0) > 1 && <label className="field">选择项目版本<select value={original?.version ?? ''} onChange={event => {
          const selected = releases?.find(item => item.version === event.target.value)
          if (selected) { setOriginal(selected); setRelease(selected) }
        }}>{releases?.map(item => <option key={item.version} value={item.version}>{item.version} · {item.name}</option>)}</select></label>}
        <div className="new-project-environment">
          <label className="field">版本号<input required={releaseChanged} disabled={!releases} readOnly={!!original} value={release.version} maxLength={100} onChange={event => setRelease({ ...release, version: event.target.value })} /></label>
          <label className="field">版本名称<input required={releaseChanged} disabled={!releases || release.status !== 'draft'} value={release.name} maxLength={120} onChange={event => setRelease({ ...release, name: event.target.value })} /></label>
          <label className="field">负责人<input required={releaseChanged} disabled={!releases || release.status !== 'draft'} value={release.owner} maxLength={120} onChange={event => setRelease({ ...release, owner: event.target.value })} /></label>
          <label className="field">基线环境<select required={releaseChanged} disabled={!releases || release.status !== 'draft'} value={release.environment} onChange={event => setRelease({ ...release, environment: event.target.value })}>
            <option value="">请选择环境</option>{environments.map(item => <option key={item.name}>{item.name}</option>)}
          </select></label>
        </div>
      </>}
      <Notice text={notice.text} error={notice.error} />
      <div className="modal-form-footer"><button type="button" className="button secondary" disabled={busy} onClick={close}>取消</button>
        <button className={'button ' + (deleting ? 'danger' : 'primary')} disabled={busy || !name.trim() || (deleting ? name.trim() !== project.name : !dirty)}>{deleting ? '确认删除' : '保存项目'}</button></div>
    </form>
  </Modal>
}
