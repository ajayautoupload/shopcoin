# ShopCoin Production Readiness Audit

**Audit date:** 10 December 2026
**Scope:** Read-only audit of the local checkout, except for this report file. No application code, database, migration, service, environment variable, or production setting was changed.

## Executive status

**Not production-ready for the described Windows VPS based on evidence available.** The local project is healthy enough to pass its current SQLite test suite, but that does not establish safe production operation. In particular:

1. Customer login currently authenticates with a phone number alone. Anyone who knows a customer's number can take over that customer session. This is a critical account security risk.
2. The local project is configured for development: `DEBUG=True`, a development fallback secret key, and SQLite. SQLite does not provide the row-level locking required by the wallet, redemption, and concurrent billing paths.
3. The VPS checkout at `C:\Projects\shopcoin` was not present/accessible from this machine. Windows Service Control Manager access was denied. VPS environment variables, installed code, services, Caddy configuration, live Redis, HTTPS, and production database were therefore **not verified**.
4. The local code has no repository-provided Windows service setup for Daphne, Caddy, or the WhatsApp worker. The local Bash startup scripts are not a Windows Server service configuration.

This report distinguishes observed local state from unknown VPS state. It does not certify that production is secure or functioning.

## Critical issues

### C1. Customer account takeover by phone-number-only login

`accounts/forms.py` (`CustomerLoginForm`) accepts a mobile number without a password, OTP, or other proof that the visitor controls that number. `accounts/views.py` resolves the customer user and logs that user in. This permits unauthorized access to that customer's bills, wallet, and other account-scoped data when a phone number is known.

**Required before production:** choose and implement an authentication proof appropriate to the product, with rate limiting and abuse controls. This audit made no login changes. The earlier product request to avoid OTP is a product constraint that conflicts with secure remote account authentication and needs an explicit product/security decision.

### C2. SQLite is unsuitable for concurrent production financial writes

The local database is SQLite. Wallet, redemption, and related transaction services rely on atomic transactions and `select_for_update`/row locking for concurrency safety. SQLite does not implement PostgreSQL-style row-level locks; the repository explicitly skips concurrency tests unless the database vendor is PostgreSQL.

**Required before production:** use PostgreSQL for production financial writes; run migrations and PostgreSQL concurrency/regression tests against a dedicated non-production database first. No database migration was run against a production database during this audit.

### C3. Production VPS state could not be inspected

The requested VPS path `C:\Projects\shopcoin` did not exist in the accessible local context. A Windows service query was rejected by the Service Control Manager. Consequently, this audit cannot confirm the VPS branch/revision, `.env`, database, Redis connection, Caddyfile, service definitions, firewall, backup job, or actual deployed behavior.

**Required before production sign-off:** run a separately authorized audit from the VPS or provide a read-only way to inspect those items. Do not infer VPS state from this local checkout.

## High-priority issues

### H1. Unsafe defaults and production mode split in settings

In `config/settings.py`:

- `DJANGO_DEBUG` defaults to `true`. A forgotten production variable therefore enables debug mode.
- When `DJANGO_SECRET_KEY` is absent in debug mode, a hardcoded development fallback is used. The local environment has no configured `DJANGO_SECRET_KEY`, so the fallback is active locally. With debug disabled, settings do fail if the secret is absent, which is safer.
- A blank/unset `DATABASE_URL` silently selects SQLite, even with `DEBUG=False`; there is no explicit production database guard.
- `IS_PRODUCTION` also considers the Render marker, but HTTPS redirects, secure cookies, and HSTS are gated on `DEBUG`, not on `IS_PRODUCTION`. A Render-like environment with `DJANGO_DEBUG=true` could therefore run without those protections.
- `ALLOWED_HOSTS` and CSRF origins include the ShopCoin domains. `SECURE_PROXY_SSL_HEADER` is configured for forwarded HTTPS when debug is off.
- HSTS defaults to 3600 seconds. A simulated deploy check reports missing `SECURE_HSTS_INCLUDE_SUBDOMAINS` and `SECURE_HSTS_PRELOAD`; enable them only after confirming every covered hostname is HTTPS-only.

