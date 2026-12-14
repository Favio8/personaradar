import { lazy, Suspense, useEffect } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, Button, Spin } from 'antd'
import { createBrowserRouter, createRoutesFromElements, Navigate, Outlet, Route, RouterProvider, useLocation, useNavigate } from 'react-router-dom'
import { api, isSessionLoginPath } from './api'
import { clearSessionCache } from './sessionCache'
import { isTauriDesktop } from './desktopBridge'
import { finishStartupPreview } from './startupPreview'
import DesktopControls from './components/DesktopControls'
import type { PortalMe } from './types'

const Shell = lazy(() => import('./components/Shell'))
const MemberShell = lazy(() => import('./components/MemberShell'))
const SingleUserShell = lazy(() => import('./components/MemberShell').then(module => ({ default: module.SingleUserShell })))

const AccountsPage = lazy(() => import('./pages/AccountsPage'))
const AuditsPage = lazy(() => import('./pages/AuditsPage'))
const AlertsPage = lazy(() => import('./pages/AlertsPage'))
const ChatsPage = lazy(() => import('./pages/ChatsPage'))
const CommandsPage = lazy(() => import('./pages/CommandsPage'))
const CommentsPage = lazy(() => import('./pages/CommentsPage'))
const DashboardPage = lazy(() => import('./pages/DashboardPage'))
const FeedbackPage = lazy(() => import('./pages/FeedbackPage'))
const SupportPage = lazy(() => import('./pages/SupportPage'))
const SupportDetailPage = lazy(() => import('./pages/SupportDetailPage'))
const FollowReviewsPage = lazy(() => import('./pages/FollowReviewsPage'))
const JobsPage = lazy(() => import('./pages/JobsPage'))
const LabDirectionDetailPage = lazy(() => import('./pages/LabDirectionDetailPage'))
const LabDirectionsPage = lazy(() => import('./pages/LabDirectionsPage'))
const LoginPage = lazy(() => import('./pages/LoginPage'))
const MatchesPage = lazy(() => import('./pages/MatchesPage'))
const MembersPage = lazy(() => import('./pages/MembersPage'))
const NewsFeedsPage = lazy(() => import('./pages/NewsFeedsPage'))
const PapersPage = lazy(() => import('./pages/PapersPage'))
const PaperDiscoveryPage = lazy(() => import('./pages/PaperDiscoveryPage'))
const PortalLoginPage = lazy(() => import('./pages/PortalLoginPage'))
const PortalCommentsPage = lazy(() => import('./pages/PortalCommentsPage'))
const PortalLabDirectionDetailPage = lazy(() => import('./pages/PortalLabDirectionDetailPage'))
const PortalLabDirectionsPage = lazy(() => import('./pages/PortalLabDirectionsPage'))
const PortalOverviewPage = lazy(() => import('./pages/PortalOverviewPage'))
const PortalPapersPage = lazy(() => import('./pages/PortalPapersPage'))
const PortalLibraryPage = lazy(() => import('./pages/PortalLibraryPage'))
const PortalPaperSearchPage = lazy(() => import('./pages/PortalPaperSearchPage'))
const ProfileChecksPage = lazy(() => import('./pages/ProfileChecksPage'))
const PortalProfilePage = lazy(() => import('./pages/PortalProfilePage'))
const PortalNewsPage = lazy(() => import('./pages/PortalNewsPage'))
const PushesPage = lazy(() => import('./pages/PushesPage'))
const RecommendationsPage = lazy(() => import('./pages/RecommendationsPage'))
const SystemPage = lazy(() => import('./pages/SystemPage'))
const SupervisorPage = lazy(() => import('./pages/SupervisorPage'))
const TopicsPage = lazy(() => import('./pages/TopicsPage'))
const HotTopicsPage = lazy(() => import('./pages/HotTopicsPage'))
const HotEventPage = lazy(() => import('./pages/HotEventPage'))
const RadarFeedPage = lazy(() => import('./pages/RadarFeedPage'))
const RadarSettingsPage = lazy(() => import('./pages/RadarSettingsPage'))
const RadarProfilePage = lazy(() => import('./pages/RadarProfilePage'))
const RadarExplorePage = lazy(() => import('./pages/RadarExplorePage'))

