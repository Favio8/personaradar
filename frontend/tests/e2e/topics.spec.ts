import { expect, test, type Page } from '@playwright/test'

const sample = {
  id: 'topic-1', topic: '感算一体研究进展', instructions: '从材料、系统的角度分别调研进展和作用', owner_name: '小明',
  source_types: ['paper', 'web', 'news', 'industry'], status: 'completed', stage: '调研完成', error: null,
  created_at: '2026-09-14T04:00:00Z', can_retry: true, warnings: [], queries: ['in-sensor computing'],
  report: { summary: '材料创新与系统集成推动感算一体发展。', sections: [{ title: '材料与系统进展', content: '材料稳定性及系统集成仍有局限。', source_ids: [1] }] },
  sources: [{ id: 1, title: 'In-sensor computing research', url: 'https://example.org/research', kind: 'paper', evidence: '论文摘要', published_at: '2025-03-01', provider: 'crossref', fetched_at: '2026-09-14T04:00:00Z', cache_status: 'stale', fetch_status: 'challenge' }],
}
const usage = [{ provider: 'tencent', unit: 'calls', used: 8, sent: 8, reused: 0, succeeded: 8, unknown: 0, expired: 0, failed: 0, in_flight: 0 }]
const budget = { provider: 'tencent', unit: 'calls', date: '2026-10-12', timezone: 'Asia/Shanghai', limit: 500, reserved: 0, settled: 8, unknown: 0, remaining: 492, request_count: 8, blocked_reason: null }

async function mockTopics(page: Page, member: boolean, loggedIn = true, reviewed = false) {
  const calls: { path: string; body: Record<string, unknown> }[] = []
  const discussions: Record<string, unknown>[] = []
  const deliveries: Record<string, unknown>[] = []
  let created = false
  let authenticated = loggedIn
  const realm = member ? 'member' : 'admin'
  await page.route('**/api/**', async route => {
    const url = new URL(route.request().url())
    const path = url.pathname
    const method = route.request().method()
    const fulfill = (json: unknown, status = 200) => route.fulfill({ status, json })
    if (path.endsWith('/auth/me')) return fulfill(authenticated ? { username: 'student', display_name: '小明', chats: [] } : { detail: '请登录' }, authenticated ? 200 : 401)
    if (path.endsWith('/auth/login')) { authenticated = true; return fulfill({ ok: true }) }
    if (path === '/api/admin/paid-search-budget') return fulfill(budget)
    if (path === `/api/${realm}/topics/targets`) return fulfill({ chats: [{ id: 'chat_a', name: '材料研究群' }, { id: 'chat_b', name: '系统研究群' }], users: [{ id: 'ou_self', name: '小明' }, { id: 'ou_other', name: '小红' }] })
    if (method === 'POST') {
      const body = route.request().postDataJSON() ?? {}
      calls.push({ path, body })
      if (path.endsWith('/topics')) { created = true; return fulfill({ ...sample, status: 'queued' }, 202) }
      if (path.endsWith('/send')) {
        const ids = member ? ['ou_self'] : body.target_ids as string[]
        deliveries.splice(0, deliveries.length, ...ids.map(id => ({ id, target_id: id, target_type: member ? 'user' : body.target_type, target_name: id, status: 'success', error: null, updated_at: sample.created_at })))
        return fulfill({ items: deliveries }, 202)
      }
      if (path.endsWith('/discussions')) {
        const parent = discussions.find(item => item.id === body.parent_id)
        const item = { ...body, id: `discussion-${discussions.length}`, author_name: '小明', author_role: realm, created_at: sample.created_at, can_retry: true, status: 'completed', error: null,
          answer: body.kind === 'question' ? { answer: '**需要进一步验证材料的长期稳定性。**\n\n1. 补充长期稳定性实验\n2. 补充系统集成仿真', source_ids: [1] } : {}, parent: parent ? { author_name: parent.author_name, content: parent.content } : null }
        discussions.unshift(item)
        return fulfill(item, 201)
      }
    }
    if (path.endsWith('/discussions')) return fulfill({ items: discussions, total: discussions.length })
    const view = reviewed ? {
      ...sample,
      report: { ...sample.report, quality_review: { checked: true, revision_count: 1, scope: '模型基于现有证据的审阅，不替代独立学术评审' } },
      sources: sample.sources.map(source => ({ ...source, support_role: 'background', provenance: { mirror: true } })),
    } : sample
    const row = member ? view : { ...view, paid_usage: usage }
    if (path.endsWith('/topics')) return fulfill({ items: created || !member ? [row] : [], total: created || !member ? 1 : 0, ...(member ? {} : { usage_totals: { used: 8, sent: 8, reused: 0, reports: 1, by_provider: usage } }) })
    if (path.endsWith('/topic-1')) return fulfill({ ...row, deliveries })
    return fulfill({ detail: `Unexpected mock request ${path}` }, 404)
  })
  return calls
}

