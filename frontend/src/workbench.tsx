import React from 'react'
import ReactDOM from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { App as AntApp, ConfigProvider } from 'antd'
import zhCN from 'antd/locale/zh_CN'
import dayjs from 'dayjs'
import 'dayjs/locale/zh-cn'
import App from './App'
import AppErrorBoundary from './components/AppErrorBoundary'
import WorkspaceStartup from './components/WorkspaceStartup'
import TrayPanel from './components/TrayPanel'
import DeliveryPopup from './components/DeliveryPopup'
import { isTauriDesktop } from './desktopBridge'
import './styles.css'

dayjs.locale('zh-cn')

const queryClient = new QueryClient({
  defaultOptions: {
    queries: { staleTime: 20_000, retry: 1, refetchOnWindowFocus: false },
    mutations: { retry: 0 },
  },
})

const surface = isTauriDesktop() ? new URLSearchParams(window.location.search).get('surface') : null

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <ConfigProvider
      locale={zhCN}
      theme={{
        // Ink & Vermilion: local font stacks only, so the offline desktop build renders without network fonts.
        token: {
          colorPrimary: '#1F3A5F',
          colorInfo: '#1F3A5F',
          colorLink: '#1F3A5F',
          colorSuccess: '#3F7D5A',
          colorWarning: '#B7832F',
          colorError: '#C8372D',
          colorBgLayout: '#F5F1E8',
          colorBgContainer: '#FFFDF8',
          colorBgElevated: '#FFFDF8',
          colorBorder: '#E4DCCB',
          colorBorderSecondary: '#EDE6D8',
          colorText: '#1B1D22',
          colorTextSecondary: '#6B665C',
          borderRadius: 4,
          borderRadiusLG: 6,
          fontFamily: "'Inter', 'Noto Sans SC', 'Microsoft YaHei', sans-serif",
          fontFamilyCode: "'JetBrains Mono', 'Cascadia Mono', 'Consolas', monospace",
        },
        components: {
          Card: { headerFontSize: 17, paddingLG: 24 },
          Tag: { defaultBg: '#F1EBDD', defaultColor: '#3D3A33' },
          Button: { primaryShadow: 'none', fontWeight: 600 },
          Tabs: { inkBarColor: '#C8372D', itemSelectedColor: '#1B1D22' },
          Table: { headerBg: '#F1EBDD', headerColor: '#3D3A33', cellPaddingBlock: 11 },
          Menu: { darkItemBg: '#0b1412', darkSubMenuItemBg: '#0b1412' },
        },
      }}
    >
      <AntApp>
        <AppErrorBoundary>
          <QueryClientProvider client={queryClient}>
            {surface === 'tray' ? <TrayPanel /> : surface === 'notice' ? <DeliveryPopup /> : <WorkspaceStartup><App /></WorkspaceStartup>}
          </QueryClientProvider>
        </AppErrorBoundary>
      </AntApp>
    </ConfigProvider>
  </React.StrictMode>,
)