The local `.env` was inspected without displaying values. It sets `DJANGO_DEBUG=true`, has an empty `DATABASE_URL`, and no `DJANGO_SECRET_KEY`. It also contains service configuration, so it must not be copied to the VPS as production configuration. No values are reproduced here.

### H2. Redis configuration is plausible locally, but not connectivity-verified

`config/asgi.py` routes HTTP and WebSocket traffic through Django Channels. WebSockets use `AuthMiddlewareStack` and `AllowedHostsOriginValidator`; `notifications/consumers.py` checks authentication and conversation/customer/shop ownership. The configured channel backend is `channels_redis.core.RedisChannelLayer`.

The local `.env` Redis URL uses `rediss` and an Upstash hostname, which is the expected TLS URL shape. The live service was not contacted, and the VPS environment was inaccessible, so DNS, TLS handshake, credentials, capacity, and runtime connection are unverified. Production startup expects Redis when production mode is recognized.

### H3. Persistent media is not configured locally

`core/media_storage.py` and `config/settings.py` enable object storage only when the required bucket, access key, secret, endpoint, and custom-domain settings are all present. The local configuration has those required values empty, so local development uses filesystem media. Production code warns and falls back to temporary local media when R2 is not fully configured. Such files can be lost when an instance is replaced unless the VPS disk is persistent and backed up.

No media backup or restore procedure was found. Production needs durable media storage or a documented persistent-volume and backup plan, plus a tested restore.

### H4. Worker exists in code but no Windows service registration was found

`notifications/management/commands/process_whatsapp_outbox.py` invokes the outbox worker in `notifications/whatsapp_worker.py`. The worker batches/claims messages, uses database locking where supported, tracks heartbeat, handles graceful shutdown, and recovers stale work conservatively. It also avoids blind retries after ambiguous outcomes. This is useful application logic, but a command existing in the repository does not run it continuously.

No repository Windows service definition or Task Scheduler setup was found. A durable WhatsApp outbox requires an always-on worker process independent from web requests. Any reminder/periodic command also needs an explicitly configured scheduler if that feature is expected to run.

### H5. Windows startup scripts and deployment documentation disagree

`start.sh` is a Bash/Render-style startup script that runs migrations and starts Daphne. `build.sh` installs dependencies and runs `collectstatic`. They are not Windows service definitions. `README.md` describes Gunicorn/WSGI startup, which does not match the ASGI/Daphne script. `gunicorn` is present in the dependency set but is not the appropriate Windows ASGI service entry point.

No `Caddyfile`, Windows service scripts, or Render service manifest was found in the inspected local project. The user reports manual Caddy/Daphne HTTPS works, but this audit could not verify that claim or any boot-time behavior.

## Medium-priority issues

### M1. Dependency reproducibility and local optional dependency gaps

`requirements.txt` uses broad version ranges rather than a fully resolved lock/constraints file. `pip check` reported no broken installed requirements, but `pywebpush` is listed in requirements and was not installed in the active local virtual environment. `notifications/push.py` handles an unavailable package by skipping Web Push with a warning, and local VAPID settings are absent, so Web Push is disabled in this checkout.

Before deployment, build/test from a clean environment using the intended dependency lock and verify that optional features expected in production have their packages and configuration.

### M2. Incomplete routes are visible in URL configuration

`shops/urls.py` maps shopkeeper coin and notification entries to placeholder views. `customers/urls.py` includes a customer scan placeholder. Verify that these routes are intentionally unavailable or finish them before advertising them as functioning production features.

### M3. Email is not configured for delivery

`config/settings.py` uses the console email backend. Password reset or other email-dependent flows will not deliver email through a provider under this configuration.

### M4. Backups and recovery are not evidenced

No database/media backup script, scheduled backup configuration, retention policy, or restore drill was found. A production service needs encrypted off-host backups, retention, and periodic restore verification. SQLite would additionally need a consistent backup method if retained for any non-production instance.

### M5. Keep untracked archive out of release artifacts

The existing untracked `shopcoin.zip` was left unchanged. It contains 504 members and `.env.example`/`.env.example.backup` entries, but no database or media files. The archive scan found no token/credential/private-key pattern matches. It is not a substitute for a reviewed release artifact; explicitly exclude it from any future stage/publish operation unless intended.

