<script setup lang="ts">
import { ref, watch } from 'vue'
import { Monitor, Moon, Sun, UserRound } from 'lucide-vue-next'
import type { User } from './account'

defineProps<{ user: User }>()
const emit = defineEmits<{ profile: [] }>()
const options = [
  { value: 'system', label: '跟随系统', icon: Monitor },
  { value: 'light', label: '浅色', icon: Sun },
  { value: 'dark', label: '深色', icon: Moon },
] as const
const theme = ref(document.documentElement.dataset.theme ?? 'system')
const container = ref<HTMLElement>()
const trigger = ref<HTMLButtonElement>()
const expanded = ref(false)

function select(value: (typeof options)[number]['value']) {
  theme.value = value
  const root = document.documentElement
  if (value === 'system') delete root.dataset.theme
  else root.dataset.theme = value
  try {
    localStorage.setItem('lumine.theme', value)
  } catch {
    // The selection still applies for this page when storage is disabled.
  }
}

function close() {
  expanded.value = false
  trigger.value?.focus()
}

function openProfile() {
  close()
  emit('profile')
}

watch(expanded, (open, _, onCleanup) => {
  if (!open) return
  function dismiss(event: Event) {
    if (!container.value?.contains(event.target as Node)) expanded.value = false
  }
  function escape(event: KeyboardEvent) {
    if (event.key === 'Escape') close()
  }
  document.addEventListener('pointerdown', dismiss)
  document.addEventListener('focusin', dismiss)
  document.addEventListener('keydown', escape)
  onCleanup(() => {
    document.removeEventListener('pointerdown', dismiss)
    document.removeEventListener('focusin', dismiss)
    document.removeEventListener('keydown', escape)
  })
})
</script>

<template>
  <div ref="container" class="account">
    <button
      ref="trigger"
      class="avatar"
      aria-label="账号菜单"
      :title="user.username"
      :aria-expanded="expanded"
      aria-controls="account-menu"
      @click="expanded = !expanded"
    >
      <img v-if="user.avatarUrl" :src="user.avatarUrl" alt="" />
      <template v-else>{{ Array.from(user.username)[0]?.toUpperCase() }}</template>
    </button>
    <div v-show="expanded" id="account-menu" class="dropdown">
      <strong class="truncate">{{ user.username }}</strong>
      <small class="truncate">{{ user.email }}</small>
      <button @click="openProfile"><UserRound :size="16" />个人资料</button>
      <fieldset>
        <legend>主题</legend>
        <label v-for="option in options" :key="option.value">
          <component :is="option.icon" :size="16" />{{ option.label }}
          <input
            type="radio"
            name="theme"
            :value="option.value"
            :checked="theme === option.value"
            @change="select(option.value)"
          />
        </label>
      </fieldset>
    </div>
  </div>
</template>

<style scoped>
.account {
  position: relative;
  margin-left: 15px;
  flex: none;
  display: flex;
}
.dropdown {
  position: absolute;
  z-index: 4;
  top: calc(100% + 10px);
  right: 0;
  width: min(226px, 92vw);
  max-height: calc(100dvh - 72px);
  overflow-y: auto;
  background: var(--popover);
  border: 1px solid var(--line);
  border-radius: 14px;
  padding: 9px;
  box-shadow: var(--shadow);
}
.truncate {
  display: block;
  padding: 4px 10px 0;
}
small {
  margin-bottom: 9px;
}
.dropdown button,
label {
  display: flex;
  align-items: center;
  justify-content: flex-start;
  width: 100%;
  gap: 10px;
  border-radius: 8px;
  padding: 11px 10px;
  cursor: pointer;
}
.dropdown button:hover,
label:hover,
label:has(:checked) {
  background: var(--brand-soft);
  color: var(--brand);
}
fieldset {
  margin: 7px 0 0;
  padding: 0;
  border: 0;
  border-top: 1px solid var(--line);
}
legend {
  float: left;
  width: 100%;
  font-size: 12px;
  color: var(--muted);
  padding: 10px 10px 5px;
}
input {
  margin: 0 0 0 auto;
  cursor: pointer;
}
@media (max-width: 760px) {
  .account {
    margin-left: 8px;
  }
}
</style>
