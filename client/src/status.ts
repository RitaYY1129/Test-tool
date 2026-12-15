import type { Run } from './api'

/** 全系统统一的执行结论：只有通过、失败、阻塞三种，执行中是临时态。 */
export type StatusKey = 'passed' | 'failed' | 'blocked' | 'running'

export const statusLabels: Record<StatusKey, string> = {
  passed: '通过', failed: '失败', blocked: '阻塞', running: '执行中',
}
export const statusTones: Record<StatusKey, 'green' | 'red' | 'amber' | 'blue'> = {
  passed: 'green', failed: 'red', blocked: 'amber', running: 'blue',
}

/** 单条用例 / 步骤 / 外部回流记录的原始状态归一化。 */
export function resultStatus(status: string): StatusKey {
  if (status === 'passed' || status === 'completed') return 'passed'
  if (status === 'failed' || status === 'error') return 'failed'
  if (status === 'running') return 'running'
  return 'blocked'
}

/** 一次执行（Run）的结论：以结果计数为准，未跑完或中断一律归为阻塞。 */
export function runStatus(run: Run): StatusKey {
  if (run.status === 'running') return 'running'
  const counts = run.result_counts
  const passed = counts?.passed ?? Number(run.summary.passed ?? 0)
  const failed = counts
    ? (counts.failed ?? 0) + (counts.error ?? 0)
    : Number(run.summary.failed ?? 0) + Number(run.summary.error ?? 0)
  if (failed > 0) return 'failed'
  if (run.summary.stop_reason === 'timed_out' || run.summary.stopped || run.summary.stop_reason === 'cancelled') return 'blocked'
  if (passed > 0) return 'passed'
  return 'blocked'
}

export function statusOf(key: StatusKey) {
  return { key, label: statusLabels[key], color: statusTones[key] }
}

export function runBadge(run: Run) {
  return statusOf(runStatus(run))
}

export function resultBadge(status: string) {
  return statusOf(resultStatus(status))
}
