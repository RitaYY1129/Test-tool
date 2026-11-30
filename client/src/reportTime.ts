const reportDateTime = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
})

export function reportTimestamp(value?: string) {
  if (!value) return NaN
  const normalized = value.replace(' ', 'T')
  return Date.parse(/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?$/.test(normalized) ? normalized + 'Z' : normalized)
}

export function formatReportTime(value?: string) {
  const timestamp = reportTimestamp(value)
  return Number.isFinite(timestamp) ? reportDateTime.format(timestamp) : value || '—'
}
