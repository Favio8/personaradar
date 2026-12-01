import { test, expect } from '@playwright/test'

const dimensionKeys = ['novelty', 'method', 'experiments', 'limitations', 'reproducibility']
const paper = {
  id: 999999, title: '合成论文 · 全文评审样本', authors: ['Synthetic Author'],
  abstract: 'Synthetic abstract', summary_zh: '合成评审样本',
  url: 'https://example.org/paper', pdf_url: null, source: 'openalex', venue: 'ICML',
  year: 2020, lane: 'classic', relevance_score: 85, relevance_reason: '与合成研究方向匹配',
  classic_reason: '2020 年发表，被引与方向相关性依据',
  citations: [{ provider: 'openalex', count: 100, fetched_at: '2026-11-08T00:00:00Z' }],
  venue_evidence: null, review_status: 'ready', review_error: null, review_progress: 100,
  quality_score: 80, review_model: 'synthetic-review-model', review_rule_version: 'v1',
  review_created_at: '2026-11-08T00:00:00Z', document_url: null,
  features: { review: true, library: true }, library_directions: [],
  review: {
    paper_type: 'method', severity: 'minor', reading_advice: '建议阅读原文并核对实验条件',
    strengths: ['合成优点'], concerns: ['合成局限'], sources: [],
    dimensions: Object.fromEntries(dimensionKeys.map(key => [key, {
      score: 4, reason: '此处展示可核查的分项依据', confidence: 'medium', gaps: [],
      evidence: [{ locator: 'pdf:1', quote: 'Synthetic original evidence excerpt.' }],
    }])),
    assets: [{ kind: 'code', ownership: 'official', purpose: '作者实现',
      url: 'https://example.org/code', access_status: 'verified', checked_at: null,
      evidence: { locator: 'pdf:1', quote: 'Synthetic code evidence excerpt.' } }],
  },
}

test('Feishu paper link survives login and retries only failed direction imports', async ({ page }, info) => {
  let loggedIn = false
  const posts: number[] = []
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname
    const reply = (json: unknown) => route.fulfill({ json })
    if (path.endsWith('/auth/login')) { loggedIn = true; return reply({ username: 'synthetic' }) }
    if (path.endsWith('/auth/me')) return loggedIn
      ? reply({ username: 'synthetic', display_name: '合成成员', chats: [] })
      : route.fulfill({ status: 401, json: { detail: 'Login required' } })
    if (path.endsWith('/review')) return reply(paper)
    if (path.endsWith('/lab-directions')) return reply({ total: 2, items: [
      { id: 1, name: '课题组方向 A', status: 'active' },
      { id: 2, name: '课题组方向 B', status: 'active' },
    ] })
    const target = path.match(/\/lab-directions\/(\d+)\/materials$/)
    if (target && route.request().method() === 'POST') {
      const id = Number(target[1])
      posts.push(id)
      expect(route.request().postDataJSON().paper_ids).toEqual([999999])
      if (id === 2 && posts.filter(value => value === 2).length === 1) {
        return route.fulfill({ status: 422, json: { detail: { message: '合成容量限制' } } })
      }
      return reply({ created: [{ id: id * 100 }], skipped: [] })
    }
    return reply({ items: [], total: 0, page: 1, page_size: 20 })
  })
  await page.goto('/portal/papers?paper_id=999999&action=add-to-direction')
  await expect(page).toHaveURL(/\/portal\/login$/)
  await page.getByLabel('学号', { exact: true }).fill('synthetic')
  await page.getByLabel('密码', { exact: true }).fill('synthetic-password')
  await page.getByRole('button', { name: '进入个人主页' }).click()
  await expect(page).toHaveURL(/paper_id=999999&action=add-to-direction/)
  const dialog = page.getByRole('dialog', { name: '加入方向资料库' })
  await expect(dialog.getByText(paper.title)).toBeVisible()
  expect(posts).toEqual([])
  await dialog.getByRole('combobox').click()
  await page.locator('.ant-select-dropdown:visible').getByText('课题组方向 A', { exact: true }).click()
  await page.locator('.ant-select-dropdown:visible').getByText('课题组方向 B', { exact: true }).click()
  await page.keyboard.press('Escape')
  await dialog.getByRole('button', { name: '确认加入' }).click()
  await expect(dialog.getByText('合成容量限制')).toBeVisible()
  await expect(dialog.getByText('已加入', { exact: true })).toHaveCount(1)
  await dialog.getByRole('button', { name: '重试失败项' }).click()
  await expect(dialog.getByText('已加入', { exact: true })).toHaveCount(2)
  expect(posts).toEqual([1, 2, 2])
  await expect(dialog.getByRole('button', { name: '确认加入' })).toBeDisabled()
  await page.screenshot({ path: info.outputPath('multi-direction-result.png'), fullPage: true })
})

