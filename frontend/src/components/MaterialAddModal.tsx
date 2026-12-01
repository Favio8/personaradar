import { useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  Alert,
  App,
  Form,
  Input,
  InputNumber,
  Modal,
  Progress,
  Select,
  Space,
  Table,
  Tabs,
  Typography,
  Upload,
} from 'antd'
import { InboxOutlined } from '@ant-design/icons'
import type { UploadFile } from 'antd'
import { api, queryString, uploadPdf } from '../api'
import type {
  LabMaterialCreatePayload,
  LabMaterialItem,
  LabMaterialKind,
  LabPaperSearchItem,
  LabUploadResult,
  PageResult,
  Paper,
} from '../types'

const kindOptions: { value: LabMaterialKind; label: string }[] = [
  { value: 'paper', label: '论文' },
  { value: 'blog', label: '博客' },
  { value: 'news', label: '新闻' },
  { value: 'report', label: '报告' },
  { value: 'other', label: '其他' },
]

const MAX_BATCH_FILES = 50

interface UploadFailure {
  uid: string
  name: string
  file: File
  reason: string
}

interface ManualValues {
  title: string
  kind?: LabMaterialCreatePayload['kind']
  authors?: string[]
  year?: number
  venue?: string
  doi?: string
  url?: string
  abstract?: string
  summary_zh?: string
  tags?: string[]
}

