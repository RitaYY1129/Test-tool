import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  build: {
    rollupOptions: {
      output: {
        // React 运行时单独成块，业务代码更新时仍可复用长期缓存，也避免单文件超过 500 kB 告警。
        manualChunks(id) {
          if (id.includes('/node_modules/react') || id.includes('/node_modules/scheduler')) return 'react'
        },
      },
    },
  },
})
