<script setup lang="ts">
import ConfirmDialog from './ui/ConfirmDialog.vue'
import AppSelect from './ui/AppSelect.vue'
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { ChevronLeft, Play, Pause, Square, Trash2, History, Radio } from 'lucide-vue-next'
import { ApiError, request } from './account'
import { when, kind, fmt, type Activity, type Details, type Overview, type Run } from './platform'
import Rsi from './Rsi.vue'
import AgentRequest from './chat/AgentRequest.vue'

const actions: Record<string, string> = {
  paused: 'resume',
  waiting: 'confirm',
  interrupted: 'confirm',
  failed: 'retry',
  timeout: 'retry',
  cancelled: 'retry',
}
const buttons: Record<string, string> = {
  paused: '继续运行',
  waiting: '确认后重试',
  interrupted: '确认后重试',
  failed: '重试',
  timeout: '重试',
  cancelled: '重试',
  completed: '再次运行',
}
const operations: Record<string, string> = {
  direct: '直接执行',
  evaluate: '评估',
  propose: '探索',
  rewrite: '改写',
}
const p = defineProps<{ id: string; data: Overview; signal: number }>()
const emit = defineEmits<{ back: []; refresh: [] }>()
const task = ref<Details>(),
  runs = ref<Run[]>([]),
  events = ref<Activity[]>([]),
  selected = ref(0),
  busy = ref(false),
  error = ref(''),
  rounds = ref(1),
  clock = ref(Date.now()),
  rsi = ref(false)
const hasRuns = ref(false),
  hasEvents = ref(false)
const path = '/tasks/' + p.id
const active = computed(() => runs.value.find((r) => r.id === selected.value) ?? runs.value[0])
const elapsed = computed(() => {
  const r = active.value
  return r?.started_at
    ? Math.max(
        0,
        Math.round(((r.ended_at ? Date.parse(r.ended_at) : clock.value) - Date.parse(r.started_at)) / 1000),
      ) + ' 秒'
    : '—'
})
const space = computed(() => p.data.spaces.find((s) => s.id === task.value?.workspace_id))
let timer: number
const currentOnly = ref(false)
const timeline = computed(() =>
  currentOnly.value ? events.value.filter((e) => e.run_id === active.value?.id) : events.value,
)
const callStates: Record<string, string> = {
  legacy: '旧记录',
  reserved: '已预约，未发送',
  sent: '已发送',
  running: '执行中',
  received: '已收到，待保存',
  committed: '已提交检查点',
  cancelled: '未发送或已确认终止',
  failed: '明确失败',
  unknown: '结果未知，待核对',
  confirmed: '已核对并授权再次执行',
  abandoned: '已核对并放弃',
}
const uncertain = computed(() => task.value?.unresolved?.length)
// Page by key, including the last known Run so its final receipt replaces the stale copy.
async function pages<T extends { id: number }>(type: string, size: number, after: number, initial: boolean) {
  const changes: T[] = []
  let before = ''
  while (true) {
    const rows: T[] = await request(path + '/' + type + '?after=' + after + '&limit=' + size + before)
    changes.push(...rows)
    if (initial || rows.length < size) break
    before = '&before=' + rows.at(-1)!.id
  }
  return changes
}
function merge<T extends { id: number }>(old: T[], fresh: T[]) {
  return [...new Map([...old, ...fresh].map((x) => [x.id, x])).values()].sort((a, b) => b.id - a.id)
}
function showError(e: unknown) {
  if (e instanceof ApiError && e.status === 404) {
    // The task may have been removed by another client while disconnected.
    task.value = undefined
    runs.value = []
    events.value = []
  }
  error.value = (e as Error).message
}
let loadFailed = false
let refreshing = false,
  pending = false,
  paging = false
