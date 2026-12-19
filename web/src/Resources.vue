<script setup lang="ts">
import { computed, ref, onMounted } from 'vue'
import { Plus, Server, Bot, Copy, Pencil, Activity, X } from 'lucide-vue-next'
import { account, request } from './account'
import {
  when,
  fmt,
  tags,
  type HostConfig,
  type Spec,
  type Overview,
  type Host,
  type Member,
  type Config,
} from './platform'

const p = defineProps<{ data: Overview; agents: boolean }>()
const emit = defineEmits<{ refresh: []; filter: [number, boolean, string]; open: [string] }>()
const admin = account.value?.role === 'admin'
const members = ref<Member[]>([])
const access = ref('admin')
const scope = (cfg: Config) =>
  cfg.shared
    ? '全体共享'
    : cfg.users?.length
      ? '指定用户 · ' +
        cfg.users.map((id) => members.value.find((u) => u.id === id)?.username || '#' + id).join('、')
      : '管理员专用'
onMounted(async () => {
  if (admin) {
    try {
      members.value = (await request('/users')).users
    } catch (e) {
      error.value = (e as Error).message
    }
  }
})
const dialog = ref<HTMLDialogElement>()
const editing = ref<number>()
const base = () => ({
  name: '',
  capacity: 1,
  description: '',
  tags: [] as string[],
  shared: false,
  users: [] as number[],
  enabled: true,
  archived: false,
})
const newHost = (): HostConfig => ({
  ...base(),
  call_capacity: 1,
  pool_capacity: 1,
  pool: '',
  runtime: 'codex',
  transport: 'worker',
  reference: '',
  address: '',
  port: 22,
  maintenance: false,
  accepting: true,
})
const newSpec = (): Spec => ({
  ...base(),
  host_id: p.data.hosts.find((h) => !h.config.archived)?.id ?? 0,
  role: '',
  prompt: '',
  icon: '✿',
  model: '',
  revision: '',
  directory: '',
  permission: 'text',
  tools: [],
  seconds: 3600,
  calls: 200,
})
const h = ref(newHost()),
  a = ref(newSpec())
const form = computed(() => (p.agents ? a.value : h.value))
const keywords = ref(''),
  search = ref(''),
  status = ref(''),
  message = ref(''),
  error = ref(''),
  busy = ref(false),
  archived = ref(false)
const list = computed(() =>
  p.data.agents.filter(
    (x) =>
      x.config.archived === archived.value &&
      (!status.value || status.value === x.status) &&
      [x.config.name, x.config.role, x.model, ...x.config.tags]
        .join(' ')
        .toLowerCase()
        .includes(search.value.toLowerCase()),
  ),
)
const logDialog = ref<HTMLDialogElement>()
const history = ref<
  {
    id: number
    task_id: string
    started_at: string
    state: string
    host: string
    agent: string
    reason: string
    title: string
  }[]
>([])
const logId = ref(0),
  failedOnly = ref(false),
  more = ref(false)
