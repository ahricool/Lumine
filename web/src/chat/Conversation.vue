<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ArrowDown, ArrowUp, Folder, Plus, Server, Square } from 'lucide-vue-next'
import { account, request } from '../account'
import { draftKey, readDraft, writeDraft } from './draft'
import type { Overview } from '../platform'

import CommandResults from './CommandResults.vue'
import Message from './Message.vue'
import ModelControls from './ModelControls.vue'
import TurnTimer from './TurnTimer.vue'
import { useLiveTurn } from './liveTurn'
import { continues } from './messageTime'
import AgentRequest from './AgentRequest.vue'
import { interruptedSend, reconcile } from './recovery'
import { binding, deliver, sendNative, StreamInterrupted, useConversation } from './stream'
import { type Chat, type Permit, type View, clientId, label, retryable, uncertain } from './types'

const p = defineProps<{
  target: Chat
  agentOptions: { value: number; label: string; disabled: boolean }[]
  listedRunning: boolean
  data: Overview
  view: View
  permit?: Permit
  threadCreated: (chat: Chat, thread: string) => void
  filtered: boolean
}>()
const emit = defineEmits<{ refreshPermits: []; sent: []; new: [Chat]; agent: [number]; changed: [Chat]; reset: [] }>()
const projectKey = draftKey(account.value!.uid, p.target)
const composing = computed(() => !p.target.thread && !p.view.submittedId && !p.view.pending)
const welcome = computed(() => composing.value && !p.view.results?.length)
const agentAvailable = computed(() => p.agentOptions.some((a) => a.value === p.target.agent_id && !a.disabled))
if (composing.value) p.view.draft = readDraft(projectKey)

function remember(text: string) {
  if (composing.value) writeDraft(projectKey, text)
}
function input(event: Event) {
  remember((event.target as HTMLTextAreaElement).value)
  suggest()
  resize()
}

const { chat, messages, error, more, paging, busy, sync, older } = useConversation(
  p.target, p.view, (c) => emit('changed', c),
)
const workerMinor = computed(() => {
  const link = p.data.hosts.find((h) => h.id === p.target.host_id)?.link
  return link ? Number(link.version.split('.')[1]) : undefined
})
const supportsModels = computed(() => (workerMinor.value ?? 0) >= 15)
const readingPreference = ref(false)
watch(supportsModels, async (enabled, _, cleanup) => {
  const { view, target } = p
  if (!enabled || !target.thread || view.selection !== undefined) return
  let active = true
  cleanup(() => { active = false; readingPreference.value = false })
  readingPreference.value = true
  try {
    const result = await request('/native/preference', { ...binding(target), thread: target.thread })
    if (active) view.selection = result.selection
  } catch {
    if (active) view.issue = '未能读取模型偏好，本次将跟随主机设置。'
  } finally {
    if (active) readingPreference.value = false
  }
}, { immediate: true })
const attached = computed(() => {
  const pending = p.view.pending
  if (pending && !pending.detached) return
  const thread = p.target.thread || pending?.nativeId
  if (thread && p.permit?.own && p.permit.thread === thread) return p.permit
})
const supportsPreview = computed(() => (workerMinor.value ?? 0) >= 14)
const { snapshot, warning } = useLiveTurn(
  p.target, attached, supportsPreview, () => emit('refreshPermits'),
)
// A new native thread may only enter the CLI index when the first turn
// ends. Keep unrelated read errors, including authorization changes, visible.
const historyError = computed(() => attached.value && error.value === '原生会话不存在或不属于当前目录'
  ? '' : error.value)
