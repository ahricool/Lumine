export type DirectoryInput = {
  host_id: number
  path: string
  alias: string
  agent_ids: number[]
  archived: boolean
}
export interface Directory extends DirectoryInput {
  id: number
  online: boolean
  reason: string
  running: number
}
export interface Chat {
  id: string
  thread?: string
  revision?: string
  host_id: number
  directory_id: number
  agent_id: number
  title: string
  updated_at: string
  state: string
  reason: string
  path: string
  host_name: string
  agent_name: string
  engine: string
}
export interface ChatMessage {
  id: number
  role: 'assistant' | 'user'
  content: string
  created_at: string
}

// The controller owns the live binding. The Worker owns the running CLI.
export type AgentPrompt = {
  title: string
  detail: string
  question: boolean
  options: string[]
  token: string
}
export interface Permit {
  id: string
  agent_id: number
  directory_id: number
  thread?: string
  review: boolean
  own: boolean
  stopping: boolean
  prompt?: AgentPrompt
  elapsed_ms?: number
  remind_after?: number | null
  startedAt?: number
}
export type Preview = {
  truncated?: boolean
  afterId: number
  questions: {
    id: string
    content: string
    attempted?: boolean
    sent?: boolean
    replies: { kind: string; segment?: number; content: string }[]
  }[]
  failure?: string
  command?: boolean
}
export type Pending = Preview & {
  startedAt: number
  client_id: string
  nativeId?: string
  detached?: boolean
  prompt?: AgentPrompt
  ready?: boolean
  delivery?: Promise<void>
}
export type ModelChoice = { model: string; effort: string | null; fast: boolean | null }
export type View = {
  selection?: ModelChoice | null
  results?: { id: string; command: string; content: string; after: number; time: string }[]
  draft: string
  submittedId?: string
  pending?: Pending
  finishing?: Preview
  completedCalls?: Set<string>
  awaitingPage?: boolean
  interrupted?: { thread: string; afterId: number; offset: number; count: number }
  recovery?: string[]
  issue?: string
  scroll?: { id: number; offset: number }
}
export const active = (state = '') =>
  ['queued', 'assigned', 'starting', 'running', 'pausing', 'cancelling'].includes(state)
export const uncertain = (state = '') => ['waiting', 'interrupted'].includes(state)
export const retryable = (state = '') => ['failed', 'cancelled', 'timeout'].includes(state)
export function label(state: string, states: Record<string, string>) {
  if (state === 'unknown') return '状态未知'
  if (state === 'queued') return '待处理'
  if (state === 'waiting') return '等待核对'
  return states[state] || '新会话'
}
export function clientId() {
  // randomUUID requires a secure context. getRandomValues also supports LAN HTTP.
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  bytes[6] = (bytes[6] & 15) | 64
  bytes[8] = (bytes[8] & 63) | 128
  return Array.from(bytes, (b) => b.toString(16).padStart(2, '0'))
    .join('')
    .replace(/(.{8})(.{4})(.{4})(.{4})(.{12})/, '$1-$2-$3-$4-$5')
}

// A first turn can already have a native thread while its local view is
// still keyed by the temporary composer ID.
export function pendingView(views: Map<string, View>, call: Permit) {
  const prefix = call.directory_id + '.' + call.agent_id + '.'
  for (const entry of views) {
    if (entry[0].startsWith(prefix) && entry[1].pending?.client_id === call.id) return entry
  }
}

// Successful streams can finish after their Conversation unmounts. Keep
// their IDs until both the displayed rows and any older poll are retired.
export function filterPermits(views: Map<string, View>, rows: Permit[]) {
  const hidden = new Set<string>()
  for (const view of views.values()) {
    view.completedCalls?.forEach((id) => hidden.add(id))
  }
  return rows.filter((call) => call.review || !hidden.has(call.id))
}
export function callLabel(call: Permit) {
  return call.thread ? '会话 ' + call.thread.slice(-8) : '请求 ' + call.id.slice(-8)
}