## Verified local protections and behavior

- Customer/shopkeeper views generally use Django authentication and role/ownership checks; customer bill and conversation access is scoped to the authenticated account and connected/owning shop.
- CSRF middleware is active. WhatsApp webhook POST is intentionally CSRF-exempt but checks `X-Hub-Signature-256` using the configured Meta app secret; GET verification uses constant-time token comparison.
- WhatsApp bill messaging checks existing consent and phone validity, queues the outbox after bill commit, and does not roll back a saved bill if provider sending fails. Message idempotency and delivery status handling are present. This does not establish that production Meta credentials/template/account are valid.
- In-app notifications are persisted separately and are not dependent on successful WhatsApp delivery.
- Wallet/redemption code uses transactional services and ledger/audit records; these protections still require PostgreSQL for the concurrency guarantees asserted by the code.
- Static files use WhiteNoise/manifest storage in non-debug configuration, with `STATIC_ROOT=staticfiles`; `build.sh` runs `collectstatic`.
- Secret-pattern scans of tracked files and the existing archive produced no matches. `.env` is ignored and not tracked. The report never includes secret values.

## Local and VPS configuration status

| Area | Local checkout (verified) | VPS `C:\Projects\shopcoin` |
|---|---|---|
| Code/config | Present; branch `main`, HEAD `ed08ac1` | Not accessible; unknown revision |
| Django mode | `DEBUG=True`; development fallback secret in use | Unknown |
| Database | SQLite; integrity check `ok`; WhatsApp table exists | Unknown; not inspected |
| Migrations | All shown applied locally; no drift | Unknown |
| Redis | `rediss` Upstash URL shape configured; no connection test | Unknown |
| Channels/Daphne | ASGI routing configured in code | Running state not verified |
| Static/media | WhiteNoise configured; local filesystem media; R2 incomplete | Unknown |
| Caddy/HTTPS | No Caddyfile found locally; user reports manual HTTPS | Not independently verified |
| Windows services | No service definitions found; service query denied | Unknown |
| WhatsApp | Sender/outbox code present; local config has WhatsApp variables | Production environment/account not inspected |

## Checks and results

All test-side variables for external services were blanked in an isolated child process. Django tests used a temporary SQLite test database and temporary media directory; the real local database and `.env` were not used for test writes. WhatsApp/API behavior was mocked; no live WhatsApp message was sent.

| Check | Result |
|---|---|
| `python manage.py check` | Passed: no issues identified. A temporary empty Redis setting was used for the local check, which emits the expected in-memory channel-layer warning. |
| `python manage.py check --deploy` (synthetic settings only) | Exit 0; warnings `security.W005` (HSTS subdomains) and `security.W021` (HSTS preload), plus the expected warning that persistent media is not configured. This did not connect to production services. |
| `python manage.py showmigrations` | All migrations displayed as applied across local apps, including `accounts`, `notifications`, and `wallet`. |
| `python manage.py migrate --plan` | No planned migration operations. This was read-only; no migration was applied. |
| `python manage.py makemigrations --check --dry-run` | Passed: no model changes detected. |
| `python manage.py test` | **308 passed, 8 skipped, 0 failures, 0 errors** in 1700.003 seconds. |
| `python -m compileall .` equivalent AST audit | 166 project Python files parsed; 0 syntax errors. |
| `pip check` | Passed: no broken requirements reported. This does not mean every listed optional package is installed; `pywebpush` was absent from the active environment. |
| SQLite integrity check | `ok`; local database was not modified. |
| Tracked secret-pattern scan | 0 matches. Values were not printed. |
| `git diff --check` | Passed. Git emitted line-ending conversion warnings for pre-existing edited files; no whitespace errors. |

The eight skips are environment-specific websocket/concurrency tests: Windows-only Channels communication constraints and PostgreSQL-only lock/concurrency coverage. Therefore, concurrency safety on PostgreSQL remains unverified by this local run.

## Files to review/change before production

No application file was modified by this audit. The following are change targets, in priority order:

