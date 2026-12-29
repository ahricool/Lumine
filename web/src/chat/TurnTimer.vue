<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { Timer } from 'lucide-vue-next'
import { request } from '../account'
import ConfirmDialog from '../ui/ConfirmDialog.vue'
import type { Permit } from './types'

const props = defineProps<{ permit?: Permit; fallback?: number }>()
const emit = defineEmits<{ refresh: []; stopping: []; failure: [string] }>()
const now = ref(performance.now())
const clock = window.setInterval(() => (now.value = performance.now()), 1000)
onBeforeUnmount(() => clearInterval(clock))
const seconds = computed(() =>
  Math.max(0, Math.floor((now.value - (props.permit?.startedAt ?? props.fallback ?? now.value)) / 1000)),
)
const duration = computed(() => {
  const s = seconds.value
  return [Math.floor(s / 3600), Math.floor(s / 60) % 60, s % 60]
    .map((n) => String(n).padStart(2, '0')).join(':')
})
const dialog = ref<InstanceType<typeof ConfirmDialog>>()
const answered = ref(false)
const overdue = computed(() => !answered.value && props.permit?.remind_after != null &&
  seconds.value >= props.permit.remind_after)

watch(dialog, async (box) => {
  const call = props.permit
  if (!box || !call) return
  const stop = await box.ask('是否终止本次执行？', '已达到提醒时间。不做选择将继续执行。')
  // A receipt, a change of session or another tab can close the dialog.
  if (dialog.value !== box || props.permit?.id !== call.id || !overdue.value) return
  answered.value = true
  try {
    const result = await request(stop ? '/native/stop' : '/native/continue', {
      client_id: call.id,
      directory_id: call.directory_id,
      agent_id: call.agent_id,
      ...(stop && { from_reminder: true }),
    })
    if (result.requested) emit('stopping')
  } catch (e) {
    emit('failure', (e as Error).message)
  } finally {
    emit('refresh')
  }
})
</script>

<template>
  <span class="turn-time" role="timer"><Timer :size="14" />已执行 {{ duration }}</span>
  <ConfirmDialog v-if="overdue" ref="dialog" cancel-label="否，继续执行" confirm-label="是，终止" />
</template>

<style scoped>
.turn-time {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  color: var(--muted);
  font-size: 13px;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
</style>