interface Me { username: string; last_login_at: string | null }

function WorkspaceGate({ personal }: { personal: boolean }) {
  const { pathname } = useLocation()
  const mode = useQuery({
    queryKey: ['workspace-mode'],
    queryFn: () => api<{ single_user_mode: boolean; embedding_available?: boolean }>('/api/workspace'),
    retry: isTauriDesktop() ? 2 : false,
  })
  useEffect(() => {
    if (mode.isError) finishStartupPreview()
  }, [mode.isError])
  if (mode.isPending) return <div className="boot-screen"><Spin size="large" /></div>
  if (mode.isError) {
    const retry = <Alert type="error" title="暂时无法连接 PersonaRadar" action={<Button onClick={() => void mode.refetch()}>重试</Button>} />
    return personal && isTauriDesktop()
      ? <SingleUserShell embeddingAvailable={false}>{pathname === '/settings' ? <RadarSettingsPage /> : retry}</SingleUserShell>
      : <div className="boot-screen">{retry}</div>
  }
  if (personal) return mode.data.single_user_mode
    ? <SingleUserShell embeddingAvailable={Boolean(mode.data.embedding_available)} />
    : <Navigate to="/dashboard" replace />
  if (mode.data.single_user_mode) {
    const legacyLinks: Record<string, string> = {
      '/portal/profile': '/profile', '/portal/paper-search': '/search', '/portal/topics': '/search',
    }
    const destination = legacyLinks[pathname] ?? '/'
    return <Navigate to={destination} replace />
  }
  return <><SessionListener /><Outlet /></>
}

function ProtectedShell() {
  const location = useLocation()
  const query = useQuery({ queryKey: ['me'], queryFn: ({ signal }) => api<Me>('/api/admin/auth/me', { signal }), retry: false })
  if (query.isPending) return <div className="boot-screen"><Spin size="large" /></div>
  if (query.isError) return <Navigate to="/login" state={{ from: location.pathname + location.search }} replace />
  return <Shell username={query.data.username} />
}

function ProtectedMemberShell() {
  const location = useLocation()
  const query = useQuery({
    queryKey: ['portal-me'],
    queryFn: ({ signal }) => api<PortalMe>('/api/member/auth/me', { signal }),
    retry: false,
  })
  if (query.isPending) return <div className="boot-screen"><Spin size="large" /></div>
  if (query.isError) return <Navigate to="/portal/login" state={{ from: location.pathname + location.search }} replace />
  return <MemberShell me={query.data} />
}

function SessionListener() {
  const queryClient = useQueryClient()
  const navigate = useNavigate()
  useEffect(() => {
    const handleExpire = (target: '/login' | '/portal/login') => {
      const pathname = window.location.pathname
      if (isSessionLoginPath(pathname)) return
      void clearSessionCache(queryClient)
      navigate(target, { replace: true, state: { from: pathname + window.location.search } })
    }
    const expireAdmin = () => handleExpire('/login')
    const expireMember = () => handleExpire('/portal/login')
    window.addEventListener('admin-session-expired', expireAdmin)
    window.addEventListener('member-session-expired', expireMember)
    return () => {
      window.removeEventListener('admin-session-expired', expireAdmin)
      window.removeEventListener('member-session-expired', expireMember)
    }
  }, [navigate, queryClient])
  return null
}

function DesktopNavigationListener() {
  const navigate = useNavigate()
  useEffect(() => {
    const onNavigate = (event: Event) => {
      const route = (event as CustomEvent<{ route?: unknown }>).detail?.route
      if (typeof route === 'string' && route.startsWith('/') && !route.startsWith('//')) {
        event.preventDefault()
        navigate(route)
      }
    }
    window.addEventListener('personaradar-navigate', onNavigate)
    return () => window.removeEventListener('personaradar-navigate', onNavigate)
  }, [navigate])
  return null
}

function RootLayout() {
  return (
    <><DesktopNavigationListener /><DesktopControls />
    <Suspense fallback={<div className="boot-screen"><Spin size="large" /></div>}>
      <Outlet />
    </Suspense></>
  )
}

