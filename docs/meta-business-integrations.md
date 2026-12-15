# Per-shop Meta business integrations

ShopCoin stores one Meta integration row per shop. Instagram and WhatsApp
access tokens are Fernet-encrypted before database storage; account IDs, names,
phone display value, status, and expiry are stored separately. The encryption
key is derived from Django `SECRET_KEY`. Rotating `SECRET_KEY` makes stored
tokens undecryptable and therefore requires shopkeepers to reconnect; plan that
rotation as a credential migration.

## Environment configuration

Set these values in the deployment environment, never in Git:

- `META_APP_ID`: public Meta app ID used by Instagram Login and Embedded Signup.
- `META_APP_SECRET`: server-side secret used only for OAuth code exchange.
- `META_GRAPH_API_VERSION`: Graph API version, currently defaulted to `v27.0`.
- `INSTAGRAM_REDIRECT_URI`: exact HTTPS callback URI registered in the Meta app:
  `https://<your-domain>/shopkeeper/integrations/instagram/callback/`.
- `WHATSAPP_EMBEDDED_SIGNUP_CONFIG_ID`: Embedded Signup configuration ID from
  the Meta app.
- `WHATSAPP_BILL_TEMPLATE_NAME`: approved bill template used by ShopCoin.

The connection page reports the missing configuration and keeps both accounts
disconnected when required settings are absent. Do not set the legacy global
`WHATSAPP_ACCESS_TOKEN` or `WHATSAPP_PHONE_NUMBER_ID` as a substitute for a
shopkeeper connection. Shop-linked messages deliberately fail closed if that
shop has not connected its own WhatsApp Business account; global credentials
remain available only to legacy messages that have no associated shop.

## Meta app setup

1. Create/configure a Meta Business app with Instagram API using Instagram Login
   and the WhatsApp product.
2. Register the exact callback URI above and the production HTTPS domain in app
   settings. Add the Instagram `instagram_business_basic` permission. Instagram
   Login is intended for Business or Creator professional accounts; it does not
   connect personal accounts.
3. Configure WhatsApp Embedded Signup and copy its configuration ID into the
   deployment environment. Complete Meta's business verification, app review,
   and required Advanced Access approvals for the WhatsApp business management
   and messaging permissions before serving real shopkeepers.
4. Configure the Facebook JavaScript SDK app domain and allowed OAuth redirect
   URI. Test with Meta development-mode test business assets first.
5. Run the additive `notifications.0015_metabusinessintegration_and_more`
   migration on a reviewed staging database before production approval. No
   production migration is run by this implementation.

The Instagram connection implements account identity and health checks only;
it does not publish content or send Instagram messages. WhatsApp bill messages
use the existing approved-template sender and existing customer consent,
idempotency, outbox, and retry rules.

Disconnect clears the ShopCoin-stored ciphertext and metadata. The app does not
silently revoke the user's Meta grant remotely; users can also remove ShopCoin
in Meta Business Integrations. Expired tokens and Meta authorization/permission
errors change the connection state to reconnect-required. A reconnect failure
does not overwrite the previously stored connection.
# Shopkeeper-triggered WhatsApp bill sharing

The bill detail and customer bill-history pages expose a `WhatsApp Bill` action only to the shopkeeper who created that completed bill. The action requires the customer's explicit WhatsApp bill-update consent, a valid international-format phone number, and an active WhatsApp connection for the bill's own shop. It queues `BILL_MANUAL_SHARE` in the existing WhatsApp outbox; the existing worker sends it using that shop's encrypted credentials. Repeated submissions reuse the same bill idempotency key and do not create a second outbox message.

Configure `WHATSAPP_MANUAL_BILL_TEMPLATE_NAME` only after approving a Meta template in each required language. The template must have five BODY placeholders in this order: customer name, shop name, bill number, final amount, authenticated bill URL. The normal `WHATSAPP_BILL_TEMPLATE_NAME` remains reserved for the automatic bill-created notification and is not reused with a different parameter mapping. Meta remains the authority on template approval; rejected messages remain in the outbox history as failed and are not silently resent by another click.

The URL points to the existing customer-authenticated bill detail route, which checks that the signed-in customer owns the bill. Viewing it requires a customer session. Existing customer login uses phone number only, so the existing accepted authentication risk also applies to this link. No public bill file is generated.