test('classic discovery shows citation provenance, five review dimensions and original evidence', async ({ page }, info) => {
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname
    if (path.endsWith('/auth/me')) return route.fulfill({ json: { username: 'synthetic', chats: [] } })
    if (path.endsWith('/review')) return route.fulfill({ json: paper })
    if (path.endsWith('/paper-discovery')) return route.fulfill({ json: { items: [paper], total: 1 } })
    return route.fulfill({ json: { items: [], total: 0 } })
  })
  await page.goto('/portal/paper-discovery')
  await page.getByRole('tab', { name: '经典回顾', exact: true }).click()
  await expect(page.getByText(/openalex 被引 100/)).toBeVisible()
  await page.getByRole('button', { name: '质量与可复现性', exact: true }).click()
  const drawer = page.getByRole('dialog', { name: '论文质量与可复现性' })
  for (const label of ['创新性', '方法合理性', '实验与论证支撑', '局限性', '可复现性']) {
    await expect(drawer.getByText(`${label} · 4/5`, { exact: true })).toBeVisible()
  }
  await drawer.getByText('创新性 · 4/5', { exact: true }).click()
  await expect(drawer.getByText('Synthetic original evidence excerpt.', { exact: true })).toBeVisible()
  await expect(drawer.getByText('作者资源', { exact: true })).toBeVisible()
  await expect(drawer.getByText('PDF 第 1 页').first()).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBeTruthy()
  await page.screenshot({ path: info.outputPath('grounded-review.png'), fullPage: true, animations: 'disabled' })
})

test('admin sees academic-source pauses and task-scoped search receipts', async ({ page }, info) => {
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname
    if (path.endsWith('/auth/me')) return route.fulfill({ json: { username: 'synthetic-admin' } })
    if (path.endsWith('/paper-discovery/status')) return route.fulfill({ json: {
      enabled: true, review_enabled: true, gate_enabled: false, classics_enabled: false,
      openalex_configured: false, review_states: { ready: 1 }, budgets: [],
      search_usage: { by_scope: [] },
      source_pauses: [{ provider: 'openalex', status: 'paused', until: '2026-11-09T00:00:00Z' }],
      paper_search_receipts: [{ id: 'receipt-1', provider: 'tencent', scope_kind: 'paper_review',
        scope_id: 'synthetic-review-task', generation: 2, status: 'succeeded',
        requested_at: '2026-11-08T10:00:00Z', reused: 1, credits: 1 }],
    } })
    return route.fulfill({ json: { items: [], total: 0 } })
  })
  await page.goto('/paper-discovery')
  await expect(page.getByText(/openalex 来源暂停至/)).toBeVisible()
  await page.getByText('最近论文任务检索回执', { exact: true }).click()
  await expect(page.getByText('synthetic-review-task', { exact: true })).toBeVisible()
  await page.screenshot({ path: info.outputPath('source-pause-and-receipt.png'), fullPage: true })
})
