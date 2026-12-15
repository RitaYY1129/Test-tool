import { api, type Result, type Run } from './api'

type TaskState = 'running' | 'stopping' | 'finalizing' | 'completed' | 'failed' | 'cancelled' | 'timed_out'
type GateState = 'passed' | 'blocked' | 'pending'
export type Gate = {
  state: GateState
  http_samples: number
  checks: {
    metric: 'pass_rate' | 'p95_ms' | 'accessibility_issues' | 'reconciliation_differences'
    evidence_id?: number | null
    actual: number | null
    threshold: number
    operator: '>=' | '<='
    state: GateState
  }[]
}
export type TaskDetail = {
  schema_version: 1
  run: Run
  results: Result[]
  gate: Gate
  task: {
    id: number
    kind: 'api' | 'scenario' | 'suite' | 'reliability'
    domain?: 'api' | 'web' | 'erp' | 'industrial' | 'performance' | 'mixed' | 'suite' | 'fault' | 'reliability'
    scenario_id?: number | null
    suite_id?: number | null
    state: TaskState
    timeout_seconds: number | null
    environment_version: string
    progress: { recorded: number; skipped: number; total: number }
    heartbeat_at: string | null
    can_cancel: boolean
    stop_reason: 'cancelled' | 'timed_out' | null
    step_progress: { finished: number; total: number } | null
  }
}
export type BrowserTarget = { browser: 'chromium' | 'firefox' | 'webkit' | 'ego lite'; width: number; height: number }
export type ReplayMode = 'background' | 'visible' | 'ego'

function route(projectId: number) {
  return '/projects/' + projectId + '/tasks'
}

export function submitTask(projectId: number, options: {
  environment: string
  allow_write: boolean
  record_failure_video?: boolean
  timeout_seconds?: number
  environment_version?: string
} & ({ kind?: 'api'; ids: number[] } | { kind: 'scenario'; scenario_id: number; database_id?: number;
  browser_targets?: BrowserTarget[]; capture_baselines?: boolean; replay_mode?: ReplayMode }
  | { kind: 'suite'; suite_id: number; database_id?: number; browser_targets?: BrowserTarget[] })) {
  return api<{ schema_version: 1; task_id: number }>(route(projectId), options)
}

export function listTasks(projectId: number, signal: AbortSignal) {
  return api<{ schema_version: 1; runs: Run[] }>(route(projectId), undefined, signal)
}

export function readTask(projectId: number, taskId: number, signal: AbortSignal) {
  return api<TaskDetail>(route(projectId) + '/' + taskId, undefined, signal)
}

export function cancelTask(projectId: number, taskId: number) {
  return api<{ schema_version: 1; state: TaskState }>(route(projectId) + '/' + taskId + '/cancel', {})
}
