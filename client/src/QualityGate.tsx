import { useState, type FormEvent } from 'react'
import { api, errorMessage } from './api'
import { Notice } from './components'
import { Modal } from './Modal'
import type { Gate } from './tasks'

const labels = { passed: '通过', blocked: '拦截', pending: '待判定' }
const color = { passed: 'green', blocked: 'red', pending: 'slate' }

export function QualityGate({ projectId, gate, onSaved, policyOnly = false }: {
  projectId: number
  gate: Gate
  onSaved: () => void
  policyOnly?: boolean
}) {
  const [draft, setDraft] = useState<{ rate: string; latency: string; accessibility: string }>()
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  async function save(event: FormEvent) {
    event.preventDefault()
    if (!draft) return
    setSaving(true)
    setError('')
    try {
      await api('/projects/' + projectId + '/quality-gate', { min_pass_rate: Number(draft.rate), max_p95_ms: Number(draft.latency),
        max_accessibility_issues: draft.accessibility === '' ? null : Number(draft.accessibility) })
      setDraft(undefined)
      onSaved()
    } catch (err) { setError(errorMessage(err)) }
    finally { setSaving(false) }
  }

  function edit() {
    setDraft({
      rate: String(gate.checks.find(check => check.metric === 'pass_rate')?.threshold ?? 98),
      latency: String(gate.checks.find(check => check.metric === 'p95_ms')?.threshold ?? 800),
      accessibility: String(gate.checks.find(check => check.metric === 'accessibility_issues')?.threshold ?? ''),
    })
  }

  return <section className="panel">
    <div className="panel-heading">
      <div><h3>质量门禁</h3><span className="subtle">{policyOnly ? '项目策略' : '按项目当前规则判定'}</span></div>
      <div className="actions">{!policyOnly && <span className={'badge ' + color[gate.state]}>{labels[gate.state]}</span>}
        {!draft && <button className="button secondary" onClick={edit}>设置门槛</button>}
      </div>
    </div>
    {draft && <Modal title="设置质量门槛" busy={saving} close={() => { setError(''); setDraft(undefined) }}><form className="environment-form" onSubmit={event => void save(event)}>
      <label className="field">最低通过率（%）<input type="number" min={0} max={100} step="any" required
        value={draft.rate} onChange={event => setDraft({ ...draft, rate: event.target.value })} /></label>
      <label className="field">接口 P95 上限（ms）<input type="number" min={0.01} step="any" required
        value={draft.latency} onChange={event => setDraft({ ...draft, latency: event.target.value })} /></label>
      <label className="field">基础无障碍问题上限<input type="number" min={0} max={199} value={draft.accessibility}
        placeholder="留空则关闭" onChange={event => setDraft({ ...draft, accessibility: event.target.value })} /></label>
      <Notice text={error} error />
      <div className="modal-form-footer">
        <button className="button primary" disabled={saving}>保存门槛</button>
        <button type="button" className="button secondary" disabled={saving} onClick={() => { setError(''); setDraft(undefined) }}>取消</button>
      </div>
    </form></Modal>}
    <div className="table-scroll"><table><thead><tr><th>指标</th>{!policyOnly && <th>实测</th>}<th>门槛</th>{!policyOnly && <th>判定</th>}</tr></thead>
      <tbody>{gate.checks.map(check => {
        const rate = check.metric === 'pass_rate'
        const accessibility = check.metric === 'accessibility_issues'
        const reconciliation = check.metric === 'reconciliation_differences'
        const unit = rate ? '%' : accessibility || reconciliation ? ' 项' : ' ms'
        return <tr key={check.metric}>
          <td>{rate ? '用例通过率' : accessibility ? '基础无障碍问题' : reconciliation ? '对账差异' + (check.evidence_id ? '（记录 #' + check.evidence_id + '）' : '')
            : policyOnly ? '接口 P95' : '接口 P95（' + gate.http_samples + ' 个样本）'}</td>
          {!policyOnly && <td>{check.actual === null ? '证据不足' : check.actual.toLocaleString(undefined, { maximumFractionDigits: 2 }) + unit}</td>}
          <td>{check.operator === '>=' ? '≥ ' : '≤ '}{check.threshold}{unit}</td>
          {!policyOnly && <td><span className={'badge ' + color[check.state]}>{labels[check.state]}</span></td>}
        </tr>
      })}</tbody>
    </table></div>
  </section>
}
