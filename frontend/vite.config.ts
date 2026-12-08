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
    // antd + icons (~1.3 MB raw / ~440 kB gzip) and lazy-loaded echarts (~585 kB raw)
    // must stay in unified vendor chunks to avoid Rollup circular chunk initialization issues.
    chunkSizeWarningLimit: 1500,
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (!id.includes('node_modules')) return undefined
          if (id.includes('/react-dom/') || id.includes('/react-router') || id.includes('/react/')) {
            return 'vendor-react'
          }
          if (id.includes('/@tanstack/')) return 'vendor-query'
          if (
            id.includes('/antd/') ||
            id.includes('/@ant-design/') ||
            id.includes('/@rc-component/') ||
            id.includes('/rc-')
          ) {
            return 'vendor-antd'
          }
          if (id.includes('/echarts') || id.includes('/zrender/')) return 'vendor-echarts'
          if (
            id.includes('/katex/') ||
            id.includes('/react-markdown/') ||
            id.includes('/remark-') ||
            id.includes('/rehype-') ||
            id.includes('/unified/') ||
            id.includes('/mdast-') ||
            id.includes('/hast-') ||
            id.includes('/micromark')
          ) {
            return 'vendor-markdown'
          }
          return undefined
        },
      },
    },
  },
})
