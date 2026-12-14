import { useEffect, useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Avatar, Button, Dropdown, Form, Input, Layout, Menu, Modal, Space, Typography, App } from 'antd'
import {
  AlertOutlined,
  ApartmentOutlined,
  ApiOutlined,
  AuditOutlined,
  BookOutlined,
  ClusterOutlined,
  MacCommandOutlined,
  CommentOutlined,
  CustomerServiceOutlined,
  DashboardOutlined,
  DeploymentUnitOutlined,
  ExperimentOutlined,
  IdcardOutlined,
  LogoutOutlined,
  LockOutlined,
  MenuFoldOutlined,
  MenuUnfoldOutlined,
  FireOutlined,
  NotificationOutlined,
  RadarChartOutlined,
  ReadOutlined,
  SendOutlined,
  SearchOutlined,
  TeamOutlined,
  LikeOutlined,
  UserOutlined,
} from '@ant-design/icons'
import { Outlet, useLocation, useNavigate } from 'react-router-dom'
import { api } from '../api'
import { clearSessionCache } from '../sessionCache'
import type { SupportMeta } from '../supportTypes'

const entries = [
  ['/dashboard', '总览', <DashboardOutlined />],
  ['/chats', '飞书群', <ClusterOutlined />],
  ['/members', '成员画像', <TeamOutlined />],
  ['/profile-checks', '完整性检查', <AuditOutlined />],
  ['/accounts', '组员账号', <IdcardOutlined />],
  ['/papers', '论文库', <BookOutlined />],
  ['/paper-discovery', '论文发现与评审', <SearchOutlined />],
  ['/lab-directions', '课题组方向', <ApartmentOutlined />],
  ['/news-feeds', '资讯源', <NotificationOutlined />],
  ['/hot', '热点榜', <FireOutlined />],
  ['/matches', '匹配结果', <DeploymentUnitOutlined />],
  ['/recommendations', '成员推荐', <ReadOutlined />],
  ['/feedback', '反馈统计', <LikeOutlined />],
  ['/support', '反馈工单', <CustomerServiceOutlined />],
  ['/follow-reviews', '关注审核', <AuditOutlined />],
  ['/comments', '历史点评', <CommentOutlined />],
  ['/supervisor', '导师看板', <RadarChartOutlined />],
  ['/topics', '主题查找', <SearchOutlined />],
  ['/alerts', '告警中心', <AlertOutlined />],
  ['/pushes', '推送记录', <SendOutlined />],
  ['/jobs', '任务中心', <ExperimentOutlined />],
  ['/commands', '命令日志', <MacCommandOutlined />],
  ['/audits', '操作审计', <AuditOutlined />],
  ['/system', '系统状态', <ApiOutlined />],
] as const