test('reviewed report shows review limits and source purpose without changing send permissions', async ({ page }) => {
  await mockTopics(page, true, true, true)
  await page.goto('/portal/topics?report=topic-1')
  const drawer = page.getByRole('dialog', { name: sample.topic, exact: true })
  await expect(drawer.getByText('已完成要求与证据的模型审阅')).toBeVisible()
  await expect(drawer.getByText('模型基于现有证据的审阅，不替代独立学术评审')).toBeVisible()
  await expect(drawer.getByText('背景资料', { exact: true })).toBeVisible()
  await expect(drawer.getByText('百科镜像，需核对原始来源')).toBeVisible()
  await expect(drawer.getByRole('button', { name: /私发给自己/ })).toBeVisible()
})

test('student creates, previews, sends only to self, comments and follows up with AI', async ({ page }, info) => {
  const calls = await mockTopics(page, true)
  await page.goto('/portal/topics')
  await page.getByRole('button', { name: /新建调研/ }).click()
  await page.getByRole('button', { name: /使用感算一体示例/ }).click()
  await page.getByRole('button', { name: '开始调研' }).click()
  const drawer = page.getByRole('dialog', { name: '感算一体研究进展', exact: true })
  await expect(drawer.getByText('材料创新与系统集成推动感算一体发展。')).toBeVisible()
  await expect(drawer.getByRole('link', { name: '[1] In-sensor computing research' }).first()).toHaveAttribute('href', 'https://example.org/research')
  await expect(drawer.getByText('来源暂不可用，使用旧缓存', { exact: true })).toBeVisible()
  await expect(drawer.getByText('页面要求访问验证', { exact: true })).toBeVisible()
  // Members never see paid-search counters.
  await expect(page.getByText(/今日已用/)).toHaveCount(0)
  await expect(page.getByText(/累计 \d+ 次/)).toHaveCount(0)
  await drawer.getByRole('button', { name: /私发给自己/ }).click()
  await expect(page.getByRole('radio', { name: '发送到群' })).toHaveCount(0)
  await page.getByRole('button', { name: '确认私发给自己' }).click()
  await expect(drawer.getByText('发送成功', { exact: true })).toBeVisible()
  expect(calls.find(call => call.path.endsWith('/send'))?.body).toEqual({ target_type: 'user' })
  await drawer.getByRole('tab', { name: '讨论与 AI 追问' }).click()
  await page.getByRole('textbox', { name: '评论或追问内容' }).fill('材料稳定性值得讨论')
  await drawer.getByRole('button', { name: '发表评论', exact: true }).click()
  await expect(drawer.getByText('材料稳定性值得讨论', { exact: true })).toBeVisible()
  await drawer.getByText('问 AI', { exact: true }).click()
  await page.getByRole('textbox', { name: '评论或追问内容' }).fill('材料在系统集成中的瓶颈是什么？')
  await drawer.getByRole('button', { name: '提交 AI 追问' }).click()
  await expect(drawer.getByText('需要进一步验证材料的长期稳定性。', { exact: true })).toBeVisible()
  // The answer is Markdown: bold and list syntax render instead of showing raw ** markers.
  await expect(drawer.locator('.topic-ai-answer .topic-markdown strong')).toHaveCount(1)
  await expect(drawer.locator('.topic-ai-answer .topic-markdown li')).toHaveCount(2)
  await expect(drawer.locator('.topic-ai-answer .topic-markdown').getByText('**')).toHaveCount(0)
  await drawer.getByRole('button', { name: '回复', exact: true }).first().click()
  await page.getByRole('textbox', { name: '评论或追问内容' }).fill('有哪些验证方法？')
  await drawer.getByRole('button', { name: '提交 AI 追问' }).click()
  await expect.poll(() => calls.filter(call => call.path.endsWith('/discussions')).length).toBe(3)
  expect(calls.at(-1)?.body.parent_id).toBe('discussion-1')
  await page.screenshot({ path: info.outputPath('topic-discussion.png'), fullPage: true })
  await page.reload()
  await expect(drawer.getByText('材料创新与系统集成推动感算一体发展。')).toBeVisible()
  await page.screenshot({ path: info.outputPath('topic-report.png'), fullPage: true })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy()
})

