import { StrictMode, useCallback, useEffect, useState, type FormEvent, type MouseEvent } from 'react'
import { createRoot } from 'react-dom/client'
import { api, errorMessage, pretty, type Environment, type Overview, type Project, type Run } from './api'
import { Empty, Icon, JsonInput, Notice, ViewTabs, useEditorFocus } from './components'
import { Modal } from './Modal'
import { host } from './host'
import { CaseLibrary, RunHistory } from './Library'
import { RequestPanel } from './RequestPanel'
import { Scenarios } from './Scenarios'
import { Coverage } from './Coverage'
import { DomainCases } from './DomainCases'
import { Projects } from './Projects'
import { DataFactory } from './DataFactory'
import { Suites } from './Suites'
import { SuiteSchedules } from './SuiteSchedules'
import { ApiCaseEditor, CaseCatalog } from './CaseWorkspace'
import { Releases } from './Releases'
import { Trends } from './Trends'
import { Compatibility } from './Compatibility'
import { EnvironmentVariables } from './EnvironmentVariables'
import { BrowserEvidence } from './BrowserEvidence'
import { Reconciliation } from './Reconciliation'
import { ValidationWorkspace } from './ValidationWorkspace'
import { Reliability } from './Reliability'
import { IndustrialRead } from './IndustrialRead'
import { Workbench, executionResult, type WorkbenchData } from './Workbench'
import { ExecutionNodes, Integrations, SystemSettings } from './PlatformSettings'
import { hasUnsavedChanges, useUnsavedChanges } from './unsaved'
import './style.css'

const pages = [
  { id: 'workspace', label: '工作台首页', icon: 'home' },
  { id: 'settings', label: '环境与变量', icon: 'folder' },
  { id: 'projects', label: '项目概览', icon: 'folder' },
  { id: 'requirements', label: '需求管理', icon: 'cases' },
  { id: 'releases', label: '发布版本管理', icon: 'history' },
  { id: 'defects', label: '缺陷管理', icon: 'cases' },
  { id: 'requests', label: '接口管理', icon: 'request' },
  { id: 'cases', label: '接口用例', icon: 'cases' },
  { id: 'api-reports', label: '接口报告', icon: 'history' },
  { id: 'api-case-edit', label: '接口用例编辑', icon: 'cases' },
  { id: 'suites', label: '测试计划', icon: 'cases' },
  { id: 'ui-workbench', label: 'UI 工作台与报告', icon: 'browser' },
  { id: 'web', label: 'UI 用例', icon: 'browser' },
  { id: 'ui-case-edit', label: 'UI 用例编辑', icon: 'browser' },
  { id: 'scenarios', label: '统一用例库', icon: 'cases' },
  { id: 'scenario-edit', label: '混编用例编辑', icon: 'cases' },
  { id: 'compat-matrix', label: '兼容矩阵', icon: 'browser' },
  { id: 'compat-runs', label: '兼容执行与报告', icon: 'history' },
  { id: 'visual-baselines', label: '基线图管理', icon: 'browser' },
  { id: 'visual-review', label: '视觉对比与差异审核', icon: 'browser' },
  { id: 'a11y-scans', label: '无障碍扫描', icon: 'browser' },
  { id: 'a11y-issues', label: '违规与修复追踪', icon: 'cases' },
  { id: 'erp', label: '数据用例与 SQL 校验', icon: 'cases' },
  { id: 'data-reconciliation', label: '对账与数据对比', icon: 'cases' },
  { id: 'industrial', label: '联锁信号验证', icon: 'request' },
  { id: 'fault-injection', label: '故障注入', icon: 'request' },
  { id: 'reliability-runs', label: '长稳与恢复验证', icon: 'history' },
  { id: 'performance', label: '性能场景', icon: 'history' },
  { id: 'perf-reports', label: '性能执行与报告', icon: 'history' },
  { id: 'data', label: '测试数据管理', icon: 'folder' },
  { id: 'nodes', label: '执行节点与设备', icon: 'folder' },
  { id: 'runs', label: '执行报告', icon: 'history' },
  { id: 'analytics', label: '趋势与 Flaky 分析', icon: 'history' },
  { id: 'coverage', label: '覆盖与质量', icon: 'history' },
  { id: 'ci', label: 'CI 集成', icon: 'request' },
  { id: 'system', label: '系统设置', icon: 'folder' },
] as const

type Section = typeof pages[number]['id']
type NavGroup = { label: string; icon: string; sections: Section[] }
const deliveryGroups: { label: string; sections: Section[] }[] = [
  { label: '执行与报告', sections: ['suites', 'runs', 'analytics', 'defects'] },
  { label: '质量度量', sections: ['coverage'] },
  { label: '测试资源', sections: ['data', 'settings', 'nodes'] },
  { label: '系统管理', sections: ['ci', 'system'] },
]
const groups: NavGroup[] = [
  { label: '工作台', icon: 'home', sections: ['workspace'] },
  { label: '项目中心', icon: 'folder', sections: ['projects', 'requirements', 'releases'] },
  { label: '交付与管理', icon: 'history', sections: deliveryGroups.flatMap(item => item.sections) },
  { label: '接口测试', icon: 'request', sections: ['requests', 'cases', 'api-case-edit', 'api-reports'] },
  { label: 'UI 自动化', icon: 'browser', sections: ['ui-workbench', 'web', 'ui-case-edit'] },
  { label: '全链路混编', icon: 'cases', sections: ['scenarios', 'scenario-edit'] },
  { label: '兼容性测试', icon: 'browser', sections: ['compat-matrix', 'compat-runs'] },
  { label: '视觉回归', icon: 'browser', sections: ['visual-baselines', 'visual-review'] },
  { label: '无障碍测试', icon: 'browser', sections: ['a11y-scans', 'a11y-issues'] },
  { label: '性能测试', icon: 'history', sections: ['performance', 'perf-reports'] },
  { label: '数据测试', icon: 'cases', sections: ['erp', 'data-reconciliation'] },
  { label: '可靠性测试', icon: 'request', sections: ['fault-injection', 'reliability-runs', 'industrial'] },
]

