import { nextTick, onUnmounted, ref, watch, type ComputedRef } from 'vue'
import type { Directory } from './types'

export function useDirectoryDrag(rows: ComputedRef<Directory[]>, move: (from: number, to: number) => void) {
  const directoryList = ref<HTMLElement>()
  const drag = ref<{ pointer: number; from: number; to: number; startY?: number }>()
  let frame = 0

  function cancelDrag() {
    cancelAnimationFrame(frame)
    drag.value = undefined
  }

  // Polling replaces row objects; only cancel when the visible IDs or their order change.
  watch([directoryList, () => rows.value.map((d) => d.id).join(',')], cancelDrag)
  onUnmounted(cancelDrag)

  function startDrag(e: PointerEvent, index: number) {
    if (!e.isPrimary || e.button !== 0 || drag.value) return
    const grip = e.currentTarget as HTMLElement
    grip.focus({ preventScroll: true })
    grip.setPointerCapture(e.pointerId)
    drag.value = { pointer: e.pointerId, from: index, to: index, startY: e.clientY }
  }

  function trackDrag(e: PointerEvent) {
    const list = directoryList.value
    if (!list || drag.value?.pointer !== e.pointerId) return
    // A small wobble on a grip near the edge must not start auto-scroll.
    if (drag.value.startY !== undefined) {
      if (Math.abs(e.clientY - drag.value.startY) < 5) return
      drag.value.startY = undefined
    }
    cancelAnimationFrame(frame)
    const { top, bottom, left, right } = list.getBoundingClientRect()
    const { clientX: x, clientY: y } = e
    if (x < left || x > right || y < top || y > bottom) {
      drag.value.to = -1
      return
    }

    // Continue scrolling while the pointer rests against the edge of a long list.
    const step = y < top + 32 ? -8 : y > bottom - 32 ? 8 : 0
    if (step && e.type === 'pointermove') {
      const before = list.scrollTop
      list.scrollTop += step
      if (list.scrollTop !== before) frame = requestAnimationFrame(() => trackDrag(e))
    }
    const items = list.children
    let target = 0
    while (target < items.length - 1 && y > items[target].getBoundingClientRect().bottom) target++
    drag.value.to = target
  }

  function endDrag(e: PointerEvent) {
    if (drag.value?.pointer !== e.pointerId) return
    trackDrag(e)
    const { from, to } = drag.value
    cancelDrag()
    move(from, to)
  }

  async function moveByKey(e: KeyboardEvent, index: number, step: number) {
    const grip = e.currentTarget as HTMLElement
    cancelDrag()
    move(index, index + step)
    await nextTick()
    grip.focus()
    grip.scrollIntoView({ block: 'nearest' })
  }

  return { directoryList, drag, startDrag, trackDrag, endDrag, cancelDrag, moveByKey }
}
