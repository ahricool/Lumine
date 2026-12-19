import { ref } from 'vue'

export type User = {
  uid: number
  email: string
  role: 'user' | 'admin'
  username: string
  avatarUrl: string | null
  extra: { gender: 'male' | 'female' | 'unknown' }
}

export const account = ref<User | null>(null)

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message)
  }
}

export async function request(path: string, data?: object, method = data ? 'POST' : 'GET') {
  const uid = account.value?.uid
  const headers = new Headers({ 'X-Lumine': 'agent' })
  if (uid) headers.set('X-Lumine-Uid', String(uid))
  if (data && !(data instanceof FormData)) headers.set('Content-Type', 'application/json')
  const response = await fetch('/api' + path, {
    method,
    headers,
    body: data instanceof FormData ? data : JSON.stringify(data),
  })
  if (!response.ok) {
    if (response.status === 401 && uid && account.value?.uid === uid) account.value = null
    const error = await response.json().catch(() => null)
    throw new ApiError(
      response.status,
      typeof error?.detail === 'string' ? error.detail : '请求失败，请检查填写内容和服务状态。',
    )
  }
  if (response.status !== 204) return response.json()
}

export function auth(path: string, data?: object, method?: string) {
  return request('/v1/auth/' + path, data, method)
}
