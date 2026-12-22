<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ArrowDown, ArrowUp, MessagesSquare, Plus, Square, Workflow } from 'lucide-vue-next'
import { request } from '../account'
import type { Overview } from '../platform'
import NewTask from '../NewTask.vue'
import Message from './Message.vue'
import { useConversation } from './stream'
import { type Chat, type ChatMessage, type View, clientId, label, uncertain } from './types'

const p = defineProps<{ id: number; data: Overview; view: View; filtered: boolean }>()
const emit = defineEmits<{ open: [string]; new: [Chat]; changed: [Chat]; reset: [] }>()
const { chat, messages, error, connected, more, paging, direct, sync, older } = useConversation(p.id, (c) =>
  emit('changed', c),
)
const composer = ref<HTMLTextAreaElement>()
const timeline = ref<HTMLElement>()
const editor = ref<InstanceType<typeof NewTask>>()
const busy = ref(false),
  actionError = ref(''),
  following = ref(true)
const lastReply = computed(() => messages.value.filter((m) => m.role === 'assistant').at(-1))
const pendingReview = computed(() => lastReply.value && uncertain(lastReply.value.state))
const paused = computed(() => lastReply.value?.state === 'paused')
const disabled = computed(() => !chat.value || !!chat.value.reason || chat.value.archived)
const target = computed(() => p.data.hosts.find((h) => h.id === chat.value?.host_id))
watch([() => target.value?.online, () => target.value?.health.projects], () => {
  if (chat.value) sync()
})

function promptReadme() {
  p.view.draft = '阅读当前项目的 README，总结启动步骤'
  composer.value?.focus()
  nextTick(resize)
}
function linked() {
  bottom()
  sync()
}
function resize() {
  const el = composer.value
  if (el) {
    el.style.height = 'auto'
    el.style.height = el.scrollHeight + 'px'
  }
}
async function execute(fn: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  actionError.value = ''
  try {
    await fn()
  } catch (e) {
    actionError.value = (e as Error).message
  } finally {
    await sync()
    busy.value = false
  }
}
function send() {
  const view = p.view
  const content = view.draft.trim()
  if (!content || direct.value || paused.value || pendingReview.value || disabled.value || busy.value) return
  if (view.pending?.content !== content) view.pending = { client_id: clientId(), content }
  const payload = view.pending
  execute(async () => {
    await request('/sessions/' + p.id + '/messages', payload)
    if (view.pending?.client_id === payload.client_id) {
      view.pending = undefined
      if (view.draft.trim() === content) view.draft = ''
    }
    bottom()
    await nextTick()
    resize()
    composer.value?.focus()
  })
}
function control(m: ChatMessage, action: string) {
  execute(async () => {
    await request('/tasks/' + m.task_id + '/' + action, { expected: m.run_id })
  })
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
onMounted(() => {
  resize()
})
watch(chat, async (value, prev) => {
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
})
onBeforeUnmount(() => {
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
          <span class="badge" :class="{ ok: chat.state === 'completed', warn: !!chat.reason }">{{
            chat.archived ? '已归档' : label(chat.state, data.states)
          }}</span>
          <span class="badge" :class="{ warn: chat.writable }">{{ chat.writable ? '可写' : '只读' }}</span>
          <div class="location" tabindex="0" :title="chat.path">{{ chat.path }}</div>
        </div>
        <div class="inline">
          <button class="btn" @click="emit('new', chat)"><Plus :size="15" />新会话</button>
          <button class="btn" :disabled="disabled" @click="editor?.show(true, chat, messages)">
            <Workflow :size="15" />启动 RSI
          </button>
        </div>
      </div>
      <div class="advice" v-if="filtered">
        当前对话在筛选范围外，发送目标不变。<button class="link" @click="emit('reset')">显示当前会话</button>
      </div>
      <div class="advice" v-if="chat.reason || !connected || chat.archived">
        {{ chat.archived ? '已归档，请在会话列表中恢复。' : chat.reason || '正在重新连接对话…' }}
        <button class="link" @click="sync">刷新</button>
      </div>
      <div class="advice" v-if="pendingReview && lastReply">
        上一轮结果待核对，暂不能发送新消息。
        <button class="link" @click="emit('open', lastReply.task_id)">前往核对</button>
      </div>
      <div v-else-if="paused" class="advice">上一轮已暂停，请先继续或取消，再发送新消息。</div>
      <div class="timeline-chat" ref="timeline" @scroll.passive="scroll">
        <div ref="contents" class="readable">
          <button v-if="more" class="link previous" :disabled="paging" @click="previous">
            加载更早的消息
          </button>
          <div v-if="!messages.length" class="welcome">
            <MessagesSquare :size="32" class="accent" />
            <h2>{{ chat.title }}</h2>
            <p>已选择 {{ chat.agent_name }}，可以直接询问项目内容。</p>
            <button class="btn" @click="promptReadme">阅读 README，总结启动步骤</button>
          </div>
          <Message
            v-for="m in messages"
            :key="m.id"
            :m="m"
            :states="data.states"
            :author="chat.agent_name"
            :busy="busy"
            :can-retry="!disabled && (m.role === 'rsi' || lastReply?.id === m.id)"
            @open="emit('open', m.task_id)"
            @control="control(m, $event)"
          />
        </div>
      </div>
      <div class="input-area">
        <button v-if="!following" class="btn jump" @click="bottom"><ArrowDown :size="14" />回到最新</button>
        <div v-if="actionError" class="error">
          {{ actionError }}<button @click="actionError = ''">关闭</button>
        </div>
        <div class="composer">
          <textarea
            ref="composer"
            aria-label="输入消息"
            v-model="view.draft"
            rows="1"
            maxlength="16000"
            :disabled="disabled"
            placeholder="输入消息，Shift + Enter 换行"
            @input="resize"
            @keydown="onKey"
          ></textarea>
          <div class="send-row">
            <small title="由平台按上下文预算组织历史，最多 50 条、48000 字符。"
              >平台上下文 · {{ view.draft.length }} / 16000</small
            >
            <button
              v-if="direct"
              class="btn push"
              :disabled="busy || direct.state === 'cancelling'"
              @click="control(direct, 'cancel')"
            >
              <Square :size="13" />停止生成
            </button>
            <button
              v-else
              class="btn primary push"
              :disabled="busy || disabled || paused || pendingReview || !view.draft.trim()"
              @click="send"
            >
              发送<ArrowUp :size="15" />
            </button>
          </div>
        </div>
      </div>
      <NewTask ref="editor" :data="data" @linked="linked" />
    </template>
    <div v-else-if="!error" class="empty">正在读取会话…</div>
  </section>
</template>
<style scoped>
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
