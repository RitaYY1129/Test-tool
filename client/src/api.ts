import { host } from './host'

export type Json = null | boolean | number | string | Json[] | { [key: string]: Json }
export type JsonObject = Record<string, Json>
export type Project = { id: number; name: string; environments?: number; api_cases?: number; scenarios?: number; runs?: number }
export type Environment = { name: string; base_url: string; ui_base_url?: string; authorized: boolean; version?: string;
  owner?: string; purpose?: string; agent?: string; test_username?: string; auth_login_path?: string }
export type Endpoint = { id: number; method: string; path: string; summary: string; module: string; websocket?: boolean }
export type Overview = { endpoints: Endpoint[]; environments: Environment[]; templates: string[] }
export type Request = {
  method: string
  path: string
  query: JsonObject
  headers: JsonObject
  path_parameters: JsonObject
  body: Json
  content_type: string
}
export type Assertion = { type: string; expected: Json; path?: string; operator?: string }
export type Check = Assertion & { passed: boolean; actual: Json }
export type Response = { status_code: number; elapsed_ms: number; headers: JsonObject; body: Json; assertions: Check[] }
export type Draft = { id?: string; name: string; request: Request; assertions: Assertion[] }
export type Case = {
  id: number
  name: string
  method: string
  path: string
  priority: string
  review_status: string
  risk: string
  module: string
}
export type Run = {
  id: number
  label: string
  status: string
  environment: string
  started_at: string
  finished_at?: string
  planned_total: number
  report_id: number | null
  case_names?: string[]
  result_counts?: Record<string, number>
  summary: { passed?: number; failed?: number; error?: number | string; skipped?: number; stopped?: boolean;
    stop_reason?: 'cancelled' | 'timed_out'; message?: string; task_kind?: string; domain?: string; compatibility?: boolean; report_kind?: string;
    recovery_ms?: number | null; unhealthy_samples?: number; reliability_mode?: 'stability' | 'recovery'; scenario_id?: number }
}
export type StepResult = {
  name: string
  action?: string
  kind: 'ui' | 'api' | 'sql' | 'simulation' | 'performance'
  status: string
  elapsed_ms?: number
  expected?: Json
  actual?: Json
  difference?: string
  tolerance?: string
  p95_ms?: number | null
  max_p95_ms?: number
  observations?: { status: string; status_code?: number; elapsed_ms?: number }[]
  engine?: 'k6'
  performance?: { p50_ms: number; p99_ms: number; max_p99_ms: number;
    error_percent: number; max_error_percent: number; requests_per_second: number
    stages?: { vus: number; duration: number; requests: number; p95_ms: number; p99_ms: number; error_percent: number }[] }
  frames?: { at_ms: number; enabled: boolean; expected: boolean }[]
  issues?: { rule: string; element: string }[]
  page_path?: string
  target_path?: string
  locator?: { by: string; value: string; name?: string }
  input_value?: string
  input_hidden?: boolean
  message?: string
}
export type Result = {
  case_id: number | null
  name: string
  status: string
  browser_target?: { browser: string; width: number; height: number } | null
  data_row?: number
  data_scenario?: string
  status_code?: number
  elapsed_ms?: number
  assertions?: Check[]
  sampled_at?: string
  fault_injection?: { path: string; effect: 'unavailable' | 'offline'; seconds: number; hits: number }
  request?: Request
  response_headers?: JsonObject
  response_body?: Json
  error?: string
  steps?: StepResult[]
  artifacts?: { name: string; content_type: string }[]
}

export async function api<T>(path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  const { ok, data } = await host.request(path, body === undefined ? undefined : JSON.stringify(body), signal)
  if (!ok) {
    const message = (data as { error?: string } | null)?.error
    throw new Error(message || '请求失败，请重试。')
  }
  return data as T
}

export function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : '操作失败，请重试。'
}

export function pretty(value: unknown) {
  return JSON.stringify(value ?? null, null, 2)
}

export function methodColor(method: string) {
  return method === 'GET' ? 'green' : method === 'DELETE' ? 'red' : 'blue'
}

export function writesData(method: string) {
  return !['GET', 'HEAD', 'OPTIONS'].includes(method)
}
