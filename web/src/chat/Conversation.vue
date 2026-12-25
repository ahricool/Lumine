<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ArrowDown, ArrowUp, MessagesSquare, Plus, Square } from 'lucide-vue-next'
import { request } from '../account'
import type { Overview } from '../platform'

import Message from './Message.vue'
import { continues } from './messageTime'
import AgentRequest from './AgentRequest.vue'
import { binding, deliver, sendNative, useConversation } from './stream'
import { type Chat, type View, clientId, label, retryable, uncertain } from './types'

const p = defineProps<{
  id: number | string
  target?: Chat
  listedRunning: boolean
  data: Overview
  view: View
  threadCreated: (chat: Chat, thread: string) => void
  filtered: boolean
}>()
const emit = defineEmits<{ sent: []; open: [string]; new: [Chat]; changed: [Chat, boolean?]; reset: [] }>()
const { chat, messages, error, more, paging, busy, sync, older } = useConversation(
  p.id, p.target, (c, cached) => emit('changed', c, cached),
)
const composer = ref<HTMLTextAreaElement>()
const timeline = ref<HTMLElement>()
const following = ref(true)
const state = computed(() =>
  p.view.pending || p.listedRunning ? 'running' : chat.value?.state || 'unknown',
)
const workerMinor = computed(() => {
  const link = p.data.hosts.find((h) => h.id === p.target?.host_id)?.link
  return link ? Number(link.version.split('.')[1]) : undefined
})
const canAppend = computed(() => (workerMinor.value ?? 0) >= 7)
const disabled = computed(() => {
  if (!p.target || p.target.reason) return true
  const pending = p.view.pending
  if (pending) return !canAppend.value || pending.ready === false || !!pending.failure
  return !!error.value || busy.value || state.value === 'running'
})
function promptReadme() {
  p.view.draft = '阅读当前项目的 README，总结启动步骤'
  composer.value?.focus()
  nextTick(resize)
}
function resize() {
  const el = composer.value
  if (el) {
    el.style.height = 'auto'
    el.style.height = el.scrollHeight + 'px'
  }
}
async function send() {
  const view = p.view
  const content = view.draft.trim()
  if (disabled.value || !p.target || !content) return
  const target = p.target
  view.draft = ''
  bottom()
  nextTick(resize)
  if (view.pending) {
    view.pending.followups.push({ id: clientId(), content })
    deliver(target, view.pending)
    composer.value?.focus()
    return
  }
  view.pending = { client_id: clientId(), content, preview: '', tools: [], followups: [] }
  const pending = view.pending
  view.issue = ''
  let thread: string | undefined
  try {
    thread = await sendNative(target, pending)
  } catch (e) {
    view.issue = (e as Error).message
    if (!view.draft) view.draft = content
    else (view.recovery ??= []).push(content)
  } finally {
    pending.ready = false
    await pending.delivery
    // A successful write to the CLI does not guarantee a transcript entry
    // after a stop, broken connection or process failure.
    const recoverable = pending.followups.filter((m) => !thread || !m.sent)
    if (recoverable.length) {
      (view.recovery ??= []).push(...recoverable.map((m) => m.content))
      view.issue ||= pending.failure || '本轮已结束，部分消息未发出。'
    }
    view.pending = undefined
    if (thread && !target.thread) p.threadCreated(target, thread)
    if (mounted) {
      if (thread) emit('sent')
      await sync()
      await nextTick()
      resize()
      composer.value?.focus()
    }
  }
}
function recover() {
  if (!p.view.recovery?.length || p.view.draft) return
  p.view.draft = p.view.recovery.shift()!
  nextTick(resize)
  composer.value?.focus()
}
async function manage() {
  const pending = p.view.pending
  if (!p.target || !pending) return
  pending.ready = false
  try {
    await request('/native/stop', { ...binding(p.target), client_id: pending.client_id })
    await sync()
  } catch (e) {
    p.view.issue = (e as Error).message
  }
}
function onKey(e: KeyboardEvent) {
  if (e.key !== 'Enter' || e.shiftKey || e.isComposing || e.keyCode === 229) return
  e.preventDefault()
  if (!e.repeat) send()
}
// Layout changes (streaming, fonts loading, status bars) also produce scroll
// events. Only leave the live edge when the reader actually scrolls upwards.
let lastTop = 0
function bottom() {
  following.value = true
  const el = timeline.value
  if (!el) return
  el.scrollTop = el.scrollHeight
  lastTop = el.scrollTop
}
function scroll() {
  const el = timeline.value
  if (!el) return
  if (el.scrollHeight - el.clientHeight - el.scrollTop < 12) following.value = true
  else if (el.scrollTop < lastTop) following.value = false
  lastTop = el.scrollTop
}
// Anchor on a visible message instead of total height. New messages can
// arrive while a page of older history is being loaded or a chat is hidden.
function position() {
  const el = timeline.value
  if (!el) return
  const top = el.getBoundingClientRect().top
  const anchor = Array.from(el.querySelectorAll<HTMLElement>('[data-message-id]')).find(
    (m) => m.getBoundingClientRect().bottom > top,
  )
  if (anchor)
    return { id: Number(anchor.dataset.messageId), offset: anchor.getBoundingClientRect().top - top }
}
function restore(saved: View['scroll']) {
  const el = timeline.value
  if (!el || !saved) return
  const anchor = el.querySelector('[data-message-id="' + saved.id + '"]')
  if (!anchor) return
  el.scrollTop += anchor.getBoundingClientRect().top - el.getBoundingClientRect().top - saved.offset
  lastTop = el.scrollTop
}
async function previous() {
  if (!timeline.value || paging.value) return
  const saved = position()
  following.value = false
  await older()
  await nextTick()
  restore(saved)
}
let observer: ResizeObserver | undefined
const contents = ref<HTMLElement>()
let mounted = true
const now = ref(Date.now())
watch(messages, () => (now.value = Date.now()))
let clock: number
onMounted(() => {
  clock = window.setInterval(() => (now.value = Date.now()), 15_000)
  resize()
})
watch(
  () => messages.value.length || (p.target && !p.target.thread),
  async (value, prev) => {
    if (!value || prev) return
    await nextTick()
    resize()
    const saved = p.view.scroll
    if (saved) {
      following.value = false
      while (mounted && more.value && messages.value[0]?.id > saved.id) {
        const before = messages.value[0]?.id
        await older()
        if (before === messages.value[0]?.id) break
      }
      await nextTick()
      restore(saved)
    } else bottom()
    if (!mounted || !contents.value) return
    observer?.disconnect()
    observer = new ResizeObserver(() => {
      if (following.value) bottom()
    })
    observer.observe(contents.value)
    if (timeline.value) observer.observe(timeline.value)
  },
  { immediate: true },
)
onBeforeUnmount(() => {
  clearInterval(clock)
  mounted = false
  observer?.disconnect()
  if (timeline.value) p.view.scroll = following.value ? undefined : position()
})
defineExpose({ sync })
</script>
<template>
  <section class="dialogue" aria-label="对话">
    <div v-if="error" class="error">{{ error }} <button @click="sync">重试</button></div>
    <template v-if="chat">
      <div class="current">
        <div class="identity">
          <b>{{ chat.host_name }} · {{ chat.agent_name }}</b>
          <span
            role="status"
            class="badge"
            :class="{
              ok: state === 'completed',
              warn: !!chat.reason || uncertain(state) || retryable(state),
              running: state === 'running',
            }"
          >
            {{ chat.archived ? '已归档' : label(state, data.states) }}
          </span>
          <div class="location" tabindex="0" :title="chat.path">{{ chat.path }}</div>
        </div>
        <div class="inline">
          <button class="btn" @click="emit('new', chat)"><Plus :size="15" />新会话</button>
        </div>
      </div>
      <div class="advice" v-if="filtered">
        当前对话在筛选范围外，发送目标不变。<button class="link" @click="emit('reset')">显示当前会话</button>
      </div>
      <div class="advice" v-if="!target">旧版记录仅供查阅。新对话由主机上的 Agent 保存。</div>

      <div class="advice" v-else-if="busy && !view.pending">该会话正在执行或等待核对。</div>
      <div v-if="target && workerMinor !== undefined && workerMinor < 5" class="advice">
        当前 Worker 仍使用旧版工具限制。请管理员更新至 2.5.0 或更高版本，以使用主机上的 Agent 配置。
      </div>
      <div v-if="view.pending && workerMinor !== undefined && !canAppend" class="advice">
        连续发送需要管理员更新 Worker 至 2.7.0 或更高版本。
      </div>
      <div class="timeline-chat" ref="timeline" @scroll.passive="scroll">
        <div ref="contents" class="readable">
          <button v-if="more" class="link previous" :disabled="paging" @click="previous">
            加载更早的消息
          </button>
          <div v-if="target && !target.thread && !view.pending" class="welcome">
            <MessagesSquare :size="32" class="accent" />
            <h2>{{ chat.title }}</h2>
            <p>首条消息发出后，{{ chat.agent_name }} 会在主机上创建会话。</p>
            <button class="btn" @click="promptReadme">阅读 README，总结启动步骤</button>
          </div>
          <Message
            v-for="(m, i) in messages"
            :key="m.id"
            :m="m"
            :states="data.states"
            :author="chat.agent_name"
            :continuation="continues(messages[i - 1], m)"
            :now="now"
            @open="emit('open', m.task_id)"
          />
          <template v-if="view.pending">
            <p
              class="pending-question"
              v-if="!messages.some((m) => m.role === 'user' && m.content === view.pending?.content)"
            >
              {{ view.pending.content }}
            </p>
            <small v-for="(tool, i) in view.pending.tools" :key="i">{{ tool }}<br /></small>
            <p class="live">{{ view.pending.preview || '等待 Agent 回复…' }}</p>
            <p v-for="m in view.pending.followups" :key="m.id" class="pending-question">
              {{ m.content }}
              <small>{{ m.sent ? '已发送' : view.pending.failure ? '未确认' : '待发送' }}</small>
            </p>
          </template>
        </div>
      </div>
      <div class="input-area" v-if="target">
        <button v-if="!following" class="btn jump" @click="bottom"><ArrowDown :size="14" />回到最新</button>
        <div v-if="view.issue" class="error">
          {{ view.issue }}<button @click="view.issue = ''">关闭</button>
        </div>
        <div v-if="view.pending?.failure" class="error">{{ view.pending.failure }}</div>
        <div v-if="view.recovery?.length" class="advice">
          {{ view.recovery.length }} 条消息未确认，请核对原生记录。
          <button class="link" :disabled="!!view.draft" @click="recover">取回到空输入框</button>
        </div>
        <AgentRequest
          v-if="view.pending?.prompt"
          :key="view.pending.prompt.token"
          :prompt="view.pending.prompt"
          endpoint="/native/answer"
          :binding="{ ...binding(target), client_id: view.pending.client_id }"
          @accepted="(token) => { if (view.pending?.prompt?.token === token) view.pending.prompt = undefined }"
        >
          <button class="btn push" @click="manage">停止生成</button>
        </AgentRequest>
        <div v-else class="composer">
          <textarea
            ref="composer"
            aria-label="输入消息"
            v-model="view.draft"
            rows="1"
            maxlength="16000"
            :disabled="disabled"
            :placeholder="view.pending && canAppend ? '继续输入，Enter 追加消息' : '输入消息，Shift + Enter 换行'"
            @input="resize"
            @keydown="onKey"
          ></textarea>
          <div class="send-row">
            <small><span v-if="!view.pending">主机原生会话 · </span>{{ view.draft.length }} / 16000</small>
            <button v-if="view.pending" class="btn push" @click="manage">
              <Square :size="13" />停止生成
            </button>
            <button
              v-if="!view.pending || canAppend"
              class="btn primary"
              :class="{ push: !view.pending }"
              :disabled="disabled || !view.draft.trim()"
              @click="send"
            >
              {{ view.pending ? '追加' : '发送' }}<ArrowUp :size="15" />
            </button>
          </div>
        </div>
      </div>
    </template>
    <div v-else-if="!error" class="empty">正在读取会话…</div>
  </section>
