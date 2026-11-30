import { useEffect, useState } from 'react'
import { api, errorMessage, type Environment } from './api'
import { Empty, Notice } from './components'
import { Modal } from './Modal'
import { host } from './host'
import type { BrowserTarget } from './tasks'
import { useUnsavedChanges } from './unsaved'

const browsers = ['chromium', 'firefox', 'webkit'] as const
const sizes = [[800, 600], [1024, 768], [1280, 720], [1920, 1080]] as const
const identifier = (target: BrowserTarget) => [target.browser, target.width, target.height].join(':')
const presets = browsers.flatMap(browser => sizes.map(([width, height]) => ({ browser, width, height })))

export function Compatibility({ projectId, environment }: { projectId: number; environment?: Environment }) {
  const root = '/projects/' + projectId
  const [saved, setSaved] = useState<BrowserTarget[]>()
  const [targets, setTargets] = useState<BrowserTarget[]>([])
  const [cases, setCases] = useState<{ id: number; name: string }[]>([])
  const [caseId, setCaseId] = useState('')
  const [busy, setBusy] = useState(false)
  const [editing, setEditing] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const picked = new Set(targets.map(identifier))
  const dirty = !!saved && (picked.size !== saved.length || saved.some(item => !picked.has(identifier(item))))
  const combinations = [...presets, ...targets.filter(item => !presets.some(option => identifier(option) === identifier(item)))]
  useUnsavedChanges(dirty)

  useEffect(() => {
    const controller = new AbortController()
    Promise.all([api<{ targets: BrowserTarget[] }>(root + '/compatibility', undefined, controller.signal),
      api<{ cases: { id: number; name: string }[] }>(root + '/web-cases', undefined, controller.signal)])
      .then(([matrix, list]) => {
        if (controller.signal.aborted) return
        setSaved(matrix.targets); setTargets(matrix.targets); setCases(list.cases)
      }).catch(err => { if (!controller.signal.aborted) setError(errorMessage(err)) })
    return () => controller.abort()
  }, [root])

  async function perform(run: boolean) {
    setBusy(true); setError(''); setNotice('')
    try {
      if (run) {
        if (!caseId || !environment?.authorized || dirty) return
        const item = await api<{ steps: { action?: string }[] }>(root + '/web-cases/' + caseId)
        const allowWrite = item.steps.some(step => step.action === 'click' || step.action === 'fill')
        if (allowWrite && !await host.confirm('所选 UI 用例会在各组合中操作页面，可能修改测试数据。是否继续？')) return
        const response = await api<{ task_id: number }>(root + '/compatibility/run', {
          scenario_id: Number(caseId), environment: environment.name, allow_write: allowWrite,
        })
        location.hash = 'compat-runs?project=' + projectId + '&run=' + response.task_id
      } else {
        const value = await api<{ targets: BrowserTarget[] }>(root + '/compatibility', { targets })
        setSaved(value.targets); setTargets(value.targets); setNotice('已保存项目兼容矩阵。'); setEditing(false)
      }
    } catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  return <section className="panel">
    <div className="panel-heading"><div><h3>组合矩阵</h3><span className="subtle">已选 {targets.length} / 12 个组合</span></div>
      <button className="button secondary" disabled={!saved || busy} onClick={() => { setError(''); setEditing(true) }}>编辑矩阵</button>
    </div>
    {!editing && <Notice text={error} error />}<Notice text={notice} />
    {editing && <Modal title="编辑兼容矩阵" busy={busy} close={() => { setTargets(saved ?? []); setEditing(false); setError('') }} wide>
    <Notice text={error} error />
    <div className="editor-content compatibility-targets">
      {combinations.map(item => <label key={identifier(item)} className="checkbox-label">
        <input type="checkbox" disabled={busy || (!picked.has(identifier(item)) && picked.size >= 12)} checked={picked.has(identifier(item))}
          onChange={event => setTargets(event.target.checked ? [...targets, item] : targets.filter(value => identifier(value) !== identifier(item)))} />
        {item.browser} {item.width}×{item.height}
      </label>)}
    </div><div className="panel-heading"><div className="actions">
      <button className="button secondary" disabled={busy} onClick={() => setTargets(presets.filter(item => item.width === 1280))}>常用组合</button>
      <button className="button secondary" disabled={busy} onClick={() => setTargets(presets)}>全部组合</button>
      <button className="button primary" disabled={!dirty || !targets.length || busy} onClick={() => void perform(false)}>保存矩阵</button>
    </div></div></Modal>}
    {saved ? <><div className="editor-content compatibility-targets">{saved.map(item => <span className="badge slate" key={identifier(item)}>{item.browser} {item.width}×{item.height}</span>)}</div>
    <div className="panel-heading">
      <label className="field">UI 用例<select aria-label="UI 用例" value={caseId} onChange={event => setCaseId(event.target.value)}>
        <option value="">请选择用例</option>{cases.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
      </select></label>
      <div className="actions"><a className="button secondary" href={'#compat-runs?project=' + projectId}>查看兼容报告</a>
        <button className="button primary" disabled={!caseId || busy || dirty || !environment?.authorized} onClick={() => void perform(true)}>运行兼容测试</button></div>
    </div></> : <Empty title={error ? '无法读取兼容矩阵' : '正在读取兼容矩阵…'} />}
  </section>
}
