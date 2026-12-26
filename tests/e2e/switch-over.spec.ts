// The security walk of the hand-off document (section 5, step 4), in a real browser.
// Copied next to the frontend's own tests by run.py.
import { expect, test, type Page } from '@playwright/test';
import { ownerFor, randomIp, signInAsAdmin } from './helpers/admin';
import { signInAsVisitor, visitorFor } from './helpers/visitor';

const TOKEN = /hst_[av][a-z]_[\w-]{10,}/;
const api = process.env.E2E_API!;
const main = (page: Page) => page.getByRole('main');

/** Everything a script on the page could read: answers, the page, storage and cookies. */
async function watch(page: Page) {
  const seen: string[] = [];
  const reading: Promise<void>[] = [];
  page.on('response', (response) => {
    const type = response.headers()['content-type'] ?? '';
    if (!/text|json|javascript|x-component/.test(type)) return;
    reading.push(
      response.text().then(
        (body) => void (TOKEN.test(body) && seen.push(response.url())),
        () => undefined, // a redirect has no body
      ),
    );
  });
  return async () => {
    await Promise.all(reading);
    expect(reading.length).toBeGreaterThan(5);
    expect(seen, 'answers that hold a token').toEqual([]);
    const readable = await page.evaluate(
      () =>
        document.documentElement.outerHTML +
        document.cookie +
        JSON.stringify(localStorage) +
        JSON.stringify(sessionStorage),
    );
    expect(TOKEN.test(readable), 'a script can read a token').toBe(false);
    const cookies = (await page.context().cookies()).filter((c) => TOKEN.test(c.value));
    expect(cookies.length).toBeGreaterThan(0);
    for (const c of cookies) {
      expect([c.name, c.httpOnly, c.secure]).toEqual([c.name, true, true]);
    }
    return cookies;
  };
}

test('no token reaches the browser, and a visitor token opens no admin door', async ({
  page,
}, info) => {
  await page.setExtraHTTPHeaders({ 'x-forwarded-for': randomIp() });
  const check = await watch(page);
  await signInAsVisitor(page, visitorFor(28, info));
  await page.goto('/account/bookings');
  const cookies = await check();
  const token = cookies.map((c) => c.value).find((v) => v.startsWith('hst_va_'));
  expect(token).toBeDefined();

  const headers = { 'X-BFF-Key': process.env.E2E_KEY!, Authorization: `Bearer ${token}` };
  for (const path of ['/admin/dashboard', '/admin/bookings', '/admin/visitors']) {
    expect((await fetch(api + path, { headers })).status, path).toBe(403);
  }
  // And without the frontend's own key the API answers nobody.
  const bare = { Authorization: `Bearer ${token}` };
  expect((await fetch(`${api}/auth/me`, { headers: bare })).status).toBe(401);
});

test('no admin token reaches the browser', async ({ page }, info) => {
  await page.setExtraHTTPHeaders({ 'x-forwarded-for': randomIp() });
  const check = await watch(page);
  await signInAsAdmin(page, ownerFor(40, info));
  await page.goto('/admin/security');
  await page.goto('/admin/bookings');
  await check();
});

test("another visitor's booking does not exist", async ({ browser }, info) => {
  const page = await (await browser.newContext()).newPage();
  await page.setExtraHTTPHeaders({ 'x-forwarded-for': randomIp() });
  await signInAsVisitor(page, visitorFor(28, info), '/booking/abc-relaxed-pace');
  await main(page).getByRole('radio', { disabled: false }).first().check();
  await main(page).getByLabel('Number of people').fill('1');
  await main(page).getByRole('button', { name: 'See the price' }).click();
  await main(page).getByRole('button', { name: 'Review the booking' }).click();
  await main(page).getByRole('button', { name: 'Confirm and go to payment' }).click();
  await expect(page).toHaveURL(/\/pay\?booking=HST-/);
  const number = new URL(page.url()).searchParams.get('booking')!;
  expect((await page.goto(`/account/bookings/${number}`))!.status()).toBe(200);

  const other = await (await browser.newContext()).newPage();
  await other.setExtraHTTPHeaders({ 'x-forwarded-for': randomIp() });
  await signInAsVisitor(other, visitorFor(29, info));
  await other.goto(`/account/bookings/${number}`);
  await expect(other.getByText(number)).toHaveCount(0);
  const mine = (await page.context().cookies()).find((c) => c.value.startsWith('hst_va_'))!;
  const theirs = (await other.context().cookies()).find((c) => c.value.startsWith('hst_va_'))!;
  const status = async (token: string) => {
    const headers = { 'X-BFF-Key': process.env.E2E_KEY!, Authorization: `Bearer ${token}` };
    return (await fetch(`${api}/bookings/${number}`, { headers })).status;
  };
  expect([await status(mine.value), await status(theirs.value)]).toEqual([200, 404]);
});

test('photos from the bucket load', async ({ page }) => {
  for (const path of ['/', '/destinations', '/destinations/langtang-valley']) {
    await page.goto(path);
    const photos = main(page).locator('img[src*="chautari-media"], img[src*="_next/image"]');
    expect(await photos.count(), path).toBeGreaterThan(0);
    const photo = photos.first();
    await photo.scrollIntoViewIfNeeded();
    await expect
      .poll(() => photo.evaluate((img: HTMLImageElement) => img.naturalWidth), { message: path })
      .toBeGreaterThan(0);
  }
});
