import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Alert,
  App,
  Button,
  Card,
  Empty,
  Form,
  Input,
  List,
  Modal,
  Pagination,
  Select,
  Space,
  Spin,
  Tag,
  Typography,
} from 'antd'
import { api } from '../api'
import { PageTitle, RefreshButton } from '../components/Common'
import type { PageResult } from '../types'

interface CheckItem {
  key: string
  kind: 'member' | 'direction'
  object_id: number
  name: string
  owner: string
  issues: string[]
  fingerprint: string
  href: string
  review_state: string
  review: { actor: string; note: string; created_at: string } | null
  details: {
    material_count?: number
    ready_count?: number
    failed_count?: number
    profile_status?: string
  }
}

interface Checks extends PageResult<CheckItem> {
  issue_labels: Record<string, string>
}

export default function ProfileChecksPage() {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const [q, setQ] = useState('')
  const [issue, setIssue] = useState<string>()
  const [reviewState, setReviewState] = useState<string>()
  const [page, setPage] = useState(1)
  const [reviewing, setReviewing] = useState<CheckItem | null>(null)
  const [form] = Form.useForm<{ note: string }>()
  const params = new URLSearchParams({ q, page: String(page), page_size: '20' })
  if (issue) params.set('issue', issue)
  if (reviewState) params.set('review_state', reviewState)
  const query = useQuery({
    queryKey: ['profile-checks', params.toString()],
    queryFn: () => api<Checks>(`/api/admin/profile-checks?${params}`),
  })
  const review = useMutation({
    mutationFn: (values: { item: CheckItem; note: string }) =>
      api(`/api/admin/profile-checks/${values.item.kind}/${values.item.object_id}/reviews`, {
        method: 'POST',
        body: JSON.stringify({ fingerprint: values.item.fingerprint, note: values.note }),
      }),
    onSuccess: () => {
      message.success('核查说明已保存')
      setReviewing(null)
      form.resetFields()
      queryClient.invalidateQueries({ queryKey: ['profile-checks'] })
      setPage(1)
    },
    onError: (error: Error) => {
      message.error(error.message)
      queryClient.invalidateQueries({ queryKey: ['profile-checks'] })
    },
  })
  const labels = query.data?.issue_labels ?? {}
  return (
    <div>
      <PageTitle
        title="完整性检查"
        description="核查个人方向、课题组资料与负责人，记录处理依据。数据更新后可重新核查。"
        extra={<RefreshButton loading={query.isFetching} onClick={() => query.refetch()} />}
      />
      <Space wrap style={{ marginBottom: 16 }}>
        <Input.Search
          placeholder="搜索姓名、学号或方向"
          allowClear
          onSearch={(value) => {
            setQ(value.trim())
            setPage(1)
          }}
          style={{ width: 260 }}
        />
        <Select
          placeholder="问题类型"
          allowClear
          style={{ width: 230 }}
          value={issue}
          options={Object.entries(labels).map(([value, label]) => ({ value, label }))}
          onChange={(value) => {
            setIssue(value)
            setPage(1)
          }}
        />
        <Select
          placeholder="核查状态"
          allowClear
          style={{ width: 160 }}
          value={reviewState}
          options={[
            { value: 'needs_review', label: '待核查' },
            { value: 'reviewed', label: '已核查' },
          ]}
          onChange={(value) => {
            setReviewState(value)
            setPage(1)
          }}
        />
      </Space>
      {query.isPending ? (
        <Spin />
      ) : query.isError ? (
        <Alert type="error" showIcon message="检查加载失败" description={query.error.message} />
      ) : (
        <>
          <List
            dataSource={query.data.items}
            locale={{ emptyText: <Empty description="当前条件下没有待处理缺口" /> }}
            renderItem={(item) => (
              <Card key={item.key} style={{ marginBottom: 12 }}>
                <Space orientation="vertical" style={{ width: '100%' }} size={8}>
                  <Space wrap>
                    <Link to={item.href}>{item.name}</Link>
                    <Tag>{item.kind === 'member' ? '个人方向' : '课题组方向'}</Tag>
                    <Tag color={item.review_state === 'reviewed' ? 'green' : 'orange'}>
                      {item.review_state === 'reviewed' ? '已核查' : '待核查'}
                    </Tag>
                  </Space>
                  <Typography.Text type="secondary">{item.owner}</Typography.Text>
                  <Space wrap>
                    {item.issues.map((code) => (
                      <Tag color="volcano" key={code}>
                        {labels[code] ?? code}
                      </Tag>
                    ))}
                  </Space>
                  {item.kind === 'direction' && (
                    <Typography.Text>
                      资料 {item.details.material_count} 条 · 就绪 {item.details.ready_count} 条 ·
                      处理失败 {item.details.failed_count} 条
                    </Typography.Text>
                  )}
                  {item.review && (
                    <Typography.Paragraph style={{ marginBottom: 0 }}>
                      上次核查由 {item.review.actor} 于{' '}
                      {new Date(item.review.created_at).toLocaleString('zh-CN')} 记录
                      <br />
                      {item.review.note}
                    </Typography.Paragraph>
                  )}
                  <Space wrap>
                    <Button
                      size="small"
                      onClick={() => {
                        setReviewing(item)
                        form.resetFields()
                      }}
                    >
                      记录核查
                    </Button>
                    <Link to={item.href}>前往处理</Link>
                  </Space>
                </Space>
              </Card>
            )}
          />
          <Pagination
            current={page}
            pageSize={20}
            showSizeChanger={false}
            total={query.data.total}
            onChange={setPage}
            showTotal={(total) => `共 ${total} 项`}
          />
        </>
      )}
      <Modal
        title={`核查 ${reviewing?.name ?? ''}`}
        open={reviewing != null}
        onCancel={() => setReviewing(null)}
        onOk={() => form.submit()}
        confirmLoading={review.isPending}
        okText="保存核查"
      >
        <Form
          form={form}
          layout="vertical"
          onFinish={(values) => {
            if (reviewing) review.mutate({ item: reviewing, note: values.note })
          }}
        >
          <Form.Item
            name="note"
            label="核查说明与后续处理"
            rules={[{ required: true, whitespace: true, message: '请填写核查说明' }, { max: 2000 }]}
          >
            <Input.TextArea rows={4} maxLength={2000} />
          </Form.Item>
        </Form>
      </Modal>
    </div>
  )
}
