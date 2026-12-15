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

/** 执行时长：数据库里的时间是 UTC 字符串，统一用 reportTimestamp 解析。 */
export function formatRunDuration(started?: string, finished?: string) {
  const begin = reportTimestamp(started)
  const end = reportTimestamp(finished)
  if (!Number.isFinite(begin) || !Number.isFinite(end) || end < begin) return '—'
  const seconds = Math.max(1, Math.round((end - begin) / 1000))
  if (seconds < 60) return seconds + ' 秒'
  const minutes = Math.floor(seconds / 60)
  const rest = seconds % 60
  if (minutes < 60) return rest ? minutes + ' 分 ' + rest + ' 秒' : minutes + ' 分'
  return Math.floor(minutes / 60) + ' 时 ' + (minutes % 60) + ' 分'
}
