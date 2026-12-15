# Shop Coin

Shop Coin is a Django loyalty and local shopping application with public landing and authentication pages, shopkeeper and customer areas, product catalogues, bills, wallets, coin rules, and redemption history.

## Run locally

From the project directory, use the project virtual environment:

```powershell
venv\Scripts\python.exe manage.py migrate
venv\Scripts\python.exe manage.py runserver
```

Install dependencies in that environment with `venv\Scripts\python.exe -m pip install -r requirements.txt -c requirements-lock.txt` when setting up a new machine. The lock file reflects the audited Python 3.13 package set; validate the install from a clean machine before a release.

Local settings include `DJANGO_SECRET_KEY`, `DJANGO_DEBUG`, `DJANGO_ALLOWED_HOSTS`, `DJANGO_DB_PATH`, `DATABASE_URL`, `DB_CONN_MAX_AGE`, and `DJANGO_MEDIA_ROOT`. Copy `.env.example` to `.env` for local configuration. If `DATABASE_URL` is set to a PostgreSQL URL, Django connects to PostgreSQL; otherwise local development keeps using SQLite. Do not commit `.env` or expose its database credentials. When `DEBUG=true`, Django serves local uploaded media from `MEDIA_URL` (`/media/` by default). Production additionally requires `DJANGO_ENV=production`, explicit `DJANGO_DEBUG=false`, `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`, `DJANGO_CSRF_TRUSTED_ORIGINS`, PostgreSQL in `DATABASE_URL`, and a TLS `REDIS_URL`.

## Production deployment

Production mode now requires explicit `DJANGO_DEBUG=false`, a strong `DJANGO_SECRET_KEY`, PostgreSQL, TLS Redis, explicit `DJANGO_ALLOWED_HOSTS`, and HTTPS `DJANGO_CSRF_TRUSTED_ORIGINS`. SQLite remains available only in local development. Do not copy the local `.env` to a server.

The checked-in `start.sh` is a Render/Bash helper that runs migrations and starts Daphne. It is not a Windows service setup and should not be used as a Windows Server startup command. The earlier documentation describing Gunicorn/WSGI and SQLite production fallback was incorrect. For the Windows Server deployment target, see [the Windows VPS runbook](docs/windows-vps-production.md). That runbook describes preparation only; it does not mean the VPS has been configured.

Uploaded images are user media, not static files. WhiteNoise serves static assets; it does not persist uploads. Configure complete Cloudflare R2 storage or set a persistent `DJANGO_MEDIA_ROOT` with backups. Without object storage, production uses a local filesystem fallback and emits a warning; that fallback is temporary if its disk is ephemeral. Before switching an environment with existing files, copy/backup them and use `python manage.py sync_media_to_object_storage`; the command keeps local copies.

Run `python manage.py check_runtime_services` to probe database and Redis without printing connection URLs. `/healthz/` is liveness and `/readyz/` is readiness. Use the management command and HTTP probe only after the production environment has been configured.

`python manage.py backup_shopcoin --output-dir <protected-backup-directory>` creates a new database backup and a media archive when `MEDIA_ROOT` exists. Keep backups off-host, access controlled, and test restores only into a new isolated staging database/directory. See the Windows VPS runbook for the non-destructive procedure.

## Main routes

- `/` public Shop Coin landing page
- `/login/` shopkeeper login
- `/customer/login/` customer mobile-number login
- `/register/shopkeeper/` shopkeeper registration
- `/customer/` customer dashboard
- `/customer/shop/`, `/customer/wallet/`, `/customer/coin-rules/`, and `/customer/history/`
- `/shopkeeper/` shopkeeper dashboard
- `/shopkeeper/products/`, `/shopkeeper/customers/`, `/shopkeeper/bills/`, and `/shopkeeper/coin-rules/`
- `/admin/` Django administration

Customer accounts are created by shopkeepers and are connected to that shop. Shopkeeper pages and customer records are scoped to the authenticated shop. Django administrators manage shops and application records.

## Coin and bill behavior

Each ₹100 of a bill's final amount after discount earns one coin; fractional coins are rounded down. The current value of all active coins is selected by the customer's current coin balance:

- 0–99 coins: ₹10 per coin
- 100–499 coins: ₹12 per coin
- 500 or more coins: ₹15 per coin

Bills retain their issue-time coin-value snapshot. Shopkeepers can redeem a customer's full active balance after recording the reward provided; the wallet ledger and redemption history are retained. Product stock no longer gates or changes billing. The legacy database stock column remains in place to preserve existing records, but it is hidden from product forms and unused by bill creation.

## Checks and tests

```powershell
venv\Scripts\python.exe manage.py check
venv\Scripts\python.exe manage.py makemigrations --check --dry-run
venv\Scripts\python.exe manage.py test
```

## Chat push notifications

Web Push can notify a signed-in customer or shopkeeper when the website is closed, where the browser and device support it. Install the updated `requirements.txt`, then set `WEBPUSH_VAPID_PUBLIC_KEY`, `WEBPUSH_VAPID_PRIVATE_KEY`, and a real `WEBPUSH_VAPID_SUBJECT` (`mailto:` contact) in the local `.env` or Render environment. Keep the private key secret. The chat's sound/alert control asks the browser for permission and saves the current device subscription. Without VAPID keys, chat and in-app notifications still work, but background phone push is skipped without failing the request. Browser/OS settings control notification sound when the site is closed; the custom tone is only available while the chat page is open.

## Fictional demo data

In local development (`DJANGO_DEBUG=true`), create the fictional demo store, products, ad/offer, demo shopkeeper, and connected demo customers with:

```powershell
venv\Scripts\python.exe manage.py seed_demo_data --password "DemoOnly!ChangeMe2026"
```

The command refuses to run when debug is disabled and is safe to rerun. Demo images are generated locally and saved through the configured media storage backend.
