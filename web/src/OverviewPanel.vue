<script setup lang="ts">
import { computed, inject, onMounted, onUnmounted, ref, shallowRef } from 'vue'
import {
  Activity,
  Check,
  ChevronRight,
  CircleCheck,
  CircleHelp,
  CircleOff,
  Clock3,
  MessagesSquare,
  Monitor,
  PanelsTopLeft,
  RefreshCw,
  Server,
  Unplug,
} from 'lucide-vue-next'
import { account, request } from './account'
import { nativeSessions, type Host, type Overview } from './platform'
import { callLabel, filterPermits, type Directory, type Permit, type View } from './chat/types'
import { transcriptKey } from './chat/nativeSync'

const props = defineProps<{ data?: Overview; failed: boolean; views: Map<string, View> }>()
const emit = defineEmits<{
  refresh: []
  workbench: [session?: string, directory?: number, requestId?: string]
  hosts: [target?: number]
}>()
const transcripts = inject(transcriptKey)!
const admin = account.value?.role === 'admin'
const directories = shallowRef<Directory[] | null>()
const permits = shallowRef<Permit[] | null>()
const now = ref(performance.now())
let generation = 0
let readingDirectories = false
let readingPermits = false
let poll: number
let clock: number

// Keep the two failure states independent. Missing directories must not hide pending requests.
async function loadDirectories() {
  if (readingDirectories) return
  const n = generation
  readingDirectories = true
  try {
    const result = await request('/directories')
    if (n === generation) directories.value = result.directories
  } catch {
    if (n === generation) directories.value = null
  } finally {
    if (n === generation) readingDirectories = false
  }
}
async function loadPermits() {
  if (readingPermits) return
  const n = generation
  readingPermits = true
  try {
    const rows: Permit[] = await request('/native/permits')
    if (n !== generation) return
    now.value = performance.now()
    for (const row of rows) {
      if (!row.review && row.elapsed_ms != null) row.startedAt = now.value - row.elapsed_ms
    }
    permits.value = rows
  } catch {
    if (n === generation) permits.value = null
  } finally {
    if (n === generation) readingPermits = false
  }
}
function load() {
  loadDirectories()
  loadPermits()
}
function offline() {
  ++generation
  readingDirectories = readingPermits = false
  directories.value = permits.value = null
}
function refresh() {
  emit('refresh')
  load()
}
function resume() {
  if (!document.hidden) refresh()
}
onMounted(() => {
  refresh()
  clock = window.setInterval(() => {
    now.value = performance.now()
  }, 1000)
  poll = window.setInterval(() => {
    if (!document.hidden) load()
  }, 5000)
  document.addEventListener('visibilitychange', resume)
  window.addEventListener('online', load)
  window.addEventListener('offline', offline)
})
onUnmounted(() => {
  ++generation
  clearInterval(clock)
  clearInterval(poll)
  document.removeEventListener('visibilitychange', resume)
  window.removeEventListener('online', load)
  window.removeEventListener('offline', offline)
})

function gauges({ cpu, memory, memory_used }: Host['health']) {
  const percent =
    typeof memory === 'number' && memory > 0 && Number.isFinite(memory) && typeof memory_used === 'number'
      ? (100 * memory_used) / memory
      : undefined
  return [
    { name: 'CPU', value: cpu },
    { name: '内存', value: percent },
  ].flatMap(({ name, value }) =>
    typeof value === 'number' && value >= 0 && value <= 100 ? [{ name, value }] : [],
  )
}
function maintenance(host: Host) {
  const d = host.deployment
  if (d?.error) return d.error
  if (!host.config.enabled) return '已停用'
  if (host.deploying) return '正在部署或停用'
  if (host.config.maintenance) return '维护中'
  if (!host.config.accepting) return '停止接单'
  if (host.health.error) return host.health.error
  if (admin && d?.outdated)
    return host.link?.version === d.expected_version
      ? 'Worker 提交有更新'
      : 'Worker 可更新至 ' + d.expected_version
  return ''
}
const workers = computed(() => {
  if (props.failed || !props.data) return []
  const { hosts, agents } = props.data
  return hosts
    .filter((h) => !h.config.archived && h.config.transport === 'worker')
    .map((h) => {
      const online = h.online && !!h.link
      return {
        host: h,
        online,
        description: online
          ? [h.health.os, h.health.arch, h.link?.version && 'Worker ' + h.link.version]
              .filter(Boolean)
              .join(' · ')
          : '未收到有效心跳',
        meters: online ? gauges(h.health) : [],
        agents: agents.filter((a) => !a.config.archived && a.host_id === h.id),
        notice: maintenance(h),
      }
    })
})
const counts = computed(() => ({
  online: workers.value.filter((w) => w.online).length,
  total: workers.value.reduce((n, w) => n + w.agents.length, 0),
  ready: workers.value.reduce((n, w) => n + w.agents.filter((a) => w.online && a.available).length, 0),
}))

