<script setup lang="ts">
import ConfirmDialog from '../ui/ConfirmDialog.vue'
import AppSelect from '../ui/AppSelect.vue'
import { computed, inject, onMounted, onUnmounted, ref, watch } from 'vue'
import {
  Archive,
  ChevronLeft,
  ChevronRight,
  Folder,
  FolderOpen,
  FolderPlus,
  GripVertical,
  MessageSquare,
  Pencil,
  Plus,
  RefreshCw,
  Search,
  Workflow,
  X,
} from 'lucide-vue-next'
import logo from '../logo.svg'
import NewTask from '../NewTask.vue'
import type { Overview } from '../platform'
import { nativeSessions, when } from '../platform'
import { account, request } from '../account'
import DirectoryEditor from './DirectoryEditor.vue'
import Conversation from './Conversation.vue'
import AgentRequest from './AgentRequest.vue'
import type { Permit } from './types'
import { active, clientId, label, uncertain, retryable, type Chat, type Directory, type View } from './types'
import { subscribe, transcriptKey, type NativeIndex } from './nativeSync'
import { useDirectoryDrag } from './useDirectoryDrag'
import './studio.css'

const p = defineProps<{
  data: Overview
  directoryId: number
  chatId: number | string
  previousChat: (directory: Directory, agent: number | '') => Chat['id']
  views: Map<number | string, View>
  threadCreated: (chat: Chat, thread: string) => void
}>()
const emit = defineEmits<{
  select: [session: number | string, directory: number]
  open: [string]
  hosts: []
}>()
const admin = account.value?.role === 'admin'
const preference = 'lumine.studio.' + account.value?.uid
const media = matchMedia('(max-width: 930px)')
const mobile = ref(media.matches)
const drawer = ref<'' | 'dirs' | 'sessions'>('')
const collapsed = ref({ dirs: false, sessions: false })
try {
  const pref = JSON.parse(localStorage.getItem(preference) || '{}')
  collapsed.value = { dirs: pref.dirs === true, sessions: pref.sessions === true }
} catch {}
const panes = [
  { key: 'dirs', title: '目录', icon: Folder },
  { key: 'sessions', title: '会话', icon: MessageSquare },
] as const
function visible(key: 'dirs' | 'sessions') {
  return mobile.value ? drawer.value === key : !collapsed.value[key]
}
function toggle(key: 'dirs' | 'sessions') {
  if (mobile.value) drawer.value = visible(key) ? '' : key
  else {
    collapsed.value[key] = !collapsed.value[key]
    try {
      localStorage.setItem(preference, JSON.stringify(collapsed.value))
    } catch {}
  }
}
function resize() {
  mobile.value = media.matches
  drawer.value = ''
}
const directoryEditor = ref<InstanceType<typeof DirectoryEditor>>()
const chatPanel = ref<InstanceType<typeof Conversation>>()
const editor = ref<InstanceType<typeof NewTask>>()
const modal = ref<HTMLDialogElement>()

const hosts = computed(() =>
  p.data.hosts.filter((h) => !h.config.archived && h.config.transport === 'worker'),
)
const host = ref<number | ''>(''),
  agent = ref<number | ''>('')
const agents = computed(() =>
  p.data.agents.filter(
    (a) =>
      !a.config.archived &&
      hosts.value.some((h) => h.id === a.host_id) &&
      (!host.value || a.host_id === host.value),
  ),
)
const findHost = (id: number) => p.data.hosts.find((h) => h.id === id)?.config.name || '主机 #' + id
const findAgent = (id: number) => p.data.agents.find((a) => a.id === id)?.config.name || 'Agent #' + id
watch(host, () => {
  if (!agents.value.some((a) => a.id === agent.value)) agent.value = ''
})
const directories = ref<Directory[]>([])
const sessions = ref<Chat[]>([])
const directoryQuery = ref(''),
  query = ref(''),
  archivedDirs = ref(false),
  legacy = ref(typeof p.chatId === 'number' && !!p.chatId)