export default function MaterialAddModal({
  open,
  directionId,
  member,
  onClose,
  onSuccess,
}: {
  open: boolean
  directionId: number
  member: boolean
  onClose: () => void
  onSuccess: () => void
}) {
  const { message } = App.useApp()
  const [tab, setTab] = useState('upload')
  const [submitting, setSubmitting] = useState(false)
  const [uploadKind, setUploadKind] = useState<LabMaterialKind>('paper')
  const [fileList, setFileList] = useState<UploadFile[]>([])
  const [progress, setProgress] = useState(0)
  const [batchLabel, setBatchLabel] = useState('')
  const [uploadErrors, setUploadErrors] = useState<{ name: string; reason: string }[]>([])
  const filesRef = useRef(new Map<string, File>())
  const abortRef = useRef(false)
  const [paperQuery, setPaperQuery] = useState('')
  const [selectedPapers, setSelectedPapers] = useState<number[]>([])
  const [urlForm] = Form.useForm<{ url: string; kind?: string }>()
  const [manualForm] = Form.useForm<ManualValues>()
  const base = `/api/${member ? 'member' : 'admin'}/lab-directions/${directionId}`

  const resetUploadQueue = (remaining: UploadFailure[] = []) => {
    filesRef.current = new Map(remaining.map((item) => [item.uid, item.file]))
    setFileList(
      remaining.map((item) => ({
        uid: item.uid,
        name: item.name,
        size: item.file.size,
        status: 'done' as const,
      })),
    )
  }

  const handleClose = () => {
    abortRef.current = true
    setTab('upload')
    setSubmitting(false)
    setUploadKind('paper')
    resetUploadQueue()
    setProgress(0)
    setBatchLabel('')
    setUploadErrors([])
    setPaperQuery('')
    setSelectedPapers([])
    urlForm.resetFields()
    manualForm.resetFields()
    onClose()
  }

  const papersQuery = useQuery({
    queryKey: ['lab-paper-search', member, paperQuery],
    enabled: open && tab === 'library' && paperQuery.trim().length > 0,
    queryFn: async (): Promise<LabPaperSearchItem[]> => {
      if (member) {
        const result = await api<{ items: LabPaperSearchItem[] }>(
          `/api/member/papers/search${queryString({ q: paperQuery, limit: 20 })}`,
        )
        return result.items
      }
      const result = await api<PageResult<Paper & { summary_zh?: string | null }>>(
        `/api/admin/papers${queryString({ search: paperQuery, page: 1, page_size: 20 })}`,
      )
      return result.items.map((paper) => ({
        paper_id: paper.id,
        title: paper.title,
        authors: paper.authors?.slice(0, 5) ?? [],
        year: paper.published_at ? new Date(paper.published_at).getFullYear() : null,
        doi: paper.doi ?? null,
        source: paper.source,
        has_summary: Boolean(paper.summary_zh),
      }))
    },
  })

  const finish = (text: string, warning = false) => {
    if (warning) message.warning(text)
    else message.success(text)
    onSuccess()
    handleClose()
  }

  const submitUpload = async () => {
    const queue = fileList.flatMap<UploadFailure>((item) => {
      const file = filesRef.current.get(item.uid)
      return file ? [{ uid: item.uid, name: item.name, file, reason: '' }] : []
    })
    if (!queue.length) {
      message.warning('请选择 PDF 文件')
      return
    }
    abortRef.current = false
    setSubmitting(true)
    setUploadErrors([])
    setProgress(0)
    const uploadUrl = `${base}/materials/upload${queryString({ kind: uploadKind })}`
    const failures: UploadFailure[] = []
    let uploaded = 0
    let duplicates = 0
    // 逐个上传：每个文件各自入库、各自解析，单个失败不影响其余。
    for (let index = 0; index < queue.length; index += 1) {
      if (abortRef.current) break
      const entry = queue[index]
      setBatchLabel(`第 ${index + 1}/${queue.length} 个 · ${entry.name}`)
      setProgress(0)
      try {
        const result = await uploadPdf<LabUploadResult>(uploadUrl, entry.file, setProgress)
        if (result.duplicate) duplicates += 1
        else uploaded += 1
      } catch (error) {
        failures.push({ ...entry, reason: (error as Error).message })
      }
    }
    setSubmitting(false)
    setBatchLabel('')
    if (abortRef.current) {
      if (uploaded + duplicates > 0) onSuccess()
      return
    }
    if (failures.length) {
      resetUploadQueue(failures)
      setUploadErrors(failures.map((item) => ({ name: item.name, reason: item.reason })))
      if (uploaded + duplicates > 0) onSuccess()
      message.warning(`成功 ${uploaded + duplicates} 个，失败 ${failures.length} 个，失败文件已留在列表里`)
      return
    }
    finish(
      uploaded
        ? `已上传 ${uploaded} 个文件${duplicates ? `，跳过 ${duplicates} 个已存在` : ''}，正在解析`
        : `${duplicates} 个资料都已存在，已定位到已有条目`,
      uploaded === 0,
    )
  }

  const submitUrl = async (values: { url: string; kind?: string }) => {
    setSubmitting(true)
    try {
      const result = await api<{ duplicate: boolean; material: LabMaterialItem }>(
        `${base}/materials`,
        {
          method: 'POST',
          body: JSON.stringify({ source_kind: 'url', url: values.url, kind: values.kind }),
        },
      )
      finish(result.duplicate ? '该链接已存在' : '链接已提交，正在抓取', result.duplicate)
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setSubmitting(false)
    }
  }

  const submitManual = async (values: ManualValues) => {
    setSubmitting(true)
    try {
      const payload: LabMaterialCreatePayload = {
        source_kind: 'manual',
        ...values,
      }
      const result = await api<{ duplicate: boolean; material: LabMaterialItem }>(
        `${base}/materials`,
        { method: 'POST', body: JSON.stringify(payload) },
      )
      finish(result.duplicate ? '该资料已存在' : '资料已保存', result.duplicate)
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setSubmitting(false)
    }
  }

  const submitLibrary = async () => {
    if (!selectedPapers.length) {
      message.warning('请至少选择一篇论文')
      return
    }
    setSubmitting(true)
    try {
      const result = await api<{
        created: LabMaterialItem[]
        skipped: { paper_id: number; reason: string }[]
      }>(`${base}/materials`, {
        method: 'POST',
        body: JSON.stringify({
          source_kind: 'library',
          kind: 'paper',
          paper_ids: selectedPapers,
        }),
      })
      finish(`已导入 ${result.created.length} 篇，跳过 ${result.skipped.length} 篇`)
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setSubmitting(false)
    }
  }

  const handleOk = () => {
    if (tab === 'upload') {
      void submitUpload()
    } else if (tab === 'url') {
      urlForm.submit()
    } else if (tab === 'manual') {
      manualForm.submit()
    } else {
      void submitLibrary()
    }
  }

  return (
    <Modal
      open={open}
      title="添加资料"
      okText={tab === 'upload' ? '上传' : tab === 'library' ? '导入' : '保存'}
      cancelText="取消"
      confirmLoading={submitting}
      onCancel={handleClose}
      onOk={handleOk}
      width={760}
      destroyOnClose
    >
      <Tabs
        activeKey={tab}
        onChange={setTab}
        items={[
          {
            key: 'upload',
            label: '上传 PDF',
            children: (
              <Space direction="vertical" style={{ width: '100%' }} size={12}>
                <Space wrap align="center">
                  <Typography.Text strong>资料类型</Typography.Text>
                  <Select
                    value={uploadKind}
                    onChange={(value: LabMaterialKind) => setUploadKind(value)}
                    options={kindOptions}
                    style={{ width: 160 }}
                  />
                  <Typography.Text type="secondary">
                    本批文件都按此类型入库；上传后仍可在资料编辑中修改
                  </Typography.Text>
                </Space>
                <Upload.Dragger
                  accept=".pdf"
                  multiple
                  maxCount={MAX_BATCH_FILES}
                  fileList={fileList}
                  beforeUpload={(selected) => {
                    if (!selected.name.toLowerCase().endsWith('.pdf')) {
                      message.error(`${selected.name}：仅支持 PDF`)
                      return Upload.LIST_IGNORE
                    }
                    if (filesRef.current.size >= MAX_BATCH_FILES) {
                      message.warning(`单次最多 ${MAX_BATCH_FILES} 个文件，超出的已忽略`)
                      return Upload.LIST_IGNORE
                    }
                    filesRef.current.set(selected.uid, selected)
                    setFileList((prev) => [
                      ...prev,
                      {
                        uid: selected.uid,
                        name: selected.name,
                        size: selected.size,
                        status: 'done',
                      },
                    ])
                    return false
                  }}
                  onRemove={(removed) => {
                    filesRef.current.delete(removed.uid)
                    setFileList((prev) => prev.filter((item) => item.uid !== removed.uid))
                    return true
                  }}
                >
                  <p className="ant-upload-drag-icon">
                    <InboxOutlined />
                  </p>
                  <p className="ant-upload-text">点击或拖拽 PDF 到此处（可一次选多个）</p>
                  <p className="ant-upload-hint">
                    单次最多 {MAX_BATCH_FILES} 个，逐个上传各自解析；仅支持 PDF，上传后自动抽取标题、作者、年份与 DOI
                  </p>
                </Upload.Dragger>
                {submitting && (
                  <Space direction="vertical" style={{ width: '100%' }} size={4}>
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                      {batchLabel}
                    </Typography.Text>
                    <Progress percent={progress} size="small" />
                  </Space>
                )}
                {uploadErrors.length > 0 && (
                  <Alert
                    type="warning"
                    showIcon
                    message={`${uploadErrors.length} 个文件未上传成功，可修正后重新上传`}
                    description={
                      <ul style={{ margin: 0, paddingLeft: 18 }}>
                        {uploadErrors.map((item, index) => (
                          <li key={`${item.name}-${index}`}>
                            {item.name}：{item.reason}
                          </li>
                        ))}
                      </ul>
                    }
                  />
                )}
              </Space>
            ),
          },
          {
            key: 'url',
            label: '粘贴链接',
            children: (
              <Form form={urlForm} layout="vertical" onFinish={submitUrl} requiredMark="optional">
                <Form.Item
                  name="url"
                  label="链接"
                  rules={[
                    { required: true, message: '请输入链接' },
                    { type: 'url', message: '请输入有效的 http/https 链接' },
                  ]}
                  extra="仅支持公网地址；优先直接抓取，失败或正文过短时由内网 Firecrawl 兜底"
                >
                  <Input placeholder="https://example.com/blog/..." />
                </Form.Item>
                <Form.Item
                  name="kind"
                  label="资料类型"
                  extra="不选则根据链接域名、页面类型和正文自动判断"
                >
                  <Select allowClear options={kindOptions} placeholder="自动判断" />
                </Form.Item>
              </Form>
            ),
          },
          {
            key: 'manual',
            label: '手动录入',
            children: (
              <Form
                form={manualForm}
                layout="vertical"
                onFinish={submitManual}
                requiredMark="optional"
              >
                <Form.Item
                  name="title"
                  label="标题"
                  rules={[{ required: true, message: '请输入标题' }]}
                >
                  <Input maxLength={1000} />
                </Form.Item>
                <Space style={{ width: '100%' }} size={12}>
                  <Form.Item
                    name="kind"
                    label="类型"
                    style={{ minWidth: 180 }}
                    extra="不选则自动判断"
                  >
                    <Select allowClear options={kindOptions} placeholder="自动判断" />
                  </Form.Item>
                  <Form.Item name="year" label="年份">
                    <InputNumber min={1900} max={2100} style={{ width: 120 }} />
                  </Form.Item>
                  <Form.Item name="venue" label="期刊/会议/站点" style={{ flex: 1 }}>
                    <Input />
                  </Form.Item>
                </Space>
                <Form.Item name="authors" label="作者">
                  <Select mode="tags" tokenSeparators={[',', '，', ';', '；']} />
                </Form.Item>
                <Space style={{ width: '100%' }} size={12}>
                  <Form.Item name="doi" label="DOI" style={{ flex: 1 }}>
                    <Input placeholder="10.1000/xyz" />
                  </Form.Item>
                  <Form.Item name="url" label="原文链接" style={{ flex: 1 }}>
                    <Input placeholder="https://..." />
                  </Form.Item>
                </Space>
                <Form.Item name="abstract" label="摘要/说明">
                  <Input.TextArea rows={4} maxLength={20000} showCount />
                </Form.Item>
                <Form.Item name="summary_zh" label="中文摘要（可选）">
                  <Input.TextArea rows={2} maxLength={1000} showCount />
                </Form.Item>
                <Form.Item name="tags" label="标签">
                  <Select mode="tags" tokenSeparators={[',', '，']} />
                </Form.Item>
              </Form>
            ),
          },
          {
            key: 'library',
            label: '从论文库导入',
            children: (
              <Space direction="vertical" style={{ width: '100%' }} size={12}>
                <Input.Search
                  allowClear
                  placeholder="搜索论文库标题、DOI 或外部 ID"
                  enterButton="搜索"
                  onSearch={(value) => {
                    setPaperQuery(value)
                    setSelectedPapers([])
                  }}
                />
                {papersQuery.isError && <Alert type="error" showIcon message="论文库搜索失败" />}
                <Table<LabPaperSearchItem>
                  rowKey="paper_id"
                  size="small"
                  loading={papersQuery.isFetching}
                  dataSource={papersQuery.data ?? []}
                  pagination={false}
                  scroll={{ y: 320, x: 620 }}
                  rowSelection={{
                    selectedRowKeys: selectedPapers,
                    onChange: (keys) => setSelectedPapers(keys as number[]),
                    getCheckboxProps: (row) => ({
                      disabled:
                        selectedPapers.length >= 20 && !selectedPapers.includes(row.paper_id),
                    }),
                  }}
                  locale={{ emptyText: paperQuery ? '没有匹配的论文' : '输入关键词搜索论文库' }}
                  columns={[
                    {
                      title: '论文',
                      key: 'title',
                      render: (_, row) => (
                        <div>
                          <Typography.Text strong>{row.title}</Typography.Text>
                          <div>
                            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                              {row.authors.slice(0, 3).join(', ') || '作者未知'}
                              {row.year ? ` · ${row.year}` : ''}
                              {row.has_summary ? ' · 已有摘要' : ''}
                            </Typography.Text>
                          </div>
                        </div>
                      ),
                    },
                    { title: '来源', dataIndex: 'source', width: 110 },
                    { title: 'DOI', dataIndex: 'doi', width: 160, ellipsis: true },
                  ]}
                />
                <Typography.Text type="secondary">单次最多导入 20 篇，已有资料会自动跳过</Typography.Text>
              </Space>
            ),
          },
        ]}
      />
      {tab === 'upload' && (
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          文件将永久保存到该方向资料库，删除后 30 天内可恢复数据记录。
        </Typography.Text>
      )}
    </Modal>
  )
}