function elapsed(start?: number) {
  if (start == null) return '—'
  const seconds = Math.max(0, Math.floor((now.value - start) / 1000))
  return [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60]
    .map((v) => String(v).padStart(2, '0'))
    .join(':')
}
function requestStatus(call: Permit, online?: boolean) {
  if (call.review) return '待核对'
  if (call.prompt) return '待答复'
  if (online === false) return '连接中断'
  return call.startedAt == null ? '准备中' : '在途'
}
function row(call: Permit) {
  const worker = workers.value.find((w) => w.agents.some((a) => a.id === call.agent_id))
  const agent = worker?.agents.find((a) => a.id === call.agent_id)
  const dir = directories.value?.find(
    (d) =>
      d.id === call.directory_id &&
      !d.archived &&
      d.host_id === worker?.host.id &&
      d.agent_ids.includes(call.agent_id),
  )
  const canOpen =
    dir &&
    !dir.reason &&
    worker?.online &&
    nativeSessions(worker.host) &&
    agent?.config.enabled &&
    worker.host.health.engines?.[agent.engine || 'codex']
  // The first turn retains its draft key and stream controls until the final reply.
  const prefix = call.directory_id + '.' + call.agent_id + '.'
  const local =
    canOpen && [...props.views].find(([id, v]) => id.startsWith(prefix) && v.pending?.client_id === call.id)
  const session = local ? local[0] : canOpen && call.thread ? prefix + call.thread : undefined
  const cached = session && transcripts.get(session)?.session
  const title = cached && cached.host_id === dir?.host_id && cached.path === dir.path ? cached.title : ''
  const pendingTitle =
    local && local[0].startsWith(prefix + 'new') && !local[1].pending?.command
      ? local[1].pending?.questions[0]?.content.slice(0, 80)
      : ''
  return {
    call,
    session,
    status: requestStatus(call, worker?.online),
    label: title || pendingTitle || callLabel(call),
    path: dir?.path,
    directory: dir?.alias || dir?.path.split('/').at(-1) || dir?.path || '目录 #' + call.directory_id,
    host: worker?.host.config.name || '—',
    agent: agent?.config.name || 'Agent #' + call.agent_id,
    action: call.review ? '去核对' : call.prompt ? '去答复' : session ? '查看会话' : '查看请求',
  }
}
const rows = computed(() =>
  filterPermits(props.views, permits.value || [], false)
    .map(row)
    .sort(
      (a, b) =>
        Number(!!(b.call.review || b.call.prompt)) - Number(!!(a.call.review || a.call.prompt)) ||
        (a.call.startedAt ?? Infinity) - (b.call.startedAt ?? Infinity),
    ),
)
</script>