</template>
<style scoped>
.live,
.pending-question {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  margin-block: 8px;
}
.pending-question {
  background: var(--brand-soft);
  padding: 8px 14px;
  border-radius: 12px;
  margin-left: auto;
  width: fit-content;
  max-width: 90%;
}

.dialogue {
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  position: relative;
}
.current {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 14px 20px;
  justify-content: space-between;
  flex-wrap: wrap;
  border-bottom: 1px solid var(--line);
}
.identity {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 8px;
  min-width: 0;
  flex: 1 1 240px;
}
.identity b {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 100%;
}
.badge.running {
  color: var(--brand);
  background: var(--brand-soft);
}
.location {
  font-size: 12px;
  color: var(--muted);
  white-space: nowrap;
  overflow: auto;
  flex-basis: 100%;
  scrollbar-width: thin;
  direction: rtl;
  text-align: left;
  unicode-bidi: plaintext;
}
.btn {
  padding: 0 12px;
  height: 33px;
  white-space: nowrap;
}
.advice {
  padding: 7px 18px;
  background: var(--warning-soft);
  font-size: 13px;
  color: var(--warning);
}
.timeline-chat {
  flex: 1;
  min-height: 0;
  overflow: auto;
  overscroll-behavior: contain;
  overflow-anchor: none;
}
.readable,
.input-area {
  width: min(880px, 100%);
  margin: 0 auto;
  padding: 8px clamp(16px, 2vw, 32px);
}
.previous {
  display: flex;
  margin: 10px auto;
}
.welcome {
  text-align: center;
  margin: clamp(24px, 10vh, 150px) 0 0;
}
.welcome h2 {
  font-size: 19px;
  margin: 10px 0;
}
.input-area {
  position: relative;
  padding-bottom: 16px;
}
.composer {
  border: 1px solid var(--control-line);
  padding: 12px 14px;
  border-radius: 16px;
  background: var(--subtle);
}
.composer:focus-within {
  border-color: var(--brand);
  box-shadow: 0 0 0 3px var(--brand-soft);
}
textarea {
  display: block;
  border: 0;
  background: none;
  color: var(--text);
  font: inherit;
  font-size: 15px;
  line-height: 1.6;
  height: 26px;
  max-height: min(180px, 24dvh);
  resize: none;
  outline: none;
  width: 100%;
  margin: 0;
  padding: 0;
}
.send-row {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 8px;
}
.jump {
  position: absolute;
  top: -34px;
  left: 50%;
  transform: translateX(-50%);
  box-shadow: var(--shadow);
}
@media (max-width: 650px) {
  .current {
    padding: 10px 14px;
    gap: 6px;
  }
  .current .inline {
    width: 100%;
    justify-content: space-between;
  }
  .current .btn {
    height: 28px;
    border: none;
    background: var(--brand-soft);
    color: var(--brand);
    box-shadow: none;
  }
  .input-area {
    padding: 8px 10px 10px;
  }
  textarea {
    font-size: 16px;
  }
  .send-row small {
    font-size: 11px;
  }
}
</style>
