import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Alert,
  App,
  Button,
  Card,
  Collapse,
  Empty,
  InputNumber,
  List,
  Pagination,
  Progress,
  Radio,
  Select,
  Space,
  Spin,
  Tag,
  Typography,
} from 'antd'
import { api } from '../api'
import { newRequestKey } from '../requestKey'
import { PageTitle } from '../components/Common'
import { safeHttpUrl } from '../components/safeUrl'
import { AddPaperToDirectionModal, PaperReviewDrawer } from '../components/PaperInsight'
import type { PaperInsight } from '../components/PaperInsight'
import { reviewLabels } from '../components/paperInsightLabels'
import type { PortalProfileBundle } from '../types'

interface Focus {
  keywords: string[]
  revision: number
  expires_at: string | null
  active: boolean
}
interface SearchResult {
  id: string
  status: string
  progress: number
  error: string | null
  groups: string[][]
  diagnostics: {
    source: string
    status: string
    reason?: string
    fetched?: number
    matched?: number
  }[]
  search_strategy?: 'keyword' | 'profile'
  items: (PaperInsight & { profile_match_reason?: string })[]
  total: number
  page: number
  page_size: number
}
const sourceLabels: Record<string, string> = {
  arxiv: 'arXiv',
  openalex: 'OpenAlex',
  semantic_scholar: 'Semantic Scholar',
  pubmed: 'PubMed',
  query_plan: '检索词整理',
}
const taskLabels: Record<string, string> = {
  pending: '等待检索',
  running: '正在检索',
  completed: '检索完成',
  failed: '检索失败',
}