test('mentor sees per-report and total paid-search usage', async ({ page }) => {
  await mockTopics(page, false)
  await page.goto('/topics')
  await expect(page.getByRole('columnheader', { name: '消耗' })).toBeVisible()
  await expect(page.getByRole('cell', { name: '8 次' })).toBeVisible()
  await expect(page.getByText(/今日已用/)).toBeVisible()
  await expect(page.getByText(/累计 8 次 · 覆盖 1 份调研/)).toBeVisible()
  await page.getByRole('button', { name: '查看' }).click()
  await expect(page.getByRole('dialog', { name: '感算一体研究进展', exact: true }).getByText('8 次消耗')).toBeVisible()
})

test('mentor selects multiple groups and private recipients', async ({ page }, info) => {
  const calls = await mockTopics(page, false)
  await page.goto('/topics?report=topic-1')
  const drawer = page.getByRole('dialog', { name: '感算一体研究进展', exact: true })
  await drawer.getByRole('button', { name: /发送报告/ }).click()
  await page.getByRole('combobox', { name: '选择接收对象' }).click()
  await page.getByText('材料研究群', { exact: true }).last().click()
  await page.getByText('系统研究群', { exact: true }).last().click()
  await page.getByRole('button', { name: '确认发送（2）' }).click()
  await expect.poll(() => calls.length).toBe(1)
  expect(calls[0].body).toEqual({ target_type: 'chat', target_ids: ['chat_a', 'chat_b'] })
  await drawer.getByRole('button', { name: /发送报告/ }).click()
  await page.getByRole('radio', { name: '私发成员', exact: true }).check()
  await page.getByRole('combobox', { name: '选择接收对象' }).click()
  await page.getByText('小红', { exact: true }).last().click()
  await page.getByRole('button', { name: '确认发送（1）' }).click()
  await expect.poll(() => calls.length).toBe(2)
  expect(calls[1].body).toEqual({ target_type: 'user', target_ids: ['ou_other'] })
  await drawer.getByRole('tab', { name: '报告', exact: true }).click()
  await page.screenshot({ path: info.outputPath('mentor-topic.png'), fullPage: true })
})

test('Feishu report link survives member login', async ({ page }) => {
  await mockTopics(page, true, false)
  await page.goto('/portal/topics?report=topic-1')
  await expect(page).toHaveURL(/\/portal\/login$/)
  await page.getByLabel('学号', { exact: true }).fill('student')
  await page.getByLabel('密码', { exact: true }).fill('testpassword')
  await page.getByRole('button', { name: '进入个人主页' }).click()
  await expect(page).toHaveURL(/\/portal\/topics\?report=topic-1$/)
  await expect(page.getByText('材料创新与系统集成推动感算一体发展。')).toBeVisible()
})
