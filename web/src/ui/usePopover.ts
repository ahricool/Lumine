import { nextTick, onBeforeUnmount, ref, useId } from 'vue'

// Keep menus above scrolling panels and modal dialogs without leaving their focus scope.
export function usePopover() {
  const id = useId()
  const trigger = ref<HTMLButtonElement>()
  const panel = ref<HTMLElement>()
  const expanded = ref(false)

  function position() {
    const el = panel.value
    const rect = trigger.value?.getBoundingClientRect()
    if (!el || !rect || !expanded.value) return
    const edge = 8
    const width = document.documentElement.clientWidth
    const height = window.innerHeight
    const below = height - rect.bottom - edge
    const above = rect.top - edge
    el.style.minWidth = Math.min(rect.width, width - 2 * edge) + 'px'
    const up = below < Math.min(el.scrollHeight + 8, 320) && above > below
    el.style.maxHeight = Math.min(320, Math.max(0, (up ? above : below) - 6)) + 'px'
    el.style.left = Math.max(edge, Math.min(rect.left, width - edge - el.offsetWidth)) + 'px'
    el.style.top = (up ? rect.top - el.offsetHeight - 6 : rect.bottom + 6) + 'px'
  }

  function close() {
    if (panel.value?.matches(':popover-open')) panel.value.hidePopover()
  }
  function scroll(event: Event) {
    if (!trigger.value || !(event.target instanceof Node) || !event.target.contains(trigger.value)) return
    const rect = trigger.value.getBoundingClientRect()
    const bounds = event.target instanceof Element ? event.target.getBoundingClientRect() : null
    if (rect.bottom < (bounds?.top ?? 0) || rect.top > (bounds?.bottom ?? window.innerHeight)) close()
    else position()
  }
  function detach() {
    window.removeEventListener('resize', position)
    document.removeEventListener('scroll', scroll, true)
    trigger.value?.closest('dialog')?.removeEventListener('close', close)
  }
  function toggle(event: Event) {
    expanded.value = (event as ToggleEvent).newState === 'open'
    if (!expanded.value) return detach()
    nextTick(position)
    window.addEventListener('resize', position)
    document.addEventListener('scroll', scroll, true)
    trigger.value?.closest('dialog')?.addEventListener('close', close)
  }
  onBeforeUnmount(detach)
  return { id, trigger, panel, expanded, toggle, close, position }
}