const navigationDividers: Partial<Record<string, string>> = {
  '工作台': '工作区',
  '接口测试': '测试模块',
}
const editorSections: Section[] = ['api-case-edit', 'ui-case-edit', 'scenario-edit']
const emptyNewEnvironment = { enabled: true, name: '', base_url: '', ui_base_url: '', authorized: false }
const emptyNewRelease = { enabled: true, version: '', name: '', owner: '' }
const systemViews = [
  { id: '', title: '系统设置' }, { id: 'contract', title: '契约校验' },
  { id: 'security', title: '安全台账' }, { id: 'extensions', title: '规则与 API' },
] as const

function navigation() {
  const [section, query] = location.hash.slice(1).split('?', 2)
  const params = new URLSearchParams(query)
  const positiveInt = (key: string) => {
    const value = Number(params.get(key))
    return Number.isSafeInteger(value) && value > 0 ? value : undefined
  }
  const caseId = positiveInt('case')
  const view = params.get('view') ?? ''
  const destination = section === 'project-settings' ? 'projects' : section === 'elements' || section === 'ui-reports' ? 'ui-workbench'
    : section === 'web' && caseId ? 'ui-case-edit' : section === 'scenarios' && caseId ? 'scenario-edit' : section
  return { page: pages.find(page => page.id === destination) ?? pages[0],
    project: positiveInt('project'), run: positiveInt('run'), caseId, suiteId: positiveInt('suite'), view,
    module: params.get('module') ?? '', legacyProject: params.get('legacy-project') ?? '', legacyCase: params.get('legacy-case') ?? '',
    endpoint: positiveInt('endpoint'), release: params.get('release') ?? '', item: params.get('item') ?? '' }
}

