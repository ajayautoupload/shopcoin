# ShopCoin Windows VPS Operations Runbook

This is a reviewed deployment template for Windows Server 2022, Daphne/ASGI, Caddy, PostgreSQL, and Redis. It does not assert that the current VPS has these files or services. Reconcile paths and configuration against the actual server before using it.

## Production settings

Configure environment values outside Git and protect them with Windows ACLs. The application now fails startup unless production is explicit and uses a strong external key, PostgreSQL, TLS Redis, explicit hosts, and HTTPS CSRF origins.

Required values:

| Variable | Purpose |
|---|---|
| `DJANGO_ENV=production` | Explicit production marker. |
| `DJANGO_DEBUG=false` | Required explicitly when the production marker is present. |
| `DJANGO_SECRET_KEY` | Random private key, at least 50 characters; never store in source control. |
| `DJANGO_ALLOWED_HOSTS` | Comma-separated hostnames, e.g. `shopcoin.in,www.shopcoin.in`; no wildcard. |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | Comma-separated HTTPS origins matching allowed hosts. |
| `DATABASE_URL` | PostgreSQL URL. TLS is required by default in production. |
| `REDIS_URL` | `rediss://` TLS URL for Upstash or another TLS Redis service. |
| `DJANGO_SECURE_HSTS_SECONDS` | Start conservatively (default 3600), increase only after HTTPS validation. |

HSTS subdomain/preload flags default off intentionally. Enable them only after every affected hostname is HTTPS-only and preload eligibility has been reviewed. Caddy must terminate HTTPS and pass the accurate `X-Forwarded-Proto: https` header. Daphne should listen on loopback, not a public interface.

The current phone-number-only customer login is unchanged by this work at the user's explicit direction. It remains an accepted account-takeover risk; see the remediation report.

## PostgreSQL migration and concurrency procedure

Never point a test run at the production database. Before a release:

1. Create or select a dedicated staging PostgreSQL database/branch and verify its identity without printing its URL.
2. Take and verify an off-host backup.
3. From a deployment checkout, run `python manage.py check` and `python manage.py makemigrations --check --dry-run`.
4. Review `python manage.py showmigrations` and `python manage.py migrate --plan`.
5. Run migrations against staging with `python manage.py migrate --noinput`; then execute the full suite and PostgreSQL-only concurrency tests against that staging environment.
6. For production, take a fresh backup and obtain an explicit release/migration approval before running `python manage.py migrate --noinput`.
7. Observe health, logs, billing, wallet, redemption, and outbox after release. Do not automatically restore a database backup over production as a rollback.

The local project database is SQLite. Separately, the isolated `shopcoin-whatsapp-test` Neon branch was used for migration and concurrency checks: the PostgreSQL redemption concurrency tests (4 cases) and WhatsApp worker concurrency tests (2 cases) passed. The worker concurrency run initially exposed open thread connections during test teardown; the test helper now closes Django connections in each thread and the rerun passed. One empty temporary test database from the earlier failed teardown remains on that **test branch** (`shopcoin_audit_test_48b603aff82b4fce828b96c35fae2663`). It was verified to have no active sessions and deliberately left in place; no base-branch or production database was migrated. Production settings refuse SQLite when production mode is enabled. Before release, repeat the complete migration/concurrency/regression suite against the actual staging database.

## Runtime and health probes

From the project root, run the service check using the project virtual environment:

```powershell
Set-Location 'C:\Projects\shopcoin'
.\venv\Scripts\python.exe manage.py check_runtime_services
```

It reports database/Redis readiness booleans only and never prints URLs or credentials. HTTP probes:

- `/healthz/` is a low-cost process liveness endpoint.
- `/readyz/` checks database and Redis and returns only `ready`/`unavailable` (HTTP 200/503).

Use an external HTTPS monitor against `https://shopcoin.in/readyz/`. Do not configure an HTTP-only local probe through Django's production HTTPS redirect. Configure the service monitor to page on repeated failures, not a single transient timeout.

## Database and media backups

The non-destructive management command atomically claims a new timestamped backup-set directory with exclusive directory creation. Existing backup-set directories are never reused. The set contains `database.sqlite3` or `database.dump`, `media.zip` when `MEDIA_ROOT` exists, and a `COMPLETE` marker only after every requested artifact succeeds. A failed attempt retains an `INCOMPLETE` marker for review; it does not remove an earlier backup or silently present a partial set as complete. Choose a secured backup directory outside the project and media directories, preferably on a separate encrypted/off-host volume:

