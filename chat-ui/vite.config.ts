import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';
export default defineConfig({
  plugins: [react()],
  server: { proxy: { '/api/peach': { target: process.env.PEACH_API_URL || 'http://127.0.0.1:8000', changeOrigin: false } } },
  build: { lib: { entry: 'src/PipelineChat.tsx', formats: ['es'], fileName: 'peach-chat' }, rollupOptions: { external: ['react', 'react-dom', 'react/jsx-runtime'] } },
  test: { environment: 'jsdom', include: ['tests/**/*.test.tsx'], setupFiles: ['tests/setup.ts'] },
});
