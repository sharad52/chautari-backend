# Chautari Backend

API for Chautari, a Nepal trekking platform: published trekking content, visitor accounts, bookings and payments, and the superadmin panel that manages the site.

The web app lives in a separate repository, `chautari-frontend`.

> **Status:** visitor accounts work end to end (`/api/v1/auth/*`): signup, email verification, login, refresh, logout, password reset and change, and the profile. So does superadmin sign-in (`/api/v1/admin/auth/*`): password, authenticator code, recovery codes, sessions and re-authentication, with every step in an append-only audit log that superadmins can read and filter (`/api/v1/admin/audit-logs`) and that keeps entries for one year. So does content: superadmins manage destinations, routes, guides, packages with their departures, pages, FAQs, testimonials, images, site settings and the homepage (`/api/v1/admin/*`), and visitors read what is published (`/api/v1/public/*`). So do bookings and payments (`/api/v1/bookings/*`, `/api/v1/payments/*`): prices held for 15 minutes, seats held while people pay, a hosted checkout, signed webhooks and cancelling. The only payment provider so far is a test page for development, so the API does not start in production before a real one is chosen. Superadmins confirm, decline and cancel bookings, read payments, and find and disable visitors; travellers and superadmins get an email about each decision, and when a booked date is cancelled. The dashboard shows what waits. Refunds are made at the payment provider. In "My security" superadmins change their password, renew recovery codes, move to a new authenticator app and end sessions. Every operation of the contract is built, and every answer in the tests is checked against it. The frontend's own browser tests run against this backend with `make e2e`; what is left before switching is in [docs/switch-over.md](docs/switch-over.md).

## Stack

