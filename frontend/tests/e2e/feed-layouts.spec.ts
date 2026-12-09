import { expect, test, type Page } from '@playwright/test'

// Synthetic responses only: these checks exercise the layouts, not a real model or research library.
const decision = (page: number, locator: string, observed: string, tier = 'must_read') => ({
  document_id: 'doc-' + page, schema_version: 1, policy_version: 'p1', input_version: 'i1',
  text_model: 'openbmb/minicpm5-2b:2b', vision_model: 'openbmb/minicpm-v4.7:1b', critic_model: null,
  proposed_tier: tier, downgrade_reason: null, deliverable: true, gate_reasons: [],
  visual_review: [{ stage: 'overview', pages: [page], outcome: 'confirmed', reason: '含主结果表' }],
  decision: {
    schema_version: 1, tier, raw_relevance: 94, summary_zh: '', core_method: '多头自注意力替代循环与卷积。',
    key_results: ['WMT14 英德翻译 BLEU 27.3（base）。'], must_read_reason: '与你的序列建模方向直接相关。',
    topic_fit: ['序列建模', '注意力机制'], critic_passed: true, critic_reason: '读数与原表一致。',
    evidence: [{ source_id: 'pdf', page, locator, observed }],
  },
})

const paper = (id: number, title: string, summary: string, score: number, snapshot: unknown) => ({
  id, chat_id: 'local', chat_name: null, channel: 'digest', status: 'pushed', score, rank: id,
  reason: '命中画像「序列建模」，你最近收藏的论文引用了此文。', recommended_at: '2026-12-06T09:05:00Z', pushed_at: null,
  feedback_actions: [], comment_count: 0, read_at: null, decision: snapshot,
  paper: { id, source: 'arxiv', title, abstract: summary, summary_zh: summary, keywords: ['Transformer'], authors: ['Ashish Vaswani', 'Noam Shazeer'],
    url: `https://arxiv.org/abs/${id}`, pdf_url: null, categories: ['cs.CL'], published_at: '2017-06-12', venue: 'arXiv · cs.CL' },
})

const items = [
  paper(1, 'Attention Is All You Need', '提出完全基于多头自注意力的 Transformer 架构，在 WMT14 翻译任务上刷新 BLEU。', 94,
    decision(8, 'Table 2', 'Transformer (base model) · BLEU / EN-DE = 27.3')),
  paper(2, 'LoRA: Low-Rank Adaptation of Large Language Models', '冻结预训练权重，只训练注入每层的低秩矩阵。', 89,
    decision(6, 'Table 2', 'RoBERTa-base (LoRA) · GLUE Avg. = 87.2')),
  paper(3, 'Event-based Vision: A Survey', '系统梳理事件相机的成像原理、算法与应用。', 76, null),
]

const newsItems = [
        { id: 1, title: '开源社区发布新一批端侧多模态评测集', source: 'AIHOT', url: 'https://example.org/1', published_at: '2026-12-07T02:00:00Z',
          summary: '', ai_summary: null, can_summarize: false, read_at: null, feedback: null, topics: [] },
  { id: 2, title: '事件相机数据集新增夜间驾驶子集', source: 'AI 日报', url: 'https://example.org/2', published_at: '2026-12-06T08:00:00Z',
    summary: '', ai_summary: null, can_summarize: false, read_at: null, feedback: null, topics: [] },
]

const tableSvg = `<svg xmlns="http://www.w3.org/2000/svg" width="420" height="150" font-family="Georgia" font-size="13">
<rect width="420" height="150" fill="#fff"/><line x1="10" y1="22" x2="410" y2="22" stroke="#222"/><line x1="10" y1="40" x2="410" y2="40" stroke="#222"/>
<text x="14" y="36" font-weight="bold">Model</text><text x="300" y="36" font-weight="bold">EN-DE</text>
<text x="14" y="62">ConvS2S</text><text x="300" y="62">25.16</text><rect x="10" y="70" width="400" height="22" fill="#C8372D" opacity=".1"/>
<text x="14" y="86">Transformer (base model)</text><rect x="292" y="72" width="56" height="18" fill="none" stroke="#C8372D" stroke-width="1.5"/>
<text x="300" y="86" fill="#C8372D" font-weight="bold">27.3</text><text x="14" y="110">Transformer (big)</text><text x="300" y="110">28.4</text>
<line x1="10" y1="120" x2="410" y2="120" stroke="#222"/></svg>`

