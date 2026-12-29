import type { Chat } from './types'

// One unsent first message per project, shared by the Agent choices in this tab.
// The in-memory copy also covers disabled storage or a full browser quota.
const prefix = 'lumine.composer.'
const local = new Map<string, string>()

export function draftKey(uid: number, chat: Chat) {
  return prefix + [uid, chat.host_id, chat.directory_id, chat.path].join('.')
}

export function readDraft(key: string) {
  if (local.has(key)) return local.get(key)!
  try {
    return sessionStorage.getItem(key) ?? ''
  } catch {
    return ''
  }
}

export function writeDraft(key: string, text: string) {
  local.set(key, text)
  try {
    if (text) sessionStorage.setItem(key, text)
    else sessionStorage.removeItem(key)
  } catch {
    // Do not restore an older value on reload if a larger replacement failed.
    try { sessionStorage.removeItem(key) } catch {}
  }
}

export function clearDrafts() {
  local.clear()
  try {
    for (const key of Object.keys(sessionStorage)) {
      if (key.startsWith(prefix)) sessionStorage.removeItem(key)
    }
  } catch {}
}
