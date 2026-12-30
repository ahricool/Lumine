<script setup lang="ts">
import ConfirmDialog from '../ui/ConfirmDialog.vue'
import AppSelect from '../ui/AppSelect.vue'
import { computed, nextTick, onMounted, onUnmounted, ref, shallowRef, watch } from 'vue'
import {
  Archive,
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
import { filterPermits, pendingView, callLabel, active, clientId, label, uncertain, retryable, type Chat, type Directory, type View } from './types'
import { subscribe, type NativeIndex } from './nativeSync'
import { useDirectoryDrag } from './useDirectoryDrag'
import './studio.css'

const p = defineProps<{
  data: Overview
  directoryId: number
  chatId: string
  permitTarget?: string
  previousChat: (directory: Directory, agent: number | '') => Chat['id']
  views: Map<string, View>
  threadCreated: (chat: Chat, thread: string) => void
}>()
const emit = defineEmits<{
  select: [session: string, directory: number]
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
const sessions = shallowRef<Chat[]>([])
const directoryQuery = ref(''),
  query = ref(''),
  archivedDirs = ref(false)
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
// Show a submitted first turn until the native index takes over.
const visibleSessions = computed(() => {
  const d = selected.value
  const starting: Chat[] = []
  const pendingThreads = new Set<string>()
  if (d && !d.reason && !d.archived) {
    for (const [key, view] of p.views) {
      const [dir, id, suffix] = key.split('.')
      if (Number(dir) !== d.id || !suffix.startsWith('new') || !d.agent_ids.includes(Number(id))) continue
      if (agent.value && Number(id) !== agent.value) continue
      if (!view.pending || view.pending.command) continue
      if (view.pending.nativeId) pendingThreads.add(dir + '.' + id + '.' + view.pending.nativeId)
      const title = view.pending.questions[0].content.slice(0, 80)
      const chat = nativeChat(d, Number(id), { title })
      if (!chat.title.toLowerCase().includes(query.value.trim().toLowerCase())) continue
      starting.push({ ...chat, id: key, state: 'running' })
    }
  }
  const existing = sessions.value.slice(0, shown.value).filter((chat) => !pendingThreads.has(chat.id))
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
    !chat.title.toLowerCase().includes(query.value.trim().toLowerCase())
  )
})
const worker = computed(() => hosts.value.some((h) => h.config.transport === 'worker'))
const chatViews = computed(() => {
  if (!p.views.has(p.chatId)) p.views.set(p.chatId, { draft: '' })
  return p.views.get(p.chatId)!
})
// The subscriptions already supply a complete index. Grow the rendered prefix
// locally and leave the user's scroll position alone on background updates.
const batch = 30
const reading = ref(false)
const shown = ref(batch)
const sessionList = ref<HTMLElement>()
function extendFeed() {
  const list = sessionList.value
  if (!list || shown.value >= sessions.value.length) return
  if (list.scrollHeight - list.scrollTop - list.clientHeight <= 240) shown.value += batch
}
watch(sessionList, (list, _, cleanup) => {
  if (!list) return
  const observer = new ResizeObserver(extendFeed)
  observer.observe(list)
  cleanup(() => observer.disconnect())
})
// A tall drawer or a short first index may not have a scrollbar yet.
watch([shown, () => sessions.value.length], extendFeed, { flush: 'post' })

function resetFeed() {
  shown.value = batch
  if (sessionList.value) sessionList.value.scrollTop = 0
}
const selectedIndex = computed(() => sessions.value.findIndex((chat) => chat.id === p.chatId))
watch([selectedIndex, shown], ([index]) => {
  if (index >= shown.value) shown.value = index + 1
})
watch([sessionList, () => p.chatId, () => selectedIndex.value >= 0, () => reading.value], ([list]) => {
  list?.querySelector('.chosen')?.scrollIntoView({ block: 'nearest' })
}, { flush: 'post' })
const error = ref(''),
  busy = ref(false),
  loading = ref(true)
let dirsTicket = 0,
  poll: number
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
    }
  } catch (e) {
    if (n === dirsTicket) error.value = (e as Error).message
  } finally {
    if (n === dirsTicket) loading.value = false
  }
}
const permits = ref<Permit[]>([])
const visiblePermits = computed(() => {
  // Ordinary background calls belong in the overview. A selected conversation
  // already renders its own prompt and controls inside the dialogue.
  const rows = filterPermits(p.views, permits.value).filter((call) => {
    if (call.review) return true
    if (!call.prompt && call.id !== p.permitTarget) return false
    return !call.own || call.id !== currentPermit.value?.id || (!nativeTarget.value && !loading.value)
  })
  return p.permitTarget ? rows.sort((a, b) => Number(b.id === p.permitTarget) - Number(a.id === p.permitTarget)) : rows
})
let permitsTicket = 0
let loadingPermits = false
async function loadPermits() {
  loadingPermits = true
  const ticket = ++permitsTicket
  // A different tab can answer a prompt. Only retire the token that was
  // already visible when this poll started, never a newer stream prompt.
  const prompts = new Map(permits.value.map((call) => [call.id, call.prompt?.token]))
  const rows: Permit[] | undefined = await request('/native/permits').catch(() => undefined)
  if (ticket !== permitsTicket) return
  loadingPermits = false
  if (!rows) return
  const now = performance.now()
  for (const row of rows) {
    if (row.elapsed_ms !== undefined) row.startedAt = now - row.elapsed_ms
  }
  permits.value = filterPermits(p.views, rows)
  for (const view of p.views.values()) {
    view.completedCalls?.clear()
    const pending = view.pending
    if (pending?.prompt && prompts.get(pending.client_id) === pending.prompt.token) {
      const active = rows.find((row) => row.id === pending.client_id)
      if (active?.own && !active.review) pending.prompt = active.prompt
    }
  }
}
// A newly created thread may not have its native ID yet. Never borrow a
// concurrent turn's clock just because it uses the same directory and CLI.
const currentPermit = computed(() => {
  const pending = p.views.get(p.chatId)?.pending
  return filterPermits(p.views, permits.value).find((call) =>
    !call.review && (pending
      ? call.id === pending.client_id
      : call.thread && p.chatId === [call.directory_id, call.agent_id, call.thread].join('.')),
  )
})
// Publish the real thread URL as soon as the CLI assigns it, even on
// the first turn. Reloads never have to guess among parallel new calls.
watch(() => p.views.get(p.chatId)?.pending?.nativeId, (thread, previous) => {
  if (!thread) {
    if (previous && p.chatId.split('.')[2]?.startsWith('new')) {
      history.replaceState(null, '', '#sessions/' + p.chatId)
    }
    return
  }
  const [dir, id, suffix] = p.chatId.split('.')
  if (suffix.startsWith('new')) history.replaceState(null, '', '#sessions/' + [dir, id, thread].join('.'))
  loadPermits()
}, { immediate: true })
function openPermit(call: Permit) {
  const local = pendingView(p.views, call)
  const id = local?.[0] ?? [call.directory_id, call.agent_id, call.thread].join('.')
  emit('select', id, call.directory_id)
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
    thread: row?.thread,
  }
}
const nativeTarget = computed(() => {
  if (!p.chatId || !directory.value) return
  const [, id, thread] = p.chatId.split('.')
  if (thread.startsWith('new')) return { ...nativeChat(directory.value, Number(id)), id: p.chatId }
  return nativeChat(directory.value, Number(id), { thread })
})
// A failed first turn without a native ID has no history row. Keep an explicit
// way back to its own view without copying any text into the new composer.
const unfinished = computed(() => {
  const target = nativeTarget.value
  if (!target || target.thread || target.reason || !directory.value?.agent_ids.includes(target.agent_id)) return []
  const prefix = target.directory_id + '.' + target.agent_id + '.new'
  const requests: { id: string; request: string }[] = []
  for (const [id, view] of p.views) {
    if (!id.startsWith(prefix) || !view.submittedId || view.pending) continue
    if (view.recovery?.length || view.draft) requests.push({ id, request: view.submittedId })
  }
  return requests
})
const indexes = new Map<string, NativeIndex>()
const subscriptions = new Map<number, ReturnType<typeof subscribe>>()
const issues = new Map<number, string>()

