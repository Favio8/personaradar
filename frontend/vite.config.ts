import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

const apiProxy = process.env.RR_API_PROXY || 'http://127.0.0.1:8000'

export default defineConfig({
  plugins: [react()],
  server: {
    port: 3000,
    proxy: {
      '/api': apiProxy,
      '/health': apiProxy,
      '/ready': apiProxy,
    },
  },
  build: {
    rollupOptions: {
      output: {
        manualChunks: {
          'vendor-antd': ['antd', '@ant-design/icons'],
          'vendor-react': ['react', 'react-dom', 'react-router-dom'],
          'vendor-echarts': ['echarts/core', 'echarts/charts', 'echarts/components', 'echarts/renderers', 'echarts-for-react'],
          'vendor-query': ['@tanstack/react-query'],
        },
      },
    },
  },
})
