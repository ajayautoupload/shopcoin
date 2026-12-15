import os
import shutil
import sqlite3
import subprocess
import zipfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = 'Create non-overwriting database and media backups at a caller-selected path.'

    def add_arguments(self, parser):
        parser.add_argument('--output-dir', required=True, help='Directory outside the application/media tree.')

    def handle(self, *args, **options):
        output_dir = Path(options['output_dir']).expanduser().resolve()
        media_root = Path(settings.MEDIA_ROOT).expanduser().resolve()
        if output_dir == media_root or media_root in output_dir.parents:
            raise CommandError('Backup output must not be inside MEDIA_ROOT.')
        output_dir.mkdir(parents=True, exist_ok=True)

        database = settings.DATABASES['default']
        engine = database['ENGINE']
        if engine == 'django.db.backends.sqlite3':
            database_name = 'database.sqlite3'
        elif engine == 'django.db.backends.postgresql':
            database_name = 'database.dump'
        else:
            raise CommandError('Database backend is not supported by this backup command.')

        # Claim the complete backup set with one atomic, exclusive directory
        # creation. A concurrent invocation with the same timestamp cannot
        # enter or overwrite this directory. Failed runs retain INCOMPLETE so
        # operators can distinguish them from usable backup sets.
        backup_dir = output_dir / f'shopcoin-backup-{self._backup_stamp()}'
        try:
            backup_dir.mkdir(mode=0o700)
        except FileExistsError as error:
            raise CommandError('Backup destination already exists; refusing to overwrite it.') from error
        incomplete_marker = backup_dir / 'INCOMPLETE'
        incomplete_marker.open('x', encoding='utf-8').close()
        db_path = backup_dir / database_name

        try:
            if engine == 'django.db.backends.sqlite3':
                self._backup_sqlite(database['NAME'], db_path)
            else:
                self._backup_postgres(database, db_path)
        except Exception as error:
            # Never print provider/driver exception text: it may contain a DSN.
            raise CommandError(
                f'Database backup failed. Incomplete output was retained at {backup_dir}.'
            ) from error

        media_path = None
        if media_root.is_dir():
            media_path = backup_dir / 'media.zip'
            try:
                with zipfile.ZipFile(media_path, 'x', compression=zipfile.ZIP_DEFLATED) as archive:
                    for source in media_root.rglob('*'):
                        if source.is_file() and not source.is_symlink():
                            archive.write(source, source.relative_to(media_root))
            except Exception as error:
                # The completed database copy is kept, but the marker makes
                # clear that the requested database+media set is incomplete.
                raise CommandError(
                    f'Media backup failed; database copy retained. Incomplete output: {backup_dir}.'
                ) from error

        # Rename inside our exclusively-created directory; there is no
        # replace-existing path and no existing backup can be affected.
        incomplete_marker.rename(backup_dir / 'COMPLETE')
        self.stdout.write(f'Database backup created: {db_path}')
        if media_path:
            self.stdout.write(f'Media backup created: {media_path}')
        else:
            self.stdout.write(self.style.WARNING('MEDIA_ROOT does not exist; no media archive was needed.'))
        self.stdout.write(f'Backup set complete: {backup_dir}')

    @staticmethod
    def _backup_stamp():
        return datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')

    @staticmethod
    def _backup_sqlite(source_name, destination):
        source = Path(source_name).expanduser().resolve()
        if not source.is_file():
            raise CommandError('SQLite database file is missing; no backup was created.')
        with closing(sqlite3.connect(f'{source.as_uri()}?mode=ro', uri=True)) as src:
            # Reserve with exclusive creation before SQLite opens it. mode=rw
            # refuses to create a replacement if the reserved file disappears.
            with destination.open('xb'):
                pass
            with closing(sqlite3.connect(f'{destination.as_uri()}?mode=rw', uri=True)) as dst:
                src.backup(dst)

    @staticmethod
    def _backup_postgres(database, destination):
        executable = shutil.which('pg_dump')
        if not executable:
            raise CommandError('pg_dump was not found. Install PostgreSQL client tools before backing up.')
        options = database.get('OPTIONS', {})
        environment = os.environ.copy()
        environment['PGPASSWORD'] = database.get('PASSWORD', '')
        environment['PGSSLMODE'] = str(options.get('sslmode', 'require'))
        args = [
            executable, '--no-password', '--format=custom',
            '--host', str(database.get('HOST') or ''),
            '--port', str(database.get('PORT') or 5432),
            '--username', str(database.get('USER') or ''),
            '--dbname', str(database.get('NAME') or ''),
        ]
        # Stream into an atomically-created file; never let pg_dump reopen an
        # existing destination with its default truncating behavior.
        with destination.open('xb') as output:
            result = subprocess.run(
                args, env=environment, stdout=output, stderr=subprocess.PIPE,
                check=False,
            )
        if result.returncode:
            # Do not forward provider stderr because it can contain connection data.
            raise CommandError(f'pg_dump failed with exit code {result.returncode}; credentials were not displayed.')
