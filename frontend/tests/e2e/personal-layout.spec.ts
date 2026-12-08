import { expect, test, type Page } from '@playwright/test'

// Local, synthetic responses keep these checks independent of anyone's research library.
async function setup(page: Page, legacy = '', responses: Record<string, unknown> = {}, runtime = {}, preview?: object) {
  await page.addInitScript(({ runtime, preview }) => {
    // These checks cover the classic paper cards; the compact layouts have their own spec.
    if (!localStorage.getItem('radar.feedLayout')) localStorage.setItem('radar.feedLayout', 'classic')
    window.__TAURI_INTERNALS__ = { invoke: async <T,>(cmd: string) => {
      if (cmd === 'desktop_startup_preview') return (preview ?? null) as T
      if (cmd !== 'desktop_runtime') return false as T
      const phase = preview && !document.documentElement.dataset.live ? 'starting' : 'ready'
      return { phase, base: location.origin, ...runtime } as T
    } }
  }, { runtime, preview })
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname
    const data: Record<string, unknown> = {
      '/api/workspace': { single_user_mode: true },
      '/api/member/profile': { profile: { member_profile_id: 1, display_name: '本地学者', research_direction: legacy,
        keywords: [], negative_keywords: [], has_confirmed_directions: false } },
      '/api/member/research-directions': { enabled: true, limits: { max_directions: 10 }, items: [] },
      '/api/member/radar/profile-events': { layers: {}, events: [] },
      '/api/member/workspace-settings': { llm_provider: 'ollama', ollama_base_url: 'http://127.0.0.1:11434', zotero_mode: 'disabled' },
      '/api/member/workspace-settings/local-models': { available: true, engine: 'bundled', phase: 'failed', error_code: 'disk',
        configured_text_ready: false, configured_vision_ready: false, models: [] },
      '/api/member/radar/scans/latest': null,
      '/api/member/recommendations': { total: 0, items: [] },
      '/api/member/zotero/collections': { mode: 'disabled', items: [], total: 0, page_size: 100 },
      '/api/member/zotero/exports': { items: [] },
      ...responses,
    }
    await route.fulfill({ contentType: 'application/json', body: JSON.stringify(path in data ? data[path] : {}) })
  })
}

test('cached titles are plain text and stay visible until the live feed responds', async ({ page }) => {
  await setup(page, '', {}, {}, {
    saved_at: new Date().toISOString(),
    papers: [{ title: '<b>缓存论文</b>', source: 'arXiv', date: null, excerpt: '已保存的摘要片段' }],
    news: [{ title: '缓存资讯', source: '订阅源', date: null, excerpt: '' }],
  })
  let deliverLive!: () => void
  const responseAllowed = new Promise<void>(resolve => { deliverLive = resolve })
  const liveRequested = page.waitForRequest('**/api/member/recommendations?*')
  await page.route('**/api/member/recommendations?*', async route => {
    await responseAllowed
    await route.fulfill({ json: { total: 0, page: 1, page_size: 20, items: [] } })
  })
  await page.goto('/')
  const preview = page.getByRole('main', { name: '本地资料预览' })
  await expect(preview.getByRole('heading', { name: '<b>缓存论文</b>' })).toBeVisible()
  await expect(preview.getByText('已保存的摘要片段')).toBeVisible()
  await expect(preview.getByText('缓存资讯')).toBeVisible()
  await page.evaluate(() => { document.documentElement.dataset.live = '1' })

  await liveRequested
  await expect(preview).toBeVisible()
  deliverLive()
  await expect(preview).toHaveCount(0)
  await expect(page.getByRole('heading', { name: '论文推送' })).toBeVisible()
})

