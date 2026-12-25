<script setup lang="ts">
import DateField from './ui/DateField.vue'
import AppSelect from './ui/AppSelect.vue'
import { computed, defineAsyncComponent, provide, reactive, ref, onMounted, onUnmounted, watch } from 'vue'
import {
  Bot,
  Server,
  LayoutDashboard,
  PanelsTopLeft,
  Settings,
  Layers,
  Plus,
  Play,
  Clock,
  CheckCircle2,
  AlertTriangle,
  Hand,
  Activity,
  RefreshCw,
  ChevronRight,
} from 'lucide-vue-next'
import logo from './logo.svg'
import { account, request } from './account'
import Users from './Users.vue'
import Profile from './Profile.vue'
import Resources from './Resources.vue'
import Workbench from './Workbench.vue'
import NewTask from './NewTask.vue'
import { fmt, kind, when, strategies, type Overview } from './platform'
import type { Chat, Directory, View } from './chat/types'
import { transcriptKey } from './chat/nativeSync'
const Studio = defineAsyncComponent(() => import('./chat/Studio.vue'))
const tabs = [
  { page: 0, title: '总览', icon: LayoutDashboard },
  { page: 6, title: '工作台', icon: PanelsTopLeft },
  { page: 1, title: '主机', icon: Server },
  { page: 3, title: '任务中心', icon: Layers },
  { page: 4, title: '设置', icon: Settings },
]
const initial = /^#sessions(?:\/(\d+|\d+\.\d+\.(?:[a-f0-9-]{36}|new)))?$/.exec(location.hash)
const initialTask = /^#tasks\/([a-f0-9]{32})$/.exec(location.hash)?.[1] || ''
const route = initial?.[1] || ''
const chatId = ref<string | number>(route.includes('.') ? route : Number(route))
const directoryId = ref(route.includes('.') ? Number(route.split('.')[0]) : 0)
const views = reactive(new Map<string | number, View>())
// Session.vue keys App by account. Never persist message content in browser storage.
provide(transcriptKey, new Map())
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
    session_id?: number
  }[]
>([])
const filters = ref({ kind: '', state: '', q: '', host: '', agent: '', since: '', until: '', order: 'desc' })
const offset = ref(0),
  more = ref(false)
