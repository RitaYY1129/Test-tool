import { useState, type FormEvent } from 'react'
import { api, errorMessage, type JsonObject } from './api'
import { Empty, Notice } from './components'

export function DataFactory({ projectId, templates, refresh }: { projectId: number; templates: string[]; refresh: () => Promise<void> }) {
  const [preset, setPreset] = useState('orders')
  const [seed, setSeed] = useState('')
  const [count, setCount] = useState(5)
  const [name, setName] = useState('')
  const [rows, setRows] = useState<JsonObject[]>([])
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState({ text: '', error: false })

  async function run(save: boolean) {
    setBusy(true)
    setNotice({ text: '', error: false })
    try {
      const result = await api<{ rows: JsonObject[] }>('/projects/' + projectId + '/data-factory',
        { preset, count, seed, ...(save ? { save_as: name } : {}) })
      setRows(result.rows)
      if (save) await refresh()
      setNotice({ text: save ? '已保存为当前项目的数据模板。' : '已生成 ' + result.rows.length + ' 行数据。', error: false })
    } catch (err) { setNotice({ text: errorMessage(err), error: true }) }
    finally { setBusy(false) }
  }

  return <div className="request-content">
    <section className="panel">
      <div className="panel-heading"><h3>生成项目测试数据</h3></div>
      <form className="scenario-fields" onSubmit={(event: FormEvent<HTMLFormElement>) => {
        event.preventDefault()
        void run((event.nativeEvent as SubmitEvent).submitter?.getAttribute('value') === 'save')
      }}>
        <div className="domain-inline">
          <label className="field">数据模板<select value={preset} onChange={event => setPreset(event.target.value)}>
            <option value="orders">采购订单</option><option value="signals">工业信号</option></select></label>
          <label className="field">批次标识<input required maxLength={80} value={seed} placeholder="例如 release-1"
            onChange={event => setSeed(event.target.value)} /></label>
          <label className="field">行数<input type="number" min={1} max={500} required value={count}
            onChange={event => setCount(Number(event.target.value))} /></label>
        </div>
        <label className="field">保存名称<input maxLength={120} value={name}
          onChange={event => setName(event.target.value)} placeholder="保存后可在接口调试中选择" /></label>
        <div className="actions"><button className="button primary" disabled={busy}>生成预览</button>
          <button className="button secondary" value="save" disabled={busy || !name.trim()}>保存为项目模板</button></div>
      </form>
      <Notice text={notice.text} error={notice.error} />
    </section>
    <section className="panel"><div className="panel-heading"><h3>数据预览</h3><small>共 {rows.length} 行</small></div>
      {rows.length ? <div className="table-scroll"><table><thead><tr>{Object.keys(rows[0]).map(field => <th key={field}>{field}</th>)}</tr></thead>
        <tbody>{rows.slice(0, 50).map(row => <tr key={String(row.data_id)}>{Object.keys(rows[0]).map(field =>
          <td key={field}>{String(row[field])}</td>)}</tr>)}</tbody></table></div> : <Empty title="尚未生成数据" />}
    </section>
    <section className="panel"><div className="panel-heading"><h3>已保存模板</h3></div>
      {templates.length ? <ul className="coverage-details">{templates.map(label => <li key={label}>{label}</li>)}</ul>
        : <Empty title="当前项目暂无数据模板" />}
    </section>
  </div>
}
