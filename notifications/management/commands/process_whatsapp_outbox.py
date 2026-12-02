import logging
import signal
import threading

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from notifications.whatsapp_worker import (
    claim_outbox_batch,
    mark_worker_stopped,
    process_claimed_message,
    recover_stale_sending,
    record_worker_heartbeat,
    release_unstarted_claims,
)


logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = 'Continuously process the database-backed WhatsApp outbox.'

    def add_arguments(self, parser):
        parser.add_argument('--once', action='store_true', help='Process one batch and exit.')
        parser.add_argument('--batch-size', type=int, default=None)
        parser.add_argument('--poll-interval', type=float, default=None)

    def handle(self, *args, **options):
        batch_size = options['batch_size'] or getattr(settings, 'WHATSAPP_WORKER_BATCH_SIZE', 25)
        poll_interval = options['poll_interval'] or getattr(settings, 'WHATSAPP_WORKER_POLL_SECONDS', 5)
        if batch_size < 1 or poll_interval < 0.1:
            raise CommandError('Batch size must be positive and poll interval must be at least 0.1 seconds.')

        self.stop_event = threading.Event()
        previous_handlers = {}
        for signum in (signal.SIGINT, signal.SIGTERM):
            previous_handlers[signum] = signal.getsignal(signum)
            signal.signal(signum, self._request_shutdown)

        total_processed = 0
        try:
            record_worker_heartbeat(start=True)
            while not self.stop_event.is_set():
                record_worker_heartbeat()
                recovered = recover_stale_sending()
                if recovered:
                    logger.warning('Quarantined %s stale WhatsApp send attempt(s) for manual review.', recovered)
                message_ids = claim_outbox_batch(batch_size=batch_size)
                if not message_ids:
                    if options['once']:
                        break
                    self.stop_event.wait(poll_interval)
                    continue

                for index, message_id in enumerate(message_ids):
                    if self.stop_event.is_set():
                        release_unstarted_claims(message_ids[index:])
                        break
                    record_worker_heartbeat()
                    process_claimed_message(message_id)
                    total_processed += 1

                if options['once']:
                    break
        finally:
            try:
                mark_worker_stopped()
            except Exception:
                logger.warning('Could not persist the WhatsApp worker stop heartbeat.')
            finally:
                for signum, handler in previous_handlers.items():
                    signal.signal(signum, handler)
        self.stdout.write(self.style.SUCCESS(f'WhatsApp worker stopped after {total_processed} attempt(s).'))

    def _request_shutdown(self, signum, frame):
        self.stop_event.set()