function App() {
  const [nav, setNav] = useState(navigation)
  const page = nav.page
  const [projects, setProjects] = useState<Project[]>([])
  const [projectId, setProjectId] = useState<number>()
  const [creating, setCreating] = useState(false)
  const [projectInput, focusProject] = useEditorFocus(false)
  const beginProject = () => { setCreating(true); focusProject() }
  const [projectName, setProjectName] = useState('')
  const [newEnvironment, setNewEnvironment] = useState(emptyNewEnvironment)
  const [newRelease, setNewRelease] = useState(emptyNewRelease)
  const [working, setWorking] = useState(false)
  const [projectError, setProjectError] = useState('')
  useUnsavedChanges(creating && Boolean(projectName.trim() || newEnvironment.enabled || newRelease.enabled))
  const [error, setError] = useState('')
  const [workbench, setWorkbench] = useState<WorkbenchData>()
  const [connection, setConnection] = useState<'connecting' | 'online' | 'offline'>('connecting')
  const [expansion, setExpansion] = useState<{ group: string; open: boolean }>()
  const [showNavigation, setShowNavigation] = useState(false)
  const [overview, setOverview] = useState<{ projectId: number; data: Overview }>()
  const [overviewError, setOverviewError] = useState<{ projectId: number; text: string }>()
  const [environmentNames, setEnvironmentNames] = useState<Record<number, string>>({})
  const [editorTitle, setEditorTitle] = useState<{ key: string; name: string }>()
  const editorKey = [projectId, page.id, nav.caseId, nav.legacyProject, nav.legacyCase].join(':')
  const setTitle = useCallback((name: string) => setEditorTitle({ key: editorKey, name }), [editorKey])

  useEffect(() => {
    const controller = new AbortController()
    api<{ projects: Project[] }>('/projects', undefined, controller.signal).then(({ projects }) => {
      setProjects(projects)
      const requested = navigation().project ?? Number(localStorage.getItem('testpilot.project'))
      setProjectId(previous => projects.some(project => project.id === previous) ? previous
        : projects.find(project => project.id === requested)?.id ?? projects[0]?.id)
    }).catch(error => { if (!controller.signal.aborted) setError(errorMessage(error)) })
    const onHash = () => setNav(navigation())
    window.addEventListener('hashchange', onHash)
    return () => { controller.abort(); window.removeEventListener('hashchange', onHash) }
  }, [])

  useEffect(() => {
    if (nav.project && projects.some(project => project.id === nav.project)) setProjectId(nav.project)
  }, [nav.project, projects])

  useEffect(() => {
    if (projectId) localStorage.setItem('testpilot.project', String(projectId))
  }, [projectId])

  useEffect(() => {
    const controller = new AbortController()
    async function poll() {
      try {
        const data = await api<WorkbenchData>('/workbench', undefined, controller.signal)
        if (!controller.signal.aborted) { setWorkbench(data); setConnection('online') }
      } catch {
        if (!controller.signal.aborted) setConnection('offline')
      }
    }
    void poll()
    const timer = window.setInterval(poll, 5000)
    return () => { controller.abort(); window.clearInterval(timer) }
  }, [nav])

  useEffect(() => {
    if (!projectId) return
    const controller = new AbortController()
    api<Overview>('/projects/' + projectId, undefined, controller.signal).then(data => {
      if (!controller.signal.aborted) setOverview({ projectId, data })
    }).catch(err => { if (!controller.signal.aborted) setOverviewError({ projectId, text: errorMessage(err) }) })
    return () => controller.abort()
  }, [projectId])

  async function switchProject(id: number, section = page.id) {
    if (!id) return
    if (id === projectId && section === page.id) return
    if (hasUnsavedChanges() && !(await host.confirm('当前修改尚未保存。是否切换项目？'))) return
    setProjectId(id)
    location.hash = section + '?project=' + id
  }

  function guardNavigation(event: MouseEvent<HTMLDivElement>) {
    if (!hasUnsavedChanges() || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return
    const link = (event.target as Element | null)?.closest('a[href^="#"]')
    const destination = link?.getAttribute('href')
    if (!destination || destination === '#main-content' || destination === location.hash) return
    event.preventDefault()
    void host.confirm('当前修改尚未保存。是否离开？').then(confirmed => {
      if (confirmed) location.hash = destination
    }).catch(err => setError(errorMessage(err)))
  }

  async function createProject(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setWorking(true)
    setProjectError('')
    try {
      const name = projectName.trim()
      const { enabled, ...environment } = newEnvironment
      const { enabled: initialRelease, ...release } = newRelease
      const { id } = await api<{ id: number }>('/projects', { name, ...(enabled ? { environment } : {}), ...(initialRelease ? { release } : {}) })
      setProjects(previous => [{ id, name }, ...previous])
      setProjectId(id)
      closeProjectForm()
      location.hash = 'projects?project=' + id
    } catch (error) { setProjectError(errorMessage(error)) }
    finally { setWorking(false) }
  }

  const project = projects.find(item => item.id === projectId)
  const data = overview?.projectId === projectId ? overview?.data : undefined
  const environment = data?.environments.find(item => item.name === environmentNames[projectId ?? 0]) ??
    data?.environments.find(item => item.authorized && (item.base_url || item.ui_base_url)) ?? data?.environments[0]
  const selectEnvironment = (name: string) => {
    if (projectId) setEnvironmentNames(previous => ({ ...previous, [projectId]: name }))
  }
  const refresh = async () => {
    if (!projectId) return
    const updated = await api<Overview>('/projects/' + projectId)
    setOverview(current => current?.projectId === projectId ? { projectId, data: updated } : current)
  }
  const deliveryGroup = deliveryGroups.find(item => item.sections.includes(page.id))
  const group = groups.find(item => item.sections.includes(page.id)) ?? groups[0]
  const currentEditor = editorTitle?.key === editorKey ? editorTitle.name : ''
  const faultRun = workbench?.recent.find(run => run.status === 'running' && run.summary.domain === 'fault')
  const waitingForProject = nav.project !== projectId && projects.some(item => item.id === nav.project)
  useEffect(() => {
    setExpansion(undefined)
    setShowNavigation(false)
  }, [group.label, page.id])
  function closeProjectForm() {
    setCreating(false)
    setProjectName('')
    setNewEnvironment(emptyNewEnvironment)
    setNewRelease(emptyNewRelease)
    setProjectError('')
  }
  useEffect(closeProjectForm, [page.id])
  function projectDeleted(id: number) {
    const remaining = projects.filter(item => item.id !== id)
    setProjects(remaining)
    if (projectId === id) {
      const next = remaining[0]?.id
      setProjectId(next)
      if (!next) localStorage.removeItem('testpilot.project')
      location.hash = 'projects' + (next ? '?project=' + next : '')
    }
  }
  const href = (section: Section) => '#' + section + (projectId ? '?project=' + projectId : '')
  return <div className="app-shell" onClickCapture={guardNavigation}>
    <a className="skip-to-main" href="#main-content" onClick={event => {
      event.preventDefault()
      document.getElementById('main-content')?.focus()
    }}>跳到主内容</a>
    <aside className={'sidebar' + (showNavigation ? ' nav-visible' : '')}>
      <div className="sidebar-head">
        <a className="brand" href="#workspace"><span className="brand-icon"><Icon name="request" size={21} /></span><span>TestPilot<span className="brand-ai"> AI</span></span></a>
        <button className="button secondary navigation-toggle" type="button" aria-expanded={showNavigation}
          aria-controls="primary-navigation" onClick={() => setShowNavigation(value => !value)}>菜单</button>
      </div>
      <nav aria-label="主导航" id="primary-navigation" className="navigation-groups">
        {groups.map((item, index) => {
          const open = expansion ? expansion.group === item.label && expansion.open : group === item
          const direct = item.sections[0] === 'workspace' || item.sections[0] === 'coverage'
          return <div className="navigation-group" key={item.label}>
            {navigationDividers[item.label] && <p className="navigation-divider">{navigationDividers[item.label]}</p>}
            {direct ? <a className="navigation-heading" href={href(item.sections[0])} aria-current={group === item ? 'page' : undefined}>
              <Icon name={item.icon} size={17} /><span>{item.label}</span>
            </a> : <button type="button" className="navigation-heading" aria-expanded={open} aria-controls={'navigation-' + index}
              onClick={() => setExpansion({ group: item.label, open: !open })}>
              <Icon name={item.icon} size={17} /><span>{item.label}</span><Icon name="chevron" size={13} />
            </button>}
            {!direct && <div id={'navigation-' + index} className="navigation-links" hidden={!open}>
              {item.sections[0] === 'suites' ? <div className="delivery-navigation">
                {deliveryGroups.map(delivery => delivery.sections.length === 1 ?
                  <a className="side-link" key={delivery.label} href={href(delivery.sections[0])} aria-current={delivery === deliveryGroup ? 'page' : undefined}>{delivery.label}</a> :
                  <details key={delivery.label} open={delivery === deliveryGroup}>
                    <summary className="side-link delivery-row" data-current={delivery === deliveryGroup || undefined}>{delivery.label}</summary>
                    <div>{delivery.sections.map(section => <a key={section} className="side-link" href={href(section)}
                      aria-current={section === page.id ? 'page' : undefined}>{pages.find(route => route.id === section)?.label}</a>)}</div>
                  </details>)}
              </div> : item.sections.filter(section => section !== 'ui-case-edit' && (!editorSections.includes(section) || section === page.id)).map(section => <a key={section} href={href(section)} className="side-link"
                aria-current={section === page.id || (section === 'web' && page.id === 'ui-case-edit') ? 'page' : undefined}>{pages.find(route => route.id === section)?.label}</a>)}
            </div>}
          </div>
        })}
      </nav>
      <div className="sidebar-footer"><span className={'status-dot ' + connection} />{connection === 'online' ? '引擎在线' : connection === 'offline' ? '引擎已断开' : '正在连接引擎'}</div>
    </aside>
    <div className="app-main">
      <header className="workspace-header">
        <h1 className="workspace-title">{page.id === 'ui-case-edit' ? 'UI 用例' : page.label}{page.id !== 'ui-case-edit' && currentEditor && ' · ' + currentEditor}</h1>
        <div className="workspace-selectors" role="group" aria-label="项目与环境">
          <select value={projectId ?? ''} aria-label="当前项目" title={project?.name} onChange={event => {
            void switchProject(Number(event.target.value)).catch(err => setError(errorMessage(err)))
          }}>
            {!projectId && <option value="">选择项目</option>}
            {projects.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
          </select>
          <select value={environment?.name ?? ''} aria-label="运行环境" title={environment?.name}
            disabled={!data?.environments.length} onChange={async event => {
              const value = event.target.value
              try {
                if (!hasUnsavedChanges() || await host.confirm('当前修改尚未保存。是否切换环境？')) selectEnvironment(value)
              } catch (err) { setError(errorMessage(err)) }
            }}>
            {!environment && <option value="">暂无环境</option>}
            {data?.environments.map(item => <option value={item.name} key={item.name}>{item.name}</option>)}
          </select>
        </div>
      </header>
      {faultRun && <aside className="active-fault" aria-label="运行中的故障演练">
        <span>故障演练运行中，仅影响该任务的测试浏览器。</span>
        <a className="table-link" href={'#runs?project=' + faultRun.project_id + '&run=' + faultRun.id + '&view=active'}>查看或停止</a>
      </aside>}
      <main className="page" id="main-content" tabIndex={-1}>
        {connection !== 'online' && <Notice text={connection === 'offline' ? '本地测试引擎已断开，正在尝试重连。' : '正在连接本地测试引擎…'} error={connection === 'offline'} />}
        <Notice text={error} error />
        {creating && <Modal title="新建项目" close={closeProjectForm} busy={working}>
        <form className="new-project" onSubmit={createProject}>
          <Notice text={projectError} error />
          <fieldset disabled={working} className="new-project-fields">
            <label className="field">项目名称<input ref={projectInput} maxLength={120} value={projectName} onChange={event => setProjectName(event.target.value)} required /></label>
            <label className="checkbox-label"><input type="checkbox" checked={newEnvironment.enabled} onChange={event => setNewEnvironment({ ...newEnvironment, enabled: event.target.checked })} />同时新建运行环境</label>
            {newEnvironment.enabled && <div className="new-project-environment">
              <label className="field">环境名称<input required maxLength={100} value={newEnvironment.name} onChange={event => setNewEnvironment({ ...newEnvironment, name: event.target.value })} placeholder="例如 联调环境" /></label>
              <label className="field">API 测试地址<input type="url" required={!newEnvironment.ui_base_url.trim()} value={newEnvironment.base_url} onChange={event => setNewEnvironment({ ...newEnvironment, base_url: event.target.value, authorized: false })} /></label>
              <label className="field">UI 客户端地址<input type="url" value={newEnvironment.ui_base_url} onChange={event => setNewEnvironment({ ...newEnvironment, ui_base_url: event.target.value, authorized: false })} placeholder="留空沿用 API 地址" /></label>
              <label className="checkbox-label"><input type="checkbox" checked={newEnvironment.authorized} onChange={event => setNewEnvironment({ ...newEnvironment, authorized: event.target.checked })} />确认填写的地址均为授权测试环境</label>
            </div>}
            <label className="checkbox-label"><input type="checkbox" checked={newRelease.enabled} onChange={event => setNewRelease({ ...newRelease, enabled: event.target.checked })} />同时登记发布版本</label>
            {newRelease.enabled && <div className="new-project-environment">
              <label className="field">版本号<input required maxLength={100} value={newRelease.version} onChange={event => setNewRelease({ ...newRelease, version: event.target.value })} placeholder="例如 V1.0" /></label>
              <label className="field">版本名称<input required maxLength={120} value={newRelease.name} onChange={event => setNewRelease({ ...newRelease, name: event.target.value })} /></label>
              <label className="field">负责人<input required maxLength={120} value={newRelease.owner} onChange={event => setNewRelease({ ...newRelease, owner: event.target.value })} /></label>
              <label className="field">基线环境<input readOnly value={(newEnvironment.enabled && newEnvironment.name.trim()) || '测试环境'} /></label>
            </div>}
            <div className="modal-form-footer"><button type="button" className="button secondary" onClick={closeProjectForm}>取消</button>
              <button className="button primary" disabled={!projectName.trim()}>{working ? '创建中…' : '创建项目'}</button></div>
          </fieldset>
        </form></Modal>}
        {page.id === 'workspace' ? <Workbench data={workbench} projectId={projectId} createProject={beginProject} />
          : page.id === 'ci' ? <Integrations key={projectId} projectId={projectId} />
          : page.id === 'nodes' && projectId ? <ExecutionNodes key={projectId} projectId={projectId} connection={connection} />
          : page.id === 'system' ? <>
            {projectId && <div className="view-controls"><ViewTabs label="系统工具" selected={nav.view}
              options={systemViews.map(item => ({ value: item.id, label: item.title, href: href('system') + (item.id ? '&view=' + item.id : '') }))} /></div>}
            {projectId && (nav.view === 'contract' || nav.view === 'security' || nav.view === 'extensions')
              ? <ValidationWorkspace key={projectId + ':' + nav.view} projectId={projectId} view={nav.view} />
              : <SystemSettings connection={connection} />}
          </>
          : page.id === 'projects' ? <Projects projects={projects} current={projectId} open={id => { void switchProject(id, page.id).catch(err => setError(errorMessage(err))) }}
          onRename={item => { setProjects(previous => previous.map(project => project.id === item.id ? { ...project, ...item } : project)); void refresh().catch(err => setError(errorMessage(err))) }}
          environment={environment} environments={data?.environments ?? []} configurationReady={!!data}
          onDelete={projectDeleted} create={beginProject} context={<dl className="project-overview-context">
            <div><dt>当前环境</dt><dd>{environment?.name || '未配置'}</dd></div>
            <div><dt>被测版本</dt><dd>{environment?.version || '未登记'}</dd></div>
            <div><dt>环境负责人</dt><dd>{environment?.owner || '未登记'}</dd></div>
          </dl>}>
            {project && data && <ProjectOverview key={project.id} projectId={project.id} overview={data} />}
          </Projects>
          : project && data && !waitingForProject ? <Workspace key={project.id} project={project} nav={nav} overview={data} environment={environment}
            refresh={refresh} selectEnvironment={selectEnvironment} setTitle={setTitle} />
          : project ? <section className="panel"><Empty title={overviewError?.projectId === project.id ? overviewError.text : '正在加载项目…'} /></section>
          : <section className="panel"><Empty title="先创建你的测试项目">在项目中管理接口、环境、用例和运行记录。</Empty></section>}
      </main>
    </div>
  </div>
}

function Workspace({ project, nav, overview, environment, refresh, selectEnvironment, setTitle }: {
  project: Project; nav: ReturnType<typeof navigation>; overview: Overview; environment?: Environment
  refresh: () => Promise<void>; selectEnvironment: (name: string) => void
  setTitle: (name: string) => void
}) {
  const path = '/projects/' + project.id
  const page = nav.page.id
  const { view, release, item } = nav
  const scopedLink = !nav.project || nav.project === project.id
  const { run: runId, caseId, suiteId, endpoint } = scopedLink ? nav : {} as Partial<typeof nav>

  function openRun(id: number, module = nav.module, runView = '') {
    const destination = page === 'ui-case-edit' || page === 'web' || page === 'ui-workbench' ? 'ui-workbench'
      : page === 'cases' || page === 'api-case-edit' ? 'api-reports'
      : ['perf-reports', 'compat-runs', 'api-reports'].includes(page) ? page : 'runs'
    location.hash = destination + '?project=' + project.id + '&run=' + id
      + (module ? '&module=' + encodeURIComponent(module) : '') + (runView ? '&view=' + runView : '')
  }
  function closeEditor(section: Section) {
    void (async () => {
      if (hasUnsavedChanges() && !await host.confirm('当前修改尚未保存。是否关闭窗口？')) return
      location.hash = section + '?project=' + project.id
    })()
  }
  function views(section: Section, items: [string, string][]) {
    return items.map(([value, label]) => ({ value, label, href: '#' + section + '?project=' + project.id + (value ? '&view=' + value : '') }))
  }

  return <>
    {page === 'settings' && <>
      <div className="view-controls"><ViewTabs label="环境与变量视图" selected={view}
        options={views('settings', [['', '运行环境'], ['variables', '变量'], ['accounts', '账号池']])} /></div>
      {view === 'variables' ? <EnvironmentVariables key={environment?.name} projectId={project.id} environment={environment} /> :
      <EnvironmentForm key={environment?.name + ':' + view} path={path} environment={environment} environments={overview.environments}
        refresh={refresh} accounts={view === 'accounts'} creating={view === 'new'} newHref={'#settings?project=' + project.id + '&view=new'}
        useEnvironment={selectEnvironment} close={() => closeEditor('settings')} onCreated={name => {
          selectEnvironment(name)
          location.hash = 'settings?project=' + project.id
        }} />}
    </>}
    {page === 'requests' && <RequestPanel key={endpoint} projectId={project.id} initialEndpoint={endpoint}
      endpoints={overview.endpoints} environment={environment} templates={overview.templates}
      importAction={<OpenApiImport projectPath={path} refresh={refresh} />} />}
    {page === 'cases' && <CaseLibrary key={view + ':' + caseId} caseId={caseId} draftOnly={view === 'draft'} projectId={project.id} endpoints={overview.endpoints} environment={environment} openRun={openRun} />}
    {page === 'api-case-edit' && <>
      <CaseLibrary projectId={project.id} endpoints={overview.endpoints} environment={environment} openRun={openRun} draftOnly={false} />
      <ApiCaseEditor key={caseId} projectId={project.id} caseId={caseId} onTitle={setTitle} close={() => closeEditor('cases')} />
    </>}
    {page === 'suites' && <>
      <div className="view-controls"><ViewTabs label="测试计划视图" selected={view} options={views('suites', [['', '套件'], ['scheduled', '定时任务']])} /></div>
      {view === 'scheduled' ? <SuiteSchedules projectId={project.id} environments={overview.environments} /> :
        <Suites key={suiteId} projectId={project.id} environment={environment} suiteId={suiteId} openRun={openRun} />}
    </>}
    {page === 'scenarios' && <CaseCatalog key={page} projectId={project.id} />}
    {(page === 'web' || (page === 'ui-workbench' && !runId && view !== 'active')) && <CaseCatalog key={page} projectId={project.id} uiOnly workbench={page === 'ui-workbench'} />}
    {page === 'scenario-edit' && <><CaseCatalog projectId={project.id} />
      <Scenarios key={caseId} caseId={caseId} projectId={project.id} environment={environment} openRun={openRun} onTitle={setTitle} close={() => closeEditor('scenarios')} /></>}
    {page === 'industrial' && <div className="view-controls"><ViewTabs label="工业校验视图" selected={view}
      options={views('industrial', [['', '联锁仿真'], ['registers', '设备寄存器']])} /></div>}
    {page === 'industrial' && view === 'registers' && <IndustrialRead projectId={project.id} environment={environment} openRun={openRun} />}
    {(page === 'ui-case-edit' || page === 'erp' || (page === 'industrial' && view !== 'registers') || page === 'performance') &&
      <DomainCases key={[page, caseId, view, nav.legacyProject, nav.legacyCase].join(':')}
        domain={page === 'ui-case-edit' ? 'web' : page} projectId={project.id} environment={environment} caseId={caseId} openRun={openRun}
        editorOnly={page === 'ui-case-edit'} entry={view} legacySource={nav.legacyCase ? { project: nav.legacyProject, case_id: nav.legacyCase } : undefined}
        environments={overview.environments} refreshEnvironment={refresh} selectEnvironment={selectEnvironment} />}
    {page === 'compat-matrix' && <Compatibility projectId={project.id} environment={environment} />}
    {page === 'data-reconciliation' && <Reconciliation projectId={project.id} />}
    {(page === 'fault-injection' || page === 'reliability-runs') &&
      <Reliability key={page} page={page} projectId={project.id} environment={environment} openRun={openRun} />}
    {(page === 'visual-baselines' || page === 'visual-review' || page === 'a11y-scans' || page === 'a11y-issues') &&
      <BrowserEvidence key={page} view={page} projectId={project.id} environment={environment} />}
    {(page === 'runs' || page === 'perf-reports' || page === 'compat-runs' || page === 'ui-workbench' || page === 'api-reports') && <RunHistory key={page + ':' + nav.module} projectId={project.id} runId={runId}
      selectRun={openRun} view={view} initialModule={page === 'perf-reports' ? 'performance' : nav.module} path={page} />}
    {page === 'releases' && <Releases projectId={project.id} environments={overview.environments} />}
    {page === 'analytics' && <Trends projectId={project.id} />}
    {(page === 'coverage' || page === 'requirements' || page === 'defects') &&
      <Coverage key={page + ':' + view + ':' + release + ':' + item} projectId={project.id} openRun={openRun}
        mode={page} initialRelease={release} initialItem={item} view={view} />}
    {page === 'data' && <div className="request-content">
      <DataFactory projectId={project.id} templates={overview.templates} refresh={refresh} />
      <TemplateSettings path={path} names={overview.templates} refresh={refresh} />
    </div>}
  </>
}

function ProjectOverview({ projectId, overview }: { projectId: number; overview: Overview }) {
  const [data, setData] = useState<{ recent: Run[]; draft_cases: number }>()
  const [error, setError] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    api<{ recent: Run[]; draft_cases: number }>('/projects/' + projectId + '/dashboard', undefined, controller.signal).then(setData)
      .catch(err => { if (!controller.signal.aborted) setError(errorMessage(err)) })
    return () => controller.abort()
  }, [projectId])
  const href = (section: Section) => '#' + section + '?project=' + projectId
  return <div className="request-content project-overview">
    <Notice text={error} error />
    <div className="project-statistics">
      {[
        { route: href('requests'), icon: 'request', label: '接口资产', value: overview.endpoints.length },
        { route: href('cases') + '&view=draft', icon: 'cases', label: '待审核接口用例', value: data?.draft_cases ?? '—' },
        { route: href('settings'), icon: 'folder', label: '已登记环境', value: overview.environments.length },
      ].map(metric => <a className="panel project-stat" key={metric.route} href={metric.route}>
        <span className="project-stat-icon"><Icon name={metric.icon} size={18} /></span>
        <span><span className="subtle">{metric.label}</span><strong>{metric.value}</strong></span><Icon name="chevron" size={15} />
      </a>)}
    </div>
    <section className="panel project-activity"><div className="panel-heading"><h3>最近执行</h3><a className="button secondary" href={href('suites')}><Icon name="play" size={15} />准备回归</a></div>
    {data?.recent.length ? <div className="table-scroll"><table>
      <thead><tr><th>任务</th><th>环境</th><th>结论</th></tr></thead>
      <tbody>{data.recent.slice(0, 5).map(run => {
        const result = executionResult(run)
        return <tr key={run.id}><td><a className="table-link" href={href('runs') + '&run=' + run.id}>{run.label || '接口回归测试'}</a></td>
          <td>{run.environment || '—'}</td><td><span className={'badge ' + result.color}>{result.label}</span></td></tr>
      })}</tbody>
    </table></div> : <p className="project-activity-empty"><Icon name="history" size={18} />{data ? '本项目还没有执行记录' : error ? '无法加载执行记录' : '正在加载执行记录…'}</p>}
    </section>
  </div>
}

