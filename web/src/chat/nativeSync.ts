import { account, request } from '../account'
import type { InjectionKey } from 'vue'
import type { Chat, ChatMessage } from './types'

export type NativePage = {
  version?: string
  session: Chat
  messages: ChatMessage[]
  busy: boolean
  unchanged?: boolean
  more: boolean
}
export const transcriptKey: InjectionKey<Map<string, NativePage>> = Symbol('native transcripts')
export type NativeIndex = { sessions: Chat[]; version?: string }
type Binding = { directory_id: number; agent_id: number; thread?: string }

// Each subscription starts with the authorized DB snapshot. The server sends
// another frame only when a Worker refresh changes the committed version.
export function subscribe<T extends NativePage | NativeIndex>(
  target: Binding,
  receive: (data: T) => void,
  failed: (message: string) => void,
  known?: string,
) {
  const uid = account.value!.uid
  const url = new URL('/api/native/watch', location.href)
  url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:'
  url.searchParams.set('uid', String(uid))
  for (const [key, value] of Object.entries(target)) {
    if (value !== undefined) url.searchParams.set(key, String(value))
  }
  let socket: WebSocket | undefined
  let retry: number | undefined
  let stopped = false
  function current(ws: WebSocket) {
    return !stopped && socket === ws && account.value?.uid === uid
  }
  function disconnect() {
    clearTimeout(retry)
    socket?.close()
    socket = undefined
  }
  function connect() {
    if (stopped || document.hidden || account.value?.uid !== uid) return
    if (known) url.searchParams.set('known', known)
    else url.searchParams.delete('known')
    const ws = (socket = new WebSocket(url))
    ws.onmessage = (event) => {
      if (!current(ws)) return
      const data = JSON.parse(event.data)
      known = data.version
      if (data.error) failed(data.error)
      else receive(data)
    }
    ws.onclose = async (event) => {
      if (!current(ws)) return
      if (event.code === 4403) {
        known = undefined
        failed('会话访问权限已变化，请刷新。')
        return
      }
      if (event.code !== 4409) {
        // A proxy may decline the upgrade. Retain the HTTP read path while
        // reconnecting, and discard replies belonging to a previous selection.
        try {
          known = undefined
          const path = target.thread ? '/native/read' : '/native/list'
          const page = await request(path + '?prefer_cache=true', target)
          if (current(ws)) receive(page)
        } catch (e) {
          if (current(ws)) failed((e as Error).message)
        }
      }
      if (current(ws)) retry = window.setTimeout(connect, 2000)
    }
  }
  function visibility() {
    disconnect()
    connect()
  }
  document.addEventListener('visibilitychange', visibility)
  connect()
  return {
    refresh() {
      if (socket?.readyState === WebSocket.OPEN) socket.send('refresh')
      else if (socket?.readyState !== WebSocket.CONNECTING) visibility()
    },
    close() {
      stopped = true
      document.removeEventListener('visibilitychange', visibility)
      disconnect()
    },
  }
}