test('scan history can send a source-only retry from an older scan', async ({ page }) => {
  const failed = {
    id: 'old-scan', status: 'partial', goal: '复查论文来源', retryable: true,
    plan: {
      sources: ['crossref'], model: 'test-model', lookback_days: 30, queries: ['evaluation'],
      search_steps: [
        { stage: 'initial', action: 'search', source: 'crossref', query: 'evaluation', admitted: 0 },
        { stage: 'followup', action: 'lookup_reference', source: 'arxiv', query: '1706.03762',
          admitted: 1, reason: '首轮未找到指定论文' },
      ],
    },
    phases: { papers: { status: 'partial', failed_sources: ['crossref'] }, news: { status: 'skipped' } },
  }
  let latest = failed
  await setup(page, '', { '/api/member/radar/scans': { items: [failed], has_more: false } })
  await page.route('**/api/member/radar/scans/latest', route => route.fulfill({ json: latest }))
  const retried = page.waitForRequest(request => request.method() === 'POST'
    && request.url().endsWith('/api/member/radar/scans/old-scan/retry'))
  await page.route('**/api/member/radar/scans/old-scan/retry', route => {
    latest = { ...failed, id: 'retry-scan', status: 'queued', retryable: false }
    return route.fulfill({ json: latest })
  })
  await page.goto('/')
  await page.getByRole('button', { name: '扫描记录' }).click()
  const history = page.getByRole('dialog', { name: '扫描记录' })
  await history.getByRole('button', { name: '查看详情' }).click()
  await history.getByRole('button', { name: '查看过程' }).click()
  await expect(history.getByText('按编号补查', { exact: true })).toBeVisible()
  await expect(history.getByText('首轮未找到指定论文', { exact: true })).toBeVisible()
  await history.getByRole('button', { name: '重试失败来源' }).click()
  await retried
  await expect(history).toBeHidden()
  await expect(page.getByRole('status', { name: '扫描任务' }).getByText('已排队', { exact: true }).first()).toBeVisible()
})

test('empty profile fills the workspace, with one direction entry and a single scroller', async ({ page }) => {
  await setup(page)
  await page.goto('/profile')
  await expect(page.getByRole('button', { name: '创建第一个方向' })).toBeVisible()
  await expect(page.getByRole('button', { name: '新增方向' })).toHaveCount(0)
  for (const width of [390, 1024, 1440]) {
    await page.setViewportSize({ width, height: 760 })
    const measurement = await page.evaluate(() => {
      const start = document.querySelector('.rd-empty')!.getBoundingClientRect()
      const prefs = document.querySelector('.radar-profile > .ant-card')!.getBoundingClientRect()
      const body = document.querySelector('.radar-body')!
      return {
        difference: Math.max(Math.abs(start.left - prefs.left), Math.abs(start.right - prefs.right)),
        overflow: document.documentElement.scrollWidth - innerWidth,
        outerScroll: document.scrollingElement!.scrollHeight - innerHeight,
        arrows: getComputedStyle(body, '::-webkit-scrollbar-button').display,
      }
    })
    expect(measurement.difference).toBeLessThanOrEqual(2)
    expect(measurement.overflow).toBeLessThanOrEqual(1)
    expect(measurement.outerScroll).toBeLessThanOrEqual(1)
    expect(measurement.arrows).toBe('none')
  }
})

test('workspace content fades only when it scrolls under the window edge', async ({ page }) => {
  await setup(page)
  await page.setViewportSize({ width: 1024, height: 440 })
  await page.goto('/settings')
  const body = page.locator('.radar-body')
  const fade = body.locator('.radar-top-fade')
  await expect(page.getByRole('heading', { name: '设置' })).toBeVisible()
  await expect(fade).toBeHidden()

  await body.evaluate(element => { element.scrollTop = 80 })
  await expect(fade).toBeVisible()
  await expect(fade).toHaveCSS('backdrop-filter', 'blur(10px)')
  await expect(fade).toHaveCSS('pointer-events', 'none')
  const fadeBox = await fade.boundingBox()
  expect(fadeBox?.y).toBe((await body.boundingBox())?.y)
  expect(fadeBox?.height ?? 0).toBeGreaterThanOrEqual(72)
  await expect(page.getByRole('button', { name: '关闭到托盘' })).toBeVisible()

  await body.evaluate(element => { element.scrollTop = 0 })
  await expect(fade).toBeHidden()
})

test('delivery inbox header actions stay clear of the floating desktop window controls', async ({ page }) => {
  await setup(page, '', {
    '/api/member/radar/delivery/notices': {
      unread: 1,
      items: [{
        id: 11, kind: 'news', title: '新资讯提醒', body: 'AIHOT 精选 · 订阅更新',
        items: [{ id: 101, title: '示例资讯条目', source: 'AIHOT 精选' }],
        created_at: '2026-12-06T14:33:49Z', read_at: null,
      }],
    },
  })
  await page.setViewportSize({ width: 1280, height: 800 })
  await page.goto('/')
  await page.getByRole('button', { name: '消息记录' }).click()
  const drawer = page.getByRole('dialog', { name: '消息记录' })
  const markAllRead = drawer.getByRole('button', { name: '全部已读' })
  const controls = page.getByRole('group', { name: '窗口控制' })
  await expect(markAllRead).toBeVisible()
  await expect(controls).toBeVisible()
  const buttonBox = await markAllRead.boundingBox()
  const controlsBox = await controls.boundingBox()
  expect(buttonBox).not.toBeNull()
  expect(controlsBox).not.toBeNull()
  expect(buttonBox!.y).toBeGreaterThanOrEqual(controlsBox!.y + controlsBox!.height + 8)
})

