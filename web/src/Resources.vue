<script setup lang="ts">
import ConfirmDialog from './ui/ConfirmDialog.vue'
import AppSelect from './ui/AppSelect.vue'
import { computed, ref, onMounted } from 'vue'
import { Plus, Server, Pencil, Activity, Trash2, X } from 'lucide-vue-next'
import DirectoryEditor from './chat/DirectoryEditor.vue'
import type { Directory } from './chat/types'
import { account, request } from './account'
import {
  when,
  engineNames,
  nativeSessions,
  fmt,
  tags,
  type HostConfig,
  type Overview,
  type Host,
  type Member,
  type Config,
} from './platform'

const p = defineProps<{ data: Overview; target?: number }>()
const emit = defineEmits<{
  directory: [Directory]
  removed: [number[]]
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
function removed(ids: number[]) {
  dirs.value = dirs.value?.filter((item) => !ids.includes(item.id))
  emit('removed', ids)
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
  if (p.target) {
    const card = document.getElementById('host-' + p.target)
    card?.focus({ preventScroll: true })
    card?.scrollIntoView({ block: 'center' })
  }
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
  description: '',
  tags: [] as string[],
  shared: false,
  users: [] as number[],
  enabled: true,
})
const newHost = (): HostConfig => ({
  ...base(),
  runtime: 'codex',
  transport: 'worker',
  reference: '',
  address: '',
  port: 22,
  maintenance: false,
  accepting: true,
})
const h = ref(newHost())
const deploymentStates = {
  queued: '排队部署',
  deploying: '正在部署',
  connecting: '等待回连',
  ready: '已部署',
  failed: '部署失败',
  uninstall_queued: '等待卸载',
  uninstalling: '正在卸载',
  uninstall_failed: '卸载失败',
  uninstalled: '已卸载',
}
const managed = ref(true)
const sshPassword = ref('')
const defaults = () => ({
  username: 'root',
  origin: (location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host,
  codex_path: '',
  host_key: '',
})
const setup = ref(defaults())
const fingerprint = ref('')
const automatic = computed(() => h.value.transport === 'worker' && managed.value)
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
function removing(host: Host) {
  return ['uninstall_queued', 'uninstalling'].includes(host.deployment?.state ?? '')
}
function hostStatus(host: Host) {
  if (removing(host)) return '停用中'
  if (host.deployment?.state === 'uninstall_failed') return '卸载失败'
  if (!host.config.enabled) return '已停用'
  if (host.config.maintenance) return '维护中'
  if (!host.config.accepting) return '停止接单'
  return host.online ? '在线' : '离线'
}
function toggleLabel(host: Host) {
  if (removing(host)) return '卸载中'
  if (host.deployment?.state === 'uninstall_failed') return '重试卸载'
  if (host.config.enabled) return '停用'
  return host.deployment && !canDelete(host) ? '卸载 Worker' : '启用'
}
function canDelete(host: Host) {
  return !host.config.enabled && (!host.deployment || host.deployment.state === 'uninstalled')
}
async function removeHost(host: Host) {
  if (!(await confirmation.value?.ask(
    '永久删除主机',
    '将从 Lumine 删除「' + host.config.name + '」的配置、凭据、Agent 和目录，以及所有用户关联的任务、运行历史和会话缓存。曾在这台主机上执行的任务也会整项删除。此操作无法撤销，主机上的项目文件和原生会话会保留。',
  ))) return
  perform(async () => {
    const result = await request('/hosts/' + host.id, undefined, 'DELETE')
    removed(result.directories)
    message.value = '主机已删除'
  })
}
async function toggleHost(host: Host) {
  const { config, deployment } = host
  if (!deployment) {
    if (config.transport === 'worker' && config.enabled &&
      !(await confirmation.value?.ask('停用接入', config.name + ' 的 Worker 由你自行部署。停用只会断开连接，请在执行机上手动停止并卸载 Worker。'))) return
    save({ ...config, enabled: !config.enabled }, host.id)
    return
  }
  if (deployment.state === 'uninstalled') return deploy(host, true)
  if (!(await confirmation.value?.ask(
    '停用并卸载',
    '将停止 ' + config.name + ' 上的 Worker，删除 ' + deployment.username +
      ' 账号下的 ~/svr/Lumine_work 安装目录、日志和回连凭据。保留主机设置、项目和原生会话。重新启用需安装 Worker。',
  ))) return
  perform(async () => {
    await request('/hosts/' + host.id + '/disable', { updated_at: deployment.updated_at })
    message.value = config.name + ' · 已提交卸载，请在主机卡片查看结果'
  })
}
async function deploy(host: Host, reinstall = false) {
  const target = host.deployment!.target
  if (
    !(await confirmation.value?.ask(
      reinstall ? '启用并安装' : '部署并重启',
      reinstall
        ? '将启用 ' + host.config.name + '，使用已保存的 SSH 设置安装 Worker ' + target.slice(0, 10) + '。'
        : '将 ' + host.config.name + ' 的 Worker 部署到 ' + target.slice(0, 10) + '，并重启进程？',
    ))
  )
    return
  perform(async () => {
    await request('/hosts/' + host.id + '/deploy', { target, reinstall })
    message.value = host.config.name + ' · 已加入部署队列'
  })
}
const form = h
const keywords = ref(''),
  message = ref(''),
  error = ref(''),
  busy = ref(false)
function edit(id?: number) {
  editing.value = id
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
function save(config: HostConfig, id?: number, withDeployment = false) {
  perform(async () => {
    const body = withDeployment
      ? {
          ...config,
          reference: id ? h.value.reference : undefined,
          deployment: {
            ...setup.value,
            codex_path: setup.value.codex_path || undefined,
            password: sshPassword.value || undefined,
          },
        }
      : config
    const result = await request('/hosts' + (id ? '?key=' + id : ''), body)
    dialog.value?.close()
    message.value = '已保存 ' + config.name + ' · 主机 #' + result.id
  })
}
function submit() {
  if (access.value === 'some' && !form.value.users.length) {
    error.value = '请至少选择一位用户'
    return
  }
  form.value.shared = access.value === 'all'
  if (access.value !== 'some') form.value.users = []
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
const current = (id: number) => p.data.running.filter((r) => r.host_id === id)
const confirmation = ref<InstanceType<typeof ConfirmDialog>>()
</script>
<template>
  <ConfirmDialog ref="confirmation" />
  <div class="row section">
    <h1>主机管理</h1>
    <button class="btn primary push" v-if="admin" @click="edit()"><Plus :size="16" />新增主机</button>
  </div>
  <p v-if="message" class="panel notice" role="status">{{ message }}</p>
  <p v-if="error" class="error">{{ error }}</p>
  <DirectoryEditor v-if="admin" ref="directoryEditor" :data="data" @saved="emit('directory', $event)" @removed="removed" />
  <div class="cards">
    <article
      class="panel pad"
      :id="'host-' + x.id"
      tabindex="-1"
      v-for="x in data.hosts"
      :key="x.id"
    >
      <div class="row">
        <span class="icon blue"><Server :size="21" /></span>
        <h2>{{ x.config.name }}</h2>
        <span class="muted">#{{ x.id }}</span
        ><span class="badge push" :class="{ ok: x.online && x.config.enabled }"
          ><i />{{ hostStatus(x) }}</span>
      </div>
      <p>
        {{ x.config.transport.toUpperCase() }}
        <template v-if="x.config.transport !== 'worker'">
          · {{ x.config.runtime === 'api' ? 'Chat Completions' : 'Codex CLI' }} {{ x.health.version }}
        </template>
        · 当前运行 {{ x.used }}
      </p>
      <div class="row">
        <span v-for="tag in x.config.tags" class="badge">{{ tag }}</span>
      </div>
      <p>
        在途调用 {{ x.active }}
        <span v-if="x.held" class="negative"> · 待核对 {{ x.held }}</span>
      </p>
      <small v-if="admin">{{ scope(x.config) }}</small>
      <div class="resource" v-if="x.config.transport === 'worker'">
        <div v-if="x.online" class="row">
          <span v-for="(version, key) in x.health.engines" :key="key" class="badge">
            {{ engineNames[key] || key }} {{ version }}
          </span>
        </div>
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
      <p v-if="x.config.transport !== 'worker'">仅支持纯文本。项目会话需要 Worker。</p>
      <div v-else class="row">
        <button v-if="admin" class="link" @click="directoryEditor?.show(x.id)">
          <Plus :size="15" />添加目录
        </button>
        <small v-if="x.online && !nativeSessions(x)" class="negative"
          >原生会话需要手动升级到 Worker 2.4 或更高版本。</small
        >
        <small v-else-if="nativeSessions(x)">支持原生会话</small>
      </div>
      <details v-if="admin && x.config.transport === 'worker'" @toggle="showDirectories">
        <summary>管理工作目录</summary>
        <p v-if="!dirs">正在读取目录…</p>
        <p v-else-if="!dirs.some((d) => d.host_id === x.id)">暂无目录，请添加已有项目路径。</p>
        <div v-for="d in dirs?.filter((d) => d.host_id === x.id)" :key="d.id">
          <p>{{ d.alias }} {{ d.path }}</p>
          <button class="link" @click="directoryEditor?.show(x.id, d)"><Pencil :size="15" />编辑目录</button>
        </div>
      </details>
      <div v-if="admin && x.deployment" class="resource">
        <div class="row">
          <b v-if="!x.config.enabled && ['ready', 'failed'].includes(x.deployment.state)">未核实卸载状态</b>
          <b v-else>{{ deploymentStates[x.deployment.state] }}</b>
          <span class="badge" v-if="x.config.enabled && x.deployment.outdated">有更新</span>
          <button
            class="push"
            v-if="x.config.enabled"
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
        <p v-if="x.config.enabled && x.deployment.outdated && !x.deploying">
          版本不一致，请手动更新至后端对应的提交（Worker {{ x.deployment.expected_version }}）。
        </p>
        <p v-if="x.deployment.error" class="negative">{{ x.deployment.error }}</p>
        <p v-if="x.used || x.held || x.active">请先停止接单，等待运行结束并核对未知调用后再部署或卸载。</p>
        <p v-else-if="!canDelete(x) && !removing(x)">删除前需先停用主机并完成卸载。</p>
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
        <summary>主机详情</summary>
        <p>{{ x.config.description }}</p>
        <p v-if="x.config.transport === 'ssh'">{{ x.config.address }}:{{ x.config.port }}</p>
        <p v-if="x.config.transport === 'worker'">Worker 路径 /api/worker/{{ x.id }}</p>
        <p v-if="x.health.os">
          内存 {{ gb(x.health.memory_used) }} / {{ gb(x.health.memory) }} · 磁盘
          {{ gb(x.health.disk_used) }} / {{ gb(x.health.disk) }} · GPU
          {{ x.health.gpu?.length ? x.health.gpu : '未检测到' }}
        </p>
        <p>创建 {{ when(x.created_at) }} · 更新 {{ when(x.updated_at) }} · 采集 {{ when(x.checked_at) }}</p>
        <button class="link" @click="emit('filter', x.id, false, '')">查看任务</button>
      </details>
      <div class="row controls" v-if="admin">
        <button :disabled="busy || removing(x)" @click="edit(x.id)"><Pencil :size="14" />编辑</button>
        <button class="link" :disabled="busy || !x.config.enabled" @click="probe(x)"><Activity :size="15" />测试连接</button>
        <button
          :disabled="busy || removing(x) || x.deploying || !!x.used || !!x.held || !!x.active"
          @click="toggleHost(x)"
        >
          {{ toggleLabel(x) }}
        </button>
        <button :disabled="busy || removing(x)" @click="save({ ...x.config, maintenance: !x.config.maintenance }, x.id)">
          {{ x.config.maintenance ? '结束维护' : '维护' }}
        </button>
        <button :disabled="busy || removing(x)" @click="save({ ...x.config, accepting: !x.config.accepting }, x.id)">
          {{ x.config.accepting ? '停止接单' : '恢复接单' }}
        </button>
        <button class="negative" :disabled="busy || !canDelete(x)" @click="removeHost(x)">
          <Trash2 :size="14" />删除主机
        </button>
      </div>
    </article>
  </div>
  <p class="panel empty" v-if="!data.hosts.length">暂无主机</p>
  <dialog ref="dialog" class="editor" aria-labelledby="host-heading" @close="sshPassword = ''">
    <form class="pad" @submit.prevent="submit">
      <div class="row">
        <h2 id="host-heading">{{ editing ? '编辑' : '新增' }}主机</h2>
        <button class="push" type="button" aria-label="关闭" @click="dialog?.close()"><X /></button>
      </div>
      <label>名称<input v-model.trim="form.name" required maxlength="80" /></label>
      <div class="row connection">
        <label
          >连接方式<AppSelect
            :disabled="env || (!!editing && managed)"
            v-model="h.transport"
            label="连接方式"
            :options="[
              { value: 'worker', label: 'Worker · WebSocket' },
              { value: 'ssh', label: 'SSH · Codex' },
              { value: 'http', label: 'HTTP · Chat Completions' },
            ]"
        /></label>
        <label v-if="h.transport === 'worker' && !editing"
          >部署方式<AppSelect
            v-model="managed"
            label="部署方式"
            :options="[
              { value: true, label: '纳管 · 保存后部署' },
              { value: false, label: '自行部署 · 令牌接入' },
            ]"
        /></label>
      </div>
      <template v-if="automatic">
        <small>主机自身也需添加。SSH 用于部署和卸载，任务通过 WebSocket 执行。版本变化后由管理员手动更新。</small>
        <div class="row address">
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
          <small style="overflow-wrap: anywhere">{{ fingerprint || '请与设备的 SSH 指纹核对后保存' }}</small>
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
        <div class="row endpoints">
          <label
            >Worker 回连地址<input v-model.trim="setup.origin" required placeholder="wss://lumine.ahri.cool"
          /></label>
          <label>Codex 路径（可选）<input v-model.trim="setup.codex_path" placeholder="自动探测" /></label>
        </div>
        <p v-if="error && !setup.host_key" class="error">{{ error }}</p>
        <small>回连地址无需路径，仅回环地址支持 ws。自动探测 Codex、agy 和 Claude Code，安装其一即可。</small>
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
      <div class="row access">
        <label
          >资源授权<AppSelect
            v-model="access"
            label="资源授权"
            :options="[
              { value: 'admin', label: '管理员专用' },
              { value: 'some', label: '指定用户' },
              { value: 'all', label: '全体共享' },
            ]"
        /></label>
        <label>标签<input v-model="keywords" placeholder="用逗号分隔" /></label>
      </div>
      <div v-if="access === 'some'">
        <label
          class="grant-option"
          v-for="member in members.filter((m) => m.role !== 'admin')"
          :key="member.id"
        >
          <input type="checkbox" :value="member.id" v-model="form.users" />{{ member.username }} ·
          {{ member.email }}
        </label>
        <small>可使用这台主机的用户也可以读写其工作目录。</small>
      </div>
      <label>描述<textarea v-model="form.description" maxlength="500" /></label>
      <p class="error" v-if="error && (!automatic || setup.host_key)">{{ error }}</p>
      <button class="btn primary" :disabled="busy">
        {{ automatic && !editing ? '保存并部署' : '保存' }}
      </button>
    </form>
  </dialog>
</template>

<style scoped>
.address > label:first-child {
  flex: 2.5;
}
.endpoints > label:first-child {
  flex: 1.5;
}
.fingerprint {
  margin: 9px 0 0;
}
.fingerprint small {
  flex: 1 1 180px;
  line-height: 1.6;
}
@media (max-width: 540px) {
  .endpoints > label:first-child,
  .connection > label {
    flex: 1 1 100%;
  }
  .row:not(.controls) {
    row-gap: 0;
  }
}
.controls button {
  min-height: 34px;
}
.cards article:focus {
  outline: 2px solid var(--brand);
  outline-offset: 2px;
}
</style>