```powershell
Set-Location 'C:\Projects\shopcoin'
.\venv\Scripts\python.exe manage.py backup_shopcoin --output-dir 'D:\ShopCoinBackups'
```

For PostgreSQL, install the matching PostgreSQL client tools (`pg_dump`); the command uses Django's configured connection values and passes the password only in the child process environment. It does not show the URL. It streams the custom-format dump to a file created exclusively for this new backup set. It also creates a ZIP of `MEDIA_ROOT` when that directory exists. Restrict access to backups and test the command on staging. Restore from `<backup-set>\database.dump` for PostgreSQL and `<backup-set>\media.zip` for media. Do not restore a set marked `INCOMPLETE`.

Restore verification must use a **new, empty, isolated staging database and media directory**, never an existing production database:

```powershell
$backupSet = Read-Host 'Full path to the backup-set directory'
if (-not (Test-Path -LiteralPath (Join-Path $backupSet 'COMPLETE') -PathType Leaf)) {
  throw 'The selected backup set is not marked COMPLETE.'
}
createdb shopcoin_restore_test
$securePgPassword = Read-Host 'Staging database password' -AsSecureString
$env:PGPASSWORD = [Net.NetworkCredential]::new('', $securePgPassword).Password
$env:PGSSLMODE = 'require'
try {
  pg_restore --no-owner --no-acl --dbname shopcoin_restore_test (Join-Path $backupSet 'database.dump')
} finally {
  Remove-Item Env:PGPASSWORD -ErrorAction SilentlyContinue
  Remove-Item Env:PGSSLMODE -ErrorAction SilentlyContinue
  Remove-Variable securePgPassword -ErrorAction SilentlyContinue
}
```

`createdb` fails if `shopcoin_restore_test` already exists; choose a new staging database name for each restore drill. For media, extract the archive into a new empty staging media directory and point only the staging process at that directory. Verify sample uploads, database relationships, and hashes/counts. This example is a runbook, not a command executed by this audit. Do not use `--clean`/`--create`, overwrite an existing database, or delete the original files during restore drills.

For production uploads, configure the already-supported R2 variables or a persistent Windows media directory with backup/retention. The current code warns and uses filesystem storage when R2 is absent/incomplete; this is not a durable backup strategy by itself. Keep existing media paths and copy them before changing storage backend. `sync_media_to_object_storage` preserves local copies and skips existing object keys.

## Windows service preparation

`deploy/windows/Install-ShopCoinServices.ps1` prepares three NSSM-managed services. It requires explicit project/Caddy/NSSM/log paths and a local `.env`; by default it only validates and prints the plan. It has configurable Caddy, Daphne, and worker service accounts. Defaults are distinct Windows virtual service accounts (`NT SERVICE\ShopCoinCaddy`, `NT SERVICE\ShopCoinDaphne`, and `NT SERVICE\ShopCoinWhatsAppWorker`); domain gMSA accounts can be supplied instead. It does not accept service passwords. Grant the selected identities only the code/config read access, log/media writes, and network access each service needs. The script sets bounded NSSM console/window/thread stop waits; Daphne/worker console waits are 20 seconds so their signal handlers can stop between sends, with bounded fallback waits. Validate actual signal delivery and stop timing on a Windows Server staging host. The script was **not run with `-Apply`**, and this task did not connect to or change the VPS.

After reviewing the real server, paths, secret ACLs, NSSM provenance, and Caddyfile, a local administrator may run the script with `-Apply`. It refuses to overwrite existing service names, configures the selected service identities, automatic startup/restart, bounded stop waits, and rotated stdout/stderr logs. It registers services but does not start them. Before starting, grant each dedicated identity only required access:

- Caddy: read Caddy config; write only its certificate/data and log directories; outbound HTTPS and inbound 80/443.
- Daphne: read code and `.env`; write only `MEDIA_ROOT` (if local media) and application logs; bind only `127.0.0.1:8000`.
- WhatsApp worker: read code and `.env`; write only its logs; database/Redis outbound access. It runs independently of browser sessions and the VPS user's login session.

