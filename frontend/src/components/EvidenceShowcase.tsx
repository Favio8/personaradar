import { useState } from 'react'
import { App, Button, Drawer, Modal, Segmented, Space, Spin, Tag, Typography } from 'antd'
import {
  CheckCircleOutlined,
  CopyOutlined,
  EyeOutlined,
  FilePdfOutlined,
  ReadOutlined,
  ReloadOutlined,
  SafetyCertificateOutlined,
  WarningOutlined,
  ZoomInOutlined,
} from '@ant-design/icons'
import type { PaperDecisionEvidence, PaperDecisionSnapshot } from '../types'
import {
  buildDecisionTrail,
  evidenceImageUrl,
  formatDecisionModels,
  parseEvidenceReading,
  primaryVisualEvidence,
  visualAuditEmptyReason,
} from './paperDecisionDisplay'

interface EvidenceStripProps {
  recId: number
  snapshot: PaperDecisionSnapshot
  embedded?: boolean
  onInspect: () => void
  onOpenPdf?: (page?: number | null) => void
}

function buildAuditMarkdown(paperTitle: string, snapshot: PaperDecisionSnapshot): string {
  const { decision } = snapshot
  const trail = buildDecisionTrail(snapshot)
  const lines = [
    `# MiniCPM 多模态取证核验记录`,
    ``,
    `- **论文标题**：${paperTitle}`,
    `- **分级结论**：${decision.tier === 'must_read' ? '值得精读 (must_read)' : '每日速览 (daily_digest)'}`,
    `- **独立质检**：${decision.critic_passed ? '通过' : '未通过'}${decision.critic_reason ? `（${decision.critic_reason}）` : ''}`,
    `- **原始相关分**：${decision.raw_relevance}`,
    `- **使用模型**：${formatDecisionModels(snapshot).join(' · ') || '本地 MiniCPM'}`,
    `- **策略版本**：${snapshot.policy_version}`,
  ]
  if (snapshot.downgrade_reason) {
    lines.push(`- **防幻觉降级原因**：${snapshot.downgrade_reason}`)
  }
  lines.push(``, `## 结构化核验读数`)
  if (decision.evidence.length) {
    for (const ev of decision.evidence) {
      const loc = ev.page != null ? `第 ${ev.page} 页 · ${ev.locator}` : ev.locator
      lines.push(`- [${loc}] ${ev.observed}`)
    }
  } else {
    lines.push(`- 无可引用的数值或图表读数`)
  }
  lines.push(``, `## MiniCPM Agent 决策轨迹`)
  for (const step of trail) {
    lines.push(`1. **${step.label}**${step.model ? ` (\`${step.model}\`)` : ''}：${step.detail}`)
  }
  if (snapshot.gate_reasons.length) {
    lines.push(``, `## 硬门记录`, `- ${snapshot.gate_reasons.join(', ')}`)
  }
  return lines.join('\n')
}

/**
 * Compact above-the-fold MiniCPM multimodal grounding strip shown directly on paper cards.
 * Keeps cards scannable while making autonomous model steps & verified table readings unmistakable.
 */
export function EvidenceStrip({ recId, snapshot, embedded, onInspect, onOpenPdf }: EvidenceStripProps) {
  const [failedThumbUrl, setFailedThumbUrl] = useState<string | null>(null)
  const { decision } = snapshot
  const visual = primaryVisualEvidence(snapshot)
  const hasTrace = Boolean(
    visual || snapshot.visual_review?.length || snapshot.downgrade_reason || snapshot.vision_model,
  )
  if (!hasTrace) return null

  const trail = buildDecisionTrail(snapshot)
  const reading = visual ? parseEvidenceReading(visual.observed) : null
  const thumbUrl = embedded && snapshot.document_id && visual
    ? evidenceImageUrl(recId, visual, 'crop')
    : null
  const thumbFailed = Boolean(thumbUrl && failedThumbUrl === thumbUrl)
  const downgraded = Boolean(snapshot.downgrade_reason)
  const corroborated = Boolean(decision.critic_passed && !downgraded)

  return (
    <section
      className="ink-grounding-strip"
      data-tone={downgraded ? 'warn' : decision.tier === 'must_read' ? 'seal' : 'neutral'}
      aria-label="MiniCPM 多模态取证摘要"
    >
      <div className="ink-grounding-main">
        <div className="ink-grounding-header">
          <span className="ink-grounding-eyebrow">
            <SafetyCertificateOutlined aria-hidden />
            <span>MINICPM 自主取证</span>
          </span>
          <ol className="ink-trail-pills" aria-label="模型决策链路">
            {trail.map(step => (
              <li key={step.key} className="ink-trail-pill" data-tone={step.tone} title={step.detail}>
                {step.shortLabel}
              </li>
            ))}
          </ol>
        </div>

        {visual && (
          <div className="ink-reading-highlight">
            <button
              type="button"
              className="ink-evidence-pill"
              onClick={() => (embedded && snapshot.document_id && onOpenPdf ? onOpenPdf(visual.page) : onInspect())}
            >
              {visual.locator} · 第 {visual.page} 页
            </button>
            {reading ? (
              <div className="ink-reading-kv">
                <span className="ink-reading-row">{reading.row}</span>
                <span className="ink-reading-metric">{reading.metric}</span>
                <strong className="ink-reading-value">{reading.value}</strong>
                {corroborated ? (
                  <span className="ink-verified-badge">
                    <CheckCircleOutlined aria-hidden /> 原文核验
                  </span>
                ) : (
                  <span className="ink-verified-badge" data-tone="warn">
                    <WarningOutlined aria-hidden /> 待复核
                  </span>
                )}
              </div>
            ) : (
              <span className="ink-reading-text">{visual.observed}</span>
            )}
          </div>
        )}

        {downgraded && (
          <div className="ink-downgrade-banner">
            <WarningOutlined aria-hidden />
            <span>防幻觉降级：{snapshot.downgrade_reason}</span>
          </div>
        )}

        <div className="ink-grounding-foot">
          <div className="ink-grounding-models">
            {formatDecisionModels(snapshot).map(model => (
              <code key={model} className="ink-model-tag">{model}</code>
            ))}
          </div>
          <Button size="small" type="link" icon={<EyeOutlined />} className="ink-inspect-trigger" onClick={onInspect}>
            多模态取证核验
          </Button>
        </div>
      </div>

      {thumbUrl && !thumbFailed && (
        <button
          type="button"
          className="ink-evidence-thumb"
          onClick={onInspect}
          aria-label={`放大查看 ${visual?.locator ?? '图表'} 视觉取证原图`}
        >
          <img
            src={thumbUrl}
            alt={`${visual?.locator ?? '图表'} 第 ${visual?.page ?? ''} 页裁剪图`}
            loading="lazy"
            onError={() => setFailedThumbUrl(thumbUrl)}
          />
          <span className="ink-evidence-thumb-caption">
            <EyeOutlined aria-hidden /> {visual?.locator} · P.{visual?.page}
          </span>
        </button>
      )}
    </section>
  )
}

interface EvidenceAuditDrawerProps {
  open: boolean
  recId: number
  paperTitle: string
  snapshot: PaperDecisionSnapshot
  embedded?: boolean
  onClose: () => void
  onOpenPdf?: (page?: number | null) => void
  onOpenNote?: () => void
}

/**
 * Full-screen-class verification drawer showing the exact PDF crop MiniCPM-V inspected
 * alongside structured corroborated readings and the step-by-step Agent decision trace.
 */
export function EvidenceAuditDrawer({
  open,
  recId,
  paperTitle,
  snapshot,
  embedded,
  onClose,
  onOpenPdf,
  onOpenNote,
}: EvidenceAuditDrawerProps) {
  const { message } = App.useApp()
  const { decision } = snapshot
  const pagedEvidence = decision.evidence.filter((ev, index, list) =>
    ev.page != null && ev.page >= 1
    && list.findIndex(other => other.page === ev.page && other.locator.trim() === ev.locator.trim()) === index,
  )
  const initialEvidence = primaryVisualEvidence(snapshot) ?? pagedEvidence[0] ?? null
  const [selectedIdx, setSelectedIdx] = useState(() => {
    if (!initialEvidence) return 0
    const idx = pagedEvidence.findIndex(
      ev => ev.page === initialEvidence.page && ev.locator.trim() === initialEvidence.locator.trim(),
    )
    return Math.max(0, idx)
  })
  const [viewMode, setViewMode] = useState<'crop' | 'page'>('crop')
  const [imgState, setImgState] = useState<{ url: string; status: 'loaded' | 'error' } | null>(null)
  const [retryCount, setRetryCount] = useState(0)
  const [zoomOpen, setZoomOpen] = useState(false)
  const [copied, setCopied] = useState(false)

  const activeEvidence: PaperDecisionEvidence | null = pagedEvidence[selectedIdx] ?? pagedEvidence[0] ?? null
  const baseImageUrl = open && embedded && snapshot.document_id && activeEvidence
    ? evidenceImageUrl(recId, activeEvidence, viewMode)
    : null
  const imageUrl = baseImageUrl && retryCount > 0 ? `${baseImageUrl}&_r=${retryCount}` : baseImageUrl
  const imageFailed = Boolean(imageUrl && imgState?.url === imageUrl && imgState.status === 'error')
  const imageLoading = Boolean(imageUrl && imgState?.url !== imageUrl)
  const trail = buildDecisionTrail(snapshot)
  const downgraded = Boolean(snapshot.downgrade_reason)
  const corroborated = Boolean(decision.critic_passed && !downgraded)

  const copyAudit = () => {
    const markdown = buildAuditMarkdown(paperTitle, snapshot)
    if (!navigator.clipboard?.writeText) {
      void message.error('当前环境不支持复制，请手动选择文本')
      return
    }
    navigator.clipboard.writeText(markdown).then(() => {
      setCopied(true)
      window.setTimeout(() => setCopied(false), 2000)
    }, () => void message.error('复制失败，请重试'))
  }

  return (
    <Drawer
      title="MiniCPM 多模态取证核验"
      open={open}
      onClose={onClose}
      size="min(1060px, 100vw)"
      push={false}
      rootClassName="ink-audit-drawer-root"
      extra={
        <Space wrap size={8}>
          <Button size="small" icon={<CopyOutlined />} onClick={copyAudit}>
            {copied ? '已复制审计记录' : '复制审计记录'}
          </Button>
          {embedded && snapshot.document_id && activeEvidence?.page && onOpenPdf && (
            <Button size="small" icon={<FilePdfOutlined />} onClick={() => onOpenPdf(activeEvidence.page)}>
              定位 PDF 第 {activeEvidence.page} 页
            </Button>
          )}
          {embedded && decision.tier === 'must_read' && onOpenNote && (
            <Button size="small" type="primary" icon={<ReadOutlined />} onClick={onOpenNote}>
              打开阅读笔记
            </Button>
          )}
        </Space>
      }
    >
      <div className="ink-audit-body">
        <header className="ink-audit-hero" data-tier={decision.tier} data-downgraded={downgraded || undefined}>
          <div className="ink-audit-hero-top">
            {decision.tier === 'must_read' ? (
              <span className="ink-seal" aria-label="值得精读">精读</span>
            ) : (
              <Tag color={downgraded ? 'gold' : 'geekblue'}>
                {downgraded ? '防幻觉降级 · 每日速览' : '每日速览'}
              </Tag>
            )}
            <div className="ink-audit-hero-copy">
              <h3>{paperTitle}</h3>
              <div className="ink-audit-meta-row">
                <span className="ink-chip" data-tone={decision.critic_passed ? 'ok' : 'error'}>
                  {decision.critic_passed ? '独立质检通过' : '独立质检未通过'}
                </span>
                <span className="ink-chip" data-tone="active">原始相关分 {decision.raw_relevance}</span>
                {formatDecisionModels(snapshot).map(model => (
                  <code key={model} className="ink-model-tag">{model}</code>
                ))}
              </div>
            </div>
          </div>
          {downgraded && (
            <div className="ink-downgrade-banner">
              <WarningOutlined aria-hidden />
              <span><strong>防幻觉保护已触发：</strong>{snapshot.downgrade_reason}</span>
            </div>
          )}
        </header>

        <div className="ink-audit-grid">
          <section className="ink-audit-visual" aria-label="PDF 视觉取证原图">
            <div className="ink-audit-panel-head">
              <strong>视觉取证原图</strong>
              <Space size={8}>
                {imageUrl && !imageFailed && (
                  <Button size="small" type="text" icon={<ZoomInOutlined />} onClick={() => setZoomOpen(true)}>
                    放大原图
                  </Button>
                )}
                {embedded && activeEvidence && snapshot.document_id && (
                  <Segmented
                    size="small"
                    value={viewMode}
                    onChange={val => setViewMode(val as 'crop' | 'page')}
                    options={[
                      { label: '表格特写', value: 'crop' },
                      { label: '整页原貌', value: 'page' },
                    ]}
                  />
                )}
              </Space>
            </div>

            {pagedEvidence.length > 1 && (
              <div className="ink-audit-ev-tabs">
                {pagedEvidence.map((ev, idx) => (
                  <button
                    key={`${ev.source_id}-${ev.page}-${ev.locator}-${idx}`}
                    type="button"
                    className="ink-evidence-pill"
                    data-active={idx === selectedIdx || undefined}
                    onClick={() => setSelectedIdx(idx)}
                  >
                    第 {ev.page} 页 · {ev.locator}
                  </button>
                ))}
              </div>
            )}

            <div className="ink-audit-canvas">
              {imageUrl && !imageFailed ? (
                <figure className="ink-audit-figure">
                  {imageLoading && <div className="ink-audit-loading"><Spin size="small" /> 正在渲染 PDF 证据图…</div>}
                  <img
                    src={imageUrl}
                    alt={`${activeEvidence?.locator ?? '证据'} 第 ${activeEvidence?.page ?? ''} 页`}
                    style={{ cursor: 'zoom-in' }}
                    onClick={() => setZoomOpen(true)}
                    onLoad={() => setImgState({ url: imageUrl, status: 'loaded' })}
                    onError={() => setImgState({ url: imageUrl, status: 'error' })}
                  />
                  <figcaption>
                    <span>{activeEvidence?.source_id} · 第 {activeEvidence?.page} 页 · {activeEvidence?.locator}</span>
                    <span>{viewMode === 'crop' ? '表格局部裁剪视图（点击放大）' : '完整页面视图（点击放大）'}</span>
                  </figcaption>
                </figure>
              ) : (
                <div className="ink-audit-canvas-empty">
                  <FilePdfOutlined style={{ fontSize: 28, color: 'var(--ink-muted)' }} />
                  <Typography.Text type="secondary">
                    {visualAuditEmptyReason(snapshot, Boolean(embedded), Boolean(activeEvidence))}
                  </Typography.Text>
                  {embedded && snapshot.document_id && activeEvidence && (
                    <Button size="small" icon={<ReloadOutlined />} onClick={() => setRetryCount(c => c + 1)}>
                      重新加载证据图
                    </Button>
                  )}
                  {embedded && snapshot.document_id && !activeEvidence && onOpenPdf && (
                    <Button size="small" icon={<FilePdfOutlined />} onClick={() => onOpenPdf(null)}>
                      打开本地 PDF 核对
                    </Button>
                  )}
                </div>
              )}
            </div>
          </section>

          <section className="ink-audit-trace" aria-label="核验读数与决策轨迹">
            <div className="ink-audit-panel">
              <div className="ink-audit-panel-head">
                <strong>结构化核验读数</strong>
                <span className="ink-step-muted">{decision.evidence.length} 条依据</span>
              </div>
              {decision.evidence.length ? (
                <ul className="ink-audit-readings">
                  {decision.evidence.map((ev, index) => {
                    const parsed = parseEvidenceReading(ev.observed)
                    return (
                      <li key={`${ev.source_id}-${ev.page ?? 'abs'}-${ev.locator}-${index}`} className="ink-audit-reading-card">
                        <div className="ink-audit-reading-head">
                          <span className="ink-evidence-pill">
                            {ev.page != null ? `第 ${ev.page} 页 · ` : ''}{ev.locator}
                          </span>
                          {ev.page != null && (
                            corroborated ? (
                              <span className="ink-verified-badge">
                                <CheckCircleOutlined aria-hidden /> 文字层交叉校验
                              </span>
                            ) : (
                              <span className="ink-verified-badge" data-tone="warn">
                                <WarningOutlined aria-hidden /> {downgraded ? '已触发防幻觉降级' : '质检待复核'}
                              </span>
                            )
                          )}
                        </div>
                        {parsed ? (
                          <div className="ink-reading-kv">
                            <span className="ink-reading-row">{parsed.row}</span>
                            <span className="ink-reading-metric">{parsed.metric}</span>
                            <strong className="ink-reading-value">{parsed.value}</strong>
                          </div>
                        ) : (
                          <p className="ink-audit-reading-body">{ev.observed}</p>
                        )}
                      </li>
                    )
                  })}
                </ul>
              ) : (
                <Typography.Text type="secondary">未提取到可引用的数值或图表读数。</Typography.Text>
              )}
            </div>

            <div className="ink-audit-panel">
              <div className="ink-audit-panel-head">
                <strong>MiniCPM Agent 决策轨迹</strong>
                <code className="ink-model-tag">{snapshot.policy_version}</code>
              </div>
              <ol className="ink-audit-timeline">
                {trail.map(step => (
                  <li key={step.key} data-tone={step.tone}>
                    <span className="ink-timeline-dot" aria-hidden />
                    <div className="ink-timeline-content">
                      <div className="ink-timeline-head">
                        <strong>{step.label}</strong>
                        {step.model && <code className="ink-model-tag">{step.model}</code>}
                      </div>
                      <p>{step.detail}</p>
                    </div>
                  </li>
                ))}
              </ol>
              {snapshot.gate_reasons.length > 0 && (
                <div className="ink-audit-gates">
                  <span className="ink-label">硬门记录</span>
                  <Space wrap size={4}>
                    {snapshot.gate_reasons.map(code => <Tag key={code}>{code}</Tag>)}
                  </Space>
                </div>
              )}
            </div>
          </section>
        </div>
      </div>

      <Modal
        open={zoomOpen && Boolean(imageUrl && !imageFailed)}
        onCancel={() => setZoomOpen(false)}
        footer={null}
        width="min(96vw, 1280px)"
        title={`${activeEvidence?.locator ?? '视觉证据'} · 第 ${activeEvidence?.page ?? ''} 页`}
        zIndex={1020}
      >
        {imageUrl && (
          <div style={{ textAlign: 'center', maxHeight: '78vh', overflow: 'auto' }}>
            <img
              src={imageUrl}
              alt={`${activeEvidence?.locator ?? '证据'} 放大原图`}
              style={{ maxWidth: '100%', height: 'auto', borderRadius: 6 }}
            />
          </div>
        )}
      </Modal>
    </Drawer>
  )
}
