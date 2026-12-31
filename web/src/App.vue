<script setup lang="ts">
import DateField from './ui/DateField.vue'
import AppSelect from './ui/AppSelect.vue'
import { defineAsyncComponent, reactive, ref, onMounted, onUnmounted, watch } from 'vue'
import {
  Server,
  LayoutDashboard,
  PanelsTopLeft,
  Settings,
  Layers,
  Plus,
  ChevronRight,
} from 'lucide-vue-next'
import logo from './logo.svg'
import { account, request } from './account'
import Users from './Users.vue'
import Profile from './Profile.vue'
import Resources from './Resources.vue'
import Workbench from './Workbench.vue'
import NewTask from './NewTask.vue'
import OverviewPanel from './OverviewPanel.vue'
import { when, strategies, type Overview } from './platform'
import type { Chat, Directory, View } from './chat/types'
const Studio = defineAsyncComponent(() => import('./chat/Studio.vue'))
const tabs = [
  { page: 0, title: '总览', icon: LayoutDashboard },
  { page: 6, title: '工作台', icon: PanelsTopLeft },
  { page: 1, title: '主机', icon: Server },
  { page: 3, title: '任务中心', icon: Layers },
  { page: 4, title: '设置', icon: Settings },
]
const initial = /^#sessions(?:\/(\d+\.\d+\.(?:[a-f0-9-]{36}|new(?:-[a-f0-9-]{36})?)))?$/.exec(location.hash)
const initialTask = /^#tasks\/([a-f0-9]{32})$/.exec(location.hash)?.[1] || ''
const route = initial?.[1] || ''
const chatId = ref(route)
const directoryId = ref(Number(route.split('.')[0]))
const views = reactive(new Map<string, View>())
const lastChats = new Map<number, Chat['id']>()
if (directoryId.value) lastChats.set(directoryId.value, chatId.value)
const page = ref(initial ? 6 : initialTask ? 3 : 0),
  data = ref<Overview>(),
  error = ref(''),
  note = ref(''),
  online = ref(false),
  busy = ref(false),
  editor = ref<InstanceType<typeof NewTask>>()
const id = ref(initialTask),
  signal = ref(0)
const items = ref<
  {
    id: string
    title: string
    reason: string
    mode: string
    created_at: string
    status: string
    state: string
    host_id: number
    agent_id: number
    requested_host_id?: number
    requested_agent_id?: number
    actual_host_id?: number
    actual_agent_id?: number
  }[]
>([])
const filters = ref({ kind: '', state: '', q: '', host: '', agent: '', since: '', until: '', order: 'desc' })
const offset = ref(0),
  more = ref(false)
const space = ref({ project: '', name: '' })
const prefs = ref({ strategy: 'load' })
const hostTarget = ref<number>()
const permitTarget = ref<string>()
const overviewFailed = ref(false)
function enterHost(key?: number) {
  go(1)
  hostTarget.value = key
}
function enterSession(session?: string, directory?: number, requestId?: string) {
  if (session && directory) selectChat(session, directory)
  go(6)
  permitTarget.value = requestId
}
let stream: EventSource | undefined,
  poll: number,
  debounce: number,
  update: number,
  ticket = 0,
  seq = 0