async function setup(page: Page, layout: string, readIds = new Set<number>()) {
  await page.addInitScript(layout => {
    if (layout) localStorage.setItem('radar.feedLayout', layout)
    window.__TAURI_INTERNALS__ = { invoke: async <T,>(cmd: string) => (cmd === 'desktop_runtime'
      ? { phase: 'ready', base: location.origin } : cmd === 'desktop_startup_preview' ? null : false) as T }
  }, layout)
  await page.route('**/api/**', async route => {
    const url = new URL(route.request().url())
    if (url.pathname.endsWith('/evidence-image')) {
      return route.fulfill({ contentType: 'image/svg+xml', body: tableSvg })
    }
    if (url.pathname.match(/\/delivery\/papers\/\d+\/reading$/)) {
      readIds.add(Number(url.pathname.split('/').at(-2)))
      return route.fulfill({ json: { ok: true } })
    }
    if (url.pathname === '/api/member/radar/delivery/news' && url.searchParams.get('item_id')) {
      const id = Number(url.searchParams.get('item_id'))
      return route.fulfill({ json: { has_more: false, topics: [], items: newsItems.filter(item => item.id === id) } })
    }
    const unread = url.searchParams.get('read_state') === 'unread'
    const listed = items.filter(item => !unread || !readIds.has(item.id))
    const data: Record<string, unknown> = {
      '/api/workspace': { single_user_mode: true },
      '/api/member/profile': { profile: { member_profile_id: 1, display_name: '测试学者', research_direction: 'Sequence modeling',
        keywords: ['transformer'], negative_keywords: [], has_confirmed_directions: true } },
      '/api/member/workspace-settings': { llm_provider: 'ollama', ollama_base_url: 'http://127.0.0.1:11434', zotero_mode: 'disabled',
        minicpm_text_model: 'openbmb/minicpm5-2b:2b' },
      '/api/member/workspace-settings/local-models': { available: true, engine: 'bundled', phase: 'complete',
        configured_text_ready: true, configured_vision_ready: true, models: [] },
      '/api/member/radar/scans/latest': { id: 'scan-1', status: 'completed', created_at: '2026-12-07T01:00:00Z',
        phases: { papers: { status: 'completed', published: 2, candidates: 4 }, news: { status: 'skipped' } } },
      '/api/member/recommendations': { total: listed.length, page: 1, page_size: 20, items: listed,
        facets: { all: 3, must_read: 2, visual: 2, downgraded: 0 } },
      '/api/member/zotero/collections': { mode: 'disabled', items: [], total: 0, page_size: 100 },
      '/api/member/zotero/exports': { items: [] },
      '/api/member/feedback': { ok: true },
      '/api/member/radar/profile-events': { events: [], layers: { explicit: { directions: [{ name: '序列建模', weight: 0.88 },
        { name: '事件视觉', weight: 0.72 }, { name: '端侧多模态', weight: 0.6 }] }, inferred: { directions: [{ name: '高效微调', weight: 0.46 }] },
        temporary: { directions: [{ name: '医学影像', weight: 0.22 }] } } },
      '/api/member/radar/delivery/news': { has_more: false, topics: [], items: newsItems },
      '/api/member/radar/run-now': { id: 'scan-2', status: 'queued', phases: { papers: { status: 'queued' }, news: { status: 'skipped' } } },
    }
    await route.fulfill({ contentType: 'application/json', body: JSON.stringify(url.pathname in data ? data[url.pathname] : {}) })
  })
}

async function shot(page: Page, name: string) {
  if (process.env.FEED_LAYOUT_SHOTS) await page.screenshot({ path: `${process.env.FEED_LAYOUT_SHOTS}/${name}.png` })
}