export default function PortalPaperSearchPage({ embedded = false }: { embedded?: boolean }) {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const [keywords, setKeywords] = useState<string[]>([])
  const [strategy, setStrategy] = useState<'keyword' | 'profile'>(embedded ? 'profile' : 'keyword')
  const [matchMode, setMatchMode] = useState('all')
  const [mode, setMode] = useState('library')
  const [sources, setSources] = useState<string[]>([])
  const [year, setYear] = useState<number>()
  const [jobId, setJobId] = useState<string>()
  const [page, setPage] = useState(1)
  const [reviewPaper, setReviewPaper] = useState<number | null>(null)
  const [libraryPaper, setLibraryPaper] = useState<number | null>(null)
  const initialized = useRef(false)
  const searchRequest = useRef<{ signature: string; key: string } | null>(null)
  const focusRequest = useRef<{ signature: string; key: string } | null>(null)
  const meta = useQuery({
    queryKey: ['research-updates-meta', true],
    queryFn: () => api<{ search_enabled: boolean }>('/api/member/research-updates/meta'),
  })
  const enabled = Boolean(meta.data?.search_enabled)
  const keywordOptions = useQuery({
    queryKey: ['paper-search-keyword-options'], enabled,
    queryFn: () => api<{ keywords: string[] }>('/api/member/paper-searches/options'),
  })
  const profile = useQuery({
    queryKey: ['portal-profile-bundle'],
    queryFn: () => api<PortalProfileBundle>('/api/member/profile'),
    enabled,
  })
  const focus = useQuery({
    queryKey: ['portal-current-focus'],
    queryFn: () => api<Focus>('/api/member/current-focus'),
    enabled,
  })
  useEffect(() => {
    if (!initialized.current && profile.data && focus.data) {
      setKeywords(
        focus.data.active
          ? focus.data.keywords
          : embedded ? [] : (profile.data.profile?.keywords ?? []).slice(0, 20),
      )
      initialized.current = true
    }
  }, [profile.data, focus.data, embedded])
  const result = useQuery({
    queryKey: ['portal-paper-search', jobId, page],
    enabled: Boolean(jobId),
    queryFn: () =>
      api<SearchResult>(`/api/member/paper-searches/${jobId}?page=${page}&page_size=20`),
    refetchInterval: (state) =>
      ['pending', 'running'].includes(state.state.data?.status ?? '') ? 2000 : false,
  })
  const start = useMutation({
    mutationFn: () => {
      const values = { keywords, match_mode: matchMode, mode, sources, year, search_strategy: strategy }
      const signature = JSON.stringify(values)
      if (searchRequest.current?.signature !== signature)
        searchRequest.current = { signature, key: newRequestKey() }
      return api<{ id: string }>('/api/member/paper-searches', {
        method: 'POST',
        body: JSON.stringify({ ...values, request_key: searchRequest.current!.key }),
      })
    },
    onSuccess: (data) => {
      searchRequest.current = null
      setJobId(data.id)
      setPage(1)
      queryClient.invalidateQueries({ queryKey: ['portal-paper-search', data.id] })
      queryClient.invalidateQueries({ queryKey: ['radar-profile-events'] })
    },
    onError: (error: Error) => message.error(error.message),
  })
  const saveFocus = useMutation({
    mutationFn: (values: string[]) => {
      const signature = JSON.stringify({ values, revision: focus.data?.revision ?? 0 })
      if (focusRequest.current?.signature !== signature)
        focusRequest.current = { signature, key: newRequestKey() }
      return api<Focus>('/api/member/current-focus', {
        method: values.length ? 'PUT' : 'DELETE',
        body: JSON.stringify({
          keywords: values,
          expected_revision: focus.data?.revision ?? 0,
          request_key: focusRequest.current!.key,
        }),
      })
    },
    onSuccess: (data) => {
      focusRequest.current = null
      queryClient.setQueryData(['portal-current-focus'], data)
      message.success(data.active ? '当前关注已保存，有效期 7 天' : '当前关注已清空')
    },
    onError: (error: Error) => {
      message.error(error.message)
      focus.refetch()
    },
  })
  const retry = useMutation({
    mutationFn: () => api(`/api/member/paper-searches/${jobId}/retry`, { method: 'POST' }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['portal-paper-search', jobId] }),
    onError: (error: Error) => message.error(error.message),
  })
  const bookmark = useMutation({
    mutationFn: (paperId: number) => api(`/api/member/bookmarks/${paperId}`, { method: 'PUT' }),
    onSuccess: () => {
      message.success('已收藏，可在“收藏与反馈”中查看')
      queryClient.invalidateQueries({ queryKey: ['portal-bookmarks'] })
    },
    onError: (error: Error) => message.error(error.message),
  })
  const busy = start.isPending || ['pending', 'running'].includes(result.data?.status ?? '')
  if (meta.isPending) return <Spin />
  if (meta.isError)
    return <Alert type="error" title="读取功能状态失败" description={meta.error.message} />
  if (!enabled) return <Alert type="info" title="关键词精准检索尚未启用" />
  const availableSources = Object.keys(sourceLabels).filter(
    (key) =>
      key !== 'query_plan' &&
      Boolean(
        (profile.data?.paper_sources as unknown as Record<string, boolean> | undefined)?.[key],
      ),
  )
  return (
    <div>
      {!embedded && <PageTitle
        title="关键词精准检索"
        description="勾选本次关键词，查询已有论文或联网查找新论文。当前关注可显式保存并参与近期推荐。"
      />}
      <Card style={{ marginBottom: 16 }}>
        <Space orientation="vertical" style={{ width: '100%' }} size={16}>
          {(profile.isError || focus.isError) && (
            <Alert
              type="error"
              title="读取画像或当前关注失败"
              description={(profile.error ?? focus.error)?.message}
            />
          )}
          {embedded && <Radio.Group
            aria-label="检索策略"
            value={strategy}
            onChange={event => setStrategy(event.target.value)}
            options={[
              { value: 'profile', label: '结合科研画像' },
              { value: 'keyword', label: '严格关键词' },
            ]}
          />}
          {embedded && strategy === 'profile' && <Typography.Text type="secondary">
            填写本次主题。检索会结合已确认的方向、方法和排除项，并在结果中给出匹配理由。
          </Typography.Text>}
          <Select
            aria-label="检索关键词"
            mode="tags"
            maxCount={20}
            style={{ width: '100%' }}
            value={keywords}
            onChange={setKeywords}
            placeholder="选择画像关键词，也可输入新词后回车"
            options={(keywordOptions.data?.keywords ?? profile.data?.profile?.keywords ?? []).map((word) => ({
              value: word,
              label: word,
            }))}
          />
          <Space wrap>
            <Radio.Group
              aria-label="关键词匹配方式"
              value={matchMode}
              onChange={(event) => setMatchMode(event.target.value)}
              options={[
                { value: 'all', label: '全部关键词' },
                { value: 'any', label: '任一关键词' },
              ]}
            />
            <Radio.Group
              aria-label="检索范围"
              value={mode}
              onChange={(event) => setMode(event.target.value)}
              options={[
                { value: 'library', label: '已有论文库' },
                { value: 'online', label: '联网检索' },
              ]}
            />
            <InputNumber
              aria-label="发表年份"
              placeholder="发表年份"
              min={1800}
              max={2200}
              value={year}
              onChange={(value) => setYear(value ?? undefined)}
            />
          </Space>
          {mode === 'online' && (
            <Select
              mode="multiple"
              aria-label="检索来源"
              style={{ width: '100%' }}
              value={sources}
              onChange={setSources}
              placeholder="默认使用已启用的论文来源"
              options={availableSources.map((value) => ({ value, label: sourceLabels[value] }))}
            />
          )}
          <Space wrap>
            <Button
              type="primary"
              loading={start.isPending}
              disabled={busy || !keywords.length}
              onClick={() => start.mutate()}
            >
              开始检索
            </Button>
            <Button
              loading={saveFocus.isPending}
              disabled={!keywords.length || !focus.data}
              onClick={() => saveFocus.mutate(keywords)}
            >
              保存为当前关注（7天）
            </Button>
            <Button
              disabled={!focus.data?.active || saveFocus.isPending}
              onClick={() => saveFocus.mutate([])}
            >
              清空当前关注
            </Button>
          </Space>
          {focus.data?.active && (
            <div>
              <Space wrap>
                {focus.data.keywords.map((word) => (
                  <Tag key={word}>{word}</Tag>
                ))}
              </Space>
              {focus.data.expires_at && <Typography.Text type="secondary">
                有效至 {new Date(focus.data.expires_at).toLocaleString('zh-CN')}
              </Typography.Text>}
            </div>
          )}
        </Space>
      </Card>
      {result.isError && (
        <Alert
          type="error"
          title="读取检索结果失败"
          description={result.error.message}
          action={<Button onClick={() => result.refetch()}>重试读取</Button>}
        />
      )}
      {result.data && (
        <>
          <Card style={{ marginBottom: 16 }}>
            <Space orientation="vertical" style={{ width: '100%' }}>
              <Typography.Text>
                {taskLabels[result.data.status] ?? result.data.status} · 已取得 {result.data.total}{' '}
                篇
              </Typography.Text>
              {result.data.search_strategy === 'profile' && <Tag color="blue">结合科研画像</Tag>}
              {busy && <Progress percent={result.data.progress} />}
              {result.data.error && <Alert type="warning" title={result.data.error} />}
              {!!result.data.groups.length && (
                <Collapse
                  style={{ width: '100%' }}
                  items={[
                    {
                      key: 'query',
                      label: '查看实际检索条件',
                      children: (
                        <Space wrap>
                          {result.data.groups.map((group, index) => (
                            <Tag key={index}>{group.join(' / ')}</Tag>
                          ))}
                        </Space>
                      ),
                    },
                  ]}
                />
              )}
              <Space wrap>
                {result.data.diagnostics.map((row, index) => (
                  <Tag key={index} color={['failed', 'partial'].includes(row.status) ? 'orange' : undefined}>
                    {sourceLabels[row.source] ?? row.source} ·{' '}
                    {(
                      {
                        completed: '已完成',
                        partial: '部分完成',
                        failed: '暂不可用',
                        identity_conflict: '身份待核实',
                        invalid_record: '资料记录待核实',
                        missing_publication_date: '已略过发表时间缺失记录',
                        original_terms: '使用原检索词',
                      } as Record<string, string>
                    )[row.status] ?? row.status}
                    {row.matched != null ? ` · 命中 ${row.matched}` : ''}
                  </Tag>
                ))}
              </Space>
              {!busy &&
                (result.data.status === 'failed' ||
                  result.data.diagnostics.some((row) => ['failed', 'partial'].includes(row.status))) && (
                  <Button loading={retry.isPending} onClick={() => retry.mutate()}>
                    重试失败来源
                  </Button>
                )}
            </Space>
          </Card>
          <List
            dataSource={result.data.items}
            locale={{
              emptyText: <Empty description={busy ? '正在取得检索结果' : '没有符合条件的论文'} />,
            }}
            renderItem={(paper) => (
              <Card key={paper.id} style={{ marginBottom: 12 }}>
                <Space orientation="vertical" size={8} style={{ width: '100%' }}>
                  {safeHttpUrl(paper.url) ? <Typography.Link href={safeHttpUrl(paper.url)} target="_blank" rel="noopener noreferrer" strong>
                    {paper.title}
                  </Typography.Link> : <Typography.Text strong>{paper.title}</Typography.Text>}
                  <Space wrap>
                    <Tag>{paper.year}</Tag>
                    <Tag>{sourceLabels[paper.source] ?? paper.source}</Tag>
                    <Tag>{reviewLabels[paper.review_status] ?? paper.review_status}</Tag>
                    {paper.venue && <Tag>{paper.venue}</Tag>}
                  </Space>
                  {result.data?.search_strategy === 'profile' && <Typography.Text
                    className="ink-search-fit" type="secondary">
                    {paper.profile_match_reason || '匹配本次检索主题'}
                  </Typography.Text>}
                  <Typography.Paragraph
                    ellipsis={{ rows: 3, expandable: true, symbol: '展开' }}
                    style={{ marginBottom: 0 }}
                  >
                    {paper.summary_zh || paper.abstract}
                  </Typography.Paragraph>
                  <Space wrap>
                    <Button
                      size="small"
                      loading={bookmark.isPending && bookmark.variables === paper.id}
                      onClick={() => bookmark.mutate(paper.id)}
                    >
                      收藏论文
                    </Button>
                    {!embedded && <Button size="small" onClick={() => setReviewPaper(paper.id)}>
                      质量与可复现性
                    </Button>}
                    {!embedded && <Button size="small" onClick={() => setLibraryPaper(paper.id)}>
                      加入方向资料库
                    </Button>}
                  </Space>
                </Space>
              </Card>
            )}
          />
          <Pagination
            current={page}
            pageSize={20}
            total={result.data.total}
            showSizeChanger={false}
            onChange={setPage}
            showTotal={(total) => `共 ${total} 篇`}
          />
        </>
      )}
      {reviewPaper != null && (
        <PaperReviewDrawer paperId={reviewPaper} onClose={() => setReviewPaper(null)} />
      )}
      {libraryPaper != null && (
        <AddPaperToDirectionModal paperId={libraryPaper} onClose={() => setLibraryPaper(null)} />
      )}
    </div>
  )
}
