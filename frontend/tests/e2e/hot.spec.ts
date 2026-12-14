import { test, expect, type Page } from '@playwright/test'

const stamp = '2026-09-29T12:00:00+08:00'
const entry = { rank: 1, event_id: 'event-1', title: '合成模型发布', summary: '两家独立合成来源报道了模型发布，另有后续版本更新。', heat_index: '15.0', source_count: 2, report_count: 3, trend: 'unknown', first_report_at: stamp, latest_at: stamp, badges: [], spark: [null, null, 10, 12, 15], links: [{ news_item_id: 1, title: '模型发布', url: 'https://aihot.news/items/synthetic', original_url: 'https://example.org/release', source_name: '合成来源', provider: 'aihot' }] }

async function mockHot(page: Page, member = false, stale = false) {
  const realm = member ? 'member' : 'admin'
  const receipt = {
    id: 'b0bcfead-da55-4019-b18f-ae7b92484926', target_type: member ? 'user' : 'chat',
    target_id: member ? 'self' : 'chat', status: 'queued',
  }
  const calls: {path: string; body: Record<string, unknown>}[] = []
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname
    const params = new URL(route.request().url()).searchParams
    const respond = (json: unknown, status = 200) => route.fulfill({ json, status })
    if (path === '/api/workspace') return respond({ single_user_mode: false })
    if (path.endsWith('/auth/me')) return respond({ username: 'synthetic', display_name: '合成验收用户', chats: [] })
    if (route.request().method() === 'POST') {
      const body = route.request().postDataJSON() || {}
      calls.push({ path, body })
      if (path.endsWith('/preview')) return respond({ preview_token: 'preview-1', targets: [{ target_type: member ? 'user' : 'chat', target_id: member ? 'self' : 'chat', entries: [entry], excluded_event_ids: [] }] })
      if (path.endsWith('/deliveries')) return respond({ deliveries: [receipt] }, 202)
      if (path.endsWith('/recompute')) return respond({ status: 'preparing', job_id: 'job-1' }, 202)
    }
    if (path.endsWith('/targets')) return respond({ chats: member ? [] : [{ id: 'chat', name: '合成群' }], users: [{ id: 'self', name: '我自己' }] })
    if (path.endsWith('/deliveries')) {
      expect(params.getAll('ids')).toEqual([receipt.id])
      return respond({ deliveries: [{ ...receipt, status: 'unknown', error: '模拟超时，请核验平台收据' }] })
    }
    if (path.endsWith('/events/event-1')) return respond({ ...entry, currently_ranked: true, coverage: { note: '只包含当前可见订阅', feeds: 2, lagging: 0 }, facts: [{ fact_id: 'fact-1', summary: '模型发布事实', reports: entry.links.map(r => ({ ...r, source_at: stamp })) }, { fact_id: 'fact-2', summary: '后续版本独立保留', reports: [] }], hourly_points: [null, 10, 12, 15].map((v, i) => ({ hour_at: stamp, heat_index: v, complete: i > 0 })), contributions: [{ publisher_key: 'domain:example.org', source_at: stamp, contribution: '10.0' }] })
    if (path === '/api/' + realm + '/hot') return respond({ snapshot_id: 'snapshot-1', entries: params.get('q') ? [] : [entry], stale, empty_reason: params.get('q') ? '当前筛选无热点' : null, computed_at: stamp, coverage: { feeds: 2, healthy: 2, lagging: 0, pending_items: 0 } })
    if (path.endsWith('/topics')) return respond({ items: [], total: 0, capabilities: { ai_news_enabled: true } })
    return respond({ detail: '没有权限或内容不存在' }, 403)
  })
  return calls
}