const space = ref({ project: '', name: '' })
const prefs = ref({ strategy: 'load', quota: 1, capacity: 1 })
const hosts = computed(() => data.value?.hosts.filter((h) => !h.config.archived) ?? [])
const agents = computed(() => data.value?.agents.filter((a) => !a.config.archived) ?? [])
const stats = computed(() => {
  const s = data.value!.stats
  return [
    {
      label: '在线主机',
      value: hosts.value.filter((h) => h.online).length,
      all: hosts.value.length,
      icon: Server,
      color: 'blue',
    },
    {
      label: '可用 Agent',
      value: agents.value.filter((a) => a.available).length,
      all: agents.value.length,
      icon: Bot,
      color: 'highlight',
    },
    { label: '在途调用', value: s.active, icon: Activity, color: 'blue' },
    { label: '结果未知', value: s.uncertain, icon: AlertTriangle, color: 'orange' },
    { label: '运行中 Run', value: s.running, icon: Play, color: 'mint' },
    { label: '排队任务', value: s.queued, icon: Clock, color: 'orange' },
    { label: '待人工确认', value: s.waiting, icon: Hand, color: 'orange' },
    { label: '今日完成', value: s.completed, icon: CheckCircle2, color: 'mint' },
    { label: '今日失败', value: s.failed, icon: AlertTriangle, color: 'highlight' },
    { label: '累计调用', value: s.calls, icon: Activity, color: 'blue' },
  ]
})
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
  if (kind) {
    const [mode, linked] = kind.split('/')
    query.set('mode', mode)
    query.set('linked', linked)
  }
  for (const [key, v] of Object.entries(fields))
    if (v) query.set(key, ['since', 'until'].includes(key) ? new Date(v).toISOString() : v)
  try {
    const result = await request('/tasks?' + query)
    if (n === ticket) {
      items.value = result.tasks
      more.value = result.more
    }
  } catch (e) {
    error.value = (e as Error).message
  }
}
function selectChat(session: number | string, directory = directoryId.value) {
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
  if (chatId.value === chat.id) selectChat(id, chat.directory_id)
}
function enterChat(id: number) {
  selectChat(id, 0)
  go(6)
}
function enterDirectory(d: Directory) {
  selectChat(0, d.id)
  go(6)
}
function go(n: number) {
  if ((page.value === 6 && n !== 6) || id.value) history.replaceState(null, '', location.pathname + location.search)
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
    const result = await request('/overview')
    if (current !== seq) return
    data.value = result
    error.value = ''
    if (!stream) connect()
    else online.value = stream.readyState === EventSource.OPEN
    if (page.value === 3 && !id.value) list()
  } catch (e) {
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
  stream?.close()
  stream = undefined
  online.value = false
}
onMounted(() => {
  window.addEventListener('offline', disconnected)
  window.addEventListener('online', refresh)
  refresh()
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
    <template v-if="data">
      <NewTask :data="data" ref="editor" @created="created" />
      <template v-if="page === 0">
        <div class="row section">
          <h1>运行总览</h1>
          <button class="link push" @click="refresh"><RefreshCw :size="15" />刷新</button>
        </div>
        <div class="metrics">
          <article v-for="x in stats" class="stat panel">
            <span :class="['icon', x.color]"><component :is="x.icon" :size="21" /></span>
            <div>
              <small>{{ x.label }}</small>
              <div class="value">
                <strong>{{ fmt(x.value) }}</strong
                ><span v-if="x.all != null">/ {{ x.all }}</span>
              </div>
            </div>
          </article>
        </div>
        <div class="columns dashboard">
          <div>
            <article class="panel pad">
              <div class="row">
                <h2>执行资源</h2>
                <button class="link push" @click="go(1)">管理主机<ChevronRight :size="15" /></button>
              </div>
              <div class="resource" v-for="h in hosts">
                <div class="row">
                  <strong>{{ h.config.name }}</strong
                  ><span class="badge" :class="{ ok: h.online }">{{ h.online ? '在线' : '离线' }}</span
                  ><small>{{ h.config.transport.toUpperCase() }}</small
                  ><span class="push"
                    >{{ h.used }} / {{ h.config.capacity }} Run · {{ h.active }} /
                    {{ h.call_limit }} 调用</span
                  >
                </div>
                <div class="track">
                  <i :style="{ width: Math.min(100, (h.used * 100) / h.config.capacity) + '%' }" />
                </div>
                <small v-if="h.health.os"
                  >{{ h.health.os }} · {{ h.health.arch }}　CPU {{ fmt(h.health.cpu) }}%　内存
                  {{
                    h.health.memory ? Math.round((100 * h.health.memory_used!) / h.health.memory) + '%' : '—'
                  }}</small
                >
                <small class="negative" v-if="h.health.error">{{ h.health.error }}</small>
              </div>
              <p v-if="!hosts.length">还没有主机</p>
              <div class="row foot">
                <h2>累计用量</h2>
                <span class="push">{{ fmt(data.stats.tokens) }} tokens　·　$ {{ fmt(data.stats.cost) }}</span>
              </div>
              <p>
                今日 {{ fmt(data.stats.today_calls) }} 次调用 · {{ fmt(data.stats.today_tokens) }} tokens · $
                {{ fmt(data.stats.today_cost) }}
              </p>
              <small>仅统计服务已返回的用量与费用，今日按新加坡时间计算。</small>
              <details class="section">
                <summary>Agent 负载 · {{ agents.length }}</summary>
                <button class="link resource" v-for="a in agents" @click="filter(a.id, true, '')">
                  {{ a.config.name }} · {{ data.hosts.find((h) => h.id === a.host_id)?.config.name }} ·
                  {{ a.used }} / {{ a.config.capacity }} Run · {{ a.active }} 次在途调用
                </button>
              </details>
            </article>
            <article class="panel pad alerts">
              <h2>异常提醒</h2>
              <p
                v-if="
                  !data.alerts.length &&
                  !data.stats.failed &&
                  !data.stats.waiting &&
                  !hosts.some(
                    (h) =>
                      h.config.enabled &&
                      (!h.online || h.health.error || h.deployment?.outdated || h.deployment?.error),
                  )
                "
              >
                暂无异常
              </p>
              <p
                v-for="h in hosts.filter(
                  (h) => h.config.enabled && (h.deployment?.outdated || h.deployment?.error),
                )"
              >
                <button class="link" @click="go(1)">
                  {{ h.config.name }} · {{ h.deployment?.error || 'Worker 版本不一致，请手动更新' }} ›
                </button>
              </p>
              <p v-for="h in hosts.filter((h) => h.config.enabled && (!h.online || h.health.error))">
                <button class="link" @click="go(1)">
                  {{ h.config.name }} · {{ h.health.error || '尚未建立连接' }} ›
                </button>
              </p>
              <p v-for="a in data.alerts" :key="a.id">
                <button class="link" @click="open(a.task_id)">
                  #{{ a.id }} · {{ a.title }} · {{ a.reason || data.states[a.state] }} ›
                </button>
              </p>
              <p v-if="data.stats.failed || data.stats.waiting">
                {{ data.stats.waiting }} 次等待确认 · 今日失败 {{ data.stats.failed }} 次
                <button @click="go(3)" class="link">查看任务</button>
              </p>
            </article>
          </div>
          <article class="panel pad">
            <div class="row">
              <h2>最近活动</h2>
              <button @click="go(3)" class="link push">任务中心<ChevronRight :size="15" /></button>
            </div>
            <button class="event activity" v-for="e in data.events" @click="open(e.task_id)">
              <span class="dot"></span
              ><span class="truncate">{{ kind[e.kind] || e.kind }} · {{ e.message }}</span
              ><small>{{ when(e.at).slice(-8) }}</small>
            </button>
            <div v-if="!data.events.length" class="empty">
              <img :src="logo" width="46" alt="" />
              <p>新建任务后，执行事件将在这里显示。</p>
              <button class="btn primary" @click="editor?.show()">新建任务</button>
            </div>
          </article>
        </div>
      </template>
      <Studio
        v-else-if="page === 6"
        :data="data"
        :chat-id="chatId"
        :directory-id="directoryId"
        :views="views"
        :thread-created="threadCreated"
        @select="selectChat"
        @open="open"
        @hosts="go(1)"
      />
      <Resources
        @directory="enterDirectory"
        v-else-if="page === 1"
        :key="page"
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
          @chat="enterChat"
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
                { value: 'direct/false', label: '直接执行' },
                { value: 'direct/true', label: '会话对话' },
                { value: 'rsi/false', label: '独立 RSI' },
                { value: 'rsi/true', label: '会话 RSI' },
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
              <span>{{
                t.mode === 'direct'
                  ? t.session_id
                    ? '对话'
                    : '直接执行'
                  : t.session_id
                    ? '会话 RSI'
                    : '独立 RSI'
              }}</span>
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
      <template v-else>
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
              <div class="row">
                <label
                  >全局 Run 上限<input
                    required
                    type="number"
                    min="1"
                    max="500"
                    v-model.number="prefs.capacity" /></label
                ><label
                  >我的 Run 上限<input required type="number" min="1" max="500" v-model.number="prefs.quota"
                /></label>
              </div>
              <p>Run 并发和调用名额分别计算。每台主机单独计算调用并发，RSI 分支也占用主机调用名额。</p>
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
    <p v-else-if="!error" class="empty">正在加载控制台…</p>
  </main>
</template>
