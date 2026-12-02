import { describe, expect, it } from 'vitest'
import type { PaperDecisionSnapshot } from '../types'
import { buildRunScanInit, decisionTierMeta, formatDecisionModels, formatEvidenceLocator } from './paperDecisionDisplay'

describe('buildRunScanInit', () => {
  it.each(['', '  \n\t'])('omits the request body for an empty goal (%j)', goal => {
    expect(buildRunScanInit(goal)).toStrictEqual({ method: 'POST' })
  })

  it('sends the trimmed goal', () => {
    expect(buildRunScanInit('  图表识别  ')).toStrictEqual({
      method: 'POST', body: JSON.stringify({ goal: '图表识别' }),
    })
  })
})

it('labels must-read and digest decisions and omits the discard tag', () => {
  expect(decisionTierMeta('must_read')).toEqual({ label: '值得精读', color: 'volcano' })
  expect(decisionTierMeta('daily_digest')).toEqual({ label: '每日速览', color: 'geekblue' })
  expect(decisionTierMeta('discard')).toBeNull()
})

it('formats PDF and abstract evidence locations', () => {
  expect(formatEvidenceLocator({ source_id: 'pdf', page: 7, locator: '表 2', observed: '结果' }))
    .toBe('pdf · 第 7 页 · 表 2')
  expect(formatEvidenceLocator({ source_id: 'abstract', page: null, locator: '摘要', observed: '方法' }))
    .toBe('abstract · 摘要')
})

it('lists the text model and each available review model', () => {
  const snapshot: PaperDecisionSnapshot = {
    schema_version: 1, policy_version: 'v1', input_version: 'v1', text_model: 'text-v1',
    vision_model: null, critic_model: null, proposed_tier: null, downgrade_reason: null,
    deliverable: true, gate_reasons: [],
    decision: {
      schema_version: 1, tier: 'daily_digest', raw_relevance: 70, summary_zh: '摘要',
      core_method: '', key_results: [], must_read_reason: '', topic_fit: [], evidence: [],
      critic_passed: false, critic_reason: '',
    },
  }
  expect(formatDecisionModels(snapshot)).toEqual(['文本 text-v1'])
  expect(formatDecisionModels({ ...snapshot, vision_model: 'vision-v2', critic_model: 'critic-v3' }))
    .toEqual(['文本 text-v1', '视觉 vision-v2', '质检 critic-v3'])
})