export default function Shell({ username }: { username: string }) {
  const { message } = App.useApp()
  const [collapsed, setCollapsed] = useState(() => window.matchMedia('(max-width: 991px)').matches)
  const [passwordOpen, setPasswordOpen] = useState(false)
  const [passwordForm] = Form.useForm<{ current_password: string; new_password: string; confirm_password: string }>()
  const location = useLocation()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const support = useQuery({ queryKey: ['support-meta', false], queryFn: () => api<SupportMeta>('/api/admin/support/meta'), retry: false })
  const logout = useMutation({
    mutationFn: () => api<void>('/api/admin/auth/logout', { method: 'POST' }),
    onSettled: () => {
      void clearSessionCache(queryClient)
      navigate('/login', { replace: true })
    },
  })
  const changePassword = useMutation({
    mutationFn: (values: { current_password: string; new_password: string }) =>
      api('/api/admin/auth/change-password', { method: 'POST', body: JSON.stringify(values) }),
    onSuccess: () => {
      message.success('密码已更新，当前会话已刷新')
      setPasswordOpen(false)
      passwordForm.resetFields()
    },
    onError: (error: Error) => message.error(error.message),
  })

  useEffect(() => {
    const media = window.matchMedia('(max-width: 991px)')
    const collapseOnNarrowScreen = (event: MediaQueryListEvent) => {
      if (event.matches) setCollapsed(true)
    }
    media.addEventListener('change', collapseOnNarrowScreen)
    return () => media.removeEventListener('change', collapseOnNarrowScreen)
  }, [])

  const current = entries.filter(([path]) => path !== '/support' || support.data?.enabled).find(([path]) => location.pathname.startsWith(path))
  const items = useMemo(
    () => entries.filter(([path]) => path !== '/support' || support.data?.enabled).map(([key, label, icon]) => ({ key, label, icon })),
    [support.data?.enabled],
  )

  return (
    <Layout className="app-shell">
      <Layout.Sider width={232} collapsedWidth={72} collapsed={collapsed} className="instrument-rail">
        <div className="brand-lockup">
          <div className="brand-mark"><RadarChartOutlined /></div>
          {!collapsed && (
            <div>
              <div className="brand-name">PersonaRadar</div>
              <div className="brand-sub">RESEARCH OPS</div>
            </div>
          )}
        </div>
        <Menu
          theme="dark"
          mode="inline"
          selectedKeys={[current?.[0] ?? '/dashboard']}
          items={items}
          onClick={({ key }) => navigate(key)}
        />
        {!collapsed && (
          <div className="rail-status">
            <span className="pulse-dot" />
            <div><b>内网控制台</b><span>受保护连接</span></div>
          </div>
        )}
      </Layout.Sider>
      <Layout>
        <Layout.Header className="topbar">
          <Space size={12}>
            <Button
              type="text"
              icon={collapsed ? <MenuUnfoldOutlined /> : <MenuFoldOutlined />}
              onClick={() => setCollapsed((value) => !value)}
              title={collapsed ? '展开导航' : '收起导航'}
            />
            <div className="route-heading">
              <Typography.Text strong>{current?.[1] ?? '管理控制台'}</Typography.Text>
              <span> / RESEARCH RADAR</span>
            </div>
          </Space>
          <Dropdown
            menu={{
              items: [
                { key: 'account', label: username, icon: <UserOutlined />, disabled: true },
                { type: 'divider' },
                { key: 'password', label: '修改密码', icon: <LockOutlined /> },
                { key: 'logout', label: '退出登录', icon: <LogoutOutlined />, danger: true },
              ],
              onClick: ({ key }) => {
                if (key === 'logout') logout.mutate()
                if (key === 'password') setPasswordOpen(true)
              },
            }}
          >
            <Button type="text" className="account-button">
              <Avatar size={28} icon={<UserOutlined />} />
              <span>{username}</span>
            </Button>
          </Dropdown>
        </Layout.Header>
        <Layout.Content className="workspace">
          <Outlet />
        </Layout.Content>
      </Layout>
      <Modal
        title="修改管理员密码"
        open={passwordOpen}
        onCancel={() => setPasswordOpen(false)}
        okText="更新密码"
        confirmLoading={changePassword.isPending}
        onOk={() => passwordForm.submit()}
      >
        <Form
          form={passwordForm}
          layout="vertical"
          onFinish={({ current_password, new_password }) => changePassword.mutate({ current_password, new_password })}
        >
          <Form.Item name="current_password" label="当前密码" rules={[{ required: true }]}><Input.Password autoComplete="current-password" /></Form.Item>
          <Form.Item name="new_password" label="新密码" rules={[{ required: true }, { min: 12, message: '新密码至少 12 个字符' }]}><Input.Password autoComplete="new-password" /></Form.Item>
          <Form.Item name="confirm_password" label="确认新密码" dependencies={['new_password']} rules={[{ required: true }, ({ getFieldValue }) => ({ validator(_, value) { return !value || getFieldValue('new_password') === value ? Promise.resolve() : Promise.reject(new Error('两次输入的密码不一致')) } })]}><Input.Password autoComplete="new-password" /></Form.Item>
        </Form>
      </Modal>
    </Layout>
  )
}
