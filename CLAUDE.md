# Chautari Backend: rules for Claude

FastAPI backend for a Nepal trekking platform. Read `README.md` for the stack, layout and commands. The contract with the frontend is `docs/api/openapi.yaml`; the required controls are in `docs/api/backend-security-requirements.md`.

## Architecture

- Modular monolith. Do not introduce microservices, an API gateway or a new datastore without approval.
- Inside a module: router -> service -> repository. Routers hold no business logic. Services own transactions. Only repositories write queries.
- A module uses another module's service, never its repository or tables directly.
- Use async I/O throughout. Run Argon2 hashing and image processing off the event loop.
- PostgreSQL is the source of truth. Losing Redis must not lose business data.
- Enqueue jobs only after commit, through the outbox table. Jobs are idempotent and carry IDs, not personal data.

## Security: never break these

- Deny by default. Every endpoint declares its access: public, visitor, superadmin or webhook. A test fails if one does not.
- Every endpoint except health checks and payment webhooks requires the frontend service token.
- Trust the forwarded client IP only on requests with a valid service token.
- No HTTP endpoint may create a superadmin or grant that role.
- Visitor and superadmin sessions use separate tables, token prefixes and dependencies.
- Store only hashes of session, reset and verification tokens. Compare secrets in constant time.
- Auth responses never reveal whether an account exists, in content or in timing.
- Never log passwords, tokens, TOTP codes, authorization headers or full payment payloads.
- Never accept price, total, role, status or owner ID from the client. Use separate request and response schemas; reject unknown fields.
- Visitors reach only their own records. Return 404 for anyone else's.
- Parameterised queries only.

## Data

- UUIDv7 primary keys, `timestamptz` in UTC, money as integer minor units plus currency.
- Enforce rules with database constraints as well as application code.
- Every schema change is an Alembic migration that has been reviewed and tested up and down.

## Working method

- Use the superpowers skills for planning, TDD, debugging and verification when they are available.
- Write tests first for auth, permissions, bookings and payments. Integration tests use real PostgreSQL and Redis, not SQLite or fakes.
- Verify library versions and APIs against current documentation before adding a dependency.
- Do not change the API contract silently. Propose the change and list the frontend impact.
- Run `make check` and show the result before saying a step is done. State what is unverified.
- Never put real secrets in code, tests, fixtures or commits.
