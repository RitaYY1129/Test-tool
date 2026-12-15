import { useEffect, useRef, useState } from 'react'
import { api, errorMessage, type Environment } from './api'
import { Empty, Notice } from './components'
import { Modal } from './Modal'
import { host } from './host'
import { submitTask, type BrowserTarget } from './tasks'

export type EvidenceView = 'visual-baselines' | 'visual-review' | 'a11y-scans' | 'a11y-issues'
type Baseline = { case_id: number; case: string; key: string; target: BrowserTarget; versions: number }
type Item = { id: string; case: string; run_id: number; step: string; target?: BrowserTarget; status: string; environment: string }
type Visual = Item & { decision: string; images: string[]; ratio: number | null; key: string }
type Scan = Item & { count: number; manual: number; profile: string; truncated: boolean }
type Finding = { id: string; rule: string; element: string; locator?: string; help?: string; impact?: string; manual?: boolean;
  case: string; run_id: number; state: string; owner: string; verified_run?: number }
type Case = { id: number; name: string }
const imageOrder = [['baseline', '比较基线'], ['current', '本次截图'], ['diff', '差异图']] as const
const rules: Record<string, string> = { 'document-language': '页面语言缺失', 'document-title': '页面标题缺失',
  'image-alt': '图片缺少替代文本', 'duplicate-id': '元素 ID 重复', 'control-label': '表单控件缺少标签' }

const labelForTarget = (target?: BrowserTarget) => target ? target.browser + ' / ' + target.width + '×' + target.height : '—'
const linkForRun = (projectId: number, runId: number) => '#runs?project=' + projectId + '&run=' + runId