const router = createBrowserRouter(createRoutesFromElements(
        <Route element={<RootLayout />}>
          <Route element={<WorkspaceGate personal />}>
            <Route index element={<RadarFeedPage />} />
            <Route path="/settings" element={<RadarSettingsPage />} />
            <Route path="/profile" element={<RadarProfilePage />} />
            <Route path="/search" element={<RadarExplorePage />} />
          </Route>
          <Route element={<WorkspaceGate personal={false} />}>
          <Route path="/login" element={<LoginPage />} />
          <Route path="/portal/login" element={<PortalLoginPage />} />
          <Route element={<ProtectedMemberShell />}>
            <Route path="/portal" element={<PortalOverviewPage />} />
            <Route path="/portal/papers" element={<PortalPapersPage />} />
            <Route path="/portal/bookmarks" element={<PortalLibraryPage />} />
            <Route path="/portal/paper-search" element={<PortalPaperSearchPage />} />
            <Route path="/portal/paper-discovery" element={<PaperDiscoveryPage />} />
            <Route path="/portal/lab-directions" element={<PortalLabDirectionsPage />} />
            <Route path="/portal/lab-directions/:id" element={<PortalLabDirectionDetailPage />} />
            <Route path="/portal/news" element={<PortalNewsPage />} />
            <Route path="/portal/topics" element={<TopicsPage member />} />
            <Route path="/portal/hot" element={<HotTopicsPage member />} />
            <Route path="/portal/hot/events/:eventId" element={<HotEventPage member />} />
            <Route path="/portal/comments" element={<PortalCommentsPage />} />
            <Route path="/portal/profile" element={<PortalProfilePage />} />
            <Route path="/portal/support" element={<SupportPage member />} />
            <Route path="/portal/support/:ticketNo" element={<SupportDetailPage member />} />
            {/* Backward-compatible link: the old separate page is now the first tab. */}
            <Route
              path="/portal/research-directions"
              element={<Navigate to="/portal/profile?tab=directions" replace />}
            />
          </Route>
          <Route element={<ProtectedShell />}>
            <Route path="/dashboard" element={<DashboardPage />} />
            <Route path="/chats" element={<ChatsPage />} />
            <Route path="/members" element={<MembersPage />} />
            <Route path="/profile-checks" element={<ProfileChecksPage />} />
            <Route path="/accounts" element={<AccountsPage />} />
            <Route path="/papers" element={<PapersPage />} />
            <Route path="/paper-discovery" element={<PaperDiscoveryPage member={false} />} />
            <Route path="/lab-directions" element={<LabDirectionsPage />} />
            <Route path="/lab-directions/:id" element={<LabDirectionDetailPage />} />
            <Route path="/news-feeds" element={<NewsFeedsPage />} />
            <Route path="/matches" element={<MatchesPage />} />
            <Route path="/pushes" element={<PushesPage />} />
            <Route path="/recommendations" element={<RecommendationsPage />} />
            <Route path="/feedback" element={<FeedbackPage />} />
            <Route path="/support" element={<SupportPage />} />
            <Route path="/support/:ticketNo" element={<SupportDetailPage />} />
            <Route path="/follow-reviews" element={<FollowReviewsPage />} />
            <Route path="/comments" element={<CommentsPage />} />
            <Route path="/supervisor" element={<SupervisorPage />} />
            <Route path="/topics" element={<TopicsPage />} />
            <Route path="/hot" element={<HotTopicsPage />} />
            <Route path="/hot/events/:eventId" element={<HotEventPage />} />
            <Route path="/alerts" element={<AlertsPage />} />
            <Route path="/jobs" element={<JobsPage />} />
            <Route path="/commands" element={<CommandsPage />} />
            <Route path="/audits" element={<AuditsPage />} />
            <Route path="/system" element={<SystemPage />} />
          </Route>
          <Route path="*" element={<Navigate to="/dashboard" replace />} />
          </Route>
        </Route>
))

export default function App() {
  return <RouterProvider router={router} />
}
