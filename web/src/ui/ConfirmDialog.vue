<script setup lang="ts">
import { onBeforeUnmount, ref, useId } from 'vue'
import { CircleAlert } from 'lucide-vue-next'

defineProps<{ cancelLabel?: string; confirmLabel?: string }>()
const dialog = ref<HTMLDialogElement>()
const heading = useId()
const title = ref('')
const message = ref('')
let resolve: ((confirmed: boolean) => void) | undefined
function ask(action: string, detail: string) {
  if (!dialog.value || resolve) return Promise.resolve(false)
  title.value = action
  message.value = detail
  dialog.value.returnValue = ''
  dialog.value.showModal()
  return new Promise<boolean>((done) => {
    resolve = done
  })
}
function finish(confirmed = false) {
  resolve?.(confirmed)
  resolve = undefined
}
onBeforeUnmount(() => finish())
defineExpose({ ask })
</script>

<template>
  <dialog
    ref="dialog"
    class="confirm pad"
    :aria-labelledby="heading"
    :aria-describedby="heading + '-message'"
    @close="finish(dialog?.returnValue === 'confirm')"
  >
    <h2 class="inline" :id="heading"><CircleAlert :size="20" />{{ title }}</h2>
    <p :id="heading + '-message'">{{ message }}</p>
    <div class="row">
      <button type="button" autofocus class="btn" @click="dialog?.close()">{{ cancelLabel || '取消' }}</button>
      <button type="button" class="btn primary" @click="dialog?.close('confirm')">{{ confirmLabel || title }}</button>
    </div>
  </dialog>
</template>

<style scoped>
.confirm {
  width: min(420px, 92%);
  overflow-wrap: anywhere;
}
h2 svg {
  color: var(--brand);
}
.row {
  justify-content: flex-end;
  margin-top: var(--action-gap);
}
</style>