const directory = computed(() => directories.value.find((d) => d.id === p.directoryId))
const orderKey = computed(() => preference + (archivedDirs.value ? '.archivedOrder' : '.directoryOrder'))
const order = ref<number[]>([])
watch(
  orderKey,
  (key) => {
    order.value = []
    try {
      const ids = JSON.parse(localStorage.getItem(key) || '[]')
      if (Array.isArray(ids)) order.value = ids.filter(Number.isSafeInteger)
    } catch {}
  },
  { immediate: true },
)
const ordered = computed(() => {
  const rank = new Map(order.value.map((id, i) => [id, i]))
  const position = (d: Directory) => rank.get(d.id) ?? order.value.length
  return [...directories.value].sort((a, b) => position(a) - position(b))
})
const matched = computed(() =>
  ordered.value.filter(
    (d) =>
      (!host.value || d.host_id === host.value) &&
      (!agent.value || d.agent_ids.includes(agent.value)) &&
      [d.path, d.alias].join(' ').toLowerCase().includes(directoryQuery.value.trim().toLowerCase()),
  ),
)
function moveDirectory(from: number, to: number) {
  const ids = matched.value.map((d) => d.id)
  if (from === to || from < 0 || to < 0 || from >= ids.length || to >= ids.length) return
  // Replace only visible slots so filtering never moves unrelated directories.
  const visibleIds = new Set(ids)
  ids.splice(to, 0, ...ids.splice(from, 1))
  let next = 0
  order.value = ordered.value.map((d) => (visibleIds.has(d.id) ? ids[next++] : d.id))
  try {
    localStorage.setItem(orderKey.value, JSON.stringify(order.value))
  } catch {}
}
const { directoryList, drag, startDrag, trackDrag, endDrag, cancelDrag, moveByKey } =
  useDirectoryDrag(matched, moveDirectory)
const selected = computed(() => matched.value.find((d) => d.id === p.directoryId))
const name = (d: Directory) => d.alias || d.path.split('/').at(-1) || d.path
const currentChat = ref<Chat>()
const listedRunning = computed(() =>
  sessions.value.some((chat) => chat.thread && chat.id === p.chatId && chat.state === 'running'),
)
function hasLocalContent(view?: View) {
  return !!(view?.pending || view?.draft.trim() || view?.recovery?.length || view?.results?.length)
}
// Keep local drafts reachable after a stopped or failed first turn.
const visibleSessions = computed(() => {
  const d = selected.value
  const starting: Chat[] = []
  const pendingThreads = new Set<string>()
  if (d && !legacy.value && !d.reason && !d.archived) {
    for (const [key, view] of p.views) {
      if (typeof key !== 'string') continue
      const [dir, id, suffix] = key.split('.')
      if (Number(dir) !== d.id || !suffix.startsWith('new') || !d.agent_ids.includes(Number(id))) continue
      if (agent.value && Number(id) !== agent.value) continue
      if (key !== p.chatId && !hasLocalContent(view)) continue
      const title = view.pending?.questions[0].content.slice(0, 80) || view.results?.at(-1)?.command
      const chat = nativeChat(d, Number(id), { title })
      if (!chat.title.toLowerCase().includes(query.value.trim().toLowerCase())) continue
      starting.push({ ...chat, id: key, state: view.pending ? 'running' : 'draft' })
      if (view.pending?.nativeId) pendingThreads.add(dir + '.' + id + '.' + view.pending.nativeId)
    }
  }
  const existing = sessions.value.filter((chat) => !pendingThreads.has(String(chat.id)))
  return [...starting, ...existing].map((chat) => {
    if (p.views.get(chat.id)?.pending) return { ...chat, state: 'running' }
    const current = currentChat.value
    if (
      chat.thread &&
      current?.id === chat.id &&
      p.chatId === chat.id &&
      (chat.state === 'unknown' || current.state === 'running')
    )
      return { ...chat, state: current.state }
    return chat
  })
})
const outOfScope = computed(() => {
  const chat = currentChat.value
  if (!chat || chat.id !== p.chatId || loading.value) return false
  return (
    !selected.value ||
    (!!agent.value && agent.value !== chat.agent_id) ||
    legacy.value !== (typeof chat.id === 'number') ||
    !chat.title.toLowerCase().includes(query.value.trim().toLowerCase())
  )
})
const worker = computed(() => hosts.value.some((h) => h.config.transport === 'worker'))
const chatViews = computed(() => {
  if (!p.views.has(p.chatId)) p.views.set(p.chatId, { draft: '' })
  return p.views.get(p.chatId)!
})
const more = ref(false),
  offset = ref(0),
  limit = 30
