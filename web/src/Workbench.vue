<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { ChevronLeft, Play, Pause, Square, History, Radio } from 'lucide-vue-next'
import { request } from './account'
import { when, kind, fmt, type Activity, type Details, type Overview, type Run } from './platform'
import Rsi from './Rsi.vue'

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
let revision = 0,
  timer: number
async function load() {
  const ticket = ++revision
  try {
    const [t, r, e] = await Promise.all([
      request(path + '?known_rounds=' + (task.value?.history?.length ?? -1)),
      request(path + '/runs' + (runs.value.length ? '?limit=1' : '')),
      request(path + '/events'),
    ])
    if (ticket !== revision) return
    task.value = { ...t, history: t.history ?? task.value?.history ?? [] }
    if (!runs.value.length) hasRuns.value = r.length === 25
    if (!events.value.length) hasEvents.value = e.length === 50
    runs.value = [...r, ...runs.value.filter((x) => r.length && x.id < r.at(-1).id)]
    if (e.length === 50 && events.value[0] && events.value[0].id < e.at(-1).id) {
      hasEvents.value = true
      events.value = e
    } else events.value = [...e, ...events.value.filter((x) => e.length && x.id < e.at(-1).id)]
  } catch (e) {
    error.value = (e as Error).message
  }
}
async function older(type: 'runs' | 'events') {
  const list = type === 'runs' ? runs : events
  try {
    const result = await request(path + '/' + type + '?before=' + list.value.at(-1)?.id)
    if (type === 'runs') hasRuns.value = result.length === 25
    else hasEvents.value = result.length === 50
    list.value = [...list.value, ...result]
  } catch (e) {
    error.value = (e as Error).message
  }
}
async function act(action: string) {
  if (busy.value) return
  if (action === 'confirm' && !confirm('上次调用可能已经执行。已核对结果并同意从检查点再次调用？')) return
  busy.value = true
  error.value = ''
  try {
    await request(path + '/' + action, { rounds: rounds.value, expected: task.value?.run_id })
    selected.value = 0
    emit('refresh')
    await load()
  } catch (e) {
    error.value = (e as Error).message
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
</script>
<template>
  <button class="link" @click="emit('back')"><ChevronLeft :size="16" />任务中心</button>
  <p v-if="error" class="error">{{ error }}<button @click="load">刷新</button></p>
  <template v-if="task">
    <div class="row section">
      <h1>{{ task.title }}</h1>
      <span class="badge" :class="{ ok: task.state === 'completed' }">{{ task.status }}</span>
      <div class="row push">
        <template
          v-if="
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
          <select
            v-if="task.mode !== 'direct' && !['paused', 'waiting', 'interrupted'].includes(task.state)"
            v-model.number="rounds"
            aria-label="运行轮数"
          >
            <option v-for="n in 10" :value="n">{{ n }} 轮</option>
          </select>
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
          v-if="!['completed', 'failed', 'timeout', 'cancelled', 'cancelling'].includes(task.state)"
          :disabled="busy"
          @click="act('cancel')"
        >
          <Square :size="13" />取消
        </button>
      </div>
    </div>
    <p v-if="task.compatible === false" class="error">模型或评估版本不兼容，可查看历史。</p>
    <p v-if="task.error" class="error">{{ task.error }}</p>
    <article class="panel pad">
      <div class="row">
        <h2>任务目标</h2>
        <span class="badge">{{ task.mode === 'direct' ? '直接执行' : 'RSI 探索' }}</span><span
          class="muted push"
          >{{ space ? space.project + ' / ' + space.name : '独立临时空间' }}</span
        >
      </div>
      <p class="bodytext">{{ task.goal }}</p>
      <p class="bodytext">验收标准　{{ task.criteria }}</p>
      <div class="row">
        <span class="accent">{{ task.stage }}</span><span class="muted"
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
            <select v-model.number="selected" aria-label="切换运行" class="push">
              <option v-for="(item, i) in runs" :value="i ? item.id : 0">
                #{{ item.id }} · {{ data.states[item.state] }} · {{ when(item.created_at) }}
              </option></select
            ><button class="link" v-if="hasRuns" @click="older('runs')">更多</button>
          </div>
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
              {{ active.snapshot.host.runtime }} · {{ active.snapshot.version || '版本未报告' }} · 实际模型
              {{ active.actual_model || '待报告' }} · {{ active.calls }} 次调用
            </p>
            <details>
              <summary>执行配置快照</summary>
              <p>
                模型 {{ active.snapshot.model }} {{ active.snapshot.agent.revision }} · 角色
                {{ active.snapshot.agent.role || '通用' }} · 纯文本 · {{ active.snapshot.seconds }} 秒 ·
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
            <div class="event" v-for="u in active.usage">
              <small>{{ when(u.started_at) }}</small>
              <div>
                {{ operations[u.operation] }} · {{ u.model || '未报告' }} · {{ fmt(u.tokens) }} tokens · $
                {{ fmt(u.cost_usd) }} {{ !u.ended_at ? '未收到回执' : '' }}
              </div>
            </div>
          </details>
        </article>
        <article class="panel empty" v-else>点击「开始运行」进入调度队列</article>
      </div>
      <article class="panel pad">
        <h2>实时事件 · 最近优先</h2>
        <div class="timeline">
          <div v-for="e in events" :key="e.id" class="event">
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