async function logs(id: number, failed: boolean, before?: number) {
  await perform(async () => {
    const rows = await request(
      '/agents/' + id + '/runs?failed=' + failed + (before ? '&before=' + before : ''),
    )
    logId.value = id
    failedOnly.value = failed
    more.value = rows.length === 25
    history.value = before ? [...history.value, ...rows] : rows
    if (!logDialog.value?.open) logDialog.value?.showModal()
  })
}
const hostName = (id: number) => p.data.hosts.find((x) => x.id === id)?.config.name
function edit(id?: number, duplicate = false) {
  editing.value = duplicate ? undefined : id
  const old = p.data.hosts.find((x) => x.id === id)
  h.value = old ? { ...old.config } : newHost()
  const agent = p.data.agents.find((x) => x.id === id)
  a.value = agent ? { ...agent.config } : newSpec()
  if (duplicate) {
    a.value.name += ' 副本'
    a.value.archived = false
  }
  form.value.users = [...(form.value.users || [])]
  access.value = form.value.shared ? 'all' : form.value.users.length ? 'some' : 'admin'
  keywords.value = form.value.tags.join('，')
  error.value = message.value = ''
  dialog.value?.showModal()
}
async function perform(fn: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  error.value = message.value = ''
  try {
    await fn()
    emit('refresh')
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    busy.value = false
  }
}
function save(config: HostConfig | Spec, id?: number) {
  perform(async () => {
    const result = await request('/' + (p.agents ? 'agents' : 'hosts') + (id ? '?key=' + id : ''), config)
    dialog.value?.close()
    message.value = '已保存 ' + config.name + (p.agents ? '' : ' · 主机 #' + result.id)
  })
}
function submit() {
  if (access.value === 'some' && !form.value.users.length) {
    error.value = '请至少选择一位用户'
    return
  }
  form.value.shared = access.value === 'all'
  if (access.value !== 'some') form.value.users = []
  if (!p.agents) {
    h.value.call_capacity = h.value.call_capacity || null
    h.value.pool_capacity = h.value.pool_capacity || null
  }
  form.value.tags = tags(keywords.value)
  h.value.runtime = h.value.transport === 'http' ? 'api' : 'codex'
  save(form.value, editing.value)
}
function probe(x: Host) {
  perform(async () => {
    const r = await request('/hosts/' + x.id + '/probe', {})
    message.value =
      x.config.name + ' · ' + (r.error || (r.online ? '连接正常 · ' + (r.version || '服务已响应') : '未连接'))
  })
}
const gb = (n?: number) => (n == null ? '—' : fmt(Math.round(n / 107374182.4) / 10) + ' GB')
const env = computed(
  () => !!editing.value && p.data.hosts.find((x) => x.id === editing.value)?.config.reference === 'ENV',
)
const current = (id: number) =>
  p.data.running.filter((r) => (p.agents ? r.agent_id === id : r.host_id === id))
