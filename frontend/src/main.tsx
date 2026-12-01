import React from 'react'
import ReactDOM from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { App as AntApp, ConfigProvider } from 'antd'
import zhCN from 'antd/locale/zh_CN'
import dayjs from 'dayjs'
import 'dayjs/locale/zh-cn'
import App from './App'
import './styles.css'

dayjs.locale('zh-cn')

const queryClient = new QueryClient({
  defaultOptions: {
    queries: { staleTime: 20_000, retry: 1, refetchOnWindowFocus: false },
    mutations: { retry: 0 },
  },
})

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <ConfigProvider
      locale={zhCN}
      theme={{
        token: {
          colorPrimary: '#0f766e',
          colorInfo: '#0f766e',
          colorSuccess: '#15803d',
          colorWarning: '#b7791f',
          colorError: '#c2413a',
          borderRadius: 6,
          fontFamily: "Bahnschrift, 'Noto Sans SC', 'Microsoft YaHei', sans-serif",
          colorBgLayout: '#f1f3f0',
          colorBorderSecondary: '#e2e7e2',
        },
        components: {
          Table: { headerBg: '#f4f6f3', headerColor: '#34433e', cellPaddingBlock: 11 },
          Menu: { darkItemBg: '#0b1412', darkSubMenuItemBg: '#0b1412' },
        },
      }}
    >
      <AntApp>
        <QueryClientProvider client={queryClient}>
          <App />
        </QueryClientProvider>
      </AntApp>
    </ConfigProvider>
  </React.StrictMode>,
)
