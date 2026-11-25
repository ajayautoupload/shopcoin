from django.core.management.base import BaseCommand

from notifications.services import send_due_shopcoin_reminders


class Command(BaseCommand):
    help = 'Send idempotent one-month shopping and weekly outstanding balance notifications.'

    def handle(self, *args, **options):
        created = send_due_shopcoin_reminders()
        self.stdout.write(self.style.SUCCESS(f'Created {created} ShopCoin reminder notification(s).'))
