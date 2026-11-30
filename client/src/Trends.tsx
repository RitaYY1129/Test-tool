import { useEffect, useState } from 'react'
import { api, errorMessage } from './api'
import { Empty, Notice } from './components'

type TrendsData = {
  points: { day: string; runs: number; passed: number; failed: number; p95_ms: number }[]
  flaky: { ref: string; name: string; environment: string; version: string; target: string; passed: number; failed: number; run_id: number }[]
}

export function Trends({ projectId }: { projectId: number }) {
  const [days, setDays] = useState(14)
  const [data, setData] = useState<TrendsData>()
  const [error, setError] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    api<TrendsData>('/projects/' + projectId + '/trends', { days }, controller.signal)
      .then(result => { if (!controller.signal.aborted) setData(result) })
      .catch(err => { if (!controller.signal.aborted) setError(errorMessage(err)) })
    return () => controller.abort()
  }, [projectId, days])

  return <div className="request-content">
    <section className="panel">
      <div className="panel-heading"><h3>执行趋势</h3>
        <select aria-label="趋势时间范围" value={days} onChange={event => {
          setDays(Number(event.target.value)); setData(undefined); setError('')
        }}>{[7, 14, 30].map(value => <option value={value} key={value}>近 {value} 天</option>)}</select>
      </div>
      <Notice text={error} error />
      {data?.points.length ? <div className="table-scroll"><table><thead><tr>
        <th>日期</th><th>执行次数</th><th>通过 / 失败</th><th>通过率</th><th>用例耗时 P95</th>
      </tr></thead><tbody>{data.points.map(point => <tr key={point.day}>
        <td>{point.day}</td><td>{point.runs}</td><td>{point.passed} / {point.failed}</td>
        <td>{(100 * point.passed / (point.passed + point.failed)).toFixed(1)}%</td><td>{point.p95_ms} ms</td>
      </tr>)}</tbody></table></div> : <Empty title={error ? '无法读取执行趋势' : data ? '该时段暂无执行结果' : '正在读取执行趋势…'} />}
    </section>
    <section className="panel">
      <div className="panel-heading"><div><h3>Flaky 用例榜</h3><span className="subtle">同一环境、版本及浏览器组合中既有通过也有失败的用例</span></div></div>
      {data?.flaky.length ? <div className="table-scroll"><table><thead><tr>
        <th>用例</th><th>环境</th><th>版本</th><th>浏览器组合</th><th>通过 / 失败</th><th>操作</th>
      </tr></thead><tbody>{data.flaky.map(row => <tr key={JSON.stringify([row.ref, row.environment, row.version, row.target])}>
        <td>{row.name}</td><td>{row.environment || '—'}</td><td>{row.version || '—'}</td><td>{row.target || '—'}</td>
        <td>{row.passed} / {row.failed}</td><td><a className="table-link" href={'#runs?project=' + projectId + '&run=' + row.run_id}>最近执行</a></td>
      </tr>)}</tbody></table></div> : <Empty title={data ? '未发现符合条件的波动用例' : '等待执行数据'} />}
    </section>
  </div>
}