const error = ref(''),
  busy = ref(false),
  loading = ref(true)
const modalError = ref('')
let listTicket = 0,
  dirsTicket = 0,
  poll: number,
  timer: number
async function loadDirs() {
  const n = ++dirsTicket
  try {
    const result = await request('/directories?archived=' + archivedDirs.value)
    if (n === dirsTicket) {
      directories.value = result.directories
      const visible = new Set(directories.value.flatMap((d) =>
        d.reason || d.archived ? [] : d.agent_ids.map((id) => d.id + '.' + id),
      ))
      for (const key of indexes.keys()) if (!visible.has(key)) indexes.delete(key)
      for (const [key, { session }] of transcripts) {
        if (!visible.has(session.directory_id + '.' + session.agent_id) || !installed(session.agent_id))
          transcripts.delete(key)
      }
    }
  } catch (e) {
    if (n === dirsTicket) error.value = (e as Error).message
  } finally {
    if (n === dirsTicket) loading.value = false
  }
}
const permits = ref<Permit[]>([])
// Successful streams can finish after their Conversation unmounts. Keep
// their IDs until both the displayed rows and any older poll are retired.
function filterPermits(rows: Permit[], hidePending: boolean) {
  const hidden = new Set<string>()
  for (const view of p.views.values()) {
    view.completedCalls?.forEach((id) => hidden.add(id))
    if (hidePending && view.pending) hidden.add(view.pending.client_id)
  }
  return rows.filter((call) => call.review || !hidden.has(call.id))
}
const visiblePermits = computed(() => filterPermits(permits.value, true))
let permitsTicket = 0
let loadingPermits = false
async function loadPermits() {
  loadingPermits = true
  const ticket = ++permitsTicket
  const rows: Permit[] = await request('/native/permits').catch(() => [])
  if (ticket !== permitsTicket) return
  loadingPermits = false
  const now = performance.now()
  for (const row of rows) {
    if (row.elapsed_ms !== undefined) row.startedAt = now - row.elapsed_ms
  }
  permits.value = filterPermits(rows, false)
  for (const view of p.views.values()) view.completedCalls?.clear()
}
// A newly created thread may not have its native ID yet. Never borrow a
// concurrent turn's clock just because it uses the same directory and CLI.
const currentPermit = computed(() => {
  const pending = p.views.get(p.chatId)?.pending
  return filterPermits(permits.value, false).find((call) =>
    !call.review && (pending
      ? call.id === pending.client_id
      : call.thread && p.chatId === [call.directory_id, call.agent_id, call.thread].join('.')),
  )
})
watch(() => p.views.get(p.chatId)?.pending?.ready, (ready) => {
  if (ready) loadPermits()
})
function callLabel(call: Permit) {
  return call.thread ? '会话 ' + call.thread.slice(-8) : '请求 ' + call.id.slice(-8)
}
async function release(call: Permit) {
  const action = call.review
    ? `已核实${callLabel(call)} 的进程已终止、文件及费用无误？确认后不会自动重试。`
    : `停止${callLabel(call)} 的这次调用？`
  if (!(await confirmation.value?.ask(call.review ? '确认已终止' : '停止调用', action))) return
  await work(async () => {
    await request(call.review ? '/native/confirm' : '/native/stop', {
      client_id: call.id,
      directory_id: call.directory_id,
      agent_id: call.agent_id,
    })
    await loadPermits()
    refresh()
  })
}
const listError = ref('')
const reading = ref(false)
function nativeChat(d: Directory, id: number, row?: Partial<Chat>): Chat {
  return {
    id: d.id + '.' + id + '.' + (row?.thread || 'new'),
    directory_id: d.id,
    host_id: d.host_id,
    agent_id: id,
    host_name: findHost(d.host_id),
    agent_name: findAgent(id),
    engine: p.data.agents.find((a) => a.id === id)?.engine || 'codex',
    path: d.path,
    title: row?.title || '新会话',
    updated_at: row?.updated_at || '',
    state: row?.state || (row?.thread ? 'unknown' : 'pending'),
    reason: d.reason,
    pinned: false,
    archived: false,
    thread: row?.thread,
  }
}
const nativeTarget = computed(() => {
  if (typeof p.chatId !== 'string' || !directory.value) return
  const [, id, thread] = p.chatId.split('.')
  if (thread.startsWith('new')) return { ...nativeChat(directory.value, Number(id)), id: p.chatId }
  return nativeChat(directory.value, Number(id), { thread })
})
const indexes = new Map<string, NativeIndex>()
const transcripts = inject(transcriptKey)!
function pruneTranscripts(binding: string, sessions: Chat[] = []) {
  const threads = new Set(sessions.map((s) => s.thread))
  for (const [key, { session }] of transcripts) {
    if (key.startsWith(binding + '.') && !threads.has(session.thread)) transcripts.delete(key)
  }
}
const subscriptions = new Map<number, ReturnType<typeof subscribe>>()
const issues = new Map<number, string>()
let followSelection = true

