<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { Check, ChevronDown } from 'lucide-vue-next'
import { usePopover } from './usePopover'

defineOptions({ inheritAttrs: false })
type Value = string | number | boolean | null
const props = defineProps<{
  label: string
  options: { value: Value; label: string; disabled?: boolean }[]
  disabled?: boolean
  required?: boolean
}>()
const model = defineModel<Value>()
const emit = defineEmits<{ change: []; open: [] }>()
const { id, trigger, panel, expanded, toggle, close, position } = usePopover()
const selected = computed(() => props.options.findIndex((o) => o.value === model.value))
const cursor = ref(-1)
const enabled = computed(() => props.options.flatMap((o, i) => (o.disabled ? [] : [i])))
let search = ''
let lastKey = 0

function highlight(i: number) {
  cursor.value = i
  nextTick(() => {
    const list = panel.value
    const row = list?.children[i] as HTMLElement | undefined
    if (!list || !row) return
    if (row.offsetTop < list.scrollTop) list.scrollTop = row.offsetTop
    else if (row.offsetTop + row.offsetHeight > list.scrollTop + list.clientHeight)
      list.scrollTop = row.offsetTop + row.offsetHeight - list.clientHeight
  })
}
watch(expanded, (open) => {
  search = ''
  if (!open) return
  emit('open')
  highlight(enabled.value.includes(selected.value) ? selected.value : (enabled.value[0] ?? -1))
})
watch(
  () => props.options,
  (options, previous) => {
    if (!expanded.value) return
    // A poll can insert, remove or reorder items while the user is navigating.
    const item = previous[cursor.value]
    const index = item
      ? options.findIndex((o) => !o.disabled && o.value === item.value)
      : (enabled.value[0] ?? -1)
    if (item && index < 0) return close()
    if (index !== cursor.value) highlight(index)
    nextTick(position)
  },
)
watch(
  () => props.disabled,
  (disabled) => {
    if (disabled) close()
  },
)
function pick(i: number) {
  const item = props.options[i]
  if (!item || item.disabled || props.disabled || !expanded.value) return
  if (item.value !== model.value) {
    model.value = item.value
    emit('change')
  }
  close()
  trigger.value?.focus({ preventScroll: true })
}
function keyboard(event: KeyboardEvent) {
  const { key } = event
  if (event.altKey || event.ctrlKey || event.metaKey || event.isComposing) return
  if (key === 'Tab') return close()
  if (key === 'Escape') {
    if (expanded.value) {
      event.preventDefault()
      event.stopPropagation()
      close()
    }
    return
  }
  const items = enabled.value
  if (!items.length) return
  if (key === 'Enter' || key === ' ') {
    if (expanded.value) {
      event.preventDefault()
      pick(cursor.value)
    }
    return
  }
  if (!['Home', 'End', 'ArrowDown', 'ArrowUp'].includes(key) && key.length !== 1) return
  event.preventDefault()
  const from = expanded.value ? cursor.value : selected.value
  if (!expanded.value) panel.value?.showPopover()
  const index = items.indexOf(from)
  let next = from
  if (key === 'Home') next = items[0]
  else if (key === 'End') next = items.at(-1)!
  else if (key === 'ArrowDown') next = items[(index + 1) % items.length]
  else if (key === 'ArrowUp') next = items[index > 0 ? index - 1 : items.length - 1]
  else {
    const now = Date.now()
    search = (now - lastKey > 600 ? '' : search) + key.toLowerCase()
    lastKey = now
    next = items.find((i) => props.options[i].label.toLowerCase().startsWith(search)) ?? from
  }
  nextTick(() => highlight(next))
}
</script>

<template>
  <button
    ref="trigger"
    v-bind="$attrs"
    type="button"
    class="field-select"
    role="combobox"
    :aria-label="label"
    :aria-controls="id"
    :aria-expanded="expanded"
    :aria-required="required"
    :aria-activedescendant="expanded && cursor >= 0 ? id + '-' + cursor : undefined"
    :popovertarget="id"
    :disabled="disabled"
    :data-value="model"
    @keydown="keyboard"
  >
    <span class="truncate">{{ options[selected]?.label || '请选择' }}</span>
    <ChevronDown :size="15" />
  </button>
  <div
    :id="id"
    ref="panel"
    class="field-popup select-menu"
    popover="auto"
    role="listbox"
    :aria-label="label + '选项'"
    @beforetoggle="toggle"
    @toggle="position"
    @mousedown.prevent
    @click.stop.prevent
  >
    <template v-if="expanded">
      <div
        v-for="(item, i) in options"
        :key="String(item.value)"
        :id="id + '-' + i"
        role="option"
        :aria-selected="selected === i"
        :aria-disabled="!!item.disabled"
        :data-value="item.value"
        :class="{ highlight: cursor === i }"
        @pointermove="!item.disabled && (cursor = i)"
        @click="pick(i)"
      >
        <span>{{ item.label }}</span
        ><Check v-if="selected === i" :size="15" />
      </div>
      <small v-if="!options.length">暂无可选项</small>
    </template>
  </div>
</template>
