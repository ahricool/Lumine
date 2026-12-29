import type { ChatMessage, Pending, View } from './types'

// Keep one queue in submission order. Only the attempted prefix of this
// particular request may be confirmed by later transcript updates.
export function interruptedSend(view: View, pending: Pending, thread?: string) {
  view.recovery ??= []
  const queue = view.recovery
  const offset = queue.length
  for (const question of pending.questions) queue.push(question.content)

  const nativeId = pending.nativeId
  if (!nativeId || (thread && (thread !== nativeId || !pending.afterId))) {
    view.issue = '连接中断，请先核对主机上的会话记录。'
    return
  }
  view.interrupted = {
    thread: nativeId,
    afterId: pending.afterId,
    offset,
    count: pending.questions.filter((m) => m.attempted).length,
  }
  return nativeId
}

// Never search for a matching string elsewhere in history. A short page,
// skipped ID or different user message leaves the rest available to recover.
export function reconcile(view: View, thread: string | undefined, rows: ChatMessage[]) {
  const check = view.interrupted
  const queue = view.recovery
  if (!check || !queue || check.thread !== thread) return
  let id = check.afterId
  let matched = 0
  for (const row of rows) {
    if (row.id <= check.afterId) continue
    if (row.id !== id + 1) break
    id = row.id
    if (row.role !== 'user') continue
    if (row.content !== queue[check.offset + matched]) break
    check.afterId = row.id
    if (++matched === check.count) break
  }
  if (!matched) return
  queue.splice(check.offset, matched)
  check.count -= matched
  if (!check.count) view.interrupted = undefined
}
