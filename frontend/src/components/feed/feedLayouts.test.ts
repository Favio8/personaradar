import { describe, expect, it } from 'vitest'
import type { PortalRecommendation, ZoteroExportReceipt } from '../../types'
import { collectionOptions, dayLabel, formatIsoDayLabel, mastheadDate, tierOptions, zoteroActionText } from './feedModel'
import { dedupeNewsItems, NEWS_VIEWS } from './useNewsFeed'
import { evidenceOf, patchFeedbackActions, receiptView, tierLabel, type RecommendationFeed } from './useRecommendationFeed'

const receipt = (patch: Partial<ZoteroExportReceipt>): ZoteroExportReceipt => ({
  export_id: 'e1', paper_id: 1, status: 'succeeded', mode: 'local', library_id: 'lib', collection_key: 'C1',
  collection_path: '论文 / 序列建模', trigger: 'manual', item_key: 'I1', note_key: 'N1', retryable: false,
  error_code: null, error_message: null, created_at: '2026-12-07T00:00:00Z', finished_at: null, ...patch,
})

const recommendation = (decision: PortalRecommendation['decision']): PortalRecommendation => ({
  id: 7, chat_id: 'c', chat_name: null, channel: 'digest', status: 'pushed', score: 94, reason: '命中画像', rank: 1,
  recommended_at: '2026-12-06T09:05:00Z', pushed_at: null, feedback_actions: [], comment_count: 0, decision,
  paper: { id: 1, source: 'arxiv', title: 'Attention Is All You Need', abstract: 'abstract', summary_zh: null, authors: [],
    url: 'https://arxiv.org/abs/1706.03762', pdf_url: null, categories: ['cs.CL'], published_at: '2017-06-12', venue: '' },
})

const snapshot = (patch: Partial<NonNullable<PortalRecommendation['decision']>> = {}): NonNullable<PortalRecommendation['decision']> => ({
  document_id: 'doc', schema_version: 1, policy_version: 'p1', input_version: 'i1', text_model: 'minicpm5', vision_model: 'minicpm-v',
  critic_model: null, proposed_tier: 'must_read', downgrade_reason: null, deliverable: true, gate_reasons: [],
  decision: { schema_version: 1, tier: 'must_read', raw_relevance: 94, summary_zh: '中文摘要', core_method: '', key_results: [],
    must_read_reason: '', topic_fit: [], critic_passed: true, critic_reason: '',
    evidence: [{ source_id: 'pdf', page: 8, locator: 'Table 2', observed: 'Transformer (base model) · BLEU / EN-DE = 27.3' }] },
  ...patch,
})

describe('receiptView', () => {
  it('reports a complete export as saved', () => {
    expect(receiptView(receipt({}))).toMatchObject({ tone: 'ok', savedNotes: 1, busy: false, actionLabel: '存入 Zotero' })
  })
  it('offers a resumable retry for a partial export and a PDF upload for a missing attachment', () => {
    expect(receiptView(receipt({ status: 'partial', retryable: true }))?.actionLabel).toBe('重试续补')
    expect(receiptView(receipt({ pdf_status: 'unavailable' }))?.actionLabel).toBe('补传 PDF')
  })
  it('blocks a second export while notes are still being written', () => {
    const now = Date.parse('2026-12-07T00:05:00Z')
    expect(receiptView(receipt({ status: 'running' }), now)).toMatchObject({ tone: 'writing', busy: true })
  })
  it('flags a succeeded export without its note as incomplete', () => {
    expect(receiptView(receipt({ note_key: null }))).toMatchObject({ label: '回执不完整', tone: 'partial' })
  })
  it('surfaces retry and missing-PDF labels ahead of saved status in both layouts', () => {
    expect(zoteroActionText(null, 'clarity')).toBe('存入 Zotero')
    expect(zoteroActionText(null, 'edition')).toBe('归入 Zotero →')
    expect(zoteroActionText(receiptView(receipt({})), 'clarity')).toBe('已存入 · 再存一份')
    expect(zoteroActionText(receiptView(receipt({})), 'edition')).toBe('已归入 Zotero · 再存一份')
    expect(zoteroActionText(receiptView(receipt({ pdf_status: 'unavailable' })), 'clarity')).toBe('补传 PDF')
    expect(zoteroActionText(receiptView(receipt({ pdf_status: 'unavailable' })), 'edition')).toBe('补传 PDF →')
    expect(zoteroActionText(receiptView(receipt({ status: 'partial', retryable: true })), 'clarity')).toBe('重试续补')
    expect(zoteroActionText(receiptView(receipt({ status: 'partial', retryable: true })), 'edition')).toBe('重试续补 →')
  })
})

