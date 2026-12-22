<script setup lang="ts">
import { ref, computed } from 'vue'
import { Copy, Check, Pause, Play, Square, RotateCcw, Workflow } from 'lucide-vue-next'
import { when } from '../platform'
import { type ChatMessage, active, label, uncertain, retryable } from './types'
import { markdown } from './markdown'

const p = defineProps<{
  m: ChatMessage
  author: string
  states: Record<string, string>
  busy: boolean
  canRetry: boolean
}>()
const emit = defineEmits<{ control: [string]; open: [] }>()
const content = computed(() => p.m.content)
const rendered = computed(() => markdown(content.value))
const copied = ref(false)
const copyError = ref(false)
async function copy() {
  copyError.value = false
  try {
    await navigator.clipboard.writeText(p.m.content)
    copied.value = true
    window.setTimeout(() => (copied.value = false), 1500)
  } catch {
    copyError.value = true
  }
}
</script>
<template>
  <article class="chat-message" :data-role="m.role" :data-message-id="m.id">
    <div class="attribution">
      <Workflow v-if="m.role === 'rsi'" :size="16" />
      <b>{{ m.role === 'user' ? '我' : m.role === 'rsi' ? 'RSI 探索' : author }}</b>
      <time>{{ when(m.created_at) }}</time>
      <span
        v-if="m.role !== 'user'"
        class="badge"
        :class="{ ok: m.state === 'completed', warn: uncertain(m.state) || retryable(m.state) }"
        >{{ label(m.state, states) }}</span
      >
    </div>
    <div v-if="m.rsi" class="summary">
      <strong>{{ m.rsi.goal }}</strong>
      <p>
        <span v-if="active(m.state)"
          >第 {{ Math.min(m.rsi.completed + 1, m.rsi.rounds) }} / {{ m.rsi.rounds }} 轮</span
        >
        <span v-else>已完成 {{ m.rsi.completed }} / {{ m.rsi.rounds }} 轮</span>
        · 每轮 {{ m.rsi.budget }} 节点 · 已调用 {{ m.rsi.calls || 0 }} 次，预计最多
        {{ (m.rsi.budget * 2 + 2) * m.rsi.rounds }} 次（重试另计）
      </p>
      <small>模型最高分 {{ m.rsi.best ?? '—' }} · 仅使用消息快照，未执行测试或应用更改</small>
    </div>
    <details v-if="m.events?.length">
      <summary>工具与文件记录 · {{ m.events.length }}</summary>
      <div v-for="(entry, i) in m.events" :key="i">
        <small>运行 #{{ entry.run_id }} · 版本 {{ entry.epoch }} · </small>
        <b>{{ entry.kind === 'file' ? '文件变更' : '工具' }}</b> {{ entry.text }}
      </div>
    </details>
    <div v-if="m.role === 'user'" data-content class="question">{{ m.content }}</div>
    <div v-else-if="m.content" data-content class="reply" v-html="rendered"></div>
    <p v-else-if="active(m.state) && m.role === 'assistant'">
      {{ m.state === 'queued' ? '等待调度…' : '正在处理…' }}
    </p>
    <template v-if="m.role !== 'user'">
      <p v-if="uncertain(m.state)" class="negative">请在任务详情核对原调用的结果和费用，确认后才能重试。</p>
      <p v-else-if="m.reason && m.state !== 'completed'" :class="{ negative: retryable(m.state) }">
        {{ m.reason }}
      </p>
      <div class="links">
        <button v-if="m.content" @click="copy">
          <Check v-if="copied" :size="14" /><Copy v-else :size="14" />{{ copied ? '已复制' : '复制回复' }}
        </button>
        <small v-if="copyError">无法访问剪贴板，请选中文字手动复制。</small>
        <button class="link" @click="emit('open')">{{ uncertain(m.state) ? '前往核对' : '查看详情' }}</button>
        <button
          v-if="m.role === 'rsi' && active(m.state) && !['pausing', 'cancelling'].includes(m.state)"
          :disabled="busy"
          @click="emit('control', 'pause')"
        >
          <Pause :size="13" />暂停
        </button>
        <button v-if="m.state === 'paused' && (m.role === 'rsi' || canRetry)" :disabled="busy" @click="emit('control', 'resume')">
          <Play :size="13" />继续
        </button>
        <button
          v-if="m.state === 'paused' || (m.role === 'rsi' && active(m.state) && m.state !== 'cancelling')"
          :disabled="busy"
          @click="emit('control', 'cancel')"
        >
          <Square :size="13" />取消
        </button>
        <button
          v-if="retryable(m.state) && canRetry && !m.abandoned"
          :disabled="busy"
          @click="emit('control', 'retry')"
        >
          <RotateCcw :size="13" />重试
        </button>
      </div>
    </template>
  </article>