</script>
<template>
  <div class="row section">
    <h1>{{ agents ? 'Agent 管理' : '主机管理' }}</h1>
    <button class="link" @click="archived = !archived">{{ archived ? '返回列表' : '已归档' }}</button>
    <button class="btn primary push" v-if="admin" @click="edit()">
      <Plus :size="16" />新增{{ agents ? ' Agent' : '主机' }}
    </button>
  </div>
  <p v-if="message" class="panel notice" role="status">{{ message }}</p>
  <p v-if="error" class="error">{{ error }}</p>
  <template v-if="agents">
    <div class="row filters">
      <input v-model="search" placeholder="搜索名称、角色、模型或标签" /><select
        v-model="status"
        aria-label="状态"
      >
        <option value="">全部状态</option>
        <option v-for="v in new Set(data.agents.map((x) => x.status))">{{ v }}</option>
      </select>
    </div>
    <div class="cards">
      <article class="panel pad" v-for="x in list" :key="x.id">
        <div class="row">
          <span class="icon highlight">{{ x.config.icon }}</span>
          <h2>{{ x.config.name }}</h2>
          <span class="badge push" :class="{ ok: x.available }">{{ x.status }}</span>
        </div>
        <p>
          {{ x.config.role || '通用助手' }} · {{ hostName(x.host_id) }} · {{ x.model }}
          {{ x.config.revision }}
        </p>
        <p>
          {{ data.hosts.find((h) => h.id === x.host_id)?.config.runtime }} · 预算 {{ x.config.calls }} 次 ·
          在途 {{ x.active }} 次
        </p>
        <small v-if="admin">{{ scope(x.config) }}</small>
        <p v-if="x.reason" class="negative">{{ x.reason }}</p>
        <div class="row">
          <span v-for="tag in x.config.tags" class="badge">{{ tag }}</span>
        </div>
        <p>{{ x.config.description }}</p>
        <div class="facts">
          <span
            >占用 <b>{{ x.used }} / {{ x.config.capacity }}</b></span
          ><span
            >调用 <b>{{ fmt(x.stats.calls ?? 0) }}</b></span
          ><span
            >Token <b>{{ fmt(x.stats.tokens) }}</b></span
          >
        </div>
        <p>
          完成 {{ x.stats.completed || 0 }} · 失败 {{ x.stats.failed || 0 }} · 成功率
          {{
            x.stats.completed || x.stats.failed
              ? Math.round(
                  (100 * (x.stats.completed || 0)) / ((x.stats.completed || 0) + (x.stats.failed || 0)),
                ) + '%'
              : '—'
          }}
        </p>
        <button class="link" v-for="r in current(x.id)" @click="emit('open', r.task_id)">
          {{ r.title }}
        </button>
        <div class="row controls">
          <button class="link" @click="logs(x.id, false)">运行记录</button>
          <button class="link" @click="logs(x.id, true)">失败记录</button>
          <template v-if="admin"
            ><button :disabled="busy" @click="edit(x.id)"><Pencil :size="14" />编辑</button
            ><button :disabled="busy" @click="edit(x.id, true)"><Copy :size="14" />复制</button>
            <button :disabled="busy" @click="save({ ...x.config, enabled: !x.config.enabled }, x.id)">
              {{ x.config.enabled ? '停用' : '启用' }}
            </button>
            <button :disabled="busy" @click="save({ ...x.config, archived: !archived }, x.id)">
              {{ archived ? '恢复' : '归档' }}
            </button></template
          >
        </div>
      </article>
    </div>
    <p class="panel empty" v-if="!list.length"><Bot /> 暂无匹配的 Agent</p>
  </template>
  <template v-else>
    <div class="cards">
      <article
        class="panel pad"
        v-for="x in data.hosts.filter((r) => r.config.archived === archived)"
        :key="x.id"
      >
        <div class="row">
          <span class="icon blue"><Server :size="21" /></span>
          <h2>{{ x.config.name }}</h2>
          <span class="muted">#{{ x.id }}</span
          ><span class="badge push" :class="{ ok: x.online && x.config.enabled }"
            ><i />{{
              !x.config.enabled
                ? '已停用'
                : x.config.maintenance
                  ? '维护中'
                  : !x.config.accepting
                    ? '停止接单'
                    : x.online
                      ? '在线'
                      : '离线'
            }}</span
          >
        </div>
        <p>
          {{ x.config.transport.toUpperCase() }} ·
          {{ x.config.runtime === 'api' ? 'Chat Completions' : 'Codex CLI' }}
          {{ x.health.version || '· 版本未知' }} · {{ x.used }} / {{ x.config.capacity }} Run
        </p>
        <div class="row">
          <span v-for="tag in x.config.tags" class="badge">{{ tag }}</span>
        </div>
        <p>
          在途调用 {{ x.active }} / {{ x.call_limit }} · 账号池上限 {{ x.pool_limit }}
          <span v-if="x.held" class="negative"> · 待核对占用 {{ x.held }}</span>
        </p>
        <small v-if="admin">{{ scope(x.config) }}</small>
        <div class="resource" v-if="x.config.transport === 'worker'">
          <p>
            {{ x.link ? '已连接' : '未连接' }} · Worker {{ x.link?.version || '—' }} · 协议
            {{ x.link?.protocol || '—' }}
          </p>
          <p>
            心跳 {{ when(x.link?.heartbeat) }} · 执行中 {{ x.link ? fmt(x.health.active) : '—' }} ·
            {{ fmt(x.health.latency) }} ms
          </p>
          <small
            >最近执行成功 {{ when(x.last_execution) }} · 最近断线 {{ x.last_disconnect || '无记录' }}</small
          >
        </div>
        <p v-if="x.health.warning" class="negative">{{ x.health.warning }}</p>
        <p class="negative" v-if="x.health.error">{{ x.health.error }}</p>
        <p v-if="x.health.unsupported">服务未提供模型目录，实际可用性待调用确认</p>
        <div v-if="x.health.os" class="facts">
          <span
            >CPU <b>{{ fmt(x.health.cpu) }}%</b></span
          ><span
            >内存 <b>{{ gb(x.health.memory_used) }}</b></span
          ><span
            >磁盘 <b>{{ gb(x.health.disk_used) }}</b></span
          >
        </div>
        <p>
          {{ x.health.os }} {{ x.health.arch }} {{ x.health.cores ? x.health.cores + ' 核 · ' : '' }} 最近连接
          {{ when(x.last_success) }} · {{ fmt(x.health.latency) }} ms
        </p>
        <button class="link" v-for="r in current(x.id)" @click="emit('open', r.task_id)">
          {{ r.title }}
        </button>
        <details>
          <summary>主机详情与 Agent</summary>
          <p>{{ x.config.description }}</p>
          <p v-if="x.config.transport === 'ssh'">{{ x.config.address }}:{{ x.config.port }}</p>
          <p v-if="x.config.transport === 'worker'">Worker 路径 /api/worker/{{ x.id }}</p>
          <p v-if="x.health.os">
            内存 {{ gb(x.health.memory_used) }} / {{ gb(x.health.memory) }} · 磁盘
            {{ gb(x.health.disk_used) }} / {{ gb(x.health.disk) }} · GPU
            {{ x.health.gpu?.length ? x.health.gpu : '未检测到' }}
          </p>
          <p>创建 {{ when(x.created_at) }} · 更新 {{ when(x.updated_at) }} · 采集 {{ when(x.checked_at) }}</p>
          <p v-for="item in data.agents.filter((a) => a.host_id === x.id)">
            {{ item.config.icon }} {{ item.config.name }} · {{ item.status }} · {{ item.used }} /
            {{ item.config.capacity }}
          </p>
          <button class="link" @click="emit('filter', x.id, false, '')">查看任务</button>
        </details>
        <div class="row controls" v-if="admin">
          <button :disabled="busy" @click="edit(x.id)"><Pencil :size="14" />编辑</button
          ><template v-if="!archived">
            <button class="link" :disabled="busy" @click="probe(x)"><Activity :size="15" />测试连接</button>
            <button :disabled="busy" @click="save({ ...x.config, enabled: !x.config.enabled }, x.id)">
              {{ x.config.enabled ? '停用' : '启用' }}
            </button>
            <button :disabled="busy" @click="save({ ...x.config, maintenance: !x.config.maintenance }, x.id)">
              {{ x.config.maintenance ? '结束维护' : '维护' }}
            </button>
            <button :disabled="busy" @click="save({ ...x.config, accepting: !x.config.accepting }, x.id)">
              {{ x.config.accepting ? '停止接单' : '恢复接单' }}
            </button></template
          >
          <button :disabled="busy" @click="save({ ...x.config, archived: !archived }, x.id)">
            {{ archived ? '恢复' : '归档' }}
          </button>
        </div>
      </article>
    </div>
    <p class="panel empty" v-if="!data.hosts.some((x) => x.config.archived === archived)">暂无主机</p>
  </template>
  <dialog ref="logDialog" class="pad">
    <div class="row">
      <h2>{{ failedOnly ? '失败记录' : '运行记录' }}</h2>
      <button class="push" @click="logDialog?.close()" aria-label="关闭"><X /></button>
    </div>
    <p v-if="!history.length">暂无记录</p>
    <div class="event" v-for="r in history">
      <small>{{ when(r.started_at) }} · {{ r.host }} / {{ r.agent }} · {{ data.states[r.state] }}</small>
      <p>
        <button class="link" @click="emit('open', r.task_id)">#{{ r.id }} {{ r.title }}</button> ·
        {{ r.reason }}
      </p>
    </div>
    <button class="link" v-if="more" @click="logs(logId, failedOnly, history.at(-1)?.id)">更早记录</button>
  </dialog>
  <dialog ref="dialog">
    <form class="pad" @submit.prevent="submit">
      <div class="row">
        <h2>{{ editing ? '编辑' : '新增' }}{{ agents ? ' Agent' : '主机' }}</h2>
        <button class="push" type="button" aria-label="关闭" @click="dialog?.close()"><X /></button>
      </div>
      <div class="row">
        <label>名称<input v-model.trim="form.name" required maxlength="80" /></label
        ><label
          >最大并发 Run<input type="number" min="1" max="100" v-model.number="form.capacity" required
        /></label>
      </div>
      <template v-if="agents">
        <div class="row">
          <label
            >所属主机与 Runtime<select v-model.number="a.host_id" required>
              <option v-for="item in data.hosts.filter((x) => !x.config.archived)" :value="item.id">
                {{ item.config.name }} · {{ item.config.runtime }}
              </option>
            </select></label
          ><label>图标<input v-model="a.icon" maxlength="12" /></label>
        </div>
        <label>角色<input v-model="a.role" /></label
        ><label>系统提示词<textarea v-model="a.prompt" maxlength="4000" /></label>
        <div class="row">
          <label>模型<input v-model="a.model" placeholder="沿用主机默认模型" /></label
          ><label>模型版本<input v-model="a.revision" /></label>
        </div>
        <label v-if="data.hosts.find((x) => x.id === a.host_id)?.config.runtime === 'codex'"
          >临时目录根路径<input v-model="a.directory" placeholder="默认使用系统临时目录"
        /></label>
        <div class="row">
          <label
            >最长运行秒数<input
              type="number"
              v-model.number="a.seconds"
              min="1"
              max="86400"
              required /></label
          ><label
            >调用上限<input type="number" v-model.number="a.calls" min="1" max="10000" required
          /></label>
        </div>
        <p>权限为纯文本，工具已禁用。每次调用使用独立上下文。</p>
      </template>
      <template v-else>
        <div class="row">
          <label
            >主机调用并发<input
              type="number"
              min="1"
              max="500"
              placeholder="沿用默认值"
              v-model.number="h.call_capacity"
          /></label>
          <label
            >账号池调用并发<input
              type="number"
              min="1"
              max="500"
              placeholder="沿用主机限制"
              v-model.number="h.pool_capacity"
          /></label>
        </div>
        <label
          >共享账号池名称<input
            pattern="[A-Za-z0-9_.\-]{0,64}"
            v-model.trim="h.pool"
            placeholder="同一账号在多机上使用时填写相同名称"
        /></label>
        <small>每次生成、评分和改写都占一个名额。默认 Codex 主机还受服务端并发上限约束。</small>
        <label
          >连接方式<select :disabled="env" v-model="h.transport">
            <option value="worker">Worker · WebSocket · Codex</option>
            <option value="ssh">SSH · Codex</option>
            <option value="http">HTTP · Chat Completions</option>
          </select></label
        >
        <div class="row" v-if="h.transport === 'ssh'">
          <label>地址<input :disabled="env" required v-model="h.address" /></label
          ><label
            >端口<input :disabled="env" type="number" v-model.number="h.port" min="1" max="65535"
          /></label>
        </div>
        <label
          >服务端配置引用<input
            :disabled="env"
            v-model.trim="h.reference"
            pattern="[A-Z][A-Z0-9_]{0,31}"
            placeholder="例如 EAST"
            required
        /></label>
        <p>
          {{
            env
              ? '连接参数由 .env 管理。'
              : '请在服务端配置 LUMINE_RESOURCE_' +
                (h.reference || '名称') +
                '_' +
                (h.transport === 'worker'
                  ? 'TOKEN'
                  : h.transport === 'ssh'
                    ? 'HOST_KEY 等 SSH 参数'
                    : 'API_KEY 等 API 参数') +
                '。此处只填引用名称。'
          }}
        </p>
      </template>
      <label
        >资源授权<select v-model="access">
          <option value="admin">管理员专用</option>
          <option value="some">指定用户</option>
          <option value="all">全体共享</option>
        </select></label
      >
      <div v-if="access === 'some'">
        <label
          class="grant-option"
          v-for="member in members.filter((m) => m.role !== 'admin')"
          :key="member.id"
        >
          <input type="checkbox" :value="member.id" v-model="form.users" />{{ member.username }} ·
          {{ member.email }}
        </label>
        <small>普通用户需要同时获得主机与 Agent 授权。管理员默认可用。</small>
      </div>
      <label>标签<input v-model="keywords" placeholder="用逗号分隔" /></label
      ><label>描述<textarea v-model="form.description" maxlength="500" /></label>
      <p class="error" v-if="error">{{ error }}</p>
      <button class="btn primary" :disabled="busy">保存</button>
    </form>
  </dialog>
</template>
