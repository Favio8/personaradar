import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Alert,
  Button,
  Form,
  Input,
  Modal,
  Popconfirm,
  Select,
  Space,
  Table,
  Tag,
  Typography,
  App,
} from 'antd'
import { DeleteOutlined, EditOutlined, FileAddOutlined, KeyOutlined, PlusOutlined } from '@ant-design/icons'
import { api } from '../api'
import { PageTitle, RefreshButton } from '../components/Common'
import { buildAccountEditInitialValues, isSameSelectedId } from '../components/memberEditorGuard'
import type { MemberAccount, MemberAccountBulkResult, MemberAccountPerson } from '../types'

interface CreateValues {
  username: string
  password: string
  open_id: string
  display_name?: string
}

interface EditValues {
  username: string
  open_id: string
  display_name?: string
}

interface BulkRow {
  key: number
  username: string
  name: string
  password: string
  open_id?: string
  match: 'ok' | 'ambiguous' | 'missing'
}

const DEFAULT_PASSWORD = '12345678'

function matchPerson(name: string, people: MemberAccountPerson[]): { match: BulkRow['match']; open_id?: string } {
  const candidates = people.filter((p) => p.name && p.name.trim() === name && !p.bound_username)
  if (candidates.length === 1) return { match: 'ok', open_id: candidates[0].open_id }
  if (candidates.length > 1) return { match: 'ambiguous' }
  return { match: 'missing' }
}

function parseBulkText(text: string): { rows: Omit<BulkRow, 'match' | 'open_id'>[]; badLines: string[] } {
  const rows: Omit<BulkRow, 'match' | 'open_id'>[] = []
  const badLines: string[] = []
  text.split(/\r?\n/).forEach((line, idx) => {
    const raw = line.trim()
    if (!raw) return
    const cols = raw.split(/[\t,，、]/).map((col) => col.trim()).filter(Boolean)
    if (cols.length < 2) {
      badLines.push(`第 ${idx + 1} 行无法解析（需要「学号 姓名」或「学号,姓名」）：${raw}`)
      return
    }
    const [username, name, password] = cols
    rows.push({ key: idx, username, name, password: password || DEFAULT_PASSWORD })
  })
  return { rows, badLines }
}

