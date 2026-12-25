<script setup lang="ts">
import { ref } from 'vue'
import { request } from '../account'
import type { AgentPrompt } from './types'

const p = defineProps<{ prompt: AgentPrompt; endpoint: string; binding: Record<string, unknown> }>()
const emit = defineEmits<{ accepted: [token: string] }>()
const reply = ref('')
const busy = ref(false)
const error = ref('')

async function answer(choice: 'allow' | 'deny' | 'answer') {
  if (busy.value) return
  const token = p.prompt.token
  busy.value = true
  try {
    await request(p.endpoint, {
      ...p.binding,
      token,
      choice,
      text: choice === 'answer' ? reply.value : '',
    })
    emit('accepted', token)
  } catch (e) {
    busy.value = false
    error.value = (e as Error).message
  }
}
</script>
<template>
  <div class="agent-prompt" role="group" aria-label="Agent 请求">
    <strong>{{ prompt.title }}</strong>
    <div class="detail">{{ prompt.detail }}</div>
    <template v-if="prompt.question">
      <div class="choices" v-if="prompt.options.length">
        <button v-for="option in prompt.options" :key="option" class="btn" :disabled="busy" @click="reply = option">
          {{ option }}
        </button>
      </div>
      <textarea v-model="reply" :disabled="busy" aria-label="回答 Agent" placeholder="输入回答" maxlength="16000" />
    </template>
    <div v-if="error" class="error">{{ error }}</div>
    <div class="choices">
      <button class="btn" :disabled="busy" @click="answer('deny')">拒绝</button>
      <button v-if="prompt.question" class="btn primary" :disabled="busy || !reply.trim()" @click="answer('answer')">提交回答</button>
      <button v-else class="btn primary" :disabled="busy" @click="answer('allow')">允许本次请求</button>
      <slot />
    </div>
  </div>
</template>
<style scoped>
.agent-prompt {
  border: 1px solid var(--control-line);
  padding: 12px 14px;
  border-radius: 16px;
  background: var(--subtle);
  max-height: 40dvh;
  overflow: auto;
  display: grid;
  gap: 10px;
  overflow-wrap: anywhere;
}
.agent-prompt .detail {
  white-space: pre-wrap;
  max-height: 18dvh;
  overflow: auto;
}
.choices {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.choices .btn {
  white-space: normal;
  height: auto;
  min-height: 34px;
  max-width: 100%;
}
.agent-prompt textarea {
  height: 56px;
  width: 100%;
}
</style>
