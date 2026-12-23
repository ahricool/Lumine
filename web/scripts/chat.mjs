// tests/chat_lab.py owns the database, host mounts and fixture credentials.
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
    await picker.selectOption(String(east.id))
    await field(dialog, Object.keys(east.agents)[0]).check()
    await picker.selectOption(String(host.id))
    await dialog.getByRole('checkbox', { checked: true }).waitFor({ state: 'detached' })
  }
  assert.equal(await dialog.getByRole('combobox', { name: '所属主机' }).inputValue(), String(host.id))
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
  await field(dialog, '会话 Agent').selectOption(String(agent))
  const saved = page.waitForResponse(
    (r) => r.url().endsWith('/api/sessions') && r.request().method() === 'POST',
  )
  await btn(dialog, '创建会话').click()
  const res = await saved
  assert.ok(res.ok(), await res.text())
  await dialog.waitFor({ state: 'hidden' })
  const id = (await res.json()).id
  await page.waitForURL('**/#sessions/' + id)
  return id
}
async function send(page, session, content) {
  await composer(page).fill(content)
  await page.getByRole('button', {name: '发送', exact: true, disabled: false}).waitFor()
  const req = page.waitForResponse(
    (r) => r.url().endsWith('/api/sessions/' + session + '/messages') && r.request().method() === 'POST',
  )
  await composer(page).press('Enter')
  const res = await req
  assert.ok(res.ok(), await res.text())
  return (await res.json()).task_id
}
async function checkReply(page, task, content) {
  await expectText(answer(page), content)
  for (let i = 0; i < 80; i++) {
    const t = await get(page, 'tasks/' + task)
    if (t.state === 'completed') {
      await btn(page, '停止生成').waitFor({ state: 'hidden' })
      return
    }
    await page.waitForTimeout(120)
  }
  throw Error('No reply for ' + task)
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
  await host.selectOption(String(east.id))
  await agent.selectOption(String(a[0]))
  assert.equal(await agent.locator('option').count(), 4)
  // The filter controls mount before the directory request completes.
  await p.locator('[data-directory-id="' + docs + '"]').waitFor()
  assert.equal(await p.locator('[data-directory-id]').count(), 2)
  const first = await create(p, eastId, a[0])
  await capture(p, 1366, '-empty')
  await composer(p).fill('输入法选词')
  await composer(p).dispatchEvent('keydown', { key: 'Enter', isComposing: true })
  await composer(p).press('Shift+Enter')
  assert.equal(await composer(p).inputValue(), '输入法选词\n')
  assert.equal((await get(p, 'sessions/' + first)).messages.length, 0)
  const key = await send(p, first, '阅读 README，总结启动步骤。记住 ' + marker + ' LAB_DELAY')
  await expectText(answer(p), '读取项目文件中')
  assert.equal((await get(p, 'tasks/' + key)).state, 'running')
  await p.context().setOffline(true)
  await p.waitForTimeout(2300)
  await p.context().setOffline(false)
  await checkReply(p, key, 'EAST · app')
  assert.equal(await p.locator('.chat-message[data-role="assistant"]').count(), 1)
  await capture(p, 1366)
  await composer(p).fill('草稿 A')
  const other = await create(p, eastId, a[0])
  assert.equal(await composer(p).inputValue(), '')
  await composer(p).fill('草稿 B')
  const card = sessionButton(p, other).locator('..')
  await btn(card, '重命名').click()
  const dialog = p.locator('dialog[open]')
  await field(dialog, '会话标题').fill('切换后继续')
  await btn(dialog, '保存').click()
  await expectText(card, '切换后继续')
  await btn(card, '置顶').click()
  await btn(card, '取消置顶').waitFor()
  const search = p.getByPlaceholder('搜索会话')
  await search.fill('切换后')
  await sessionButton(p, first).waitFor({ state: 'hidden' })
  await sessionButton(p, other).waitFor()
  assert.equal(await p.locator('[data-session-id]').count(), 1)
  await search.fill('')
  await sessionButton(p, first).waitFor()
  await btn(card, '归档').click()
  await card.waitFor({ state: 'hidden' })
  await btn(p, '已归档会话').click()
  await btn(card, '恢复').click()
  await card.waitFor({ state: 'hidden' })
  await btn(p, '查看活动会话').click()
  await sessionButton(p, other).waitFor()
  await sessionButton(p, first).click()
  await p.waitForURL('**/#sessions/' + first)
  assert.equal(await composer(p).inputValue(), '草稿 A')
  await btn(p, '收起目录').click()
  await btn(p, '收起会话').click()
  await p.reload({ waitUntil: 'domcontentloaded' })
  await btn(p, '展开目录').click()
  await btn(p, '展开会话').click()
  await host.selectOption(String(west.id))
  await checkReply(p, await send(p, first, '刚才的标记是什么？ LAB_MEMORY'), marker)
  await btn(p, '启动 RSI').click()
  await field(dialog, '任务目标').fill('设计启动流程')
  await field(dialog, '验收标准').fill('包含操作步骤')
  await dialog.getByRole('combobox', { name: '每轮探索节点' }).selectOption('3')
  const rsi = p.waitForResponse(
    (r) => r.url().endsWith('/sessions/' + first + '/rsi') && r.request().method() === 'POST',
  )
  await btn(dialog, '创建并运行').click()
  const response = await rsi
  assert.ok(response.ok(), await response.text())
  const linked = p.locator('[data-role="rsi"]')
  await expectText(linked, '模型最高分 85')
  await expectText(linked, 'RSI 回填')
  await capture(p, 1366, '-rsi')
  await btn(linked, '查看详情').click()
  await btn(p, '返回会话').click()
  await expectText(linked, 'RSI 回填')
  await host.selectOption(String(west.id))
  const second = await create(p, westId, b[0])
  await checkReply(p, await send(p, second, '读一下 README。'), 'WEST · app')
  await host.selectOption(String(east.id))
  await agent.selectOption(String(a[1]))
  const third = await create(p, docs, a[1])
  await checkReply(p, await send(p, third, '读一下 README。'), 'EAST · docs')
  await agent.selectOption(String(a[2]))
  const fourth = await create(p, docs, a[2])
  await checkReply(p, await send(p, fourth, 'LAB_WRITE'), '已写入')
  await agent.selectOption(String(a[0]))
  await p.locator('[data-directory-id="' + eastId + '"] .directory-open').click()
  await sessionButton(p, other).click()
  assert.equal(await composer(p).inputValue(), '')
  const paused = await send(p, other, 'LAB_SLOW')
  await expectText(answer(p), '读取项目文件中')
  const pause = await p.request.post(url + '/api/tasks/' + paused + '/pause', {
    headers: { 'X-Lumine': 'agent' },
    data: {},
  })
  assert.ok(pause.ok(), await pause.text())
  await btn(p, '继续').waitFor()
  await composer(p).fill('暂停期间保留草稿')
  assert.ok(await btn(p, '发送').isDisabled())
  await btn(p, '取消').click()
  await btn(p, '重试').waitFor()
  assert.equal(await composer(p).inputValue(), '暂停期间保留草稿')
  const slow = await send(p, other, 'LAB_SLOW')
  await expectText(answer(p), '读取项目文件中')
  await btn(p, '停止生成').click()
  await btn(p.locator('.chat-message[data-role="assistant"]').last(), '重试').waitFor()
  assert.equal((await get(p, 'tasks/' + slow)).state, 'cancelled')
  const bg = await send(p, other, '阅读 README。LAB_DELAY')
  await sessionButton(p, first).click()
  await expectText(answer(p), marker)
  await p.close()

  const mobile = await enter(390, '#sessions/' + other)
  await checkReply(mobile, bg, 'EAST · app')
  const timeline = mobile.locator('.timeline-chat')
  const jump = btn(mobile, '回到最新')
  await mobile.waitForFunction(() => {
    const el = document.querySelector('.timeline-chat')
    return el && el.scrollHeight - el.scrollTop - el.clientHeight < 4
  })
  await capture(mobile, 390)
  const later = await send(mobile, other, 'README 再次核验 LAB_DELAY')
  await btn(mobile, '停止生成').waitFor()
  await timeline.evaluate((el) => {
    el.scrollTop = 0
  })
  await jump.waitFor()
  await checkReply(mobile, later, 'EAST · app')
  await jump.waitFor()
  assert.equal(await timeline.evaluate((el) => el.scrollTop), 0)
  await btn(mobile, '展开目录').click()
  await mobile.locator('[data-directory-id="' + eastId + '"] .directory-open').click()
  await sessionButton(mobile, first).click()
  await expectText(answer(mobile), marker)
  await btn(mobile, '展开会话').click()
  await sessionButton(mobile, other).click()
  await jump.waitFor()
  assert.equal(await timeline.evaluate((el) => el.scrollTop), 0)
  await jump.click()
  await jump.waitFor({ state: 'hidden' })
  await btn(mobile, '展开会话').click()
  await sessionButton(mobile, first).click()
  await expectText(answer(mobile), marker)
  await checkReply(mobile, await send(mobile, first, 'LAB_HTML'), 'img')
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
