# ShopCoin Final Remediation Review

**Review date:** 2026-12-11
**Scope:** review of the 19 remediation files listed below, plus read-only comparison with the current working tree.
**Actions:** no application code changed; no VPS access, service installation, database migration, deployment, commit, or push. Relevant tests used SQLite’s temporary Django test database.

## Review results

| # | Review item | Result | Findings |
|---|---|---|---|
| 1 | Existing ShopCoin functionality not accidentally broken | **PASS (local test evidence)** | The focused tests and previous full local suite passed. The remediation adds settings validation, health routes, backup tooling, docs, and service preparation. No wallet, rewards, billing, transactions, customer login, or WhatsApp production service implementation files were changed. This is regression evidence, not proof of every production integration. |
| 2 | Wallet, coins, billing, transactions and WhatsApp flows remain unchanged | **PASS** | No models or runtime business services in these areas were changed. `notifications/test_whatsapp_worker.py` has a test-only DB connection cleanup adjustment; it does not change the worker implementation. Full local suite previously passed. |
| 3 | Phone-number-only customer login remains exactly as requested | **PASS** | No customer login form, view, backend, or authentication behavior was changed. The known account-takeover risk remains explicitly accepted by the user. |
| 4 | Production settings preserve local development | **PASS** | Effective local settings were verified as SQLite, `DEBUG=true`, production mode false. `manage.py check` and production-settings tests passed. Production configuration is strict when marked production or when debug is disabled. |
| 5 | Backup command never overwrites/deletes existing backups | **PASS (local safety tests)** | Each invocation atomically claims a new timestamped backup-set directory with exclusive `mkdir`; an existing set name fails closed. SQLite creates the database file with exclusive `xb` before opening it in `mode=rw`; PostgreSQL streams `pg_dump` output into an exclusively created file; ZIP uses exclusive creation. Failed runs retain an `INCOMPLETE` marker and do not delete an earlier backup. Collision, concurrent creation, database failure, and media failure tests pass. |
| 6 | Windows service installation script is correct for Windows Server 2022 | **PASS (static review; host validation pending)** | The script accepts three configurable, distinct virtual-service-account or domain gMSA names, disallows password parameters, configures each identity, keeps existing-service refusal checks, and sets bounded NSSM console/window/thread waits. PowerShell AST parsing passes. It was deliberately not run with `-Apply`; actual Windows Server 2022/NSSM behavior and service ACLs still need staging validation. |
| 7 | Caddy/Daphne ports and paths align | **PASS (configuration review; Caddy validation unavailable)** | Caddy proxies to `127.0.0.1:8000`, matching Daphne’s loopback bind. The installer passes its `LogDirectory` as `SHOPCOIN_CADDY_LOG_FILE` to the Caddy service, and the example Caddyfile uses that variable for access logs. Documentation now copies the actual `Caddyfile.example` to the configured working `Caddyfile`. No local Caddy binary was available, so `caddy validate` could not be run. |
| 8 | WhatsApp worker starts and shuts down safely | **PASS (application and configured stop path)** | The worker handles SIGINT/SIGTERM, stops claiming messages, releases unstarted claims, and quarantines ambiguous in-flight sends. The installer now gives Daphne and the worker a 20-second console stop wait plus bounded 5-second window/thread fallbacks; sender HTTP timeouts are 3.05-second connect and 20-second read. Actual SCM/NSSM signal delivery and graceful shutdown still need to be exercised on Windows Server staging. |
| 9 | Requirements lock matches requirements and Python 3.13 | **PASS locally; clean-machine install not independently established** | Runtime is Python 3.13.15. `pip check` passed, `pywebpush` imported, and `pip install --dry-run --no-index -r requirements.txt -c requirements-lock.txt` exited 0 against the installed environment. The lock constrains the dependencies used locally. A fresh clean Windows 3.13 install/build remains a release check; the current dry run uses already-installed packages. |
| 10 | No secrets, `.env` files, or credentials in remediation files | **PASS** | The 19-file remediation set contains no `.env` file or actual provider/database credentials. Tests and documentation use fake or placeholder values. `config/settings.py` retains the pre-existing development-only fallback key; production validation rejects weak/unset production keys. No credential value was printed during review. |
| 11 | PostgreSQL/Redis checks avoid accidental production writes | **PASS with read-only caveat** | Tests ran with effective SQLite settings and did not target production. Health checks issue only `SELECT 1` against the configured Django database and `PING` against configured Redis; they do not migrate or mutate application data. They intentionally probe whichever services are configured for the process, so do not run them locally with production URLs unless a read-only production connectivity probe is intended. No runtime service probe was invoked during this review. |
| 12 | Documentation matches implementation | **PASS (local path review)** | PowerShell examples now use `Set-Location` and executable-relative ` .\...` paths. The runbook copies `Caddyfile.example` only when a working `Caddyfile` does not already exist, sets the log environment variable for validation, describes installer-provided log configuration and service-account parameters, and documents backup-set folders plus `COMPLETE`/`INCOMPLETE` markers. The example uses the known VPS project root `C:\Projects\shopcoin`; actual Caddy/NSSM install paths still need host confirmation. |

## Follow-up fixes for the four failed items

The user authorized fixes only for review items 5–8 and 12. The customer login/authentication code, wallet, coin, bill, transaction, and WhatsApp runtime business logic remain untouched.