| Area | Choice |
| --- | --- |
| Language and tooling | Python 3.13, uv, Ruff, mypy, pre-commit |
| API | FastAPI, Pydantic v2 |
| Database | PostgreSQL, SQLAlchemy 2 (async), asyncpg, Alembic |
| Cache, rate limits, job queue | Redis |
| Background jobs | [SAQ](https://github.com/tobymao/saq) on Redis (email, image processing, booking expiry) |
| Files | S3-compatible object storage; MinIO locally |
| Passwords and MFA | Argon2id, TOTP |
| Command line | Typer |
| Tests | pytest, httpx, Testcontainers |
| Local services | Docker Compose, Mailpit |

Two choices replace the original plan (decided 2026-12-22):

- **SAQ instead of Arq.** Arq has been in maintenance-only mode since October 2025 ([arq#510](https://github.com/python-arq/arq/issues/510)). SAQ works the same way (asyncio on Redis) and is actively released.
- **MinIO for local storage** (decided 2026-12-26, replacing SeaweedFS). It is the MinIO already running on this computer on port 9000, not part of `docker-compose.yml`. The app speaks plain S3, so production can use any S3 service with a CDN in front (`S3_PUBLIC_URL`).

## Architecture

A modular monolith: one deployable API and one worker, split into modules with clear boundaries.

```text
Browser -> Next.js server (chautari-frontend) -> FastAPI -> PostgreSQL
                                                    |----> Redis -> worker
Payment provider -- signed webhook ---------------->|----> object storage
```

- The browser never calls this API directly. The Next.js server does, and identifies itself with a service token.
- Visitor and superadmin sessions are separate. Both are opaque, stored hashed, and revocable.
- There is no endpoint for creating a superadmin. It is done from the command line only.

### Project layout

```text
app/
  main.py            API entry point
  cli.py             Management commands
  seed.py            Loads the starting content
  worker.py          Background job entry point
  core/              Config, database, Redis, errors, logging, request IDs, health checks, IDs
  modules/           One folder per domain: router, schemas, service, repository, models
migrations/          Alembic migrations
seed/                The starting content and its photos
tests/               unit/ and integration/ (integration tests use real PostgreSQL and Redis)
docs/
  api/               OpenAPI contract and security requirements
  architecture/      Design documents and decisions
Dockerfile           One image for the API and the worker
docker-compose.yml   Local services
```

## Getting started

### Requirements

- Docker with Compose
- [uv](https://docs.astral.sh/uv/)
- Make

On Windows, clone the repository inside the WSL file system (for example `~/projects`), not under `/mnt/c`. File watching and Docker volumes are much faster there.

### Setup

```bash
cp .env.example .env        # then replace every change-me value
make install                # uv sync and the git hooks
make up                     # PostgreSQL, Redis, Mailpit; waits until healthy
make storage                # creates the bucket in your MinIO (port 9000)
make migrate
make seed                   # the frontend's test content, development only
make dev                    # API with reload
make worker                 # in a second terminal
```

`change-me` values are accepted only with `APP_ENV=development`. In any other environment the app refuses to start while a secret is missing or a placeholder, `FRONTEND_SERVICE_TOKEN`, `PAYMENT_WEBHOOK_SECRET` or `SESSION_TOKEN_KEY` is shorter than 32 characters, `MFA_ENCRYPTION_KEY` is not a Fernet key, or, in production, `PAYMENT_PROVIDER=mock`, `SMTP_SECURITY=none` or an `S3_PUBLIC_URL` without https. `uv run chautari check-config` shows the settings with secrets hidden and lists what would fail.

| Service | Address |
| --- | --- |
| API | http://localhost:8001 |
| API docs (not in production) | http://localhost:8001/docs |
| Health checks | http://localhost:8001/health/live and `/health/ready` |
| Mailpit inbox | http://localhost:8026 (SMTP on `localhost:1026`) |
| Test payment page (`make checkout`) | https://checkout.localhost |
| PostgreSQL | localhost:5435 |
| Redis | localhost:6381 |
| Object storage (S3 API) | http://localhost:9000 (your own MinIO) |

Every port binds to `127.0.0.1` and is set in `.env` (`APP_PORT`, `POSTGRES_PORT`, `REDIS_PORT`, `SMTP_PORT`, `MAILPIT_UI_PORT`). They differ from the usual defaults so other local projects can run at the same time. If you change one, update `DATABASE_URL` or `REDIS_URL` to match.

`make up-app` also builds the image and runs the API, the worker and the test payment page in containers (stop `make dev` first, because both use `APP_PORT`).

### Pay during development

No real provider is chosen yet, so `PAYMENT_PROVIDER=mock` sends people to a test page where no money moves. Production refuses it.

1. `make checkout` starts the page at https://checkout.localhost. It needs port 443, because the frontend follows only `https` addresses without a port.
2. Set `PAYMENT_CHECKOUT_HOSTS=checkout.localhost` in the frontend too.
3. The certificate is self-signed and new at every start, so the browser warns once. Accept it.

The page has four buttons: pay, fail, cancel and leave pending. Each sends a signed webhook to the API and then the browser back to the frontend, as a real provider would.

### Create a superadmin

```bash
uv run chautari admin:create --email you@example.com --name "Your Name"
```

The password is requested through a hidden prompt. Never pass it as an argument, because arguments are kept in shell history. Sign in within 24 hours to set up the authenticator app; after that, run `admin:reset-mfa` to open another 24 hours. Setting it up needs a real `MFA_ENCRYPTION_KEY` (see `.env.example`).

| Command | Purpose |
| --- | --- |
| `admin:reset-password` | Set a new password. Ends every session |
| `admin:reset-mfa` | Remove a lost authenticator and the recovery codes. Ends every session |
| `admin:disable` | Block the account. Refuses the last active superadmin without `--force` |

Each takes `--email`, and each is written to the audit log. Superadmin sign-in needs Redis: without it, it answers 503 rather than skip the rate limits.

An account accepts 30 authenticator codes per hour. If someone who knows the password uses them up, sign in with a recovery code and run `admin:reset-password`. Changing `SESSION_TOKEN_KEY` voids every recovery code, so run `admin:reset-mfa` for each superadmin afterwards.

## Development

| Command | Purpose |
| --- | --- |
| `make check` | Lint, format check, type check and tests |
| `make test` | Tests only, with coverage (`make test-unit` and `make test-integration` run one half) |
| `make lint` / `make typecheck` | Ruff and format check / mypy (strict) |
| `make format` | Format code and apply safe lint fixes |
| `make audit` | Check the locked dependencies for known vulnerabilities (pip-audit) |
| `make secrets` | Scan the working tree and git history for secrets (gitleaks) |
| `make migration m="add guides"` | Generate a migration (review it before committing) |
| `make migrate` | Apply migrations |
| `make openapi` | Export the generated OpenAPI document to `docs/api/openapi.generated.json` |
| `make up` / `make up-app` | Start local services / also the API and worker containers |
| `make down` / `make reset` | Stop local services / stop them and delete their data |
| `make ps` / `make logs` | Service status / follow logs |
| `make docker-build` | Build the API and worker image |
| `make help` | List every command |

Integration tests run on real services. They use `TEST_DATABASE_URL` from the environment or `.env`; otherwise they start containers with Testcontainers (Docker must be running), as CI does. They empty the database, so its name must contain the word `test`: any other database set in the environment or in `TEST_DATABASE_URL` is refused, and so is the one in `DATABASE_URL` in `.env`, whatever its name is: it holds data to keep. On your Redis server they use databases 14 and 15. `make check` runs them as two halves at once; the second half uses its own schema, `chautari_second_half`, and removes it afterwards.

Other `chautari` commands: `api`, `worker`, `check-config`, `openapi` (`uv run chautari --help`).

The pre-commit hooks (installed by `make install`) run Ruff, mypy, `uv lock` checks, file hygiene checks and gitleaks on every commit. CI (`.github/workflows/ci.yml`) runs lint, type check, tests against real PostgreSQL and Redis, pip-audit, gitleaks over the full history, and an image build that checks the image runs as a non-root user.

### Starting content

`seed/` holds a copy of the frontend's test content (`docs/handoff/seed/content.json`) and its photos.

- `make seed` loads all of it into the database and the bucket: settings, regions, homepage, 6 destinations with their routes, 6 guides, 12 packages and 72 departures, whose dates count from today. It also adds 2 invented visitors (`anjali@example.com`, `tom@example.com`) with 8 bookings from `seed/bookings.json`; they use seats the content already counts as booked. Nobody knows their passwords: use "forgot password" and open the email in Mailpit. A few FAQs, pages and testimonials from `seed/drafts.json` are added as drafts marked "Sample", so visitors never see them. Running it again changes nothing, also after edits in the admin panel. Only if you deleted every sample does it add the samples again, as drafts. It runs only with `APP_ENV=development`.
- `chautari site:init` loads only the settings, regions, homepage and hero photo. Run it once on a new server: the admin panel can change these but not create them, and `/public/site-settings` answers 404 until then. The contact details and videos in it are placeholders to replace in the admin panel.

Both need the bucket (`make storage`).

## API conventions

- Base path: `/api/v1`, with `/auth`, `/admin/auth`, `/admin`, `/public`, `/bookings` and `/payments`.
- `/public` returns published content only.
- Money is stored as integer minor units plus an ISO 4217 currency code.
- Times are stored in UTC and returned as ISO 8601.
- The contract is [`docs/api/openapi.yaml`](docs/api/openapi.yaml), with the design in [`docs/architecture/`](docs/architecture/). Both are copies of the approved versions from `chautari-frontend` (branch `auth-admin`, commit `9ae20a6`). `openapi.yaml` has two approved changes on top, to be applied in the frontend's copy too: logout needs only the refresh token, and visitor operations can answer 403 (see the appendix of [the plan](docs/superpowers/plans/2026-12-25-finish-visitor-auth.md)); and `POST /bookings` can answer 404 for an unknown quote. Change them only through a reviewed contract change.
- All errors are RFC 9457 problem details (`application/problem+json`), matching the contract's `Problem` schema:
  `{"type": "https://errors.himalayanstoriestrek/validation", "title": "Invalid input.", "status": 422, "code": "validation", "fields": [{"path": "contact.email", "code": "...", "message": "..."}], "requestId": "..."}`.
  `code` is always one of the contract's codes; `detail`, `fields`, `retryAfter`, `captchaRequired` and `current` appear only when they apply. Unexpected errors return `code: server` with no details; the details are in the logs. A test fails if the codes or fields drift from the contract.
- Every response has an `X-Request-ID` header, equal to `requestId` in error bodies and present on every log line. A short, plain ID sent by the caller is kept; anything else is replaced.
- Health checks are outside the versioned API: `GET /health/live` (the process answers) and `GET /health/ready` (PostgreSQL and Redis answer, otherwise `503` with `code: server` and the failing checks in `fields`). They need no `X-BFF-Key`.
- New primary keys are UUIDv7 (`app.core.ids.new_id()`).

## Security

- Never commit `.env`, keys, database dumps or real customer data.
- Prices, totals and seat availability are always calculated by the server.
- A booking is paid only after the server verifies the payment with the provider.
- Report vulnerabilities privately to the maintainer. Do not open a public issue.

## Contributing

1. Branch from `main`: `feat/...`, `fix/...` or `chore/...`.
2. Keep commits small and use [Conventional Commits](https://www.conventionalcommits.org/).
3. Run `make check` before opening a pull request.