test('clarity layout reads one paper at a time and keeps actions on the keyboard', async ({ page, isMobile }) => {
  await setup(page, 'clarity')
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/')
  const list = page.getByRole('listbox', { name: '推荐论文' })
  await expect(list.getByRole('option')).toHaveCount(3)
  const reader = page.getByRole('article', { name: '论文详情' })
  await expect(reader.getByRole('heading', { name: 'Attention Is All You Need' })).toBeVisible()
  await expect(reader.getByText('27.3', { exact: true })).toBeVisible()
  await expect(reader.getByText('原文核验通过')).toBeVisible()
  await shot(page, isMobile ? 'clarity-mobile' : 'clarity')

  await list.getByRole('option', { name: /LoRA/ }).click()
  await expect(reader.getByRole('heading', { name: /LoRA/ })).toBeVisible()
  await page.keyboard.press('k')
  await expect(reader.getByRole('heading', { name: 'Attention Is All You Need' })).toBeVisible()

  const liked = page.waitForRequest(request => request.url().endsWith('/api/member/feedback') && request.method() === 'POST')
  await page.keyboard.press('l')
  expect((await liked).postDataJSON()).toEqual({ paper_id: 1, action: 'interested' })

  await page.keyboard.press('Control+k')
  const palette = page.getByRole('dialog')
  await palette.getByRole('textbox', { name: '本次研究目标或检索词' }).fill('事件相机光流')
  const scanned = page.waitForRequest(request => request.url().endsWith('/api/member/radar/run-now'))
  await page.keyboard.press('Enter')
  expect((await scanned).postData()).toContain('事件相机光流')
  await expect(palette).toBeHidden()
})

test('clarity keeps the reader on a neighbour, leaves arrows to scrolling and clears the window drag strip', async ({ page }) => {
  await setup(page, 'clarity')
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/')
  const list = page.getByRole('listbox', { name: '推荐论文' })
  const reader = page.getByRole('article', { name: '论文详情' })
  await list.getByRole('option', { name: /LoRA/ }).click()
  await page.locator('body').click({ position: { x: 900, y: 500 } })
  await page.keyboard.press('ArrowDown')
  await expect(reader.getByRole('heading', { name: /LoRA/ })).toBeVisible()

  const tool = page.getByRole('button', { name: '双语摘要' })
  const box = (await tool.boundingBox())!
  const hit = await page.evaluate(({ x, y }) => document.elementFromPoint(x, y)?.closest('button')?.textContent, { x: box.x + box.width / 2, y: box.y + box.height / 2 })
  expect(hit).toContain('双语摘要')

  await page.getByRole('button', { name: '未读', exact: true }).click()
  await expect(reader.getByRole('heading', { name: /LoRA/ })).toBeVisible()
  await page.getByRole('button', { name: '标为已读', exact: true }).click()
  await expect(list.getByRole('option')).toHaveCount(2)
  await expect(reader.getByRole('heading', { name: 'Event-based Vision: A Survey' })).toBeVisible()
})

test('clarity reads news in the same panes and scopes the history list', async ({ page }) => {
  await setup(page, 'clarity')
  await page.setViewportSize({ width: 1440, height: 900 })
  const history = page.waitForRequest(request => request.url().includes('/api/member/recommendations?') && request.url().includes('exclude_recent_days=7'))
  await page.goto('/?tab=history')
  await history
  await expect(page.getByRole('heading', { name: '推送历史' })).toBeVisible()

  await page.getByRole('link', { name: /研究资讯/ }).click()
  await expect(page.getByRole('listbox', { name: '资讯' }).getByRole('option')).toHaveCount(2)
  const reader = page.getByRole('article', { name: '资讯详情' })
  await expect(reader.getByRole('heading', { name: '开源社区发布新一批端侧多模态评测集' })).toBeVisible()
  const feedback = page.waitForRequest(request => request.method() === 'PUT' && request.url().endsWith('/news/1/reading')
    && request.postData()?.includes('interested') === true)
  await page.keyboard.press('l')
  await feedback
  await page.keyboard.press('j')
  await expect(reader.getByRole('heading', { name: '事件相机数据集新增夜间驾驶子集' })).toBeVisible()
})