export default function AccountsPage() {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const [createOpen, setCreateOpen] = useState(false)
  const [bulkOpen, setBulkOpen] = useState(false)
  const [resetTarget, setResetTarget] = useState<MemberAccount | null>(null)
  const [editTarget, setEditTarget] = useState<MemberAccount | null>(null)
  const [createForm] = Form.useForm<CreateValues>()
  const [resetForm] = Form.useForm<{ new_password: string }>()
  const [editForm] = Form.useForm<EditValues>()

  const accountsQuery = useQuery({
    queryKey: ['member-accounts'],
    queryFn: ({ signal }) => api<{ items: MemberAccount[]; total: number }>('/api/admin/member-accounts', { signal }),
  })
  const peopleQuery = useQuery({
    queryKey: ['member-account-people'],
    queryFn: ({ signal }) => api<{ items: MemberAccountPerson[]; total: number }>('/api/admin/member-accounts/people', { signal }),
    enabled: createOpen || editTarget !== null || bulkOpen,
  })

  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ['member-accounts'] })
    queryClient.invalidateQueries({ queryKey: ['member-account-people'] })
  }

  const create = useMutation({
    mutationFn: (values: CreateValues) =>
      api('/api/admin/member-accounts', { method: 'POST', body: JSON.stringify(values) }),
    onSuccess: () => {
      message.success('账号已创建')
      setCreateOpen(false)
      createForm.resetFields()
      invalidate()
    },
    onError: (error: Error) => message.error(error.message),
  })

  const toggle = useMutation({
    mutationFn: (account: MemberAccount) =>
      api(`/api/admin/member-accounts/${account.id}`, {
        method: 'PATCH',
        body: JSON.stringify({ enabled: !account.enabled }),
      }),
    onSuccess: (_data, account) => {
      message.success(account.enabled ? '账号已禁用，登录会话已失效' : '账号已启用')
      invalidate()
    },
    onError: (error: Error) => message.error(error.message),
  })

  const update = useMutation({
    mutationFn: ({ id, values }: { id: number; values: EditValues }) =>
      api(`/api/admin/member-accounts/${id}`, { method: 'PATCH', body: JSON.stringify(values) }),
    onSuccess: (_data, { id }) => {
      message.success('账号信息已更新')
      setEditTarget((current) => isSameSelectedId(current, id) ? null : current)
      invalidate()
    },
    onError: (error: Error) => message.error(error.message),
  })

  const remove = useMutation({
    mutationFn: (account: MemberAccount) =>
      api(`/api/admin/member-accounts/${account.id}`, { method: 'DELETE' }),
    onSuccess: (_data, account) => {
      message.success(`账号 ${account.username} 已删除`)
      setEditTarget((current) => isSameSelectedId(current, account.id) ? null : current)
      setResetTarget((current) => isSameSelectedId(current, account.id) ? null : current)
      invalidate()
    },
    onError: (error: Error) => message.error(error.message),
  })

  const reset = useMutation({
    mutationFn: ({ id, new_password }: { id: number; new_password: string }) =>
      api(`/api/admin/member-accounts/${id}/reset-password`, {
        method: 'POST',
        body: JSON.stringify({ new_password }),
      }),
    onSuccess: (_data, { id }) => {
      message.success('密码已重置，旧会话已失效')
      resetForm.resetFields()
      setResetTarget((current) => isSameSelectedId(current, id) ? null : current)
    },
    onError: (error: Error) => message.error(error.message),
  })

  const openCreateModal = () => {
    if (create.isPending) return
    createForm.resetFields()
    setCreateOpen(true)
  }
  const closeCreateModal = () => {
    if (create.isPending) return
    setCreateOpen(false)
    createForm.resetFields()
  }
  const openEditModal = (record: MemberAccount) => {
    if (update.isPending) return
    setEditTarget(record)
    editForm.resetFields()
    editForm.setFieldsValue(buildAccountEditInitialValues(record))
  }
  const closeEditModal = () => {
    if (update.isPending) return
    setEditTarget(null)
    editForm.resetFields()
  }
  const openResetModal = (record: MemberAccount) => {
    if (reset.isPending) return
    resetForm.resetFields()
    setResetTarget(record)
  }
  const closeResetModal = () => {
    if (reset.isPending) return
    setResetTarget(null)
    resetForm.resetFields()
  }

  const columns = [
    { title: '学号', dataIndex: 'username', key: 'username' },
    {
      title: '姓名',
      key: 'name',
      render: (_: unknown, record: MemberAccount) => record.display_name || record.member_name || '-',
    },
    {
      title: '所在群',
      key: 'chats',
      render: (_: unknown, record: MemberAccount) =>
        record.chats.length === 0
          ? <Typography.Text type="secondary">未入群</Typography.Text>
          : record.chats.map((chat) => <Tag key={chat.chat_id}>{chat.chat_name ?? chat.chat_id}</Tag>),
    },
    {
      title: 'open_id',
      dataIndex: 'open_id',
      key: 'open_id',
      render: (value: string) => <Typography.Text code copyable>{value}</Typography.Text>,
    },
    {
      title: '状态',
      key: 'enabled',
      render: (_: unknown, record: MemberAccount) =>
        record.enabled ? <Tag color="success">启用</Tag> : <Tag>停用</Tag>,
    },
    {
      title: '最后登录',
      dataIndex: 'last_login_at',
      key: 'last_login_at',
      render: (value: string | null) => (value ? new Date(value).toLocaleString('zh-CN') : '从未登录'),
    },
    {
      title: '操作',
      key: 'actions',
      render: (_: unknown, record: MemberAccount) => (
        <Space>
          <Button
            size="small"
            icon={<EditOutlined />}
            onClick={() => openEditModal(record)}
          >编辑</Button>
          <Button size="small" icon={<KeyOutlined />} onClick={() => openResetModal(record)}>重置密码</Button>
          <Popconfirm
            title={record.enabled ? '禁用后该组员将立即无法登录，确认？' : '确认启用该账号？'}
            onConfirm={() => toggle.mutate(record)}
          >
            <Button size="small" danger={record.enabled}>{record.enabled ? '禁用' : '启用'}</Button>
          </Popconfirm>
          <Popconfirm
            title={`删除账号 ${record.username}？该组员将无法再登录门户，历史推送与反馈数据不受影响。`}
            okText="删除"
            okButtonProps={{ danger: true }}
            onConfirm={() => remove.mutate(record)}
          >
            <Button size="small" danger icon={<DeleteOutlined />}>删除</Button>
          </Popconfirm>
        </Space>
      ),
    },
  ]

  return (
    <div>
      <PageTitle
        title="组员账号"
        description="预分配组员门户登录账号（学号 + 初始密码），通过飞书 open_id 绑定到人"
        extra={
          <Space wrap>
            <RefreshButton onClick={() => accountsQuery.refetch()} loading={accountsQuery.isFetching} />
            <Button icon={<FileAddOutlined />} onClick={() => setBulkOpen(true)}>批量创建</Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={openCreateModal}>创建账号</Button>
          </Space>
        }
      />
      {accountsQuery.isError ? (
        <Alert type="error" showIcon message="加载账号列表失败" description={(accountsQuery.error as Error).message} />
      ) : (
        <Table
          rowKey="id"
          loading={accountsQuery.isPending}
          dataSource={accountsQuery.data?.items ?? []}
          columns={columns}
          scroll={{ x: 'max-content' }}
          pagination={{ showTotal: (total) => `共 ${total} 个账号` }}
        />
      )}
      <Modal
        title="创建组员账号"
        open={createOpen}
        closable={!create.isPending}
        maskClosable={!create.isPending}
        keyboard={!create.isPending}
        cancelButtonProps={{ disabled: create.isPending }}
        onCancel={closeCreateModal}
        okText="创建"
        confirmLoading={create.isPending}
        onOk={() => createForm.submit()}
      >
        <Form form={createForm} layout="vertical" disabled={create.isPending} onFinish={(values) => { if (!create.isPending) create.mutate(values) }}>
          <Form.Item name="username" label="学号（用户名）" rules={[{ required: true, message: '请输入学号' }]}>
            <Input placeholder="例如 20230001" autoComplete="off" />
          </Form.Item>
          <Form.Item
            name="password"
            label="初始密码"
            initialValue={DEFAULT_PASSWORD}
            rules={[{ required: true, message: '请输入初始密码' }, { min: 8, message: '密码至少 8 个字符' }]}
            extra={`默认密码 ${DEFAULT_PASSWORD}，可修改；请提醒组员登录后自行改密`}
          >
            <Input.Password autoComplete="new-password" />
          </Form.Item>
          <Form.Item
            name="open_id"
            label="绑定人员"
            rules={[{ required: true, message: '请选择要绑定的组员' }]}
            extra="从已入群的成员中选择；已有账号的成员会标注学号"
          >
            <Select
              showSearch
              loading={peopleQuery.isFetching}
              placeholder="搜索姓名或 open_id"
              optionFilterProp="label"
              options={(peopleQuery.data?.items ?? []).map((person) => ({
                value: person.open_id,
                label: `${person.name ?? person.open_id} · ${person.chats.map((chat) => chat.chat_name ?? chat.chat_id).join(' / ')}${person.bound_username ? `（已绑定 ${person.bound_username}）` : ''}`,
                disabled: Boolean(person.bound_username),
              }))}
            />
          </Form.Item>
          <Form.Item name="display_name" label="显示姓名（可选）">
            <Input placeholder="留空则使用群成员姓名" />
          </Form.Item>
        </Form>
      </Modal>
      <Modal
        title={editTarget ? `编辑账号：${editTarget.username}` : '编辑账号'}
        open={editTarget !== null}
        closable={!update.isPending}
        maskClosable={!update.isPending}
        keyboard={!update.isPending}
        cancelButtonProps={{ disabled: update.isPending }}
        onCancel={closeEditModal}
        okText="保存"
        confirmLoading={update.isPending}
        onOk={() => editForm.submit()}
      >
        <Form
          form={editForm}
          layout="vertical"
          disabled={update.isPending}
          onFinish={(values) => {
            if (!update.isPending && editTarget) {
              update.mutate({ id: editTarget.id, values: { ...values, display_name: values.display_name ?? '' } })
            }
          }}
        >
          <Form.Item
            name="username"
            label="学号（用户名）"
            rules={[{ required: true, message: '请输入学号' }]}
            extra="修改后该组员需使用新学号登录"
          >
            <Input autoComplete="off" />
          </Form.Item>
          <Form.Item
            name="open_id"
            label="绑定人员"
            rules={[{ required: true, message: '请选择要绑定的组员' }]}
            extra="改绑后门户将聚合新绑定人员的推送与画像"
          >
            <Select
              showSearch
              loading={peopleQuery.isFetching}
              placeholder="搜索姓名或 open_id"
              optionFilterProp="label"
              options={(() => {
                const people = peopleQuery.data?.items ?? []
                const options = people.map((person) => ({
                  value: person.open_id,
                  label: `${person.name ?? person.open_id} · ${person.chats.map((chat) => chat.chat_name ?? chat.chat_id).join(' / ')}${person.bound_username && person.bound_username !== editTarget?.username ? `（已绑定 ${person.bound_username}）` : ''}`,
                  disabled: Boolean(person.bound_username && person.bound_username !== editTarget?.username),
                }))
                if (editTarget && !people.some((person) => person.open_id === editTarget.open_id)) {
                  options.unshift({ value: editTarget.open_id, label: `${editTarget.member_name ?? editTarget.open_id}（当前绑定，未在任何群）`, disabled: false })
                }
                return options
              })()}
            />
          </Form.Item>
          <Form.Item name="display_name" label="显示姓名（可选）">
            <Input placeholder="留空则使用群成员姓名" />
          </Form.Item>
        </Form>
      </Modal>
      <Modal
        title={resetTarget ? `重置密码：${resetTarget.username}` : '重置密码'}
        open={resetTarget !== null}
        closable={!reset.isPending}
        maskClosable={!reset.isPending}
        keyboard={!reset.isPending}
        cancelButtonProps={{ disabled: reset.isPending }}
        onCancel={closeResetModal}
        okText="重置"
        confirmLoading={reset.isPending}
        onOk={() => resetForm.submit()}
      >
        <Typography.Paragraph type="secondary">重置后该组员的旧登录会话立即失效，请将新密码告知本人。</Typography.Paragraph>
        <Form
          form={resetForm}
          layout="vertical"
          disabled={reset.isPending}
          onFinish={({ new_password }) => {
            if (!reset.isPending && resetTarget) {
              reset.mutate({ id: resetTarget.id, new_password })
            }
          }}
        >
          <Form.Item
            name="new_password"
            label="新密码"
            rules={[{ required: true, message: '请输入新密码' }, { min: 8, message: '密码至少 8 个字符' }]}
          >
            <Input.Password autoComplete="new-password" />
          </Form.Item>
        </Form>
      </Modal>
      <BulkCreateModal
        open={bulkOpen}
        people={peopleQuery.data?.items ?? []}
        onClose={() => setBulkOpen(false)}
        onDone={invalidate}
      />
    </div>
  )
}

