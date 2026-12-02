import { defineConfig } from '@playwright/test';

export default defineConfig({
  testDir: './e2e', timeout: 60000, expect: { timeout: 15000 }, fullyParallel: false,
  use: { baseURL: 'http://127.0.0.1:5173', viewport: { width: 1440, height: 1000 }, trace: 'retain-on-failure' },
  webServer: [
    { command: 'pixi run --locked backend', cwd: '../..', url: 'http://127.0.0.1:8000/api/health', timeout: 60000, reuseExistingServer: false },
    { command: 'pixi run --locked --skip-deps frontend', cwd: '../..', url: 'http://127.0.0.1:5173', timeout: 60000, reuseExistingServer: false },
  ],
});
