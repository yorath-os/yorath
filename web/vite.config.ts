import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'

const coreProxy = {
  target: process.env.VITE_API_PROXY ?? 'http://localhost:8000',
  changeOrigin: true,
}

// Use the same routes as Caddy. Only /api needs its prefix stripped.
export default defineConfig({
  plugins: [react()],
  test: { environment: 'jsdom', setupFiles: './test/setup.ts', include: ['src/**/*.test.tsx'] },
  server: {
    proxy: {
      '/api': {
        ...coreProxy,
        rewrite: (path) => path.replace(/^\/api/, ''),
      },
      '^/v1(?:/|$)': coreProxy,
    },
  },
})
