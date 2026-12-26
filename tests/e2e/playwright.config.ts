// Copied next to the frontend's own tests by run.py. As their playwright.config.ts, but the
// servers run already, and the backend is the real one.
import { defineConfig, devices } from '@playwright/test';

export default defineConfig({
  testDir: './e2e',
  fullyParallel: true,
  workers: Number(process.env.E2E_WORKERS ?? 2),
  globalSetup: './e2e/global-setup.ts',
  reporter: 'list',
  use: {
    baseURL: process.env.E2E_URL,
    trace: 'off', // it would hold cookies
    timezoneId: 'Asia/Kathmandu',
    ignoreHTTPSErrors: true, // the test payment page signs its own certificate
    launchOptions: {
      args: [`--host-resolver-rules=MAP checkout.localhost:443 127.0.0.1:${process.env.E2E_CHECKOUT_PORT}`],
    },
  },
  projects: [
    { name: 'desktop', use: { ...devices['Desktop Chrome'] } },
    { name: 'mobile', use: { ...devices['Pixel 7'] } },
  ],
});
