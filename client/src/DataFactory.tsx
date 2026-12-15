import { useEffect, useState, type FormEvent } from 'react'
import { api, errorMessage, type Json, type JsonObject } from './api'
import { Empty, Icon, MoreItem, MoreMenu, Notice } from './components'
import { Modal } from './Modal'
import { host } from './host'
import { useUnsavedChanges } from './unsaved'

type Summary = { name: string; module: string; preset: string; seed: string; rows: number; lookups: number; updated_at: string }
type ModuleItem = { name: string; source: string }
type ModuleOptions = { api: string[]; ui: string[]; modules: ModuleItem[] }
type Editor = { create: boolean; name: string; module: string; preset: string; seed: string; count: number; rows: JsonObject[] }
type Detail = { name: string; active: string; rows: Record<string, JsonObject[]>; original: Record<string, JsonObject[]> }

const presets = [{ value: 'orders', label: '采购订单' }, { value: 'signals', label: '工业信号' }]
const ungrouped = '未分组'
const presetLabel = (value: string) => presets.find(item => item.value === value)?.label ?? (value ? value : '手工维护')

function formatTime(value: string) {
  if (!value) return '—'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', { hour12: false })
}

function coerce(raw: string, original: Json): Json {
  if (typeof original === 'number') {
    const value = Number(raw)
    return raw.trim() && Number.isFinite(value) ? value : raw
  }
  if (typeof original === 'boolean') return raw === 'true'
  if (original && typeof original === 'object') {
    try { return JSON.parse(raw) as Json } catch { return raw }
  }
  return raw
}

/** 可编辑的数据行表格：直接Inputs 修改、增删行，保存时保留原字段类型。 */
function RowEditor({ rows, onChange }: { rows: JsonObject[]; onChange: (rows: JsonObject[]) => void }) {
  const fields = [...new Set(rows.flatMap(row => Object.keys(row)))]
  if (!rows.length) return <p className="row-editor-empty">还没有数据行，点击「新增行」或使用模板生成。</p>
  return <div className="row-editor">
    <div className="table-scroll"><table>
      <thead><tr>{fields.map(field => <th key={field}>{field}</th>)}<th className="row-editor-actions">操作</th></tr></thead>
      <tbody>{rows.map((row, index) => <tr key={index}>
        {fields.map(field => <td key={field}><input aria-label={field + ' 第 ' + (index + 1) + ' 行'}
          value={String(row[field] ?? '')}
          onChange={event => onChange(rows.map((item, position) => position === index
            ? { ...item, [field]: coerce(event.target.value, item[field]) } : item))} /></td>)}
        <td className="row-editor-actions"><button type="button" className="button quiet danger-text"
          onClick={() => onChange(rows.filter((_, position) => position !== index))}>删除</button></td>
      </tr>)}</tbody>
    </table></div>
    <button type="button" className="button secondary" onClick={() => onChange([
      ...rows, Object.fromEntries(fields.map(field => [field, typeof rows[0]?.[field] === 'number' ? 0 : '' as Json])),
    ])}><Icon name="plus" size={14} />新增行</button>
  </div>
}

