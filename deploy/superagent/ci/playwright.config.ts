import {defineConfig} from '@playwright/test';
export default defineConfig({
  use: {baseURL: 'http://127.0.0.1:18080', trace: 'retain-on-failure'},
  retries: 0, workers: 1, forbidOnly: true, timeout: 60000
});
