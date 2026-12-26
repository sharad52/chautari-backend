# Switching the frontend to this backend

The frontend talks to its own mock until `API_MODE=http`. This page says what has to be true before that, in which order, and what is still open. It follows section 5 of the frontend's `docs/handoff/backend-handoff.md`.

## What has been tried

`make e2e` runs the frontend's own 111 browser tests, at two screen sizes, against this backend: a production build with `API_MODE=http`, on throwaway containers. It never writes to the frontend. Extra arguments go to Playwright; `args="--part 1/4"` runs a quarter, which helps on a PC with little memory. It needs the frontend next to this repository (or `FRONTEND_DIR`) with its `node_modules`, and Playwright's browser: `npx playwright install --with-deps chromium`.

`tests/e2e/adapt.py` lists every change made to the copy, with the reason: faults of the frontend (below), and texts that only fit the mock.

## Must be fixed in the frontend first

1. **A production build fails.** `src/server/api/http/client.ts` sends every request with `cache: 'no-store'`. Pages that are built in advance (`/packages/[slug]`, `/destinations/[slug]`, `/guides/[slug]`) must not do that: `next build` stops with "Backend 503 server". Leave `cache` out for paths that start with `/public/`.
2. **Unknown addresses answer 200 or 500 instead of 404.** The same file reads the visitor's request headers for every call, also inside those pages ("Page changed from static to dynamic at runtime"). Do not read them for `/public/` paths.
3. **No photo loads.** Photos come from the bucket, which is another host. In `next.config.ts` add it to `images.remotePatterns`; in `src/proxy.ts` add it to `imgSources`. For a bucket on localhost, in development only, also `images.dangerouslyAllowLocalIP: true`; never in production. The run passes the address as `MEDIA_URL`; the frontend needs a setting like it.
4. **The FAQ order page does not load its list.** `src/server/admin/faqs.ts` asks for 500 items; a page has 100 at most.

## Should be fixed in the frontend

- "Book this trek" on a destination card often opens the page at the top instead of at its packages. The mock shows it too: 5 of 30 runs there, 15 of 30 here.
- "Make new codes" on My security: ask for a code only (`method: 'code'` in `runNewRecoveryCodes`, `isCodeOnly` in `RecoveryCodes.tsx`). Until then the dialog opens again after the password, and "Use a code from the app instead" works.
- A message for `409 departure_cancelled`.
- A route the backend can call after a change, so that public pages built in advance show it at once. Our side is ready and off until `REVALIDATE_URL` is set. Without it a seat count can be up to an hour old; the booking itself always checks.
- Copy `docs/api/openapi.yaml` from here: it has the differences agreed so far.

## Waiting for a decision

- **The contract document:** nine corrections, listed under "Proposed contract changes" in `docs/superpowers/plans/2026-12-27-contract-and-e2e.md`. No code changes on either side.
- **Site settings:** section 7 of the frontend's security requirements wants a re-auth before contact details change. The contract and the finished page do not have it, so the backend does not ask: the page would only show an error. To add it, the settings page needs the re-auth dialog first.
- **Ending other sessions:** the same section wants a re-auth there too. Decided: not needed, because it only takes access away.

## Settings

| Frontend | Backend | Must be |
| --- | --- | --- |
| `API_MODE` | | `http` |
| `BACKEND_URL` | | the API's address with `/api/v1`, over https |
| `BFF_API_KEY` | `FRONTEND_SERVICE_TOKEN` | the same value, 32 characters or more |
| `CSRF_SECRET` | | its own secret |
| `NEXT_PUBLIC_SITE_URL` | `FRONTEND_URL` | the public address of the site |
| `PAYMENT_CHECKOUT_HOSTS` | `PAYMENT_CHECKOUT_HOSTS` | the payment provider's host (`checkout.localhost` in development) |
| a new one, see point 3 above | `S3_PUBLIC_URL` | the public address of the photos |
| the `MOCK_*` variables, `ALLOW_MOCK_API` | | not set |

The backend's other settings are in `.env.example`; `uv run chautari check-config` lists what is missing without showing a value.

## Steps

1. Set the variables of both sides. `uv run chautari check-config` must have no complaint.
2. Backend: `uv run alembic upgrade head`, `uv run chautari storage:setup`, then once `uv run chautari site:init`: it creates the settings, regions and homepage, which the admin panel can change but not create. Its contact details and videos are placeholders to replace. Then start the API and the worker. `/health/ready` must answer 200.
3. Create the first superadmin: `uv run chautari admin:create --email ... --name ...`. It asks for the password.
4. Build the frontend while the API runs: it reads the published pages.
5. Sign in at `/admin/login`, set up the authenticator, and keep the ten recovery codes somewhere safe.
6. Behind a proxy: it must set `X-Forwarded-For` itself and drop what the browser sent. The limits per address depend on it.

## The security walk

| Step | Proof |
| --- | --- |
| Tokens never reach the browser | `tests/e2e/switch-over.spec.ts`: answers, pages, storage; the cookies are HttpOnly and Secure |
| A visitor's token on an admin endpoint gives 403 | the same file, and `test_visitor_token_is_403_and_no_token_401_on_every_admin_route` for every route |
| Another visitor's booking gives 404 | the same file, in the page and at the API, and the booking tests |
| Photos load | the same file |
| A forged payment return changes nothing | the frontend's `payment.spec.ts`, run by `make e2e` |
| Re-auth before the listed actions | SA-08 and SA-09 in `docs/api/backend-security-requirements.md`; the two exceptions are above |

## Still missing for production

- A real payment provider. The API refuses to start in production with the test page.
- TLS in front of the API, and separate database roles for the app and for migrations (TB-11, AU-01).
- CAPTCHA (RL-05): no provider is chosen. Limits and growing waits are in place.
- A mail provider with its own domain (SPF, DKIM), and backups of the database and the bucket.