async function load() {
  if (refreshing) {
    pending = true
    return
  }
  refreshing = true
  try {
    do {
      pending = false
      const firstRuns = !runs.value.length,
        firstEvents = !events.value.length
      const [t, r, e] = await Promise.all([
        request(path + '?known_rounds=' + (task.value?.history?.length ?? -1)),
        pages<Run>('runs', 25, Math.max(0, (runs.value[0]?.id ?? 0) - 1), firstRuns),
        pages<Activity>('events', 50, events.value[0]?.id ?? 0, firstEvents),
      ])
      if (loadFailed) error.value = ''
      loadFailed = false
      task.value = { ...t, history: t.history ?? task.value?.history ?? [] }
      if (firstRuns) hasRuns.value = r.length === 25
      if (firstEvents) hasEvents.value = e.length === 50
      runs.value = merge(runs.value, r)
      events.value = merge(events.value, e)
    } while (pending)
  } catch (e) {
    loadFailed = true
    showError(e)
  } finally {
    refreshing = false
  }
}
async function older(type: 'runs' | 'events') {
  if (paging) return
  paging = true
  try {
    const before = (type === 'runs' ? runs : events).value.at(-1)?.id
    const result = await request(path + '/' + type + '?before=' + before)
    if (type === 'runs') {
      hasRuns.value = result.length === 25
      runs.value = merge(result as Run[], runs.value)
    } else {
      hasEvents.value = result.length === 50
      events.value = merge(result as Activity[], events.value)
    }
  } catch (e) {
    showError(e)
  } finally {
    paging = false
  }
}
async function remove() {
  if (!task.value || busy.value || !(await confirmation.value?.ask(
    '永久删除任务',
    '将删除「' + task.value.title + '」及全部运行记录、调用明细、探索历史和产物。此操作无法撤销。',
  ))) return
  busy.value = true
  try {
    await request(path, undefined, 'DELETE')
    emit('refresh')
    emit('back')
  } catch (e) {
    showError(e)
  } finally {
    busy.value = false
  }
}
async function act(action: string) {
  if (busy.value) return
  const expected = task.value?.run_id
  const call_ids = task.value?.unresolved
  if (
    ['confirm', 'abandon'].includes(action) &&
    !(await confirmation.value?.ask(
      action === 'confirm' ? '授权重试' : '放弃本次调用',
      '请先确认远端进程已停止并核对结果。' +
        (action === 'confirm' ? '再次执行可能重复计费。确认授权？' : '放弃后此任务不可重试。确认放弃本次调用？'),
    ))
  )
    return
  busy.value = true
  error.value = ''
  try {
    await request(path + '/' + action, {
      rounds: rounds.value,
      expected,
      call_ids,
    })
    selected.value = 0
    emit('refresh')
    await load()
  } catch (e) {
    showError(e)
    await load()
  } finally {
    busy.value = false
  }
}
onMounted(() => {
  load()
  timer = window.setInterval(() => (clock.value = Date.now()), 1000)
})
onUnmounted(() => clearInterval(timer))
watch(() => p.signal, load)
const confirmation = ref<InstanceType<typeof ConfirmDialog>>()
</script>
<template>
  <ConfirmDialog ref="confirmation" />
  <button class="link" @click="emit('back')"><ChevronLeft :size="16" />任务中心</button>
  <p v-if="error" class="error">{{ error }}<button @click="load">刷新</button></p>
  <template v-if="task">
    <div class="row section">
      <h1>{{ task.title }}</h1>
      <span class="badge" :class="{ ok: task.state === 'completed' }">{{ task.status }}</span>
      <div class="row push">
        <template v-if="uncertain">
          <button class="btn primary" :disabled="busy || task.compatible === false" @click="act('confirm')">
            核对后重试
          </button>
          <button class="btn" :disabled="busy" @click="act('abandon')">核对后放弃</button>
        </template>
        <template
          v-else-if="
            !task.abandoned &&
            [
              'pending',
              'completed',
              'failed',
              'timeout',
              'cancelled',
              'paused',
              'waiting',
              'interrupted',
            ].includes(task.state)
          "
        >
          <AppSelect
            v-if="
              task.mode !== 'direct' &&
              !['paused', 'waiting', 'interrupted'].includes(task.state)
            "
            v-model="rounds"
            label="运行轮数"
            :options="Array.from({ length: 10 }, (_, i) => ({ value: i + 1, label: String(i + 1) + ' 轮' }))"
          />
          <button
            class="btn primary"
            :disabled="busy || task.compatible === false"
            @click="act(actions[task.state] || 'run')"
          >
            <Play :size="14" />{{ buttons[task.state] || '开始运行' }}
          </button>
        </template>
        <button
          class="btn"
          v-if="['queued', 'assigned', 'starting', 'running'].includes(task.state)"
          :disabled="busy"
          @click="act('pause')"
        >
          <Pause :size="15" />暂停
        </button>
        <button
          class="btn"
          v-if="
            !uncertain && !['completed', 'failed', 'timeout', 'cancelled', 'cancelling'].includes(task.state)
          "
          :disabled="busy"
          @click="act('cancel')"
        >
          <Square :size="13" />取消
        </button>
        <button
          v-if="!uncertain && !['queued', 'assigned', 'starting', 'running', 'pausing', 'cancelling'].includes(task.state)"
          class="btn negative"
          :disabled="busy"
          @click="remove"
        >
          <Trash2 :size="15" />删除任务
        </button>
      </div>
    </div>
    <AgentRequest
      v-for="prompt in task.prompts"
      style="margin-bottom: var(--field-gap)"
      :key="prompt.token"
      :prompt="prompt"
      :binding="{ request_id: prompt.request_id }"
      :endpoint="path + '/answer'"
      @accepted="load"
    />
    <p v-if="task.compatible === false" class="error">{{ task.incompatible_reason }}</p>
    <p v-if="uncertain" class="error">
      运行 #{{ task.run_id }} 的调用 #{{ task.unresolved?.join('、#') }}
      结果未知，可能已计费。请先在执行机或服务商处核对是否已停止。
    </p>
    <p v-if="task.error" class="error">{{ task.error }}</p>
    <article class="panel pad">
      <div class="row">
        <h2>任务目标</h2>
        <span class="badge">{{ task.mode === 'direct' ? '直接执行' : 'RSI 探索' }}</span
        ><span class="muted push" style="overflow-wrap: anywhere">{{
          task.directory_path || (space ? space.project + ' / ' + space.name : '独立临时空间')
        }}</span>
      </div>
      <p class="bodytext">{{ task.goal }}</p>
      <p class="bodytext">验收标准　{{ task.criteria }}</p>
      <div class="row">
        <span class="accent">{{ task.prompts?.length ? '等待确认或回答' : task.stage }}</span
        ><span class="muted"
          >优先级 {{ task.priority ?? 0 }} · {{ task.seconds ?? '—' }} 秒 · 调用上限
          {{ task.call_limit ?? '—' }}</span
        >
      </div>
    </article>
    <div class="row section">
      <button :class="['link', { muted: rsi }]" @click="rsi = false"><Radio :size="18" />运行工作台</button>
      <button v-if="task.mode !== 'direct'" :class="['link', { muted: !rsi }]" @click="rsi = true">
        <History :size="18" />RSI 探索与评估
      </button>
    </div>
    <Rsi v-if="rsi" :current="task" />
    <div class="columns" v-else>
      <div>
        <article v-if="active" class="panel pad">
          <div class="row">
            <h2>执行记录</h2>
            <AppSelect
              v-model="selected"
              class="push"
              label="切换运行"
              :options="
                runs.map((item, i) => ({
                  value: i ? item.id : 0,
                  label: '#' + item.id + ' · ' + data.states[item.state] + ' · ' + when(item.created_at),
                }))
              "
            /><button class="link" v-if="hasRuns" @click="older('runs')">更多</button>
          </div>
          <p>
            Run #{{ active.id }} · {{ data.states[active.state] }} · 执行版本 {{ active.epoch }} · 第
            {{ active.attempt }} 次运行 · 重试 {{ active.retries }} 次
          </p>
          <p>{{ active.dispatch_reason }}</p>
          <p>{{ active.reason }}</p>
          <template v-if="active.snapshot">
            <div class="facts">
              <span
                >主机<b>{{ active.snapshot.host.name }}</b></span
              ><span
                >Agent<b>{{ active.snapshot.agent.name }}</b></span
              ><span
                >耗时<b>{{ elapsed }}</b></span
              >
            </div>
            <p>
              {{ active.snapshot.agent.engine || active.snapshot.host.runtime }} ·
              {{ active.snapshot.version || '版本未报告' }} · 实际模型 {{ active.actual_model || '待报告' }} ·
              {{ active.calls }} 次调用
            </p>
            <details>
              <summary>执行配置快照</summary>
              <p>
                模型 {{ active.snapshot.model }} {{ active.snapshot.agent.revision }} · 角色
                {{ active.snapshot.agent.role || '通用' }} · {{ active.snapshot.seconds }} 秒 ·
                {{ active.snapshot.calls }} 次
              </p>
              <p>{{ when(active.started_at) }} 至 {{ when(active.ended_at) }}</p>
            </details>
          </template>
          <h2>交付产物</h2>
          <p v-if="active.content" class="output">{{ active.content }}</p>
          <p v-else class="muted">本次运行暂无产物</p>
          <details open v-if="active.usage?.length">
            <summary>模型调用记录</summary>
            <div class="event" v-for="u in active.usage" :key="u.id">
              <small>{{ when(u.started_at) }}</small>
              <div>
                调用 #{{ u.id }} · {{ callStates[u.state] }} · {{ operations[u.operation] }} ·
                {{ u.model || '未报告' }} · {{ fmt(u.tokens) }} tokens · $ {{ fmt(u.cost_usd) }}
                {{ !u.ended_at ? '未收到回执' : '' }}
              </div>
            </div>
          </details>
        </article>
        <article class="panel empty" v-else>点击「开始运行」进入调度队列</article>
      </div>
      <article class="panel pad">
        <div class="row">
          <h2>实时事件 · {{ currentOnly ? '运行 #' + active?.id : '整个任务' }}</h2>
          <button v-if="active" class="link push" @click="currentOnly = !currentOnly">
            {{ currentOnly ? '显示整个任务' : '仅看当前 Run' }}
          </button>
        </div>
        <div class="timeline">
          <div v-for="e in timeline" :key="e.id" :data-event-id="e.id" class="event">
            <small
              >{{ when(e.at) }} · {{ e.run_id ? '#' + e.run_id : '' }} {{ kind[e.kind] || e.kind }}</small
            >
            <div class="bodytext">{{ e.message }}</div>
          </div>
          <button class="link" v-if="hasEvents" @click="older('events')">加载更早事件</button>
        </div>
      </article>
    </div>
  </template>
  <p v-else-if="!error">加载任务中…</p>
</template>