- `core/management/commands/backup_shopcoin.py`: reserves each backup set using atomic exclusive directory creation; uses exclusive file creation for SQLite, PostgreSQL streaming output, and media archives; marks sets `COMPLETE` only when all requested outputs succeed and leaves an `INCOMPLETE` marker on failures. It does not delete an existing backup.
- `core/test_backup_command.py`: adds collision-preservation, simultaneous-creator, database-failure, and media-failure tests.
- `deploy/windows/Install-ShopCoinServices.ps1`: adds configurable per-service virtual-service-account/gMSA parameters, disallows reusable passwords, configures bounded NSSM stop waits, and exports the selected Caddy access-log path to Caddy.
- `deploy/windows/Caddyfile.example`: reads `SHOPCOIN_CADDY_LOG_FILE` rather than using a hard-coded path.
- `docs/windows-vps-production.md`: fixes PowerShell invocations, uses the previously specified VPS checkout path `C:\Projects\shopcoin`, shows the Caddyfile copy step, and explains the shared log-path and account configuration.
- `SHOPCOIN_FINAL_REVIEW.md`: this updated review.

NSSM's stop-method timeout names/semantics were checked against its [official usage documentation](https://nssm.cc/usage); service account configuration syntax was checked against [Microsoft's `sc.exe config` documentation](https://learn.microsoft.com/en-us/windows-server/administration/windows-commands/sc-config). Caddy's pre-parse environment substitution was checked against [Caddyfile concepts](https://caddyserver.com/docs/caddyfile/concepts).

## Files reviewed (19 remediation files)

1. `.gitignore`
2. `README.md`
3. `config/production.py`
4. `config/settings.py`
5. `config/test_production.py`
6. `config/urls.py`
7. `core/health.py`
8. `core/runtime_health.py`
9. `core/management/commands/backup_shopcoin.py`
10. `core/management/commands/check_runtime_services.py`
11. `core/test_backup_command.py`
12. `core/test_health.py`
13. `deploy/windows/Caddyfile.example`
14. `deploy/windows/Install-ShopCoinServices.ps1`
15. `docs/windows-vps-production.md`
16. `notifications/test_whatsapp_worker.py` (test-only change; file was already dirty)
17. `requirements.txt`
18. `requirements-lock.txt`
19. `SHOPCOIN_PRODUCTION_REMEDIATION_REPORT.md`

The working tree also contains pre-existing unrelated modifications/untracked items (`core/admin_whatsapp.py`, `core/test_whatsapp_admin.py`, `static/css/design-system.css`, `SHOPCOIN_PRODUCTION_AUDIT.md`, and `shopcoin.zip`). They were preserved and not included in this review’s 19-file remediation set.

## Checks run for this review

- Verified effective Django database engine and modes without printing a URL: SQLite, debug true, production mode false.
- Focused: `python manage.py test core.test_backup_command config.test_production core.test_health notifications.test_whatsapp_worker`: **32 tests run; 31 passed, 1 skipped; 0 failures/errors**. The skipped case is PostgreSQL-only concurrency coverage and was not executed against production.
- Full: `python manage.py test`: **327 tests run; 319 passed, 8 skipped; 0 failures/errors**.
- `python manage.py check`: passed.
- `python manage.py makemigrations --check --dry-run`: passed; no changes detected.
- `python -m pip check`: passed.
- `pip install --dry-run --no-index -r requirements.txt -c requirements-lock.txt`: exit 0 using the installed Python 3.13 environment.
- `git diff --check`: exit 0; Git printed line-ending conversion warnings for existing files only.
- PowerShell AST parser check passed for the installer and all six PowerShell documentation snippets; the installer was not executed with `-Apply` and no services were registered.
- Caddy executable was not found on PATH, so `caddy validate` was unavailable.
- Prior isolated Neon test-branch checks are documented in `SHOPCOIN_PRODUCTION_REMEDIATION_REPORT.md`. No PostgreSQL connection was made for this review.

## Remaining blockers

1. Validate the installer, selected virtual service accounts/gMSAs, ACLs, stop delivery, Caddy log directory, and final Caddyfile on a disposable Windows Server 2022 staging host. The installer was not applied here. The runbook example uses the previously specified `C:\Projects\shopcoin` path; verify that checkout and the actual Caddy/NSSM binary locations before running any command.
2. Install or locate the Caddy binary in the target staging environment and run `caddy validate` with `SHOPCOIN_CADDY_LOG_FILE` set to the intended log path.
3. Complete the release rehearsal against a clean staging PostgreSQL database and intended Redis service. No production migration is approved by this review.
4. Configure durable media and verified off-host database/media backups; rehearse restore into new isolated destinations. Email, Web Push VAPID, and Meta/WhatsApp production configuration remain environment-specific.
5. The phone-number-only customer authentication risk remains explicitly accepted; do not change it without a separate user decision.

## Exact next deployment steps

1. Validate the installer, account rights, bounded shutdown behavior, and Caddy config/log path on Windows Server staging; run `caddy validate` there.
2. Configure staging production-style environment values in protected settings and confirm no secret values enter Git.
3. Create and verify a new backup set. Restore only into a new isolated staging database and media directory; confirm counts and sample uploads.
4. Run checks and review migration plan; apply migrations only to staging. Run the full suite plus PostgreSQL concurrency tests against staging and exercise Redis/WebSockets.
5. Inspect the actual `C:\Projects\shopcoin` VPS checkout, service inventory, Windows accounts/ACLs, Caddy/NSSM versions, firewall, certificates, and media paths. Do not assume they match this local project.
6. For production, obtain explicit approval, take a fresh verified backup, deploy through the agreed release process, and run production migrations only after separate explicit authorization. Monitor health, billing, wallet, redemption, notifications, and worker state.

**Review conclusion:** remediation is useful and local tests pass, but production deployment should wait until the identified backup, documentation, and Windows service blockers are resolved and a staging rehearsal is complete.