<template>
  <div class="row section">
    <h1>运行总览</h1>
    <button class="link push" @click="refresh"><RefreshCw :size="15" />刷新</button>
  </div>
  <section class="panel requests">
    <div class="head">
      <h2>
        <PanelsTopLeft :size="18" />工作台请求 <span v-if="rows.length" class="qty">{{ rows.length }}</span>
      </h2>
      <button class="link" :disabled="!data" @click="emit('workbench')">
        进入工作台<ChevronRight :size="15" />
      </button>
    </div>
    <p v-if="permits === null" class="calm negative" role="alert">
      工作台请求读取失败，当前状态未知。<button class="link" @click="load">重试</button>
    </p>
    <p v-else-if="!permits" class="calm">正在读取工作台请求…</p>
    <p v-else-if="!rows.length" class="calm"><CircleCheck :size="16" />当前没有未结束的工作台请求。</p>
    <template v-else>
      <p v-if="directories === null" class="negative">
        无法获取目录，暂时不能定位会话。<button class="link" @click="load">重试</button>
      </p>
      <div class="request-row headings" aria-hidden="true">
        <span v-for="name in ['会话', '目录', '主机', 'Agent', '状态', '已用时间', '操作']" :key="name">{{
          name
        }}</span>
      </div>
      <button
        v-for="r in rows"
        :key="r.call.id"
        class="request-row"
        :disabled="!data || directories === undefined"
        @click="emit('workbench', r.session, r.call.directory_id, r.call.id)"
      >
        <span
          ><span class="round"><MessagesSquare :size="17" /></span
          ><strong class="truncate" :title="r.label">{{ r.label }}</strong></span
        >
        <span class="where truncate" :title="r.path"
          >{{ r.directory }}<span class="narrow"> · {{ r.host }} · {{ r.agent }}</span></span
        >
        <span class="wide truncate" :title="r.host">{{ r.host }}</span>
        <span class="wide truncate" :title="r.agent">{{ r.agent }}</span>
        <span class="state" :class="r.status === '在途' ? 'good' : 'warn'">
          <Activity v-if="r.status === '在途'" :size="14" /><CircleHelp v-else :size="14" />{{ r.status }}
        </span>
        <span class="time"><Clock3 :size="14" />{{ elapsed(r.call.startedAt) }}</span>
        <span class="action">{{ r.action }}<ChevronRight :size="15" /></span>
      </button>
    </template>
  </section>
  <p v-if="failed" class="calm">主机状态暂不可用。</p>
  <template v-else-if="data">
    <div class="head area">
      <h2>
        执行资源
        <span v-if="workers.length" class="sub"
          >{{ counts.online }} / {{ workers.length }} 台主机在线
          <template v-if="counts.total">　{{ counts.ready }} / {{ counts.total }} 个 Agent 就绪</template>
        </span>
      </h2>
      <button class="link" @click="emit('hosts')">管理主机<ChevronRight :size="15" /></button>
    </div>
    <div class="resources" v-if="workers.length">
      <article v-for="w in workers" :key="w.host.id" class="panel machine">
        <div class="between">
          <span class="round"
            ><Monitor v-if="w.host.health.os === 'Darwin'" :size="21" /><Server v-else :size="20"
          /></span>
          <div class="flexible">
            <b class="truncate" :title="w.host.config.name">{{ w.host.config.name }}</b>
            <span class="caption">{{ w.description }}</span>
          </div>
          <span class="state" :class="w.online ? 'good' : 'bad'">
            <CircleCheck v-if="w.online" :size="14" /><Unplug v-else :size="14" />{{
              w.online ? '在线' : '离线'
            }}
          </span>
        </div>
        <div class="measures" v-if="w.meters.length">
          <div v-for="m in w.meters" :key="m.name" class="gauge" :class="{ memory: m.name === '内存' }">
            <div class="between">
              {{ m.name }}<b>{{ m.value.toFixed(1) }}%</b>
            </div>
            <div class="rail"><div :style="{ width: m.value + '%' }"></div></div>
          </div>
        </div>
        <p v-else class="calm">暂无有效采样</p>
        <div class="tags">
          <span v-for="a in w.agents" :key="a.id" class="tag" :title="a.reason">
            <Check v-if="w.online && a.available" :size="14" /><CircleOff v-else class="missing" :size="14" />
            {{ a.config.name }}{{ w.online && a.available ? '' : ' · 不可用' }}
          </span>
          <small v-if="!w.agents.length">暂无可见 Agent</small>
        </div>
        <div class="footline">
          <span class="out">{{ w.notice }}</span>
          <button class="link" @click="emit('hosts', w.host.id)">主机详情<ChevronRight :size="15" /></button>
        </div>
      </article>
    </div>
    <div v-else class="panel calm">
      <template v-if="admin"
        >请先接入 Worker。<button class="link" @click="emit('hosts')">前往添加主机</button></template
      >
      <template v-else>暂无可见 Worker，请联系管理员。</template>
    </div>
  </template>
</template>

