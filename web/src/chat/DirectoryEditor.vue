<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { X } from 'lucide-vue-next'
import { request } from '../account'
import type { Member, Overview } from '../platform'
import type { Directory, DirectoryInput } from './types'

const props = defineProps<{ data: Overview }>()
const emit = defineEmits<{ saved: [Directory] }>()
const dialog = ref<HTMLDialogElement>()
const fields = ref<DirectoryInput>()
const original = ref<Directory>()
const members = ref<Member[]>([])
const saving = ref(false)
const error = ref('')
const access = ref('admin')
const hosts = computed(() =>
  props.data.hosts.filter((h) => h.config.transport === 'worker' && !h.config.archived),
)
const host = computed(() => hosts.value.find((h) => h.id === fields.value?.host_id))
const agents = computed(() =>
  props.data.agents.filter((a) => a.host_id === fields.value?.host_id && !a.config.archived),
)
watch(
  () => fields.value?.host_id,
  () => {
    if (fields.value)
      fields.value.agent_ids = fields.value.agent_ids.filter((id) => agents.value.some((a) => a.id === id))
  },
)
async function show(hostId?: number, dir?: Directory) {
  original.value = dir
  fields.value = {
    host_id: dir?.host_id ?? hosts.value.find((h) => h.id === hostId)?.id ?? hosts.value[0]?.id ?? 0,
    path: dir?.path || '',
    alias: dir?.alias || '',
    agent_ids: [...(dir?.agent_ids || [])],
    writable: dir?.writable ?? false,
    shared: dir?.shared ?? false,
    users: [...(dir?.users || [])],
    archived: dir?.archived ?? false,
  }
  access.value = dir?.shared ? 'all' : dir?.users?.length ? 'some' : 'admin'
  error.value = ''
  dialog.value?.showModal()
  try {
    members.value = (await request('/users')).users.filter((u: Member) => u.role === 'user')
  } catch (e) {
    error.value = (e as Error).message
  }
}
defineExpose({ show })
async function save() {
  const f = fields.value
  if (!f || saving.value) return
  if (!f.agent_ids.length && !original.value) {
    error.value = '请选择至少一个 Agent。'
    return
  }
  if (access.value === 'some' && !f.users.length) {
    error.value = '请选择至少一位用户。'
    return
  }
  saving.value = true
  error.value = ''
  try {
    const result = await request(original.value ? '/directories/' + original.value.id : '/directories', {
      ...f,
      shared: access.value === 'all',
      users: access.value === 'some' ? f.users : [],
    })
    dialog.value?.close()
    emit('saved', result)
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <dialog ref="dialog" aria-labelledby="directory-heading" @cancel="saving && $event.preventDefault()">
    <form v-if="fields" class="pad" @submit.prevent="save">
      <div class="row">
        <h2 id="directory-heading">{{ original ? '编辑目录' : '添加目录' }}</h2>
        <button class="push" aria-label="关闭" type="button" :disabled="saving" @click="dialog?.close()">
          <X :size="17" />
        </button>
      </div>
      <label
        >所属主机<select v-model="fields.host_id" :disabled="!!original" required>
          <option v-for="h in hosts" :key="h.id" :value="h.id">{{ h.config.name }}</option>
        </select></label
      >
      <p v-if="!host">请先在主机管理中添加 Codex Worker。</p>
      <p v-else-if="!host.online">Worker 离线，请在主机上线后校验目录。</p>
      <p v-else-if="!host.health.projects" class="negative">
        请在主机管理中升级 Worker，当前版本不支持项目目录。
      </p>
      <label
        >项目路径<input
          v-model.trim="fields.path"
          placeholder="例如 ~/code/Lumine 或 /srv/Lumine"
          :readonly="!!original"
          required
      /></label>
      <p v-if="!original">
        ~ 和相对路径以所选主机的 Worker 账号主目录为起点，.. 表示上一级目录。
      </p>
      <label
        >目录别名<input v-model.trim="fields.alias" placeholder="可选，默认显示目录名" maxlength="80"
      /></label>
      <fieldset>
        <legend>绑定 Agent</legend>
        <p v-if="!agents.length">请先在 Agent 管理中为这台主机添加 Agent。</p>
        <p v-if="original && !fields.agent_ids.length" class="negative">
          解除全部绑定后，此目录的会话将无法继续运行。
        </p>
        <label v-for="a in agents" :key="a.id" class="check"
          ><input type="checkbox" v-model="fields.agent_ids" :value="a.id" />{{ a.config.name }}</label
        >
      </fieldset>
      <label
        >目录授权<select v-model="access">
          <option value="admin">仅管理员</option>
          <option value="some">指定用户</option>
          <option value="all">全体共享</option>
        </select></label
      >
      <div v-if="access === 'some'">
        <p v-if="!members.length">暂无普通用户</p>
        <label v-for="user in members" :key="user.id" class="check"
          ><input type="checkbox" v-model="fields.users" :value="user.id" />{{ user.username }}</label
        >
      </div>
      <p>用户还需获得主机和 Agent 授权。请仅登记允许这些用户访问的项目。</p>
      <label class="check"><input type="checkbox" v-model="fields.writable" />允许项目写入</label>
      <p v-if="fields.writable" class="negative">授权用户可创建可写会话，在目录内修改文件并执行测试。</p>
      <label v-if="original" class="check"><input v-model="fields.archived" type="checkbox" />归档目录</label>
      <p v-if="original">归档仅停用平台记录，主机上的文件会保留。</p>
      <p v-if="error" class="error">{{ error }}</p>
      <button class="btn primary" :disabled="saving || !host">{{ saving ? '正在保存…' : '保存目录' }}</button>
    </form>
  </dialog>
</template>
<style scoped>
fieldset {
  border: 1px solid var(--line);
  border-radius: 8px;
  margin: 16px 0 0;
  padding: 8px 12px 12px;
}
legend {
  font-size: 13px;
}
.check {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin: 5px 12px 4px 0;
}
.check input {
  width: auto;
  margin: 0;
}
</style>
