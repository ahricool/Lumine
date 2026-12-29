import { account, request } from '../account'
import { inject, onMounted, onBeforeUnmount, ref, shallowRef } from 'vue'
import { subscribe, transcriptKey, type NativePage } from './nativeSync'
import type { Chat, ChatMessage, Pending, View } from './types'

export function binding(chat: Chat) {
  return { directory_id: chat.directory_id, agent_id: chat.agent_id }
}
// Buffer the initial burst until the CLI has a turn ID. Keep a single ordered
// writer even if the conversation component unmounts while the stream is open.
export function deliver(chat: Chat, pending: Pending) {
  if (!pending.ready || pending.delivery || pending.failure || pending.questions.length < 2) return
  pending.delivery = (async () => {
    for (const message of pending.questions) {
      if (message.sent) continue
      if (!pending.ready) break
      message.attempted = true
      await request('/native/steer', {
        ...binding(chat),
        client_id: pending.client_id,
        message_id: message.id,
        content: message.content,
      })
      message.sent = true
    }
  })()
    .catch((e) => {
      pending.failure = (e as Error).message
    })
    .finally(() => {
      pending.delivery = undefined
    })
}
export class StreamInterrupted extends Error {
  constructor() {
    super('连接中断，请先核对主机上的会话记录。')
  }
}

function interrupted(): never {
  throw new StreamInterrupted()
}

export async function sendNative(chat: Chat, pending: Pending) {
  const uid = account.value!.uid
  const res = await fetch('/api/native/send', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Lumine': 'agent', 'X-Lumine-Uid': String(uid) },
    body: JSON.stringify({
      ...binding(chat),
      thread: chat.thread,
      client_id: pending.client_id,
      content: pending.questions[0].content,
    }),
  }).catch(interrupted)
  if (!res.ok || !res.body) {
    if (res.status === 401 && account.value?.uid === uid) account.value = null
    throw new Error((await res.json().catch(() => null))?.detail || '发送失败')
  }
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader()
  let buffer = ''
  while (true) {
    const { value, done } = await reader.read().catch(interrupted)
    if (done) throw new StreamInterrupted()
    buffer += value
    const lines = buffer.split('\n')
    buffer = lines.pop()!
    for (const line of lines) {
      if (!line.trim()) continue
      const item = JSON.parse(line)
      if (item.error) throw new Error(item.error)
      if (typeof item.output === 'string') return { output: item.output as string }
      if (item.thread) return { thread: item.thread as string }
      if (item.ready) {
        if (pending.ready === false) continue
        pending.nativeId = item.native_id
        pending.ready = true
        deliver(chat, pending)
      } else if (item.prompt) pending.prompt = item.prompt
      else {
        // Older Workers have no position. Split at least at local follow-ups.
        const question = pending.questions[item.after] ?? pending.questions.at(-1)!
        const last = question.replies.at(-1)
        if (item.kind === 'text' && last?.kind === 'text' && last.segment === item.segment) {
          last.content += item.delta
        } else {
          question.replies.push({ kind: item.kind, segment: item.segment, content: item.delta })
        }
      }
    }
  }
}

// Keep recent history as well as the latest Worker page. Bound both the
// number of mounted messages on return and the text held for inactive chats.
function recent(rows: ChatMessage[]) {
  let start = rows.length
  let size = 0
  while (start > 0 && rows.length - start < 150) {
    size += rows[start - 1].content.length
    if (size > 450_000) break
    start--
  }
  return start ? rows.slice(start) : rows
}

export function useConversation(
  target: Chat,
  view: View,
  changed: (c: Chat, cached?: boolean) => void,
) {
  const transcripts = inject(transcriptKey)!
  const key = target.thread && !target.reason ? target.id : undefined
  const saved = key ? transcripts.get(key) : undefined
  const chat = ref<Chat>(saved?.session ?? target)
  const messages = shallowRef<ChatMessage[]>(saved?.messages ?? [])
  let version = saved?.version
  const error = ref(''),
    more = ref(saved?.more ?? false),
    paging = ref(false),
    busy = ref(saved?.busy ?? false)
  let live: ReturnType<typeof subscribe> | undefined
  let disposed = false
  function failed(message: string) {
    if (disposed) return
    error.value = message
    if (key) transcripts.delete(key)
    view.finishing = undefined
    version = undefined
    messages.value = []
    more.value = false
    chat.value = { ...target }
    changed(chat.value)
  }
  function apply(page: NativePage, previous = false) {
    if (disposed) return
    if (page.session.thread !== target.thread) {
      failed('会话标识不匹配，请重新读取。')
      return
    }
    error.value = ''
    if (!page.unchanged) {
      const rows = page.messages
      if (previous) messages.value = [...rows, ...messages.value]
      else if (
        rows.length &&
        messages.value.length &&
        rows[0].id <= messages.value.at(-1)!.id + 1
      ) {
        messages.value = [...messages.value.filter((m) => m.id < rows[0].id), ...rows]
      } else messages.value = rows
      more.value = !!page.more && messages.value[0]?.id > 1
    }
    if (!previous) {
      view.awaitingPage = false
      version = page.version
      busy.value = !!page.busy
      chat.value = { ...target, ...page.session }
      changed(chat.value)
    }
    if (key) {
      const rows = recent(messages.value)
      transcripts.delete(key)
      transcripts.set(key, {
        session: chat.value,
        messages: rows,
        more: more.value || rows.length < messages.value.length,
        busy: busy.value,
        version,
      })
      if (transcripts.size > 12) transcripts.delete(transcripts.keys().next().value!)
    }
  }
  function load() {
    if (disposed) return
    if (!target.thread) changed(target)
    else if (live) live.refresh()
    else live = subscribe<NativePage>({ ...binding(target), thread: target.thread }, apply, failed, version)
  }
  async function older() {
    const before = messages.value[0]?.id
    if (!target.thread || !before || paging.value) return
    paging.value = true
    try {
      const page = await request('/native/read', { ...binding(target), thread: target.thread, before })
      if (before === messages.value[0]?.id) apply(page, true)
    } catch (e) {
      error.value = (e as Error).message
    } finally {
      paging.value = false
    }
  }
  onMounted(() => {
    if (key && saved) {
      // A matching version can leave the socket silent until the next update.
      transcripts.delete(key)
      transcripts.set(key, saved)
      changed(saved.session, true)
    }
    load()
  })
  onBeforeUnmount(() => {
    disposed = true
    live?.close()
  })
  return { chat, messages, error, more, paging, busy, sync: load, older }
}
