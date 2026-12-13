import { useState, type ReactNode } from 'react'
import { CheckOutlined } from '@ant-design/icons'
import { resolveApiUrl } from '../../desktopBridge'
import type { PortalRecommendation } from '../../types'
import { DisclosureChevron } from '../DisclosureChevron'
import { formatEvidenceLocator, isTermGroundedInAbstract, readableMethod, visualReviewStageLabel } from '../paperDecisionDisplay'
import type { RecommendationFeed, ReceiptView } from './useRecommendationFeed'

/** PDF crop of the inspected table. Hidden when the image cannot be rendered. */
export function EvidenceCrop({ url, alt, className, onClick, caption }: {
  url: string | null; alt: string; className?: string; onClick?: () => void; caption?: ReactNode
}) {
  const [failed, setFailed] = useState<string | null>(null)
  if (!url || failed === url) return null
  return <figure className={className}>
    <button type="button" onClick={onClick} aria-label={`放大查看${alt}`}>
      <img src={url} alt={alt} loading="lazy" onError={() => setFailed(url)} />
    </button>
    {caption && <figcaption>{caption}</figcaption>}
  </figure>
}

export function ReceiptNote({ view }: { view: ReceiptView }) {
  const { receipt } = view
  return <div className="feed-receipt" data-tone={view.tone} role="status">
    {view.tone === 'ok' ? <span><CheckOutlined aria-hidden /> {view.label} · {view.savedNotes} 份笔记</span>
      : <span>{view.label}{receipt.item_key ? ` · 笔记 ${view.savedNotes}/${view.expectedNotes}` : ''}</span>}
    {receipt.collection_path && <span className="feed-muted">{receipt.collection_path}</span>}
    {receipt.item_key && <a href={resolveApiUrl(`/api/member/zotero/exports/${receipt.export_id}/open`)}
      target="_blank" rel="noopener noreferrer">打开 Zotero 条目</a>}
    <span className="feed-muted">{receipt.mode === 'web' ? 'Zotero 在线库' : 'Zotero 本地库'}</span>
    {receipt.pdf_status === 'saved' && <span className="feed-muted">PDF 已附入</span>}
    {receipt.pdf_status === 'pending' && <span className="feed-muted">PDF 待处理</span>}
    {receipt.pdf_status === 'unavailable' && <span className="feed-muted">PDF 未取得</span>}
    {receipt.pdf_status === 'skipped' && <span className="feed-muted">已跳过 PDF</span>}
    {receipt.pdf_status === 'failed' && <span className="feed-muted">PDF 待补传</span>}
    {receipt.note_upgrade_available && <span className="feed-muted">可升级为新版 5 段精读笔记</span>}
    {receipt.pdf_detail && <span className="feed-muted">{receipt.pdf_detail}</span>}
    {view.reason && view.reason !== receipt.pdf_detail && <span className="feed-warn">{view.reason}</span>}
  </div>
}