function OpenApiImport({ projectPath, refresh }: { projectPath: string; refresh: () => Promise<void> }) {
  const [uploading, setUploading] = useState(false)
  const [notice, setNotice] = useState({ text: '', error: false })

  async function importFile() {
    setUploading(true)
    try {
      const selected = await host.pickOpenApi()
      if (!selected) return
      setNotice({ text: '', error: false })
      const { imported } = await api<{ imported: number }>(projectPath + '/import', selected)
      await refresh()
      setNotice({ text: '已导入 ' + imported + ' 个接口。', error: false })
    } catch (error) { setNotice({ text: errorMessage(error), error: true }) }
    finally { setUploading(false) }
  }

  return <>
    <button className="button primary" disabled={uploading} onClick={() => void importFile()}><Icon name="upload" size={17} />{uploading ? '导入中…' : '导入 OpenAPI'}</button>
    <Notice text={notice.text} error={notice.error} />
  </>
}

function TemplateSettings({ path, names, refresh }: { path: string; names: string[]; refresh: () => Promise<void> }) {
  const [text, setText] = useState<string>()
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState({ text: '', error: false })

  async function edit() {
    setBusy(true)
    try {
      const result = await api<{ templates: unknown[] }>(path + '/templates')
      setText(pretty(result.templates))
      setNotice({ text: '', error: false })
    } catch (error) { setNotice({ text: errorMessage(error), error: true }) }
    finally { setBusy(false) }
  }

  async function save() {
    setBusy(true)
    try {
      let templates: unknown
      try { templates = JSON.parse(text ?? '[]') }
      catch { throw new Error('数据模板必须是有效的 JSON 数组。') }
      await api(path + '/templates', { templates })
      await refresh()
      setText(undefined)
      setNotice({ text: '已保存项目数据模板。', error: false })
    } catch (error) { setNotice({ text: errorMessage(error), error: true }) }
    finally { setBusy(false) }
  }

  return <section className="panel template-settings">
    <div className="panel-heading"><div><h3>项目数据模板</h3><span className="subtle">{names.length ? names.join('、') : '暂无模板'}</span></div>
      {text === undefined && <button className="button secondary" disabled={busy} onClick={() => void edit()}>编辑模板</button>}
    </div>
    {text !== undefined && <Modal title="编辑数据模板" busy={busy} close={() => setText(undefined)}><div className="editor-content">
      <JsonInput label="模板配置" value={text} onChange={setText} />
      <div className="actions">
        <button className="button primary" disabled={busy} onClick={() => void save()}>保存模板</button>
        <button className="button secondary" disabled={busy} onClick={() => setText(undefined)}>取消</button>
      </div>
      <Notice text={notice.text} error={notice.error} />
    </div></Modal>}
    {text === undefined && <Notice text={notice.text} error={notice.error} />}
  </section>
}

