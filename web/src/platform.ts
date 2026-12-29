import type { Task } from './model'
export interface Config {
  name: string
  description: string
  tags: string[]
  enabled: boolean
  archived: boolean
  shared: boolean
  users: number[]
}
export interface HostConfig extends Config {
  runtime: 'codex' | 'api'
  transport: 'worker' | 'ssh' | 'http'
  address: string
  port: number
  reference: string
  maintenance: boolean
  accepting: boolean
}
export interface Spec extends Config {
  engine?: string
  host_id: number
  role: string
  prompt: string
  model: string
  revision: string
  icon: string
  directory: string
  permission: string
  tools: string[]
  seconds: number
  calls: number
}
export const engineNames: Record<string, string> = {
  codex: 'Codex',
  agy: 'Antigravity (agy)',
  claude: 'Claude Code',
}
export type Host = {
  id: number
  active: number
  held: number
  deploying: boolean
  deployment?: {
    username: string
    host_key: string
    fingerprint: string
    origin: string
    codex_path: string
    updated_at: string
    state: 'queued' | 'deploying' | 'connecting' | 'ready' | 'failed'
      | 'uninstall_queued' | 'uninstalling' | 'uninstall_failed' | 'uninstalled'
    current?: string
    target: string
    outdated: boolean
    expected_version: string
    error?: string
  }
  link?: { heartbeat: string; version: string; protocol: number }
  last_disconnect?: string
  last_execution?: string
  config: HostConfig
  online: boolean
  used: number
  last_success: string
  checked_at: string
  created_at: string
  updated_at: string
  health: {
    engines?: Record<string, string>
    projects?: boolean
    active?: number
    warning?: string
    os?: string
    arch?: string
    cores?: number
    cpu?: number
    memory?: number
    memory_used?: number
    disk?: number
    disk_used?: number
    gpu?: string | string[]
    latency?: number
    version?: string
    error?: string
    unsupported?: boolean
  }
}
export type Agent = {
  engine?: string
  id: number
  active: number
  config: Spec
  host_id: number
  used: number
  available: boolean
  model: string
  reason: string
  status: string
  stats: { calls?: number; tokens?: number; failed?: number; completed?: number }
}
export type Activity = {
  id: number
  kind: string
  message: string
  at: string
  run_id: number
  task_id: string
}
export type Overview = {
  hosts: Host[]
  agents: Agent[]
  settings: { strategy: string }
  stats: Record<string, number>
  commands: Record<string, Record<string, string>>
  states: Record<string, string>
  events: Activity[]
  spaces: { id: number; project: string; name: string }[]
  running: { task_id: string; title: string; agent_id: number; host_id: number }[]
  alerts: { task_id: string; id: number; state: string; title: string; reason: string }[]
  logs: { id: number; action: string; at: string; target: number }[]
}
export interface Details extends Task {
  directory_path?: string
  prompts?: (import('./chat/types').AgentPrompt & { request_id: number })[]
  session_id?: number
  run_id?: number
  incompatible_reason?: string
  abandoned?: boolean
  unresolved?: number[]
  state: string
  mode: string
  workspace_id: number
  priority: number
  seconds: number
  call_limit: number
}
export type Run = {
  epoch: number
  dispatch_reason: string
  attempt: number
  retries: number
  id: number
  state: string
  started_at: string
  ended_at: string
  created_at: string
  actual_model: string
  reason: string
  calls: number
  content: string
  snapshot?: {
    host: HostConfig
    agent: Spec
    version: string
    model: string
    calls: number
    seconds: number
  }
  usage?: {
    id: number
    operation: string
    state: string
    started_at: string
    ended_at: string
    model: string
    tokens: number
    cost_usd: number
  }[]
}
export const when = (t?: string) => (t ? new Date(t).toLocaleString('sv-SE').slice(5) : '—')
export const strategies: Record<string, string> = {
  load: '最低负载',
  round: '轮询分配',
  workspace: '工作区优先',
}
export const tags = (v: string) =>
  v
    .split(/[,，]/)
    .map((x) => x.trim())
    .filter(Boolean)
export const fmt = (v?: number | null) =>
  v == null ? '—' : Number(v).toLocaleString('zh-CN', { maximumFractionDigits: 7 })
export const kind: Record<string, string> = {
  question: '等待回答',
  call_end: '调用结束',
  abandon: '放弃',
  created: '创建',
  queued: '排队',
  assigned: '调度',
  queue: '等待',
  lease: '执行权',
  release: '释放',
  starting: '启动',
  running: '执行',
  connect: '连接',
  call: '请求',
  model: '模型',
  output: '输出',
  checkpoint: '检查点',
  completed: '完成',
  paused: '暂停',
  pausing: '暂停中',
  cancelled: '取消',
  cancelling: '取消中',
  timeout: '超时',
  failed: '失败',
  waiting: '待确认',
  interrupted: '中断',
  confirm: '确认',
  resume: '继续',
  retry: '重试',
  run: '新一轮',
}

export interface Member {
  id: number
  enabled: boolean
  username: string
  email: string
  role: 'user' | 'admin'
  running: number
  calls: number
  active: number
}
export type Audit = {
  id: number
  actor: number
  action: string
  target?: number
  at: string
  details: { before?: Partial<Config & Member>; after?: Partial<Config & Member> }
}

export const nativeSessions = (host: Host) =>
  host.health.projects && host.link?.protocol === 2 && Number(host.link.version.split('.')[1]) >= 4
