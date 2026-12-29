"""Регрессионные проверки безопасности School App.

Все проверки используют отдельную временную SQLite-базу и не обращаются к
рабочему окружению или внешнему License Server.
"""
import io
import os
import re
from pathlib import Path
import sqlite3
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

    def test_all_post_forms_include_csrf_token(self):
        templates = Path(__file__).resolve().parents[1] / 'templates'
        missing = []
        for path in templates.rglob('*.html'):
            text = path.read_text(encoding='utf-8')
            for match in re.finditer(r'<form\b[^>]*>.*?</form\s*>', text, re.I | re.S):
                block = match.group(0)
                opening = re.match(r'<form\b[^>]*>', block, re.I | re.S).group(0)
                method = re.search(r'\bmethod\s*=\s*["\']?([^\s>"\']+)', opening, re.I)
                if (method.group(1).lower() if method else 'get') != 'post':
                    continue
                if not re.search(r'csrf_token|csrf-token|name\s*=\s*["\']csrf', block, re.I):
                    line = text.count('\n', 0, match.start()) + 1
                    missing.append(f'{path.relative_to(templates)}:{line}')
        self.assertEqual(missing, [])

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

    def test_production_is_default_and_csrf_stays_enabled(self):
        import config
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('FLASK_ENV', None)
            self.assertIs(config.get_config(), config.ProductionConfig)
        self.assertIs(config.config['default'], config.ProductionConfig)
        self.assertTrue(config.ProductionConfig.WTF_CSRF_ENABLED)
        self.assertFalse(config.ProductionConfig.DEBUG)

    def test_login_guard_storage_errors_are_not_suppressed(self):
        from utils import login_guard
        with mock.patch.object(login_guard, '_db',
                               side_effect=sqlite3.OperationalError('storage unavailable')):
            with self.assertRaises(login_guard.LoginGuardError):
                login_guard.blocked_for('127.0.0.1', 'user')
            with self.assertRaises(login_guard.LoginGuardError):
                login_guard.record_failure('127.0.0.1', 'user')
            with self.assertRaises(login_guard.LoginGuardError):
                login_guard.reset('user')

    def test_login_fails_closed_when_guard_is_unavailable(self):
        from utils.login_guard import LoginGuardError
        with mock.patch('utils.login_guard.blocked_for', side_effect=LoginGuardError('unavailable')):
            response = self.client.post('/login', data={
                'username': 'user', 'password': 'test-password-123',
            })
        self.assertEqual(response.status_code, 503)
        with self.client.session_transaction() as sess:
            self.assertNotIn('user_id', sess)

    def test_password_reset_request_fails_closed_when_guard_is_unavailable(self):
        from utils.login_guard import LoginGuardError
        with mock.patch('utils.login_guard.blocked_for', side_effect=LoginGuardError('unavailable')):
            response = self.client.post('/forgot-password', data={'identifier': 'user'})
        self.assertEqual(response.status_code, 503)

    def test_password_policy_is_twelve_everywhere(self):
        from config import PASSWORD_MIN_LENGTH
        from utils import invites, password_reset, student_portal, users_list
        from routes import account
        self.assertEqual(PASSWORD_MIN_LENGTH, 12)
        self.assertEqual(password_reset.MIN_LEN, PASSWORD_MIN_LENGTH)
        self.assertEqual(invites.MIN_LEN, PASSWORD_MIN_LENGTH)
        self.assertEqual(account.MIN_PASSWORD, PASSWORD_MIN_LENGTH)
        self.assertEqual(len(users_list.new_password()), PASSWORD_MIN_LENGTH)
        self.assertEqual(len(student_portal._password()), PASSWORD_MIN_LENGTH)

    def test_short_new_password_is_rejected_without_replacing_old_hash(self):
        user = self._user()
        old_hash = user.password_hash
        self._login_session(user)
        response = self.client.post('/profile/password', data={
            'current_password': 'test-password-123',
            'new_password': 'short-pass',
            'confirm_password': 'short-pass',
        })
        self.assertEqual(response.status_code, 302)
        self.db.session.refresh(user)
        self.assertEqual(user.password_hash, old_hash)

    def test_existing_six_character_password_can_login_and_be_changed(self):
        user = self._user()
        user.set_password('six123')
        self.db.session.commit()
        response = self.client.post('/login', data={'username': user.username, 'password': 'six123'})
        self.assertEqual(response.status_code, 302)
        with self.client.session_transaction() as sess:
            self.assertEqual(sess.get('user_id'), user.id)
        response = self.client.post('/profile/password', data={
            'current_password': 'six123',
            'new_password': 'new-password-456',
            'confirm_password': 'new-password-456',
        })
        self.assertEqual(response.status_code, 302)
        self.db.session.refresh(user)
        self.assertTrue(user.check_password('new-password-456'))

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
