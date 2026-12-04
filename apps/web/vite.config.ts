import path from 'node:path'
import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vitest/config'

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: { alias: { '@': path.resolve(import.meta.dirname, 'src') } },
  // zrender is ECharts' rendering engine; its own chunk keeps the chart bundle under Vite's size limit.
  build: { rolldownOptions: { output: { codeSplitting: { groups: [{ name: 'zrender', test: /node_modules[\\/].*zrender[\\/]/ }] } } } },
  server: { port: 5173, proxy: { '/api': 'http://127.0.0.1:8001', '/health': 'http://127.0.0.1:8001' } },
  test: { environment: 'jsdom', globals: true, setupFiles: ['./src/test/setup.ts'], exclude: ['e2e/**', 'node_modules/**'] },
})
