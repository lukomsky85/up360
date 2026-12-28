"""Регрессионные проверки безопасности School App.

Все проверки используют отдельную временную SQLite-базу и не обращаются к
рабочему окружению или внешнему License Server.
"""
import io
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest import mock


class SchoolAppSecurityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tempdir = tempfile.TemporaryDirectory()
        os.environ['SECRET_KEY'] = 'school-security-test-' + '1' * 48
        os.environ['INSTANCE_DIR'] = os.path.join(cls.tempdir.name, 'instance')
        os.environ['DATABASE_URL'] = 'sqlite:///' + os.path.join(cls.tempdir.name, 'security.db')
        os.environ['REMOTE_FEEDBACK_ENABLED'] = 'false'
        os.environ['SQLITE_WAL'] = '0'

        from app import create_app
        from config import TestingConfig
        from extensions import db

        cls.db = db
        cls.app = create_app(TestingConfig)
        cls.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False, SERVER_NAME=None)

    @classmethod
    def tearDownClass(cls):
        with cls.app.app_context():
            cls.db.session.remove()
            cls.db.drop_all()
            cls.db.engine.dispose()
        cls.tempdir.cleanup()

    def setUp(self):
        self.ctx = self.app.app_context()
        self.ctx.push()
        self.db.session.remove()
        self.db.drop_all()
        self.db.create_all()
        self.client = self.app.test_client()

    def tearDown(self):
        self.db.session.remove()
        self.ctx.pop()

    def _user(self, username='user', role='teacher', active=True):
        from models import User
        user = User(username=username, role=role, is_active=active)
        user.set_password('test-password-123')
        self.db.session.add(user)
        self.db.session.commit()
        return user

    def _login_session(self, user):
        with self.client.session_transaction() as sess:
            sess['user_id'] = user.id
            sess['username'] = user.username
            sess['role_name'] = user.role_name

    def test_anonymous_user_cannot_open_dashboard(self):
        response = self.client.get('/dashboard')
        self.assertEqual(response.status_code, 302)
        self.assertIn('/login', response.headers['Location'])

    def test_active_user_can_use_existing_session(self):
        user = self._user(role='admin')
        self._login_session(user)
        response = self.client.get('/dashboard')
        self.assertEqual(response.status_code, 302)
        self.assertNotIn('/login', response.headers['Location'])

    def test_deactivated_user_session_is_revoked(self):
        user = self._user(role='admin', active=False)
        self._login_session(user)
        response = self.client.get('/dashboard')
        self.assertEqual(response.status_code, 302)
        self.assertIn('/login', response.headers['Location'])
        with self.client.session_transaction() as sess:
            self.assertNotIn('user_id', sess)

    def test_deleted_user_session_is_revoked(self):
        user = self._user(role='admin')
        user_id = user.id
        self.db.session.delete(user)
        self.db.session.commit()
        with self.client.session_transaction() as sess:
            sess['user_id'] = user_id
        response = self.client.get('/dashboard')
        self.assertEqual(response.status_code, 302)
        self.assertIn('/login', response.headers['Location'])

    def test_teacher_cannot_open_admin_dashboard(self):
        user = self._user(role='teacher')
        self._login_session(user)
        admin_url = next(rule.rule for rule in self.app.url_map.iter_rules()
                         if rule.endpoint == 'admin.dashboard')
        response = self.client.get(admin_url)
        self.assertEqual(response.status_code, 302)
        self.assertIn('/login', response.headers['Location'])

    def test_csrf_rejects_post_without_token_when_enabled(self):
        self.app.config['WTF_CSRF_ENABLED'] = True
        try:
            response = self.client.post('/login', data={
                'username': 'user', 'password': 'test-password-123'
            })
            self.assertEqual(response.status_code, 400)
        finally:
            self.app.config['WTF_CSRF_ENABLED'] = False

    def test_scrypt_password_hash_fits_declared_column(self):
        from models import User
        user = self._user()
        column_length = User.__table__.c.password_hash.type.length
        self.assertIsNotNone(column_length)
        self.assertLessEqual(
            len(user.password_hash), column_length,
            'Werkzeug scrypt-хеш не должен усекаться MySQL/MariaDB/PostgreSQL'
        )

    def test_mutating_routes_are_post_only(self):
        expected = {
            'admin.reset_lesson_times',
            'dean.archive_order',
            'methodist.remove_department_head',
        }
        rules = {rule.endpoint: rule for rule in self.app.url_map.iter_rules()}
        for endpoint in expected:
            with self.subTest(endpoint=endpoint):
                methods = rules[endpoint].methods - {'HEAD', 'OPTIONS'}
                self.assertEqual(methods, {'POST'})

    def test_security_headers_are_present(self):
        response = self.client.get('/login')
        self.assertEqual(response.headers.get('X-Content-Type-Options'), 'nosniff')
        self.assertEqual(response.headers.get('X-Frame-Options'), 'SAMEORIGIN')
        self.assertEqual(
            response.headers.get('Referrer-Policy'),
            'strict-origin-when-cross-origin'
        )

    def test_new_secret_key_file_is_private_on_posix(self):
        import config
        if os.name != 'posix':
            self.skipTest('Проверка POSIX-прав')
        key_dir = os.path.join(self.tempdir.name, 'private-key')
        old_dir = config.INSTANCE_DIR
        old_key = os.environ.pop('SECRET_KEY', None)
        try:
            config.INSTANCE_DIR = key_dir
            config._get_or_create_secret_key()
            mode = os.stat(os.path.join(key_dir, '.secret_key')).st_mode & 0o777
            self.assertEqual(mode, 0o600)
        finally:
            config.INSTANCE_DIR = old_dir
            if old_key is not None:
                os.environ['SECRET_KEY'] = old_key


class SchoolUpdaterSecurityTest(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        from utils.updater import Updater
        self.updater = Updater('https://updates.invalid/release.tar.gz', 'test-key')
        self.updater.app_dir = Path(self.tempdir.name)

    def tearDown(self):
        self.tempdir.cleanup()

    def _archive(self, members):
        path = os.path.join(self.tempdir.name, 'update.tar.gz')
        with tarfile.open(path, 'w:gz') as tar:
            for name, kind in members:
                info = tarfile.TarInfo(name)
                if kind == 'file':
                    payload = b'VERSION = "test"\n'
                    info.size = len(payload)
                    tar.addfile(info, io.BytesIO(payload))
                elif kind == 'symlink':
                    info.type = tarfile.SYMTYPE
                    info.linkname = '/etc/passwd'
                    tar.addfile(info)
        return Path(path)

    def test_update_archive_skips_traversal_and_symlinks(self):
        archive = self._archive([
            ('release/app.py', 'file'),
            ('release/../../escaped.txt', 'file'),
            ('release/passwd-link', 'symlink'),
        ])
        self.updater._apply(archive)
        self.assertTrue(os.path.isfile(os.path.join(self.tempdir.name, 'app.py')))
        self.assertFalse(os.path.exists(os.path.join(self.tempdir.name, 'passwd-link')))
        self.assertFalse(os.path.exists(os.path.join(self.tempdir.name, 'escaped.txt')))

    def test_download_rejects_oversized_archive(self):
        import utils.updater as updater_module

        class Response:
            status_code = 200
            ok = True
            reason = 'OK'
            headers = {}

            def iter_content(self, size):
                yield b'12345'

        with mock.patch.object(updater_module, 'MAX_UPDATE_SIZE', 4), \
                mock.patch('requests.get', return_value=Response()):
            with self.assertRaisesRegex(RuntimeError, 'превыш'):
                self.updater._download()


if __name__ == '__main__':
    unittest.main()
