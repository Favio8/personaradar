import { describe, expect, it } from 'vitest'
import type { PaperDecisionSnapshot } from '../types'
import {
  buildDecisionTrail,
  buildRunScanInit,
  decisionTierMeta,
  evidenceImageUrl,
  formatDecisionModels,
  formatEvidenceLocator,
  parseEvidenceReading,
  primaryVisualEvidence,
  readableMethod,
} from './paperDecisionDisplay'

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

it('parses corroborated table readings and builds visual evidence URLs', () => {
  expect(parseEvidenceReading('Transformer (base model) · BLEU / EN-DE = 27.3')).toEqual({
    row: 'Transformer (base model)',
    metric: 'BLEU / EN-DE',
    value: '27.3',
  })
  expect(parseEvidenceReading('摘要陈述了方法改进')).toBeNull()
  expect(evidenceImageUrl(42, { source_id: 'document-1', page: 8, locator: 'Table 2', observed: 'x' }, 'crop'))
    .toBe('/api/member/radar/readings/42/evidence-image?page=8&view=crop&locator=Table+2')
  expect(evidenceImageUrl(42, { source_id: 'abstract', page: null, locator: '摘要', observed: 'x' }))
    .toBeNull()
})

it('builds an auditable decision trail and selects primary table evidence', () => {
  const snapshot: PaperDecisionSnapshot = {
    document_id: '10',
    schema_version: 1, policy_version: 'minicpm-decision-v5', input_version: 'v1',
    text_model: 'openbmb/minicpm-v4.7:1b', vision_model: 'openbmb/minicpm-v4.7:1b',
    critic_model: 'openbmb/minicpm-v4.7:1b', proposed_tier: 'must_read', downgrade_reason: null,
    deliverable: true, gate_reasons: [],
    visual_review: [
      { stage: 'overview', pages: [1, 8], action: 'inspect_page', target_page: 8, reason: '第 8 页含 Table 2' },
      { stage: 'followup', pages: [8], outcome: 'confirmed', reason: '已核对表格行、列与数值' },
    ],
    decision: {
      schema_version: 1, tier: 'must_read', raw_relevance: 92, summary_zh: '摘要',
      core_method: '自注意力', key_results: ['27.3 BLEU'], must_read_reason: '核心基线',
      topic_fit: ['机器翻译'],
      evidence: [
        { source_id: 'abstract', page: null, locator: '摘要', observed: '提出 Transformer' },
        { source_id: 'document-1', page: 8, locator: 'Table 2', observed: 'Transformer (base model) · BLEU / EN-DE = 27.3' },
      ],
      critic_passed: true, critic_reason: '图表读数与正文一致',
    },
  }
  expect(primaryVisualEvidence(snapshot)?.locator).toBe('Table 2')
  const trail = buildDecisionTrail(snapshot)
  expect(trail.map(s => s.shortLabel)).toEqual([
    '初判 92 分', '选页 P.8', '核验 P.8', '质检通过 · 精读',
  ])
})

describe('readableMethod', () => {
  it.each(['direct', 'semantic_match', 'direct_match', ' direct ', '', null, undefined])('hides match labels and empty values (%j)', value => {
    expect(readableMethod(value)).toBe('')
  })

  it.each(['LoRA', 'BERT', 'RAG 检索增强', 'Hierarchical memory with decay'])('keeps method descriptions (%j)', value => {
    expect(readableMethod(value)).toBe(value)
  })
})
