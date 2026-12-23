<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import {
  Archive,
  ChevronLeft,
  ChevronRight,
  Folder,
  FolderOpen,
  FolderPlus,
  MessageSquare,
  Pencil,
  Pin,
  PinOff,
  Plus,
  RefreshCw,
  Search,
  Workflow,
  X,
} from 'lucide-vue-next'
import logo from '../logo.svg'
import NewTask from '../NewTask.vue'
import type { Overview } from '../platform'
import { when } from '../platform'
import { account, request } from '../account'
import DirectoryEditor from './DirectoryEditor.vue'
import Conversation from './Conversation.vue'
import { active, label, uncertain, retryable, type Chat, type Directory, type View } from './types'
import './studio.css'

const p = defineProps<{ data: Overview; directoryId: number; chatId: number; views: Map<number, View> }>()
const emit = defineEmits<{
  select: [session: number, directory: number]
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
const rename = ref<HTMLDialogElement>()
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
  archivedChats = ref(false)
const directory = computed(() => directories.value.find((d) => d.id === p.directoryId))
const matched = computed(() =>
  directories.value.filter(
    (d) =>
      (!host.value || d.host_id === host.value) &&
      (!agent.value || d.agent_ids.includes(agent.value)) &&
      [d.path, d.alias].join(' ').toLowerCase().includes(directoryQuery.value.trim().toLowerCase()),
  ),
)
const selected = computed(() => matched.value.find((d) => d.id === p.directoryId))
const name = (d: Directory) => d.alias || d.path.split('/').at(-1) || d.path
const currentChat = ref<Chat>()
const outOfScope = computed(() => {
  const chat = currentChat.value
  if (!chat || chat.id !== p.chatId || loading.value) return false
  return (
    !selected.value ||
    (!!agent.value && agent.value !== chat.agent_id) ||
    archivedChats.value !== chat.archived ||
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
    if (n === dirsTicket) directories.value = result.directories
  } catch (e) {
    if (n === dirsTicket) error.value = (e as Error).message
  } finally {
    if (n === dirsTicket) loading.value = false
  }
}
async function loadChats() {
  const n = ++listTicket
  if (!selected.value) return
  const params = new URLSearchParams({
    directory_id: String(selected.value.id),
    q: query.value.trim(),
    archived: String(archivedChats.value),
    offset: String(offset.value),
    limit: String(limit),
  })
  if (agent.value) params.set('agent_id', String(agent.value))
  try {
    const result = await request('/sessions?' + params)
    if (n !== listTicket) return
    if (offset.value && !result.sessions.length) {
      offset.value = Math.max(0, offset.value - limit)
      loadChats()
      return
    }
    sessions.value = result.sessions
    more.value = result.more
  } catch (e) {
    if (n === listTicket) error.value = (e as Error).message
  }
}
function refresh() {
  error.value = ''
  loadDirs()
  loadChats()
  chatPanel.value?.sync()
}
watch(archivedDirs, () => {
  directories.value = []
  loadDirs()
})
watch([() => selected.value?.id, agent, archivedChats, query], () => {
  ++listTicket
  offset.value = 0
  more.value = false
  sessions.value = []
  clearTimeout(timer)
  timer = window.setTimeout(loadChats, 100)
})
function paginate(step: number) {
  offset.value += step * limit
  loadChats()
}
function reveal() {
  reset()
  archivedChats.value = !!currentChat.value?.archived
  archivedDirs.value = currentChat.value?.reason === '目录已归档'
}
function reset() {
  host.value = agent.value = ''
  directoryQuery.value = query.value = ''
  offset.value = 0
  archivedDirs.value = archivedChats.value = false
  loadChats()
}
function choose(d: Directory) {
  if (p.directoryId !== d.id) {
    emit('select', 0, d.id)
    query.value = ''
    archivedChats.value = false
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
function changed(chat: Chat) {
  if (chat.id !== p.chatId) return
  currentChat.value = chat
  if (chat.directory_id !== p.directoryId) emit('select', chat.id, chat.directory_id)
  const activity = [chat.id, chat.updated_at, chat.state, chat.archived].join('/')
  if (activity !== lastActivity) {
    lastActivity = activity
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
  return !!(a?.config.enabled && !a.config.archived && h?.online && h.health.engines?.[a.engine || 'codex'])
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
  work(async () => {
    const chat = await request('/sessions', {
      directory_id: newDir.value?.id,
      agent_id: targetAgent.value,
    })
    modal.value?.close()
    query.value = ''
    offset.value = 0
    archivedChats.value = false
    if (!selected.value) directoryQuery.value = ''
    if (host.value && host.value !== chat.host_id) host.value = ''
    if (agent.value && agent.value !== chat.agent_id) agent.value = ''
    openChat(chat)
  }, true)
}
const title = ref(''),
  renaming = ref<Chat>()
function renameChat(c: Chat) {
  title.value = c.title
  renaming.value = c
  modalError.value = ''
  rename.value?.showModal()
}
function edit(c: Chat, patch: Partial<Chat>) {
  work(async () => {
    await request('/sessions/' + c.id, patch)
    if (patch.title) rename.value?.close()
    if (patch.archived && c.id === p.chatId) emit('select', 0, c.directory_id)
    else if (c.id === p.chatId) chatPanel.value?.sync()
    await loadChats()
  }, !!patch.title)
}
onMounted(() => {
  loadDirs()
  media.addEventListener('change', resize)
  poll = window.setInterval(() => {
    loadDirs()
    loadChats()
  }, 15000)
})
onUnmounted(() => {
  clearInterval(poll)
  clearTimeout(timer)
  media.removeEventListener('change', resize)
})
</script>
<template>
  <div class="studio-inner" @keydown.esc="drawer = ''">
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
      <select aria-label="工作台主机" v-model="host">
        <option value="">全部主机</option>
        <option v-for="h in hosts" :key="h.id" :value="h.id">
          {{ h.config.name }}{{ h.online ? '' : ' · 离线' }}
        </option>
      </select>
      <select aria-label="工作台 Agent" v-model="agent">
        <option value="">全部 Agent</option>
        <option v-for="a in agents" :key="a.id" :value="a.id">
          {{ a.config.name }} · {{ findHost(a.host_id) }}
        </option>
      </select>
      <div class="desk-search">
        <Search :size="15" /><input type="search" placeholder="搜索目录或路径" v-model="directoryQuery" />
      </div>
      <button class="icon-action" title="刷新工作台" aria-label="刷新工作台" @click="refresh">
        <RefreshCw :size="15" />
      </button>
      <button class="link standalone" @click="editor?.show(true)"><Workflow :size="16" />独立 RSI</button>
    </div>
    <div v-if="error" class="error">{{ error }}<button @click="refresh">刷新</button></div>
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
        <div class="side-list">
          <article
            v-for="d in matched"
            :key="d.id"
            :data-directory-id="d.id"
            :class="{ chosen: p.directoryId === d.id }"
          >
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
          <article v-for="c in sessions" :key="c.id" :class="{ chosen: p.chatId === c.id }">
            <button class="session-open" :data-session-id="c.id" @click="openChat(c)">
              <b><Pin v-if="c.pinned" :size="14" />{{ c.title }}</b>
              <small>{{ c.agent_name }}</small>
              <small
                ><span
                  :class="{ positive: active(c.state), negative: uncertain(c.state) || retryable(c.state) }"
                  >{{ label(c.state, data.states) }}</span
                >
                · {{ when(c.updated_at).slice(0, -3) }}</small
              >
            </button>
            <div class="item-actions">
              <button :disabled="busy" @click="edit(c, { pinned: !c.pinned })">
                <PinOff v-if="c.pinned" :size="13" /><Pin v-else :size="13" />{{
                  c.pinned ? '取消置顶' : '置顶'
                }}
              </button>
              <button :disabled="busy" @click="renameChat(c)"><Pencil :size="13" />重命名</button>
              <button :disabled="busy" @click="edit(c, { archived: !c.archived })">
                <Archive :size="13" />{{ c.archived ? '恢复' : '归档' }}
              </button>
            </div>
          </article>
          <p v-if="!sessions.length" class="side-info">
            {{
              !selected
                ? '请从左侧选择匹配的工作目录。'
                : selected.reason ||
                  (query ? '没有匹配的会话。' : archivedChats ? '暂无归档会话。' : '新建会话，开始项目对话。')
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
        <button class="archive-filter" @click="archivedChats = !archivedChats">
          <Archive :size="15" />{{ archivedChats ? '查看活动会话' : '已归档会话' }}
        </button>
      </aside>
      <Conversation
        v-if="p.chatId"
        :key="p.chatId"
        ref="chatPanel"
        :id="p.chatId"
        :data="data"
        :view="chatViews"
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
          <button class="link" @click="editor?.show(true)"><Workflow :size="16" />启动独立 RSI</button>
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
          >会话 Agent<select aria-label="会话 Agent" v-model="targetAgent" required>
            <option v-for="a in newDir.agent_ids" :key="a" :value="a" :disabled="!installed(a)">
              {{ findAgent(a) }}{{ installed(a) ? '' : '（不可用）' }}
            </option>
          </select></label
        >
        <p v-if="!targetAgent || !installed(targetAgent)" class="negative">
          请选择已安装的 Agent，或检查主机连接。
        </p>
        <p>会话可修改项目文件和运行测试。更换 Agent 请新建会话。</p>
        <p v-if="modalError" class="error">{{ modalError }}</p>
        <button class="btn primary" :disabled="busy || !targetAgent || !installed(targetAgent)">
          创建会话
        </button>
      </form>
    </dialog>
    <dialog ref="rename">
      <form v-if="renaming" @submit.prevent="edit(renaming, { title })" class="pad">
        <div class="row">
          <h2>重命名会话</h2>
          <button type="button" class="push" aria-label="关闭" @click="rename?.close()">
            <X :size="16" />
          </button>
        </div>
        <label>会话标题<input v-model.trim="title" required maxlength="120" /></label>
        <p v-if="modalError" class="error">{{ modalError }}</p>
        <button class="btn primary foot" :disabled="busy || !title">保存</button>
      </form>
    </dialog>
  </div>
</template>