test('subscription news opens without a model and supports reading and topic feedback', async ({ page }) => {
  await setup(page)
  const base = '**/api/member/radar/delivery'
  const ending = '这是完整摘要的最后一句。'
  const item = { id: 7, title: 'Open model release', source: 'AIHOT 精选', summary: '来源提供的资讯摘要。'.repeat(60) + ending,
    url: 'https://example.org/news', published_at: '2026-12-03T02:00:00Z', read_at: null as string | null,
    feedback: null, topics: ['模型发布'], ai_summary: null, can_summarize: false }
  let blocked = false
  await page.route(base + '/news?*', async route => {
    const history = new URL(route.request().url()).searchParams.get('view') === 'history'
    await route.fulfill({ json: { items: blocked && !history ? [] : [item], has_more: false,
      topics: blocked ? [{ label: '模型发布', preference: 'blocked' }] : [] } })
  })
  await page.route(base + '/news/7/reading', async route => {
    item.read_at = route.request().postDataJSON().read ? '2026-12-03T03:00:00Z' : null
    await route.fulfill({ json: { status: 'saved' } })
  })
  await page.route(base + '/news-topics', async route => {
    blocked = route.request().postDataJSON().preference === 'blocked'
    await route.fulfill({ json: { status: 'saved' } })
  })
  await page.goto('/?tab=news')
  await page.getByRole('button', { name: '查看完整摘要' }).click()
  await expect(page.getByRole('dialog')).toContainText(ending)
  await expect(page.getByRole('button', { name: '读取原文简介', exact: true })).toHaveCount(0)
  await page.keyboard.press('Escape')
  await expect(page.getByText('已读', { exact: true })).toBeVisible()
  await expect(page.getByText('推荐理由', { exact: true })).toHaveCount(0)
  await page.getByRole('button', { name: '不感兴趣' }).click()
  await page.getByRole('menuitem', { name: '屏蔽主题 · 模型发布' }).click()
  await expect(page.getByRole('button', { name: 'Open model release' })).toHaveCount(0)
  await page.getByText('历史', { exact: true }).click()
  await expect(page.getByRole('button', { name: 'Open model release' })).toBeVisible()
})

test('news without a feed summary fetches the introduction only on request', async ({ page }) => {
  const base = '/api/member/radar/delivery/news'
  const item = { id: 8, title: 'Publisher blog', source: '博客', summary: '',
    url: 'https://example.org/post', published_at: '2026-12-03T02:00:00Z', read_at: null,
    feedback: null, topics: [], ai_summary: null, can_summarize: false }
  await setup(page, '', { [base]: { items: [item], has_more: false, topics: [] } })
  let requests = 0
  await page.route(`**${base}/8/introduction`, route => {
    requests += 1
    return requests === 1
      ? route.fulfill({ status: 502, json: { detail: '暂时无法读取原文简介，可以打开原文查看。' } })
      : route.fulfill({ json: { introduction: '这是发布方提供的原文简介。' } })
  })

  await page.goto('/?tab=news')
  await page.getByRole('button', { name: '查看详情' }).click()
  const drawer = page.getByRole('dialog')
  await expect(drawer).toContainText('订阅源未提供摘要。')
  expect(requests).toBe(0)
  await drawer.getByRole('button', { name: '读取原文简介', exact: true }).click()
  await expect(drawer.getByRole('alert')).toContainText('暂时无法读取原文简介')
  await expect(drawer.getByRole('link', { name: '打开原文' })).toHaveAttribute('href', item.url)
  await drawer.getByRole('button', { name: '重新读取原文简介' }).click()
  await expect(drawer).toContainText('这是发布方提供的原文简介。')
  await page.keyboard.press('Escape')
  await expect(page.getByRole('button', { name: '查看详情' })).toBeFocused()
  expect(requests).toBe(2)
})

test('saved news can be read while its background services are unavailable', async ({ page }) => {
  const item = { id: 7, title: '已保存资讯', source: 'AIHOT 精选', summary: '可离线读取的来源摘要。',
    url: 'https://example.org/news', published_at: '2026-12-03T02:00:00Z', read_at: null,
    feedback: null, topics: [], ai_summary: null, can_summarize: true }
  await setup(page, '', {
    '/api/member/radar/delivery/news': { items: [item], has_more: false, topics: [] },
    '/api/member/radar/delivery/news/7/summary': { status: 'idle' },
  }, { background_status: 'degraded', services: { news: 'failed', interactive: 'failed' } })
  await page.goto('/?tab=news')
  await expect(page.getByRole('button', { name: '立即检查' })).toBeDisabled()
  await page.getByRole('button', { name: '查看完整摘要' }).click()
  const detail = page.getByRole('dialog')
  await expect(detail).toContainText(item.summary)
  await expect(detail.getByRole('button', { name: '生成 AI 全文速览' })).toBeDisabled()
})