function BulkCreateModal({
  open,
  people,
  onClose,
  onDone,
}: {
  open: boolean
  people: MemberAccountPerson[]
  onClose: () => void
  onDone: () => void
}) {
  const { message } = App.useApp()
  const [text, setText] = useState('')
  const [rows, setRows] = useState<BulkRow[]>([])
  const [badLines, setBadLines] = useState<string[]>([])
  const [note, setNote] = useState('')
  const [result, setResult] = useState<MemberAccountBulkResult | null>(null)

  const reset = () => {
    setText('')
    setRows([])
    setBadLines([])
    setNote('')
    setResult(null)
  }

  const doParse = () => {
    const { rows: parsed, badLines: bad } = parseBulkText(text)
    setRows(parsed.map((row) => {
      const { match, open_id } = matchPerson(row.name, people)
      return { ...row, match, open_id }
    }))
    setBadLines(bad)
    setNote(bad.length ? `已解析 ${parsed.length} 行，${bad.length} 行无法解析见下。` : `已解析 ${parsed.length} 行。`)
  }

  const setRow = (key: number, updater: (row: BulkRow) => BulkRow) =>
    setRows((prev) => prev.map((row) => (row.key === key ? updater(row) : row)))

  const renameRow = (key: number, name: string) => setRow(key, (row) => {
    const { match, open_id } = matchPerson(name, people)
    return { ...row, name, match, open_id }
  })

  const submit = useMutation({
    mutationFn: (items: { username: string; password: string; open_id: string; display_name?: string }[]) =>
      api<MemberAccountBulkResult>('/api/admin/member-accounts/bulk', {
        method: 'POST',
        body: JSON.stringify({ items }),
      }),
    onSuccess: (data) => {
      setResult(data)
      onDone()
    },
    onError: (error: Error) => message.error(error.message),
  })

  const doSubmit = () => {
    const invalid = rows.filter((row) => !row.username.trim())
    if (invalid.length) {
      message.warning(`有 ${invalid.length} 行学号为空，请补全后再提交`)
      return
    }
    const unbound = rows.filter((row) => !row.open_id)
    if (unbound.length) {
      message.warning(`有 ${unbound.length} 行未选择绑定人（未匹配到群成员），请手动选择后再提交`)
      return
    }
    submit.mutate(
      rows.map((row) => ({
        username: row.username.trim(),
        password: row.password,
        open_id: row.open_id!,
        display_name: row.name.trim() || undefined,
      })),
    )
  }

  const closeAll = () => {
    reset()
    onClose()
  }

  return (
    <Modal
      title="批量创建组员账号"
      open={open}
      onCancel={closeAll}
      width={860}
      footer={
        result !== null ? [
          <Button key="again" onClick={reset}>再创建一批</Button>,
          <Button key="close" type="primary" onClick={closeAll}>关闭</Button>,
        ]
        : rows.length > 0 ? [
          <Button key="reparse" onClick={reset}>重新粘贴</Button>,
          <Button key="cancel" onClick={closeAll}>取消</Button>,
          <Button key="submit" type="primary" loading={submit.isPending} onClick={doSubmit}>确认创建（{rows.length} 条）</Button>,
        ] : [
          <Button key="cancel2" onClick={closeAll}>取消</Button>,
          <Button key="parse" type="primary" disabled={!text.trim()} onClick={doParse}>解析</Button>,
        ]
      }
    >
      {result !== null ? (
        <>
          <Alert
            type={result.failed > 0 ? 'warning' : 'success'}
            showIcon
            message={`成功创建 ${result.created} 个，失败 ${result.failed} 个`}
          />
          {result.failed > 0 && (
            <div style={{ marginTop: 12 }}>
              {result.results.filter((entry) => entry.status !== 'created').map((entry) => (
                <Typography.Paragraph key={entry.username}>
                  <Typography.Text strong>{entry.username}</Typography.Text> — {entry.detail || entry.status}
                </Typography.Paragraph>
              ))}
            </div>
          )}
          {result.failed > 0 && (
            <Typography.Paragraph type="secondary" style={{ marginTop: 8 }}>
              失败的行多为学号已存在或成员已被其他账号绑定；可点「再创建一批」调整后重试。
            </Typography.Paragraph>
          )}
        </>
      ) : rows.length === 0 ? (
        <>
          <Typography.Paragraph type="secondary">
            每行一个账号：粘贴「学号 姓名」或「学号,姓名」，第三列可选密码（留空默认 {DEFAULT_PASSWORD}）。
            系统会按姓名自动匹配群成员并绑定。
          </Typography.Paragraph>
          <Input.TextArea
            value={text}
            onChange={(e) => setText(e.target.value)}
            rows={12}
            placeholder={'例如：\n26171111467  周垚\n26171214114  李晓栋'}
            autoComplete="off"
          />
          {note && <Alert className="bulk-note" type="warning" showIcon message={note} description={badLines.length ? badLines.map((line, i) => <div key={i}>{line}</div>) : undefined} />}
        </>
      ) : (
        <>
          {badLines.length > 0 && (
            <Alert className="bulk-note" type="warning" showIcon style={{ marginBottom: 12 }}
              message={`${badLines.length} 行无法解析，已忽略`}
              description={badLines.map((line, i) => <div key={i}>{line}</div>)} />
          )}
          <Table<BulkRow>
            rowKey="key"
            size="small"
            pagination={false}
            dataSource={rows}
            scroll={{ y: 420 }}
            columns={[
              {
                title: '学号', dataIndex: 'username', width: 160,
                render: (value: string, row) => (
                  <Input value={value} onChange={(e) => setRow(row.key, (r) => ({ ...r, username: e.target.value }))} size="small" />
                ),
              },
              {
                title: '姓名', dataIndex: 'name', width: 130,
                render: (value: string, row) => (
                  <Input value={value} onChange={(e) => renameRow(row.key, e.target.value)} size="small" />
                ),
              },
              {
                title: '绑定人', key: 'open_id', width: 260,
                render: (_: unknown, row) => (
                  <Select
                    showSearch
                    size="small"
                    value={row.open_id}
                    style={{ width: '100%' }}
                    placeholder="选择绑定成员"
                    optionFilterProp="label"
                    options={people.map((person) => ({
                      value: person.open_id,
                      label: `${person.name ?? person.open_id} · ${person.chats.map((chat) => chat.chat_name ?? chat.chat_id).join(' / ')}${person.bound_username ? `（已绑定 ${person.bound_username}）` : ''}`,
                      disabled: Boolean(person.bound_username),
                    }))}
                    onChange={(value) => setRow(row.key, (r) => ({ ...r, open_id: value, match: 'ok' }))}
                  />
                ),
              },
              {
                title: '状态', key: 'match', width: 130,
                render: (_: unknown, row) => row.open_id
                  ? <Tag color="success">已匹配</Tag>
                  : row.match === 'ambiguous'
                    ? <Tag color="orange">重名，请选择</Tag>
                    : <Tag color="red">未匹配，请选择</Tag>,
              },
              {
                title: '初始密码', dataIndex: 'password', width: 140,
                render: (value: string, row) => (
                  <Input.Password size="small" value={value} onChange={(e) => setRow(row.key, (r) => ({ ...r, password: e.target.value }))} />
                ),
              },
              {
                title: '操作', key: 'actions', width: 60,
                render: (_: unknown, row) => (
                  <Button size="small" danger icon={<DeleteOutlined />} onClick={() => setRows((prev) => prev.filter((r) => r.key !== row.key))} />
                ),
              },
            ]}
          />
          <Typography.Paragraph type="secondary" style={{ marginTop: 8 }}>
            未匹配的行可在「绑定人」中手动选择；已绑定其他账号的成员会在下拉里标出并禁选。
          </Typography.Paragraph>
        </>
      )}
    </Modal>
  )
}
