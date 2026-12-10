import { describe, expect, it } from 'vitest'
import type { PaperDecisionSnapshot } from '../types'
import {
  buildDecisionTrail,
  buildRunScanInit,
  decisionTierMeta,
  deduplicateReasonAgainstSummary,
  evidenceImageUrl,
  formatDecisionModels,
  formatEvidenceLocator,
  isSameProse,
  isTermGroundedInAbstract,
  parseEvidenceReading,
  parseRecommendationReason,
  primaryVisualEvidence,
  readableMethod,
  visualAuditEmptyReason,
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
  it.each([
    'direct', 'semantic_match', 'direct_match', ' direct ', '', null, undefined,
    '理解该方向需要用到哪些方法/工具/技术。',
  ])('hides match labels, prompt echoes and empty values (%j)', value => {
    expect(readableMethod(value)).toBe('')
  })

  it.each(['LoRA', 'BERT', 'RAG 检索增强', 'Hierarchical memory with decay'])('keeps method descriptions (%j)', value => {
    expect(readableMethod(value)).toBe(value)
  })
})

describe('parseRecommendationReason & visualAuditEmptyReason', () => {
  it('splits paper-first reasons and legacy direction-first reasons', () => {
    expect(parseRecommendationReason(
      '这篇论文提出 Context Bookmarking 实现可恢复压缩。与你的『大模型记忆系统』方向中的遗忘机制直接相关。',
    )).toEqual({
      paperPart: '这篇论文提出 Context Bookmarking 实现可恢复压缩。',
      matchPart: '与你的『大模型记忆系统』方向中的遗忘机制直接相关。',
      direction: '大模型记忆系统',
    })
    expect(parseRecommendationReason('与你的『大模型记忆系统』相关：匹配 RAG。')).toEqual({
      paperPart: '',
      matchPart: '匹配 RAG。',
      direction: '大模型记忆系统',
    })
    expect(isSameProse('提出方法 A。', '提出方法 A')).toBe(true)
  })

  it('distinguishes real visual audit states instead of claiming abstract-only', () => {
    const base: PaperDecisionSnapshot = {
      schema_version: 1, policy_version: 'minicpm-decision-v5', input_version: 'v1',
      text_model: 'openbmb/minicpm5-2b:2b', vision_model: null, critic_model: null,
      proposed_tier: 'must_read', downgrade_reason: null, deliverable: true, gate_reasons: [],
      decision: {
        schema_version: 1, tier: 'daily_digest', raw_relevance: 80, summary_zh: '摘要',
        core_method: '', key_results: [], must_read_reason: '', topic_fit: [], evidence: [],
        critic_passed: true, critic_reason: '',
      },
    }
    // Downloaded PDF + vision ran, but no corroborated table cell found (like rec 7).
    expect(visualAuditEmptyReason({
      ...base,
      document_id: '96e02901-9a8a-4d46-a73a-2c1a88a3d444',
      vision_model: 'openbmb/minicpm-v4.7:1b',
      downgrade_reason: 'PDF 图表证据不足，降级为每日速览。可见表格中缺少可确认的行、列或对应读数',
    }, true, false)).toContain('已下载本地 PDF 并执行视觉核查')

    // Vision service unavailable.
    expect(visualAuditEmptyReason({
      ...base,
      document_id: '96e02901-9a8a-4d46-a73a-2c1a88a3d444',
      vision_retryable: true,
    }, true, false)).toContain('暂不可用')

    // Public PDF could not be fetched (including closed-access / HTTP 203 challenge).
    expect(visualAuditEmptyReason({
      ...base,
      downgrade_reason: 'PDF 图表证据不足，降级为每日速览。尚未找到可读取的公开全文',
    }, true, false)).toContain('未能获取该论文的公开 PDF')
    expect(visualAuditEmptyReason({
      ...base,
      downgrade_reason: 'PDF 图表证据不足，降级为每日速览。出版方未提供公开获取 PDF（闭源或需订阅访问）',
    }, true, false)).toContain('未能获取该论文的公开 PDF')
    expect(visualAuditEmptyReason({
      ...base,
      downgrade_reason: 'PDF 图表证据不足，降级为每日速览。全文响应尚未完整可用',
    }, true, false)).toContain('未能获取该论文的公开 PDF')

    // Roman numeral table evidence is prioritized as primary visual evidence.
    expect(primaryVisualEvidence({
      ...base,
      decision: {
        ...base.decision,
        evidence: [
          { source_id: 'document-1', page: 2, locator: 'Fig. 1', observed: 'plot' },
          { source_id: 'document-1', page: 3, locator: 'Table I', observed: 'Ours · Inf. = 79.10' },
        ],
      },
    })?.locator).toBe('Table I')

    // Truly abstract-only triage.
    expect(visualAuditEmptyReason({
      ...base,
      downgrade_reason: '本轮优先核查更相关的论文，当前仅使用摘要证据',
    }, true, false)).toContain('未触发 PDF 页面视觉核查')
  })

  it('renders direct inspect visual_review step in decision trail', () => {
    const snapshot: PaperDecisionSnapshot = {
      document_id: '96e02901-9a8a-4d46-a73a-2c1a88a3d444',
      schema_version: 1, policy_version: 'minicpm-decision-v5', input_version: 'v1',
      text_model: 'openbmb/minicpm5-2b:2b', vision_model: 'openbmb/minicpm-v4.7:1b',
      critic_model: 'openbmb/minicpm5-2b:2b', proposed_tier: 'must_read',
      downgrade_reason: 'PDF 图表证据不足，降级为每日速览。', deliverable: true, gate_reasons: [],
      visual_review: [
        { stage: 'inspect', pages: [4, 6], outcome: 'insufficient', reason: '可见表格中缺少可确认的行、列或对应读数' },
      ],
      decision: {
        schema_version: 1, tier: 'daily_digest', raw_relevance: 80, summary_zh: '摘要',
        core_method: '', key_results: [], must_read_reason: '', topic_fit: [], evidence: [],
        critic_passed: true, critic_reason: '已核对摘要',
      },
    }
    const trail = buildDecisionTrail(snapshot)
    expect(trail[1].label).toBe('图表视觉核查')
    expect(trail[1].shortLabel).toBe('图表未确认')
    expect(trail[1].detail).toContain('第 4、6 页')
  })

  it('deterministically flags ungrounded historical direction terms against abstract', () => {
    const ragTutorAbstract = 'This paper presents RAG-Tutor, a Retrieval-Augmented Generation (RAG) chatbot for MOOCs evaluated on 196 questions.'
    expect(isTermGroundedInAbstract('遗忘机制', 'RAG-Tutor for MOOCs', ragTutorAbstract)).toBe(false)
    expect(isTermGroundedInAbstract('分层记忆管理', 'RAG-Tutor for MOOCs', ragTutorAbstract)).toBe(false)
    expect(isTermGroundedInAbstract('轻量级记忆', 'RAG-Tutor for MOOCs', ragTutorAbstract)).toBe(false)
    expect(isTermGroundedInAbstract('检索增强生成', 'RAG-Tutor for MOOCs', ragTutorAbstract)).toBe(true)

    const evacuationAbstract = 'A lightweight Commander agent observes traffic. The LLM Commander improves evacuation to 82.5% with episodic memory.'
    expect(isTermGroundedInAbstract('轻量级记忆', 'Evacuation via Episodic Memory', evacuationAbstract)).toBe(false)
    expect(isTermGroundedInAbstract('分层记忆管理', 'Evacuation via Episodic Memory', evacuationAbstract)).toBe(false)
    expect(isTermGroundedInAbstract('agent memory', 'Evacuation via Episodic Memory', evacuationAbstract)).toBe(true)

    const emmaAbstract = 'LLM-based conversational agents need long-term conversational interactions and prevent emotional decay during memory consolidation.'
    expect(isTermGroundedInAbstract('长上下文对话Agent', 'EMMA', emmaAbstract)).toBe(true)
    expect(isTermGroundedInAbstract('遗忘机制', 'EMMA', emmaAbstract)).toBe(true)
    // Unrecognized free-form Chinese topic_fit phrases stay unmarked (no false positives).
    expect(isTermGroundedInAbstract('RAG 在教育/聊天系统中的应用', 'RAG-Tutor for MOOCs', ragTutorAbstract)).toBe(true)
  })

  it('deterministically strips duplicated summary prose from historical recommendation reasons (id=14)', () => {
    const summary = '该论文针对以 LLM、VLM、VLA 和 Agentic AI 为代表的大规模智能体系统，构建了一个统一的计算范式体系。论文梳理了计算部署、状态管理与执行协调等方面的权衡演变。'
    const duplicatedReason = `${summary}与你的『面向大模型的知识库与记忆系统构建』方向仅在大模型记忆机制方面有交集，摘要未涉及该方向的核心术语。`
    const dedup = deduplicateReasonAgainstSummary(duplicatedReason, summary)
    expect(dedup.paperPart).toBe('')
    expect(dedup.matchPart).toBe('与你的『面向大模型的知识库与记忆系统构建』方向仅在大模型记忆机制方面有交集，摘要未涉及该方向的核心术语。')
    expect(dedup.text).toBe(dedup.matchPart)

    // Partial prefix duplication (first sentence of summary copied into reason) must also be stripped.
    const partialReason = '该论文针对以 LLM、VLM、VLA 和 Agentic AI 为代表的大规模智能体系统，构建了一个统一的计算范式体系。与你的『面向大模型的知识库与记忆系统构建』方向仅在大模型记忆机制方面有交集。'
    const partialDedup = deduplicateReasonAgainstSummary(partialReason, summary)
    expect(partialDedup.paperPart).toBe('')
    expect(partialDedup.text).toBe('与你的『面向大模型的知识库与记忆系统构建』方向仅在大模型记忆机制方面有交集。')

    // 100% duplicated reason with no distinct match clause must collapse to empty (no double paragraph).
    expect(deduplicateReasonAgainstSummary(summary, summary).text).toBe('')

    // Unsplit reason starting with summary sentence + "摘要未命中..." must still strip the summary.
    const noMatchReason = `${summary}摘要未命中『面向大模型的知识库与记忆系统构建』方向的核心术语。`
    expect(deduplicateReasonAgainstSummary(noMatchReason, summary).text).toBe('摘要未命中『面向大模型的知识库与记忆系统构建』方向的核心术语。')

    // Unsplit reason that is LONGER than a short summary (contains summary + distinct match sentence)
    // must strip ONLY the duplicated summary sentence and keep the distinct match sentence.
    const shortSummary = '本文提出了一种分层记忆框架，显著降低了长上下文推理延迟。'
    const longerUnsplitReason = `${shortSummary}该研究在分层记忆和长上下文方面与你的方向高度匹配。`
    expect(deduplicateReasonAgainstSummary(longerUnsplitReason, shortSummary).text).toBe(
      '该研究在分层记忆和长上下文方面与你的方向高度匹配。',
    )
  })
})
