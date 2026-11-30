import { useState, type FormEvent } from 'react'
import { api, errorMessage, type Environment } from './api'
import { Icon, Notice } from './components'
import { host } from './host'

const fields = [
  ['port', 'TCP 端口', 1, 65535], ['unit', '站号', 1, 247], ['address', '起始地址（从 0 起）', 0, 65535], ['count', '读取数量', 1, 32],
] as const

export function IndustrialRead({ projectId, environment, openRun }: {
  projectId: number; environment?: Environment; openRun: (id: number) => void
}) {
  const [config, setConfig] = useState({ port: '502', unit: '1', address: '0', count: '1' })
  const [expected, setExpected] = useState('')
  const [error, setError] = useState('')
  const [working, setWorking] = useState(false)

  async function run(event: FormEvent) {
    event.preventDefault()
    if (!environment?.authorized || working) return
    setWorking(true); setError('')
    try {
      if (!await host.confirm('将以只读方式连接当前授权环境的设备和端口，是否继续？')) return
      const target = Object.fromEntries(Object.entries(config).map(([key, value]) => [key, Number(value)]))
      const values = expected.trim() ? expected.split(/[,，]/).map(value => value.trim()).map(value => value === '' ? NaN : Number(value)) : []
      if (values.some(value => !Number.isInteger(value))) throw new Error('期望值须为逗号分隔的整数。')
      const { run_id } = await api<{ run_id: number }>('/projects/' + projectId + '/industrial-read', {
        ...target, environment: environment.name, expected: values, confirmed: true,
      })
      openRun(run_id)
    } catch (err) { setError(errorMessage(err)) }
    finally { setWorking(false) }
  }

  return <form className="panel asset-editor" onSubmit={event => void run(event)}>
    <div className="panel-heading"><h3>Modbus TCP 输入寄存器</h3>
      <button className="button primary" disabled={!environment?.authorized || working}>
        <Icon name="play" size={15} />读取并校验</button>
    </div>
    <Notice text={error} error />
    <div className="editor-content">
      <p className="subtle">使用顶部运行环境的主机。一次读取最多 32 个输入寄存器，结果归档到执行与报告。</p>
      <div className="domain-inline">{fields.map(([key, title, min, max]) => <label className="field" key={key}>{title}
        <input type="number" required min={min} max={max} value={config[key]}
          onChange={event => setConfig({ ...config, [key]: event.target.value })} /></label>)}</div>
      <label className="field">期望寄存器值<input value={expected} onChange={event => setExpected(event.target.value)}
        placeholder="可选，多个值用逗号分隔" /></label>
    </div>
  </form>
}
