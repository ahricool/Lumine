// tests/chat_lab.py owns the database, host mounts and fixture credentials.
import { choose } from './selection.mjs'
import { chromium } from 'playwright'
import { readFileSync } from 'node:fs'
import { strict as assert } from 'node:assert'
import { randomBytes, randomUUID } from 'node:crypto'

const {
  url,
  auth,
  hosts: [east, west],
} = JSON.parse(readFileSync(0, 'utf8'))
assert.match(url, /^http:\/\/127\.0\.0\.1:\d+$/)
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM })
const errors = []
const marker = 'MARK-' + randomBytes(8).toString('hex')
const btn = (root, name) => root.getByRole('button', { name, exact: true })
const field = (root, name) => root.getByLabel(name, { exact: true })
const answer = (page) => page.locator('.chat-message[data-role="assistant"] [data-content]').last()
const sessionButton = (page, id) => page.locator('[data-session-id="' + id + '"]')
const directoryButton = (page, id) => page.locator('[data-directory-id="' + id + '"] .directory-open')
const composer = (page) => field(page, '输入消息')
const agentGroup = (page) => page.getByRole('radiogroup', { name: '会话 Agent' })
const agentRadio = (page, id) => agentGroup(page).locator('input[value="' + id + '"]')
const longMessage = '原生内容'.repeat(5000)
const get = async (page, path) => {
  const res = await page.request.get(url + '/api/' + path)
  assert.ok(res.ok(), path)
  return res.json()
}
async function checkAction(page, name) {
  const row = page.locator('.send-row')
  const action = btn(row, name)
  await action.waitFor()
  assert.equal(await row.getByRole('button').count(), 1)
  assert.equal(await action.innerText(), '')
  assert.equal(await action.getAttribute('title'), name)
  assert.equal(await action.locator('svg').count(), 1)
}
async function expectText(locator, text) {
  for (let n = 0; n < 100; n++) {
    if ((await locator.count()) && (await locator.innerText()).includes(text)) return
    await new Promise((resolve) => setTimeout(resolve, 100))
  }
  throw Error('Missing ' + text + ' in ' + (await locator.allInnerTexts()).join(' ').slice(-300))
}
async function enter(width, hash = '') {
  const page = await browser.newPage({ viewport: { width, height: 860 }, hasTouch: width === 390 })
  page.setDefaultTimeout(8000)
  page.on('pageerror', (e) => errors.push(e.message))
  await page.route('https://ahri.cool/**', (r) => r.abort())
  await page.goto(url + '/' + hash, { waitUntil: 'domcontentloaded' })
  await page.getByPlaceholder('请输入邮箱').fill(auth.email)
  await btn(page, '下一步').click()
  await page.getByPlaceholder('请输入密码').fill(auth.password)
  await btn(page, '登录').click()
  await btn(page, '工作台').waitFor()
  return page
}
async function add(page, host, folder, alias, workbench = false) {
  if (workbench) {
    await btn(page, '工作台').click()
    await btn(page, '添加目录').click()
  } else {
    await btn(page, '主机').click()
    const card = page.locator('article').filter({ hasText: host.name })
    await btn(card, '添加目录').click()
  }
  const dialog = page.locator('dialog[open]')
  if (workbench) {
    const picker = dialog.getByRole('combobox', { name: '所属主机' })
    await choose(picker, east.id)
    await field(dialog, Object.keys(east.agents)[0]).check()
    await choose(picker, host.id)
    await dialog.getByRole('checkbox', { checked: true }).waitFor({ state: 'detached' })
  }
  assert.equal(
    await dialog.getByRole('combobox', { name: '所属主机' }).getAttribute('data-value'),
    String(host.id),
  )
  assert.doesNotMatch(await dialog.innerText(), /目录授权|允许项目写入/)
  await expectText(dialog, '路径不存在时将自动创建目录')
  assert.ok(await dialog.evaluate((d) => d.scrollWidth <= d.clientWidth))
  await field(dialog, '项目路径').fill('/projects/' + folder)
  await field(dialog, '目录别名').fill(alias)
  for (const name of Object.keys(host.agents)) await field(dialog, name).check()
  const saved = page.waitForResponse(
    (r) => r.url().endsWith('/api/directories') && r.request().method() === 'POST',
  )
  await btn(dialog, '保存目录').click()
  const res = await saved
  assert.ok(res.ok(), await res.text())
  await dialog.waitFor({ state: 'hidden' })
  const result = await res.json()
  assert.deepEqual(result.agent_ids.toSorted(), Object.values(host.agents).toSorted())
  return result.id
}
async function create(page, directory, agent) {
  await directoryButton(page, directory).click()
  await btn(field(page, '会话'), '新建会话').click()
  assert.equal(await page.locator('dialog[open]').count(), 0)
  await agentRadio(page, agent).check()
  await page.waitForURL((url) => url.hash.startsWith('#sessions/' + directory + '.' + agent + '.new'))
}
async function send(page, content, reply = '') {
  await composer(page).fill(content)
  const response = page.waitForResponse((r) => r.url().endsWith('/api/native/send'))
  await composer(page).press('Enter')
  if (content.includes('LAB_APPROVE')) {
    await expectText(page.locator('.agent-prompt'), 'echo hello')
    const width = page.viewportSize().width
    for (const colorScheme of ['light', 'dark']) {
      await page.emulateMedia({ colorScheme })
      await page.waitForFunction(
        (s) => getComputedStyle(document.documentElement).colorScheme === s,
        colorScheme,
      )
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth), 0)
      const box = await btn(page, '允许本次请求').boundingBox()
      assert.ok(box && box.x >= 0 && box.x + box.width <= width && box.y + box.height <= 860)
      if (process.env.CAPTURE)
        await page.screenshot({
          animations: 'disabled',
          path: process.env.CAPTURE + '/approval-' + width + '-' + colorScheme + '.png',
        })
    }
    await btn(page, content.includes('deny') ? '拒绝' : '允许本次请求').click()
    await btn(page, 'README.md').click()
    const input = field(page, '回答 Agent')
    assert.equal(await input.inputValue(), 'README.md')
    if (reply) await input.fill(reply)
    await btn(page, '提交回答').click()
  }
  if (content.includes('LAB_DELAY')) {
    await expectText(page.locator('.current .badge'), '运行中')
    await expectText(page.locator('.live'), '读取项目文件中')
  }
  const packets = (await (await response).text())
    .trim()
    .split('\n')
    .filter(Boolean)
    .map((x) => JSON.parse(x))
  const last = packets.at(-1)
  assert.ok(last.thread, JSON.stringify(last))
  await page.waitForURL('**/*' + last.thread)
  return new URL(page.url()).hash.split('/').at(-1)
}
async function checkOrder(page) {
  const prompt = '重复提问 LAB_ORDER'
  const follow = '相同的补充'
  const timeline = page.locator('.timeline-chat')
  const rows = timeline.locator('.pending-question, .live')
  const visible = () => rows.evaluateAll((nodes) => nodes.map((node) => node.firstChild.textContent.trim()))
  const start = [prompt, '首次进度。', follow, '第1次补充后。', '独立进度。']
  const end = [...start, follow, '第2次补充后。']
  const submit = async (text) => {
    await composer(page).fill(text)
    await composer(page).press('Enter')
  }
  await submit(prompt)
  await submit(follow) // Queue before ready. Earlier deltas may arrive in the same HTTP chunk.
  await expectText(timeline, '独立进度。')
  await btn(page, '刷新工作台').click()
  await expectText(page.locator('.dialogue .pending-question').last(), '已发送')
  assert.equal((await timeline.innerText()).split('独立进度。').length - 1, 1)
  assert.deepEqual(await visible(), start)
  await timeline.evaluate((el) => {
    window.gaps = []
    window.orderObserver = new MutationObserver(() => {
      const count = el.innerText.split('独立进度。').length - 1
      if (count !== 1) window.gaps.push(count)
    })
    window.orderObserver.observe(el, { childList: true, subtree: true, characterData: true })
  })
  for (const width of [390, 1366]) {
    await page.setViewportSize({ width, height: 860 })
    await capture(page, width, '-order')
  }
  await submit(follow)
  await expectText(timeline, '第2次补充后。')
  assert.deepEqual(await visible(), end)
  await expectText(answer(page), '本轮结论。')
  assert.deepEqual(await page.evaluate(() => {
    window.orderObserver.disconnect()
    return window.gaps
  }), [])
  assert.equal(await rows.count(), 0)
  assert.deepEqual((await timeline.locator('[data-content]').allInnerTexts()).slice(-8), [...end, '本轮结论。'])
  console.log('checked Codex item boundaries, repeated follow-ups and continuous handoff to history')
}