test('paper history skips the homepage cutoff', async ({ page }) => {
  await setup(page)
  const sample = page.waitForRequest(request => request.url().includes('/recommendations?') && request.url().includes('recent_days=7'))
  await page.goto('/')
  const homepage = await sample
  expect(new URL(homepage.url()).searchParams.get('status')).toBe('pushed')
  expect(new URL(homepage.url()).searchParams.get('read_state')).toBe('unread')
  const request = page.waitForRequest(request => request.url().includes('/recommendations?') && !request.url().includes('recent_days='))
  await page.getByRole('tab', { name: '推送历史' }).click()
  const historyUrl = new URL((await request).url())
  expect(historyUrl.searchParams.get('status')).toBe('pushed')
  expect(historyUrl.searchParams.get('read_state')).toBeNull()
})

test('legacy interests can be reviewed as drafts', async ({ page }) => {
  await setup(page, '事件相机，低功耗推理\n图表识别')
  await page.goto('/profile')
  await page.getByRole('button', { name: '核对并引入为草稿' }).click()
  await expect(page.getByRole('dialog')).toBeVisible()
  await expect(page.getByRole('button', { name: '创建 3 个草稿' })).toBeVisible()
})

test('download failures have recovery and open the connection settings directly', async ({ page }) => {
  await setup(page)
  await page.goto('/')
  await expect(page.getByRole('button', { name: '重试下载' })).toBeVisible()
  await expect(page.getByText(/磁盘空间不足/).first()).toBeVisible()
  await page.getByRole('link', { name: /使用其他模型/ }).click()
  await expect(page.getByRole('tab', { name: '连接' })).toHaveAttribute('aria-selected', 'true')
})