function present(items: Chat[]) {
  items.sort((a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at))
  // Each Agent's index arrives separately. Locate the restored chat in the
  // combined order until the user explicitly browses another page.
  if (followSelection && p.chatId) {
    const index = items.findIndex((chat) => chat.id === p.chatId)
    if (index >= 0) offset.value = Math.floor(index / limit) * limit
  }
  if (offset.value >= items.length) offset.value = 0
  sessions.value = items.slice(offset.value, offset.value + limit)
  more.value = items.length > offset.value + limit
}

function presentNative() {
  const d = selected.value
  if (!d || d.reason || d.archived) {
    listError.value = ''
    reading.value = false
    present([])
    return
  }
  const ids = d.agent_ids.filter((id) => !agent.value || agent.value === id)
  const search = query.value.trim().toLowerCase()
  listError.value = ids.map((id) => issues.get(id)).filter(Boolean).join(' · ')
  reading.value = ids.some((id) => !indexes.has(d.id + '.' + id) && !issues.has(id))
  present(
    ids.flatMap((id) =>
      (indexes.get(d.id + '.' + id)?.sessions || [])
        .filter((row) => row.title.toLowerCase().includes(search))
        .map((row) => nativeChat(d, id, row)),
    ),
  )
}

function closeIndexes() {
  for (const sub of subscriptions.values()) sub.close()
  subscriptions.clear()
  issues.clear()
}

function watchDirectory() {
  closeIndexes()
  ++listTicket
  clearTimeout(timer)
  followSelection = true
  offset.value = 0
  listError.value = ''
  const d = selected.value
  if (legacy.value) {
    present([])
    loadChats()
    return
  }
  presentNative()
  if (!d || d.reason || d.archived) return
  for (const id of d.agent_ids) {
    const key = d.id + '.' + id
    const sub = subscribe<NativeIndex>(
      { directory_id: d.id, agent_id: id },
      (page) => {
        issues.delete(id)
        indexes.set(key, page)
        pruneTranscripts(key, page.sessions)
        presentNative()
      },
      (error) => {
        indexes.delete(key)
        pruneTranscripts(key)
        issues.set(id, findAgent(id) + ' · ' + error)
        presentNative()
      },
      indexes.get(key)?.version,
    )
    subscriptions.set(id, sub)
  }
}

