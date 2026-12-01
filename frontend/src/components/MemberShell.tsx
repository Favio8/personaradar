import { useEffect, useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Avatar, Button, Drawer, Dropdown, Form, Grid, Input, Layout, Menu, Modal, Space, Typography, App } from 'antd'
import {
  ApartmentOutlined,
  BookOutlined,
  CommentOutlined,
  CustomerServiceOutlined,
  DashboardOutlined,
  ExperimentOutlined,
  LockOutlined,
  LogoutOutlined,
  MenuFoldOutlined,
  MenuUnfoldOutlined,
  FireOutlined,
  NotificationOutlined,
  RadarChartOutlined,
  ReadOutlined,
  SearchOutlined,
  UserOutlined,
} from '@ant-design/icons'
import { Link, NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom'
import { api } from '../api'
import { guardedProfileNavigation } from './profileNavigation'
import type { PortalMe } from '../types'
import type { SupportMeta } from '../supportTypes'
import { supportCreateLink } from '../supportTypes'
import './SingleUserShell.css'

export function SingleUserShell({ embeddingAvailable }: { embeddingAvailable: boolean }) {
  return (
    <div className="radar-shell">
      <aside className="radar-sidebar">
        <Link to="/" className="radar-brand">
          <span className="radar-mark"><RadarChartOutlined /></span>
          <span>PersonaRadar</span>
        </Link>
        <nav aria-label="个人科研工作台">
          <NavLink to="/" end><BookOutlined />每日情报流</NavLink>
          <NavLink to="/profile"><ExperimentOutlined />动态科研画像</NavLink>
          <NavLink to="/search"><SearchOutlined />主题检索与探索</NavLink>
        </nav>
      </aside>
      <div className="radar-body">
        <main className="radar-workspace"><Outlet context={embeddingAvailable} /></main>
        <footer className="radar-footer">PersonaRadar</footer>
      </div>
    </div>
  )
}

const entries = [
  ['/portal', '概览', <DashboardOutlined />],
  ['/portal/papers', '历史论文', <BookOutlined />],
  ['/portal/bookmarks', '收藏与反馈', <ReadOutlined />],
  ['/portal/paper-discovery', '论文发现与经典', <SearchOutlined />],
  ['/portal/lab-directions', '课题组方向', <ApartmentOutlined />],
  ['/portal/news', '历史资讯', <NotificationOutlined />],
  ['/portal/hot', '热点榜', <FireOutlined />],
  ['/portal/topics', '主题查找', <SearchOutlined />],
  ['/portal/comments', '历史点评', <CommentOutlined />],
  ['/portal/profile', '我的画像', <ExperimentOutlined />],
  ['/portal/support', '问题与建议', <CustomerServiceOutlined />],
] as const

export default function MemberShell({ me }: { me: PortalMe }) {
  const { message } = App.useApp()
  const [collapsed, setCollapsed] = useState(() => window.matchMedia('(max-width: 991px)').matches)
  const screens = Grid.useBreakpoint()
  const mobile = !screens.md
  const [navigationOpen, setNavigationOpen] = useState(false)
  const [passwordOpen, setPasswordOpen] = useState(false)
  const [passwordForm] = Form.useForm<{ current_password: string; new_password: string; confirm_password: string }>()
  const location = useLocation()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const support = useQuery({ queryKey: ['support-meta', true], queryFn: () => api<SupportMeta>('/api/member/support/meta'), retry: false })
  const visibleEntries = entries.filter(([path]) => path !== '/portal/support' || support.data?.enabled)
  const displayName = me.display_name || me.username
  const logout = useMutation({
    mutationFn: () => api<void>('/api/member/auth/logout', { method: 'POST' }),
    onSettled: () => {
      queryClient.clear()
      navigate('/portal/login', { replace: true })
    },
  })
  const changePassword = useMutation({
    mutationFn: (values: { current_password: string; new_password: string }) =>
      api('/api/member/auth/change-password', { method: 'POST', body: JSON.stringify(values) }),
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

  const current =
    [...visibleEntries].sort((a, b) => b[0].length - a[0].length).find(([path]) => location.pathname.startsWith(path)) ??
    entries[0]
  const items = useMemo(
    () => entries.filter(([path]) => path !== '/portal/support' || support.data?.enabled).map(([key, label, icon]) => ({ key, label, icon })),
    [support.data?.enabled],
  )

  return (
    <Layout className="app-shell">
      {!mobile && <Layout.Sider width={232} collapsedWidth={72} collapsed={collapsed} className="instrument-rail">
        <div className="brand-lockup">
          <div className="brand-mark"><RadarChartOutlined /></div>
          {!collapsed && (
            <div>
              <div className="brand-name">PersonaRadar</div>
              <div className="brand-sub">MEMBER PORTAL</div>
            </div>
          )}
        </div>
        <Menu
          theme="dark"
          mode="inline"
          selectedKeys={[current[0]]}
          items={items}
          onClick={({ key }) => navigate(key)}
        />
        {!collapsed && (
          <div className="rail-status">
            <span className="pulse-dot" />
            <div><b>组员门户</b><span>个人历史推送</span></div>
          </div>
        )}
      </Layout.Sider>}
      <Drawer title="组员门户" open={navigationOpen} onClose={() => setNavigationOpen(false)} placement="left" width={260} className="member-mobile-drawer">
        <Menu theme="dark" mode="inline" selectedKeys={[current[0]]} items={items} onClick={({ key }) => { setNavigationOpen(false); navigate(key) }} />
      </Drawer>
      <Layout>
        <Layout.Header className="topbar">
          <Space size={12}>
            <Button
              type="text"
              icon={collapsed ? <MenuUnfoldOutlined /> : <MenuFoldOutlined />}
              aria-label={mobile ? '打开导航' : collapsed ? '展开导航' : '收起导航'}
              onClick={() => mobile ? setNavigationOpen(true) : setCollapsed((value) => !value)}
              title={collapsed ? '展开导航' : '收起导航'}
            />
            <div className="route-heading">
              <Typography.Text strong>{current[1]}</Typography.Text>
              <span> / MEMBER PORTAL</span>
            </div>
          </Space>
          <Space size={8}>
          {support.data?.enabled && <Button type="text" icon={<CustomerServiceOutlined />} onClick={() => guardedProfileNavigation(() => navigate(supportCreateLink(location.pathname, location.search)))}>反馈</Button>}
          {me.single_user_mode ? (
            <Space className="account-button">
              <Avatar size={28} icon={<UserOutlined />} />
              <span>{displayName}</span>
            </Space>
          ) : <Dropdown
            menu={{
              items: [
                { key: 'account', label: `${displayName}（${me.username}）`, icon: <UserOutlined />, disabled: true },
                { type: 'divider' },
                { key: 'password', label: '修改密码', icon: <LockOutlined /> },
                { key: 'logout', label: '退出登录', icon: <LogoutOutlined />, danger: true },
              ],
              onClick: ({ key }) => {
                if (key === 'logout') guardedProfileNavigation(() => logout.mutate())
                if (key === 'password') setPasswordOpen(true)
              },
            }}
          >
            <Button type="text" className="account-button">
              <Avatar size={28} icon={<UserOutlined />} />
              <span>{displayName}</span>
            </Button>
          </Dropdown>}
          </Space>
        </Layout.Header>
        <Layout.Content className="workspace">
          <Outlet />
        </Layout.Content>
      </Layout>
      <Modal
        title="修改密码"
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
          <Form.Item name="new_password" label="新密码" rules={[{ required: true }, { min: 8, message: '新密码至少 8 个字符' }]}><Input.Password autoComplete="new-password" /></Form.Item>
          <Form.Item name="confirm_password" label="确认新密码" dependencies={['new_password']} rules={[{ required: true }, ({ getFieldValue }) => ({ validator(_, value) { return !value || getFieldValue('new_password') === value ? Promise.resolve() : Promise.reject(new Error('两次输入的密码不一致')) } })]}><Input.Password autoComplete="new-password" /></Form.Item>
        </Form>
      </Modal>
    </Layout>
  )
}