export function BrowserEvidence({ projectId, view, environment }: { projectId: number; view: EvidenceView; environment?: Environment }) {
  const root = '/projects/' + projectId
  const [visual, setVisual] = useState<Visual[]>()
  const [scans, setScans] = useState<Scan[]>()
  const [findings, setFindings] = useState<Finding[]>()
  const [triage, setTriage] = useState<{ id: string; state: string; owner: string }>()
  const [baselines, setBaselines] = useState<Baseline[]>()
  const [cases, setCases] = useState<Case[]>([])
  const [caseId, setCaseId] = useState('')
  const [selected, setSelected] = useState('')
  const [showReviewed, setShowReviewed] = useState(false)
  const [busy, setBusy] = useState(false)
  const [revision, setRevision] = useState(0)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [preview, setPreview] = useState<{ title: string; url: string }>()
  const dialog = useRef<HTMLDialogElement>(null)

  useEffect(() => {
    const controller = new AbortController()
    async function load() {
      if (view === 'visual-baselines') {
        const data = await api<{ baselines: Baseline[] }>(root + '/visual-baselines', undefined, controller.signal)
        if (!controller.signal.aborted) setBaselines(data.baselines)
      } else {
        const [data, list] = await Promise.all([
          api<{ visual: Visual[]; accessibility: Scan[]; findings: Finding[] }>(root + '/browser-evidence', undefined, controller.signal),
          view === 'a11y-scans' ? api<{ cases: Case[] }>(root + '/accessibility-cases', undefined, controller.signal) : undefined,
        ])
        if (!controller.signal.aborted) { setVisual(data.visual); setScans(data.accessibility); setFindings(data.findings); setCases(list?.cases ?? []) }
      }
    }
    void load().catch(err => { if (!controller.signal.aborted) setError(errorMessage(err)) })
    return () => controller.abort()
  }, [root, view, revision])

  async function perform(action: () => Promise<void>) {
    setBusy(true); setError(''); setNotice('')
    try { await action() } catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  function decide(item: Visual, decision: 'approved' | 'rejected') {
    void perform(async () => {
      if (!await host.confirm(decision === 'approved' ? '采用本次截图作为新基线？旧基线会保留。' : '确认驳回本次视觉差异？')) return
      await api(root + '/visual-review', { id: item.id, decision, confirmed: true })
      setShowReviewed(true)
      setNotice(decision === 'approved' ? '已采用本次截图作为基线。' : '已驳回该差异。')
      setRevision(value => value + 1)
    })
  }

  function scan() {
    if (!caseId || !environment?.authorized) return
    void perform(async () => {
      const detail = await api<{ steps: { action?: string }[] }>(root + '/web-cases/' + caseId)
      const writes = detail.steps.some(step => ['click', 'fill'].includes(step.action ?? ''))
      if (writes && !await host.confirm('该用例包含页面操作，可能修改测试数据。是否继续？')) return
      const { task_id } = await submitTask(projectId, { kind: 'scenario', scenario_id: Number(caseId),
        environment: environment.name, allow_write: writes })
      location.hash = linkForRun(projectId, task_id)
    })
  }

  if (view === 'visual-baselines') return <section className="panel">
    <div className="panel-heading"><div><h3>项目基线</h3><span className="subtle">{baselines?.length ?? 0} 张</span></div>
      <div className="actions">
        <a className="button secondary" href={'#web?project=' + projectId}>去 UI 用例采集</a>
        <a className="button secondary" href={'#visual-review?project=' + projectId}>查看差异审核</a>
      </div></div>
    <Notice text={error} error />
    {baselines?.length ? <div className="table-scroll"><table><thead><tr><th>基线标识</th><th>用例</th><th>浏览器与视口</th><th>历史版本</th></tr></thead>
      <tbody>{baselines.map(item => <tr key={[item.case_id, item.key, labelForTarget(item.target)].join(':')}>
        <td className="mono">{item.key}</td><td><a className="table-link" href={'#ui-case-edit?project=' + projectId + '&case=' + item.case_id}>{item.case}</a></td>
        <td>{labelForTarget(item.target)}</td><td>{item.versions}</td>
      </tr>)}</tbody></table></div> : <Empty title={error ? '无法加载视觉基线' : baselines ? '当前项目没有视觉基线' : '正在加载视觉基线…'}>
        {baselines && <>基线来自 UI 用例的「比较截图」步骤：打开用例 → 运行设置 → 勾选「采集视觉基线」后运行一次。<br />
          <a className="table-link" href={'#web?project=' + projectId}>去 UI 用例列表</a></>}
      </Empty>}
  </section>

  if (view === 'visual-review') {
    const choices = visual?.filter(item => ['failed', 'error'].includes(item.status) && item.images.length && (showReviewed || !item.decision))
    const current = choices?.find(item => item.id === selected) ?? choices?.[0]
    return <div className="evidence-workspace">
      <section className="panel">
        <div className="panel-heading workspace-list-toolbar"><h3>差异队列</h3><div className="actions">
          {!!choices?.length && <select aria-label="选择截图差异" value={current?.id} onChange={event => setSelected(event.target.value)}>
            {choices.map(item => <option key={item.id} value={item.id}>{item.case} · #{item.run_id} / {item.step}</option>)}
          </select>}
          <label className="checkbox-label"><input type="checkbox" checked={showReviewed}
            onChange={event => setShowReviewed(event.target.checked)} />显示已审核</label>
        </div></div>
        {!choices?.length && <Empty title={error ? '无法加载差异' : visual ? '暂无待审核差异' : '正在读取执行证据…'} />}
      </section>
      {current && <section className="panel">
        <div className="panel-heading"><div><h3>截图对比</h3>{current && <span className="subtle">{labelForTarget(current.target)}</span>}</div>
          {current && <a className="button secondary" href={linkForRun(projectId, current.run_id)}>查看原执行</a>}
        </div>
        <Notice text={error} error /><Notice text={notice} />
        {current && <>
          <div className="evidence-meta"><strong>{current.key}</strong>
            <span className="badge slate">{current.ratio === null ? '未计算差异比例' : '差异 ' + (current.ratio * 100).toFixed(2) + '%'}</span>
            {current.decision && <span className="badge blue">{current.decision === 'approved' ? '已采用' : '已驳回'}</span>}
          </div>
          <div className="evidence-images">{imageOrder.map(([suffix, title]) => {
            const match = current.images.find(value => value.endsWith('-' + suffix + '.png'))
            return <figure key={suffix}><figcaption>{title}</figcaption>
              {match ? <button type="button" className="evidence-preview-button" aria-label={'放大' + title} onClick={() => {
                setPreview({ title, url: host.artifactUrl(projectId, current.run_id, match) })
                dialog.current?.showModal()
              }}><img src={host.artifactUrl(projectId, current.run_id, match)} alt={title} loading="lazy" /></button>
                : <div className="evidence-no-image">本次执行无图</div>}
            </figure>
          })}</div>
          {!current.decision && <div className="evidence-actions actions">
            <button className="button secondary" disabled={busy} onClick={() => decide(current, 'rejected')}>驳回</button>
            <button className="button primary" disabled={busy} onClick={() => decide(current, 'approved')}>采用为新基线</button>
          </div>}
        </>}
      </section>}
      <dialog ref={dialog} className="evidence-dialog" aria-label={preview?.title ?? '截图预览'} onClose={() => setPreview(undefined)}>
        {preview && <>
          <div className="panel-heading"><h3>{preview.title}</h3><div className="actions">
            <a className="button secondary" href={preview.url} download>下载图片</a>
            <button type="button" className="button primary" onClick={() => dialog.current?.close()}>关闭</button>
          </div></div>
          <img src={preview.url} alt={preview.title} />
        </>}
      </dialog>
    </div>
  }

  const states: Record<string, string> = { open: '待处理', fixing: '修复中', ready: '待复扫', verified: '复扫未再发现' }
  return <section className="panel">
    <div className="panel-heading"><div><h3>{view === 'a11y-scans' ? '扫描历史' : '发现的问题'}</h3>
      <span className="subtle">基础规则与 axe-core WCAG 自动扫描</span></div>
      {view === 'a11y-scans' && <div className="actions">
        <select aria-label="选择扫描用例" value={caseId} onChange={event => setCaseId(event.target.value)}>
          <option value="">选择含无障碍步骤的用例</option>{cases.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select>
        <button className="button primary" disabled={!caseId || !environment?.authorized || busy} onClick={scan}>运行扫描</button>
      </div>}
    </div>
    <Notice text={error} error />
    {view === 'a11y-scans' ? scans?.length ? <div className="table-scroll"><table>
      <thead><tr><th>用例 / 检查步骤</th><th>环境</th><th>规则集</th><th>违规 / 人工复核</th><th>执行</th></tr></thead>
      <tbody>{scans.map(item => <tr key={item.id}><td><strong>{item.case}</strong><div className="subtle">{item.step}</div></td>
        <td>{item.environment}</td><td>{item.profile === 'basic' ? '基础' : item.profile === 'wcag21aa' ? 'WCAG 2.1 AA' : 'WCAG 2.2 AA'}</td>
        <td>{item.count} / {item.manual}{item.truncated ? '（明细已截断）' : ''}</td>
        <td><a className="table-link" href={linkForRun(projectId, item.run_id)}>#{item.run_id}</a></td></tr>)}</tbody>
    </table></div> : <Empty title={scans ? '没有扫描记录' : error ? '无法读取扫描记录' : '正在读取扫描记录…'}>
      {scans && !cases.length && <a className="table-link" href={'#web?project=' + projectId}>给 UI 用例添加无障碍检查步骤</a>}
    </Empty> : findings?.length ? <>
      <Notice text={notice} />
      {triage && <Modal title="编辑修复跟踪" busy={busy} close={() => setTriage(undefined)}><form className="environment-form" onSubmit={event => {
        event.preventDefault()
        void perform(async () => {
          await api(root + '/accessibility-triage', triage)
          setTriage(undefined); setNotice('已保存修复跟踪。'); setRevision(value => value + 1)
        })
      }}>
        <label className="field">负责人<input value={triage.owner} maxLength={120} onChange={event => setTriage({ ...triage, owner: event.target.value })} /></label>
        <label className="field">修复状态<select aria-label="修复状态" value={triage.state} onChange={event => setTriage({ ...triage, state: event.target.value })}>
          {['open', 'fixing', 'ready'].map(state => <option key={state} value={state}>{states[state]}</option>)}
        </select></label>
        <Notice text={error} error />
        <div className="modal-form-footer"><button className="button primary" disabled={busy}>保存跟踪</button>
          <button type="button" className="button secondary" onClick={() => setTriage(undefined)}>取消</button></div>
      </form></Modal>}
      <div className="table-scroll"><table>
        <thead><tr><th>规则与元素</th><th>用例</th><th>修复状态</th><th>执行与操作</th></tr></thead>
        <tbody>{findings.map(item => <tr key={item.id}><td><strong>{rules[item.rule] ?? item.help ?? item.rule}</strong>
          <div className="subtle mono">{item.locator ?? item.element}</div></td>
          <td>{item.case}</td><td><span className={'badge ' + (item.state === 'verified' ? 'green' : 'slate')}>
            {item.manual ? '人工复核 · ' : ''}{states[item.state]}</span><div className="subtle">{item.owner || '未分派'}</div></td>
          <td><div className="actions"><a className="table-link" href={linkForRun(projectId, item.run_id)}>发现 #{item.run_id}</a>
            {item.verified_run && <a className="table-link" href={linkForRun(projectId, item.verified_run)}>复扫 #{item.verified_run}</a>}
            <button type="button" className="button quiet" onClick={() => setTriage({
              id: item.id, state: item.state === 'verified' ? 'open' : item.state, owner: item.owner,
            })}>跟踪</button></div></td></tr>)}</tbody>
      </table></div>
    </> : <Empty title={findings ? '没有已记录的无障碍违规' : error ? '无法读取违规记录' : '正在读取违规记录…'} />}
  </section>
}