async function loadChats() {
  if (!legacy.value) {
    presentNative()
    return
  }
  const n = ++listTicket
  const d = selected.value
  if (!d) return
  reading.value = true
  try {
    const pages = await Promise.all(
      [true, false].map(async (archived) => {
        const items: Chat[] = []
        while (true) {
          const result = await request(
            '/sessions?' +
              new URLSearchParams({
                offset: String(items.length),
                directory_id: String(d.id),
                archived: String(archived),
                limit: '100',
                q: query.value.trim(),
                ...(agent.value ? { agent_id: String(agent.value) } : {}),
              }),
          )
          items.push(...result.sessions)
          if (!result.more || n !== listTicket) return items
        }
      }),
    )
    if (n === listTicket) {
      listError.value = ''
      present(pages.flat())
    }
  } catch (e) {
    if (n === listTicket) listError.value = (e as Error).message
  } finally {
    if (n === listTicket) reading.value = false
  }
}
function refreshIndexes() {
  if (legacy.value) loadChats()
  else for (const sub of subscriptions.values()) sub.refresh()
}
function refresh() {
  error.value = ''
  loadDirs()
  refreshIndexes()
  chatPanel.value?.sync()
  loadPermits()
}
watch(archivedDirs, () => {
  directories.value = []
  loadDirs()
})
watch(
  [() => selected.value?.id, () => selected.value?.agent_ids.join(','), () => selected.value?.reason,
    () => selected.value?.archived, legacy],
  watchDirectory,
)
watch([agent, query], () => {
  offset.value = 0
  if (!legacy.value) return presentNative()
  ++listTicket
  clearTimeout(timer)
  timer = window.setTimeout(loadChats, 100)
})
function paginate(step: number) {
  followSelection = false
  offset.value += step * limit
  loadChats()
}
function reveal() {
  reset()
  legacy.value = typeof p.chatId === 'number'
  archivedDirs.value = currentChat.value?.reason === '目录已归档'
}
function reset() {
  host.value = agent.value = ''
  directoryQuery.value = query.value = ''
  offset.value = 0
  archivedDirs.value = legacy.value = false
  loadChats()
}
function choose(d: Directory) {
  if (p.directoryId !== d.id) {
    const session = p.previousChat(d, agent.value)
    emit('select', session, d.id)
    query.value = ''
    legacy.value = typeof session === 'number' && !!session
    if (session && mobile.value) {
      drawer.value = ''
      return
    }
  }
  if (mobile.value) drawer.value = 'sessions'
  else if (collapsed.value.sessions) toggle('sessions')
}
function openChat(chat: Chat) {
  emit('select', chat.id, chat.directory_id)
  drawer.value = ''
  error.value = ''
}
let lastActivity = ''
function changed(chat: Chat, cached = false) {
  if (chat.id !== p.chatId) return
  currentChat.value = chat
  if (chat.directory_id !== p.directoryId) emit('select', chat.id, chat.directory_id)
  const activity = [chat.id, chat.updated_at, chat.state, chat.archived].join('/')
  if (activity !== lastActivity) {
    lastActivity = activity
    if (cached) return
    loadChats()
    loadDirs()
  }
}
async function work(fn: () => Promise<void>, inDialog = false) {
  if (busy.value) return
  busy.value = true
  error.value = modalError.value = ''
  try {
    await fn()
  } catch (e) {
    const msg = (e as Error).message
    if (inDialog) modalError.value = msg
    else error.value = msg
  } finally {
    busy.value = false
  }
}
function saved(d: Directory) {
  archivedDirs.value = d.archived
  loadDirs()
  chatPanel.value?.sync()
  if (!p.chatId) {
    directoryQuery.value = ''
    if (host.value && host.value !== d.host_id) host.value = ''
    if (agent.value && !d.agent_ids.includes(agent.value)) agent.value = ''
    choose(d)
  }
}
async function validate(d: Directory) {
  await work(async () => {
    await request('/directories/' + d.id + '/validate', {})
    refresh()
  })
}
const newDir = ref<Directory>(),
  targetAgent = ref<number>()