test('long paper cards stay within their pane and save into the selected subcollection', async ({ page }) => {
  const reason = '研究理由。' + 'LongUnbrokenReference'.repeat(25)
  await setup(page, '', {
    '/api/member/recommendations': {
      total: 1, page: 1, page_size: 15, items: [{
        id: 1, status: 'pushed', channel: 'digest', score: 86, reason, feedback_actions: [],
        recommended_at: '2026-12-02T09:00:00Z',
        paper: {
          id: 7, source: 'arxiv', title: 'Long title ' + 'MemoryArchitecture'.repeat(35),
          authors: ['Test Author'], categories: ['LongCategory'.repeat(20)],
          abstract: '长摘要。'.repeat(80), url: 'https://arxiv.org/abs/2601.00012',
        },
        decision: { visual_review: [
          { stage: 'overview', pages: [8], action: 'inspect_page', target_page: 8 },
          { stage: 'followup', pages: [8], outcome: 'confirmed', reason: '读数已与可见页面核对。' },
        ], decision: {
          tier: 'must_read', must_read_reason: reason, summary_zh: '长摘要。'.repeat(80),
          topic_fit: ['LargeLanguageModelMemory'.repeat(20)], key_results: [],
          evidence: [{ locator: 'LongLocator'.repeat(30), observed: '实验观察', page: null }],
        } },
      }],
    },
    '/api/member/zotero/collections': {
      mode: 'local', library_id: 'lib', can_read: true, can_write: true, authorized: true,
      items: [
        { key: 'ROOT', name: '研究', path: '研究', parent_key: null, can_write: true },
        { key: 'NESTED', name: '记忆系统', path: '研究 / 记忆系统', parent_key: 'ROOT', can_write: true },
      ], total: 2, page_size: 100,
    },
  })
  let target: string | undefined
  let recommendationId: number | undefined
  const receipt = {
    export_id: 'saved', status: 'succeeded', collection_key: 'NESTED',
    collection_path: '研究 / 记忆系统', paper_id: 7, item_key: 'ITEM', note_key: 'NOTE',
    recommendation_note_key: 'REASON', notes_expected: 2,
    pdf_status: 'saved', pdf_attachment_key: 'PDF',
    created_at: '2026-12-02T09:00:00Z',
  }
  await page.route('**/api/member/papers/7/zotero', async route => {
    target = route.request().postDataJSON().collection_key
    recommendationId = route.request().postDataJSON().recommendation_id
    await route.fulfill({ json: receipt })
  })
  await page.route('**/api/member/zotero/exports', route => route.fulfill({ json: { items: target ? [receipt] : [] } }))
  await page.goto('/')
  const card = page.locator('.ink-paper')
  await expect(card.getByRole('button', { name: '存入 Zotero' })).toBeVisible()
  await expect(card.getByText(reason)).toHaveCount(0)
  await card.getByText('展开详情').click()
  await expect(card.getByText(reason, { exact: false })).toHaveCount(1)
  await card.getByText('图表核查过程', { exact: true }).click()
  await expect(card.getByText('选中第 8 页补查', { exact: false })).toBeVisible()
  await expect(card.getByText('已核对读数', { exact: false })).toBeVisible()
  for (const width of [390, 960, 1440]) {
    await page.setViewportSize({ width, height: 800 })
    await expect.poll(() => page.locator('.radar-body').evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
  }
  await card.getByRole('button', { name: '存入 Zotero' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByRole('combobox', { name: 'Zotero 目标分类' }).fill('研究 / 记忆系统')
  await page.getByText('记忆系统', { exact: true }).click()
  await expect(dialog.getByText('研究 / 记忆系统', { exact: true })).toBeVisible()
  await dialog.getByRole('button', { name: '保存到所选分类' }).click()
  await expect(card.getByText('研究 / 记忆系统', { exact: true })).toBeVisible()
  await expect(card.getByText(/已入库.*2 份笔记/)).toBeVisible()
  await expect(card.getByText('PDF 已附入')).toBeVisible()
  expect(target).toBe('NESTED')
  expect(recommendationId).toBe(1)

  let requests = 0
  const original = [
    'We used \\textbf{E}motional memory with \\(x_1 + x_2\\).',
    'The system was tested on 32 tasks.',
    '- Accuracy\n- Latency',
    '$$' + Array.from({ length: 32 }, (_, index) => 'x_{' + index + '}').join(' + ') + '$$',
  ].join('\n\n')
  const translation = [
    '我们使用了\\textbf{外部记忆}，并计算 $x_1 + x_2$。',
    '该系统在 32 项任务上进行了测试。',
    '\\[\\frac{1}{2}\\]',
  ].join('\n\n')
  await page.route('**/api/member/radar/abstracts/1', route => {
    if (route.request().method() === 'POST') requests++
    return route.fulfill({ json: {
      original, source_hash: 'source-v1', status: requests ? 'completed' : 'not_requested',
      translation: requests ? translation : null, error: null,
    } })
  })
  await card.getByRole('button', { name: '查看中英文摘要' }).click()
  const drawer = page.getByRole('dialog', { name: '完整摘要' })
  const source = drawer.getByRole('region', { name: '摘要原文' })
  const chinese = drawer.getByRole('region', { name: '中文译文' })
  await expect(source.locator('strong')).toHaveText('E')
  await expect(source.locator('p').first()).toContainText('Emotional memory')
  await expect(source.locator('p').nth(1)).toHaveText('The system was tested on 32 tasks.')
  await expect(source.getByRole('listitem')).toHaveCount(2)
  await expect(chinese.locator('strong')).toHaveText('外部记忆')
  await expect(chinese.getByText('该系统在 32 项任务上进行了测试。')).toBeVisible()
  for (const panel of [source, chinese]) {
    await expect(panel.locator('.katex')).toHaveCount(2)
    await expect(panel.locator('.katex-display')).toHaveCount(1)
    await expect(panel.locator('.katex-error')).toHaveCount(0)
  }
  for (const width of [390, 1024]) {
    await page.setViewportSize({ width, height: 800 })
    await expect.poll(() => drawer.locator('.abstract-columns').evaluate(el => {
      const [originalPanel, translatedPanel] = el.children
      return Math.abs(originalPanel.getBoundingClientRect().top - translatedPanel.getBoundingClientRect().top) > 1
    })).toBe(width === 390)
    await expect.poll(() => drawer.locator('.ant-drawer-body').evaluate(el =>
      Math.max(el.scrollWidth - el.clientWidth, el.getBoundingClientRect().width - innerWidth),
    )).toBeLessThanOrEqual(1)
  }
  await page.keyboard.press('Escape')
  await expect(drawer).toHaveCount(0)
  await card.getByRole('button', { name: '查看中英文摘要' }).click()
  await expect(chinese.locator('strong')).toHaveText('外部记忆')
  expect(requests).toBe(1)
})

test('paper and news delivery save independent schedules', async ({ page }) => {
  await setup(page)
  let saved: unknown
  await page.route('**/api/member/radar/scan-schedule', route => {
    if (route.request().method() === 'PUT') saved = route.request().postDataJSON()
    return route.fulfill({ json: {
      enabled: Boolean(saved), time_of_day: saved ? '08:15' : '09:00', include_news: false,
      timezone: 'Asia/Shanghai', next_run_at: saved ? '2026-12-03T08:15:00+08:00' : null, due: false,
    } })
  })
  let preferences = {
    news_enabled: false, news_time: '10:00', realtime: false, audience: 'profile',
    paper_desktop: false, news_desktop: false, paper_directions: [], archive_rule: null,
  }
  await page.route('**/api/member/radar/delivery', route => {
    if (route.request().method() === 'PUT') preferences = route.request().postDataJSON()
    return route.fulfill({ json: {
      preferences, sources: [], directions: [], timezone: 'Asia/Shanghai',
      news_schedule: {
        next_run_at: preferences.news_enabled ? '2026-12-03T10:45:00+08:00' : null,
        status: preferences.news_enabled ? 'waiting' : 'disabled',
      },
    } })
  })
  await page.goto('/settings?tab=delivery')
  await page.getByRole('checkbox', { name: '每天自动扫描论文' }).check()
  await page.getByLabel('论文推送时间', { exact: true }).fill('08:15')
  await page.getByRole('button', { name: '保存定时扫描' }).click()
  await expect(page.getByText(/下次执行.*08:15/)).toBeVisible()
  expect(saved).toEqual({ enabled: true, time_of_day: '08:15', include_news: false })
  await page.getByRole('checkbox', { name: '每日定时汇总' }).check()
  await page.getByRole('checkbox', { name: '发现新资讯即提醒' }).check()
  await page.getByLabel('资讯推送时间', { exact: true }).fill('10:45')
  await page.getByRole('button', { name: '保存推送设置' }).click()
  await expect(page.getByText(/下次汇总.*10:45/)).toBeVisible()
  expect(preferences).toMatchObject({ news_enabled: true, news_time: '10:45', realtime: true })
})

test('topic search sends the chosen strategy and displays the profile match', async ({ page }) => {
  await setup(page, '', {
    '/api/member/research-updates/meta': { search_enabled: true },
    '/api/member/paper-searches/options': { keywords: [] },
    '/api/member/current-focus': { active: false, keywords: [], revision: 0 },
  })
  const strategies: string[] = []
  await page.route('**/api/member/paper-searches', async route => {
    strategies.push(route.request().postDataJSON().search_strategy)
    await route.fulfill({ json: { id: String(strategies.length) } })
  })
  await page.route('**/api/member/paper-searches/*?*', route => route.fulfill({ json: {
    id: String(strategies.length), status: 'completed', progress: 100, error: null,
    groups: [['Memory']], diagnostics: [], page: 1, page_size: 20, total: 1,
    search_strategy: strategies.at(-1),
    items: [{ id: 12, title: 'Memory in retrieval-augmented generation', url: 'https://arxiv.org/abs/2601.00012',
      year: 2026, source: 'arxiv', abstract: 'Original abstract.', profile_match_reason: '匹配「个人知识库」 · 检索增强' }],
  } }))
  await page.goto('/search')
  await expect(page.getByRole('radio', { name: '结合科研画像' })).toBeChecked()
  const keywords = page.getByRole('combobox', { name: '检索关键词' })
  await keywords.fill('Memory')
  await keywords.press('Enter')
  await page.getByRole('button', { name: '开始检索' }).click()
  await expect(page.getByText('匹配「个人知识库」 · 检索增强')).toBeVisible()
  await page.getByRole('radio', { name: '严格关键词' }).check()
  await page.getByRole('button', { name: '开始检索' }).click()
  await expect.poll(() => strategies).toEqual(['profile', 'keyword'])
  await expect(page.getByText('匹配「个人知识库」 · 检索增强')).toHaveCount(0)
})

test('tray renders markdown release notes and completes in-app update with progress bar', async ({ page }) => {
  await page.addInitScript(() => {
    let pollStep = 0
    let installCalled = false
    let releasePageCalled = false
    let progress = {
      phase: 'idle',
      tag: null as string | null,
      version: null as string | null,
      downloaded: 0,
      total: null as number | null,
      percent: null as number | null,
      speed_bps: null as number | null,
      installer_path: null as string | null,
      error: null as string | null,
    }
    ;(window as unknown as Record<string, unknown>).__UPDATE_STATE__ = () => ({ installCalled, releasePageCalled })
    window.__TAURI_INTERNALS__ = { invoke: async <T,>(command: string, args?: Record<string, unknown>) => {
      if (command === 'desktop_open_release_page') {
        releasePageCalled = true
        throw new Error('Unexpected browser navigation')
      }
      if (command === 'desktop_check_update') {
        return {
          status: 'available',
          current_version: '0.2.4',
          latest_version: '0.2.5',
          tag: 'v0.2.5',
          notes: '## 重点更新\n\n- **改进分类保存**\n- 支持 `SHA-256` 校验',
          sha256: 'a'.repeat(64),
        } as T
      }
      if (command === 'desktop_start_update') {
        pollStep = 1
        progress = {
          phase: 'downloading',
          tag: String(args?.tag ?? 'v0.2.5'),
          version: '0.2.5',
          downloaded: 64 * 1024 * 1024,
          total: 128 * 1024 * 1024,
          percent: 50,
          speed_bps: 12 * 1024 * 1024,
          installer_path: null,
          error: null,
        }
        return progress as T
      }
      if (command === 'desktop_update_status') {
        if (pollStep === 1) {
          pollStep = 2
          return progress as T
        }
        if (pollStep === 2) {
          pollStep = 3
          progress = {
            ...progress,
            phase: 'ready',
            downloaded: 128 * 1024 * 1024,
            percent: 100,
            speed_bps: null,
            installer_path: 'C:\\Users\\demo\\AppData\\Local\\PersonaRadar\\updates\\v0.2.5\\PersonaRadar-0.2.5-Windows-x64-Setup.exe',
          }
        }
        return progress as T
      }
      if (command === 'desktop_install_update') {
        installCalled = true
        progress = { ...progress, phase: 'installing' }
        return undefined as T
      }
      return { phase: 'starting' } as T
    } }
  })
  await page.goto('/?surface=tray')
  await expect(page.getByText('科研模型')).toBeVisible()
  await expect(page.getByRole('button', { name: '打开主窗口' })).toBeEnabled()
  await expect(page.getByRole('button', { name: '退出', exact: true })).toBeEnabled()
  await page.getByRole('button', { name: '检查更新' }).click()
  await expect(page.getByText('新版本 0.2.5')).toBeVisible()

  const notesRegion = page.getByRole('region', { name: '版本变更' })
  await expect(notesRegion.locator('h2')).toHaveText('重点更新')
  await expect(notesRegion.locator('strong')).toHaveText('改进分类保存')
  await expect(notesRegion.locator('code')).toHaveText('SHA-256')
  await expect(notesRegion.locator('pre')).toHaveCount(0)

  await page.getByRole('button', { name: '立即下载更新' }).click()
  await expect(page.getByText('64.0 MB / 128.0 MB · 12.0 MB/s')).toBeVisible()
  await expect(page.getByText('v0.2.5 安装包已就绪并通过 SHA-256 校验')).toBeVisible()
  await page.getByRole('button', { name: '立即重启并安装' }).click()
  await expect(page.getByText('正在退出并自动安装更新，完成后将自动重启 PersonaRadar…')).toBeVisible()
  const state = await page.evaluate(() => (window as unknown as { __UPDATE_STATE__: () => { installCalled: boolean; releasePageCalled: boolean } }).__UPDATE_STATE__())
  expect(state).toEqual({ installCalled: true, releasePageCalled: false })
})

test('the scan timeline wraps long tags within each responsive step', async ({ page }) => {
  const rationale = '这是基于科研画像整理的完整计划理由。'.repeat(22)
  await setup(page, '', {
    '/api/member/radar/scans/latest': {
      id: 'layout-scan', status: 'partial',
      plan: {
        sources: ['arxiv', 'semantic_scholar'],
        executed_sources: ['arxiv', 'arxiv_rss', 'semantic_scholar', 'crossref'],
        queries: ['LLM lightweight memory system architecture', 'UnbrokenEnglishQuery'.repeat(15)],
        rationale, model: 'provider/' + 'LongModelIdentifier'.repeat(12), lookback_days: 30,
      },
      phases: { papers: { status: 'partial', candidates: 6, published: 2,
        retrieval_note: 'arXiv 检索暂无可用结果，已查询 arXiv 公告和 Crossref。' },
      news: { status: 'skipped' } },
    },
  })
  await page.goto('/')
  await page.getByRole('button', { name: '查看过程' }).click()
  const steps = page.locator('.ink-scan-steps')
  await expect(steps.getByText(rationale)).toBeHidden()
  for (const width of [390, 960, 1120, 1440]) {
    await page.setViewportSize({ width, height: 800 })
    await expect.poll(() => steps.locator('> li').evaluateAll(items => items
      .flatMap(step => [...step.querySelectorAll('.ant-tag, .ink-model-tag, .ink-step-field')]
        .map(child => child.getBoundingClientRect().right - step.getBoundingClientRect().right))
      .every(delta => delta <= 1))).toBe(true)
  }
  await steps.getByText('计划理由', { exact: true }).click()
  await expect(steps.getByText(rationale)).toBeVisible()
})

test('multimodal evidence workbench displays visual crops, structured readings, and decision trail', async ({ page }) => {
  const png1x1 = Buffer.from(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO7Z0sQAAAAASUVORK5CYII=',
    'base64',
  )
  await setup(page, '', {
    '/api/member/recommendations': {
      total: 1, page: 1, page_size: 15, items: [{
        id: 42, status: 'pushed', channel: 'digest', score: 94, reason: '命中 Transformer 机器翻译评测方向',
        feedback_actions: [], recommended_at: '2026-12-06T09:00:00Z',
        paper: {
          id: 99, source: 'arxiv', title: 'Attention Is All You Need',
          authors: ['Ashish Vaswani', 'Noam Shazeer'], categories: ['cs.CL'],
          abstract: 'We propose a new simple network architecture, the Transformer.',
          url: 'https://arxiv.org/abs/1706.03762',
        },
        decision: {
          document_id: '10',
          schema_version: 1, policy_version: 'minicpm-decision-v5', input_version: 'v1',
          text_model: 'openbmb/minicpm-v4.7:1b', vision_model: 'openbmb/minicpm-v4.7:1b',
          critic_model: 'openbmb/minicpm-v4.7:1b', proposed_tier: 'must_read', downgrade_reason: null,
          deliverable: true, gate_reasons: [],
          visual_review: [
            { stage: 'overview', pages: [1, 8], action: 'inspect_page', target_page: 8, reason: '第 8 页包含 Table 2 实验结果表' },
            { stage: 'followup', pages: [8], outcome: 'confirmed', reason: '已核对表格行、列与数值' },
          ],
          decision: {
            tier: 'must_read', raw_relevance: 94, summary_zh: '提出完全基于注意力机制的 Transformer 架构。',
            core_method: '多头自注意力机制替代循环与卷积结构', key_results: ['WMT14 EN-DE BLEU 27.3'],
            must_read_reason: '实验对照直接支撑机器翻译评测基线', topic_fit: ['机器翻译', 'BLEU 评测'],
            evidence: [
              { source_id: 'document-1', page: 8, locator: 'Table 2', observed: 'Transformer (base model) · BLEU / EN-DE = 27.3' },
            ],
            critic_passed: true, critic_reason: '图表读数与 PDF 文字层一致',
          },
        },
      }],
    },
  })
  const imageViews: string[] = []
  await page.route('**/api/member/radar/readings/42/evidence-image*', async route => {
    imageViews.push(new URL(route.request().url()).searchParams.get('view') ?? '')
    await route.fulfill({ contentType: 'image/png', body: png1x1 })
  })
  await page.setViewportSize({ width: 1280, height: 820 })
  await page.goto('/')

  // Quick goal preset fills the input
  await page.getByRole('button', { name: '临床 PET · PubMed' }).click()
  await expect(page.getByRole('textbox', { name: '本次研究目标' })).toHaveValue('Search in PubMed for clinical PET imaging.')

  const strip = page.getByRole('region', { name: 'MiniCPM 多模态取证摘要' })
  await expect(strip).toBeVisible()
  await expect(strip.getByText('27.3', { exact: true })).toBeVisible()
  await expect(strip.getByText('选页 P.8', { exact: true })).toBeVisible()
  await strip.getByRole('button', { name: '多模态取证核验' }).click()

  const drawer = page.getByRole('dialog', { name: 'MiniCPM 多模态取证核验' })
  await expect(drawer).toBeVisible()
  await expect(drawer.getByText('Transformer (base model)')).toBeVisible()
  await expect(drawer.getByText('文字层交叉校验')).toBeVisible()
  await drawer.getByText('整页原貌', { exact: true }).click()
  await expect.poll(() => imageViews).toContain('page')

  const controls = page.getByRole('group', { name: '窗口控制' })
  const noteBtn = drawer.getByRole('button', { name: '打开阅读笔记' })
  const noteBox = await noteBtn.boundingBox()
  const controlsBox = await controls.boundingBox()
  expect(noteBox!.y).toBeGreaterThanOrEqual(controlsBox!.y + controlsBox!.height + 8)
})
