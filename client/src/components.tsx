import { createContext, useContext, useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import type { Check } from './api'
import { methodColor, pretty } from './api'

export function useEditorFocus(busy: boolean, initially = false) {
  const input = useRef<HTMLInputElement>(null)
  const [request, setRequest] = useState(initially ? 1 : 0)
  const handled = useRef(0)
  useEffect(() => {
    if (busy || request === handled.current || !input.current) return
    handled.current = request
    input.current.focus()
  }, [busy, request])
  return [input, () => setRequest(value => value + 1)] as const
}

export function Icon({ name, size = 18 }: { name: string; size?: number }) {
  const paths: Record<string, ReactNode> = {
    home: <><rect x="3" y="3" width="7" height="7" rx="1" /><rect x="14" y="3" width="7" height="7" rx="1" /><rect x="3" y="14" width="7" height="7" rx="1" /><rect x="14" y="14" width="7" height="7" rx="1" /></>,
    request: <><path d="m13 2-9 12h7l-1 8 10-12h-7l1-8Z" /></>,
    cases: <><rect x="5" y="4" width="14" height="17" rx="2" /><path d="M9 4V2h6v2M9 10h6m-6 5h6" /></>,
    history: <><circle cx="12" cy="12" r="9" /><path d="M12 7v5l3 2" /></>,
    search: <><circle cx="10.5" cy="10.5" r="5.5" /><path d="m15 15 4 4" /></>,
    plus: <path d="M12 5v14M5 12h14" />,
    upload: <><path d="M12 16V4m-4 4 4-4 4 4M5 16v4h14v-4" /></>,
    play: <path d="m8 5 11 7-11 7V5Z" />,
    chevron: <path d="m9 6 6 6-6 6" />,
    'chevron-down': <path d="m6 9 6 6 6-6" />,
    folder: <path d="M3 7h7l2 2h9v10H3z" />,
    copy: <><rect x="8" y="8" width="12" height="12" rx="2" /><path d="M16 8V4H4v12h4" /></>,
    browser: <><rect x="3" y="4" width="18" height="16" rx="2" /><path d="M3 9h18M7 6.5h1m2 0h1" /></>,
  }
  return <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round">{paths[name]}</svg>
}

export function Method({ value }: { value: string }) {
  return <span className={'method ' + methodColor(value)}>{value}</span>
}

export function ViewTabs({ label, selected, options }: {
  label: string; selected: string; options: { value: string; label: string; href: string }[]
}) {
  const active = options.find(item => item.value === selected) ?? options[0]
  return <nav className="view-tabs" aria-label={label}>
    {options.map(item => <a key={item.value} href={item.href} aria-current={item === active ? 'page' : undefined}>{item.label}</a>)}
  </nav>
}

const MoreMenuClose = createContext<() => void>(() => {})

/** 次要操作收进「更多」下拉，页面只留必要按钮；点击外部或 Esc 收起。
 *  菜单用 fixed 定位，避免被表格横向滚动容器裁切。 */
export function MoreMenu({ label = '更多', variant = 'secondary', disabled = false, children }: {
  label?: string; variant?: 'secondary' | 'quiet'; disabled?: boolean; children: ReactNode
}) {
  const [open, setOpen] = useState(false)
  const shell = useRef<HTMLDivElement>(null)
  const list = useRef<HTMLDivElement>(null)

  function place() {
    const trigger = shell.current
    const box = list.current
    if (!trigger || !box) return
    const rect = trigger.getBoundingClientRect()
    const width = box.offsetWidth
    const height = box.offsetHeight
    const left = Math.max(8, Math.min(window.innerWidth - width - 8, rect.right - width))
    const below = rect.bottom + 5
    box.style.left = left + 'px'
    box.style.top = (below + height > window.innerHeight - 8 ? Math.max(8, rect.top - height - 5) : below) + 'px'
  }

  useLayoutEffect(() => { if (open) place() }, [open])
  useEffect(() => {
    if (!open) return
    function dismiss(event: MouseEvent) {
      if (event.target instanceof Node && !shell.current?.contains(event.target)) setOpen(false)
    }
    function escape(event: KeyboardEvent) { if (event.key === 'Escape') setOpen(false) }
    const reposition = () => place()
    document.addEventListener('mousedown', dismiss)
    document.addEventListener('keydown', escape)
    window.addEventListener('scroll', reposition, true)
    window.addEventListener('resize', reposition)
    return () => {
      document.removeEventListener('mousedown', dismiss)
      document.removeEventListener('keydown', escape)
      window.removeEventListener('scroll', reposition, true)
      window.removeEventListener('resize', reposition)
    }
  }, [open])
  return <div className="more-menu" ref={shell}>
    <button type="button" className={'button ' + variant + ' more-menu-trigger'} aria-haspopup="menu" aria-expanded={open}
      disabled={disabled} onClick={() => setOpen(value => !value)}>{label}<Icon name="chevron-down" size={12} /></button>
    {open && <div className="more-menu-list" role="menu" ref={list}>
      <MoreMenuClose.Provider value={() => setOpen(false)}>{children}</MoreMenuClose.Provider>
    </div>}
  </div>
}

export function MoreItem({ children, onSelect, danger = false, disabled = false }: {
  children: ReactNode; onSelect: () => void; danger?: boolean; disabled?: boolean
}) {
  const close = useContext(MoreMenuClose)
  return <button type="button" role="menuitem" disabled={disabled} className={'more-menu-item' + (danger ? ' danger-text' : '')}
    onClick={() => { close(); onSelect() }}>{children}</button>
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return <div className="empty"><span className="empty-icon"><Icon name="folder" size={23} /></span><strong>{title}</strong>{children && <p>{children}</p>}</div>
}

export function AssetTable({ heading, createLabel, rows, total, loading, busy, empty, search, statusColumn = false, toolbar, onCreate, onOpen, children }: {
  heading: string
  createLabel: string
  rows: { id: number; name: string; detail: string; status?: string }[]
  total: number
  loading: boolean
  busy: boolean
  empty: string
  statusColumn?: boolean
  toolbar?: ReactNode
  search?: { label: string; placeholder: string; value: string; update: (value: string) => void }
  onCreate: () => void
  onOpen: (id: number) => void
  children?: ReactNode
}) {
  return <section className="panel asset-catalog">
    {toolbar && <div className="panel-tabbar">{toolbar}</div>}
    <div className="panel-heading asset-toolbar">
      <div className="asset-heading"><h3>{heading}</h3>{!loading && <span className="subtle">{total} 条</span>}</div>
      <div className="actions">
        {search && <label className="search"><Icon name="search" size={16} />
          <input aria-label={search.label} placeholder={search.placeholder} value={search.value}
            onChange={event => search.update(event.target.value)} /></label>}
        <button type="button" className="button primary" disabled={busy || loading} onClick={onCreate}>
          <Icon name="plus" size={15} />{createLabel}
        </button>
      </div>
    </div>
    {children}
    <div className="table-scroll">
      <table className="asset-table">
        <thead><tr><th scope="col">名称</th><th scope="col">配置</th>{statusColumn && <th scope="col">最近执行</th>}<th scope="col">操作</th></tr></thead>
        <tbody>{rows.map(row => <tr key={row.id}>
          <td><button type="button" className="button quiet asset-name" disabled={busy} onClick={() => onOpen(row.id)}>{row.name}</button></td>
          <td className="asset-metadata">{row.detail}</td>
          {statusColumn && <td>{row.status || '—'}</td>}
          <td><button type="button" className="button quiet" disabled={busy} aria-label={'打开 ' + row.name} onClick={() => onOpen(row.id)}>
            打开 <Icon name="chevron" size={13} />
          </button></td>
        </tr>)}
        {!rows.length && <tr><td className="asset-empty" colSpan={statusColumn ? 4 : 3}>{loading ? '正在加载…' : empty}</td></tr>}</tbody>
      </table>
    </div>
  </section>
}

/** 通用分页：除上一页/下一页外，允许直接输入页码跳转。 */
export function Pager({ page, pageSize, total, onChange, children }: {
  page: number; pageSize: number; total: number; onChange: (page: number) => void; children?: ReactNode
}) {
  const pages = Math.max(1, Math.ceil(total / pageSize))
  const [input, setInput] = useState(String(page + 1))
  useEffect(() => setInput(String(page + 1)), [page])
  function go(value: number) {
    const target = Math.min(pages, Math.max(1, value))
    setInput(String(target))
    if (target !== page + 1) onChange(target - 1)
  }
  function commit() {
    const parsed = Number(input)
    go(Number.isFinite(parsed) ? Math.trunc(parsed) : page + 1)
  }
  return <div className="pagination">
    {children}
    <div className="actions">
      <button type="button" className="button secondary" disabled={page <= 0} onClick={() => go(page)}>上一页</button>
      <input className="page-input" type="number" min={1} max={pages} aria-label="页码" value={input}
        onChange={event => setInput(event.target.value)} onBlur={commit}
        onKeyDown={event => { if (event.key === 'Enter') { event.preventDefault(); commit() } }} />
      <span className="subtle">/ {pages}</span>
      <button type="button" className="button secondary" disabled={(page + 1) * pageSize >= total} onClick={() => go(page + 2)}>下一页</button>
    </div>
  </div>
}

export function Notice({ text, error = false }: { text: string; error?: boolean }) {
  return text ? <div className={'notice' + (error ? ' danger' : '')} role={error ? 'alert' : 'status'}>{text}</div> : null
}

export function JsonView({ value }: { value: unknown }) {
  return <pre className="code-view">{pretty(value)}</pre>
}

export function JsonInput({ label, value, onChange }: {
  label: string
  value: string
  onChange: (value: string) => void
}) {
  const id = useId()
  return <div className="editor-field">
    <label htmlFor={id}>{label}</label>
    <textarea id={id} spellCheck={false} value={value} onChange={event => onChange(event.target.value)} />
  </div>
}

export function Checks({ checks }: { checks: Check[] }) {
  if (!checks.length) return <Empty title="没有断言记录" />
  return <div className="table-scroll"><table>
    <thead><tr><th>结果</th><th>断言</th><th>期望</th><th>实际</th></tr></thead>
    <tbody>{checks.map((check, index) => <tr key={index}>
      <td><span className={'badge ' + (check.passed ? 'green' : 'red')}>{check.passed ? '通过' : '失败'}</span></td>
      <td>{check.path || ({ status_code: 'HTTP 状态', response_time: '响应耗时' }[check.type] ?? check.type)}</td>
      <td className="mono">{pretty(check.expected)}</td><td className="mono">{pretty(check.actual)}</td>
    </tr>)}</tbody>
  </table></div>
}