async function checkTimer(page) {
  // Shorten only the browser's reminder threshold. The real server persists
  // "continue", routes "stop" and keeps the same Worker call across reloads.
  const endpoint = '**/api/native/permits'
  const shorten = async (route) => {
    // Reload may reset the intercepted read while the original document exits.
    const response = await route.fetch({ maxRetries: 2 })
    const rows = await response.json()
    for (const row of rows) if (row.remind_after) row.remind_after = 1
    await route.fulfill({ response, json: rows })
  }
  await page.route(endpoint, shorten)
  const clock = page.getByRole('timer')
  const question = page.getByRole('dialog', { name: '是否终止本次执行？' })
  const start = async (message = 'LAB_STEER') => {
    await composer(page).fill(message)
    await composer(page).press('Enter')
    await expectText(clock, '已执行')
    await question.waitFor()
  }
  const decisions = []
  const track = (r) => {
    if (/\/api\/native\/(stop|continue)$/.test(r.url())) decisions.push(r.url())
  }
  page.on('request', track)
  const reply = page.waitForResponse((r) => r.url().endsWith('/api/native/send'))
  await start('LAB_SLOW')
  await question.waitFor({ state: 'detached', timeout: 18000 })
  assert.ok(JSON.parse((await (await reply).text()).trim().split('\n').at(-1)).thread)
  assert.deepEqual(decisions, [])
  page.off('request', track)
  await start()
  const before = await clock.innerText()
  await page.waitForFunction((time) => document.querySelector('[role=timer]')?.innerText !== time, before)
  assert.ok(await question.isVisible())
  assert.equal((await get(page, 'native/permits')).length, 1)
  for (const width of [390, 1366]) {
    await page.setViewportSize({ width, height: 860 })
    for (const colorScheme of ['light', 'dark']) {
      await page.emulateMedia({ colorScheme })
      await page.waitForFunction((s) => getComputedStyle(document.documentElement).colorScheme === s, colorScheme)
      assert.ok(await question.evaluate((d) => d.scrollWidth <= d.clientWidth))
      assert.ok(await btn(question, '否，继续执行').isVisible())
      if (process.env.CAPTURE) await page.screenshot({ path: process.env.CAPTURE + '/timer-' + width + '-' + colorScheme + '.png' })
    }
  }
  const continued = page.waitForResponse((r) => r.url().endsWith('/api/native/continue'))
  await btn(question, '否，继续执行').click()
  assert.ok((await continued).ok())
  assert.equal((await get(page, 'native/permits'))[0].remind_after, null)
  for (const extra of ['超时后仍可追加', '继续']) {
    await composer(page).fill(extra)
    await composer(page).press('Enter')
  }
  await expectText(answer(page), '超时后仍可追加 + 继续')
  await clock.waitFor({ state: 'detached' })
  await start()
  await page.reload()
  await question.waitFor()
  const stopped = page.waitForResponse((r) => r.url().endsWith('/api/native/stop'))
  await btn(question, '是，终止').click()
  const stopResponse = await stopped
  assert.equal(stopResponse.request().postDataJSON().from_reminder, true)
  assert.equal((await stopResponse.json()).requested, true)
  await clock.waitFor({ state: 'detached', timeout: 15000 })
  assert.deepEqual(await get(page, 'native/permits'), [])
  await page.unroute(endpoint, shorten)
  console.log('checked elapsed time, unattended reminder, continue, follow-ups and stop after reload')
}
async function checkHints(page, usage, status) {
  const input = composer(page)
  const menu = page.getByRole('listbox', { name: '命令建议' })
  await input.fill('/us')
  await expectText(menu.getByRole('option'), usage)
  await input.fill('/sta')
  await expectText(menu.getByRole('option'), status)
  await input.fill('')
}
async function checkMenu(page) {
  const input = composer(page)
  const menu = page.getByRole('listbox', { name: '命令建议' })
  await input.fill('/')
  await expectText(menu, '压缩上下文')
  await capture(page, page.viewportSize().width, '-commands')
  const rect = await menu.boundingBox()
  assert.ok(rect.y > 0 && rect.y + rect.height < (await input.boundingBox()).y)
  await input.press('ArrowDown')
  await input.press('Tab')
  assert.equal(await input.inputValue(), '/usage')
  await menu.waitFor({ state: 'hidden' })
  await input.fill('/co')
  await input.press('Enter')
  assert.equal(await input.inputValue(), '/compact')
  await input.fill('/st')
  await input.press('Escape')
  await menu.waitFor({ state: 'hidden' })
  await input.fill('/sta')
  const option = menu.getByRole('option')
  assert.equal(await option.count(), 1)
  if (page.viewportSize().width === 390) await option.tap()
  else await option.click()
  assert.equal(await input.inputValue(), '/status')
  await input.fill('/')
  await page.locator('.timeline-chat').click({ position: { x: 5, y: 5 } })
  await menu.waitFor({ state: 'hidden' })
  await input.fill('')
}
// Drop only the browser's final receipt. Both steers reach the real Worker
// and the test CLI writes the original transcript, including repeated text.
async function checkDisconnect(directory, agent) {
  const page = await enter(1366, '#sessions')
  await create(page, directory, agent)
  const draft = new URL(page.url()).hash.split('/').at(-1)
  let releasePage
  const hold = new Promise((resolve) => { releasePage = resolve })
  let injectMismatch = true
  await page.routeWebSocket(/\/api\/native\/watch\?.*thread=/, (ws) => {
    const server = ws.connectToServer()
    server.onMessage(async (raw) => {
      if (injectMismatch) {
        injectMismatch = false
        const snapshot = JSON.parse(raw.toString())
        // Even identical messages must not be confirmed by a different thread.
        const session = { ...snapshot.session, thread: '00000000-0000-4000-8000-000000000099' }
        ws.send(JSON.stringify({ ...snapshot, session }))
      }
      await hold
      ws.send(raw)
    })
  })
  const loseReceipt = () => page.evaluate(() => {
    const original = window.fetch
    window.fetch = async (...args) => {
      const res = await original(...args)
      if (args[0] !== '/api/native/send') return res
      window.fetch = original
      let buffer = ''
      const body = res.body.pipeThrough(new TextDecoderStream()).pipeThrough(new TransformStream({
        transform(chunk, controller) {
          const lines = (buffer + chunk).split('\n')
          buffer = lines.pop()
          for (const line of lines) {
            if (line && JSON.parse(line).thread) {
              controller.error(new TypeError('Network Error'))
              return
            }
            controller.enqueue(line + '\n')
          }
        },
      })).pipeThrough(new TextEncoderStream())
      return new Response(body)
    }
  })
  await loseReceipt()
  await composer(page).fill('断线核对 LAB_ORDER')
  await composer(page).press('Enter')
  await expectText(page.locator('.live').first(), '首次')
  for (let i = 0; i < 2; i++) {
    await composer(page).fill('相同的追加')
    await composer(page).press('Enter')
  }
  await page.locator('.pending-question').first().waitFor({ state: 'hidden' })
  assert.equal(await composer(page).inputValue(), '')
  await expectText(page.locator('.dialogue'), '会话标识不匹配')
  await expectText(page.locator('.input-area'), '3 条消息未确认')
  assert.equal(await page.locator('.chat-message').count(), 0)
  releasePage()
  await expectText(answer(page), '本轮结论')
  assert.doesNotMatch(await page.locator('.input-area').innerText(), /未确认|Network Error|连接中断/)
  assert.equal(await sessionButton(page, draft).count(), 0)
  assert.equal(await page.locator('.chat-message[data-role="user"]').count(), 3)
  const recovered = new URL(page.url()).hash.split('/').at(-1)
  await loseReceipt()
  await composer(page).fill('后台断线 LAB_DELAY')
  await composer(page).press('Enter')
  await expectText(page.locator('.live'), '读取项目文件中')
  await composer(page).fill('原会话草稿')
  await create(page, directory, agent)
  await composer(page).fill('另一会话草稿')
  await expectText(sessionButton(page, recovered), '已完成')
  assert.equal(await composer(page).inputValue(), '另一会话草稿')
  await sessionButton(page, recovered).click()
  await expectText(page.locator('.timeline-chat'), '后台断线 LAB_DELAY')
  await page.locator('.input-area .advice').waitFor({ state: 'hidden' })
  assert.equal(await composer(page).inputValue(), '原会话草稿')
  assert.equal(await page.locator('.chat-message[data-role="user"]').count(), 4)
  await page.close()
  console.log('checked native thread recovery, mismatched pages and background drafts')
}
async function checkNotices(directory, agent) {
  const page = await enter(1366)
  const endpoint = '**/api/native/permits'
  const call = { id: randomUUID(), directory_id: directory, agent_id: agent, thread: randomUUID(), own: true, review: false }
  // The prompt proves that the same response containing the unrelated call
  // was rendered. No ordinary call should be shown, including for an admin.
  const prompt = { token: 'test', title: '允许访问？', detail: '操作说明', options: [] }
  let rows = [call, { ...call, id: randomUUID(), thread: randomUUID(), own: false },
    { ...call, id: randomUUID(), thread: randomUUID(), prompt }]
  await page.route(endpoint, (route) => route.fulfill({ json: rows }))
  const notice = page.locator('.permit')
  await btn(page, '工作台').click()
  await expectText(notice.filter({ hasText: '待答复' }), '允许访问？')
  assert.equal(await notice.count(), 1)
  for (const width of [1366, 390]) {
    await page.setViewportSize({ width, height: 860 })
    for (const colorScheme of ['light', 'dark']) {
      await page.emulateMedia({ colorScheme })
      await page.waitForFunction((s) => getComputedStyle(document.documentElement).colorScheme === s, colorScheme)
      const styles = await notice.evaluate((el) => {
        const css = getComputedStyle(el)
        return [css.display, css.backgroundColor, css.paddingTop, el.scrollWidth <= el.clientWidth]
      })
      assert.equal(styles[0], 'flex')
      assert.notEqual(styles[1], 'rgba(0, 0, 0, 0)')
      assert.notEqual(styles[2], '0px')
      assert.ok(styles[3])
      if (process.env.CAPTURE) await notice.screenshot({
        path: process.env.CAPTURE + '/notice-' + width + '-' + colorScheme + '.png',
      })
    }
  }
  rows = [{ ...call, review: true }]
  await page.reload()
  await expectText(notice, '确认已终止')
  rows = [{ ...call, thread: undefined }]
  await btn(page, '总览').click()
  await page.locator('button.request-row').click()
  await expectText(page.locator('.permit.targeted'), '停止该调用')
  await page.close()
  console.log('checked background calls, prompt styling, review and overview fallback')
}
async function checkReattach(directory, agent) {
  const page = await enter(1366, '#sessions')
  await create(page, directory, agent)
  let sends = 0
  page.on('request', (r) => { if (r.url().endsWith('/api/native/send')) sends++ })
  await composer(page).fill('刷新接入 LAB_ORDER')
  await composer(page).press('Enter')
  await expectText(page.locator('.live'), '首次')
  const id = new URL(page.url()).hash.split('/').at(-1)
  assert.ok(!id.includes('.new'))
  const [call] = await get(page, 'native/permits')
  assert.equal(call.thread, id.split('.').at(-1))
  const peer = await enter(390, '#sessions/' + id)
  await expectText(peer.locator('.live'), '首次')
  await composer(peer).fill('跨页面补充')
  await btn(peer, '追加').click()
  await expectText(page.locator('.timeline-chat'), '跨页面补充')
  await peer.close()
  await page.reload()
  await expectText(page.locator('.live').first(), '首次')
  await expectText(page.locator('.timeline-chat'), '独立进度。')
  assert.equal((await get(page, 'native/permits'))[0].id, call.id)
  assert.equal(await page.locator('.permit').count(), 0)
  assert.equal(await page.evaluate(() => /刷新接入|跨页面补充|独立进度/.test(JSON.stringify([localStorage, sessionStorage]))), false)
  const second = await enter(390, '#sessions/' + id)
  await expectText(second.locator('.timeline-chat'), '独立进度。')
  await composer(page).fill('刷新后补充')
  await btn(page, '追加').click()
  await expectText(answer(second), '本轮结论。')
  await expectText(answer(page), '本轮结论。')
  assert.equal(await page.locator('.chat-message[data-role="user"]').count(), 3)
  assert.equal(sends, 1)
  await second.close()
  await page.close()
  console.log('checked first-turn reload, live preview, same-call steering and cross-device handoff')
}
async function checkMissingId(directory, otherDirectory, agent, otherAgent) {
  // End a background send before the Worker supplies a native ID. The new
  // composer must not inherit that request or make it impossible to recover.
  const interrupted = await enter(1366, '#sessions')
  await create(interrupted, directory, agent)
  const original = interrupted.url()
  let release
  const paused = new Promise((resolve) => { release = resolve })
  await interrupted.route('**/api/native/send', async (route) => {
    await paused
    await route.fulfill({ contentType: 'application/x-ndjson', body: '{"ready":true}\n' })
  }, { times: 1 })
  await composer(interrupted).fill('未收到编号')
  await composer(interrupted).press('Enter')
  await interrupted.locator('.pending-question').waitFor()
  await create(interrupted, directory, agent)
  const other = interrupted.url()
  await composer(interrupted).fill('另一个输入')
  release()
  const unfinished = interrupted.getByRole('button', { name: /查看未完成的请求/ })
  await unfinished.waitFor()
  assert.equal(await interrupted.locator('.session-open[data-session-id*=".new"]').count(), 0)
  assert.equal(await composer(interrupted).inputValue(), '另一个输入')
  await agentRadio(interrupted, otherAgent).check()
  assert.equal(await unfinished.count(), 0)
  await directoryButton(interrupted, otherDirectory).click()
  assert.equal(await unfinished.count(), 0)
  await directoryButton(interrupted, directory).click()
  await agentRadio(interrupted, agent).check()
  assert.equal(interrupted.url(), other)
  await unfinished.click()
  assert.equal(interrupted.url(), original)
  await btn(interrupted, '取回到空输入框').click()
  assert.equal(await composer(interrupted).inputValue(), '未收到编号')
  await composer(interrupted).fill('')
  await create(interrupted, directory, agent)
  assert.equal(await unfinished.count(), 0)
  assert.equal(await composer(interrupted).inputValue(), '另一个输入')
  await interrupted.close()
  console.log('checked isolated recovery of a background first send without a native ID')
}
async function checkResult(page, command, text) {
  const before = page.url()
  await composer(page).fill(command)
  await composer(page).press('Enter')
  await expectText(page.locator('.command-result').last(), text)
  assert.equal(page.url(), before)
  assert.equal(await composer(page).inputValue(), '')
}
async function capture(page, width, name = '') {
  for (const colorScheme of ['light', 'dark']) {
    await page.emulateMedia({ colorScheme })
    await page.waitForFunction(
      (s) => getComputedStyle(document.documentElement).colorScheme === s,
      colorScheme,
    )
    await page.evaluate(() => document.fonts.ready)
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth), 0)
    const input = await composer(page).boundingBox()
    assert.ok(input && input.y >= 0 && input.y + input.height <= 860)
    if (process.env.CAPTURE)
      await page.screenshot({
        animations: 'disabled',
        path: process.env.CAPTURE + '/chat' + width + name + '-' + colorScheme + '.png',
      })
    console.log('checked', width, name, colorScheme)
  }
}
try {
  const p = await enter(1366)
  let nativeReads = 0
  p.on('request', (r) => {
    if (/\/api\/native\/(list|read)$/.test(new URL(r.url()).pathname)) nativeReads++
  })
  const eastId = await add(p, east, 'app', '应用服务')
  const westId = await add(p, west, 'app', '应用服务', true)
  const docs = await add(p, east, 'docs', '部署手册')
  const a = Object.values(east.agents)
  const b = Object.values(west.agents)
  await checkNotices(docs, a[0])
  await checkReattach(docs, a[0])
  await checkDisconnect(docs, a[0])
  await checkMissingId(docs, eastId, a[0], a[1])
  const host = field(p, '工作台主机'),
    agent = field(p, '工作台 Agent')
  const rows = p.locator('[data-directory-id]')
  const order = () => rows.evaluateAll((items) => items.map((el) => Number(el.dataset.directoryId)))
  await rows.nth(2).waitFor()
  const original = await order()
  await choose(host, east.id)
  await choose(agent, a[0])
  await agent.click()
  assert.equal(await p.getByRole('option').count(), 4)
  await agent.press('Escape')
  await p.locator('[data-directory-id="' + docs + '"]').waitFor()
  assert.equal(await p.locator('[data-directory-id]').count(), 2)
  const [top, bottom] = await order()
  await rows.last().locator('.directory-grip').dragTo(rows.first())
  assert.deepEqual(await order(), [bottom, top])
  await p.reload()
  await rows.nth(2).waitFor()
  const expected = original.map((id) => (id === top ? bottom : id === bottom ? top : id))
  assert.deepEqual(await order(), expected)
  // Put a handle near the top edge of a scrollable list. A slight wobble isn't a drag.
  const list = p.locator('.directories .side-list')
  await list.evaluate((el) => { el.style.maxHeight = '180px' })
  await rows.nth(1).evaluate((el) => el.scrollIntoView({ block: 'start' }))
  const scrollTop = await list.evaluate((el) => el.scrollTop)
  assert.ok(scrollTop > 0)
  const grip = await rows.nth(1).locator('.directory-grip').boundingBox()
  await p.mouse.move(grip.x + 15, grip.y + 15)
  await p.mouse.down()
  await p.mouse.move(grip.x + 16, grip.y + 16)
  await p.mouse.up()
  assert.equal(await list.evaluate((el) => el.scrollTop), scrollTop)
  assert.deepEqual(await order(), expected)
  await list.evaluate((el) => el.style.removeProperty('max-height'))
  await rows.first().locator('.directory-grip').press('ArrowDown')
  assert.deepEqual(await order(), [expected[1], expected[0], expected[2]])
  await p.keyboard.press('ArrowUp')
  assert.deepEqual(await order(), expected)
  assert.equal(await btn(p, '已归档目录').count(), 0)
  await directoryButton(p, eastId).click()
  const chosenTitle = p.locator('.conversations .chosen b')
  const picker = agentGroup(p)
  await composer(p).waitFor()
  assert.ok(await agentRadio(p, a[0]).isChecked())
  assert.equal(await picker.getByRole('radio').count(), a.length)
  assert.equal(await picker.getByRole('combobox').count(), 0)
  const model = field(p, '会话模型')
  const effort = field(p, '推理强度')
  const speed = field(p, '响应速度')
  await choose(model, 'lab-basic')
  assert.equal(await effort.count(), 0)
  assert.equal(await speed.count(), 0)
  await choose(model, 'lab-model')
  await effort.press('ArrowDown')
  await effort.press('Enter')
  assert.equal(await effort.getAttribute('data-value'), 'high')
  await choose(speed, true)
  const selectors = p.locator('.agent-choices label, .model-controls .field-select')
  assert.equal(await selectors.count(), a.length + 3)
  assert.ok(await selectors.evaluateAll((els) => els.every((el) => getComputedStyle(el).borderWidth === '0px')))
  await checkAction(p, '发送')
  assert.ok(await btn(p, '发送').isDisabled())
  for (const width of [390, 1366]) {
    await p.setViewportSize({ width, height: 860 })
    await speed.click()
    const popup = p.getByRole('listbox', { name: '响应速度选项' })
    await popup.waitFor()
    await capture(p, width, '-model')
    const box = await popup.boundingBox()
    assert.ok(box.x >= 0 && box.y >= 0 && box.x + box.width <= width && box.y + box.height <= 860)
    await speed.press('Escape')
    await popup.waitFor({ state: 'hidden' })
  }
  await agentRadio(p, a[1]).click()
  await choose(model, 'gemini')
  assert.equal(await speed.count(), 0)
  await choose(effort, 'low')
  await agentRadio(p, a[2]).click()
  await choose(model, 'opus')
  await choose(speed, false)
  await agentRadio(p, a[0]).click()
  await expectText(effort, 'high')
  assert.equal(await speed.getAttribute('data-value'), 'true')
  assert.equal(await p.locator('.start-chat, .current, dialog[open]').count(), 0)
  assert.equal(await p.locator('.session-open').count(), 0)
  assert.equal(await p.locator('.welcome').innerText(), '随时可以开始。')
  await expectText(p.locator('.destination'), east.name)
  await expectText(p.locator('.destination'), '/projects/app')
  for (const width of [390, 1366]) {
    await p.setViewportSize({ width, height: 860 })
    await capture(p, width, '-empty')
    const heading = await p.locator('.welcome').boundingBox()
    const group = await picker.boundingBox()
    assert.ok(group.y >= heading.y + heading.height && group.y + group.height <= (await composer(p).boundingBox()).y)
  }
  for (const draft of ['', '第一版', '第二版']) {
    await composer(p).fill(draft)
    assert.equal(await chosenTitle.count(), 0)
  }
  await agentRadio(p, a[0]).press('ArrowRight')
  assert.ok(await agentRadio(p, a[1]).isChecked())
  assert.ok(await agentRadio(p, a[1]).evaluate((el) => el === document.activeElement))
  await p.keyboard.press('Tab')
  assert.ok(await composer(p).evaluate((el) => el === document.activeElement))
  assert.equal(await composer(p).inputValue(), '第二版')
  assert.equal(await p.locator('.session-open').count(), 0)
  await directoryButton(p, westId).click()
  assert.equal(await composer(p).inputValue(), '')
  await expectText(p.locator('.destination'), west.name)
  await composer(p).fill('同路径不同主机')
  await directoryButton(p, docs).click()
  assert.equal(await composer(p).inputValue(), '')
  await directoryButton(p, eastId).click()
  assert.equal(await composer(p).inputValue(), '第二版')
  assert.equal(await p.evaluate(() => JSON.stringify([localStorage, sessionStorage]).includes('第二版')), false)
  await p.evaluate(() => sessionStorage.setItem('lumine.composer.old', 'obsolete'))
  await p.reload()
  assert.equal(await composer(p).inputValue(), '')
  assert.equal(await p.evaluate(() => sessionStorage.getItem('lumine.composer.old')), null)
  await create(p, eastId, a[0])
  assert.equal(await composer(p).inputValue(), '')
  await composer(p).fill('')
  await p.reload()
  assert.equal(await composer(p).inputValue(), '')
  assert.equal(await p.locator('.session-open').count(), 0)
  console.log('checked project-scoped unsent input, reload, Agent switch and empty list')
  assert.equal(await chosenTitle.count(), 0)
  await checkHints(p, '账号历史 Token 消耗', '剩余额度')
  await checkMenu(p)
  await composer(p).fill('/compact')
  await composer(p).press('Enter')
  await expectText(p.locator('.input-area'), '请在已有会话中压缩上下文')
  await checkResult(p, '/status', '剩余 79%')
  await capture(p, 1366, '-status')
  await checkResult(p, '/usage', '123,456')
  assert.doesNotMatch(await p.locator('.command-result').last().innerText(), /剩余/)
  assert.equal(await p.locator('.welcome').count(), 0)
  assert.ok(await agentRadio(p, a[0]).isChecked())
  assert.equal(await p.locator('.session-open').count(), 0)
  await directoryButton(p, docs).click()
  await directoryButton(p, eastId).click()
  await expectText(p.locator('.command-result').last(), '123,456')
  await composer(p).fill('输入法选词')
  await composer(p).dispatchEvent('keydown', { key: 'Enter', isComposing: true })
  await composer(p).press('Shift+Enter')
  assert.equal(await composer(p).inputValue(), '输入法选词\n')
  await choose(model, 'lab-model')
  await choose(effort, 'high')
  await choose(speed, true)
  const first = await send(p, '阅读 README ' + marker + ' LAB_DELAY')
  await expectText(answer(p), 'EAST · app')
  assert.equal(await picker.count(), 0)
  await expectText(sessionButton(p, first).locator('b'), marker)
  await p.reload()
  await expectText(effort, 'high')
  assert.equal(await speed.getAttribute('data-value'), 'true')
  await model.click()
  await p.getByRole('option', { name: '默认模型', exact: true }).click()
  assert.equal(await speed.count(), 0)
  console.log('checked native model, effort, speed, agent isolation and reload')
  await create(p, eastId, a[0])
  assert.equal(await composer(p).inputValue(), '')
  await sessionButton(p, first).click()
  await expectText(answer(p), 'EAST · app')
  await capture(p, 1366)
  await sessionButton(p, first).waitFor()
  // Check both selections before the network can supply any new responses.
  const visible = await p.evaluate(async ([from, to, key]) => {
    async function select(id) {
      document.querySelector('[data-directory-id="' + id + '"] .directory-open').click()
      await Promise.resolve()
      await Promise.resolve()
      return [
        !!document.querySelector('[data-session-id="' + key + '"]'),
        !!document.querySelector('.chat-message[data-role="assistant"]'),
      ]
    }
    return [await select(to), await select(from)]
  }, [eastId, docs, first])
  assert.deepEqual(visible, [[false, false], [true, false]])
  assert.equal(new URL(p.url()).hash, '#sessions/' + first)
  await expectText(answer(p), 'EAST · app')
  assert.equal(nativeReads, 0)
  console.log('checked immediate directory restoration and WebSocket sync')
  const reply = 'README.md ' + longMessage + '回答结束'
  assert.equal(await send(p, longMessage + ' LAB_APPROVE', reply), first)
  await expectText(answer(p), 'accept README.md')
  await expectText(answer(p), '回答结束')
  // Recover an outstanding approval even when the original stream is gone.
  await composer(p).fill('LAB_APPROVE')
  await composer(p).press('Enter')
  await expectText(p.locator('.agent-prompt'), 'echo hello')
  const firstThread = first.split('.').at(-1)
  const watching = p.waitForEvent('websocket', (ws) => new URL(ws.url()).searchParams.get('thread') === firstThread)
  await p.reload()
  const transcript = await watching
  const recovered = p.locator('.dialogue .agent-prompt')
  await expectText(recovered, 'echo hello')
  for (const width of [390, 1366]) {
    await p.setViewportSize({ width, height: 860 })
    for (const colorScheme of ['light', 'dark']) {
      await p.emulateMedia({ colorScheme })
      await btn(recovered, '拒绝').scrollIntoViewIfNeeded()
      assert.equal(await p.evaluate(() => document.documentElement.scrollWidth - innerWidth), 0)
      const box = await btn(recovered, '拒绝').boundingBox()
      assert.ok(box && box.x >= 0 && box.x + box.width <= width && box.y + box.height <= 860)
    }
  }
  await btn(recovered, '拒绝').click()
  await btn(recovered, 'README.md').click()
  await btn(recovered, '提交回答').click()
  await recovered.waitFor({ state: 'hidden' })
  await expectText(answer(p), 'decline README.md')
  await composer(p).fill('LAB_STEER')
  await composer(p).press('Enter')
  assert.ok(await composer(p).isEnabled())
  await composer(p).fill('/usage detail')
  await composer(p).press('Enter')
  assert.equal(await composer(p).inputValue(), '/usage detail')
  await expectText(p.locator('.input-area'), '此命令不接受参数')
  await composer(p).fill('/status')
  await composer(p).press('Enter')
  await expectText(p.locator('.input-area'), '请等待当前回复结束')
  assert.ok(await composer(p).isEnabled())
  await composer(p).fill(longMessage + '第一条补充')
  await expectText(p.locator('.send-row small'), '20005 字符')
  await composer(p).press('Enter')
  // Keep this turn open until the page and the permit poll both see it.
  // Inspect DOM mutations: by the time the reply is visible a flash can be gone.
  const busyPage = transcript.waitForEvent('framereceived', ({ payload }) => JSON.parse(payload).busy)
  const activePermit = p.waitForResponse(async (r) =>
    r.url().endsWith('/api/native/permits') &&
    (await r.json()).some((call) => call.thread === firstThread),
  )
  await btn(p, '刷新工作台').click()
  await Promise.all([activePermit, busyPage])
  await p.evaluate(() => {
    window.flashes = []
    window.flashObserver = new MutationObserver(() => {
      for (const el of document.querySelectorAll('.permit, .dialogue .advice')) {
        window.flashes.push(el.innerText)
      }
    })
    window.flashObserver.observe(document.body, { childList: true, subtree: true })
  })
  await composer(p).fill('第二条补充')
  await btn(p, '追加').click()
  await expectText(answer(p), '第一条补充 + 第二条补充')
  assert.deepEqual(await p.evaluate(() => {
    window.flashObserver.disconnect()
    return [...new Set(window.flashes)]
  }), [])
  await composer(p).fill('草稿 A')
  await create(p, eastId, a[0])
  // A stale turn rejection must keep both the follow-up and a newer draft
  // when the initial request switches from .new to a native thread ID.
  let releaseSteer
  const hold = new Promise((resolve) => { releaseSteer = resolve })
  await p.route('**/api/native/steer', async (route) => {
    await hold
    await route.continue()
  }, { times: 1 })
  await composer(p).fill('另一条会话 LAB_STALE')
  await composer(p).press('Enter')
  await composer(p).fill('待核对的追问')
  await composer(p).press('Enter')
  await composer(p).fill('正在输入的草稿')
  await btn(p, '总览').click()
  await btn(p, '工作台').click()
  await composer(p).waitFor()
  releaseSteer()
  await expectText(p.locator('.input-area'), '1 条消息未确认')
  const other = new URL(p.url()).hash.split('/').at(-1)
  assert.ok(!other.endsWith('.new'))
  assert.equal(await composer(p).inputValue(), '正在输入的草稿')
  await composer(p).fill('')
  await btn(p, '取回到空输入框').click()
  assert.equal(await composer(p).inputValue(), '待核对的追问')
  assert.notEqual(other, first)
  await expectText(answer(p), 'EAST · app')
  await sessionButton(p, other).waitFor()
  // Switch twice in the same browser task. No WebSocket frame or HTTP
  // response can have arrived between the click and these DOM reads.
  const restored = await p.evaluate(async ([first, other]) => {
    async function select(id) {
      document.querySelector('[data-session-id="' + id + '"]').click()
      await Promise.resolve()
      await Promise.resolve()
      return document.querySelector('.timeline-chat').textContent
    }
    return [await select(first), await select(other)]
  }, [first, other])
  assert.doesNotMatch(restored[0], /第一条补充/)
  assert.doesNotMatch(restored[0], /LAB_STALE/)
  assert.doesNotMatch(restored[1], /LAB_STALE/)
  assert.doesNotMatch(restored[1], /第一条补充/)
  assert.equal(await btn(p, '复制回复').count(), 0)
  console.log('checked inactive transcripts are released before network responses')
  const search = p.getByPlaceholder('搜索会话')
  await search.fill(marker)
  await sessionButton(p, other).waitFor({ state: 'hidden' })
  await sessionButton(p, first).click()
  assert.equal(await composer(p).inputValue(), '草稿 A')
  await search.fill('')
  await directoryButton(p, docs).click()
  await directoryButton(p, eastId).click()
  assert.equal(new URL(p.url()).hash, '#sessions/' + first)
  assert.equal(await composer(p).inputValue(), '草稿 A')
  assert.equal(await send(p, '再次读取'), first)
  await p.locator('.chat-message[data-role="assistant"]').nth(1).waitFor()
  await p.reload()
  await p.locator('.chat-message[data-role="assistant"]').nth(1).waitFor()
  await composer(p).fill('LAB_STEER')
  await composer(p).press('Enter')
  await expectText(p.locator('.live'), '读取项目文件中')
  await expectText(p.locator('.current .badge'), '运行中')
  await expectText(sessionButton(p, first), '运行中')
  await expectText(sessionButton(p, other), '已完成')
  await composer(p).fill('停止前已送到进程')
  await checkAction(p, '追加')
  // The second click lands where Stop just replaced Append.
  await btn(p, '追加').dblclick()
  await checkAction(p, '停止生成')
  await expectText(p.locator('.pending-question').last(), '已发送')
  const observer = await enter(390)
  const currentRow = observer.locator('button.request-row').filter({ hasText: first.slice(-8) })
  await expectText(currentRow, '查看会话')
  await expectText(currentRow, 'EAST')
  await expectText(currentRow, 'Codex')
  assert.match(await currentRow.locator('.time').innerText(), /\d+:\d+:\d+/)
  await currentRow.tap()
  await observer.waitForURL(url + '/#sessions/' + first)
  await expectText(observer.locator('.current .badge'), '运行中')
  await expectText(observer.locator('.live'), '读取项目文件中')
  await expectText(observer.locator('.pending-question').last(), '停止前已送到进程')
  assert.equal(await observer.locator('.permit').count(), 0)
  assert.ok(await composer(observer).isEnabled())
  await checkAction(observer, '停止生成')
  await composer(observer).fill('待追加')
  await checkAction(observer, '追加')
  await composer(observer).fill('  ')
  await composer(observer).press('Enter')
  await checkAction(observer, '停止生成')
  await composer(observer).fill('')
  await capture(observer, 390, '-running')
  await btn(observer, '展开会话').click()
  await expectText(sessionButton(observer, first), '运行中')
  await expectText(sessionButton(observer, other), '已完成')
  await sessionButton(observer, other).tap()
  await observer.waitForURL(url + '/#sessions/' + other)
  await expectText(observer.locator('.current .badge'), '已完成')
  assert.equal(await observer.locator('.permit').count(), 0)
  await btn(observer, '展开会话').click()
  await sessionButton(observer, first).tap()
  await expectText(observer.locator('.live'), '读取项目文件中')
  await sessionButton(p, other).click()
  assert.equal(await send(p, '并行会话 B'), other)
  await sessionButton(p, first).click()
  await expectText(p.locator('.pending-question').last(), '已发送')
  await btn(p, '停止生成').click()
  await expectText(p.locator('.input-area'), '已停止')
  await composer(p).fill('')
  await btn(p, '取回到空输入框').click()
  assert.equal(await composer(p).inputValue(), '停止前已送到进程')
  // The test CLI discarded the cancelled turn. The prior completed turn remains.
  await btn(observer, '展开会话').click()
  await expectText(sessionButton(observer, first), '已完成')
  await expectText(observer.locator('.current .badge'), '已完成')
  await observer.close()
  await sessionButton(p, other).click()
  await send(p, 'LAB_TIMES')
  await expectText(p.locator('.timeline-chat'), '插入的用户消息')
  const replies = p.locator('.chat-message').filter({ hasText: '间隔测试' })
  assert.deepEqual(await replies.locator('time').allTextContents(), [
    (await replies.first().locator('time').getAttribute('title')).slice(0, 16),
    '2 小时前', '12 分钟前', '7 分钟前', '1 分钟前',
  ])
  assert.deepEqual(
    await replies.evaluateAll((rows) => rows.map((row) => !!row.querySelector('.attribution b'))),
    [true, true, true, false, true],
  )
  const last = p.locator('.chat-message').last()
  assert.equal(await last.locator('.attribution b').innerText(), 'Codex')
  assert.equal(await last.locator('.links time').innerText(), '刚刚')
  for (const width of [390, 1366]) {
    await p.setViewportSize({ width, height: 860 })
    await capture(p, width, '-messages')
    const gaps = await replies.nth(3).evaluate((row) => {
      const body = row.querySelector('.reply p').getBoundingClientRect()
      const footer = row.querySelector('time').getBoundingClientRect()
      const prev = row.previousElementSibling.querySelector('time').getBoundingClientRect()
      return [body.top - prev.bottom, footer.top - body.bottom]
    })
    assert.ok(gaps[0] <= 10 && gaps[1] <= 4 && gaps.every((gap) => gap >= 0), String(gaps))
  }
  await btn(p, '加载更早的消息').click()
  await expectText(p.locator('.timeline-chat'), '早期消息 0')
  const timeline = p.locator('.timeline-chat')
  await timeline.evaluate((el) => { el.scrollTop = 110 })
  await btn(p, '回到最新').waitFor()
  const readCount = nativeReads
  await sessionButton(p, first).click()
  const resumed = p.waitForEvent('websocket', (socket) => {
    const params = new URL(socket.url()).searchParams
    return params.get('thread') === other.split('.').at(-1) && !params.has('known')
  })
  await sessionButton(p, other).click()
  await resumed
  await expectText(timeline, '早期消息 0')
  assert.ok(Math.abs((await timeline.evaluate((el) => el.scrollTop)) - 110) < 2)
  assert.ok(nativeReads > readCount)
  console.log('checked relative times, grouped replies, re-read history and reading position')
  assert.equal((await p.request.get(url + '/api/sessions')).status(), 404)
  assert.equal((await get(p, 'tasks')).tasks.length, 0)
  await create(p, docs, a[0])
  await composer(p).fill('第一个新对话 LAB_STEER')
  await composer(p).press('Enter')
  await expectText(p.locator('.live'), '读取项目文件中')
  assert.equal(await chosenTitle.innerText(), '第一个新对话 LAB_STEER')
  const pendingHash = new URL(p.url()).hash
  const pendingId = await p.locator('.chosen .session-open').getAttribute('data-session-id')
  await create(p, docs, a[0])
  assert.notEqual(new URL(p.url()).hash.split('/').at(-1), pendingId)
  const completedId = await send(p, '第二个新对话')
  // The Worker can know the native ID before the first turn finishes.
  // The overview must still return to the local pending view, with its controls.
  await btn(p, '总览').click()
  await p.locator('button.request-row').click()
  await composer(p).waitFor()
  assert.equal(new URL(p.url()).hash, pendingHash)
  assert.equal(await p.locator('.chosen .session-open').getAttribute('data-session-id'), pendingId)
  await expectText(p.locator('.live'), '读取项目文件中')
  await btn(p, '停止生成').click()
  await expectText(p.locator('.input-area'), '已停止')
  assert.equal(await sessionButton(p, pendingId).count(), 0)
  assert.equal(await composer(p).inputValue(), '第一个新对话 LAB_STEER')
  await sessionButton(p, completedId).click()
  console.log('checked parallel conversations and removal of stopped temporary rows')
  await create(p, docs, a[1])
  await checkHints(p, '剩余额度', '已有会话的模型')
  await checkResult(p, '/usage', 'quota remaining')
  const agy = new URL(p.url()).hash.split('/').at(-1)
  assert.equal(await sessionButton(p, agy).count(), 0)
  await agentRadio(p, a[2]).check()
  assert.equal(await p.locator('.welcome').innerText(), '随时可以开始。')
  await checkHints(p, '估算费用', '模型、会话用量')
  await checkResult(p, '/usage', 'Estimated cost')
  await checkResult(p, '/context', 'Context Usage')
  assert.equal(await p.locator('.command-result table').count(), 1)
  await agentRadio(p, a[1]).check()
  await expectText(p.locator('.command-result'), 'quota remaining')
  await composer(p).fill('未发出的内容')
  assert.doesNotMatch(await p.locator('.conversations').innerText(), /草稿|未发出的内容|usage/)
  await create(p, docs, a[1])
  assert.equal(await composer(p).inputValue(), '未发出的内容')
  assert.equal(await p.locator('.command-result').count(), 0)
  console.log('checked command-only pages stay out of the session list')
  // The first reply can finish while another directory is open. Update only
  // the originating directory's selection from the draft to the native ID.
  await create(p, westId, b[0])
  await composer(p).fill('异机同名目录 LAB_DELAY')
  const background = p.waitForResponse((r) => r.url().endsWith('/api/native/send'))
  await composer(p).press('Enter')
  await expectText(p.locator('.live'), '读取项目文件中')
  await directoryButton(p, docs).click()
  assert.equal(await composer(p).inputValue(), '未发出的内容')
  const { thread } = JSON.parse((await (await background).text()).trim().split('\n').at(-1))
  assert.ok(thread)
  assert.equal(new URL(p.url()).hash, '#sessions/' + agy)
  await directoryButton(p, westId).click()
  await p.waitForURL('**/*' + thread)
  await expectText(answer(p), 'WEST · app')
  await checkOrder(p)
  await checkTimer(p)
  await btn(p, '独立 RSI').click()
  const dialog = p.getByRole('dialog')
  assert.equal(await field(dialog, '工作目录').getAttribute('data-value'), String(westId))
  assert.equal(await field(dialog, 'Agent').getAttribute('data-value'), String(b[0]))
  await dialog.locator('input[maxlength="60"]').fill('Project RSI')
  await dialog.locator('textarea[maxlength="4000"]').fill('LAB_RSI')
  await dialog.locator('textarea[maxlength="1000"]').fill('check')
  await choose(field(dialog, '每轮探索节点'), 3)
  const created = p.waitForResponse((r) => r.url().endsWith('/api/tasks') && r.request().method() === 'POST')
  await btn(dialog, '创建并运行').click()
  const task = await (await created).json()
  assert.equal(task.directory_id, westId)
  await expectText(p.locator('.agent-prompt'), 'echo hello')
  await p.reload()
  await expectText(p.locator('.agent-prompt'), 'echo hello')
  for (const width of [1366, 390]) {
    await p.setViewportSize({ width, height: 860 })
    for (const colorScheme of ['light', 'dark']) {
      await p.emulateMedia({ colorScheme })
      await p.waitForFunction((s) => getComputedStyle(document.documentElement).colorScheme === s, colorScheme)
      await p.evaluate(() => document.fonts.ready)
      assert.equal(await p.evaluate(() => document.documentElement.scrollWidth - innerWidth), 0)
      const box = await btn(p, '允许本次请求').boundingBox()
      assert.ok(box && box.x >= 0 && box.x + box.width <= width)
      if (process.env.CAPTURE) await p.screenshot({
        animations: 'disabled',
        path: process.env.CAPTURE + '/rsi-' + width + '-' + colorScheme + '.png',
      })
    }
  }
  await btn(p, '允许本次请求').click()
  let result
  for (let i = 0; i < 100; i++) {
    result = await get(p, 'tasks/' + task.id)
    if (result.state === 'completed') break
    await p.waitForTimeout(180)
  }
  assert.equal(result.state, 'completed')
  assert.equal(result.calls, 8)
  console.log('checked workbench RSI and approval')
  // A reverse proxy may close the connection before any snapshot arrives.
  await p.setViewportSize({ width: 1366, height: 860 })
  await p.routeWebSocket(/\/api\/native\/watch\?/, (ws) => ws.close({ code: 1011 }))
  await p.goto(url + '/#sessions/' + first)
  const fallback = p.waitForResponse((r) => r.url().endsWith('/api/native/read?prefer_cache=true'))
  await p.reload()
  assert.ok((await fallback).ok())
  await expectText(answer(p), 'EAST · app')
  await sessionButton(p, first).waitFor()
  console.log('checked HTTP fallback after WebSocket failure')
  // Exercise several batches without writing synthetic threads to the Agent.
  function mockIndex(ws) {
    const params = new URL(ws.url()).searchParams
    if (params.has('thread')) return ws.connectToServer()
    const sessions = []
    if (+params.get('directory_id') === eastId && +params.get('agent_id') === a[0]) {
      for (let i = 0; i < 72; i++) sessions.push({ thread: 'item-' + i, title: '会话 ' + i })
      sessions.push({ thread: first.split('.').at(-1), title: marker })
    }
    ws.send(JSON.stringify({ sessions }))
  }
  async function scrollFeed(page) {
    const list = page.locator('.conversations .side-list')
    const buttons = list.locator('.session-open')
    await buttons.first().waitFor()
    assert.equal(await buttons.count(), 30)
    assert.doesNotMatch(await page.locator('.conversations').innerText(), /旧版记录|第 1 页/)
    assert.equal(await page.locator('.conversations [aria-label$="一页"]').count(), 0)
    const input = page.getByPlaceholder('搜索会话')
    await input.fill(marker)
    await sessionButton(page, first).waitFor()
    assert.equal(await buttons.count(), 1)
    await input.clear()
    await buttons.nth(29).waitFor()
    for (const count of [60, 73]) {
      await list.evaluate((el) => el.scrollTop = el.scrollHeight)
      await buttons.nth(count - 1).waitFor()
      assert.equal(await buttons.count(), count)
      assert.ok(await list.evaluate((el) => el.scrollTop > 0))
    }
    assert.equal(new Set(await buttons.evaluateAll((rows) => rows.map((el) => el.dataset.sessionId))).size, 73)
    await input.fill('会话 3')
    assert.equal(await buttons.count(), 11)
    assert.equal(await list.evaluate((el) => el.scrollTop), 0)
    await input.clear()
    await buttons.nth(29).waitFor()
    assert.equal(await buttons.count(), 30)
  }
  await p.routeWebSocket(/\/api\/native\/watch\?/, mockIndex)
  await p.goto(url + '/#sessions')
  await p.reload()
  await directoryButton(p, eastId).click()
  await scrollFeed(p)
  const feed = p.locator('.conversations .side-list')
  for (const i of [30, 60]) {
    await feed.evaluate((el) => el.scrollTop = el.scrollHeight)
    await feed.locator('article').nth(i).waitFor()
  }
  await sessionButton(p, first).click()
  await expectText(answer(p), 'EAST · app')
  await directoryButton(p, docs).click()
  await directoryButton(p, eastId).click()
  assert.equal(new URL(p.url()).hash, '#sessions/' + first)
  await p.waitForFunction(() => {
    const list = document.querySelector('.conversations .side-list')
    const row = list.querySelector('.chosen')
    return row && row.getBoundingClientRect().bottom <= list.getBoundingClientRect().bottom + 1
  })
  assert.equal(await p.locator('.conversations .chosen .session-open').getAttribute('data-session-id'), first)
  await p.close()
  const phone = await enter(390, '#sessions')
  await phone.routeWebSocket(/\/api\/native\/watch\?/, mockIndex)
  await btn(phone, '展开目录').click()
  await directoryButton(phone, eastId).click()
  await composer(phone).waitFor()
  assert.equal(await phone.locator('.shade').count(), 0)
  await agentGroup(phone).getByText('Antigravity (agy)', { exact: true }).tap()
  await phone.waitForURL((url) => url.hash.includes('.' + a[1] + '.new'))
  assert.ok(await agentRadio(phone, a[1]).isChecked())
  await agentRadio(phone, a[0]).tap()
  assert.ok(await agentRadio(phone, a[0]).isChecked())
  await btn(phone, '展开会话').click()
  await scrollFeed(phone)
  await phone.close()
  console.log('checked continuous session scrolling, search and selection restoration')
  const mobile = await enter(390, '#sessions/' + first)
  await expectText(answer(mobile), 'EAST · app')
  await capture(mobile, 390)
  await checkMenu(mobile)
  await checkResult(mobile, '/compact', '已压缩上下文')
  await capture(mobile, 390, '-compact')
  await btn(mobile, '展开目录').click()
  const grips = mobile.locator('.directory-grip')
  await grips.nth(1).waitFor()
  const firstGrip = await grips.first().boundingBox()
  const secondGrip = await grips.nth(1).boundingBox()
  const cdp = await mobile.context().newCDPSession(mobile)
  const touch = (type, box) =>
    cdp.send('Input.dispatchTouchEvent', {
      type,
      touchPoints: box ? [{ x: box.x + box.width / 2, y: box.y + box.height / 2 }] : [],
    })
  await touch('touchStart', firstGrip)
  await touch('touchMove', secondGrip)
  await touch('touchEnd')
  const mobileRows = mobile.locator('[data-directory-id]')
  assert.equal(await mobileRows.first().getAttribute('data-directory-id'), String(original[1]))
  assert.equal(await mobile.locator('.directories .chosen').getAttribute('data-directory-id'), String(eastId))
  await directoryButton(mobile, docs).click()
  await agentGroup(mobile).waitFor()
  assert.equal(await mobile.locator('.shade').count(), 0)
  await btn(mobile, '展开目录').click()
  await directoryButton(mobile, eastId).click()
  assert.equal(new URL(mobile.url()).hash, '#sessions/' + first)
  assert.equal(await mobile.locator('.shade').count(), 0)
  await expectText(answer(mobile), 'EAST · app')
  // Simulate an earlier status change on the detail subscription.
  let reportState
  await mobile.routeWebSocket(/\/api\/native\/watch\?.*thread=/, (ws) => {
    const server = ws.connectToServer()
    server.onMessage((raw) => {
      const page = JSON.parse(raw.toString())
      reportState = (state) => ws.send(JSON.stringify({ ...page, session: { ...page.session, state } }))
      ws.send(raw)
    })
  })
  await mobile.reload()
  await expectText(answer(mobile), 'EAST · app')
  reportState('running')
  await expectText(mobile.locator('.current .badge'), '运行中')
  await btn(mobile, '展开会话').click()
  await expectText(sessionButton(mobile, first), '运行中')
  reportState('completed')
  await expectText(sessionButton(mobile, first), '已完成')
  await sessionButton(mobile, other).click()
  await expectText(answer(mobile), 'EAST · app')
  await send(mobile, 'LAB_APPROVE deny')
  await expectText(answer(mobile), 'decline README.md')
  await composer(mobile).fill('LAB_STEER')
  await composer(mobile).press('Enter')
  await expectText(mobile.locator('.live'), '读取项目文件中')
  await composer(mobile).fill('手机补充')
  await checkAction(mobile, '追加')
  await btn(mobile, '追加').tap()
  await checkAction(mobile, '停止生成')
  await capture(mobile, 390, '-steer')
  await composer(mobile).fill('继续')
  await composer(mobile).press('Enter')
  await expectText(answer(mobile), '手机补充 + 继续')
  await send(mobile, 'LAB_HTML')
  await expectText(answer(mobile), 'img')
  assert.equal(await answer(mobile).locator('img, a[href^="javascript:"]').count(), 0)
  assert.equal(await mobile.evaluate(() => Boolean(window.bad)), false)
  await btn(mobile, '独立 RSI').click()
  const mobileDialog = mobile.getByRole('dialog')
  assert.equal(await field(mobileDialog, '工作目录').getAttribute('data-value'), String(eastId))
  await choose(field(mobileDialog, '工作目录'), westId)
  assert.equal(await field(mobileDialog, '主机').getAttribute('data-value'), String(west.id))
  await choose(field(mobileDialog, 'Agent'), b[1])
  assert.equal(await field(mobileDialog, 'Agent').getAttribute('data-value'), String(b[1]))
  await btn(mobileDialog, '创建并运行').scrollIntoViewIfNeeded()
  assert.ok(await mobileDialog.evaluate((d) => d.scrollWidth <= d.clientWidth))
  await mobile.keyboard.press('Escape')
  await mobileDialog.waitFor({ state: 'hidden' })
  // End the send stream without a terminal receipt. Keep the real error and draft.
  await mobile.route('**/api/native/send', (route) =>
    route.fulfill({ contentType: 'application/x-ndjson', body: '{"ready":true}\n' }), { times: 1 })
  await composer(mobile).fill('断线草稿')
  await composer(mobile).press('Enter')
  await expectText(mobile.locator('.input-area .error'), '连接中断')
  assert.equal(await composer(mobile).inputValue(), '')
  await btn(mobile, '取回到空输入框').click()
  assert.equal(await composer(mobile).inputValue(), '断线草稿')
  // A cached conversation must disappear if its subscription is rejected.
  await mobile.routeWebSocket(/\/api\/native\/watch\?.*thread=/, (ws) => ws.close({ code: 4403 }))
  await btn(mobile, '展开会话').click()
  await sessionButton(mobile, first).click()
  await expectText(mobile.locator('.dialogue .error'), '会话访问权限已变化')
  assert.equal(await mobile.locator('.chat-message').count(), 0)
  await mobile.close()
  for (const width of [1366, 390]) {
    const page = await enter(width)
    for (const colorScheme of ['light', 'dark']) {
      await page.emulateMedia({ colorScheme })
      const id = await add(page, east, 'docs/new/' + width + '-' + colorScheme, '新建项目')
      await composer(page).waitFor()
      if (width === 390) await btn(page, '展开目录').click()
      const row = page.locator('[data-directory-id="' + id + '"]')
      await btn(row, '编辑目录').click()
      const editor = page.getByRole('dialog', { name: '编辑目录' })
      assert.doesNotMatch(await editor.innerText(), /归档/)
      if (process.env.CAPTURE)
        await page.screenshot({ path: process.env.CAPTURE + '/edit-dir-' + width + colorScheme + '.png' })
      await btn(editor, '删除目录').click()
      const confirm = page.getByRole('dialog', { name: '永久删除目录' })
      await expectText(confirm, '原生会话会保留')
      assert.ok(await confirm.evaluate((d) => d.scrollWidth <= d.clientWidth))
      if (process.env.CAPTURE)
        await page.screenshot({ path: process.env.CAPTURE + '/delete-dir-' + width + colorScheme + '.png' })
      await page.keyboard.press('Escape')
      await confirm.waitFor({ state: 'hidden' })
      await btn(editor, '删除目录').click()
      await btn(confirm, '永久删除目录').click()
      await row.waitFor({ state: 'detached' })
      await page.waitForURL((url) => url.hash === '#sessions')
      assert.ok(!(await get(page, 'directories')).directories.some((d) => d.id === id))
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth), 0)
    }
    await page.close()
  }
  assert.deepEqual(errors, [])
} catch (e) {
  for (const context of browser.contexts()) {
    for (const page of context.pages()) {
      console.log(page.url(), (await page.locator('body').innerText()).slice(-1200))
      if (process.env.CAPTURE)
        await page.screenshot({ animations: 'disabled', path: process.env.CAPTURE + '/chat-error.png' })
    }
  }
  throw e
} finally {
  await browser.close()
}
