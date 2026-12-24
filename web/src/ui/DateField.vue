<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { CalendarDays, ChevronLeft, ChevronRight } from 'lucide-vue-next'
import { usePopover } from './usePopover'

defineProps<{ label: string; placeholder: string }>()
const model = defineModel<string>({ required: true })
const { trigger, panel, id, expanded, toggle, close } = usePopover()
const cursor = ref(new Date())
const today = ref(new Date())
const weekdays = ['一', '二', '三', '四', '五', '六', '日']
const dates = computed(() => {
  const year = cursor.value.getFullYear(),
    month = cursor.value.getMonth()
  const offset = (new Date(year, month, 1).getDay() + 6) % 7
  return Array.from({ length: 42 }, (_, i) => new Date(year, month, i + 1 - offset))
})
function iso(date: Date) {
  return [
    date.getFullYear(),
    String(date.getMonth() + 1).padStart(2, '0'),
    String(date.getDate()).padStart(2, '0'),
  ].join('-')
}
function leave(e: FocusEvent) {
  if (
    e.relatedTarget instanceof Node &&
    !panel.value?.contains(e.relatedTarget) &&
    e.relatedTarget !== trigger.value
  )
    close()
}
function focusDay() {
  nextTick(() => panel.value?.querySelector<HTMLElement>('[tabindex="0"]')?.focus({ preventScroll: true }))
}
watch(expanded, (open) => {
  if (!open) return
  today.value = new Date()
  cursor.value = model.value ? new Date(model.value + 'T00:00:00') : today.value
})
function month(step: number) {
  cursor.value = new Date(cursor.value.getFullYear(), cursor.value.getMonth() + step, 1)
}
function pick(date?: Date) {
  model.value = date ? iso(date) : ''
  close()
  trigger.value?.focus({ preventScroll: true })
}
function move(e: KeyboardEvent) {
  const steps: Record<string, number> = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 }
  if (e.key === 'PageUp' || e.key === 'PageDown') month(e.key === 'PageUp' ? -1 : 1)
  else if (steps[e.key]) {
    const d = new Date(cursor.value)
    d.setDate(d.getDate() + steps[e.key])
    cursor.value = d
  } else return
  e.preventDefault()
  focusDay()
}
</script>

<template>
  <button
    type="button"
    class="field-select date-field"
    :aria-label="label"
    aria-haspopup="dialog"
    :aria-expanded="expanded"
    :aria-controls="id"
    ref="trigger"
    :popovertarget="id"
    @keydown="expanded && move($event)"
  >
    <CalendarDays :size="15" />{{ model || placeholder }}
  </button>
  <div
    ref="panel"
    :id="id"
    class="field-popup calendar"
    popover="auto"
    role="dialog"
    :aria-label="label"
    @beforetoggle="toggle"
    @toggle="expanded && focusDay()"
    @focusout="leave"
  >
    <div class="row">
      <button type="button" aria-label="上个月" @click="month(-1)"><ChevronLeft :size="16" /></button>
      <strong aria-live="polite">{{ cursor.getFullYear() }} 年 {{ cursor.getMonth() + 1 }} 月</strong>
      <button type="button" aria-label="下个月" @click="month(1)"><ChevronRight :size="16" /></button>
    </div>
    <div class="days" @keydown="move">
      <small v-for="day in weekdays" :key="day">{{ day }}</small>
      <button
        v-for="day in dates"
        :key="iso(day)"
        type="button"
        :aria-label="iso(day)"
        :tabindex="iso(day) === iso(cursor) ? 0 : -1"
        :aria-pressed="model === iso(day)"
        :aria-current="iso(day) === iso(today) ? 'date' : undefined"
        :class="{ muted: day.getMonth() !== cursor.getMonth() }"
        @click="pick(day)"
      >
        {{ day.getDate() }}
      </button>
    </div>
    <div class="row">
      <button type="button" @click="pick()">清除</button>
      <button type="button" class="link" @click="pick(today)">今天</button>
    </div>
  </div>
</template>

<style scoped>
.calendar {
  width: 286px;
  padding: 8px 12px;
}
.calendar .row {
  justify-content: space-between;
}
.calendar button,
.days small {
  height: 32px;
  border-radius: 7px;
  padding: 0 6px;
}
.days {
  display: grid;
  grid-template-columns: repeat(7, 1fr);
  text-align: center;
}
.days small {
  line-height: 32px;
}
.calendar button:hover {
  background: var(--brand-soft);
  color: var(--brand);
}
.days [aria-current] {
  box-shadow: inset 0 0 0 1px var(--brand);
}
.days [aria-pressed='true'] {
  background: var(--brand);
  color: var(--on-brand);
}
</style>
