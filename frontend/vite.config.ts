import path from 'node:path'
import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
    },
  },
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:13012',
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    sourcemap: false,
    rollupOptions: {
      output: {
        manualChunks(id) {
          const normalized = id.replace(/\\/g, '/')
          if (normalized.includes('/node_modules/react/') || normalized.includes('/node_modules/react-dom/') || normalized.includes('/node_modules/scheduler/')) {
            return 'react'
          }
          if (normalized.includes('/node_modules/@tanstack/')) {
            return 'tanstack'
          }
          if (normalized.includes('/node_modules/lucide-react/')) {
            return 'icons'
          }
          if (normalized.includes('/node_modules/')) {
            return 'vendor'
          }
          if (normalized.includes('/src/features/admin/')) {
            return 'admin'
          }
          if (normalized.includes('/src/lib/api/')) {
            return 'api-sdk'
          }
        },
      },
    },
  },
})
