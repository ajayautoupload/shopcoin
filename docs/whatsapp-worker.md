# WhatsApp outbox worker

ShopCoin stores opted-in bill notifications in the `WhatsAppMessage` database outbox. A separate Django worker polls this outbox; Redis/Channels remains dedicated to chat WebSockets and is not used as a WhatsApp task queue.

## Render service

There is no checked-in `render.yaml` or Procfile in this repository. Keep the current web service on its existing `bash start.sh` command. In the Render Dashboard, create a separate **Background Worker** from the same repository and branch:

- Build command: `bash build.sh`
- Start command: `python manage.py process_whatsapp_outbox`
- Use the same region and Python runtime as the web service.
- Copy the web service's runtime environment variables to the worker, especially `DATABASE_URL`, `DJANGO_SECRET_KEY`, `DJANGO_DEBUG=false`, and `REDIS_URL`. `REDIS_URL` is required by current production Django settings even though this worker does not use Redis for jobs.
- Set `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, and `WHATSAPP_BILL_TEMPLATE_NAME` in the worker's secret/environment settings. The template must already be approved in Meta for each language in use.
- Optional tuning: `WHATSAPP_MAX_RETRIES` (default 5), `WHATSAPP_RETRY_BASE_SECONDS` (30), `WHATSAPP_RETRY_MAX_SECONDS` (3600), `WHATSAPP_STALE_SENDING_SECONDS` (300), `WHATSAPP_WORKER_BATCH_SIZE` (25), and `WHATSAPP_WORKER_POLL_SECONDS` (5).
- Ensure the Phase 5 database migration is applied before the worker starts. In this repository, the web `start.sh` runs migrations; deploy the web service successfully before enabling/restarting the worker after a schema change.
- Configure the worker's shutdown grace period to at least 30 seconds so an in-flight request (HTTP timeout is 20 seconds) can finish before termination.

This is a continuous worker and therefore needs a continuously running Background Worker service, not the developer's PC or a request-triggered process. Render's Background Worker docs describe workers as continuously running services that poll queues. The current Render pricing page lists the entry `0.5c-512mb` private/background worker compute plan at $7/month; confirm current regional/pricing details in Render before provisioning, since prices and plan names can change. [Render Background Workers](https://render.com/docs/background-workers) · [Render compute plans](https://render.com/docs/compute-plans) · [Render pricing](https://render.com/pricing)

## Operating the worker

The default command polls continuously, handles SIGTERM/SIGINT between sends, and processes batches. For a one-off smoke run, use `python manage.py process_whatsapp_outbox --once`. A cron service could run the `--once` variant periodically, but delivery latency would depend on its schedule; the always-on Background Worker is the recommended setup.

The worker claims rows in short database transactions, using `SELECT ... FOR UPDATE SKIP LOCKED` where supported and a conditional status update as the final claim guard. Do not run it against a local SQLite database in production; use the same Neon PostgreSQL `DATABASE_URL` as the web service.

## Retry and ambiguous outcomes

Explicit transient Meta rejections (HTTP 429/5xx and selected documented transient Meta error codes) and connection timeouts before connection establishment receive bounded exponential backoff. A numeric or HTTP-date `Retry-After` response header takes precedence over the local delay cap. Authentication, invalid phone/template, and other permanent errors are not retried. The transient code map follows [Meta's WhatsApp Cloud API error guidance](https://developers.facebook.com/documentation/business-messaging/whatsapp/support/error-codes).

A read timeout, general network error, or stale `SENDING` lease is ambiguous: Meta may have accepted the message while the response was lost. Such rows are marked for manual review without automatic retry. Meta's send endpoint does not provide an idempotency guarantee that lets this application claim exactly-once delivery. Delivered/read webhook statuses clear retry scheduling and are never claimed again; duplicate webhook events remain deduplicated by the existing event ledger.
