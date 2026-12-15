import sqlite3
import tempfile
import zipfile
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from django.core.management import call_command, CommandError
from django.test import SimpleTestCase, override_settings


class BackupCommandTests(SimpleTestCase):
    def test_creates_new_sqlite_and_media_backups_without_overwriting_sources(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / 'source.sqlite3'
            media = root / 'media'
            output = root / 'backups'
            media.mkdir()
            (media / 'avatar.txt').write_text('preserve this upload', encoding='utf-8')
            with closing(sqlite3.connect(source)) as database:
                database.execute('CREATE TABLE preserved (value TEXT)')
                database.execute("INSERT INTO preserved VALUES ('existing')")
                database.commit()

            with override_settings(
                DATABASES={'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': source}},
                MEDIA_ROOT=media,
            ):
                with patch(
                    'core.management.commands.backup_shopcoin.Command._backup_stamp',
                    return_value='fixed-stamp',
                ):
                    call_command('backup_shopcoin', '--output-dir', str(output), verbosity=0)

            backup_dir = output / 'shopcoin-backup-fixed-stamp'
            database_backups = list(backup_dir.glob('database.sqlite3'))
            media_backups = list(backup_dir.glob('media.zip'))
            self.assertEqual(len(database_backups), 1)
            self.assertEqual(len(media_backups), 1)
            self.assertTrue((backup_dir / 'COMPLETE').is_file())
            self.assertFalse((backup_dir / 'INCOMPLETE').exists())
            with closing(sqlite3.connect(database_backups[0])) as backup:
                self.assertEqual(backup.execute('SELECT value FROM preserved').fetchone()[0], 'existing')
            with zipfile.ZipFile(media_backups[0]) as archive:
                self.assertEqual(archive.read('avatar.txt'), b'preserve this upload')
            with closing(sqlite3.connect(source)) as database:
                self.assertEqual(database.execute('SELECT value FROM preserved').fetchone()[0], 'existing')

    def test_refuses_backup_output_inside_media_root(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            media = Path(temp_dir) / 'media'
            media.mkdir()
            with override_settings(MEDIA_ROOT=media):
                with self.assertRaisesMessage(CommandError, 'must not be inside MEDIA_ROOT'):
                    call_command('backup_shopcoin', '--output-dir', str(media / 'backups'))

    def test_existing_backup_set_collision_is_preserved(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            output = root / 'backups'
            collided = output / 'shopcoin-backup-fixed-stamp'
            collided.mkdir(parents=True)
            sentinel = collided / 'database.sqlite3'
            sentinel.write_bytes(b'original backup bytes')
            with patch(
                'core.management.commands.backup_shopcoin.Command._backup_stamp',
                return_value='fixed-stamp',
            ):
                with self.assertRaisesMessage(CommandError, 'already exists'):
                    call_command('backup_shopcoin', '--output-dir', str(output))
            self.assertEqual(sentinel.read_bytes(), b'original backup bytes')
            self.assertEqual(sorted(p.name for p in collided.iterdir()), ['database.sqlite3'])

    def test_concurrent_backup_set_creation_allows_only_one_owner(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / 'source.sqlite3'
            media = root / 'media'
            output = root / 'backups'
            media.mkdir()
            with closing(sqlite3.connect(source)) as database:
                database.execute('CREATE TABLE preserved (value TEXT)')
                database.execute("INSERT INTO preserved VALUES ('existing')")
                database.commit()

            start = Barrier(2)

            def fixed_stamp():
                start.wait(timeout=5)
                return 'same-stamp'

            def create_backup():
                try:
                    with override_settings(
                        DATABASES={'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': source}},
                        MEDIA_ROOT=media,
                    ), patch(
                        'core.management.commands.backup_shopcoin.Command._backup_stamp',
                        side_effect=fixed_stamp,
                    ):
                        call_command('backup_shopcoin', '--output-dir', str(output), stdout=None)
                    return 'created'
                except CommandError:
                    return 'collision'

            with ThreadPoolExecutor(max_workers=2) as executor:
                outcomes = list(executor.map(lambda _index: create_backup(), range(2)))

            self.assertCountEqual(outcomes, ['created', 'collision'])
            backup_dir = output / 'shopcoin-backup-same-stamp'
            self.assertTrue((backup_dir / 'COMPLETE').is_file())
            self.assertEqual(len(list(output.iterdir())), 1)

    def test_media_failure_keeps_database_copy_marked_incomplete(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / 'source.sqlite3'
            media = root / 'media'
            media.mkdir()
            with closing(sqlite3.connect(source)) as database:
                database.execute('CREATE TABLE preserved (value TEXT)')
                database.commit()
            with override_settings(
                DATABASES={'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': source}},
                MEDIA_ROOT=media,
            ), patch(
                'core.management.commands.backup_shopcoin.zipfile.ZipFile',
                side_effect=OSError('simulated media archive failure'),
            ), patch(
                'core.management.commands.backup_shopcoin.Command._backup_stamp',
                return_value='media-failure',
            ):
                with self.assertRaisesMessage(CommandError, 'Media backup failed'):
                    call_command('backup_shopcoin', '--output-dir', str(root / 'backups'))
            backup_dir = root / 'backups' / 'shopcoin-backup-media-failure'
            self.assertTrue((backup_dir / 'database.sqlite3').is_file())
            self.assertTrue((backup_dir / 'INCOMPLETE').is_file())
            self.assertFalse((backup_dir / 'COMPLETE').exists())

    def test_database_failure_leaves_only_incomplete_set_marker(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / 'missing.sqlite3'
            media = root / 'media'
            media.mkdir()
            with override_settings(
                DATABASES={'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': source}},
                MEDIA_ROOT=media,
            ), patch(
                'core.management.commands.backup_shopcoin.Command._backup_stamp',
                return_value='database-failure',
            ):
                with self.assertRaisesMessage(CommandError, 'Database backup failed'):
                    call_command('backup_shopcoin', '--output-dir', str(root / 'backups'))
            backup_dir = root / 'backups' / 'shopcoin-backup-database-failure'
            self.assertTrue((backup_dir / 'INCOMPLETE').is_file())
            self.assertFalse((backup_dir / 'COMPLETE').exists())
            self.assertEqual(list(backup_dir.iterdir()), [backup_dir / 'INCOMPLETE'])