function presentNative() {
  const d = selected.value
  if (!d || d.reason || d.archived) {
    listError.value = ''
    reading.value = false
    sessions.value = []
    return
  }
  const ids = d.agent_ids.filter((id) => !agent.value || agent.value === id)
  const search = query.value.trim().toLowerCase()
  listError.value = ids.map((id) => issues.get(id)).filter(Boolean).join(' · ')
  reading.value = ids.some((id) => !indexes.has(d.id + '.' + id) && !issues.has(id))
  sessions.value = ids
    .flatMap((id) =>
      (indexes.get(d.id + '.' + id)?.sessions || [])
        .filter((row) => row.title.toLowerCase().includes(search))
        .map((row) => nativeChat(d, id, row)),
    )
    .sort((a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at))
}

function closeIndexes() {
  for (const sub of subscriptions.values()) sub.close()
  subscriptions.clear()
  issues.clear()
}

function watchDirectory() {
  closeIndexes()
  resetFeed()
  const d = selected.value
  presentNative()
  if (!d || d.reason || d.archived) return
  for (const id of d.agent_ids) {
    const key = d.id + '.' + id
    const sub = subscribe<NativeIndex>(
      { directory_id: d.id, agent_id: id },
      (page) => {
        issues.delete(id)
        indexes.set(key, page)
        presentNative()
      },
      (error) => {
        indexes.delete(key)
        issues.set(id, findAgent(id) + ' · ' + error)
        presentNative()
      },
      indexes.get(key)?.version,
    )
    subscriptions.set(id, sub)
  }
}

