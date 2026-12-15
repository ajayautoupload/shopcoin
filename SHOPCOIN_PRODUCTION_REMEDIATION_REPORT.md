# ShopCoin Production Remediation Report

**Review scope:** local checkout only (`C:\Users\offic\OneDrive\Desktop\shop`)
**Branch at review:** `main`
**Deployment status:** not deployed; no commit or push performed.

## Summary

Production safeguards, runtime probes, backup tooling, dependency pins, and Windows service preparation were added. The local full Django suite and static checks pass. A separate Neon PostgreSQL test branch was used for migration and concurrency checks. This is **not a production-readiness sign-off**: production environment values, durable storage, email/provider setup, actual VPS services, off-host backups, and a clean staging release rehearsal remain to be completed.

The requested customer authentication behavior was left untouched. The existing phone-number-only customer login remains an explicitly accepted account takeover/security risk at the user's direction.

## Changes made

### Production configuration

- Added `config/production.py` to validate environment values without echoing them.
- Updated `config/settings.py` to require production mode to explicitly set `DJANGO_DEBUG=false`, use a strong externally supplied `DJANGO_SECRET_KEY`, PostgreSQL, TLS Redis (`rediss://`), explicit non-wildcard allowed hosts, and HTTPS CSRF origins whose hosts are allowed.
- Enabled HTTPS redirect, secure session/CSRF cookies, forwarded HTTPS proxy handling, and conservative HSTS defaults. HSTS subdomain and preload flags remain off until every affected hostname has been checked for HTTPS.
- Kept local SQLite and local development defaults intact.
- Added validation tests in `config/test_production.py`.

### Runtime and Channels/Redis

- Added secret-safe `/healthz/` liveness and `/readyz/` readiness endpoints in `core/health.py` and `config/urls.py`.
- Added `core/runtime_health.py` and `core/management/commands/check_runtime_services.py`. The command and readiness endpoint report booleans/status only. The Redis probe uses a 3-second connect/read timeout and PING; it does not print the URL.
- Kept the current `channels_redis` backend and `REDIS_URL` wiring. Production settings fail closed if TLS Redis is absent.
- Added endpoint/probe tests in `core/test_health.py`.

### Database and backup preparation

- No application schema migration was required or created.
- Added `core/management/commands/backup_shopcoin.py`. It creates new backups only, refuses overwrite and media-directory output, supports SQLite's online backup API and PostgreSQL `pg_dump`, and archives existing media without deleting source files.
- Added temporary-directory tests in `core/test_backup_command.py` proving backup creation and source preservation.
- Added `/backups/` to `.gitignore` and documented non-destructive backup/restore steps in `docs/windows-vps-production.md`.
- No local development database, production database, or production data was reset, flushed, deleted, or overwritten. No production migration was run.

### Windows VPS preparation

- Added `deploy/windows/Install-ShopCoinServices.ps1`, a preflight-first NSSM service registration script for Caddy, Daphne, and the WhatsApp outbox worker. It requires explicit paths, refuses existing service names, configures automatic start/restart and rotated logs, and only registers services when `-Apply` is passed. It does not start services.
- Added `deploy/windows/Caddyfile.example` and the Windows operations runbook.
- Parsed the PowerShell script successfully. The script was not run with `-Apply`; the VPS was not contacted or modified. Actual `C:\Projects\shopcoin` files/services/configuration were not available for inspection in this local task.

### Dependencies and project documentation

- Pinned the existing `pywebpush` dependency to `2.5.0` in `requirements.txt`.
- Added `requirements-lock.txt` with exact package versions for the audited Python 3.13 environment. The dependency install completed in the local virtual environment, `pywebpush` imported, and `pip check` passed.
- Updated `README.md` and `docs/windows-vps-production.md` to describe Windows + Daphne + Caddy, production environment requirements, media persistence, backups, health checks, and remaining provider configuration.

### PostgreSQL concurrency test helper

- `notifications/test_whatsapp_worker.py` was already modified before this remediation. A narrow test-only adjustment was made so threaded worker tests explicitly close Django connections in each thread (`connections.close_all()`), preventing the PostgreSQL test database teardown from being blocked by lingering connections. It does not change production worker behavior.

## Exact files changed by this remediation

- `.gitignore`
- `README.md`
- `config/production.py`
- `config/settings.py`
- `config/test_production.py`
- `config/urls.py`
- `core/health.py`
- `core/runtime_health.py`
- `core/management/commands/backup_shopcoin.py`
- `core/management/commands/check_runtime_services.py`
- `core/test_backup_command.py`
- `core/test_health.py`
- `deploy/windows/Caddyfile.example`
- `deploy/windows/Install-ShopCoinServices.ps1`
- `docs/windows-vps-production.md`
- `notifications/test_whatsapp_worker.py` (pre-existing dirty file; only test connection cleanup was adjusted)
- `requirements.txt`
- `requirements-lock.txt`
- `SHOPCOIN_PRODUCTION_REMEDIATION_REPORT.md`

Pre-existing changes were preserved. At task start, the working tree also contained modified `core/admin_whatsapp.py`, `core/test_whatsapp_admin.py`, and `static/css/design-system.css`, plus untracked `SHOPCOIN_PRODUCTION_AUDIT.md` and `shopcoin.zip`. Those were not edited or discarded. The initial `notifications/test_whatsapp_worker.py` change was preserved and received only the test-helper adjustment described above. No `.env` file was staged or modified.

