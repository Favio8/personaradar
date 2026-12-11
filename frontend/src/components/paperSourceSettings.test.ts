import { describe, expect, it } from 'vitest'
import {
  buildPaperSourcesPayload,
  emptyPaperSourceClears,
  emptyPaperSourceDraft,
  hasPaperSourceChanges,
  shouldSuggestSourceKey,
} from './paperSourceSettings'

describe('paperSourceSettings helpers', () => {
  it('ignores whitespace-only key inputs and detects mailto edits', () => {
    const status = {
      semantic_scholar_key_set: true,
      openalex_key_set: false,
      pubmed_key_set: false,
      crossref_mailto: 'old@example.edu',
    }
    const draft = { ...emptyPaperSourceDraft(status), semantic_scholar_api_key: '   ' }
    const clears = emptyPaperSourceClears()
    expect(hasPaperSourceChanges(status, draft, clears)).toBe(false)

    const updated = { ...draft, crossref_mailto: 'new@university.edu' }
    expect(hasPaperSourceChanges(status, updated, clears)).toBe(true)
    expect(buildPaperSourcesPayload(updated, clears)).toEqual({
      clear_semantic_scholar_api_key: false,
      clear_openalex_api_key: false,
      clear_pubmed_api_key: false,
      crossref_mailto: 'new@university.edu',
    })
  })

  it('never sends both a new key and clear flag for the same source', () => {
    const payload = buildPaperSourcesPayload(
      {
        semantic_scholar_api_key: '  s2-new-key  ',
        openalex_api_key: '',
        pubmed_api_key: '  ncbi-key  ',
        crossref_mailto: '  me@lab.edu  ',
      },
      { semantic_scholar: true, openalex: true, pubmed: false },
    )
    expect(payload).toEqual({
      semantic_scholar_api_key: 's2-new-key',
      clear_semantic_scholar_api_key: false,
      clear_openalex_api_key: true,
      pubmed_api_key: 'ncbi-key',
      clear_pubmed_api_key: false,
      crossref_mailto: 'me@lab.edu',
    })
  })

  it('tracks clear flags as changes only when a key is currently configured', () => {
    const status = { semantic_scholar_key_set: true, openalex_key_set: false, pubmed_key_set: false, crossref_mailto: '' }
    const draft = emptyPaperSourceDraft(status)
    expect(hasPaperSourceChanges(status, draft, { ...emptyPaperSourceClears(), openalex: true })).toBe(false)
    expect(hasPaperSourceChanges(status, draft, { ...emptyPaperSourceClears(), semantic_scholar: true })).toBe(true)
  })

  it('suggests configuring source keys on rate_limited or auth_required failures', () => {
    expect(shouldSuggestSourceKey(['arxiv'], { arxiv: { code: 'timeout', message: '请求超时' } })).toBe(false)
    expect(
      shouldSuggestSourceKey(['semantic_scholar'], {
        semantic_scholar: { code: 'rate_limited', message: '公共限流（HTTP 429）' },
      }),
    ).toBe(true)
    expect(
      shouldSuggestSourceKey(['pubmed'], {
        pubmed: { code: 'auth_required', message: '已配置的 PubMed API Key 无效' },
      }),
    ).toBe(true)
  })
})
