<script setup lang="ts">
import AppSelect from './ui/AppSelect.vue'
import { ref, computed } from 'vue'
import { X, Play } from 'lucide-vue-next'
import { request } from './account'
import { type Overview, tags, strategies } from './platform'
const p = defineProps<{ data: Overview }>()
const emit = defineEmits<{ created: [string, string?] }>()
const modal = ref<HTMLDialogElement>()
const defaults = () => ({
  title: '',
  goal: '',
  criteria: '',
  mode: 'direct',
  priority: 0,
  seconds: 3600,
  call_limit: 200,
  host_id: null as number | null,
  agent_id: null as number | null,
  workspace_id: null as number | null,
  strategy: p.data.settings.strategy,
  model_filter: '',
  budget: 7,
  max_chars: null as number | null,
  runtime: null as string | null,
})
const f = ref(defaults()),
  keywords = ref(''),
  labels = ref(''),
  rounds = ref(1),
  busy = ref(false),
  error = ref('')
const candidates = computed(() =>
  p.data.agents.filter((a) => !a.config.archived && (!f.value.host_id || a.host_id === f.value.host_id)),
)
function show(rsi = false) {
  error.value = ''
  f.value = defaults()
  labels.value = keywords.value = ''
  rounds.value = 1
  if (rsi) f.value.mode = 'rsi'
  modal.value?.showModal()
}
async function create(start: boolean) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    const task = await request('/tasks', {
      ...f.value,
      max_chars: (f.value.mode === 'rsi' && Number(f.value.max_chars)) || null,
      tags: tags(labels.value),
      required: f.value.mode === 'rsi' ? tags(keywords.value) : [],
    })
    modal.value?.close()
    try {
      if (start) await request('/tasks/' + task.id + '/run', { rounds: rounds.value })
    } catch (e) {
      emit('created', task.id, '任务已创建，启动失败。' + (e as Error).message)
      return
    }
    emit('created', task.id)
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    busy.value = false
  }
}
defineExpose({ show })
</script>
<template>
  <dialog ref="modal" class="editor">
    <form
      class="pad"
      @submit.prevent="create(($event as SubmitEvent).submitter?.getAttribute('name') !== 'draft')"
    >
      <div class="row">
        <h2>新建任务</h2>
        <button class="push" type="button" aria-label="关闭" @click="modal?.close()"><X /></button>
      </div>
      <div class="row">
        <label
          >任务名称<input
            required
            maxlength="60"
            v-model.trim="f.title"
            placeholder="为任务起一个名字" /></label
        ><label
          >执行模式<AppSelect
            v-model="f.mode"
            label="执行模式"
            :options="[
              { value: 'direct', label: '直接执行' },
              { value: 'rsi', label: 'RSI 探索与评估' },
            ]"
        /></label>
      </div>
      <label
        >任务目标<textarea
          rows="3"
          required
          maxlength="4000"
          v-model.trim="f.goal"
          placeholder="描述要完成的目标、背景和输入"
        />
      </label>
      <label
        >验收标准<textarea
          rows="2"
          required
          maxlength="1000"
          v-model.trim="f.criteria"
          placeholder="如何判断成果是否符合要求？"
        />
      </label>

      <div class="row">
        <label
          >主机<AppSelect
            v-model="f.host_id"
            @change="f.agent_id = null"
            label="主机"
            :options="[
              { value: null, label: '自动选择主机' },
              ...data.hosts
                .filter((h) => !h.config.archived)
                .map((h) => ({ value: h.id, label: h.config.name + ' · ' + (h.online ? '在线' : '离线') })),
            ]"
        /></label>
        <label
          >Agent<AppSelect
            v-model="f.agent_id"
            label="Agent"
            :options="[
              { value: null, label: '自动选择 Agent' },
              ...candidates.map((a) => ({
                value: a.id,
                label:
                  a.config.name +
                  ' · ' +
                  data.hosts.find((h) => h.id === a.host_id)?.config.name +
                  ' · ' +
                  a.status,
              })),
            ]"
        /></label>
      </div>
      <div class="row">
        <label
          >分配策略<AppSelect
            v-model="f.strategy"
            label="分配策略"
            :options="Object.entries(strategies).map(([value, label]) => ({ value, label }))"
        /></label>
        <label
          >工作空间<AppSelect
            v-model="f.workspace_id"
            label="工作空间"
            :options="[
              { value: null, label: '独立临时空间' },
              ...data.spaces.map((s) => ({ value: s.id, label: s.project + ' / ' + s.name })),
            ]"
        /></label>
      </div>
      <div class="row">
        <label>优先级<input type="number" required min="-10" max="10" v-model.number="f.priority" /></label
        ><label
          >时间预算（秒）<input
            type="number"
            required
            min="1"
            max="86400"
            v-model.number="f.seconds" /></label
        ><label
          >调用预算<input type="number" required min="1" max="10000" v-model.number="f.call_limit"
        /></label>
      </div>
      <template v-if="f.mode === 'rsi'">
        <div class="row">
          <label
            >每轮探索节点<AppSelect
              v-model="f.budget"
              label="每轮探索节点"
              :options="
                Array.from({ length: 7 }, (_, i) => ({ value: i + 3, label: String(i + 3) }))
              " /></label
          ><label
            >运行轮数<AppSelect
              v-model="rounds"
              label="运行轮数"
              :options="Array.from({ length: 10 }, (_, i) => ({ value: i + 1, label: String(i + 1) }))"
          /></label>
        </div>
        <div class="row">
          <label>必含关键词<input v-model="keywords" placeholder="用逗号分隔" /></label
          ><label
            >字符上限<input type="number" v-model="f.max_chars" min="1" max="4000" placeholder="不限"
          /></label>
        </div>
        <p>本次探索最多调用 {{ (f.budget * 2 + 2) * rounds }} 次。达到调用上限时停止。</p>
      </template>
      <details>
        <summary>匹配条件与标签</summary>
        <div class="row">
          <label
            >Runtime<AppSelect
              v-model="f.runtime"
              label="Runtime"
              :options="[
                { value: null, label: '不限' },
                { value: 'codex', label: 'Codex' },
                { value: 'agy', label: 'Antigravity (agy)' },
                { value: 'claude', label: 'Claude Code' },
                { value: 'api', label: '外部 API' },
              ]" /></label
          ><label>模型名称<input v-model="f.model_filter" placeholder="不限" /></label>
        </div>
        <label>标签<input v-model="labels" placeholder="全部匹配，用逗号分隔" /></label>
      </details>
      <p v-if="error" class="error">{{ error }}</p>
      <div class="row">
        <button class="btn primary" style="width: auto; flex: 1" :disabled="busy">
          <Play :size="15" />创建并运行</button
        ><button name="draft" class="btn" :disabled="busy">仅创建</button>
      </div>
    </form>
  </dialog>
</template>