## Verification results

### Local Windows / SQLite

| Check | Result |
|---|---|
| Focused production, health, backup tests | **15 passed**, 0 failed, 0 skipped |
| Full `python manage.py test` | **323 tests run: 315 passed, 8 skipped**, 0 failed/errors, 478.146 seconds |
| `python manage.py check` | Passed; no issues |
| `python manage.py makemigrations --check --dry-run` | Passed; no changes detected |
| `python -m compileall -q config core notifications transactions` | Passed |
| `python -m pip check` | Passed; no broken requirements |
| `pywebpush` import | Passed |
| `git diff --check` | Passed; only Git line-ending conversion warnings for existing files |
| PowerShell parser check | Passed |

The eight skipped full-suite tests include cases requiring PostgreSQL or platform-specific Channels behavior. No real WhatsApp message was sent.

### Isolated Neon PostgreSQL test branch

- Confirmed the `WHATSAPP_TEST_DATABASE_URL` endpoint was a direct, SSL-required Neon endpoint for the `shopcoin-whatsapp-test` branch, not the production database. The URL and credentials were not printed.
- Django's test runner applied migrations only to its temporary test database. Migrations completed successfully; the branch's base database was not migrated.
- Four PostgreSQL redemption concurrency tests passed.
- The WhatsApp worker concurrency tests initially left thread connections open, preventing teardown. After fixing the test helper, both worker concurrency tests passed and their temporary test database was destroyed successfully.
- One temporary database from the earlier failed teardown remains on the **test branch**: `shopcoin_audit_test_48b603aff82b4fce828b96c35fae2663`. It was verified to have no active sessions and was intentionally not deleted. No production database was touched. The owner may remove this empty test-only database after confirming its identity.
- The complete 323-test local regression suite ran on SQLite. A clean full regression run against a fresh PostgreSQL staging database is still recommended before release.

## Redis and WebSocket status

- Settings use `channels_redis.core.RedisChannelLayer` when `REDIS_URL` exists; production requires a TLS `rediss://` URL. Development retains the in-memory fallback.
- `check_runtime_services` performs bounded DB and Redis connectivity checks and emits only `database_ready`/`redis_ready` booleans.
- A prior secret-safe read-only probe against the configured Upstash Redis returned database-ready and Redis-ready as true. The health readiness test uses mocks; the full suite does not need the external Redis service.
- Redis endpoint availability was verified, but no sustained WebSocket load, failover, reconnect, or VPS network test was run. Production deployment still needs an external `/readyz/` monitor and worker-heartbeat monitoring.

## Media, backup, and restore status

- Production warns and uses filesystem media when R2 is absent or incomplete. That fallback is temporary when its disk is ephemeral and is not represented as durable storage.
- The backup command was exercised against temporary test SQLite/media fixtures only. It created a database backup and media archive and preserved the source data.
- No real production backup was taken, uploaded off-host, or restored. Before release, configure complete R2 or a persistent media volume, take encrypted/off-host database and media backups, and rehearse restore into a new isolated staging database and directory.

## Windows service readiness

- The runbook and installer are preparation artifacts only. The installer was syntax-checked but not applied; no services were installed or changed.
- The VPS checkout, installed Caddy/NSSM binaries, service identities, ACLs, firewall, certificates, and actual Caddy config were not independently inspected in this local checkout. Reconcile the paths and service state on the VPS before applying the script.
- Configure least-privilege identities and secret ACLs, verify `caddy validate`, then register/start and monitor Caddy, Daphne, and `process_whatsapp_outbox` as separate services.

## Remaining manual configuration and risks

1. Set production `DJANGO_ENV=production`, explicit `DJANGO_DEBUG=false`, strong external `DJANGO_SECRET_KEY`, explicit allowed hosts/HTTPS CSRF origins, PostgreSQL `DATABASE_URL`, and TLS `REDIS_URL`. Do this in the target service's protected environment, not source files.
2. Run a release rehearsal and the full regression/concurrency suite against a clean staging PostgreSQL database. Review `showmigrations` and `migrate --plan`; take a verified backup. Production migration requires separate explicit approval.
3. Choose durable media: complete R2 configuration or persistent media storage with retention and off-host backups. Test a restore before moving existing uploads.
4. Email currently uses the console backend; configure an email provider only if required. Web Push remains disabled until the three VAPID values are configured; the dependency is present and pinned.
5. Review all WhatsApp credentials, permissions, templates, webhook settings, and retry policy in the target environment; no Meta account or live delivery verification was performed here.
6. Verify HTTPS on every hostname before enabling HSTS subdomains or preload. The conservative settings intentionally avoid those flags until then.
7. Inspect and reconcile actual VPS service state before using the prepared Windows installer.
8. **Accepted authentication risk:** the phone-number-only customer login is unchanged as explicitly requested. A person who knows a customer's phone number may be able to access that account. No OTP, password, phone verification, or other authentication step was added.

## Conclusion

The local remediation and tests are complete, but ShopCoin is **not yet verified production-ready**. Staging rehearsal, durable media/backup setup, protected production environment configuration, and actual Windows VPS service verification remain. No deployment, commit, push, production migration, production data operation, or live customer message was performed.
