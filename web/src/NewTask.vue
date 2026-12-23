<script setup lang="ts">
import { ref, computed } from 'vue'
import { X, Play } from 'lucide-vue-next'
import { clientId, type Chat, type ChatMessage } from './chat/types'
import { request } from './account'
import { type Overview, tags, strategies } from './platform'
const p = defineProps<{ data: Overview }>()
const emit = defineEmits<{ created: [string, string?]; linked: [number] }>()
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
const context = ref<{ chat: Chat; messages: ChatMessage[]; client_id: string }>()
const selected = ref<number[]>([])
const contextSize = computed(
  () =>
    context.value?.messages.reduce(
      (total, m) => total + (selected.value.includes(m.id) ? Array.from(m.content).length : 0),
      0,
    ) ?? 0,
)
function show(rsi = false, chat?: Chat, messages: ChatMessage[] = []) {
  error.value = ''
  f.value = defaults()
  labels.value = keywords.value = ''
  rounds.value = 1
  if (rsi) f.value.mode = 'rsi'
  const options = messages
    .filter((m) => m.content && (m.role === 'user' || m.state === 'completed'))
    .map((m) => ({ ...m }))
  context.value = chat ? { chat, messages: options, client_id: clientId() } : undefined
  selected.value = []
  if (chat) {
    f.value.goal =
      options
        .filter((m) => m.role === 'user')
        .at(-1)
        ?.content.slice(0, 4000) ?? ''
    f.value.criteria = '依据选定对话和项目内容给出具体可行的方案，列出依据和待验证项。'
    let length = 0
    for (const m of options.slice(-6).reverse()) {
      length += Array.from(m.content).length
      if (length > 48000) break
      selected.value.unshift(m.id)
    }
  }
  modal.value?.showModal()
}
async function create(start: boolean) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    if (context.value) {
      const { chat, client_id, messages } = context.value
      const { goal, criteria, budget, max_chars } = f.value
      await request('/sessions/' + chat.id + '/rsi', {
        client_id,
        goal,
        criteria,
        budget,
        max_chars: max_chars || null,
        rounds: rounds.value,
        required: tags(keywords.value),
        message_ids: messages.filter((m) => selected.value.includes(m.id)).map((m) => m.id),
      })
      modal.value?.close()
      emit('linked', chat.id)
      return
    }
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
        <h2>{{ context ? '从会话启动 RSI' : '新建任务' }}</h2>
        <button class="push" type="button" aria-label="关闭" @click="modal?.close()"><X /></button>
      </div>
      <template v-if="context">
        <p>{{ context.chat.host_name }} · {{ context.chat.agent_name }} · {{ context.chat.path }}</p>
        <p>仅使用所选消息快照，不读写项目。需要文件内容请先在对话中读取。提交后目标和背景固定。</p>
        <details>
          <summary>对话背景 · 已选 {{ selected.length }} 条，{{ contextSize }} 字符</summary>
          <p v-if="!context.messages.length">当前没有可选消息，请直接填写目标。</p>
          <div class="choices">
            <label v-for="m in context.messages" :key="m.id"
              ><input type="checkbox" v-model="selected" :value="m.id" />
              <span
                >{{ m.role === 'user' ? '我' : context.chat.agent_name }} · {{ m.content.slice(0, 200)
                }}{{ m.content.length > 200 ? '…' : '' }}</span
              ></label
            >
          </div>
        </details>
        <p v-if="selected.length > 50 || contextSize > 48000" class="negative">
          最多选择 50 条消息，共 48000 字符。
        </p>
      </template>
      <div v-else class="row">
        <label
          >任务名称<input
            required
            maxlength="60"
            v-model.trim="f.title"
            placeholder="为任务起一个名字" /></label
        ><label
          >执行模式<select v-model="f.mode">
            <option value="direct">直接执行</option>
            <option value="rsi">RSI 探索与评估</option>
          </select></label
        >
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
      <template v-if="!context">
        <div class="row">
          <label
            >主机<select v-model="f.host_id" @change="f.agent_id = null">
              <option :value="null">自动选择主机</option>
              <option v-for="h in data.hosts.filter((h) => !h.config.archived)" :value="h.id">
                {{ h.config.name }} · {{ h.online ? '在线' : '离线' }}
              </option>
            </select></label
          >
          <label
            >Agent<select v-model="f.agent_id">
              <option :value="null">自动选择 Agent</option>
              <option v-for="a in candidates" :value="a.id">
                {{ a.config.name }} · {{ data.hosts.find((h) => h.id === a.host_id)?.config.name }} · {{ a.status }}
              </option>
            </select></label
          >
        </div>
        <div class="row">
          <label
            >分配策略<select v-model="f.strategy">
              <option v-for="(label, key) in strategies" :value="key">{{ label }}</option>
            </select></label
          >
          <label
            >工作空间<select v-model="f.workspace_id">
              <option :value="null">独立临时空间</option>
              <option v-for="s in data.spaces" :value="s.id">{{ s.project }} / {{ s.name }}</option>
            </select></label
          >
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
      </template>
      <template v-if="f.mode === 'rsi'">
        <div class="row">
          <label
            >每轮探索节点<select v-model.number="f.budget">
              <option v-for="i in 7" :value="i + 2">{{ i + 2 }}</option>
            </select></label
          ><label
            >运行轮数<select v-model.number="rounds">
              <option v-for="i in 10" :value="i">{{ i }}</option>
            </select></label
          >
        </div>
        <div class="row">
          <label>必含关键词<input v-model="keywords" placeholder="用逗号分隔" /></label
          ><label
            >字符上限<input type="number" v-model="f.max_chars" min="1" max="4000" placeholder="不限"
          /></label>
        </div>
        <p>本次探索最多调用 {{ (f.budget * 2 + 2) * rounds }} 次。达到调用上限时停止。</p>
      </template>
      <details v-if="!context">
        <summary>匹配条件与标签</summary>
        <div class="row">
          <label
            >Runtime<select v-model="f.runtime">
              <option :value="null">不限</option>
              <option value="codex">Codex</option>
              <option value="agy">Antigravity (agy)</option>
              <option value="claude">Claude Code</option>
              <option value="api">外部 API</option>
            </select></label
          ><label>模型名称<input v-model="f.model_filter" placeholder="不限" /></label>
        </div>
        <label>标签<input v-model="labels" placeholder="全部匹配，用逗号分隔" /></label>
      </details>
      <p v-if="error" class="error">{{ error }}</p>
      <div class="row">
        <button
          class="btn primary"
          style="width: auto; flex: 1"
          :disabled="busy || (!!context && (selected.length > 50 || contextSize > 48000))"
        >
          <Play :size="15" />创建并运行</button
        ><button v-if="!context" name="draft" class="btn" :disabled="busy">仅创建</button>
      </div>
    </form>
  </dialog>
</template>
<style scoped>
.choices {
  max-height: 24dvh;
  overflow-y: auto;
}
.choices label {
  display: flex;
  align-items: baseline;
  gap: 7px;
  color: var(--body);
}
.choices input {
  width: auto;
  flex: none;
}
</style>
