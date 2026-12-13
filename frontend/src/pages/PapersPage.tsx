import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { App, Button, DatePicker, Descriptions, Drawer, Form, Input, Select, Space, Table, Tabs, Tag, Typography } from 'antd'
import { DeleteOutlined, EditOutlined, ExperimentOutlined, LinkOutlined, PlusOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { api, queryString } from '../api'
import { DangerConfirm, PageTitle, RefreshButton, StatusTag } from '../components/Common'
import { PaperReviewDrawer } from '../components/PaperInsight'
import { safeHttpUrl } from '../components/safeUrl'
import type { PageResult, Paper } from '../types'

interface PaperForm extends Omit<Paper, 'id' | 'created_at' | 'published_at'> { published_at: dayjs.Dayjs }

const sourceColors: Record<string, string> = {
  arxiv: 'blue',
  semantic_scholar: 'green',
  pubmed: 'red',
  crossref: 'orange',
  openreview: 'purple',
  manual: 'default',
}

export default function PapersPage() {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const [page, setPage] = useState(1)
  const [search, setSearch] = useState('')
  const [source, setSource] = useState<string>()
  const [editing, setEditing] = useState<Paper | null | undefined>(undefined)
  const [detailId, setDetailId] = useState<number>()
  const [reviewId, setReviewId] = useState<number | null>(null)
  const [deleting, setDeleting] = useState<Paper | null>(null)
  const [form] = Form.useForm<PaperForm>()
  const query = useQuery({ queryKey: ['papers', page, search, source], queryFn: () => api<PageResult<Paper>>(`/api/admin/papers${queryString({ page, page_size: 20, search, source })}`) })
  const detail = useQuery({ queryKey: ['paper', detailId], queryFn: () => api<Paper>(`/api/admin/papers/${detailId}`), enabled: Boolean(detailId) })
  const save = useMutation({
    mutationFn: (values: PaperForm) => {
      const body = { ...values, published_at: values.published_at.toISOString() }
      return editing ? api(`/api/admin/papers/${editing.id}`, { method: 'PATCH', body: JSON.stringify(body) }) : api('/api/admin/papers', { method: 'POST', body: JSON.stringify(body) })
    },
    onSuccess: () => { message.success(editing ? '论文信息已更新' : '论文已录入'); setEditing(undefined); queryClient.invalidateQueries({ queryKey: ['papers'] }) },
    onError: (error: Error) => message.error(error.message),
  })
  const remove = useMutation({
    mutationFn: (paper: Paper) => api<void>(`/api/admin/papers/${paper.id}`, { method: 'DELETE', body: JSON.stringify({ confirmation: paper.external_id }) }),
    onSuccess: () => { message.success('论文及关联分析已永久删除'); setDeleting(null); queryClient.invalidateQueries({ queryKey: ['papers'] }) },
    onError: (error: Error) => message.error(error.message),
  })
  const analyze = useMutation({
    mutationFn: (paper: Paper) => api(`/api/admin/papers/${paper.id}/reanalyze`, { method: 'POST' }),
    onSuccess: () => { message.success('重新分析任务已创建'); queryClient.invalidateQueries({ queryKey: ['jobs'] }) },
    onError: (error: Error) => message.error(error.message),
  })
  const openEditor = (paper: Paper | null) => {
    setEditing(paper)
    form.resetFields()
    form.setFieldsValue(paper ? { ...paper, published_at: dayjs(paper.published_at) } : { source: 'manual', authors: [], categories: [], published_at: dayjs() })
  }

  const current = detail.data
  const currentUrl = safeHttpUrl(current?.url)
  return (
    <>
      <PageTitle title="论文库" description="检查论文原文、中文摘要和关联推荐" extra={<><RefreshButton onClick={() => query.refetch()} loading={query.isFetching} /><Button type="primary" icon={<PlusOutlined />} onClick={() => openEditor(null)}>人工录入</Button></>} />
      <div className="table-toolbar">
        <Space wrap>
          <Input.Search allowClear placeholder="搜索论文标题或外部 ID" onSearch={(value) => { setSearch(value); setPage(1) }} style={{ width: 360 }} />
          <Select
            allowClear
            placeholder="来源筛选"
            style={{ width: 180 }}
            value={source}
            onChange={(value) => { setSource(value); setPage(1) }}
            options={[
              { value: 'arxiv', label: 'arxiv' },
              { value: 'semantic_scholar', label: 'semantic_scholar' },
              { value: 'pubmed', label: 'pubmed' },
              { value: 'crossref', label: 'crossref' },
              { value: 'manual', label: 'manual' },
            ]}
          />
        </Space>
      </div>
      <Table<Paper>
        rowKey="id" loading={query.isPending} dataSource={query.data?.items} scroll={{ x: 1250 }}
        pagination={{ current: page, pageSize: 20, total: query.data?.total, showTotal: (total) => `共 ${total} 篇论文`, onChange: setPage }}
        columns={[
          { title: '论文', key: 'paper', width: 480, render: (_, row) => <button className="paper-link" onClick={() => setDetailId(row.id)}><b>{row.title}</b><span>{row.external_id} · {row.authors?.slice(0, 3).join(', ') || '作者未知'}</span></button> },
          { title: '来源', dataIndex: 'source', width: 140, render: (value: string) => <Tag color={sourceColors[value] || 'default'}>{value}</Tag> },
          { title: 'DOI', dataIndex: 'doi', width: 160, ellipsis: true, render: (value) => value || <Typography.Text type="secondary">—</Typography.Text> },
          { title: '分类', dataIndex: 'categories', width: 230, render: (values: string[]) => values?.slice(0, 3).map((value) => <Tag color="cyan" key={value}>{value}</Tag>) },
          { title: '中文摘要', dataIndex: 'summary_zh', width: 260, ellipsis: true, render: (value) => value || <Typography.Text type="secondary">尚未分析</Typography.Text> },
          { title: '发表日期', dataIndex: 'published_at', width: 130, render: (value) => dayjs(value).format('YYYY-MM-DD') },
          { title: '操作', key: 'actions', fixed: 'right', width: 155, render: (_, row) => <Space><Button type="text" icon={<ExperimentOutlined />} title="重新分析" onClick={() => analyze.mutate(row)} /><Button type="text" icon={<EditOutlined />} title="编辑" onClick={() => openEditor(row)} /><Button type="text" danger icon={<DeleteOutlined />} title="永久删除" onClick={() => setDeleting(row)} /></Space> },
        ]}
      />
      {reviewId != null && <PaperReviewDrawer paperId={reviewId} member={false} onClose={() => setReviewId(null)} />}
      <Drawer title="论文详情" open={Boolean(detailId)} onClose={() => setDetailId(undefined)} width={820} loading={detail.isPending} extra={current && <Space><Button onClick={() => setReviewId(current.id)}>质量与可复现性</Button>{currentUrl && <Button icon={<LinkOutlined />} href={currentUrl} target="_blank" rel="noopener noreferrer">打开原文</Button>}</Space>}>
        {current && <>
          <Typography.Title level={3} className="paper-detail-title">{current.title}</Typography.Title>
          <Space wrap className="paper-meta">
            <Tag color={sourceColors[current.source] || 'default'}>{current.source}</Tag>
            {current.categories.map((value) => <Tag color="cyan" key={value}>{value}</Tag>)}
            <Typography.Text type="secondary">{current.external_id}</Typography.Text>
            {current.doi && <Typography.Text type="secondary">DOI {current.doi}</Typography.Text>}
          </Space>
          <Tabs items={[
            { key: 'analysis', label: '摘要分析', children: current.summary ? <Descriptions column={1} bordered size="small" items={Object.entries(current.summary).filter(([key]) => !['id', 'paper_id'].includes(key)).map(([key, value]) => ({ key, label: key, children: Array.isArray(value) ? value.join('、') : String(value ?? '—') }))} /> : <div className="empty-state">该论文尚未生成中文分析</div> },
            { key: 'abstract', label: '原始摘要', children: <Typography.Paragraph className="abstract-text">{current.abstract}</Typography.Paragraph> },
            { key: 'matches', label: `匹配 (${current.matches?.length ?? 0})`, children: <Table size="small" rowKey="id" pagination={false} dataSource={current.matches} columns={[{ title: '成员', dataIndex: 'member_name', render: (value, row) => value || row.member_open_id }, { title: '评分', dataIndex: 'score', width: 100, render: (value) => <b>{value}</b> }, { title: '原因', dataIndex: 'reason' }]} /> },
            { key: 'pushes', label: `推送 (${current.pushes?.length ?? 0})`, children: <Table size="small" rowKey="id" pagination={false} dataSource={current.pushes} columns={[{ title: '群组', dataIndex: 'chat_id' }, { title: '状态', dataIndex: 'status', render: (value) => <StatusTag status={value} /> }, { title: '时间', dataIndex: 'pushed_at', render: (value) => value ? dayjs(value).format('YYYY-MM-DD HH:mm') : '—' }]} /> },
          ]} />
        </>}
      </Drawer>
      <Drawer title={editing ? '编辑论文' : '人工录入论文'} open={editing !== undefined} onClose={() => setEditing(undefined)} width={680} extra={<Button type="primary" onClick={() => form.submit()} loading={save.isPending}>保存</Button>}>
        <Form form={form} layout="vertical" onFinish={(values) => save.mutate(values)} requiredMark="optional">
          <div className="form-grid"><Form.Item name="source" label="来源" rules={[{ required: true }]}><Input disabled={Boolean(editing)} /></Form.Item><Form.Item name="external_id" label="外部 ID" rules={[{ required: true }]}><Input disabled={Boolean(editing)} /></Form.Item></div>
          <Form.Item name="title" label="标题" rules={[{ required: true }]}><Input.TextArea rows={2} /></Form.Item>
          <Form.Item name="abstract" label="摘要" rules={[{ required: true }]}><Input.TextArea rows={8} /></Form.Item>
          <Form.Item name="authors" label="作者"><Select mode="tags" tokenSeparators={[',', '，']} /></Form.Item>
          <Form.Item name="categories" label="分类"><Select mode="tags" tokenSeparators={[',', '，']} /></Form.Item>
          <Form.Item name="url" label="原文链接" rules={[{ required: true }, { type: 'url' }]}><Input /></Form.Item>
          <Form.Item name="pdf_url" label="PDF 链接" rules={[{ type: 'url' }]}><Input /></Form.Item>
          <Form.Item name="doi" label="DOI"><Input placeholder="可选，例如 10.1000/xyz" /></Form.Item>
          <Form.Item name="published_at" label="发表时间" rules={[{ required: true }]}><DatePicker showTime style={{ width: '100%' }} /></Form.Item>
        </Form>
      </Drawer>
      {deleting && <DangerConfirm open title="永久删除论文" description="中文摘要、匹配结果和推送记录将一并删除，此操作无法撤销。" expected={deleting.external_id} loading={remove.isPending} onCancel={() => setDeleting(null)} onConfirm={() => remove.mutate(deleting)} />}
    </>
  )
}