</template>
<style scoped>
.chat-message {
  padding: 14px 0;
  font-size: 15px;
  line-height: 1.75;
  overflow-wrap: anywhere;
  min-width: 0;
}
.attribution,
.links {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  color: var(--muted);
  font-size: 12px;
}
.links {
  margin-top: 9px;
  gap: 14px;
}
.links button:hover {
  color: var(--brand);
}
.attribution {
  margin-bottom: 8px;
}
.attribution b {
  color: var(--brand);
  font-size: 14px;
}
[data-role='user'] {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
}
[data-role='user'] b {
  color: var(--body);
}
.question {
  background: var(--brand-soft);
  padding: 11px 16px;
  border-radius: 14px 3px 14px 14px;
  max-width: 90%;
  white-space: pre-wrap;
}
[data-role='rsi'] {
  padding: 15px 17px;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--subtle);
  margin: 14px 0;
}
.summary {
  margin-bottom: 10px;
}
.summary p,
.chat-message p {
  margin: 4px 0;
  font-size: 13px;
}
details {
  font-size: 13px;
  line-height: 1.6;
  color: var(--muted);
  background: var(--subtle);
  border: none;
  padding: 6px 12px;
  border-radius: 8px;
  margin-bottom: 10px;
  max-height: 30vh;
  overflow: auto;
}
details div {
  white-space: pre-wrap;
}
.reply {
  min-width: 0;
  overflow: auto;
}
.reply :deep(p) {
  color: var(--body);
  margin: 0.6em 0;
}
.reply :deep(a) {
  color: var(--brand);
}
.reply :deep(pre),
.reply :deep(code) {
  font-family: ui-monospace, monospace;
  font-size: 13px;
}
.reply :deep(code) {
  background: var(--secondary);
  padding: 0.15em 0.3em;
  border-radius: 4px;
}
.reply :deep(pre) {
  background: var(--page);
  border: 1px solid var(--line);
  padding: 14px;
  overflow: auto;
  border-radius: 9px;
  max-height: 55vh;
}
.reply :deep(pre code) {
  padding: 0;
  background: none;
}
.reply :deep(blockquote) {
  margin: 1em 0;
  border-left: 3px solid var(--brand);
  padding-left: 1em;
}
.reply :deep(table) {
  display: block;
  overflow: auto;
  max-width: 100%;
}
.reply :deep(th),
.reply :deep(td) {
  white-space: normal;
  padding: 8px;
  border: 1px solid var(--line);
  text-align: left;
  vertical-align: top;
}
.reply :deep(tbody tr) {
  cursor: auto;
}
.reply :deep(h1),
.reply :deep(h2),
.reply :deep(h3) {
  font-size: 1.15em;
  margin: 0.75em 0 0.25em;
}
.reply :deep(.hljs-keyword),
.reply :deep(.hljs-literal),
.reply :deep(.hljs-deletion) {
  color: var(--brand);
}
.reply :deep(.hljs-comment) {
  color: var(--muted);
}
.reply :deep(.hljs-string),
.reply :deep(.hljs-addition) {
  color: var(--success);
}
.reply :deep(.hljs-number),
.reply :deep(.hljs-title),
.reply :deep(.hljs-attr) {
  color: var(--warning);
}
</style>
