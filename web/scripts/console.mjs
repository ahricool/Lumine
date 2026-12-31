// Target only the disposable local lab in tests/lab.py.
import { choose } from './selection.mjs'
import { chromium, request } from 'playwright'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
const password = readFileSync(0, 'utf8')
assert.ok(password, '请通过 tests/lab.py 启动浏览器测试')
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM })
try {
  for (const width of [1366, 390]) {
    const page = await browser.newPage({ viewport: { width, height: 860 } })
    await page.route('https://ahri.cool/**', (route) => route.abort())
    page.setDefaultTimeout(7500)
    const errors = []
    page.on('pageerror', (err) => errors.push(err.message))
    const btn = (name, root = page) => root.getByRole('button', { name, exact: true }).first()
    const click = (name, root) => btn(name, root).click()
    const label = (text, root = page) => root.getByLabel(text, { exact: true })
    const wait = (text) => page.getByText(text, { exact: true }).first().waitFor()
    const capture = async (name) => {
      await page.waitForTimeout(350)
      const extra = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)
      assert.equal(extra, 0, name)
      console.log(width, name)
      if (process.env.CAPTURE)
        await page.screenshot({ path: process.env.CAPTURE + '/' + name + width + '.png' })
    }
    const suffix = String(Date.now()).slice(-7)
    const dialog = page.locator('dialog[open]')
    try {
      await page.emulateMedia({ colorScheme: 'light' })
      await page.goto('http://127.0.0.1:18741/', { waitUntil: 'domcontentloaded' })
      await page.getByPlaceholder('请输入邮箱').fill('test@localhost.org')
      await click('下一步')
      await page.getByPlaceholder('请输入密码').fill(password)
      await click('登录')
      await wait('运行总览')
      await wait('实时在线')
      await wait('当前没有未结束的工作台请求。')
      assert.doesNotMatch(await page.locator('main').innerText(), /累计用量|今日完成|今日失败|最近活动|在途调用/)
      const east = page.locator('article.machine').filter({ hasText: 'EAST' })
      await east.getByText('在线', { exact: true }).waitFor()
      await capture('overview')
      await click('主机详情', east)
      assert.match(await page.locator('article:focus').innerText(), /EAST/)
      await click('总览')
      await wait('当前没有未结束的工作台请求。')

      // Fail the next permit read. Missing data must not be presented as idle.
      await page.route('**/api/native/permits', (route) => route.fulfill({ status: 503 }), { times: 1 })
      await click('刷新')
      await page.getByText(/工作台请求读取失败/).waitFor()
      assert.doesNotMatch(await page.locator('.requests').innerText(), /没有未结束/)
      await click('重试', page.locator('.requests'))
      await wait('当前没有未结束的工作台请求。')
      // A missing sample, a valid zero and a stale heartbeat are different states.
      const samples = async (route) => {
        const response = await route.fetch()
        const data = await response.json()
        const host = (name) => data.hosts.find((h) => h.config.name === name)
        host('EAST').health.cpu = 0
        delete host('EAST').health.memory_used
        host('WEST').link = null
        host('WEST').health.cpu = 99
        await route.fulfill({ response, json: data })
      }
      await page.route('**/api/overview', samples)
      await click('刷新')
      const west = page.locator('article.machine').filter({ hasText: 'WEST' })
      await west.getByText('离线', { exact: true }).waitFor()
      assert.equal(await west.locator('.gauge').count(), 0)
      assert.equal(await east.locator('.gauge').count(), 1)
      assert.match(await east.locator('.gauge').innerText(), /0\.0%/)
      await page.unroute('**/api/overview', samples)
      await click('刷新')
      await west.getByText('在线', { exact: true }).waitFor()
      const main = await page.locator('main.wrap').boundingBox()
      const bar = page.locator('header .bar')
      const overviewBar = await bar.boundingBox()
      assert.equal(overviewBar.x, main.x)
      assert.equal(overviewBar.width, main.width)
      await click('工作台')
      await page.locator('.desk-filters').waitFor()
      const filters = await page.locator('.desk-filters').boundingBox()
      assert.deepEqual(await bar.boundingBox(), overviewBar)
      const desk = await page.locator('.desk').boundingBox()
      assert.equal(desk.x, filters.x)
      assert.equal(desk.width, filters.width)
      assert.equal(desk.x, width > 930 ? 24 : main.x)
      assert.equal(desk.width, width > 930 ? width - 48 : main.width)
      await capture('studio-width')
      await click('总览')
      await wait('运行总览')
      assert.equal((await page.locator('main.wrap').boundingBox()).width, main.width)
      const scheme = async (expected) => {
        await page.waitForFunction((value) => {
          const root = getComputedStyle(document.documentElement)
          return root.colorScheme === value && root.opacity === '1'
        }, expected)
      }
      const theme = (name) => page.getByRole('radio', { name, exact: true })
      await click('账号菜单')
      assert.ok(await theme('跟随系统').isChecked())
      await page.emulateMedia({ colorScheme: 'dark' })
      await scheme('dark')
      await theme('浅色').check()
      await scheme('light')
      await theme('深色').check()
      await page.emulateMedia({ colorScheme: 'light' })
      await scheme('dark')
      await page.reload({ waitUntil: 'domcontentloaded' })
      await scheme('dark')
      await wait('实时在线')
      await click('账号菜单')
      assert.ok(await theme('深色').isChecked())
      await capture('theme')
      await page.getByText('主题', { exact: true }).click()
      await page.keyboard.press('Escape')
      assert.equal(await btn('账号菜单').getAttribute('aria-expanded'), 'false')
      assert.ok(await btn('账号菜单').evaluate((el) => el === document.activeElement))
      await click('账号菜单')
      await click('个人资料')
      await label('昵称', dialog).waitFor()
      await capture('profile')
      await click('关闭', dialog)
      await click('账号菜单')
      await theme('跟随系统').check()
      await scheme('light')
      if (width === 1366) await theme('深色').check()
      await page.getByRole('heading', { name: '运行总览' }).click()
      assert.equal(await btn('账号菜单').getAttribute('aria-expanded'), 'false')
      // Another client completes runs while this tab is offline (including a partial first run).
      const peer = await request.newContext({
        baseURL: 'http://127.0.0.1:18741',
        storageState: await page.context().storageState(),
        extraHTTPHeaders: { 'X-Lumine': 'agent' },
      })
      try {
        const name = '重连' + suffix
        const task = await (
          await peer.post('/api/tasks', {
            data: {
              title: name,
              goal: 'SYNC',
              criteria: 'result',
              mode: 'direct',
              agent_id: 1,
            },
          })
        ).json()
        const path = '/api/tasks/' + task.id
        const run = async () => assert.equal((await peer.post(path + '/run', { data: {} })).status(), 202)
        const done = async () => {
          for (let i = 0; i < 200; i++) {
            const state = (await (await peer.get(path)).json()).state
            if (state === 'completed') return
            assert.ok(['assigned', 'starting', 'queued', 'running'].includes(state), state)
            await page.waitForTimeout(70)
          }
          throw new Error('Run did not complete')
        }
        await run()
        await click('任务中心')
        await page.locator('.task-list').filter({ hasText: name }).click()
        const select = label('切换运行')
        await select.waitFor()
        const firstText = await select.innerText()
        await page.context().setOffline(true)
        await wait('实时连接中断，正在重新连接…')
        await done()
        for (let i = 0; i < (width === 1366 ? 26 : 6); i++) {
          await run()
          await done()
        }
        const runs = await (await peer.get(path + '/runs?limit=100')).json()
        const events = await (await peer.get(path + '/events?limit=200')).json()
        assert.ok(events.length > 50)
        while (events.length % 200 === 0) {
          const chunk = await (await peer.get(path + '/events?limit=200&before=' + events.at(-1).id)).json()
          if (!chunk.length) break
          events.push(...chunk)
        }
        await page.context().setOffline(false)
        await wait('实时在线')
        await select.click()
        for (let i = 0; i < 60 && (await page.getByRole('option').count()) !== runs.length; i++)
          await page.waitForTimeout(150)
        const options = await page.getByRole('option').allTextContents()
        console.log(width, firstText, '=>', options.length, '/', runs.length)
        assert.deepEqual(
          options.map((s) => Number(s.match(/#(\d+)/)[1])),
          runs.map((r) => r.id),
        )
        assert.ok(options.every((s) => s.includes('已完成')))
        await choose(select, runs.at(-1).id)
        await wait('隔离测试服务返回的文本。')
        const ids = () =>
          page.locator('[data-event-id]').evaluateAll((nodes) => nodes.map((e) => Number(e.dataset.eventId)))
        assert.deepEqual(
          await ids(),
          events.map((e) => e.id),
        )
        await click('仅看当前 Run')
        assert.deepEqual(
          await ids(),
          events.filter((e) => e.run_id === runs.at(-1).id).map((e) => e.id),
        )
        assert.match(await page.locator('details[open]').last().innerText(), /已提交检查点.*32 tokens/)
        await click('显示整个任务')
        // Another client deletes the task while this tab is disconnected.
        await page.context().setOffline(true)
        await wait('实时连接中断，正在重新连接…')
        assert.equal((await peer.delete(path)).status(), 200)
        await page.context().setOffline(false)
        await page.getByText(/任务不存在/).waitFor()
        assert.equal(await page.getByRole('heading', { name }).count(), 0)
        assert.equal(await btn('删除任务').count(), 0)
        await click('总览')
      } finally {
        await peer.dispose()
      }
      await click('主机')
      await click('测试连接')
      await page.getByRole('status').waitFor()
      await capture('hosts')
      await click('测试连接', page.locator('article').filter({ hasText: 'EAST' }).first())
      await page.getByText(/EAST · 连接正常/).waitFor()
      await click('新增主机')
      assert.doesNotMatch(await dialog.innerText(), /账号池/)
      assert.doesNotMatch(await dialog.innerText(), /最大并发|调用并发/)
      await label('名称', dialog).fill('测试节点' + suffix)
      await label('SSH 账号', dialog).evaluate((el) => {
        if (el.value !== 'root') throw Error('SSH')
      })
      await capture('managed-host')
      const desc = await label('描述', dialog).boundingBox()
      assert.ok((await btn('保存并部署', dialog).boundingBox()).y - desc.y - desc.height >= 20)
      const deployment = dialog.getByRole('combobox', { name: '部署方式' })
      await deployment.click()
      await dialog.getByRole('option', { name: '自行部署 · 令牌接入' }).waitFor()
      await capture('deployment-menu')
      await page.keyboard.press('Escape')
      assert.equal(await deployment.getAttribute('aria-expanded'), 'false')
      await deployment.press('ArrowDown')
      await deployment.press('Enter')
      await label('服务端配置引用', dialog).fill('ENV')
      await click('保存', dialog)
      await dialog.getByText(/默认连接参数/).waitFor()
      await label('服务端配置引用', dialog).fill('LAB' + suffix)
      await click('保存', dialog)
      const host = page.locator('article').filter({ hasText: '测试节点' + suffix })
      await click('维护', host)
      await click('结束维护', host)
      await click('停止接单', host)
      await click('恢复接单', host)
      assert.ok(await btn('删除主机', host).isDisabled())
      await click('停用', host)
      await click('停用接入', dialog)
      await click('启用', host)
      assert.doesNotMatch(await host.innerText(), /账号池/)
      await click('编辑', host)
      assert.doesNotMatch(await dialog.innerText(), /最大并发|调用并发/)
      await label('描述', dialog).fill('demo')
      await click('保存', dialog)
      await click('停用', host)
      await click('停用接入', dialog)
      await btn('启用', host).waitFor()
      await click('任务中心')
      await label('主机筛选').click()
      await page.getByRole('option', { name: '测试节点' + suffix }).click()
      await click('主机')
      // An isolated managed card exercises the destructive action without
      // contacting a real host. SSH removal is covered in test_provision.py.
      let removed = false
      const updated_at = '2026-12-29T00:00:00Z'
      const overview = async (route) => {
        const response = await route.fetch()
        const json = await response.json()
        const example = json.hosts.find((h) => h.config.name === 'EAST')
        json.hosts.push({
          ...example, id: 999999, link: null, online: false, used: 0, active: 0, held: 0,
          config: { ...example.config, name: '测试卸载', enabled: !removed },
          deployment: { username: 'test', state: removed ? 'uninstalled' : 'ready', target: 'a'.repeat(40), updated_at },
        })
        await route.fulfill({ response, json })
      }
      await page.route('**/api/overview', overview)
      await page.route('**/api/hosts/999999/disable', async (route) => {
        assert.deepEqual(route.request().postDataJSON(), { updated_at })
        removed = true
        await route.fulfill({ status: 202, json: { ok: true } })
      })
      assert.equal(await page.getByText('已归档', { exact: true }).count(), 0)
      await click('删除主机', host)
      await capture('delete-host')
      await click('取消', dialog)
      await click('删除主机', host)
      await click('永久删除主机', dialog)
      await host.waitFor({ state: 'hidden' })
      await click('任务中心')
      assert.equal(await label('主机筛选').innerText(), '全部主机')
      await click('主机')
      const managed = page.locator('article').filter({ hasText: '测试卸载' })
      await click('停用', managed)
      assert.match(await dialog.innerText(), /Lumine_work/)
      await capture('uninstall')
      if (width === 390) {
        await page.emulateMedia({ colorScheme: 'dark' })
        await scheme('dark')
        await capture('uninstall-dark')
        await page.emulateMedia({ colorScheme: 'light' })
      }
      await page.keyboard.press('Escape')
      await dialog.waitFor({ state: 'hidden' })
      assert.ok(!removed && await btn('删除主机', managed).isDisabled())
      await click('停用', managed)
      await click('停用并卸载', dialog)
      await managed.getByText('已卸载', { exact: true }).waitFor()
      assert.ok(removed && await btn('删除主机', managed).isEnabled())
      await click('启用', managed)
      await btn('启用并安装', dialog).waitFor()
      await click('取消', dialog)
      await page.unroute('**/api/overview', overview)

      assert.equal(await page.getByRole('button', { name: 'Agent', exact: true }).count(), 0)
      await click('设置')
      await label('项目').fill('测试项目')
      await page.getByRole('textbox', { name: '工作空间', exact: true }).fill('工作区' + suffix)
      await click('添加工作空间')
      await wait('已保存工作空间')
      assert.equal(await label('全局 Run 上限').count(), 0)
      await click('保存调度设置')
      await wait('已更新调度设置')
      await capture('settings')
      await click('用户与权限')
      await choose(label('选择用户'), 2)
      assert.equal(await label('并发 Run 配额').count(), 0)
      await click('保存账号')
      await wait('变更已保存')
      const access = (name) =>
        page.locator('.row.event').filter({ has: page.getByText(name, { exact: true }) })
      const target = access('EAST')
      await click('授权', target)
      await target.getByText('已授权').waitFor()
      await capture('access')
      await click('撤销', target)
      await target.getByText('未授权').waitFor()
      await click('任务中心')
      const start = page.getByRole('button', { name: '开始日期', exact: true })
      await start.click()
      const calendar = page.getByRole('dialog', { name: '开始日期' })
      await calendar.waitFor()
      await capture('date-menu')
      const chosenDate = await calendar.locator('[tabindex="0"]').getAttribute('aria-label')
      const tomorrow = new Date(chosenDate + 'T00:00:00Z')
      tomorrow.setUTCDate(tomorrow.getUTCDate() + 1)
      await page.keyboard.press('ArrowRight')
      await page.keyboard.press('Enter')
      assert.equal(await start.innerText(), tomorrow.toISOString().slice(0, 10))
      await start.click()
      await calendar.getByRole('button', { name: '今天' }).click()
      assert.match(await start.innerText(), /\d{4}-\d{2}-\d{2}/)
      await start.click()
      await calendar.getByRole('button', { name: '清除' }).click()
      assert.equal(await start.innerText(), '开始日期')
      await page.getByPlaceholder('搜索任务名称').fill('not-found-' + suffix)
      await wait('暂无匹配的任务')
      await page.getByPlaceholder('搜索任务名称').fill('')
      const submit = async (mode, goal, agent) => {
        await click('新建任务')
        await label('任务名称', dialog).fill('浏览器测试' + suffix)
        await label('任务目标', dialog).fill(goal)
        await label('验收标准', dialog).fill('输出文本')
        await choose(label('执行模式', dialog), mode)
        await choose(label('Agent', dialog), agent)
        if (mode === 'rsi') await choose(label('每轮探索节点', dialog), 3)
        await capture('create')
        await click('创建并运行', dialog)
        await wait('运行工作台')
      }
      await submit('direct', 'SLOW', '2')
      await wait('运行中')
      await click('暂停')
      await wait('已暂停')
      await click('继续运行')
      await wait('运行中')
      await click('取消')
      await wait('已取消')
      await click('重试')
      await wait('运行中')
      await click('取消')
      await wait('已取消')
      await submit('direct', 'long'.repeat(750), '3')
      await wait('已完成')
      await capture('direct')
      await click('任务中心')
      await capture('tasks')
      await submit('rsi', '总结任务', '1')
      await wait('已完成')
      await capture('workbench')
      await click('RSI 探索与评估')
      await wait('探索树')
      await page.locator('.visuals').scrollIntoViewIfNeeded()
      await capture('rsi')
      await click('回放池')
      await page.getByText(/共 1 棵/).waitFor()
      await click('迭代记录')
      await click('任务详情')
      await page.context().setOffline(true)

      await page.getByText(/实时连接中断/).waitFor()
      await page.context().setOffline(false)

      await wait('实时在线')
      await click('删除任务')
      await click('永久删除任务', dialog)
      await page.waitForURL((url) => !url.hash)
      await page.getByPlaceholder('搜索任务名称').waitFor()
      await click('总览')
      await capture('connected')
      await click('账号菜单')
      await click('个人资料')
      await click('退出登录', dialog)
      await page.getByPlaceholder('请输入邮箱').waitFor()
      await scheme(width === 1366 ? 'dark' : 'light')
      await capture('login')
      assert.deepEqual(errors, [])
    } catch (e) {
      console.log((await page.locator('body').innerText()).slice(0, 1200), errors)
      throw e
    } finally {
      await page.close()
    }
  }
} finally {
  await browser.close()
}