| File/configuration | Why it needs review/change |
|---|---|
| `accounts/forms.py`, `accounts/views.py` | Replace phone-number-only customer authentication with proof of account control and abuse controls. |
| `config/settings.py` | Make production fail closed: require explicit `DEBUG=False`, a strong externally supplied secret, PostgreSQL, Redis, correct host/origin settings, and production security flags based on the production environment. |
| Production environment/secret store | Configure distinct production secrets and service URLs with restrictive Windows ACLs; do not copy local `.env`. |
| `requirements.txt` plus a lock/constraints file | Reproducible dependency install; ensure expected optional packages are installed and tested. |
| `README.md` | Correct WSGI/Gunicorn instructions to the actual ASGI/Daphne deployment. |
| New Windows service definitions/runbook (not present) | Run Caddy, Daphne, and the WhatsApp worker at boot with restart policy, least privilege, log rotation, and health monitoring. |
| Caddy configuration on VPS (not available) | Verify domain/TLS, reverse proxy to loopback-only Daphne, WebSocket upgrade, forwarded headers, and only expose required ports. |
| Database/media backup configuration (not found) | Add encrypted backups, retention, monitoring, and a tested restore process. |
| `shops/urls.py`, `customers/urls.py` | Decide whether placeholder routes should be implemented or clearly unavailable. |
| Email settings in `config/settings.py` | Configure a real provider if email-dependent user flows are expected. |

These are recommendations, not changes made during this read-only audit.

## Recommended Windows VPS topology

Subject to verifying the actual VPS paths and installed service manager, use separate automatically-started services under a restricted service account:

1. Caddy listens on public ports 80/443 and proxies HTTPS/WebSocket traffic to `127.0.0.1:8000`.
2. Daphne runs the ASGI application bound only to loopback, for example:
   `C:\Projects\shopcoin\venv\Scripts\python.exe -m daphne -b 127.0.0.1 -p 8000 config.asgi:application`
3. The WhatsApp outbox worker is a separate long-running service:
   `C:\Projects\shopcoin\venv\Scripts\python.exe manage.py process_whatsapp_outbox`
4. Configure automatic start, restart-on-failure, graceful stop, and separate rotated logs. Do not run long-lived workers in an interactive login session.
5. Use PostgreSQL and Redis over TLS, with credentials supplied through protected service environment/configuration. Do not expose Daphne or Redis to the public network.

This is a recommended design only. The audit did not create services, inspect the real Caddy configuration, or make VPS changes.

## Production readiness checklist

- [ ] Resolve the customer account takeover risk with a secure account-control check and rate limiting.
- [ ] Confirm and inspect the actual VPS checkout, branch/revision, environment, firewall, and service accounts.
- [ ] Make production settings fail closed: explicit debug off, strong secret required, PostgreSQL required, Redis required, host/origin allowlist verified.
- [ ] Verify HTTPS proxy headers and secure session/CSRF cookies; validate HSTS safely after all hostnames are HTTPS-only.
- [ ] Provision production PostgreSQL, rehearse additive migrations on a staging clone, and run PostgreSQL-specific concurrency/migration tests.
- [ ] Configure encrypted off-host database and media backups and complete a restore drill.
- [ ] Verify Redis TLS/connectivity and Channels behavior with the real service, without exposing its URL.
- [ ] Configure durable media storage or persistent disk and backup; verify upload/download after service restart.
- [ ] Install and pin tested dependencies from a clean environment; verify Web Push packages/config only if Web Push is intended.
- [ ] Correct deployment documentation and create reviewed Windows service definitions for Caddy, Daphne, and the outbox worker.
- [ ] Verify Caddy TLS renewal, reverse proxy, WebSockets, forwarded HTTPS headers, firewall, logs, and boot recovery on the VPS.
- [ ] Decide whether placeholder coin/notification/scan routes and console email are acceptable for launch.
- [ ] Verify Meta account, approved template, consent handling, webhook, and outbox in a staging/test recipient environment; no real customer message is part of this audit.
- [ ] Run release smoke checks and security review on staging before production deployment.

## Audit limits

The audit did not access `C:\Projects\shopcoin`, production `.env`, production database, live Redis, Caddy, Windows service configuration, Render, or Meta dashboards. It did not send messages, apply migrations, install packages, change code, or deploy. Production readiness cannot be confirmed until these inaccessible areas and the critical/high issues above are resolved and verified.
