# ShopCoin scheduled reminders

The app exposes `python manage.py send_shopcoin_reminders` for scheduled in-app notifications.
Configure this command as a daily Render Cron Job (same repository, build command, and environment variables as the web service). It sends a one-time reminder when each completed purchase reaches 30 days and a weekly reminder for each outstanding Udhar balance. Event keys make reruns idempotent; customers with notifications disabled are skipped. No external mail/SMS or extra runtime dependency is used.
