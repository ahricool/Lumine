<script setup lang="ts">
import { computed, ref, onMounted } from 'vue'
import { Plus, Server, Bot, Copy, Pencil, Activity, X } from 'lucide-vue-next'
import DirectoryEditor from './chat/DirectoryEditor.vue'
import type { Directory } from './chat/types'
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
const emit = defineEmits<{
  directory: [Directory]
  refresh: []
  filter: [number, boolean, string]
  open: [string]
}>()
const directoryEditor = ref<InstanceType<typeof DirectoryEditor>>()
const admin = account.value?.role === 'admin'
const members = ref<Member[]>([])
const dirs = ref<Directory[]>()
async function showDirectories(event: Event) {
  if (!(event.target as HTMLDetailsElement).open) return
  dirs.value = undefined
  try {
    dirs.value = (await request('/directories')).directories
  } catch (e) {
    error.value = (e as Error).message
  }
}
function saved(d: Directory) {
  if (d.archived) dirs.value = dirs.value?.filter((item) => item.id !== d.id)
  else emit('directory', d)
}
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
const deploymentStates = {
  queued: '排队部署',
  deploying: '正在部署',
  connecting: '等待回连',
  ready: '已部署',
  failed: '部署失败',
}
const managed = ref(true)
const sshPassword = ref('')
const defaults = () => ({
  username: 'root',
  origin: (location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host,
  codex_path: '~/.local/bin/codex',
  host_key: '',
})
const setup = ref(defaults())
const fingerprint = ref('')
const automatic = computed(() => !p.agents && h.value.transport === 'worker' && managed.value)
function resetKey() {
  setup.value.host_key = fingerprint.value = ''
}
function inspectKey() {
  const { address, port } = h.value
  const config = setup.value
  perform(async () => {
    const result = await request('/hosts/ssh-key', { address, port })
    if (h.value.address !== address || h.value.port !== port || config !== setup.value) return
    setup.value.host_key = result.host_key
    fingerprint.value = result.fingerprint
  })
}
function deploy(host: Host) {
  const target = host.deployment!.target
  if (
    !window.confirm('将 ' + host.config.name + ' 的 Worker 部署到 ' + target.slice(0, 10) + '，并重启进程？')
  )
    return
  perform(async () => {
    await request('/hosts/' + host.id + '/deploy', { target })
    message.value = host.config.name + ' · 已加入部署队列'
  })
}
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
  const deployment = old?.deployment
  managed.value = !id || !!deployment
  sshPassword.value = ''
  fingerprint.value = deployment?.fingerprint || ''
  setup.value = deployment
    ? {
        username: deployment.username,
        origin: deployment.origin,
        codex_path: deployment.codex_path,
        host_key: deployment.host_key,
      }
    : defaults()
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
function save(config: HostConfig | Spec, id?: number, withDeployment = false) {
  perform(async () => {
    const body = withDeployment
      ? {
          ...config,
          reference: id ? h.value.reference : undefined,
          deployment: { ...setup.value, password: sshPassword.value || undefined },
        }
      : config
    const result = await request('/' + (p.agents ? 'agents' : 'hosts') + (id ? '?key=' + id : ''), body)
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
  if (automatic.value && !setup.value.host_key) {
    error.value = '请先读取并核对 SSH 主机指纹'
    return
  }
  save(form.value, editing.value, automatic.value)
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
    <DirectoryEditor v-if="admin" ref="directoryEditor" :data="data" @saved="saved" />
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
        <p v-if="x.config.transport !== 'worker'">仅支持纯文本。项目会话需要 Codex Worker。</p>
        <div v-else-if="!archived" class="row">
          <button v-if="admin" class="link" @click="directoryEditor?.show(x.id)">
            <Plus :size="15" />添加目录
          </button>
          <small v-if="x.online && !x.health.projects" class="negative">项目会话需要升级 Worker。</small>
          <small v-else-if="x.health.projects">支持项目会话</small>
        </div>
        <details v-if="admin && !archived && x.config.transport === 'worker'" @toggle="showDirectories">
          <summary>管理工作目录</summary>
          <p v-if="!dirs">正在读取目录…</p>
          <p v-else-if="!dirs.some((d) => d.host_id === x.id)">暂无活动目录，请添加已有项目路径。</p>
          <div v-for="d in dirs?.filter((d) => d.host_id === x.id)" :key="d.id">
            <p>{{ d.alias }} {{ d.path }}</p>
            <button class="link" @click="directoryEditor?.show(x.id, d)">
              <Pencil :size="15" />编辑目录
            </button>
          </div>
        </details>
        <div v-if="admin && x.deployment" class="resource">
          <div class="row">
            <b>{{ deploymentStates[x.deployment.state] }}</b>
            <span class="badge" v-if="x.deployment.outdated">有更新</span>
            <button
              class="push"
              v-if="!archived && x.config.enabled"
              :disabled="busy || x.deploying || !!x.used || !!x.held || !x.deployment.target"
              @click="deploy(x)"
            >
              {{
                x.deployment.outdated
                  ? '更新 Worker'
                  : x.deployment.state === 'failed'
                    ? '重试部署'
                    : '重新部署'
              }}
            </button>
          </div>
          <small
            >Worker {{ x.deployment.current?.slice(0, 10) || '—' }} · 后端
            {{ x.deployment.target.slice(0, 10) || '版本未知' }}</small
          >
          <p v-if="x.deployment.outdated && !x.deploying">
            版本不一致，请手动更新至后端对应的提交（Worker {{ x.deployment.expected_version }}）。
          </p>
          <p v-if="x.online && !data.agents.some((a) => a.host_id === x.id && !a.config.archived)">
            请在 Agent 管理中为这台主机添加 Agent。
          </p>
          <p v-if="x.deployment.error" class="negative">{{ x.deployment.error }}</p>
          <p v-if="x.used || x.held">运行和待核对调用结束后可部署。</p>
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
  <dialog ref="dialog" @close="sshPassword = ''">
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
        <p>独立任务仅处理文本。项目会话需在工作台中绑定目录并单独授权。</p>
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
        <small>每次生成、评分和改写都占一个名额。</small>
        <label
          >连接方式<select :disabled="env || (!!editing && managed)" v-model="h.transport">
            <option value="worker">Worker · WebSocket · Codex</option>
            <option value="ssh">SSH · Codex</option>
            <option value="http">HTTP · Chat Completions</option>
          </select></label
        >
        <label v-if="h.transport === 'worker' && !editing"
          >部署方式<select aria-label="部署方式" v-model="managed">
            <option :value="true">纳管 · 保存后部署</option>
            <option :value="false">自行部署 · 令牌接入</option>
          </select></label
        >
        <template v-if="automatic">
          <small
            >主机自身也需添加。SSH 仅用于部署，任务通过 WebSocket 执行。版本变化后由管理员手动更新。</small
          >
          <div class="row">
            <label
              >SSH 地址<input
                v-model.trim="h.address"
                :disabled="!!editing"
                required
                @input="resetKey"
                placeholder="容器可访问的地址"
            /></label>
            <label
              >SSH 端口<input
                v-model.number="h.port"
                type="number"
                min="1"
                max="65535"
                :disabled="!!editing"
                required
                @input="resetKey"
            /></label>
          </div>
          <div class="row fingerprint">
            <button class="link" type="button" :disabled="busy || !h.address" @click="inspectKey">
              读取主机指纹
            </button>
            <small style="overflow-wrap: anywhere">{{
              fingerprint || '请与设备的 SSH 指纹核对后保存'
            }}</small>
          </div>
          <div class="row">
            <label
              >SSH 账号<input :disabled="!!editing" v-model.trim="setup.username" autocomplete="off" required
            /></label>
            <label
              >SSH 密码<input
                v-model="sshPassword"
                type="password"
                autocomplete="new-password"
                :required="!editing"
                :placeholder="editing ? '留空保留原密码' : '加密保存到数据库'"
            /></label>
          </div>
          <label
            >Worker 回连地址<input v-model.trim="setup.origin" required placeholder="wss://lumine.ahri.cool"
          /></label>
          <p v-if="error && !setup.host_key" class="error">{{ error }}</p>
          <small>填写执行机可访问的 WebSocket 服务地址，无需路径。仅回环地址支持 ws。</small>
          <label>Codex 路径<input v-model.trim="setup.codex_path" required /></label>
          <small v-if="editing">保存配置后，点击主机卡片上的部署或更新按钮使配置生效。</small>
        </template>
        <div class="row" v-if="h.transport === 'ssh'">
          <label>地址<input :disabled="env" required v-model="h.address" /></label
          ><label
            >端口<input :disabled="env" type="number" v-model.number="h.port" min="1" max="65535"
          /></label>
        </div>
        <label v-if="!automatic"
          >服务端配置引用<input
            :disabled="env"
            v-model.trim="h.reference"
            pattern="[A-Z][A-Z0-9_]{0,31}"
            placeholder="例如 EAST"
            required
        /></label>
        <p v-if="!automatic">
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
      <p class="error" v-if="error && (!automatic || setup.host_key)">{{ error }}</p>
      <button class="btn primary" :disabled="busy">
        {{ automatic && !editing ? '保存并部署' : '保存' }}
      </button>
    </form>
  </dialog>
</template>
