import { expect, test, type Page } from '@playwright/test'

// Local, synthetic responses keep these checks independent of anyone's research library.
async function setup(page: Page, legacy = '', responses: Record<string, unknown> = {}) {
  await page.addInitScript(() => {
    window.__TAURI_INTERNALS__ = { invoke: async <T,>(cmd: string) =>
      (cmd === 'desktop_runtime' ? { phase: 'ready', base: location.origin } : false) as T }
  })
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
        decision: { decision: {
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
  const receipt = {
    export_id: 'saved', status: 'succeeded', collection_key: 'NESTED',
    collection_path: '研究 / 记忆系统', paper_id: 7, item_key: 'ITEM', note_key: 'NOTE',
    created_at: '2026-12-02T09:00:00Z',
  }
  await page.route('**/api/member/papers/7/zotero', async route => {
    target = route.request().postDataJSON().collection_key
    await route.fulfill({ json: receipt })
  })
  await page.route('**/api/member/zotero/exports', route => route.fulfill({ json: { items: target ? [receipt] : [] } }))
  await page.goto('/')
  const card = page.locator('.ink-paper')
  await expect(card.getByRole('button', { name: '存入 Zotero' })).toBeVisible()
  await expect(card.getByText(reason)).toHaveCount(0)
  await card.getByText('展开详情').click()
  await expect(card.getByText(reason, { exact: false })).toHaveCount(1)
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
  expect(target).toBe('NESTED')
})

test('tray exposes the main actions and checks without starting a download', async ({ page }) => {
  await page.addInitScript(() => {
    window.__TAURI_INTERNALS__ = { invoke: async <T,>(command: string) => {
      if (command === 'desktop_open_update') throw new Error('Unexpected download')
      return (command === 'desktop_check_update'
        ? { status: 'available', current_version: '0.2.4', latest_version: '0.2.5', tag: 'v0.2.5', notes: '改进分类保存' }
        : { phase: 'starting' }) as T
    } }
  })
  await page.goto('/?surface=tray')
  await expect(page.getByText('科研模型')).toBeVisible()
  await expect(page.getByRole('button', { name: '打开主窗口' })).toBeEnabled()
  await expect(page.getByRole('button', { name: '退出', exact: true })).toBeEnabled()
  await page.getByRole('button', { name: '检查更新' }).click()
  await expect(page.getByText('新版本 0.2.5')).toBeVisible()
  await expect(page.getByText('改进分类保存')).toBeVisible()
  await expect(page.getByRole('button', { name: '下载 Windows 安装包' })).toBeVisible()
})
