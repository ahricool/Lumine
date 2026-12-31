<script setup lang="ts">
import ConfirmDialog from '../ui/ConfirmDialog.vue'
import AppSelect from '../ui/AppSelect.vue'
import { computed, ref, watch } from 'vue'
import { Trash2, X } from 'lucide-vue-next'
import { request } from '../account'
import type { Overview } from '../platform'
import type { Directory, DirectoryInput } from './types'

const props = defineProps<{ data: Overview }>()
const emit = defineEmits<{ saved: [Directory]; removed: [number[]] }>()
const confirmation = ref<InstanceType<typeof ConfirmDialog>>()
const dialog = ref<HTMLDialogElement>()
const fields = ref<DirectoryInput>()
const original = ref<Directory>()
const saving = ref(false)
const error = ref('')
const hosts = computed(() =>
  props.data.hosts.filter((h) => h.config.transport === 'worker'),
)
const host = computed(() => hosts.value.find((h) => h.id === fields.value?.host_id))
const agents = computed(() =>
  props.data.agents.filter(
    (a) =>
      a.host_id === fields.value?.host_id &&
      ((a.engine && host.value?.health.engines?.[a.engine]) ||
        original.value?.agent_ids.includes(a.id)),
  ),
)
watch(
  () => fields.value?.host_id,
  () => {
    if (fields.value)
      fields.value.agent_ids = fields.value.agent_ids.filter((id) => agents.value.some((a) => a.id === id))
  },
)
function show(hostId?: number, dir?: Directory) {
  original.value = dir
  fields.value = {
    host_id: dir?.host_id ?? hosts.value.find((h) => h.id === hostId)?.id ?? hosts.value[0]?.id ?? 0,
    path: dir?.path || '',
    alias: dir?.alias || '',
    agent_ids: [...(dir?.agent_ids || [])],
  }
  error.value = ''
  dialog.value?.showModal()
}
defineExpose({ show })
async function remove() {
  const d = original.value
  if (!d || saving.value || !(await confirmation.value?.ask(
    '永久删除目录',
    '将从 Lumine 删除「' + host.value?.config.name + ' · ' + d.path +
      '」及所有用户在此目录下的任务、运行历史、会话缓存和模型偏好。此操作无法撤销。主机上的项目文件和原生会话会保留。',
  ))) return
  saving.value = true
  error.value = ''
  try {
    const result = await request('/directories/' + d.id, undefined, 'DELETE')
    dialog.value?.close()
    emit('removed', result.directories)
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    saving.value = false
  }
}
async function save() {
  const f = fields.value
  if (!f || saving.value) return
  if (!f.agent_ids.length && !original.value) {
    error.value = '请选择至少一个 Agent。'
    return
  }
  saving.value = true
  error.value = ''
  try {
    const result = await request(original.value ? '/directories/' + original.value.id : '/directories', f)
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
  <ConfirmDialog ref="confirmation" />
  <dialog ref="dialog" aria-labelledby="directory-heading" @cancel="saving && $event.preventDefault()">
    <form v-if="fields" class="pad" @submit.prevent="save">
      <div class="row">
        <h2 id="directory-heading">{{ original ? '编辑目录' : '添加目录' }}</h2>
        <button class="push" aria-label="关闭" type="button" :disabled="saving" @click="dialog?.close()">
          <X :size="17" />
        </button>
      </div>
      <label
        >所属主机<AppSelect
          v-model="fields.host_id"
          :disabled="!!original"
          required
          label="所属主机"
          :options="hosts.map((h) => ({ value: h.id, label: h.config.name }))"
      /></label>
      <p v-if="!host">请先在主机管理中添加 Worker。</p>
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
      <p v-if="!original">~ 和相对路径以所选主机的 Worker 账号主目录为起点，.. 表示上一级目录。</p>
      <p v-if="!original && host?.link">
        <template v-if="Number(host.link.version.split('.')[1]) >= 12">
          路径不存在时将自动创建目录。新登记的空目录允许 Agent 直接编辑文件。
        </template>
        <template v-else>当前 Worker 仅支持已有目录，自动创建需升级至 2.12.0。</template>
      </p>
      <label
        >目录别名<input v-model.trim="fields.alias" placeholder="可选，默认显示目录名" maxlength="80"
      /></label>
      <fieldset>
        <legend>选择 Agent（可多选）</legend>
        <p>有权限使用此目录和 Agent 的用户可查看并继续 Worker 账号下该目录的原生会话。</p>
        <p v-if="!agents.length">未检测到可用的 CLI，请检查主机上的 Codex、agy 或 Claude Code。</p>
        <p v-if="original && !fields.agent_ids.length" class="negative">
          解除全部绑定后，此目录的会话将无法继续运行。
        </p>
        <label v-for="a in agents" :key="a.id" class="check"
          ><input type="checkbox" v-model="fields.agent_ids" :value="a.id" :aria-label="a.config.name" />{{
            a.config.name
          }}
          <small>{{ host?.health.engines?.[a.engine || 'codex'] || '未检测到' }}</small></label
        >
      </fieldset>
      <p v-if="error" class="error">{{ error }}</p>
      <div class="row">
        <button v-if="original" type="button" class="btn negative" :disabled="saving" @click="remove">
          <Trash2 :size="15" />删除目录
        </button>
        <button class="btn primary" :disabled="saving || !host">{{ saving ? '处理中…' : '保存目录' }}</button>
      </div>
    </form>
  </dialog>
</template>
<style scoped>
.row .btn.primary {
  flex: 1 1 auto;
  width: auto;
}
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
  flex-shrink: 0;
  margin: 0;
}
</style>
