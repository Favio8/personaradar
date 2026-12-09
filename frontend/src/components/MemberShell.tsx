import { type ReactNode, useEffect, useMemo, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Avatar, Button, ConfigProvider, Drawer, Dropdown, Form, Grid, Input, Layout, Menu, Modal, Space, Typography, App } from 'antd'
import {
  ApartmentOutlined,
  ClockCircleOutlined,
  ProfileOutlined,
  UnorderedListOutlined,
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
  SettingOutlined,
  UserOutlined,
} from '@ant-design/icons'
import { Link, NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom'
import { api } from '../api'
import { isManagedWorkspace } from '../desktopBridge'
import { deliveryKey, type DeliveryStatus } from './deliveryHelpers'
import { useAppearance } from './appearance'
import InkSealMark from './BrandMark'
import { useModelReadiness } from './modelReadiness'
import { guardedProfileNavigation } from './profileNavigation'
import type { PortalMe } from '../types'
import type { SupportMeta } from '../supportTypes'
import { supportCreateLink } from '../supportTypes'
import './SingleUserShell.css'

/** Sidebar for the compact feed layouts: today, history and news, then the research tools. */
function CompactNav({ feedTab, home }: { feedTab: string | null; home: boolean }) {
  const managed = isManagedWorkspace()
  const prefs = useQuery({ queryKey: deliveryKey, enabled: managed,
    queryFn: () => api<DeliveryStatus>('/api/member/radar/delivery'), retry: false, refetchInterval: 30_000 })
  const days = prefs.data?.preferences?.paper_history_days ?? 7
  const papers = useQuery({
    queryKey: ['portal-recommendations', 'badge', days], enabled: managed && !prefs.isPending,
    queryFn: () => api<{ total: number }>(`/api/member/recommendations?status=pushed&read_state=unread${days ? `&recent_days=${days}` : ''}&page=1&page_size=1`),
    refetchInterval: 60_000,
  })
  const news = useQuery({
    queryKey: ['subscription-news', 'badge'], enabled: managed,
    queryFn: () => api<{ items: unknown[]; has_more: boolean }>('/api/member/radar/delivery/news?view=unread&page=1'),
    refetchInterval: 60_000,
  })
  const paperCount = papers.data?.total ?? 0
  const newsCount = news.data?.items.length ?? 0
  const current = (tab: string | null) => home && feedTab === tab ? 'page' as const : undefined
  return <nav aria-label="个人科研工作台" className="radar-nav-compact">
    <Link to="/" aria-current={current(null)} title="今日推送" aria-label="今日推送"><UnorderedListOutlined /><span className="radar-nav-text">今日推送</span>
      {paperCount > 0 && <span className="radar-count" aria-label={`${paperCount} 篇未读`}>{paperCount}</span>}</Link>
    {managed && <Link to="/?tab=history" aria-current={current('history')} title="推送历史" aria-label="推送历史"><ClockCircleOutlined /><span className="radar-nav-text">推送历史</span></Link>}
    <Link to="/?tab=news" aria-current={current('news')} title="研究资讯" aria-label="研究资讯"><ProfileOutlined /><span className="radar-nav-text">研究资讯</span>
      {newsCount > 0 && <span className="radar-count" aria-label={`${newsCount} 条未读`}>{newsCount}{news.data?.has_more ? '+' : ''}</span>}</Link>
    <div className="radar-nav-label">我的研究</div>
    <NavLink to="/profile" title="科研画像" aria-label="科研画像"><UserOutlined /><span className="radar-nav-text">科研画像</span></NavLink>
    <NavLink to="/search" title="检索与探索" aria-label="检索与探索"><SearchOutlined /><span className="radar-nav-text">检索与探索</span></NavLink>
  </nav>
}

export function SingleUserShell({ embeddingAvailable, children }: { embeddingAvailable: boolean; children?: ReactNode }) {
  const { palette, motion, reducedMotion, feedLayout } = useAppearance()
  const location = useLocation()
  const feedTab = new URLSearchParams(location.search).get('tab')
  const compact = feedLayout !== 'classic'
  const { readiness, settings, status } = useModelReadiness()
  const engineTone = readiness.canRunModel ? 'ready' : readiness.state === 'downloading' || readiness.state === 'checking' ? 'busy' : 'warn'
  const isOllama = settings.data?.llm_provider === 'ollama'
  const textModel = settings.data?.minicpm_text_model || 'MiniCPM'
  const visionModel = settings.data?.minicpm_vision_model || ''
  const visionReady = status.data?.configured_vision_ready === true
  const engineModel = isOllama
    ? (visionReady && visionModel ? `${textModel} + ${visionModel}` : textModel)
    : (settings.data?.openai_model || '模型服务')
  const engineLabel = readiness.canRunModel
    ? (readiness.usesCustomService
      ? '远端模型就绪'
      : visionReady
        ? '端侧文本 + 视觉就绪'
        : '端侧文本就绪 · 视觉未装')
    : readiness.state === 'downloading'
      ? `下载中 ${readiness.percent ?? 0}%`
      : readiness.state === 'checking'
        ? '检测本地模型…'
        : '模型待配置'
  // Drawers and modals render outside the shell, so palette and motion are mirrored on <html>.
  useEffect(() => {
    const root = document.documentElement
    root.dataset.radarShell = palette
    root.dataset.radarMotion = reducedMotion ? 'reduced' : 'full'
    return () => { delete root.dataset.radarShell; delete root.dataset.radarMotion }
  }, [palette, reducedMotion])
  const scrollTimer = useRef<number | undefined>(undefined)
  useEffect(() => () => window.clearTimeout(scrollTimer.current), [])
  function showScrolling(element: HTMLDivElement) {
    element.toggleAttribute('data-scrolled', element.scrollTop > 1)
    element.dataset.scrolling = 'true'
    window.clearTimeout(scrollTimer.current)
    scrollTimer.current = window.setTimeout(() => { delete element.dataset.scrolling }, 700)
  }
  return (
    <ConfigProvider theme={{ token: { motion: !reducedMotion } }}>
    <div className="radar-shell" data-palette={palette} data-motion={motion} data-feed-layout={feedLayout}
      data-chromeless={(feedLayout === 'edition' && location.pathname === '/') || undefined}>
      <aside className="radar-sidebar">
        <Link to="/" className="radar-brand">
          <InkSealMark />
          <span>PersonaRadar</span>
        </Link>
        {compact ? <CompactNav feedTab={feedTab} home={location.pathname === '/'} /> : <nav aria-label="个人科研工作台">
          <NavLink to="/" end><BookOutlined />论文推送</NavLink>
          <NavLink to="/profile"><ExperimentOutlined />动态科研画像</NavLink>
          <NavLink to="/search"><SearchOutlined />主题检索与探索</NavLink>
          <NavLink to="/settings" className="radar-settings-link"><SettingOutlined />设置</NavLink>
        </nav>}
        {readiness.state !== 'not_managed' && (
          <Link to="/settings?tab=connections" className="radar-sidebar-status" aria-label={`模型状态：${engineLabel}`}>
            <span className="radar-status-dot" data-tone={engineTone} aria-hidden="true" />
            <div className="radar-status-copy">
              <strong>{engineLabel}</strong>
              <span title={engineModel}>{engineModel}</span>
            </div>
          </Link>
        )}
        {compact && <NavLink to="/settings" className="radar-settings-bottom" title="设置" aria-label="设置"><SettingOutlined /><span className="radar-nav-text">设置</span></NavLink>}
      </aside>
      <div className="radar-body" onScroll={event => showScrolling(event.currentTarget)}>
        <div className="radar-top-fade" aria-hidden="true" />
        <main className="radar-workspace">{children ?? <Outlet context={embeddingAvailable} />}</main>
        <footer className="radar-footer">PersonaRadar</footer>
      </div>
    </div>
    </ConfigProvider>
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
