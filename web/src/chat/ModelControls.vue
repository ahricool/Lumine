<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { request } from '../account'
import AppSelect from '../ui/AppSelect.vue'
import { binding } from './stream'
import type { Chat, ModelChoice } from './types'

type Model = { model: string; label: string; efforts: string[]; fast: boolean }
const p = defineProps<{ target: Chat; disabled: boolean }>()
const choice = defineModel<ModelChoice | null>()
const rows = ref<Model[]>([])
const loading = ref(false)
const error = ref('')
const current = computed(() => rows.value.find((row) => row.model === choice.value?.model))
const modelOptions = computed(() => {
  const options = rows.value.map((row) => ({
    value: row.model, label: row.label, disabled: false,
  }))
  if (choice.value && !current.value)
    options.unshift({ value: choice.value.model, label: choice.value.model, disabled: true })
  if (loading.value) options.push({ value: '', label: '正在读取主机模型…', disabled: true })
  return [{ value: null, label: '默认模型' }, ...options]
})
const efforts = computed(() => current.value?.efforts ?? [])
const unavailable = computed(() => {
  const selected = choice.value
  return selected && (!current.value || (selected.effort && !efforts.value.includes(selected.effort))
    || (selected.fast !== null && !current.value.fast))
})
const effortOptions = computed(() => [
  { value: null, label: '默认强度' },
  ...efforts.value.map((value) => ({ value, label: value })),
])
const speeds = [
  { value: null, label: '默认速度' },
  { value: false, label: '标准' },
  { value: true, label: 'Fast · 额外用量' },
]
async function load() {
  if (loading.value || p.disabled) return
  loading.value = true
  error.value = ''
  try {
    rows.value = (await request('/native/models', binding(p.target))).models
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    loading.value = false
  }
}
function select(model: unknown) {
  choice.value = typeof model === 'string' ? { model, effort: null, fast: null } : null
}
// No CLI startup on opening an untouched conversation.
watch(() => [choice.value, p.disabled], () => {
  if (choice.value && !rows.value.length) load()
}, { immediate: true })
</script>

<template>
  <div class="model-controls">
    <AppSelect
      label="会话模型" :model-value="choice?.model ?? null" :options="modelOptions"
      :disabled="disabled" @open="load" @update:model-value="select"
    />
    <AppSelect
      v-if="choice && efforts.length" label="推理强度" :model-value="choice.effort"
      :disabled="disabled" :options="effortOptions"
      @update:model-value="choice = { ...choice, effort: typeof $event === 'string' ? $event : null }"
    />
    <AppSelect
      v-if="choice && current?.fast" label="响应速度" :model-value="choice.fast"
      :disabled="disabled" :options="speeds"
      @update:model-value="choice = { ...choice, fast: typeof $event === 'boolean' ? $event : null }"
    />
    <small v-if="choice && !current">
      {{ choice.effort || '默认强度' }} · {{ speeds.find((s) => s.value === choice?.fast)?.label }}
    </small>
    <small v-if="error" role="alert">{{ error }}，重新打开模型列表可重试。</small>
    <small v-else-if="!loading && !disabled && unavailable" role="alert">
      原设置已不可用，请重新选择模型。
    </small>
  </div>
</template>

<style scoped>
.model-controls {
  display: flex;
  gap: 6px;
  align-items: center;
  flex-wrap: wrap;
  min-width: 0;
  max-width: 100%;
}
.model-controls :deep(.field-select) {
  flex: 0 1 auto;
  width: auto;
  max-width: 100%;
  min-width: 0;
  height: 34px;
  font-size: 13px;
  padding-inline: 8px;
  gap: 6px;
  border: 0;
  background: transparent;
}
.model-controls :deep(.field-select:enabled:hover) {
  background: var(--secondary);
}
.model-controls :deep(.field-select[aria-expanded="true"]) {
  color: var(--brand);
  background: var(--brand-soft);
}
.model-controls :deep(.field-select[aria-expanded="true"]:not(:focus-visible)) {
  outline: none;
}
.model-controls small[role="alert"] {
  color: var(--brand);
  overflow-wrap: anywhere;
}
</style>
