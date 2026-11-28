# ShopCoin Messaging: Render and Upstash setup

The messaging page stores text messages, bill references, and broadcast history in the existing Django database. Redis is used only for WebSocket events and unread-count updates; an in-memory Channels layer is used locally when `REDIS_URL` is not set.

## Local development

Install dependencies from `requirements.txt`, set `DJANGO_DEBUG=true`, and leave `REDIS_URL` unset. Django logs a warning that the in-memory channel layer is process-local. HTTP polling remains available if the local WebSocket cannot connect. This fallback is for development only.

## Render production

1. Create a Redis database in Upstash and copy its TLS connection URL (`rediss://...`).
2. Add it to the Render web service as the secret environment variable `REDIS_URL`. Do not put the credential in the repository, client JavaScript, or a committed `.env` file.
3. Keep the existing Neon `DATABASE_URL` and other Django environment variables unchanged.
4. Use `bash start.sh` as the Render start command. The existing migration and optional environment-based superuser steps run first; the final process is Daphne serving `config.asgi:application`.
5. Render's HTTPS page automatically uses `wss://` in the browser. WebSocket origins are checked against Django `ALLOWED_HOSTS`, and the connection uses the logged-in Django session.

Production startup intentionally raises a clear configuration error if `REDIS_URL` is absent. It never silently starts an in-memory Channels layer on Render/production. Existing HTTP endpoints continue to provide polling fallback while the app is running.

## Data and current account model

Migration `notifications.0005_chatmessage_bill_chatmessage_message_type_and_more` is additive. It keeps existing messages/conversations, adds a typed reference to an existing bill, a broadcast event/history table with an idempotency constraint, and a consistency constraint for text versus bill messages. A bill is not copied into chat; existing customer/shop bill detail views enforce access.

`CustomerProfile` currently stores one `connected_shop` foreign key. The chat page lists all existing conversations for the customer, including historical shops, but creating simultaneous connections to multiple shops would require a separate customer-shop relationship feature.

Generic image/document uploads and background Web Push are not enabled. The first supported attachment type is an existing bill reference.
