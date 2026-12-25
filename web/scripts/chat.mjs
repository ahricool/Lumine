// tests/chat_lab.py owns the database, host mounts and fixture credentials.
import { choose } from './selection.mjs'
import { chromium } from 'playwright'
import { readFileSync } from 'node:fs'
import { strict as assert } from 'node:assert'
import { randomBytes } from 'node:crypto'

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
const composer = (page) => field(page, '输入消息')
const get = async (page, path) => {
  const res = await page.request.get(url + '/api/' + path)
  assert.ok(res.ok(), path)
  return res.json()
}
async function expectText(locator, text) {
  for (let n = 0; n < 100; n++) {
    if ((await locator.count()) && (await locator.innerText()).includes(text)) return
    await new Promise((resolve) => setTimeout(resolve, 100))
  }
  throw Error('Missing ' + text + ' in ' + (await locator.allInnerTexts()).join(' ').slice(-300))
}
async function enter(width, hash = '') {
  const page = await browser.newPage({ viewport: { width, height: 860 } })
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
  await page.locator('[data-directory-id="' + directory + '"] .directory-open').click()
  await btn(field(page, '会话'), '新建会话').click()
  const dialog = page.locator('dialog[open]')
  assert.doesNotMatch(await dialog.innerText(), /允许本次会话写入|只读会话/)
  await choose(field(dialog, '会话 Agent'), agent)
  await btn(dialog, '创建会话').click()
  await dialog.waitFor({ state: 'hidden' })
  await page.waitForURL('**/#sessions/' + directory + '.' + agent + '.new')
}
async function send(page, content) {
  await composer(page).fill(content)
  const response = page.waitForResponse((r) => r.url().endsWith('/api/native/send'))
  await composer(page).press('Enter')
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
  const eastId = await add(p, east, 'app', '应用服务')
  const westId = await add(p, west, 'app', '应用服务', true)
  const docs = await add(p, east, 'docs', '部署手册')
  const a = Object.values(east.agents)
  const b = Object.values(west.agents)
  const host = field(p, '工作台主机'),
    agent = field(p, '工作台 Agent')
  await choose(host, east.id)
  await choose(agent, a[0])
  await agent.click()
  assert.equal(await p.getByRole('option').count(), 4)
  await agent.press('Escape')
  // The filter controls mount before the directory request completes.
  await p.locator('[data-directory-id="' + docs + '"]').waitFor()
  assert.equal(await p.locator('[data-directory-id]').count(), 2)
  await create(p, eastId, a[0])
  await capture(p, 1366, '-empty')
  await composer(p).fill('输入法选词')
  await composer(p).dispatchEvent('keydown', { key: 'Enter', isComposing: true })
  await composer(p).press('Shift+Enter')
  assert.equal(await composer(p).inputValue(), '输入法选词\n')
  const first = await send(p, '阅读 README ' + marker + ' LAB_DELAY')
  await expectText(answer(p), 'EAST · app')
  await capture(p, 1366)
  await composer(p).fill('草稿 A')
  await create(p, eastId, a[0])
  const other = await send(p, '另一条会话')
  assert.notEqual(other, first)
  await expectText(answer(p), 'EAST · app')
  const search = p.getByPlaceholder('搜索会话')
  await search.fill(marker)
  await sessionButton(p, other).waitFor({ state: 'hidden' })
  await sessionButton(p, first).click()
  assert.equal(await composer(p).inputValue(), '草稿 A')
  await search.fill('')
  assert.equal(await send(p, '再次读取'), first)
  await p.locator('.chat-message[data-role="assistant"]').nth(1).waitFor()
  await p.reload()
  await p.locator('.chat-message[data-role="assistant"]').nth(1).waitFor()
  await composer(p).fill('LAB_SLOW')
  await composer(p).press('Enter')
  await expectText(p.locator('.live'), '读取项目文件中')
  await expectText(p.locator('.current .badge'), '运行中')
  await expectText(sessionButton(p, first), '运行中')
  await expectText(sessionButton(p, other), '已完成')
  const observer = await enter(390, '#sessions/' + first)
  await expectText(observer.locator('.current .badge'), '运行中')
  assert.ok(await composer(observer).isDisabled())
  await capture(observer, 390, '-running')
  await btn(observer, '展开会话').click()
  await expectText(sessionButton(observer, first), '运行中')
  await expectText(sessionButton(observer, other), '已完成')
  await btn(p, '停止生成').click()
  await expectText(p.locator('.input-area'), '已停止')
  // The test CLI discarded the cancelled turn. The prior completed turn remains.
  await expectText(sessionButton(observer, first), '已完成')
  await expectText(observer.locator('.current .badge'), '已完成')
  await observer.close()
  assert.equal((await get(p, 'sessions')).sessions.length, 0)
  assert.equal((await get(p, 'tasks')).tasks.length, 0)
  await create(p, westId, b[0])
  await send(p, '异机同名目录')
  await expectText(answer(p), 'WEST · app')
  await p.close()
  const mobile = await enter(390, '#sessions/' + first)
  await expectText(answer(mobile), 'EAST · app')
  await capture(mobile, 390)
  // Simulate a new turn reported by detail RPC before the list index catches up.
  const readUrl = '**/api/native/read'
  await mobile.route(readUrl, async (route) => {
    const response = await route.fetch()
    const page = await response.json()
    page.session.state = 'running'
    await route.fulfill({ response, json: page })
  })
  await expectText(mobile.locator('.current .badge'), '运行中')
  await btn(mobile, '展开会话').click()
  await expectText(sessionButton(mobile, first), '运行中')
  await mobile.unroute(readUrl)
  await expectText(sessionButton(mobile, first), '已完成')
  await sessionButton(mobile, other).click()
  await expectText(answer(mobile), 'EAST · app')
  await send(mobile, 'LAB_HTML')
  await expectText(answer(mobile), 'img')
  assert.equal(await answer(mobile).locator('img, a[href^="javascript:"]').count(), 0)
  assert.equal(await mobile.evaluate(() => Boolean(window.bad)), false)
  await mobile.close()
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