Do not run all processes as an interactive user or LocalSystem without a documented need. Lock `.env` down to administrators and the required service identities. The `.env` file is not a substitute for a managed secret store. From the project root, create the working Caddyfile from the tracked example and create the shared log directory:

```powershell
Set-Location 'C:\Projects\shopcoin'
$caddyfilePath = '.\deploy\windows\Caddyfile'
if (Test-Path -LiteralPath $caddyfilePath) { throw 'Caddyfile already exists; review it instead of overwriting it.' }
Copy-Item -LiteralPath '.\deploy\windows\Caddyfile.example' -Destination $caddyfilePath
New-Item -ItemType Directory -Path 'D:\ShopCoinData\logs' -Force | Out-Null
$env:SHOPCOIN_CADDY_LOG_FILE = 'D:/ShopCoinData/logs/caddy-access.log'
& 'C:\Program Files\Caddy\caddy.exe' validate --config '.\deploy\windows\Caddyfile' --adapter caddyfile
Remove-Item Env:SHOPCOIN_CADDY_LOG_FILE
```

The installer sets `SHOPCOIN_CADDY_LOG_FILE` for the Caddy service from its `-LogDirectory` argument; the example Caddyfile uses that same variable for the access log. Keep the Caddy service's `LogDirectory` equal to the directory tested above. Check Caddy storage ACLs before starting the service. Keep only 80/443 public; do not expose Redis or Daphne.

Suggested operations (commands are illustrative; validate the actual paths first):

```powershell
Set-Location 'C:\Projects\shopcoin'
$caddyfilePath = '.\deploy\windows\Caddyfile'
if (Test-Path -LiteralPath $caddyfilePath) { throw 'Caddyfile already exists; review it instead of overwriting it.' }
Copy-Item -LiteralPath '.\deploy\windows\Caddyfile.example' -Destination $caddyfilePath
.\deploy\windows\Install-ShopCoinServices.ps1 `
  -ProjectRoot 'C:\Projects\shopcoin' `
  -CaddyExe 'C:\Program Files\Caddy\caddy.exe' `
  -Caddyfile 'C:\Projects\shopcoin\deploy\windows\Caddyfile' `
  -NssmExe 'C:\Tools\nssm\win64\nssm.exe' `
  -LogDirectory 'D:\ShopCoinData\logs' `
  -CaddyServiceAccount 'NT SERVICE\ShopCoinCaddy' `
  -DaphneServiceAccount 'NT SERVICE\ShopCoinDaphne' `
  -WorkerServiceAccount 'NT SERVICE\ShopCoinWhatsAppWorker'
```

The command above is preflight-only and targets the previously specified VPS project path `C:\Projects\shopcoin`; verify the actual checkout path before running. Add `-Apply` only after reviewing every path and identity. Copying `Caddyfile.example` to `Caddyfile` is an explicit step; review domain names, Caddy/NSSM install paths, and the log directory before validation or service registration.

Expected process commands:

```powershell
Set-Location 'D:\Apps\ShopCoin'
.\venv\Scripts\python.exe -m daphne -b 127.0.0.1 -p 8000 config.asgi:application
.\venv\Scripts\python.exe manage.py process_whatsapp_outbox
```

Configure separate monitoring for the HTTP `/readyz/` check and worker heartbeat (the admin monitoring page reports the last persisted heartbeat). A worker process may be alive while unable to reach Redis/database; check both heartbeat age and runtime health. Configure log retention/rotation and alert on restart loops and stale heartbeat.

## Email, Web Push, WhatsApp, and media providers

- Email backend is currently the console backend; set a vetted SMTP/provider backend and credentials if email delivery is required.
- Web Push is implemented. `pywebpush` and its resolved dependencies are pinned in `requirements-lock.txt` and installed in the audited local virtual environment; `pip check` passed. Validate a clean Windows build before enabling VAPID keys.
- Set all three VAPID values only if browser background push is intended. Without them, Web Push remains disabled while in-app notifications/chat continue.
- WhatsApp credentials, phone-number ID, app secret, verify token, and approved template are independently configured. This work does not validate Meta permissions/templates or send messages.
- Configure R2 completely or use a persistent media directory and backup plan. A partial R2 configuration continues to fall back with a warning.
