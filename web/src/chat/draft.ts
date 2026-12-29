import type { Chat } from './types'

// One unsent first message per project, shared by the Agent choices in this tab.
// This buffer only lives for the current login and is never restored from storage.
const prefix = 'lumine.composer.'
const local = new Map<string, string>()

export function draftKey(uid: number, chat: Chat) {
  return prefix + [uid, chat.host_id, chat.directory_id, chat.path].join('.')
}

export function readDraft(key: string) {
  return local.get(key) ?? ''
}

export function writeDraft(key: string, text: string) {
  if (text) local.set(key, text)
  else local.delete(key)
}

// Remove legacy drafts on upgrade too, without touching UI preferences.
export function clearDrafts() {
  local.clear()
  try {
    for (const key of Object.keys(sessionStorage)) {
      if (key.startsWith(prefix)) sessionStorage.removeItem(key)
    }
  } catch {}
}
