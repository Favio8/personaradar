import { test, expect } from '@playwright/test'

test('admin source health and confirmed correction, followed by paid budget', async ({ page }, info) => {
  const notices: Record<string, unknown>[] = []
  let budgetRead = false
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname
    const respond = (json: unknown) => route.fulfill({ json })
    if (path === '/api/workspace') return respond({ single_user_mode: false })
    if (path.endsWith('/auth/me')) return respond({ username: 'synthetic', display_name: '合成验收用户' })
    if (path.endsWith('/news-feeds')) return respond({ total: 1, items: [{ id: 1, name: 'AIHOT 精选', url: 'https://aihot.news/feed.xml', source_kind: 'official_rss', enabled: true, etag: 'synthetic', fetch_failures: 0, recent_grouped_items: 3, last_success_at: '2026-09-29T12:00:00Z' }] })
    if (path.endsWith('/news-source-notices')) {
      notices.push(route.request().postDataJSON())
      return respond({ id: 'synthetic-notice', historical_cards: '已发出的飞书卡片无法自动召回' })
    }
    if (path.endsWith('/system/status')) return respond({ services: [], checked_at: '2026-09-29T12:00:00Z' })
    if (path.endsWith('/paid-search-budget')) {
      budgetRead = true
      return respond({ date: '2026-09-29', timezone: 'Asia/Shanghai', limit: 0, reserved: 0, settled: 0, unknown: 0, remaining: 0, blocked_reason: 'budget_zero' })
    }
    return route.fulfill({ status: 403, json: { detail: 'synthetic denied' } })
  })
  await page.goto('/news-feeds')
  await expect(page.getByText('含论文分类', { exact: true })).toBeVisible()
  await expect(page.getByText('近七天参与同事实归并 3 条', { exact: true })).toBeAttached()
  await page.getByRole('button', { name: '记录更正/撤回', exact: true }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('AIHOT 条目或事件 ID').fill('synthetic-item')
  await dialog.getByLabel('原因', { exact: true }).fill('合成更正通知')
  await dialog.getByLabel('再次输入相同 ID 确认').fill('wrong')
  await dialog.getByRole('button', { name: '确认记录' }).click()
  await expect(dialog.getByText('两次 ID 必须一致', { exact: true })).toBeVisible()
  expect(notices).toHaveLength(0)
  await dialog.getByLabel('再次输入相同 ID 确认').fill('synthetic-item')
  await page.screenshot({ path: info.outputPath('source-notice.png'), fullPage: true })
  await dialog.getByRole('button', { name: '确认记录' }).click()
  await expect.poll(() => notices.length).toBe(1)
  expect(notices[0]).toMatchObject({ provider: 'aihot', external_id: 'synthetic-item', action: 'corrected', confirmation: 'synthetic-item' })
  await page.goto('/system')
  await expect(page.getByText('搜索调用已关闭', { exact: true })).toBeVisible()
  expect(budgetRead).toBe(true)
  await page.screenshot({ path: info.outputPath('paid-budget.png'), fullPage: true })
})

test('saved student preferences keep new default source unchecked and save explicitly', async ({ page }, info) => {
  let saved: { feeds: { feed_id: number; enabled: boolean }[] } | undefined
  const items = [{ id: 1, name: '既有来源', url: 'https://example.org/rss', enabled: true, feed_enabled: true }, { id: 2, name: 'AIHOT 精选', url: 'https://aihot.news/feed.xml', enabled: false, feed_enabled: true }]
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname
    if (path === '/api/workspace') return route.fulfill({ json: { single_user_mode: false } })
    if (path.endsWith('/auth/me')) return route.fulfill({ json: { username: 'synthetic', display_name: '合成学生', chats: [] } })
    if (path.endsWith('/profile')) return route.fulfill({ json: {
      profile: null, chats: [], follows_enabled: false, paper_sources: { editable: false },
    } })
    if (path.endsWith('/academic-profile')) return route.fulfill({ json: { enabled: false } })
    if (path.endsWith('/news-feeds')) {
      if (route.request().method() === 'PUT') {
        saved = route.request().postDataJSON()
        items.forEach(item => { item.enabled = saved!.feeds.find(f => f.feed_id === item.id)!.enabled })
      }
      return route.fulfill({ json: { customized: true, items } })
    }
    return route.fulfill({ status: 403, json: { detail: 'synthetic denied' } })
  })
  await page.goto('/portal/profile')
  const aihot = page.getByRole('switch', { name: '订阅 AIHOT 精选' })
  await expect(aihot).not.toBeChecked()
  await page.screenshot({ path: info.outputPath('saved-preferences.png'), fullPage: true })
  await aihot.check()
  expect(saved).toBeUndefined()
  await page.getByRole('button', { name: /保存资讯源/ }).click()
  await expect.poll(() => saved?.feeds.find(f => f.feed_id === 2)?.enabled).toBe(true)
  await expect(aihot).toBeChecked()
})
