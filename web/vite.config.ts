import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  // Guide drift tests read agent/backend/recommendation sources and fixtures from the repository
  // root (`?raw`, import.meta.glob). Only under vitest; the dev server keeps serving web/ alone.
  server: process.env.VITEST ? { fs: { allow: ['..'] } } : undefined,
})