test('compact feeds survive real-world edge cases: empty window, date filters, inbox links', async ({ page }) => {
  await setup(page, 'clarity')
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.route('**/api/member/recommendations?*', route => {
    const url = new URL(route.request().url())
    const empty = url.searchParams.has('recent_days')
    return route.fulfill({ json: { total: empty ? 0 : items.length, page: 1, page_size: 20, items: empty ? [] : items,
      facets: { all: empty ? 0 : 3, must_read: 0, visual: 0, downgraded: 0 } } })
  })
  const reads: string[] = []
  page.on('request', request => { if (request.method() === 'PUT' && request.url().includes('/news/')) reads.push(request.url()) })
  await page.goto('/')
  await expect(page.getByText('近 7 天没有新推荐，显示最近的推送。')).toBeVisible()
  await expect(page.getByRole('listbox', { name: '推荐论文' }).getByRole('option')).toHaveCount(3)

  await page.goto('/?tab=history')
  await page.getByRole('button', { name: /筛选/ }).click()
  const dated = page.waitForRequest(request => request.url().includes('date_from=') && request.url().includes('date_to='))
  const range = page.locator('.fc-more-filters .ant-picker')
  await range.locator('input').first().fill('2026-12-01')
  await range.locator('input').first().press('Enter')
  await range.locator('input').last().fill('2026-12-09')
  await range.locator('input').last().press('Enter')
  await dated
  await expect(page.getByRole('heading', { name: '推送历史' })).toBeVisible()

  await page.goto('/?tab=news&news=2')
  const reader = page.getByRole('article', { name: '资讯详情' })
  await expect(reader.getByRole('heading', { name: '事件相机数据集新增夜间驾驶子集' })).toBeVisible()
  await page.waitForTimeout(800)
  expect(reads).toEqual([])
  await page.getByRole('listbox', { name: '资讯' }).getByRole('option').first().click()
  await expect(reader.getByRole('heading', { name: '开源社区发布新一批端侧多模态评测集' })).toBeVisible()
  await expect(page).not.toHaveURL(/news=2/)
  await expect.poll(() => reads.length).toBe(1)
})

test('edition layout promotes a paper to the front page and sets the next goal', async ({ page, isMobile }) => {
  await setup(page, 'edition')
  await page.setViewportSize({ width: 1280, height: 900 })
  await page.goto('/')
  await expect(page.getByRole('heading', { name: '研究晨报' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Attention Is All You Need' })).toBeVisible()
  await expect(page.getByText('与摘要一致')).toBeVisible()
  await shot(page, isMobile ? 'edition-mobile' : 'edition')

  await page.getByRole('region', { name: '本期其余' }).getByRole('button', { name: /LoRA/ }).click()
  await expect(page.getByRole('heading', { name: /LoRA/ })).toBeVisible()

  await page.getByLabel('下一期，请替我留意').fill('临床 PET')
  const scanned = page.waitForRequest(request => request.url().endsWith('/api/member/radar/run-now'))
  await page.getByRole('button', { name: '立即扫描' }).click()
  expect((await scanned).postData()).toContain('临床 PET')
})

test('clarity is the default layout and the sidebar links its tabs', async ({ page }) => {
  await setup(page, '')
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/')
  await expect(page.getByRole('listbox', { name: '推荐论文' })).toBeVisible()
  const dock = page.getByRole('button', { name: /存入 Zotero/ })
  await expect(dock).toBeInViewport()
  expect(await page.evaluate(() => document.documentElement.scrollHeight - innerHeight)).toBeLessThanOrEqual(1)
  await page.getByRole('link', { name: '研究资讯' }).click()
  await expect(page).toHaveURL(/tab=news/)
  await expect(page.getByRole('heading', { name: '研究资讯' })).toBeVisible()
  await expect(page.getByRole('link', { name: /研究资讯/ })).toHaveAttribute('aria-current', 'page')
  // A narrower window folds the rail to icons; the links keep their names and the reader keeps its dock.
  await page.setViewportSize({ width: 1100, height: 700 })
  await page.getByRole('link', { name: /今日推送/ }).click()
  await expect(page.getByRole('button', { name: /存入 Zotero/ })).toBeInViewport()
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(1)
})

test('the paper feed layout is chosen in appearance settings', async ({ page }) => {
  await setup(page, 'classic')
  await page.goto('/settings?tab=appearance')
  const options = page.getByRole('group', { name: '论文推送布局' })
  await expect(options.getByRole('button', { name: /经典卡片/ })).toHaveAttribute('aria-pressed', 'true')
  await options.getByRole('button', { name: /研究晨报/ }).click()
  await expect(options.getByRole('button', { name: /研究晨报/ })).toHaveAttribute('aria-pressed', 'true')
  expect(await page.evaluate(() => localStorage.getItem('radar.feedLayout'))).toBe('edition')
  await page.getByRole('link', { name: '今日推送' }).click()
  await expect(page.getByRole('heading', { name: '研究晨报' })).toBeVisible()
})