for (const member of [false, true]) {
  test((member ? 'member' : 'admin') + ' filters, details and preview-confirm with unknown receipt', async ({ page }, info) => {
    const calls = await mockHot(page, member)
    if (member) await page.addInitScript(() => Object.defineProperty(crypto, 'randomUUID', { value: undefined }))
    const prefix = member ? '/portal' : ''
    await page.goto(prefix + '/hot')
    await expect(page.getByText('热度 15.0', { exact: true })).toBeVisible()
    await expect(page.getByRole('button', { name: '重算本地榜单' })).toHaveCount(member ? 0 : 1)
    await page.getByRole('textbox', { name: '搜索热点' }).fill('不存在')
    await expect(page.getByText('当前筛选无热点', { exact: true })).toBeVisible()
    await page.getByRole('textbox', { name: '搜索热点' }).fill('')
    await page.getByRole('checkbox', { name: '选择 合成模型发布' }).check()
    await page.screenshot({ path: info.outputPath('hot-ranking.png'), fullPage: true })
    await page.getByRole('button', { name: member ? /私发给自己/ : /预览并分享/ }).click()
    if (!member) {
      await page.getByRole('combobox', { name: '接收目标' }).click()
      await page.getByText('群：合成群', { exact: true }).click()
      await page.getByRole('combobox', { name: '接收目标' }).press('Escape')
    }
    await page.getByRole('button', { name: '生成预览', exact: true }).click()
    await expect(page.getByRole('button', { name: '确认发送以上预览' })).toBeVisible()
    expect(calls.filter(c => c.path.endsWith('/deliveries'))).toHaveLength(0)
    await page.screenshot({ path: info.outputPath('hot-preview.png'), fullPage: true })
    await page.getByRole('button', { name: '确认发送以上预览' }).click()
    await expect(page.getByText((member ? '我自己' : '合成群') + ' · 结果未知，需核验收据', { exact: true })).toBeVisible()
    await expect(page.getByRole('button', { name: '重试发送' })).toHaveCount(0)
    const sends = calls.filter(c => c.path.endsWith('/deliveries'))
    expect(sends).toHaveLength(1)
    expect(sends[0].body.client_request_id).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/)
    await page.getByRole('link', { name: '1. 合成模型发布' }).click()
    await expect(page.getByText('后续版本独立保留', { exact: true })).toBeVisible()
    await expect(page.getByRole('link', { name: '原文', exact: true })).toHaveAttribute('href', 'https://example.org/release')
    await page.screenshot({ path: info.outputPath('hot-event.png'), fullPage: true })
    await page.getByRole('link', { name: '围绕此事件调研' }).click()
    await expect(page.getByRole('dialog')).toBeVisible()
    await expect(page.getByRole('dialog').getByRole('textbox', { name: /主题/ })).toHaveValue('合成模型发布')
    expect(calls.filter(c => c.path.endsWith('/topics'))).toHaveLength(0)
    if (member) expect((calls.find(c => c.path.endsWith('/preview'))?.body.targets as {target_id: string}[])[0].target_id).toBe('self')
  })
}

test('changing recipients invalidates the old preview and batches both receipts', async ({ page }) => {
  await mockHot(page)
  const targets = [{ target_type: 'chat', target_id: 'chat' }, { target_type: 'user', target_id: 'self' }]
  const deliveries = targets.map((target, i) => ({
    ...target, id: `7307b7d8-8062-4666-8c34-924a2a7e511${i}`, status: 'queued',
  }))
  const batches: string[][] = []
  const sent: string[] = []
  await page.route('**/api/admin/hot/preview', route => {
    const selected = route.request().postDataJSON().targets as typeof targets
    return route.fulfill({ json: {
      preview_token: 'preview-' + selected.length,
      targets: selected.map(target => ({ ...target, entries: [entry], excluded_event_ids: [] })),
    } })
  })
  await page.route('**/api/admin/hot/deliveries*', route => {
    if (route.request().method() === 'POST') {
      sent.push(route.request().postDataJSON().preview_token)
      return route.fulfill({ status: 202, json: { deliveries } })
    }
    batches.push(new URL(route.request().url()).searchParams.getAll('ids'))
    return route.fulfill({ json: { deliveries: deliveries.map(d => ({ ...d, status: 'sent' })) } })
  })
  await page.goto('/hot')
  await page.getByRole('checkbox', { name: '选择 合成模型发布' }).check()
  await page.getByRole('button', { name: /预览并分享/ }).click()
  const recipients = page.getByRole('combobox', { name: '接收目标' })
  const confirm = page.getByRole('button', { name: '确认发送以上预览' })
  for (const label of ['群：合成群', '成员：我自己']) {
    await recipients.click()
    await page.getByText(label, { exact: true }).click()
    await recipients.press('Escape')
    await expect(confirm).toHaveCount(0)
    await page.getByRole('button', { name: '生成预览' }).click()
    await expect(confirm).toBeVisible()
  }
  await confirm.click()
  await expect(page.getByText('合成群 · 已发送', { exact: true })).toBeVisible()
  await expect(page.getByText('我自己 · 已发送', { exact: true })).toBeVisible()
  expect(sent).toEqual(['preview-2'])
  expect(batches).toEqual([deliveries.map(row => row.id)])
})