function target(host?: number, agent?: number) {
  return [
    host && (data.value?.hosts.find((h) => h.id === host)?.config.name || '主机 #' + host),
    agent && (data.value?.agents.find((a) => a.id === agent)?.config.name || 'Agent #' + agent),
  ]
    .filter(Boolean)
    .join(' · ')
}
function paginate(delta: number) {
  offset.value += delta
  list()
}
async function list() {
  const n = ++ticket
  const query = new URLSearchParams({ offset: String(offset.value) })
  const { kind, ...fields } = filters.value
  if (kind) query.set('mode', kind)
  for (const [key, v] of Object.entries(fields))
    if (v) query.set(key, ['since', 'until'].includes(key) ? new Date(v).toISOString() : v)
  try {
    const result = await request('/tasks?' + query)
    if (n === ticket) {
      if (!result.tasks.length && offset.value > 0) {
        offset.value = 0
        return void list()
      }
      items.value = result.tasks
      more.value = result.more
    }
  } catch (e) {
    error.value = (e as Error).message
  }
}
function forgetDirectories(ids: number[]) {
  const removed = new Set(ids)
  for (const id of removed) lastChats.delete(id)
  for (const key of views.keys()) if (removed.has(Number(key.split('.')[0]))) views.delete(key)
  if (removed.has(directoryId.value)) selectChat('', 0)
  try {
    const key = 'lumine.studio.' + account.value?.uid + '.directoryOrder'
    const order: number[] = JSON.parse(localStorage.getItem(key) || '[]')
    localStorage.setItem(key, JSON.stringify(order.filter((id) => !removed.has(id))))
  } catch {}
}
function previousChat(d: Directory, agent?: number | '') {
  const id = lastChats.get(d.id)
  if (!id) return ''
  const agentId = Number(id.split('.')[1])
  if (d.reason || !d.agent_ids.includes(agentId) || (agent && agentId !== agent)) return ''
  return id
}
function selectChat(session: string, directory = directoryId.value) {
  permitTarget.value = undefined
  if (directory && session) lastChats.set(directory, session)
  chatId.value = session
  directoryId.value = directory
  if (page.value === 6) history.replaceState(null, '', '#sessions' + (session ? '/' + session : ''))
}
// A new thread can finish after the workbench unmounts. Keep its draft and
// pending recovery items with the native ID without changing another selection.
function threadCreated(chat: Chat, thread: string) {
  const view = views.get(chat.id)
  if (!view) return
  const id = chat.directory_id + '.' + chat.agent_id + '.' + thread
  views.set(id, view)
  views.delete(chat.id)
  if (lastChats.get(chat.directory_id) === chat.id) lastChats.set(chat.directory_id, id)
  if (chatId.value === chat.id) selectChat(id, chat.directory_id)
}
function enterDirectory(d: Directory) {
  selectChat(previousChat(d), d.id)
  go(6)
}
function go(n: number) {
  if ((page.value === 6 && n !== 6) || id.value) history.replaceState(null, '', location.pathname + location.search)
  hostTarget.value = undefined
  permitTarget.value = undefined
  page.value = n
  id.value = ''
  note.value = error.value = ''
  if (n === 6) selectChat(chatId.value)
  if (n === 3) list()
  if (n === 4 && data.value) prefs.value = { ...data.value.settings }
  window.scrollTo(0, 0)
}
function created(key: string, message?: string) {
  open(key)
  note.value = message || ''
}
function open(key: string) {
  go(3)
  id.value = key
  history.replaceState(null, '', '#tasks/' + key)
}
function filter(key: number, agent: boolean, state: string) {
  filters.value = {
    kind: '',
    state,
    q: '',
    host: agent ? '' : String(key),
    agent: agent ? String(key) : '',
    since: '',
    until: '',
    order: 'desc',
  }
  offset.value = 0
  go(3)
}
let cursor: number | undefined
function connect() {
  if (!account.value || !data.value) return
  cursor ??= data.value.events[0]?.id ?? 0
  stream = new EventSource('/api/stream?uid=' + account.value.uid + '&after=' + cursor)
  const current = stream
  stream.onopen = () => {
    if (current !== stream) return
    online.value = true
    refresh()
    signal.value++
  }
  stream.onerror = () => {
    if (current !== stream) return
    online.value = false
    if (stream?.readyState === EventSource.CLOSED) {
      stream.close()
      stream = undefined
      window.setTimeout(() => {
        if (!stream && navigator.onLine && account.value) refresh()
      }, 2000)
      return
    }
    refresh()
  }
  stream.onmessage = (e) => {
    if (current !== stream) return
    cursor = Number(e.lastEventId)
    const entry = JSON.parse(e.data)
    if (!update)
      update = window.setTimeout(() => {
        update = 0
        refresh()
      }, 350)
    if (id.value === entry.task_id && !debounce)
      debounce = window.setTimeout(() => {
        debounce = 0
        signal.value++
      }, 450)
  }
}
async function refresh() {
  const current = ++seq
  try {
    const result: Overview = await request('/overview')
    if (current !== seq) return
    overviewFailed.value = false
    data.value = result
    const f = filters.value
    if (f.host && !result.hosts.some((h) => String(h.id) === f.host)) f.host = ''
    if (f.agent && !result.agents.some((a) => String(a.id) === f.agent)) f.agent = ''
    error.value = ''
    if (!stream) connect()
    else online.value = stream.readyState === EventSource.OPEN
    if (page.value === 3 && !id.value) list()
  } catch (e) {
    if (current !== seq) return
    overviewFailed.value = true
    error.value = (e as Error).message
    online.value = false
  }
}
async function save(project = false) {
  busy.value = true
  try {
    if (project) {
      await request('/workspaces', space.value)
      space.value = { project: '', name: '' }
    } else await request('/settings', prefs.value)
    await refresh()
    note.value = project ? '已保存工作空间' : '已更新调度设置'
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    busy.value = false
  }
}
watch(
  filters,
  () => {
    offset.value = 0
    list()
  },
  { deep: true },
)
function disconnected() {
  ++seq
  overviewFailed.value = true
  stream?.close()
  stream = undefined
  online.value = false
}
onMounted(() => {
  window.addEventListener('offline', disconnected)
  window.addEventListener('online', refresh)
  if (page.value !== 0) refresh()
  poll = window.setInterval(refresh, 15000)
})
onUnmounted(() => {
  window.removeEventListener('offline', disconnected)
  window.removeEventListener('online', refresh)
  stream?.close()
  clearInterval(poll)
  clearTimeout(debounce)
  clearTimeout(update)
})
</script>
<template>
  <header>
    <div class="wrap bar">
      <button class="brand" @click="go(0)"><img :src="logo" alt="" />Lumine</button>
      <nav>
        <button
          v-for="{ icon, title, page: i } in tabs"
          :key="i"
          :class="{ active: page === i }"
          @click="go(i)"
        >
          <component :is="icon" :size="16" />{{ title }}
        </button>
      </nav>
      <div class="status push"><i :class="{ online }" />{{ online ? '实时在线' : '连接中' }}</div>
      <button class="btn new" :disabled="!data" @click="editor?.show()"><Plus :size="16" />新建任务</button
      ><Profile v-if="account" :user="account" />
    </div>
  </header>
  <main class="wrap" :class="{ studio: page === 6 }">
    <div class="error" v-if="error">{{ error }}<button @click="refresh">重试</button></div>
    <p class="notice panel" v-if="data && !online">实时连接中断，正在重新连接…</p>
    <p class="notice panel" v-if="note">{{ note }}</p>
    <OverviewPanel
      v-if="page === 0"
      :data="data"
      :failed="overviewFailed"
      :views="views"
      @refresh="refresh"
      @workbench="enterSession"
      @hosts="enterHost"
    />
    <template v-if="data">
      <NewTask :data="data" ref="editor" @created="created" />
      <Studio
        v-if="page === 6"
        :data="data"
        :chat-id="chatId"
        :permit-target="permitTarget"
        :directory-id="directoryId"
        :previous-chat="previousChat"
        :views="views"
        :thread-created="threadCreated"
        @select="selectChat"
        @removed="forgetDirectories"
        @open="open"
        @hosts="go(1)"
      />
      <Resources
        @directory="enterDirectory"
        @removed="forgetDirectories"
        v-else-if="page === 1"
        :key="page"
        :target="hostTarget"
        :data="data"
        @refresh="refresh"
        @open="open"
        @filter="filter"
      />
      <template v-else-if="page === 3">
        <Workbench
          v-if="id"
          :key="id"
          :data="data"
          :signal="signal"
          :id="id"
          @back="go(3)"
          @refresh="refresh"
        />
        <template v-else>
          <div class="row section">
            <h1>任务中心</h1>
            <span class="muted">我的任务</span>
          </div>
          <div class="row filters">
            <input placeholder="搜索任务名称" v-model="filters.q" />
            <AppSelect
              v-model="filters.kind"
              label="任务类型"
              :options="[
                { value: '', label: '全部类型' },
                { value: 'direct', label: '直接执行' },
                { value: 'rsi', label: 'RSI 探索' },
              ]"
            />
            <AppSelect
              v-model="filters.state"
              label="任务状态"
              :options="[
                { value: '', label: '全部状态' },
                ...Object.entries(data.states).map(([value, label]) => ({ value, label })),
              ]"
            />
            <AppSelect
              v-model="filters.host"
              label="主机筛选"
              :options="[
                { value: '', label: '全部主机' },
                ...data.hosts.map((h) => ({ value: String(h.id), label: h.config.name })),
              ]"
            />
            <AppSelect
              v-model="filters.agent"
              label="Agent 筛选"
              :options="[
                { value: '', label: '全部 Agent' },
                ...data.agents.map((a) => ({
                  value: String(a.id),
                  label: a.config.name + ' · ' + data?.hosts.find((h) => h.id === a.host_id)?.config.name,
                })),
              ]"
            />
            <div class="date-range">
              <DateField label="开始日期" placeholder="开始日期" v-model="filters.since" />
              <span>至</span>
              <DateField label="截止日期（不含）" placeholder="截止日期" v-model="filters.until" />
            </div>
            <AppSelect
              v-model="filters.order"
              label="排序"
              :options="[
                { value: 'desc', label: '最新创建' },
                { value: 'asc', label: '最早创建' },
              ]"
            />
          </div>
          <section class="panel records">
            <button v-for="t in items" class="task-list" @click="open(t.id)">
              <span
                class="badge"
                :class="{
                  ok: t.state === 'completed',
                  warn: ['failed', 'timeout', 'waiting'].includes(t.state),
                }"
                >{{ t.status }}</span
              >
              <span class="task-title"
                ><strong>{{ t.title }}</strong
                ><small>{{ t.reason }}</small></span
              >
              <span>{{ t.mode === 'direct' ? '直接执行' : 'RSI 探索' }}</span>
              <span>
                <small v-if="t.requested_host_id || t.requested_agent_id"
                  >指定 {{ target(t.requested_host_id, t.requested_agent_id) }}</small
                >
                <small v-if="t.actual_host_id || t.actual_agent_id"
                  >已分配 {{ target(t.actual_host_id, t.actual_agent_id) }}</small
                >
                <small v-else>尚未分配</small></span
              >
              <small>{{ when(t.created_at) }}</small
              ><ChevronRight :size="16" />
            </button>
            <p v-if="!items.length" class="empty">暂无匹配的任务</p>
          </section>
          <div v-if="more || offset" class="row foot">
            <button class="btn" :disabled="!offset" @click="paginate(-30)">上一页</button>第
            {{ offset / 30 + 1 }} 页<button class="btn" :disabled="!more" @click="paginate(+30)">
              下一页
            </button>
          </div>
        </template>
      </template>
      <Users
        v-else-if="page === 5 && account?.role === 'admin'"
        :data="data"
        @back="go(4)"
        @refresh="refresh"
      />
      <template v-else-if="page === 4">
        <h1 class="section">系统设置</h1>
        <div class="columns">
          <div>
            <form v-if="account?.role === 'admin'" class="panel pad" @submit.prevent="save()">
              <h2>调度参数</h2>
              <label
                >默认执行策略<AppSelect
                  v-model="prefs.strategy"
                  label="默认执行策略"
                  :options="Object.entries(strategies).map(([value, label]) => ({ value, label }))"
              /></label>
              <p><button type="button" class="link" @click="go(5)">用户与权限</button></p>
              <button class="btn primary" :disabled="busy">保存调度设置</button>
              <p class="row">
                <button type="button" class="link" @click="go(1)">主机与执行器</button>
              </p>
            </form>
            <article class="panel pad alerts" v-if="data.logs.length">
              <h2>管理操作</h2>
              <div class="event" v-for="l in data.logs.slice(0, 8)">
                <small>{{ when(l.at) }}</small> {{ l.action }} {{ l.target ? '#' + l.target : '' }}
              </div>
            </article>
          </div>
          <form class="panel pad" @submit.prevent="save(true)">
            <h2>项目与工作空间</h2>
            <p>文本任务保留项目归属与主机偏好。每次执行使用独立临时目录，不共享文件。</p>
            <label>项目<input required maxlength="80" v-model.trim="space.project" /></label
            ><label>工作空间<input required maxlength="80" v-model.trim="space.name" /></label>
            <p><button class="btn primary" :disabled="busy">添加工作空间</button></p>
            <p v-for="s in data.spaces">{{ s.project }} / {{ s.name }}</p>
          </form>
        </div>
      </template>
    </template>
    <p v-else-if="page !== 0 && !error" class="empty">正在加载控制台…</p>
  </main>
</template>
