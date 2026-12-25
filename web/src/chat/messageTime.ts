import type { ChatMessage } from './types'

const minute = 60_000
const localTime = new Intl.DateTimeFormat('sv-SE', { dateStyle: 'short', timeStyle: 'medium' })

export function continues(previous: ChatMessage | undefined, current: ChatMessage) {
  if (previous?.role !== 'assistant' || current.role !== 'assistant') return false
  // Native sessions have one Agent. Some older CLI histories omit all times.
  if (!previous.created_at && !current.created_at) return true
  const gap = Date.parse(current.created_at) - Date.parse(previous.created_at)
  return gap >= 0 && gap <= 5 * minute
}

export function messageTime(value: string, now: number) {
  if (!value) return
  const at = Date.parse(value)
  if (!Number.isFinite(at)) return
  const age = now - at
  const full = localTime.format(at)
  let label = full.slice(0, 16)
  if (age >= -minute && age < minute) label = '刚刚'
  else if (age >= minute && age < 60 * minute) label = Math.floor(age / minute) + ' 分钟前'
  else if (age >= 60 * minute && age < 24 * 60 * minute) label = Math.floor(age / (60 * minute)) + ' 小时前'
  return { label, full }
}
