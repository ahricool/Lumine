import { computed, ref, shallowRef, watch, type ComputedRef } from 'vue'
import { ApiError, request } from '../account'
import { binding } from './stream'
import type { Chat, Permit, Preview } from './types'

type Snapshot = Preview & { version: number; ready: boolean }

// Only the mounted conversation subscribes. Each response replaces the current
// display, so neither reconnects nor missed updates need a local replay log.
export function useLiveTurn(
  target: Chat,
  call: ComputedRef<Permit | undefined>,
  supported: ComputedRef<boolean>,
  refresh: () => void,
) {
  const snapshot = shallowRef<Snapshot>()
  const warning = ref('')
  const key = computed(() => supported.value && call.value?.thread && !call.value.stopping
    ? call.value.id : undefined)
  watch(key, (id, _, cleanup) => {
    snapshot.value = undefined
    warning.value = ''
    const thread = call.value?.thread
    if (!id || !thread) return
    let disposed = false
    let timer: number | undefined
    let loading = false
    async function update() {
      clearTimeout(timer)
      if (loading || document.hidden || disposed) return
      loading = true
      try {
        const result = await request('/native/preview', {
          ...binding(target), thread, client_id: id, known: snapshot.value?.version,
        })
        if (disposed) return
        if (!result.unchanged) snapshot.value = result
        warning.value = ''
      } catch (err) {
        if (disposed) return
        if (err instanceof ApiError && (err.status === 403 || err.status === 409)) {
          snapshot.value = undefined
          refresh()
        } else {
          warning.value = '进度同步中断，正在重连…'
        }
      } finally {
        loading = false
        if (!disposed) timer = window.setTimeout(update, warning.value ? 2500 : 850)
      }
    }
    document.addEventListener('visibilitychange', update)
    cleanup(() => {
      disposed = true
      clearTimeout(timer)
      document.removeEventListener('visibilitychange', update)
    })
    update()
  }, { immediate: true })
  return { snapshot, warning }
}