/** Method, results, located evidence and model notes, folded by default. */
export function PaperDetails({ item, feed, className, showTopicFit }: { item: PortalRecommendation; feed: RecommendationFeed; className?: string; showTopicFit?: boolean }) {
  const snapshot = item.decision
  const decision = snapshot?.decision
  const contributions = item.paper.contributions ?? []
  const methodText = readableMethod(decision?.core_method)
  const hasMethod = Boolean(decision && (methodText || decision.key_results.length || decision.evidence.length || (showTopicFit && decision.topic_fit.length)))
  return <div className={className}>
    {hasMethod && decision && snapshot && <details className="feed-details">
      <summary><DisclosureChevron /><span>方法、结果与原文定位</span>
        {decision.evidence.length > 0 && <span className="feed-muted">{decision.evidence.length} 处定位</span>}</summary>
      {showTopicFit && decision.topic_fit.length > 0 && <><h4>课题结合点</h4>
        <div className="feed-tags">{decision.topic_fit.map((topic, index) => {
          const grounded = isTermGroundedInAbstract(topic, item.paper.title, item.paper.abstract)
          return <span key={index} className={grounded ? undefined : 'feed-tag-ungrounded'} data-ungrounded={grounded ? undefined : 'true'}
            title={grounded ? undefined : '该术语未在论文摘要中找到直接依据'}>{topic}{grounded ? '' : ' · 摘要未见'}</span>
        })}</div></>}
      {methodText && <><h4>关键方法</h4><p>{methodText}</p></>}
      {decision.key_results.length > 0 && <><h4>关键实验结果</h4>
        <ul>{decision.key_results.map((result, index) => <li key={index}>{result}</li>)}</ul></>}
      {decision.evidence.length > 0 && <><h4>原文定位证据</h4>
        <ul className="feed-evidence-list">{decision.evidence.map((ev, index) => <li key={index}>
          {ev.page && snapshot.document_id
            ? <button type="button" className="feed-locator" onClick={() => feed.openReading(item, 'pdf', ev.page)}>{formatEvidenceLocator(ev)}</button>
            : <span className="feed-locator">{formatEvidenceLocator(ev)}</span>}
          <span>{ev.observed}</span>
        </li>)}</ul></>}
    </details>}
    {!snapshot && contributions.length > 0 && <details className="feed-details">
      <summary><DisclosureChevron /><span>核心贡献</span></summary>
      <ul>{contributions.map((contribution, index) => <li key={index}>{contribution}</li>)}</ul>
    </details>}
    {!!item.direction_evidence?.length && <details className="feed-details">
      <summary><DisclosureChevron /><span>方向与版本依据</span></summary>
      {item.direction_evidence.map(hit => <div key={hit.direction_id} className="feed-direction-hit">
        <strong>{hit.direction_name}{hit.version_no != null ? ` · v${hit.version_no}` : ''}</strong>
        <p>{hit.reason}</p>
        {hit.hit_concepts.length > 0 && <div className="feed-tags">{hit.hit_concepts.map(concept => {
          const grounded = isTermGroundedInAbstract(concept, item.paper.title, item.paper.abstract)
          return <span key={concept} className={grounded ? undefined : 'feed-tag-ungrounded'} data-ungrounded={grounded ? undefined : 'true'}
            title={grounded ? undefined : '该术语未在论文摘要中找到直接依据'}>{concept}{grounded ? '' : ' · 摘要未见'}</span>
        })}</div>}
      </div>)}
    </details>}
    {snapshot && <details className="feed-details">
      <summary><DisclosureChevron /><span>模型与质检</span>
        <span className="feed-muted">{snapshot.decision.critic_passed ? '质检通过' : '质检未通过'}</span></summary>
      {snapshot.decision.critic_reason && <p>{snapshot.decision.critic_reason}</p>}
      {!!snapshot.visual_review?.length && <ol>{snapshot.visual_review.map((step, index) => <li key={`${step.stage}-${index}`}>
        {visualReviewStageLabel(step.stage)} · 第 {step.pages.join('、')} 页
        {step.outcome === 'confirmed' ? ' · 已核对读数' : ''}{step.reason ? `：${step.reason}` : ''}
      </li>)}</ol>}
      <div className="feed-models">{[snapshot.text_model, snapshot.vision_model, snapshot.critic_model]
        .filter((model, index, all): model is string => Boolean(model) && all.indexOf(model) === index)
        .map(model => <code key={model}>{model}</code>)}</div>
    </details>}
  </div>
}

/** Previous / next page once a list has grown past the 100-row request cap. */
export function Pager({ feed }: { feed: RecommendationFeed }) {
  if (!feed.paged) return null
  return <span className="feed-pager">
    <button type="button" disabled={feed.page <= 1} onClick={() => feed.goToPage(feed.page - 1)}>上一页</button>
    <span>第 {feed.page} / {feed.pageCount} 页</span>
    <button type="button" disabled={feed.page >= feed.pageCount} onClick={() => feed.goToPage(feed.page + 1)}>下一页</button>
  </span>
}