<style scoped>
.head,
.between,
.footline,
.calm,
.state,
.action,
h2,
.tag,
.time,
.request-row > span:first-child {
  display: flex;
  align-items: center;
  gap: 8px;
}
.head,
.between,
.footline {
  justify-content: space-between;
}
.head {
  min-height: 55px;
}
h2 {
  font-size: 17px;
}
.link,
.action {
  min-height: 34px;
  flex: none;
  gap: 3px;
}
.requests {
  padding: 0 22px 8px;
}
.requests h2 svg,
.action {
  color: var(--brand);
}
.qty,
.state,
.tag {
  padding: 3px 8px;
  font-size: 13px;
  border-radius: 7px;
  gap: 5px;
  background: var(--subtle);
}
.qty {
  background: var(--secondary);
}
.state {
  flex: none;
  justify-self: start;
  white-space: nowrap;
}
.good {
  color: var(--success);
  background: var(--success-soft);
}
.warn {
  color: var(--warning);
  background: var(--warning-soft);
}
.bad {
  color: var(--danger);
  background: var(--danger-soft);
}
.round {
  display: grid;
  place-items: center;
  flex: none;
  background: var(--subtle);
  color: var(--body);
  width: 33px;
  height: 33px;
  border-radius: 10px;
}
.calm {
  padding: 17px 12px;
  justify-content: center;
}
.calm:not(.negative),
.caption,
.sub {
  color: var(--muted);
}
.request-row {
  display: grid;
  grid-template-columns: 1.4fr 1fr 1fr 1fr 100px 106px 80px;
  text-align: left;
  gap: 16px;
  width: 100%;
  align-items: center;
  min-height: 61px;
  color: var(--body);
  border-top: 1px solid var(--divider);
}
.request-row > span {
  min-width: 0;
}
.request-row strong {
  font-size: 15px;
}
.action {
  justify-content: end;
  font-size: 13px;
}
.headings {
  min-height: 34px;
  font-size: 12px;
  color: var(--description);
}
.headings > span:last-child {
  text-align: right;
}
button.request-row:hover {
  background: var(--subtle);
}
.request-row:hover .round {
  background: var(--brand-soft);
  color: var(--brand);
}
.time {
  white-space: nowrap;
  color: var(--text);
}
.time svg {
  color: var(--muted);
}
.narrow {
  display: none;
}
.area {
  margin: 14px 0 1px;
}
.sub {
  font-size: 13px;
  font-weight: 400;
}
.resources {
  display: grid;
  gap: 18px;
  grid-template-columns: repeat(2, minmax(0, 1fr));
}
.machine {
  padding: 18px 21px 13px;
  display: flex;
  flex-direction: column;
  min-width: 0;
}
.flexible {
  min-width: 0;
  flex: 1;
}
.machine b {
  display: block;
  font-size: 16px;
}
.machine .round {
  width: 40px;
  height: 40px;
  border: 1px solid var(--line);
}
.caption {
  display: block;
  margin-top: 3px;
  font-size: 12px;
}
.measures {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 28px;
  margin: 19px 0;
}
.gauge .between {
  font-size: 13px;
  color: var(--description);
  margin-bottom: 8px;
}
.gauge b {
  font-size: 15px;
  font-weight: 600;
  color: var(--text);
}
.rail {
  height: 6px;
  border-radius: 4px;
  background: var(--secondary);
  overflow: hidden;
}
.rail div {
  height: 100%;
  border-radius: 4px;
  background: var(--tree-edge);
}
.memory .rail div {
  background: color-mix(in srgb, var(--brand) 72%, var(--surface));
}
.tags {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  padding: 14px 0;
  margin-top: auto;
  border-top: 1px solid var(--divider);
}
.tag {
  max-width: 100%;
  min-height: 30px;
  color: var(--body);
}
.tag svg {
  color: var(--success);
  flex: none;
}
.tag .missing {
  color: var(--danger);
}
.footline {
  border-top: 1px solid var(--divider);
  padding-top: 8px;
  font-size: 13px;
  color: var(--warning);
}
@media (max-width: 1060px) {
  .request-row {
    gap: 10px;
    grid-template-columns: 1.3fr 1fr 1fr 1fr 86px 88px 76px;
  }
  .machine {
    padding: 16px;
  }
  .measures {
    gap: 18px;
  }
  .resources {
    gap: 14px;
  }
  .requests {
    padding-inline: 16px;
  }
}
@media (max-width: 930px) {
  .request-row .time svg,
  .machine .round {
    display: none;
  }
  .request-row .round {
    display: none;
  }
  .area h2 {
    flex-wrap: wrap;
  }
}
@media (max-width: 760px) {
  h2 {
    font-size: 16px;
  }
  .resources {
    grid-template-columns: 1fr;
  }
  .machine {
    padding: 15px 15px 9px;
  }
  .machine .round {
    display: grid;
  }
  .area {
    margin: 12px 0 6px;
    min-height: 50px;
  }
  .area h2 {
    display: grid;
    gap: 4px;
  }
  .sub,
  .footline,
  .tag,
  .action,
  .state {
    font-size: 12px;
  }
  .tags {
    gap: 6px;
    padding: 12px 0;
  }
  .measures {
    margin: 15px 0;
    gap: 19px;
  }
  .footline {
    padding-top: 6px;
  }
  .requests {
    padding: 0 14px 4px;
  }
  .head {
    min-height: 49px;
  }
  .headings,
  .wide {
    display: none;
  }
  button.request-row {
    grid-template-columns: minmax(0, 1fr) auto;
    gap: 5px 10px;
    padding: 12px 0;
  }
  .time {
    font-size: 13px;
    grid-column: 2;
    grid-row: 1;
    justify-self: end;
  }
  .where {
    grid-column: 1/-1;
    grid-row: 2;
    font-size: 12px;
    color: var(--muted);
  }
  .narrow {
    display: inline;
  }
}
@media (max-width: 380px) {
  .machine .round {
    display: none;
  }
  .measures {
    gap: 10px;
  }
  .gauge .between {
    gap: 4px;
  }
}
</style>
