<script setup lang="ts">
import { computed } from 'vue'
import { messageTime } from './messageTime'
import type { ChatMessage } from './types'
import { markdown } from './markdown'

const p = defineProps<{
  m: ChatMessage
  author: string
  continuation: boolean
  now: number
}>()
const rendered = computed(() => markdown(p.m))
const time = computed(() => messageTime(p.m.created_at, p.now))
</script>
<template>
  <article class="chat-message" :class="{ continuation }" :data-role="m.role" :data-message-id="m.id">
    <div v-if="!continuation" class="attribution">
      <b>{{ m.role === 'user' ? '我' : author }}</b>
    </div>
    <div v-if="m.role === 'user'" data-content class="question">{{ m.content }}</div>
    <div v-else-if="m.content" data-content class="reply" v-html="rendered"></div>
    <div v-if="time" class="links">
      <time :datetime="m.created_at" :title="time.full">{{ time.label }}</time>
    </div>
  </article>
</template>
<style scoped>
.chat-message {
  padding: 8px 0;
  font-size: 15px;
  line-height: 1.75;
  overflow-wrap: anywhere;
  min-width: 0;
}
.continuation {
  padding-top: 0;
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
  margin-top: 2px;
  gap: 14px;
}
.attribution {
  margin-bottom: 3px;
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
  padding: 8px 14px;
  border-radius: 14px 3px 14px 14px;
  max-width: 90%;
  white-space: pre-wrap;
}
.reply {
  min-width: 0;
  overflow: auto;
}
.reply :deep(p) {
  color: var(--body);
  margin: 0.45em 0;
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
.reply > :deep(:first-child) {
  margin-top: 0;
}
.reply > :deep(:last-child) {
  margin-bottom: 0;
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