describe('evidenceOf', () => {
  it('uses the visual reading and its local PDF crop', () => {
    const evidence = evidenceOf(recommendation(snapshot()))
    expect(evidence.visual?.page).toBe(8)
    expect(evidence.corroborated).toBe(true)
    expect(evidence.reading).toEqual({ row: 'Transformer (base model)', metric: 'BLEU / EN-DE', value: '27.3' })
    expect(evidence.cropUrl).toContain('/api/member/radar/readings/7/evidence-image?page=8')
    expect(tierLabel(recommendation(snapshot()))).toBe('精读')
  })
  it('never calls a downgraded reading corroborated', () => {
    const item = recommendation(snapshot({ downgrade_reason: '读数不一致' }))
    expect(evidenceOf(item).corroborated).toBe(false)
    expect(tierLabel(item)).toBe('降级速览')
  })
  it('has no crop without an archived PDF', () => {
    expect(evidenceOf(recommendation(snapshot({ document_id: null }))).cropUrl).toBeNull()
    expect(evidenceOf(recommendation(null)).trail).toEqual([])
  })
})

describe('collectionOptions', () => {
  it('always keeps All / Interested / Archived visible even when counts are zero', () => {
    const empty = collectionOptions({ focused: false, collectionFacets: { all: 0, interested: 0, archived: 0 } })
    expect(empty.map(o => [o.value, o.label, o.count])).toEqual([
      ['all', '全部', 0],
      ['interested', '感兴趣', 0],
      ['archived', '已归档', 0],
    ])
    const loading = collectionOptions({ focused: false, collectionFacets: undefined })
    expect(loading.map(o => o.value)).toEqual(['all', 'interested', 'archived'])
    expect(collectionOptions({ focused: true, collectionFacets: { all: 5, interested: 2, archived: 1 } })).toEqual([])
  })
})

describe('tierOptions', () => {
  const feed = (tier: RecommendationFeed['tier'], facets: RecommendationFeed['facets']) =>
    ({ tier, facets, focused: false }) as RecommendationFeed
  it('always offers all and must-read, and hides empty verification tiers', () => {
    expect(tierOptions(feed('all', { all: 3, must_read: 0, visual: 0, downgraded: 0 })).map(option => [option.label, option.count]))
      .toEqual([['全部', 3], ['精读', 0]])
  })
  it('keeps an active empty filter visible so it can be cleared', () => {
    expect(tierOptions(feed('downgraded', { all: 3, must_read: 1, visual: 0, downgraded: 0 })).map(option => option.value))
      .toEqual(['all', 'must_read', 'downgraded'])
  })
})

describe('dates', () => {
  it('labels delivery days relative to today', () => {
    expect(dayLabel(new Date().toISOString())).toBe('今天')
    expect(dayLabel(new Date(Date.now() - 86_400_000).toISOString())).toBe('昨天')
    expect(dayLabel(null)).toBe('')
  })
  it('groups delivery days according to the configured timezone', () => {
    const now = new Date('2026-12-09T17:30:00Z') // 2026-12-10 01:30 in Asia/Shanghai, 2026-12-09 in UTC
    expect(dayLabel('2026-12-09T16:30:00Z', 'Asia/Shanghai', now)).toBe('今天')
    expect(dayLabel('2026-12-09T15:30:00Z', 'Asia/Shanghai', now)).toBe('昨天')
    expect(dayLabel('2026-12-09T15:30:00Z', 'UTC', now)).toBe('今天')
  })
  it('writes the masthead date in Chinese numerals', () => {
    expect(mastheadDate(new Date(2026, 11, 9))).toBe('二〇二六年十二月九日 · 星期三')
    expect(mastheadDate(new Date(2026, 0, 23))).toBe('二〇二六年一月二十三日 · 星期五')
  })
  it('formats ISO calendar dates for fallback banners', () => {
    expect(formatIsoDayLabel('2026-12-09')).toContain('12月9日')
    expect(formatIsoDayLabel(null)).toBe('')
  })
})

describe('NEWS_VIEWS', () => {
  it('exposes archive directly in the primary view switcher instead of a nested drawer', () => {
    expect(NEWS_VIEWS.map(v => v.value)).toEqual(['latest', 'unread', 'interested', 'archive'])
  })
})

describe('dedupeNewsItems', () => {
  it('removes offset-pagination duplicate IDs while preserving first-occurrence order', () => {
    const page1 = [{ id: 10, title: 'A' }, { id: 9, title: 'B' }, { id: 8, title: 'C' }]
    const page2 = [{ id: 9, title: 'B-dup' }, { id: 8, title: 'C-dup' }, { id: 7, title: 'D' }]
    expect(dedupeNewsItems([...page1, ...page2])).toEqual([
      { id: 10, title: 'A' },
      { id: 9, title: 'B' },
      { id: 8, title: 'C' },
      { id: 7, title: 'D' },
    ])
  })
})

describe('patchFeedbackActions', () => {
  it('replaces mutually exclusive interest actions while preserving bookmarks and deep-dive flags', () => {
    expect(patchFeedbackActions(['not_relevant', 'read_later'], 'interested')).toEqual(['interested', 'read_later'])
    expect(patchFeedbackActions(['interested', 'deep_dive'], 'not_relevant')).toEqual(['not_relevant', 'deep_dive'])
    expect(patchFeedbackActions([], 'interested')).toEqual(['interested'])
  })
})