import { describe, expect, it } from 'vitest'
import type { ZoteroExportReceipt } from '../types'
import { receiptView } from './feed/useRecommendationFeed'
import { buildZoteroExportInit, latestExportByPaper, zoteroExportStatusMeta, zoteroModeLabel, zoteroReasonText, zoteroWebPdfStrategyLabel } from './zoteroDisplay'

describe('Zotero 显示与导出', () => {
  it('区分三种连接模式与四种 Web PDF 策略', () => {
    expect([zoteroModeLabel('disabled'), zoteroModeLabel('local'), zoteroModeLabel('web')])
      .toEqual(['已关闭', '本地桌面端', 'Zotero Web API'])
    expect(zoteroWebPdfStrategyLabel('webdav')).toContain('WebDAV')
    expect(zoteroWebPdfStrategyLabel('linked_url')).toContain('链接')
    expect(zoteroWebPdfStrategyLabel('skip')).toContain('跳过')
  })

  it('优先展示已知诊断，并保留未知服务错误的说明', () => {
    expect(zoteroReasonText('desktop_offline', 'error')).toContain('打开桌面端')
    expect(zoteroReasonText('no_write_permission')).toContain('没有写入权限')
    expect(zoteroReasonText('readback_mismatch')).toContain('回读')
    expect(zoteroReasonText('webdav_unauthorized')).toContain('WebDAV')
    expect(zoteroReasonText('unknown', '服务繁忙')).toBe('服务繁忙')
    expect(zoteroReasonText(null, '服务繁忙')).toBe('服务繁忙')
    expect(zoteroReasonText(undefined)).toBeNull()
  })

  it('旧笔记可触发更新按钮，PDF 失败时诚实展示待补传', () => {
    const base: ZoteroExportReceipt = {
      export_id: 'e1', paper_id: 1, status: 'succeeded', mode: 'web', library_id: '1',
      collection_key: 'AI', collection_path: 'AI', trigger: 'manual',
      item_key: 'ITEM1', note_key: 'NOTE1', recommendation_note_key: 'REASON1',
      notes_expected: 2, pdf_status: 'saved', retryable: false,
      error_code: null, error_message: null, created_at: '2026-12-11T00:00:00Z', finished_at: '2026-12-11T00:01:00Z',
    }
    expect(receiptView({ ...base, note_upgrade_available: true })?.actionLabel).toBe('更新笔记')
    const pdfFailed = receiptView({ ...base, status: 'partial', pdf_status: 'failed', retryable: true })
    expect(pdfFailed?.label).toBe('论文和笔记已保存，PDF 待补传')
    expect(pdfFailed?.tone).toBe('partial')
    expect(pdfFailed?.actionLabel).toBe('重试续补')
  })

  it.each([
    ['queued', '排队中', 'processing', true],
    ['running', '写入中', 'processing', true],
    ['succeeded', '已入库', 'success', false],
    ['partial', '部分成功（待补笔记）', 'warning', false],
    ['failed', '入库失败', 'error', false],
  ] as const)('%s 对应状态及轮询标志', (status, label, color, active) => {
    expect(zoteroExportStatusMeta(status)).toEqual({ label, color, active })
  })

  it('提交幂等键，只有指定目标时附带请求体', () => {
    const base = { method: 'POST', headers: { 'Idempotency-Key': 'req-1' } }
    expect(buildZoteroExportInit(undefined, 'req-1')).toEqual(base)
    expect(buildZoteroExportInit('  ', 'req-1')).toEqual(base)
    expect(buildZoteroExportInit('  ABC  ', 'req-1')).toEqual({ ...base, body: '{"collection_key":"ABC"}' })
  })

  it('按论文保留最新一条回执', () => {
    const first: ZoteroExportReceipt = {
      export_id: 'a', paper_id: 1, status: 'failed', mode: 'local', library_id: '1',
      collection_key: 'ABC', collection_path: '研究', trigger: 'manual', item_key: null,
      note_key: null, retryable: true, error_code: 'desktop_offline', error_message: null,
      created_at: '2026-12-01T09:00:00Z', finished_at: null,
    }
    const second = { ...first, export_id: 'b', created_at: '2026-12-01T10:00:00Z' }
    const other = { ...first, export_id: 'c', paper_id: 2 }
    expect(latestExportByPaper([first, other, second])).toEqual({ 1: second, 2: other })
    expect(latestExportByPaper([second, first])).toEqual({ 1: second })
    expect(latestExportByPaper([])).toEqual({})
  })
})
