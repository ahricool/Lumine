import { computed, onMounted, onUnmounted, ref } from 'vue'
import { ApiError, request } from '../account'
import { active, uncertain, type Chat, type ChatMessage, type HistoryPage } from './types'

type Chunk = {
  session_id: number
  message_id: number
  run_id: number
  epoch: number
  seq: number
  kind: 'text' | 'tool' | 'file' | 'sync'
  text: string
}

// One instance lives for one immutable session id. Replacing the component
// closes only its EventSource. It never cancels the server's task.
export function useConversation(id: number, changed: (session: Chat) => void) {
  const path = '/sessions/' + id
  const chat = ref<Chat>()
  const messages = ref<ChatMessage[]>([])
  const connected = ref(false)
  const error = ref('')
  const more = ref(false)
  const paging = ref(false)
  const direct = computed(() => messages.value.find((m) => m.role === 'assistant' && active(m.state)))
  const exploring = computed(() => messages.value.some((m) => m.role === 'rsi' && active(m.state)))
  let cursor = 0
  let source: EventSource | undefined
  let disposed = false
  let refresh: Promise<void> | undefined
  let pending = false
  let timer: number, polling: number
  let queue: [number, Chunk][] = []

  function fail(e: unknown) {
    error.value = (e as Error).message
    if (e instanceof ApiError && [401, 403, 404].includes(e.status)) {
      messages.value = []
      chat.value = undefined
      source?.close()
      source = undefined
      connected.value = false
    }
  }
  async function older() {
    if (paging.value || !more.value || !messages.value.length) return
    paging.value = true
    try {
      const page: HistoryPage = await request(path + '?before=' + messages.value[0].id)
      if (disposed || !chat.value) return
      const first = messages.value[0].id
      messages.value.unshift(...page.messages.filter((m) => m.id < first))
      more.value = page.more
    } catch (e) {
      fail(e)
    } finally {
      paging.value = false
    }
  }
  function schedule() {
    if (!timer && !disposed)
      timer = window.setTimeout(() => {
        timer = 0
        sync()
      }, 120)
  }
  function apply(eventId: number, data: Chunk) {
    if (eventId <= cursor || data.session_id !== id) return
    if (data.kind === 'sync') return schedule()
    const m = messages.value.find((m) => m.id === data.message_id)
    if (!m || m.epoch !== data.epoch || m.run_id !== data.run_id) return schedule()
    if (data.seq <= (m.seq || 0)) return
    if (data.seq !== (m.seq || 0) + 1) return schedule()
    if (data.kind === 'text') m.content += data.text
    else m.events.push({ run_id: data.run_id, epoch: data.epoch, kind: data.kind, text: data.text })
    m.seq = data.seq
    cursor = eventId
  }
  function connect() {
    if (disposed || !chat.value || (source && source.readyState !== EventSource.CLOSED)) return
    const stream = new EventSource('/api' + path + '/stream?after=' + cursor)
    source = stream
    let reconnect = false
    stream.onopen = () => {
      if (stream !== source) return
      connected.value = true
      if (reconnect) schedule()
    }
    stream.onerror = () => {
      if (stream !== source) return
      connected.value = false
      reconnect = true
      if (stream.readyState === EventSource.CLOSED) {
        source = undefined
        schedule()
      }
    }
    stream.onmessage = (e) => {
      if (stream !== source || disposed) return
      const chunk: Chunk = JSON.parse(e.data)
      if (refresh) queue.push([Number(e.lastEventId), chunk])
      else apply(Number(e.lastEventId), chunk)
    }
  }
  // Buffer frames while reading the durable snapshot. Only replay frames
  // beyond its transaction cursor, even if the previous request completed late.
  function sync() {
    if (disposed) return Promise.resolve()
    if (refresh) {
      pending = true
      return refresh
    }
    refresh = (async () => {
      try {
        const page: HistoryPage = await request(path)
        if (disposed) return
        // A reconnect can span multiple pages. Include any older mutable cards
        // that were already loaded, without discarding immutable chat history.
        const previous = messages.value
        const mutable = previous.find(
          (m) =>
            (m.role === 'rsi' && !m.abandoned && m.state !== 'completed') ||
            active(m.state) ||
            uncertain(m.state),
        )
        const boundary = mutable?.id ?? previous.at(-1)?.id
        const fresh = page.messages
        let hasMore = page.more
        while (boundary && hasMore && fresh[0]?.id > boundary) {
          const next: HistoryPage = await request(path + '?limit=100&before=' + fresh[0].id)
          if (disposed) return
          if (!next.messages.length || next.messages[0].id >= fresh[0].id) break
          fresh.unshift(...next.messages)
          hasMore = next.more
        }
        const old = messages.value.filter((m) => m.id < fresh[0]?.id)
        // Extra rows at the head would shift the reader's scroll position.
        const first = messages.value[0]?.id
        const updated = first ? fresh.filter((m) => m.id >= first) : fresh
        if (!old.length) more.value = hasMore || updated.length !== fresh.length
        messages.value = [...old, ...updated]
        chat.value = page.session
        cursor = page.cursor
        error.value = ''
        changed(page.session)
        connect()
      } catch (e) {
        fail(e)
      } finally {
        refresh = undefined
        if (chat.value && !disposed) for (const event of queue) apply(...event)
        queue = []
        if (pending) {
          pending = false
          schedule()
        }
      }
    })()
    return refresh
  }
  onMounted(() => {
    sync()
    let ticks = 0
    polling = window.setInterval(() => {
      if (!connected.value || exploring.value || ++ticks >= 10) {
        ticks = 0
        sync()
      }
    }, 3000)
    window.addEventListener('online', sync)
  })
  onUnmounted(() => {
    disposed = true
    source?.close()
    source = undefined
    window.removeEventListener('online', sync)
    clearInterval(polling)
    clearTimeout(timer)
  })
  return { chat, messages, connected, error, more, paging, direct, sync, older }
}
