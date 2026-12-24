<script setup lang="ts">
import AppSelect from './ui/AppSelect.vue'
import { ref, computed, onMounted, watch } from 'vue'
import { ChevronLeft, RefreshCw } from 'lucide-vue-next'
import { account, request } from './account'
import { type Overview, type Member, type Config, type Audit, when, fmt } from './platform'
defineProps<{ data: Overview }>()
const emit = defineEmits<{ back: []; refresh: [] }>()
const members = ref<Member[]>([]),
  selected = ref(0),
  audit = ref<Audit[]>([]),
  more = ref(false)
const user = computed(() => members.value.find((u) => u.id === selected.value))
const edit = ref({ role: 'user', enabled: true, quota: 1 })
const busy = ref(false),
  error = ref(''),
  note = ref('')
function pick() {
  if (user.value) {
    const { role, enabled, quota } = user.value
    edit.value = { role, enabled, quota }
  }
  note.value = ''
}
function has(c: Config) {
  return !!user.value && (user.value.role === 'admin' || c.shared || c.users.includes(selected.value))
}
const name = (id: number) => members.value.find((u) => u.id === id)?.username || '#' + id
function scope(config?: Partial<Config & Member>) {
  if (!config) return '—'
  if (config.role)
    return (
      (config.role === 'admin' ? '管理员' : '普通用户') +
      ' · ' +
      (config.enabled ? '启用' : '停用') +
      ' · 配额 ' +
      config.quota
    )
  if (config.shared != null)
    return (
      (config.name || '') +
      ' · ' +
      (config.shared ? '共享' : config.users?.map(name).join('、') || '管理员专用')
    )
  return '—'
}
async function perform(action?: string, payload?: object, older = false) {
  if (busy.value) return
  error.value = note.value = ''
  busy.value = true
  try {
    if (action) await request(action, payload)
    const data = await request('/users' + (older ? '?before=' + audit.value.at(-1)?.id : ''))
    if (!older) {
      members.value = data.users
      if (!user.value) selected.value = members.value[0]?.id ?? 0
      pick()
    }
    audit.value = older ? [...audit.value, ...data.audit] : data.audit
    more.value = data.audit.length === 50
    if (action) {
      emit('refresh')
      note.value = '变更已保存'
    }
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    busy.value = false
  }
}
function grant(resource: string, key: number, allowed: boolean) {
  perform('/users/' + selected.value + '/access', { resource, key, allowed })
}
watch(selected, pick)
onMounted(() => perform())
</script>
<template>
  <button class="link" @click="emit('back')"><ChevronLeft :size="16" />系统设置</button>
  <div class="row section">
    <h1>用户与权限</h1>
    <button class="link push" :disabled="busy" @click="perform()"><RefreshCw :size="15" />刷新</button>
  </div>
  <p v-if="error" class="error">{{ error }}</p>
  <p v-if="note" class="notice panel" role="status">{{ note }}</p>
  <div v-if="user" class="columns">
    <div class="panel pad">
      <label
        >选择用户<AppSelect
          v-model="selected"
          :disabled="busy"
          label="选择用户"
          :options="
            members.map((u) => ({
              value: u.id,
              label: u.username + ' · ' + u.email + (u.enabled ? '' : ' · 已停用'),
            }))
          "
      /></label>
      <div class="facts section">
        <span
          >运行中 Run<b>{{ user.running }} / {{ user.quota }}</b></span
        >
        <span
          >在途调用<b>{{ user.active }}</b></span
        >
        <span
          >累计调用<b>{{ fmt(user.calls) }}</b></span
        >
      </div>
      <form @submit.prevent="perform('/users/' + selected, edit)">
        <label
          >账号角色<AppSelect
            :disabled="selected === account?.uid"
            v-model="edit.role"
            label="账号角色"
            :options="[
              { value: 'admin', label: '管理员' },
              { value: 'user', label: '普通用户' },
            ]"
        /></label>
        <label
          >账号状态<AppSelect
            :disabled="selected === account?.uid"
            v-model="edit.enabled"
            label="账号状态"
            :options="[
              { value: true, label: '启用' },
              { value: false, label: '停用' },
            ]"
        /></label>
        <label
          >并发 Run 配额<input type="number" v-model.number="edit.quota" required min="0" max="500"
        /></label>
        <p>配额为零时保留队列。停用或变更角色后，原会话失效。管理员仅能查看自己的任务内容。</p>
        <button class="btn primary" :disabled="busy">保存账号</button>
      </form>
    </div>
    <article class="panel pad">
      <h2>资源授权</h2>
      <p>
        普通用户可读写已授权主机的工作目录。撤权后停止新分配，已领取的 Run
        继续至结束。共享状态在资源编辑中调整。
      </p>
      <p v-if="!user.enabled" class="negative">账号已停用，所有资源暂不可用。</p>
      <div class="row event" v-for="x in data.hosts.filter((x) => !x.config.archived)" :key="x.id">
        <strong>{{ x.config.name }}</strong>
        <small>{{ x.config.shared ? '共享' : x.config.users.length ? '指定用户' : '管理员专用' }}</small>
        <span v-if="!user.enabled || !x.config.enabled">已停用</span>
        <span v-else-if="!has(x.config)">未授权</span>
        <span v-else class="accent">已授权</span>
        <button
          class="link push"
          v-if="user.role === 'user' && !x.config.shared"
          :disabled="busy"
          @click="grant('hosts', x.id, !has(x.config))"
        >
          {{ has(x.config) ? '撤销' : '授权' }}
        </button>
      </div>
    </article>
  </div>
  <article class="panel pad section">
    <h2>授权与配置审计</h2>
    <div v-for="l in audit" class="event" :key="l.id">
      <small>{{ when(l.at) }} · {{ name(l.actor) }}</small>
      <p>
        {{ l.action }} {{ l.target ? '#' + l.target : '' }}　{{ scope(l.details?.before) }} →
        {{ scope(l.details?.after) }}
      </p>
    </div>
    <button v-if="more" class="link" :disabled="busy" @click="perform(undefined, undefined, true)">
      更早记录
    </button>
    <p v-if="!audit.length">暂无记录</p>
  </article>
</template>
