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
  id: number | string
  thread?: string
  revision?: string
  host_id: number
  directory_id: number
  agent_id: number
  title: string
  pinned: boolean
  archived: boolean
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
  session_id: number
  abandoned?: boolean
  role: 'assistant' | 'user' | 'rsi'
  content: string
  created_at: string
  task_id: string
  state?: string
  reason: string
  run_id: number | null
  epoch: number | null
  seq: number
  events: { run_id: number; epoch: number; kind: 'file' | 'tool'; text: string }[]
  rsi?: {
    goal: string
    rounds: number
    completed: number
    budget: number
    calls: number
    best: number | null
  }
}
export interface HistoryPage {
  session: Chat
  messages: ChatMessage[]
  more: boolean
  cursor: number
}

// Only non-sensitive display preferences are persisted in browser storage.
// The parent App owns these views so logging out also clears all drafts.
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
  prompt?: AgentPrompt
  elapsed_ms?: number
  remind_after?: number | null
  startedAt?: number
}
export type Preview = {
  afterId: number
  questions: {
    id: string
    content: string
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
  prompt?: AgentPrompt
  ready?: boolean
  delivery?: Promise<void>
}
export type View = {
  results?: { id: string; command: string; content: string; after: number; time: string }[]
  draft: string
  pending?: Pending
  finishing?: Preview
  completedCalls?: Set<string>
  awaitingPage?: boolean
  recovery?: string[]
  issue?: string
  scroll?: { id: number; offset: number }
}
export const active = (state = '') =>
  ['queued', 'assigned', 'starting', 'running', 'pausing', 'cancelling'].includes(state)
export const uncertain = (state = '') => ['waiting', 'interrupted'].includes(state)
export const retryable = (state = '') => ['failed', 'cancelled', 'timeout'].includes(state)
export function label(state: string, states: Record<string, string>) {
  if (state === 'draft') return '草稿'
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