function EnvironmentForm({ path, environment, environments, refresh, accounts, creating, onCreated, close, newHref, useEnvironment }: {
  path: string; environment?: Environment; environments: Environment[]; refresh: () => Promise<void>; accounts: boolean
  creating: boolean; onCreated: (name: string) => void; close: () => void; newHref: string; useEnvironment: (name: string) => void
}) {
  const [target, setTarget] = useState<Environment>()
  const [name, setName] = useState('')
  const [address, setAddress] = useState('')
  const [uiAddress, setUiAddress] = useState('')
  const [loginPath, setLoginPath] = useState('')
  const [tokenPath, setTokenPath] = useState('')
  const [authorized, setAuthorized] = useState(false)
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [profile, setProfile] = useState({
    version: '', owner: '', purpose: '', agent: '',
  })
  const [busy, setBusy] = useState(false)
  const [editing, setEditing] = useState(false)
  const [notice, setNotice] = useState({ text: '', error: false })
  const usernameChanged = username.trim() !== (target?.test_username ?? '')
  useUnsavedChanges((creating || editing) && (usernameChanged || !!password || name !== (target?.name ?? '') ||
    address !== (target?.base_url ?? '') || uiAddress !== (target?.ui_base_url ?? '') || authorized !== (target?.authorized ?? false) ||
    loginPath !== (target?.auth_login_path ?? '') || !!tokenPath ||
    Object.entries(profile).some(([key, value]) => value !== (target?.[key as keyof typeof profile] ?? ''))))

  function edit(item: Environment) {
    setTarget(item); setName(item.name); setAddress(item.base_url); setAuthorized(item.authorized)
    setUiAddress(item.ui_base_url ?? ''); setLoginPath(item.auth_login_path ?? ''); setTokenPath('')
    setProfile({ version: item.version ?? '', owner: item.owner ?? '', purpose: item.purpose ?? '', agent: item.agent ?? '' })
    setUsername(item.test_username ?? ''); setPassword('')
    setNotice({ text: '', error: false }); setEditing(true)
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setBusy(true)
    try {
      const variables = { ...(usernameChanged ? { TEST_USERNAME: username.trim() } : {}), ...(password ? { TEST_PASSWORD: password } : {}) }
      await api(path + (accounts ? '/environment/accounts' : '/environment'), accounts ? { name, variables } : {
        name, base_url: address, ui_base_url: uiAddress, authorized, ...profile,
        auth_login_path: loginPath.trim(), ...(tokenPath.trim() ? { auth_token_path: tokenPath.trim() } : {}),
        ...(creating ? { create: true } : {}), ...(Object.keys(variables).length ? { variables } : {}),
      })
      await refresh()
      if (creating) onCreated(name.trim())
      else setEditing(false)
      setUsername('')
      setPassword('')
      setNotice({ text: accounts ? '已更新测试账号。' : '已保存运行环境。', error: false })
    } catch (error) { setNotice({ text: errorMessage(error), error: true }) }
    finally { setBusy(false) }
  }
  function cancel() {
    if (creating) { close(); return }
    setUsername(''); setPassword(''); setNotice({ text: '', error: false }); setEditing(false)
  }
  const title = creating ? '新建环境' : accounts ? '更新测试账号' : '编辑运行环境'
  const form = <Modal title={title} close={cancel} busy={busy}>
    <form className="environment-form" onSubmit={save}>
      {!accounts && <>
      <label className="field">环境名称<input required readOnly={!creating} maxLength={100} value={name} onChange={event => { setName(event.target.value); setAuthorized(false) }} /></label>
      <div className="new-project-environment">
        <label className="field">API 测试地址<input required={!uiAddress.trim()} type="url" value={address} placeholder="http://127.0.0.1:5010" onChange={event => { setAddress(event.target.value); setAuthorized(false) }} /></label>
        <label className="field">UI 客户端地址<input type="url" value={uiAddress} placeholder="留空沿用 API 地址" onChange={event => { setUiAddress(event.target.value); setAuthorized(false) }} /></label>
      </div>
      <label className="checkbox-label"><input type="checkbox" checked={authorized} onChange={event => setAuthorized(event.target.checked)} />确认填写的地址均为授权测试环境</label>
      <div className="new-project-environment">
        <label className="field">API 登录路径<input value={loginPath} maxLength={256} placeholder="留空识别 OpenAPI 登录接口" onChange={event => setLoginPath(event.target.value)} /></label>
        <label className="field">Token JSON 路径<input value={tokenPath} maxLength={255} placeholder="例如 $.data.token，留空保留设置" onChange={event => setTokenPath(event.target.value)} /></label>
      </div>
      <div className="environment-profile">
        {([['version', '被测版本'], ['owner', '负责人'], ['purpose', '用途'], ['agent', '执行节点']] as const).map(([key, label]) =>
          <label key={key} className="field">{label}<input maxLength={100} value={profile[key]}
            onChange={event => setProfile({ ...profile, [key]: event.target.value })} /></label>)}
      </div></>}
      <div className="new-project-environment">
        <label className="field">测试用户名<input required={creating && !!password} maxLength={200} value={username} onChange={event => setUsername(event.target.value)} autoComplete="off" /></label>
        <label className="field">测试密码<input required={creating && !!username.trim()} maxLength={4096} type="password" value={password} placeholder={creating ? undefined : '留空保留原密码'} onChange={event => setPassword(event.target.value)} autoComplete="new-password" /></label>
      </div>
      <Notice text={notice.text} error={notice.error} />
      <div className="modal-form-footer"><button type="button" className="button secondary" disabled={busy} onClick={cancel}>取消</button>
        <button className="button primary" disabled={busy || (accounts && !usernameChanged && !password)}>{busy ? '保存中…' : accounts ? '更新账号' : '保存测试环境'}</button></div>
    </form>
  </Modal>
  return <section className="panel">
    <div className="panel-heading"><div><h3>{accounts ? '测试账号列表' : '运行环境列表'}</h3><span className="subtle">{environments.length} 个环境</span></div>
      <a className="button primary" href={newHref}><Icon name="plus" size={16} />新建环境</a></div>
    {environments.length ? <div className="table-scroll"><table><thead><tr><th>环境名称</th><th>API 测试地址</th><th>UI 客户端地址</th><th>测试账号</th><th>授权状态</th><th>操作</th></tr></thead>
      <tbody>{environments.map(item => <tr key={item.name}><td><strong>{item.name}</strong> {item.name === environment?.name && <span className="badge blue">当前</span>}</td>
        <td className="environment-address">{item.base_url || '未配置'}</td>
        <td className="environment-address">{item.ui_base_url || (item.base_url ? '沿用 API 地址' : '未配置')}</td><td>{item.test_username || '未登记'}</td>
        <td><span className={'badge ' + (item.authorized ? 'green' : 'slate')}>{item.authorized ? '已授权' : '待授权'}</span></td>
        <td><div className="actions"><button type="button" className="button quiet" onClick={() => edit(item)}>{accounts ? '更新账号' : '编辑环境'}</button>
          {item.name !== environment?.name && <button type="button" className="button quiet" onClick={() => useEnvironment(item.name)}>切换使用</button>}</div></td></tr>)}</tbody>
    </table></div> : <Empty title="暂无运行环境" />}
    {editing || creating ? form : <Notice text={notice.text} error={notice.error} />}
  </section>
}

createRoot(document.getElementById('root')!).render(<StrictMode><App /></StrictMode>)