function refreshIndexes() {
  for (const sub of subscriptions.values()) sub.refresh()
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
    () => selected.value?.archived],
  watchDirectory,
)
watch([agent, query], () => {
  resetFeed()
  presentNative()
})
function reveal() {
  reset()
  archivedDirs.value = currentChat.value?.reason === '目录已归档'
}
function reset() {
  host.value = agent.value = ''
  directoryQuery.value = query.value = ''
  archivedDirs.value = false
}
function choose(d: Directory) {
  if (p.directoryId !== d.id || !p.chatId) {
    emit('select', p.previousChat(d, agent.value), d.id)
    query.value = ''
  }
  if (mobile.value) drawer.value = ''
  else if (collapsed.value.sessions) toggle('sessions')
}
function openChat(chat: Chat) {
  emit('select', chat.id, chat.directory_id)
  drawer.value = ''
  error.value = ''
}
let lastActivity = ''
function changed(chat: Chat) {
  if (chat.id !== p.chatId) return
  currentChat.value = chat
  const activity = [chat.id, chat.updated_at, chat.state].join('/')
  if (activity !== lastActivity) {
    lastActivity = activity
    loadDirs()
  }
}
async function work(fn: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    await fn()
  } catch (e) {
    error.value = (e as Error).message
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
const agentOptions = computed(() => (directory.value?.agent_ids ?? []).map((id) => {
  const disabled = !installed(id)
  return { value: id, label: findAgent(id) + (disabled ? '（不可用）' : ''), disabled }
}))
function defaultAgent(d: Directory, preferred?: number | '') {
  if (preferred && d.agent_ids.includes(preferred) && installed(preferred)) return preferred
  return d.agent_ids.find(installed) ?? d.agent_ids[0]
}
function compose(d: Directory, id: number) {
  const chat = nativeChat(d, id)
  // Reuse the idle composer even if an earlier first turn still owns .new.
  // Never reuse a running request or one with its own submitted input.
  for (const [key, view] of p.views) {
    if (key.startsWith(chat.id) && !view.pending && !view.submittedId) {
      openChat({ ...chat, id: key })
      return
    }
  }
  if (p.views.has(chat.id)) chat.id += '-' + clientId()
  openChat(chat)
}
// Also covers opening the directory from Hosts before its index has arrived.
watch([directory, () => p.chatId], ([d, id]) => {
  if (!id && d && !d.archived && !d.reason && d.agent_ids.length) {
    compose(d, defaultAgent(d, agent.value))
  }
})
function begin(current?: Chat) {
  const d = current ? directory.value : selected.value
  if (!d || d.archived || d.reason || !d.agent_ids.length) return
  const id = defaultAgent(d, current?.agent_id || agent.value)
  // A fresh composer restores only unsent text, not earlier command output.
  for (const [key, view] of p.views) {
    const [dir, , suffix] = key.split('.')
    if (Number(dir) === d.id && suffix.startsWith('new') && !view.submittedId && !view.pending) {
      view.results = undefined
      view.selection = undefined
      view.issue = ''
    }
  }
  query.value = ''
  resetFeed()
  host.value = agent.value = ''
  directoryQuery.value = ''
  compose(d, id)
}
async function switchAgent(id: number) {
  const d = directory.value
  if (!d || !d.agent_ids.includes(id) || !installed(id) || nativeTarget.value?.thread || chatViews.value.pending) return
  if (agent.value && id !== agent.value) agent.value = ''
  compose(d, id)
  // Switching the keyed conversation replaces the focused radio.
  await nextTick()
  chatPanel.value?.focusAgent()
}
function resumePermits() {
  if (!document.hidden) loadPermits()
}
onMounted(() => {
  document.addEventListener('visibilitychange', resumePermits)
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
  document.removeEventListener('visibilitychange', resumePermits)
  ++permitsTicket
  clearInterval(poll)
  closeIndexes()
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
    <div v-for="call in visiblePermits" :key="call.id" class="permit"
      :class="{ error: call.review, targeted: call.id === permitTarget }">
      <span class="permit-label">
        {{ findAgent(call.agent_id) }} ·
        {{ directories.find((d) => d.id === call.directory_id)?.path || '目录 #' + call.directory_id }} ·
        <button v-if="call.thread && call.own && !call.review" class="link"
          @click="openPermit(call)"
        >{{ callLabel(call) }}</button>
        <span v-else>{{ callLabel(call) }}</span> ·
        {{ call.review ? '上次调用结果待核对' : call.prompt ? '待答复' : call.stopping ? '正在停止' : '执行中' }}
      </span>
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
            :disabled="!selected || !!selected.reason || selected.archived || !selected.agent_ids.length"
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
        <div class="side-list" ref="sessionList" @scroll.passive="extendFeed">
          <article v-for="c in visibleSessions" :key="c.id" :class="{ chosen: p.chatId === c.id }">
            <button class="session-open" :data-session-id="c.id" @click="openChat(c)">
              <b>{{ c.title }}</b>
              <small>{{ c.agent_name }}</small>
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
                    : reading
                      ? '正在读取原生会话…'
                      : '此目录还没有原生会话。')
            }}
          </p>
        </div>
      </aside>
      <Conversation
        v-if="nativeTarget"
        :key="p.chatId"
        ref="chatPanel"
        :target="nativeTarget"
        :agent-options="agentOptions"
        @agent="switchAgent"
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
        @reset="reveal"
      >
        <template #unfinished>
          <div v-for="item in unfinished" :key="item.id">
            <button class="link" @click="emit('select', item.id, nativeTarget.directory_id)">
              查看未完成的请求 {{ item.request.slice(-8) }}
            </button>
          </div>
        </template>
      </Conversation>
      <section v-else class="start-chat" aria-label="对话">
        <p v-if="selected">{{ selected.reason || '没有可用的 Agent，请联系管理员绑定。' }}</p>
        <template v-else>
          <img :src="logo" width="46" alt="" />
          <h2>项目工作台</h2>
          <template v-if="!worker">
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
        </template>
      </section>
    </div>
    <DirectoryEditor v-if="admin" ref="directoryEditor" :data="data" @saved="saved" />
    <NewTask ref="editor" :data="data" @created="emit('open', $event)" />
  </div>
</template>