test('stale projection cannot be sent and admin recompute is an explicit action', async ({ page }) => {
  const calls = await mockHot(page, false, true)
  await page.goto('/hot')
  await page.getByRole('checkbox', { name: '选择 合成模型发布' }).check()
  await expect(page.getByRole('button', { name: /预览并分享/ })).toBeDisabled()
  await page.getByRole('button', { name: '重算本地榜单' }).click()
  await expect.poll(() => calls.filter(c => c.path.endsWith('/recompute')).length).toBe(1)
})

test('invisible event shows forbidden error without event content', async ({ page }) => {
  await mockHot(page, true)
  await page.goto('/portal/hot/events/hidden')
  await expect(page.getByText('没有权限或内容不存在', { exact: true })).toBeVisible()
  await expect(page.getByText('合成模型发布', { exact: true })).toHaveCount(0)
})

for (const incomplete of [true, false]) {
  test(`empty ranking explains ${incomplete ? 'collection gaps' : 'insufficient publishers'}`, async ({ page }) => {
    await mockHot(page, true)
    const reason = incomplete ? '采集覆盖不足，尚不能据此判断没有热点；请查看来源采集状态' : '当前已采集事件均不足两家独立来源，暂未形成合格热点'
    await page.route(/\/api\/member\/hot(?:\?|$)/, route => route.fulfill({ json: {
      entries: [], empty_reason: reason, partial: incomplete, computed_at: stamp,
      coverage: { feeds: 2, healthy: incomplete ? 1 : 2, lagging: incomplete ? 1 : 0, pending_items: 0,
        diagnostics: { recent_reports: 4, events: 4, qualified_events: 0 },
        details: [{ feed_id: 1, name: '可见订阅源', status: incomplete ? 'failed' : 'healthy', error_code: incomplete ? 'upstream_denied' : undefined, last_success_at: stamp }] },
    } }))
    await page.goto('/portal/hot')
    await expect(page.getByText(reason, { exact: true })).toBeVisible()
    await expect(page.getByText(/2 个已启用源/)).toBeVisible()
    await expect(page.getByText(/待整理为零仅表示/)).toBeVisible()
    await expect(page.getByText(/4 篇报道 · 4 个已整理事件 · 0 个满足/)).toBeVisible()
    await page.getByText('查看订阅来源采集状态', { exact: true }).click()
    await expect(page.getByText('可见订阅源', { exact: true })).toBeVisible()
    await expect(page.getByText(incomplete ? '上游拒绝访问' : '采集正常', { exact: true })).toBeVisible()
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy()
  })
}

test('pending content is distinct from collection failure', async ({ page }) => {
  await mockHot(page, true)
  await page.route(/\/api\/member\/hot(?:\?|$)/, route => route.fulfill({ json: {
    entries: [], partial: true, empty_reason: '内容正在整理，完成后将重新计算热点',
    coverage: { feeds: 2, healthy: 2, lagging: 0, pending_items: 3 },
  } }))
  await page.goto('/portal/hot')
  await expect(page.getByText('内容正在整理，完成后将重新计算热点', { exact: true })).toBeVisible()
  await expect(page.getByText('部分内容仍在整理，完成后重新计算热点', { exact: true })).toBeVisible()
  await expect(page.getByText('部分来源采集落后，历史比较可能不可用', { exact: true })).toHaveCount(0)
})
