import {defineConfig} from '@playwright/test';
export default defineConfig({
  testDir: './e2e', workers: 1, timeout: 60000,
  use: {baseURL: 'http://127.0.0.1:5173', headless: true},
  webServer: [
    {command: 'uv run python -m tests.chat_api_fixture', cwd: '..', url: 'http://127.0.0.1:8000/openapi.json', reuseExistingServer: false},
    {command: 'npm run dev -- --port 5173', url: 'http://127.0.0.1:5173', reuseExistingServer: false},
  ],
});
