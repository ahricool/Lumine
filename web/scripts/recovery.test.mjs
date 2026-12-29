// node --test scripts/recovery.test.mjs (Node 24)
import assert from 'node:assert/strict'
import test from 'node:test'
import { interruptedSend, reconcile } from '../src/chat/recovery.ts'

const user = (id, content) => ({ id, role: 'user', content })
const pending = {
  nativeId: 'thread',
  afterId: 4,
  questions: [
    { content: '首条', attempted: true },
    { content: '同文', attempted: true },
    { content: '同文', attempted: true },
    { content: '仍在排队' },
  ],
}

test('only the attempted prefix in this thread can confirm messages, once each', () => {
  const view = { draft: '新草稿', recovery: ['旧消息'] }
  interruptedSend(view, pending, 'thread')
  const page = [user(4, '首条'), user(5, '首条'), { id: 6, role: 'assistant' }, user(7, '同文')]
  reconcile(view, 'other', page)
  reconcile(view, 'thread', page.slice(2))
  assert.deepEqual(view.recovery, ['旧消息', '首条', '同文', '同文', '仍在排队'])
  reconcile(view, 'thread', page)
  reconcile(view, 'thread', page)
  assert.deepEqual(view.recovery, ['旧消息', '同文', '仍在排队'])
  reconcile(view, 'thread', [user(8, '同文'), user(9, '仍在排队')])
  assert.deepEqual(view.recovery, ['旧消息', '仍在排队'])
  assert.equal(view.draft, '新草稿')
  assert.equal(view.interrupted, undefined)
})

test('repeated snapshots cannot skip a different user message or a missing row', () => {
  const view = { draft: '' }
  interruptedSend(view, pending, 'thread')
  for (const middle of [[], [user(6, '另一轮')]]) {
    const page = [user(5, '首条'), ...middle, user(7, '同文')]
    reconcile(view, 'thread', page)
    reconcile(view, 'thread', page)
  }
  assert.deepEqual(view.recovery, ['同文', '同文', '仍在排队'])
})

test('missing thread, conflicting identity or missing history anchor requires manual recovery', () => {
  for (const request of [{ nativeId: undefined }, { nativeId: 'other' }, { afterId: 0 }]) {
    const view = { draft: '' }
    interruptedSend(view, { ...pending, ...request }, 'thread')
    assert.equal(view.interrupted, undefined)
    assert.equal(view.draft, '')
    assert.deepEqual(view.recovery, pending.questions.map((m) => m.content))
  }
})