export function DataFactory({ projectId, refresh }: { projectId: number; refresh: () => Promise<void> }) {
  const path = '/projects/' + projectId + '/data-templates'
  const [list, setList] = useState<Summary[]>()
  const [options, setOptions] = useState<ModuleOptions>({ api: [], ui: [], modules: [] })
  const [query, setQuery] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const [editor, setEditor] = useState<Editor>()
  const [generated, setGenerated] = useState<{ rows: JsonObject[]; selected: number[]; preset: string }>()
  const [detail, setDetail] = useState<Detail>()
  const [removing, setRemoving] = useState<string>()
  useUnsavedChanges(!!editor)

  useEffect(() => {
    const controller = new AbortController()
    api<{ templates: Summary[] }>(path, undefined, controller.signal)
      .then(result => { if (!controller.signal.aborted) setList(result.templates) })
      .catch(err => { if (!controller.signal.aborted) setError(errorMessage(err)) })
    api<ModuleOptions>('/projects/' + projectId + '/test-modules', undefined, controller.signal)
      .then(result => { if (!controller.signal.aborted) setOptions(result) })
      .catch(() => { /* 模块来源读取失败不影响已保存的数据 */ })
    return () => controller.abort()
  }, [path, projectId])

  const grouped = new Map<string, Summary[]>()
  for (const entry of list ?? []) {
    const name = entry.module || ungrouped
    grouped.set(name, [...(grouped.get(name) ?? []), entry])
  }
  const moduleRows = [
    ...[...grouped.entries()].map(([name, datasets]) => ({
      name, datasets, rows: datasets.reduce((total, item) => total + item.rows, 0),
      updated: datasets.map(item => item.updated_at).sort().at(-1) ?? '',
      source: options.modules.find(item => item.name === name)?.source ?? '',
    })),
    ...options.modules.filter(item => !grouped.has(item.name)).map(item => ({
      name: item.name, datasets: [] as Summary[], rows: 0, updated: '', source: item.source,
    })),
  ]
  const key = query.trim().toLowerCase()
  const rows = moduleRows.filter(item => [item.name, ...item.datasets.map(dataset => dataset.name)]
    .join(' ').toLowerCase().includes(key))
  const editorModule = editor?.module || ''

  function begin(create: boolean, template?: Summary, moduleName?: string) {
    setError(''); setNotice(''); setDetail(undefined); setGenerated(undefined)
    setEditor({ create, name: template?.name ?? '', module: template?.module ?? moduleName ?? '',
      preset: template?.preset || 'orders', seed: template?.seed ?? '', count: template?.rows || 5, rows: [] })
    if (template) {
      void api<{ template: { rows: JsonObject[] } }>(path, { action: 'open', name: template.name })
        .then(result => setEditor(current => current && current.name === template.name
          ? { ...current, rows: result.template.rows } : current))
        .catch(err => setError(errorMessage(err)))
    }
  }

  async function generate() {
    if (!editor) return
    setBusy(true); setError('')
    try {
      const result = await api<{ rows: JsonObject[] }>('/projects/' + projectId + '/data-factory',
        { preset: editor.preset, count: editor.count, seed: editor.seed.trim() })
      setGenerated({ rows: result.rows, selected: result.rows.map((_, index) => index), preset: editor.preset })
      setNotice('已生成 ' + result.rows.length + ' 行预览，请勾选需要导入的行。')
    } catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  function importGenerated() {
    if (!generated || !editor) return
    const picked = generated.rows.filter((_, index) => generated.selected.includes(index))
    if (!picked.length) { setError('请至少勾选一行数据。'); return }
    setEditor({ ...editor, rows: picked })
    setGenerated(undefined)
    setError('')
    setNotice('已导入 ' + picked.length + ' 行数据，可在下方表格继续编辑。')
  }

  async function closeEditor() {
    if (editor && !(await host.confirm('当前数据集尚未保存。是否关闭窗口？'))) return
    setEditor(undefined)
  }

  async function save(event: FormEvent) {
    event.preventDefault()
    if (!editor) return
    if (!editor.rows.length) { setError('请至少保留一行数据。'); return }
    setBusy(true); setError('')
    try {
      const result = await api<{ templates: Summary[] }>(path, {
        action: 'save', create: editor.create, name: editor.name.trim(), module: editor.module.trim(),
        preset: editor.preset, seed: editor.seed.trim(), rows: editor.rows,
      })
      setList(result.templates); setEditor(undefined)
      setNotice('已保存数据集「' + editor.name.trim() + '」。')
      await refresh()
    } catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  async function openDetail(module: string) {
    setError(''); setNotice(''); setBusy(true)
    try {
      const datasets = grouped.get(module) ?? []
      const loaded = await Promise.all(datasets.map(item =>
        api<{ template: { rows: JsonObject[] } }>(path, { action: 'open', name: item.name })
          .then(result => ({ name: item.name, rows: result.template.rows }))))
      const rows = Object.fromEntries(loaded.map(item => [item.name, item.rows]))
      setDetail({ name: module, active: loaded[0]?.name ?? '', rows: { ...rows }, original: rows })
    } catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  async function saveDetail() {
    if (!detail || !detail.active) return
    setBusy(true); setError('')
    try {
      const template = (list ?? []).find(item => item.name === detail.active)
      const result = await api<{ templates: Summary[] }>(path, {
        action: 'save', create: false, name: detail.active, module: detail.name === ungrouped ? '' : detail.name,
        preset: template?.preset ?? '', seed: template?.seed ?? '', rows: detail.rows[detail.active] ?? [],
      })
      setList(result.templates)
      const rows = Object.fromEntries(Object.entries(detail.rows).map(([name, value]) => [name, [...value]]))
      setDetail({ ...detail, rows, original: rows })
      setNotice('已保存「' + detail.active + '」的 ' + (detail.rows[detail.active]?.length ?? 0) + ' 行数据。')
      await refresh()
    } catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  async function removeDataset(name: string) {
    setBusy(true); setError('')
    try {
      const result = await api<{ templates: Summary[] }>(path, { action: 'delete', name, confirmed: true })
      setList(result.templates); setDetail(undefined)
      setNotice('已删除数据集「' + name + '」。')
      await refresh()
    } catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  async function removeModule() {
    if (!removing) return
    setBusy(true); setError('')
    try {
      const result = await api<{ templates: Summary[] }>(path, {
        action: 'delete-module', module: removing === ungrouped ? '' : removing, confirmed: true,
      })
      setList(result.templates); setRemoving(undefined); setDetail(undefined)
      setNotice('已删除模块「' + removing + '」。')
      await refresh()
    } catch (err) { setError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  return <div className="request-content">
    <section className="panel">
      <div className="panel-heading"><div><h3>数据模块</h3>
        <span className="subtle">模块来自接口导入或 UI 工作台的测试模块，配置后可在接口调试中选用</span></div>
        <div className="actions">
          <label className="search"><Icon name="search" size={16} /><input aria-label="搜索模块或数据集"
            placeholder="搜索模块、数据集或批次" value={query} onChange={event => setQuery(event.target.value)} /></label>
          <button className="button primary" onClick={() => begin(true)}><Icon name="plus" size={15} />新增数据</button>
        </div>
      </div>
      <Notice text={error} error />
      <Notice text={notice} />
      <div className="table-scroll"><table>
        <thead><tr><th>模块</th><th>来源</th><th>数据集</th><th>数据条数</th><th>最近更新</th><th>操作</th></tr></thead>
        <tbody>{rows.map(item => <tr key={item.name}>
          <td><button type="button" className="button quiet data-name" onClick={() => void openDetail(item.name)}>{item.name}</button></td>
          <td>{item.source ? <span className={'badge ' + (item.source === 'UI' ? 'blue' : 'green')}>{item.source}</span> : <span className="subtle">—</span>}</td>
          <td>{item.datasets.length} 个</td>
          <td className="mono">{item.rows} 条</td>
          <td className="subtle">{formatTime(item.updated)}</td>
          <td><div className="actions">
            <button type="button" className="button quiet" onClick={() => void openDetail(item.name)}>详情</button>
            <MoreMenu variant="quiet">
              <MoreItem onSelect={() => begin(true, undefined, item.name === ungrouped ? '' : item.name)}>编辑</MoreItem>
              <MoreItem danger disabled={!item.datasets.length} onSelect={() => { setError(''); setNotice(''); setRemoving(item.name) }}>删除</MoreItem>
            </MoreMenu>
          </div></td>
        </tr>)}
        {!rows.length && <tr><td colSpan={6} className="table-empty">
          {!list || !options.modules.length ? '正在加载接口与 UI 模块…' : query ? '没有匹配的模块' :
            '没有找到可用模块。请先在接口测试中导入 OpenAPI（模块来自 tags），或在 UI 工作台登记模块。'}
        </td></tr>}
        </tbody>
      </table></div>
    </section>

    {detail && <Modal title={'模块详情 · ' + detail.name} close={() => setDetail(undefined)} wide>
      <div className="data-detail">
        <div className="data-detail-summary">
          <span>数据集 <strong>{Object.keys(detail.rows).length}</strong></span>
          <span>数据条数 <strong>{Object.values(detail.rows).reduce((total, value) => total + value.length, 0)}</strong></span>
          {detail.active && <span className="data-detail-dirty">
            {JSON.stringify(detail.rows[detail.active]) === JSON.stringify(detail.original[detail.active]) ? '未修改' : '有未保存修改'}
          </span>}
        </div>
        <Notice text={error} error />
        <Notice text={notice} />
        {Object.keys(detail.rows).length > 1 && <div className="data-detail-tabs" role="group" aria-label="切换数据集">
          {Object.keys(detail.rows).map(name => <button key={name} type="button" aria-pressed={detail.active === name}
            onClick={() => setDetail({ ...detail, active: name })}>{name}</button>)}
        </div>}
        {detail.active ? <>
          <div className="data-detail-dataset">
            <strong>{detail.active}</strong>
            <button type="button" className="button quiet danger-text" disabled={busy}
              onClick={() => void removeDataset(detail.active)}>删除该数据集</button>
          </div>
          <RowEditor rows={detail.rows[detail.active] ?? []} onChange={value => setDetail({
            ...detail, rows: { ...detail.rows, [detail.active]: value },
          })} />
          <div className="modal-form-footer">
            <button type="button" className="button secondary" onClick={() => setDetail(undefined)}>关闭</button>
            <button type="button" className="button secondary" disabled={busy}
              onClick={() => begin(true, undefined, detail.name === ungrouped ? '' : detail.name)}>在此模块新增数据</button>
            <button type="button" className="button primary" disabled={busy} onClick={() => void saveDetail()}>保存数据修改</button>
          </div>
        </> : <div className="data-detail-empty">
          <Empty title="该模块还没有数据集">点击「在此模块新增数据」生成第一组测试数据。</Empty>
          <div className="modal-form-footer"><button type="button" className="button primary"
            onClick={() => begin(true, undefined, detail.name === ungrouped ? '' : detail.name)}>在此模块新增数据</button></div>
        </div>}
      </div>
    </Modal>}

    {editor && <Modal title={editor.create ? '新增测试数据' : '编辑测试数据'} busy={busy}
      close={() => void closeEditor()} wide>
      <form className="data-editor" onSubmit={event => void save(event)}>
        <section className="data-editor-section">
          <div className="data-editor-section-head"><span className="data-editor-step">1</span>
            <div><h3>基础信息</h3><p className="subtle">数据集名称与所属测试模块</p></div></div>
          <div className="new-project-environment">
            <label className="field">数据集名称<input required maxLength={120} readOnly={!editor.create} value={editor.name}
              placeholder="例如 采购订单主流程" onChange={event => setEditor({ ...editor, name: event.target.value })} /></label>
            <label className="field">所属模块<select required value={editorModule}
              onChange={event => setEditor({ ...editor, module: event.target.value })}>
              <option value="">未分组</option>
              {editor.module && !options.api.includes(editor.module) && !options.ui.includes(editor.module) &&
                <option value={editor.module}>{editor.module}（历史数据）</option>}
              {!!options.api.length && <optgroup label="接口模块">
                {options.api.map(name => <option key={name} value={name}>{name}</option>)}
              </optgroup>}
              {!!options.ui.length && <optgroup label="UI 模块">
                {options.ui.map(name => <option key={name} value={name}>{name}</option>)}
              </optgroup>}
            </select></label>
          </div>
          {!options.modules.length && <p className="data-editor-hint">当前项目还没有可用模块。模块来自接口导入的 tags 或 UI 工作台登记，请先到「接口管理」导入 OpenAPI。</p>}
        </section>
        <section className="data-editor-section">
          <div className="data-editor-section-head"><span className="data-editor-step">2</span>
            <div><h3>生成数据</h3><p className="subtle">选择模板自动生成，再在下方微调</p></div></div>
          <div className="domain-inline">
            <label className="field">数据模板<select value={editor.preset} onChange={event => setEditor({ ...editor, preset: event.target.value })}>
              {presets.map(item => <option key={item.value} value={item.value}>{item.label}</option>)}</select></label>
            <label className="field">批次标识<input required maxLength={80} value={editor.seed} placeholder="例如 release-1"
              onChange={event => setEditor({ ...editor, seed: event.target.value })} /></label>
            <label className="field">行数<input type="number" min={1} max={500} required value={editor.count}
              onChange={event => setEditor({ ...editor, count: Number(event.target.value) })} /></label>
            <button type="button" className="button secondary" disabled={busy || !editor.seed.trim()} onClick={() => void generate()}>
              <Icon name="play" size={14} />生成预览</button>
          </div>
          {generated && <div className="generated-preview">
            <div className="generated-preview-head">
              <strong>{presetLabel(generated.preset)} · 生成 {generated.rows.length} 行</strong>
              <span className="subtle">字段：{Object.keys(generated.rows[0] ?? {}).join('、')}</span>
            </div>
            <div className="generated-preview-actions">
              <button type="button" className="button quiet" onClick={() => setGenerated({
                ...generated,
                selected: generated.selected.length === generated.rows.length ? [] : generated.rows.map((_, index) => index),
              })}>{generated.selected.length === generated.rows.length ? '取消全选' : '全选'}</button>
              <span className="subtle">已勾选 {generated.selected.length} 行</span>
              <button type="button" className="button primary" disabled={!generated.selected.length} onClick={importGenerated}>
                导入选中数据</button>
            </div>
            <div className="table-scroll"><table>
              <thead><tr><th>导入</th>{Object.keys(generated.rows[0] ?? {}).map(field => <th key={field}>{field}</th>)}</tr></thead>
              <tbody>{generated.rows.slice(0, 50).map((row, index) => <tr key={index}
                className={generated.selected.includes(index) ? 'highlight' : undefined}>
                <td><input type="checkbox" aria-label={'导入第 ' + (index + 1) + ' 行'}
                  checked={generated.selected.includes(index)} onChange={event => setGenerated({ ...generated,
                    selected: event.target.checked ? [...generated.selected, index]
                      : generated.selected.filter(value => value !== index) })} /></td>
                {Object.keys(generated.rows[0] ?? {}).map(field => <td key={field} className="mono">{String(row[field])}</td>)}
              </tr>)}</tbody>
            </table></div>
            <p className="subtle">最多预览前 50 行，勾选仍覆盖全部生成数据。导入后会替换下方数据行，可在第 3 步继续逐格编辑。</p>
          </div>}
        </section>
        <section className="data-editor-section">
          <div className="data-editor-section-head"><span className="data-editor-step">3</span>
            <div><h3>数据行（{editor.rows.length}）</h3><p className="subtle">单元格可直接输入修改，也可新增或删除行</p></div></div>
          <RowEditor rows={editor.rows} onChange={value => setEditor({ ...editor, rows: value })} />
        </section>
        <Notice text={error} error />
        <div className="modal-form-footer"><button type="button" className="button secondary" disabled={busy}
          onClick={() => setEditor(undefined)}>取消</button>
          <button className="button primary" disabled={busy || !editor.name.trim() || !editor.module || !editor.rows.length}>
            {busy ? '保存中…' : '保存数据集'}</button></div>
      </form>
    </Modal>}

    {removing && <Modal title="删除模块" busy={busy} close={() => setRemoving(undefined)}>
      <div className="environment-form">
        <p>确认删除模块「{removing}」？将同时移除其下所有数据集与数据行，操作不可恢复。</p>
        <Notice text={error} error />
        <div className="modal-form-footer"><button type="button" className="button secondary" disabled={busy}
          onClick={() => setRemoving(undefined)}>取消</button>
          <button type="button" className="button danger" disabled={busy} onClick={() => void removeModule()}>确认删除</button></div>
      </div>
    </Modal>}
  </div>
}
