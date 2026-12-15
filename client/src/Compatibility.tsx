import { useEffect, useState } from 'react'
import { api, errorMessage, type Environment } from './api'
import { Empty, Notice } from './components'
import { Modal } from './Modal'
import { host } from './host'
import type { BrowserTarget } from './tasks'
import { useUnsavedChanges } from './unsaved'

type BrowserName = BrowserTarget['browser']
const browsers: BrowserName[] = ['chromium', 'firefox', 'webkit', 'ego lite']
const browserLabels: Record<BrowserName, string> = { chromium: 'Chromium', firefox: 'Firefox', webkit: 'WebKit', 'ego lite': 'ego lite' }
const browserHints: Record<BrowserName, string> = {
  chromium: 'Chromium 内核', firefox: 'Firefox 内核', webkit: 'WebKit 内核', 'ego lite': '独立浏览器 · 仅支持页面交互回放',
}
const sizes = [[800, 600], [1024, 768], [1280, 720], [1920, 1080]] as const
const identifier = (target: BrowserTarget) => [target.browser, target.width, target.height].join(':')
const presets = browsers.flatMap(browser => sizes.map(([width, height]) => ({ browser, width, height })))
const maxTargets = presets.length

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
        if (allowWrite && !await host.confirm('所选 UI 用例会在各浏览器中操作页面，可能修改测试数据。是否继续？')) return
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

  function toggle(browser: BrowserName, width: number, height: number) {
    const item = { browser, width, height }
    setTargets(current => {
      const exists = current.some(value => identifier(value) === identifier(item))
      return exists ? current.filter(value => identifier(value) !== identifier(item))
        : current.length >= maxTargets ? current : [...current, item]
    })
  }

  function chooseBrowser(browser: BrowserName, mode: 'all' | 'none' | 'common') {
    const options = presets.filter(item => item.browser === browser && (mode !== 'common' || item.width === 1280))
    setTargets(current => {
      const rest = current.filter(item => item.browser !== browser)
      return mode === 'none' ? rest : [...rest, ...options]
    })
  }

  return <section className="panel compat-page">
    <div className="panel-heading"><div><h3>浏览器兼容矩阵</h3>
      <span className="subtle">按浏览器规划要覆盖的窗口尺寸，共 {saved?.length ?? 0} 个组合</span></div>
      <button className="button secondary" disabled={!saved || busy} onClick={() => { setError(''); setEditing(true) }}>编辑矩阵</button>
    </div>
    {!editing && <Notice text={error} error />}<Notice text={notice} />
    {saved ? <>
      <div className="compat-browsers">
        {browsers.map(browser => {
          const selected = saved.filter(item => item.browser === browser)
          return <article className={'compat-browser' + (selected.length ? ' active' : '')} key={browser}>
            <div className="compat-browser-head">
              <strong>{browserLabels[browser]}</strong>
              <span className={'badge ' + (selected.length ? 'blue' : 'slate')}>{selected.length ? selected.length + ' 个尺寸' : '未选'}</span>
            </div>
            <p className="subtle">{browserHints[browser]}</p>
            <div className="compat-sizes">
              {selected.length ? selected.map(item => <span className="compat-size" key={identifier(item)}>{item.width}×{item.height}</span>)
                : <span className="subtle">尚未选择窗口尺寸</span>}
            </div>
          </article>
        })}
      </div>
      <div className="compat-run-bar">
        <label className="field">UI 用例<select aria-label="UI 用例" value={caseId} onChange={event => setCaseId(event.target.value)}>
          <option value="">请选择用例</option>{cases.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select></label>
        <div className="actions"><a className="button secondary" href={'#compat-runs?project=' + projectId}>查看兼容报告</a>
          <button className="button primary" disabled={!caseId || busy || dirty || !saved.length || !environment?.authorized}
            onClick={() => void perform(true)}>运行兼容测试</button></div>
      </div>
    </> : <Empty title={error ? '无法读取兼容矩阵' : '正在读取兼容矩阵…'} />}
    {editing && <Modal title="编辑兼容矩阵" busy={busy} close={() => { setTargets(saved ?? []); setEditing(false); setError('') }} wide>
      <Notice text={error} error />
      <p className="subtle">兼容性测试按浏览器组织。勾选每个浏览器需要覆盖的窗口尺寸；ego lite 使用独立浏览器回放，仅支持页面交互步骤。</p>
      <div className="compat-editor-groups">
        {browsers.map(browser => <section className="compat-editor-group" key={browser}>
          <div className="compat-editor-head"><strong>{browserLabels[browser]}</strong>
            <div className="actions">
              <button type="button" className="button quiet" disabled={busy} onClick={() => chooseBrowser(browser, 'common')}>常用尺寸</button>
              <button type="button" className="button quiet" disabled={busy} onClick={() => chooseBrowser(browser, 'all')}>全选</button>
              <button type="button" className="button quiet" disabled={busy} onClick={() => chooseBrowser(browser, 'none')}>清空</button>
            </div>
          </div>
          <p className="subtle">{browserHints[browser]}</p>
          <div className="compat-editor-sizes">
            {sizes.map(([width, height]) => <label key={`${browser}-${width}`} className="checkbox-label">
              <input type="checkbox" disabled={busy} checked={picked.has(identifier({ browser, width, height }))}
                onChange={() => toggle(browser, width, height)} />{width}×{height}
            </label>)}
          </div>
        </section>)}
      </div>
      <div className="modal-form-footer">
        <button type="button" className="button secondary" disabled={busy} onClick={() => { setTargets(saved ?? []); setEditing(false); setError('') }}>取消</button>
        <button type="button" className="button primary" disabled={!dirty || !targets.length || busy} onClick={() => void perform(false)}>保存矩阵</button>
      </div>
    </Modal>}
  </section>
}