function installed(id: number) {
  const a = p.data.agents.find((item) => item.id === id)
  const h = hosts.value.find((item) => item.id === a?.host_id)
  return !!(
    a?.config.enabled &&
    !a.config.archived &&
    h?.online &&
    nativeSessions(h) &&
    h.health.engines?.[a.engine || 'codex']
  )
}
function startRsi() {
  editor.value?.show(true, directory.value, nativeTarget.value?.agent_id || agent.value || undefined)
}
function begin(current?: Chat) {
  const d = current ? directory.value : selected.value
  if (!d) {
    error.value = '请先从工作目录中选择可用目录。'
    return
  }
  if (!d.agent_ids.length) {
    error.value = '没有可用的 Agent，请联系管理员绑定。'
    return
  }
  newDir.value = d
  const a = current?.agent_id || agent.value
  targetAgent.value = a && d.agent_ids.includes(a) && installed(a) ? a : d.agent_ids.find(installed)
  modalError.value = ''
  modal.value?.showModal()
}
function create() {
  if (!newDir.value || !targetAgent.value) return
  modal.value?.close()
  query.value = ''
  offset.value = 0
  legacy.value = false
  host.value = agent.value = ''
  directoryQuery.value = ''
  const chat = nativeChat(newDir.value, targetAgent.value)
  if (hasLocalContent(p.views.get(chat.id))) chat.id += '-' + clientId()
  openChat(chat)
}
onMounted(() => {
  loadDirs()
  media.addEventListener('change', resize)
  loadPermits()
  poll = window.setInterval(() => {
    if (!document.hidden) {
      loadDirs()
      if (!loadingPermits) loadPermits()
    }
  }, 5000)
})
onUnmounted(() => {
  ++permitsTicket
  clearInterval(poll)
  closeIndexes()
  ++listTicket
  clearTimeout(timer)
  media.removeEventListener('change', resize)
})
const confirmation = ref<InstanceType<typeof ConfirmDialog>>()
</script>
<template>
  <ConfirmDialog ref="confirmation" />
  <div class="studio-inner" @keydown.esc="drag ? cancelDrag() : (drawer = '')">
    <div class="desk-filters">
      <div class="inline">
        <button
          v-for="pane in panes"
          :key="pane.key"
          :title="(visible(pane.key) ? '收起' : '展开') + pane.title"
          :aria-label="(visible(pane.key) ? '收起' : '展开') + pane.title"
          :aria-expanded="visible(pane.key)"
          class="pane-toggle"
          @click="toggle(pane.key)"
        >
          <component :is="pane.icon" :size="16" />{{ pane.title }}
        </button>
      </div>
      <AppSelect
        v-model="host"
        label="工作台主机"
        :options="[
          { value: '', label: '全部主机' },
          ...hosts.map((h) => ({ value: h.id, label: h.config.name + (h.online ? '' : ' · 离线') })),
        ]"
      />
      <AppSelect
        v-model="agent"
        label="工作台 Agent"
        :options="[
          { value: '', label: '全部 Agent' },
          ...agents.map((a) => ({ value: a.id, label: a.config.name + ' · ' + findHost(a.host_id) })),
        ]"
      />
      <div class="desk-search">
        <Search :size="15" /><input type="search" placeholder="搜索目录或路径" v-model="directoryQuery" />
      </div>
      <button class="icon-action" title="刷新工作台" aria-label="刷新工作台" @click="refresh">
        <RefreshCw :size="15" />
      </button>
      <button class="link standalone" @click="startRsi"><Workflow :size="16" />独立 RSI</button>
    </div>
    <div v-if="error" class="error">{{ error }}<button @click="refresh">刷新</button></div>
    <div class="error permit" v-for="call in visiblePermits" :key="call.id">
      {{ findAgent(call.agent_id) }} ·
      {{ directories.find((d) => d.id === call.directory_id)?.path || '目录 #' + call.directory_id }} ·
      {{ callLabel(call) }} ·
      {{ call.review ? '上次调用结果待核对' : '执行中' }}
      <AgentRequest
        v-if="call.prompt"
        :key="call.prompt.token"
        :prompt="call.prompt"
        endpoint="/native/answer"
        :binding="{ directory_id: call.directory_id, agent_id: call.agent_id, client_id: call.id }"
        @accepted="loadPermits"
      />
      <button class="link" @click="release(call)">{{ call.review ? '确认已终止' : '停止该调用' }}</button>
    </div>
    <div class="desk panel">
      <button v-if="mobile && drawer" aria-label="关闭抽屉" class="shade" @click="drawer = ''"></button>
      <aside v-if="visible('dirs')" class="side directories" aria-label="工作目录">
        <div class="side-title">
          <h2>工作目录</h2>
          <small>{{ matched.length }}</small>
          <button
            v-if="admin && worker"
            class="icon-action push"
            aria-label="添加目录"
            title="添加目录"
            @click="directoryEditor?.show(host || undefined)"
          >
            <FolderPlus :size="17" />
          </button>
          <button v-if="mobile" class="icon-action" aria-label="关闭目录" @click="drawer = ''">
            <X :size="17" />
          </button>
        </div>
        <div ref="directoryList" class="side-list">
          <article
            v-for="(d, index) in matched"
            :key="d.id"
            :data-directory-id="d.id"
            :class="{
              chosen: p.directoryId === d.id,
              dragging: drag?.from === index,
              'drop-before': drag?.to === index && index < drag.from,
              'drop-after': drag?.to === index && index > drag.from,
            }"
          >
            <button
              v-if="matched.length > 1"
              class="icon-action directory-grip"
              :aria-label="'调整目录顺序：' + name(d)"
              title="拖动排序，或按 ↑ ↓ 移动"
              @pointerdown="startDrag($event, index)"
              @pointermove="trackDrag"
              @pointerup="endDrag"
              @pointercancel="cancelDrag"
              @lostpointercapture="cancelDrag"
              @keydown.up.prevent="moveByKey($event, index, -1)"
              @keydown.down.prevent="moveByKey($event, index, 1)"
            >
              <GripVertical :size="16" />
            </button>
            <button class="directory-open" @click="choose(d)" :title="d.path">
              <b
                ><FolderOpen v-if="p.directoryId === d.id" :size="16" /><Folder v-else :size="16" />{{
                  name(d)
                }}</b
              >
              <small class="folder-path">{{ d.path }}</small>
              <small
                >{{ findHost(d.host_id) }} ·
                {{ d.agent_ids.map(findAgent).join('、') || '未绑定 Agent' }}</small
              >
              <small
                ><span :class="d.online ? 'positive' : 'negative'">● {{ d.online ? '在线' : '离线' }}</span> ·
                {{ d.running }} 运行中</small
              >
            </button>
            <div v-if="d.reason" class="negative reason">{{ d.reason }}</div>
            <div v-if="admin" class="item-actions">
              <button @click="directoryEditor?.show(d.host_id, d)"><Pencil :size="13" />编辑目录</button>
              <button v-if="!d.archived" :disabled="busy || !d.online" @click="validate(d)">
                <RefreshCw :size="13" />校验
              </button>
            </div>
          </article>
          <div v-if="!matched.length" class="side-info">
            <template v-if="loading">正在读取目录…</template>
            <template v-else-if="!worker"
              >没有可见的 Worker。<button class="link" @click="emit('hosts')">查看主机</button></template
            >
            <template v-else-if="directories.length"
              >没有匹配的目录。<button class="link" @click="reset">清除筛选</button></template
            >
            <template v-else-if="archivedDirs">没有已归档目录。</template>
            <template v-else-if="!admin">暂无可用目录，请联系管理员检查主机。</template>
            <template v-else>请先添加已有项目目录，并绑定同一主机上的 Agent。</template>
          </div>
        </div>
        <button class="archive-filter" @click="archivedDirs = !archivedDirs">
          <Archive :size="15" />{{ archivedDirs ? '查看活动目录' : '已归档目录' }}
        </button>
      </aside>
      <aside v-if="visible('sessions')" class="side conversations" aria-label="会话">
        <div class="side-title">
          <h2>会话</h2>
          <button
            class="link push"
            :disabled="!selected || !!selected.reason || selected.archived"
            @click="begin()"
          >
            <Plus :size="15" />新建会话
          </button>
          <button class="icon-action" v-if="mobile" aria-label="关闭会话" @click="drawer = ''">
            <X :size="17" />
          </button>
        </div>
        <div class="desk-search">
          <Search :size="15" /><input type="search" maxlength="200" placeholder="搜索会话" v-model="query" />
        </div>
        <div class="side-list">
          <article v-for="c in visibleSessions" :key="c.id" :class="{ chosen: p.chatId === c.id }">
            <button class="session-open" :data-session-id="c.id" @click="openChat(c)">
              <b>{{ c.title }}</b>
              <small>{{ c.agent_name }}{{ legacy ? ' · 旧记录' : '' }}</small>
              <small
                ><span
                  :class="{ positive: active(c.state), negative: uncertain(c.state) || retryable(c.state) }"
                  >{{ label(c.state, data.states) }}</span
                >
                <template v-if="c.updated_at"> · {{ when(c.updated_at).slice(0, -3) }}</template></small
              >
            </button>
          </article>
          <p v-if="listError" class="side-info negative">{{ listError }}</p>
          <p v-if="!visibleSessions.length && !listError" class="side-info">
            {{
              !selected
                ? '请从左侧选择匹配的工作目录。'
                : selected.reason ||
                  (query
                    ? '没有匹配的会话。'
                    : legacy
                      ? '暂无旧记录。'
                      : reading
                        ? '正在读取原生会话…'
                        : '此目录还没有原生会话。')
            }}
          </p>
        </div>
        <div class="row paging" v-if="offset || more">
          <button :disabled="!offset" @click="paginate(-1)" aria-label="上一页">
            <ChevronLeft :size="16" /></button
          >第 {{ offset / limit + 1 }} 页<button :disabled="!more" aria-label="下一页" @click="paginate(1)">
            <ChevronRight :size="16" />
          </button>
        </div>
        <button class="archive-filter" @click="legacy = !legacy">
          <Archive :size="15" />{{ legacy ? '返回原生会话' : '旧版记录（只读）' }}
        </button>
      </aside>
      <Conversation
        v-if="p.chatId && (typeof p.chatId === 'number' || nativeTarget)"
        :key="p.chatId"
        ref="chatPanel"
        :id="p.chatId"
        :target="nativeTarget"
        :listed-running="listedRunning"
        :thread-created="threadCreated"
        @sent="refreshIndexes"
        :data="data"
        :view="chatViews"
        :permit="currentPermit"
        @refresh-permits="loadPermits"
        :filtered="outOfScope"
        @changed="changed"
        @new="begin"
        @open="emit('open', $event)"
        @reset="reveal"
      />
      <section v-else class="start-chat" aria-label="对话">
        <img :src="logo" width="46" alt="" />
        <h2>{{ selected ? name(selected) : '项目工作台' }}</h2>
        <template v-if="selected">
          <p>{{ findHost(selected.host_id) }} · {{ selected.path }}</p>
          <p v-if="selected.reason">{{ selected.reason }}</p>
          <button v-if="!selected.reason && !selected.archived" class="btn primary" @click="begin()">
            <Plus :size="16" />新会话
          </button>
          <button class="link" @click="startRsi"><Workflow :size="16" />启动独立 RSI</button>
        </template>
        <template v-else-if="!worker">
          <p>项目会话需要支持目录访问的 Worker。外部 API 和 SSH 仅支持纯文本。</p>
          <button class="btn primary" @click="emit('hosts')">查看主机</button>
        </template>
        <template v-else-if="!directories.length && !loading && !archivedDirs">
          <p>
            {{
              admin
                ? '手动添加远程主机上已有的项目目录，为它绑定一个或多个 Agent。'
                : '暂无可用的项目目录，请联系管理员检查主机。'
            }}
          </p>
          <button v-if="admin" class="btn primary" @click="directoryEditor?.show(host || undefined)">
            <FolderPlus :size="16" />添加工作目录
          </button>
        </template>
        <template v-else>
          <p>选择工作目录和 Agent，然后打开会话或开始新的对话。</p>
          <button class="btn" @click="visible('dirs') ? reset() : toggle('dirs')">
            {{ visible('dirs') ? '清除筛选' : '选择工作目录' }}
          </button>
        </template>
      </section>
    </div>
    <DirectoryEditor v-if="admin" ref="directoryEditor" :data="data" @saved="saved" />
    <NewTask ref="editor" :data="data" @created="emit('open', $event)" />
    <dialog ref="modal">
      <form v-if="newDir" @submit.prevent="create" class="pad">
        <div class="row">
          <h2>新建会话</h2>
          <button type="button" class="push" aria-label="关闭" @click="modal?.close()">
            <X :size="16" />
          </button>
        </div>
        <p>{{ findHost(newDir.host_id) }} · {{ newDir.path }}</p>
        <label
          >会话 Agent<AppSelect
            v-model="targetAgent"
            required
            label="会话 Agent"
            :options="
              newDir.agent_ids.map((a) => ({
                value: a,
                label: findAgent(a) + (installed(a) ? '' : '（不可用）'),
                disabled: !installed(a),
              }))
            "
        /></label>
        <p v-if="!targetAgent || !installed(targetAgent)" class="negative">
          请检查主机连接、Worker 版本和已安装的 Agent。
        </p>
        <p>首条消息发出后，Agent 在主机上保存会话。拥有此目录和 Agent 权限的用户可查看并续聊。</p>
        <p v-if="modalError" class="error">{{ modalError }}</p>
        <button class="btn primary" :disabled="busy || !targetAgent || !installed(targetAgent)">
          创建会话
        </button>
      </form>
    </dialog>
  </div>
</template>