const appending = ref(false)
const running = computed(() => p.view.pending || attached.value)
const prompt = computed(() => p.view.pending?.prompt ?? attached.value?.prompt)
function answered(token: string) {
  if (p.view.pending?.prompt?.token === token) p.view.pending.prompt = undefined
  emit('refreshPermits')
}
watch(() => attached.value?.id, (id, previous) => {
  if (previous && !id) {
    sync()
    emit('sent')
  }
})
// Native history may already contain part of this turn. Display it from
// exactly one source until the completed native page takes over.
const preview = computed(() => snapshot.value ?? p.view.pending ?? p.view.finishing)
const history = computed(() => {
  const turn = preview.value
  if (!turn || turn.command || turn.afterId == null) return messages.value
  return messages.value.filter((m) => m.id <= turn.afterId)
})
watch([() => p.view.finishing, messages, busy], ([turn, rows, running]) => {
  const last = rows.at(-1)
  if (turn && !running && last?.role === 'assistant' && last.id > turn.afterId) {
    p.view.finishing = undefined
  }
}, { immediate: true })
watch([() => p.view.interrupted, messages], () => {
  reconcile(p.view, p.target.thread, messages.value)
}, { immediate: true })
const composer = ref<HTMLTextAreaElement>()
const timeline = ref<HTMLElement>()
const following = ref(true)
const state = computed(() =>
  running.value || p.listedRunning ? 'running' : chat.value?.state || 'unknown',
)
const canAppend = computed(() => (workerMinor.value ?? 0) >= 7)
const disabled = computed(() => {
  if (p.target.reason || (composing.value && !agentAvailable.value)) return true
  if (attached.value?.stopping) return true
  const pending = p.view.pending
  if (pending) return pending.command || !canAppend.value || pending.ready === false || !!pending.failure
  if (attached.value) return !snapshot.value?.ready || appending.value || !!warning.value
  return (supportsModels.value && readingPreference.value) || !!error.value || busy.value || state.value === 'running'
})
const hasContent = computed(() => !!p.view.draft.trim())
const showStop = computed(() => !!running.value && !hasContent.value)
const actionLabel = computed(() => showStop.value ? '停止生成' : running.value ? '追加' : '发送')
// Keep a blocked draft editable so it can be cleared to reveal Stop.
const inputDisabled = computed(() => disabled.value && !(running.value && p.view.draft))
function resize() {
  const el = composer.value
  if (el) {
    el.style.height = 'auto'
    el.style.height = el.scrollHeight + 'px'
  }
}
const commands = computed(() => p.data.commands?.[p.target.engine || ''] ?? {})
const suggesting = ref(false)
const selection = ref(0)
const menu = ref<HTMLElement>()
const matches = computed(() => {
  const prefix = p.view.draft.toLowerCase()
  if (!suggesting.value || disabled.value || running.value || !/^\/[a-z-]*$/.test(prefix)) return []
  return Object.entries(commands.value).filter(([name]) => name.startsWith(prefix))
})
function suggest() {
  selection.value = 0
  suggesting.value = true
}
function complete(name: string) {
  p.view.draft = name
  remember(name)
  composer.value?.focus()
  suggesting.value = false
  nextTick(resize)
}
const results = computed(() => {
  const groups = new Map<number, NonNullable<View['results']>>()
  if (error.value || p.target.reason) return groups
  const last = messages.value.at(-1)?.id ?? 0
  for (const result of p.view.results ?? []) {
    const key = Math.min(last, result.after)
    if (!groups.has(key)) groups.set(key, [])
    groups.get(key)!.push(result)
  }
  return groups
})
async function send() {
  const view = p.view
  const content = view.draft.trim()
  if (disabled.value || !content) return
  const target = p.target
  // Validate before queuing a follow-up. A rejected steer would also
  // interrupt delivery of the next messages on this turn.
  const name = content.startsWith('/') ? content.split(/\s/, 1)[0].toLowerCase() : ''
  const command = Object.hasOwn(commands.value, name)
  suggesting.value = false
  if (command && name.length !== content.length) {
    view.issue = '此命令不接受参数，请单独发送'
    return
  }
  if (!command && name.length === content.length && /^\/[a-z0-9_-]*$/.test(name)) {
    view.issue = '不支持该命令，输入 /help 查看可用命令'
    return
  }
  if (command && name === '/compact' && !target.thread && !view.pending) {
    view.issue = '请在已有会话中压缩上下文'
    return
  }
  if (command && running.value) {
    view.issue = '请等待当前回复结束后再发送命令'
    return
  }
  remember('')
  // A later send must never confirm an older, identical prompt.
  view.interrupted = undefined
  view.issue = ''
  view.draft = ''
  bottom()
  nextTick(resize)
  if (view.pending) {
    view.pending.questions.push({ id: clientId(), content, replies: [] })
    deliver(target, view.pending)
    composer.value?.focus()
    return
  }
  if (attached.value) {
    // Never turn a failed append into a fresh send, even if the CLI finished
    // between the last preview and this keystroke.
    appending.value = true
    try {
      await request('/native/steer', {
        ...binding(target), thread: target.thread, client_id: attached.value.id, message_id: clientId(), content,
      })
    } catch (e) {
      view.issue = (e as Error).message
      if (!view.draft) view.draft = content
      else (view.recovery ??= []).push(content)
    } finally {
      appending.value = false
      emit('refreshPermits')
      await nextTick()
      composer.value?.focus()
    }
    return
  }
  view.awaitingPage = false
  view.finishing = undefined
  const id = clientId()
  if (!target.thread && !command) view.submittedId = id
  view.pending = {
    startedAt: performance.now(), client_id: id, command,
    afterId: messages.value.at(-1)?.id ?? 0,
    questions: [{ id, content, attempted: true, sent: true, replies: [] }],
  }
  const pending = view.pending
  let thread: string | undefined
  let disconnected = false
  try {
    const reply = await sendNative(target, pending, command || !supportsModels.value ? undefined : view.selection)
    // Only a terminal success supersedes the last busy snapshot. The input
    // remains locked by busy until the native page itself has caught up.
    view.completedCalls ??= new Set()
    view.completedCalls.add(pending.client_id)
    view.awaitingPage = true
    thread = reply.thread
    if (reply.output !== undefined) {
      const result = {
        id: pending.client_id, command: name, content: reply.output,
        after: messages.value.at(-1)?.id ?? 0,
        time: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }),
      }
      view.results = [...(view.results ?? []).slice(-7), result]
    }
  } catch (e) {
    disconnected = e instanceof StreamInterrupted && !command
    if (!disconnected) {
      view.issue = (e as Error).message
      if (!view.draft) view.draft = content
      else (view.recovery ??= []).push(content)
    }
  } finally {
    pending.ready = false
    await pending.delivery
    // A successful write to the CLI does not guarantee a transcript entry
    // after a stop, broken connection or process failure.
    const created = disconnected ? interruptedSend(view, pending, target.thread) : thread
    if (!disconnected) {
      const recoverable = pending.questions.slice(1).filter((m) => !thread || !m.sent)
      if (recoverable.length) {
        (view.recovery ??= []).push(...recoverable.map((m) => m.content))
        view.issue ||= pending.failure || '本轮已结束，部分消息未发出。'
      }
    }
    if (thread && target.engine === 'codex' && !pending.detached && mounted) {
      view.finishing = { afterId: pending.afterId, questions: pending.questions, failure: pending.failure }
    }
    view.pending = undefined
    if (created && !target.thread) p.threadCreated(target, created)
    if (mounted) {
      if (created) emit('sent')
      await sync()
      await nextTick()
      resize()
      composer.value?.focus()
      if (view.issue) suggesting.value = false
    }
  }
}
function recover() {
  if (!p.view.recovery?.length || p.view.draft) return
  p.view.interrupted = undefined
  p.view.draft = p.view.recovery.shift()!
  nextTick(resize)
  composer.value?.focus()
}
async function manage() {
  const pending = p.view.pending
  const id = pending?.client_id ?? attached.value?.id
  if (!id) return
  if (pending) pending.ready = false
  try {
    await request('/native/stop', { ...binding(p.target), client_id: id })
    emit('refreshPermits')
    await sync()
  } catch (e) {
    p.view.issue = (e as Error).message
  }
}
function onAction(event: MouseEvent) {
  // A double-click on Send or Append must not also activate the new Stop button.
  if (event.detail > 1) return
  if (showStop.value) manage()
  else send()
}
function onKey(e: KeyboardEvent) {
  if (e.isComposing || e.keyCode === 229 || e.shiftKey) return
  const options = matches.value
  if (options.length) {
    if (e.key === 'Escape') {
      e.preventDefault()
      suggesting.value = false
      return
    }
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault()
      const step = e.key === 'ArrowDown' ? 1 : -1
      selection.value = (selection.value + options.length + step) % options.length
      nextTick(() => menu.value?.children[selection.value]?.scrollIntoView({ block: 'nearest' }))
      return
    }
    const name = options[selection.value]?.[0]
    if (name && (e.key === 'Tab' || (e.key === 'Enter' && p.view.draft.toLowerCase() !== name))) {
      e.preventDefault()
      complete(name)
      return
    }
  }
  if (e.key !== 'Enter') return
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
  () => messages.value.length || !p.target.thread,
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
    } else if (!welcome.value) bottom()
    if (!mounted || !contents.value) return
    observer?.disconnect()
    observer = new ResizeObserver(() => {
      if (following.value && !welcome.value) bottom()
    })
    observer.observe(contents.value)
    if (timeline.value) observer.observe(timeline.value)
  },
  { immediate: true },
)
onBeforeUnmount(() => {
  clearInterval(clock)
  mounted = false
  p.view.finishing = undefined
  const pending = p.view.pending
  if (pending && !pending.command && supportsPreview.value) {
    // Keep only in-flight input for delivery and failure recovery. Returning
    // to this view reads progress from the Worker, like a new browser.
    pending.detached = true
    for (const question of pending.questions) question.replies = []
  }
  observer?.disconnect()
  if (timeline.value) p.view.scroll = following.value ? undefined : position()
})
function focusAgent() {
  contents.value?.querySelector<HTMLInputElement>('.agent-choices input:checked')?.focus()
}
defineExpose({ sync, focusAgent })
</script>
<template>
  <section class="dialogue" aria-label="对话">
    <div v-if="historyError" class="error">{{ historyError }} <button @click="sync">重试</button></div>
    <template v-if="chat">
      <div v-if="!composing" class="current">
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
            {{ label(state, data.states) }}
          </span>
          <TurnTimer
            v-if="view.pending || permit?.startedAt !== undefined"
            :key="view.pending?.client_id ?? permit?.id"
            :permit="permit"
            :fallback="view.pending?.startedAt"
            @refresh="emit('refreshPermits')"
            @stopping="view.pending && (view.pending.ready = false)"
            @failure="view.issue = $event"
          />
          <div class="location" tabindex="0" :title="chat.path">{{ chat.path }}</div>
        </div>
        <div class="inline">
          <button class="btn" @click="emit('new', chat)"><Plus :size="15" />新会话</button>
        </div>
      </div>
      <div v-if="composing && !agentAvailable" class="advice">当前 Agent 不可用，请切换 Agent 或检查主机连接。</div>
      <div class="advice" v-if="filtered">
        当前对话在筛选范围外，发送目标不变。<button class="link" @click="emit('reset')">显示当前会话</button>
      </div>
      <div class="advice" v-if="busy && !running && !preview && !view.awaitingPage">该会话正在执行或等待核对。</div>
      <div v-if="warning" class="advice">{{ warning }}</div>
      <div v-if="attached && workerMinor !== undefined && workerMinor < 14" class="advice">
        恢复实时进度和追加消息需手动更新 Worker 至 2.14.0。
      </div>
      <div v-if="workerMinor !== undefined && workerMinor < 5" class="advice">
        当前 Worker 仍使用旧版工具限制。请管理员更新至 2.5.0 或更高版本，以使用主机上的 Agent 配置。
      </div>
      <div v-if="view.pending && workerMinor !== undefined && workerMinor < 11" class="advice">
        当前 Worker 到时会自动终止，请管理员更新到 2.11.0 或更高版本。
      </div>
      <div v-if="view.pending && workerMinor !== undefined && !canAppend" class="advice">
        连续发送需要管理员更新 Worker 至 2.7.0 或更高版本。
      </div>
      <div class="timeline-chat" ref="timeline" @scroll.passive="scroll">
        <div ref="contents" class="readable">
          <button v-if="more" class="link previous" :disabled="paging" @click="previous">
            加载更早的消息
          </button>
          <slot v-if="composing" name="unfinished" />
          <CommandResults :rows="results.get(0)" />
          <div v-if="composing" class="draft-target">
            <h2 v-if="welcome" class="welcome">随时可以开始。</h2>
            <div class="agent-choices" role="radiogroup" aria-label="会话 Agent">
              <label v-for="option in agentOptions" :key="option.value">
                <input
                  type="radio"
                  name="session-agent"
                  :value="option.value"
                  :checked="target.agent_id === option.value"
                  :disabled="option.disabled"
                  @change="emit('agent', option.value)"
                />
                {{ option.label }}
              </label>
            </div>
            <div class="destination">
              <span><Server :size="15" aria-label="主机" />{{ target.host_name }}</span>
              <span><Folder :size="15" aria-label="目录" />{{ target.path }}</span>
            </div>
            <small v-if="welcome">首条消息发出后，会话保存在主机上。拥有此目录和 Agent 权限的用户可查看并续聊。</small>
          </div>
          <template v-for="(m, i) in history" :key="m.id">
            <Message
              :m="m"
              :author="chat.agent_name"
              :continuation="continues(history[i - 1], m)"
              :now="now"
            />
            <CommandResults :rows="results.get(m.id)" />
          </template>
          <p v-if="attached && !preview" class="live">{{ attached.stopping ? '正在停止…' : '正在执行…' }}</p>
          <template v-if="preview">
            <template v-for="(question, index) in preview.questions" :key="question.id">
              <p class="pending-question">
                {{ question.content }}
                <small v-if="index">{{ question.sent ? '已发送' : preview.failure ? '未确认' : '待发送' }}</small>
              </p>
              <template v-for="(part, i) in question.replies" :key="i">
                <p v-if="part.kind === 'text'" class="live">{{ part.content }}</p>
                <small v-else>{{ part.content }}<br /></small>
              </template>
              <p v-if="!index && !question.replies.length" class="live">
                {{ preview.command ? '正在执行命令…' : '等待 Agent 回复…' }}
              </p>
            </template>
            <small v-if="preview.truncated">进度预览已截断，完成后请查看原生记录。</small>
          </template>
        </div>
      </div>
      <div class="input-area">
        <button v-if="!following" class="btn jump" @click="bottom"><ArrowDown :size="14" />回到最新</button>
        <div v-if="view.issue" class="error">
          {{ view.issue }}<button @click="view.issue = ''">关闭</button>
        </div>
        <div v-if="view.pending?.failure" class="error">{{ view.pending.failure }}</div>
        <div v-if="view.recovery?.length" class="advice">
          <span v-if="view.interrupted">连接中断，</span>{{ view.recovery.length }} 条消息未确认，请核对原生记录。
          <button class="link" :disabled="!!view.draft" @click="recover">取回到空输入框</button>
        </div>
        <AgentRequest
          v-if="prompt"
          :key="prompt.token"
          :prompt="prompt"
          endpoint="/native/answer"
          :binding="{ ...binding(target), client_id: view.pending?.client_id ?? attached?.id }"
          @accepted="answered"
        >
          <button
            class="btn push composer-action" aria-label="停止生成" title="停止生成"
            :disabled="attached?.stopping" @click="manage"
          >
            <Square :size="14" fill="currentColor" aria-hidden="true" />
          </button>
        </AgentRequest>
        <div v-else class="composer">
          <div v-if="matches.length" id="slash-menu" ref="menu" class="slash-menu" role="listbox" aria-label="命令建议">
            <button
              v-for="([name, hint], i) in matches"
              :key="name"
              :id="'slash-' + i"
              type="button"
              role="option"
              tabindex="-1"
              :aria-selected="selection === i"
              @mousedown.prevent
              @click="complete(name)"
            >
              <b>{{ name }}</b><span>{{ hint }}</span>
            </button>
          </div>
          <textarea
            ref="composer"
            autocomplete="off"
            aria-autocomplete="list"
            :aria-controls="matches.length ? 'slash-menu' : undefined"
            :aria-activedescendant="matches.length ? 'slash-' + selection : undefined"
            @focus="suggest"
            @blur="suggesting = false"
            aria-label="输入消息"
            v-model="view.draft"
            rows="1"
            :disabled="inputDisabled"
            :placeholder="running && canAppend ? '继续输入，Enter 追加消息' : '输入 / 查看命令，Shift + Enter 换行'"
            @input="input"
            @keydown="onKey"
          ></textarea>
          <div class="send-row">
            <ModelControls
              v-if="supportsModels"
              v-show="!running"
              v-model="view.selection"
              :target="target"
              :disabled="!!disabled || !!running"
            />
            <small><span v-if="target.thread && !running">主机原生会话 · </span>{{ view.draft.length }} 字符</small>
            <button
              :key="actionLabel"
              class="btn primary push composer-action"
              :aria-label="actionLabel"
              :title="actionLabel"
              :disabled="showStop ? attached?.stopping : disabled || !hasContent"
              @click="onAction"
            >
              <Square v-if="showStop" :size="14" fill="currentColor" aria-hidden="true" />
              <ArrowUp v-else :size="20" aria-hidden="true" />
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
.pending-question small {
  margin-left: 8px;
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
.draft-target {
  display: grid;
  justify-items: center;
  gap: var(--field-gap);
  text-align: center;
  overflow-wrap: anywhere;
}
.welcome {
  margin-top: clamp(24px, 14vh, 150px);
  font-size: 21px;
}
.agent-choices,
.destination {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px 12px;
  color: var(--body);
}
.agent-choices label,
.destination span {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  min-width: 0;
}
.agent-choices label {
  min-height: var(--field-height);
  padding: 6px 12px;
  border-radius: var(--field-radius);
  cursor: pointer;
}
.agent-choices input {
  margin: 0;
}
.agent-choices label:has(:focus-visible) {
  outline: 2px solid var(--brand);
  outline-offset: 2px;
}
.agent-choices label:has(:enabled):hover {
  background: var(--subtle);
}
.agent-choices label:has(:checked) {
  color: var(--brand);
  background: var(--brand-soft);
}
.agent-choices label:has(:disabled) {
  opacity: 0.6;
  cursor: not-allowed;
}
.destination {
  margin-top: 4px;
}
.destination svg {
  flex: none;
  color: var(--muted);
}
.draft-target small {
  margin-top: -8px;
  line-height: 1.6;
  text-wrap: balance;
}
@media (max-width: 500px) {
  .welcome {
    margin-top: clamp(12px, 100dvh - 720px, 72px);
  }
  .agent-choices {
    flex-direction: column;
    width: min(100%, 250px);
  }
}
.input-area {
  position: relative;
  padding-bottom: 16px;
}
.slash-menu {
  position: absolute;
  z-index: 5;
  bottom: calc(100% + 7px);
  left: 0;
  width: min(100%, 410px);
  max-height: min(32dvh, 280px);
  overflow: auto;
  overscroll-behavior: contain;
  background: var(--popover);
  border: 1px solid var(--line);
  border-radius: 12px;
  box-shadow: var(--shadow);
  padding: 5px;
}
.slash-menu button {
  display: grid;
  grid-template-columns: 80px 1fr;
  width: 100%;
  min-height: 40px;
  text-align: left;
  border-radius: 8px;
  padding: 7px 10px;
  color: var(--body);
}
.slash-menu b {
  color: var(--brand);
}
.slash-menu button[aria-selected="true"] {
  background: var(--brand-soft);
}
@media (hover: hover) {
  .slash-menu button:hover {
    background: var(--secondary);
  }
}
.composer {
  position: relative;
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
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 8px;
}
.send-row small {
  min-width: 0;
  overflow-wrap: anywhere;
}
.composer-action {
  flex: none;
  width: 36px;
  height: 36px;
  padding: 0;
  border: 0;
  border-radius: 50%;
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
