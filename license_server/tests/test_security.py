"""Регрессионные проверки безопасности License Server.

Тесты работают только с временной SQLite-базой. Планировщики, внешние
уведомления и операции с рабочими инстансами отключены или заменены mock-ами.
"""
import atexit
import fnmatch
import io
import json
import os
import re
import tarfile
import tempfile
import time
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock


class _FakePipeline:
    def __init__(self, client):
        self.client = client
        self.commands = []

    def incr(self, key):
        self.commands.append(('incr', key, {}))
        return self

    def expire(self, key, seconds):
        self.commands.append(('expire', key, seconds))
        return self

    def set(self, key, value, ex=None):
        self.commands.append(('set', key, value, ex))
        return self

    def execute(self):
        results = []
        for command in self.commands:
            name = command[0]
            if name == 'incr':
                results.append(self.client.incr(command[1]))
            elif name == 'expire':
                results.append(self.client.expire(command[1], command[2]))
            else:
                results.append(self.client.set(command[1], command[2], ex=command[3]))
        return results


class _FakeRedis:
    """Минимальное общее хранилище для проверки Redis-алгоритма без внешних сервисов."""
    def __init__(self):
        self.values = {}
        self.expires = {}

    def _purge(self, key):
        if key in self.expires and self.expires[key] <= time.time():
            self.values.pop(key, None)
            self.expires.pop(key, None)

    def pipeline(self, transaction=True):
        return _FakePipeline(self)

    def incr(self, key):
        self._purge(key)
        self.values[key] = str(int(self.values.get(key, 0)) + 1)
        return int(self.values[key])

    def expire(self, key, seconds):
        self._purge(key)
        if key not in self.values:
            return False
        self.expires[key] = time.time() + seconds
        return True

    def set(self, key, value, ex=None):
        self.values[key] = str(value)
        if ex is not None:
            self.expires[key] = time.time() + ex
        return True

    def get(self, key):
        self._purge(key)
        return self.values.get(key)

    def ttl(self, key):
        self._purge(key)
        if key not in self.values:
            return -2
        if key not in self.expires:
            return -1
        return max(1, int(self.expires[key] - time.time()))

    def delete(self, *keys):
        count = 0
        for key in keys:
            count += int(key in self.values)
            self.values.pop(key, None)
            self.expires.pop(key, None)
        return count

    def scan_iter(self, match, count=100):
        for key in list(self.values):
            self._purge(key)
        return iter([key for key in self.values if fnmatch.fnmatch(key, match)])


class LicenseServerSecurityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tempdir = tempfile.TemporaryDirectory()
        atexit.register(cls.tempdir.cleanup)
        os.environ['SECRET_KEY'] = 'license-security-test-' + '2' * 48
        os.environ['ADMIN_PASSWORD'] = 'test-only-admin-password'
        os.environ['ADMIN_USERNAME'] = 'admin'
        os.environ['DATABASE_URL'] = 'sqlite:///' + os.path.join(cls.tempdir.name, 'security.db')
        os.environ['LS_BASE_DIR'] = cls.tempdir.name
        os.environ['LOG_FILE'] = os.path.join(cls.tempdir.name, 'security.log')
        os.environ['LS_ENABLE_SCHEDULERS'] = '0'
        os.environ['CSRF_ENFORCE'] = '1'
        os.environ['TRUSTED_PROXY'] = '0'
        os.environ['MESSAGE_ENCRYPTION_KEY'] = 'license-server-test-only-key'

        from app import app
        from extensions import db
        cls.app = app
        cls.db = db
        cls.app.config.update(TESTING=True)

    @classmethod
    def tearDownClass(cls):
        with cls.app.app_context():
            cls.db.session.remove()
            cls.db.drop_all()
            cls.db.engine.dispose()

    def setUp(self):
        self.ctx = self.app.app_context()
        self.ctx.push()
        self.db.session.remove()
        self.db.drop_all()
        self.db.create_all()
        from extensions import limiter
        try:
            limiter.reset()
        except Exception:
            pass
        self.client = self.app.test_client()

    def tearDown(self):
        self.db.session.remove()
        self.ctx.pop()

    def _license(self, **kwargs):
        from models import License
        values = {
            'key': 'test-' + uuid.uuid4().hex,
            'customer': 'Тестовая организация',
            'plan': 'pro',
            'max_installs': 1,
            'is_active': True,
        }
        values.update(kwargs)
        lic = License(**values)
        self.db.session.add(lic)
        self.db.session.commit()
        return lic

    def _account(self, email='client@example.test', active=True):
        from models import ClientAccount
        acc = ClientAccount(email=email, name='Тестовый клиент', is_active=active)
        acc.set_password('test-password-123')
        self.db.session.add(acc)
        self.db.session.commit()
        return acc

    def _client_session(self, acc):
        with self.client.session_transaction() as sess:
            sess['client_id'] = acc.id
            sess['client_email'] = acc.email
            sess['client_name'] = acc.name
            sess['csrf_token'] = 'test-csrf-token'

    def _admin_session(self, username='admin', superadmin=True):
        with self.client.session_transaction() as sess:
            sess['admin_logged_in'] = True
            sess['admin_username'] = username
            sess['admin_is_super'] = superadmin
            sess['csrf_token'] = 'test-csrf-token'

    def _registration_form(self):
        response = self.client.get('/register')
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        match = re.search(r'name="registration_token" value="([^"]+)"', page)
        self.assertIsNotNone(match)
        with self.client.session_transaction() as sess:
            sess['csrf_token'] = 'registration-test-csrf-token'
        return match.group(1), {
            '_csrf_token': 'registration-test-csrf-token',
            'org_name': 'Тестовый колледж',
            'admin_name': 'Тестовый администратор',
            'admin_email': 'new-reg@example.test',
            'institution_type': 'spo',
            'plan': 'self_hosted',
            'consent_pd': 'on',
        }

    def _headers(self, lic):
        return {'Authorization': 'Bearer ' + lic.key}

    def _feedback(self, lic, title='Обращение', **kwargs):
        from models import FeedbackItem
        item = FeedbackItem(
            license_id=lic.id,
            title=title,
            description='Достаточно длинное описание обращения',
            **kwargs
        )
        self.db.session.add(item)
        self.db.session.commit()
        return item

    def test_inactive_and_expired_licenses_are_rejected(self):
        inactive = self._license(is_active=False)
        expired = self._license(expires_at=datetime.now(timezone.utc) - timedelta(days=1))
        for lic in (inactive, expired):
            with self.subTest(license=lic.key):
                response = self.client.post('/api/v1/license/validate',
                                            json={}, headers=self._headers(lic))
                self.assertEqual(response.status_code, 403)
                self.assertFalse(response.get_json()['valid'])

    def test_inactive_install_cannot_validate_or_update_last_seen(self):
        from models import LicenseInstall
        lic = self._license()
        old_seen = datetime(2020, 1, 1, tzinfo=timezone.utc)
        install = LicenseInstall(
            license_id=lic.id, instance_id='inactive-instance',
            is_active=False, last_seen=old_seen
        )
        self.db.session.add(install)
        self.db.session.commit()
        response = self.client.post(
            '/api/v1/license/validate', json={'instance_id': install.instance_id},
            headers=self._headers(lic)
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(response.get_json()['valid'])
        self.db.session.refresh(install)
        self.assertEqual(install.last_seen.year, 2020)

    def test_inactive_install_reactivation_respects_limit(self):
        from models import LicenseInstall
        lic = self._license(max_installs=1)
        active = LicenseInstall(license_id=lic.id, instance_id='active', is_active=True)
        inactive = LicenseInstall(license_id=lic.id, instance_id='inactive', is_active=False)
        self.db.session.add_all([active, inactive])
        self.db.session.commit()
        response = self.client.post(
            '/api/v1/license/activate', json={'instance_id': 'inactive'},
            headers=self._headers(lic)
        )
        self.assertEqual(response.status_code, 409)
        self.db.session.refresh(inactive)
        self.assertFalse(inactive.is_active)

    def test_already_active_install_can_refresh_at_limit(self):
        from models import LicenseInstall
        lic = self._license(max_installs=1)
        install = LicenseInstall(license_id=lic.id, instance_id='active', is_active=True)
        self.db.session.add(install)
        self.db.session.commit()
        response = self.client.post(
            '/api/v1/license/activate', json={'instance_id': 'active'},
            headers=self._headers(lic)
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()['activated'])

    def test_license_status_rejects_key_mismatch(self):
        first = self._license()
        second = self._license()
        response = self.client.get('/api/v1/license/' + second.key,
                                   headers=self._headers(first))
        self.assertEqual(response.status_code, 403)

    def test_feedback_negative_limits_are_clamped(self):
        lic = self._license()
        for n in range(3):
            self._feedback(
                lic, title=f'Обращение {n}', developer_response='Ответ',
                responded_at=datetime.now(timezone.utc)
            )
        response = self.client.get('/api/v1/feedback?limit=-1', headers=self._headers(lic))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['count'], 1)
        response = self.client.get('/api/v1/feedback/responses?limit=-1',
                                   headers=self._headers(lic))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['count'], 1)

    def test_attachment_message_must_belong_to_same_ticket(self):
        from models import FeedbackAttachment, FeedbackMessage
        first_lic = self._license()
        second_lic = self._license()
        own_item = self._feedback(first_lic, title='Своё обращение')
        foreign_item = self._feedback(second_lic, title='Чужое обращение')
        foreign_message = FeedbackMessage(
            feedback_id=foreign_item.id, sender_type='client', body='Чужое сообщение'
        )
        self.db.session.add(foreign_message)
        self.db.session.commit()

        def fake_save(feedback_id, message_id, file_obj, **kwargs):
            att = FeedbackAttachment(
                feedback_id=feedback_id, message_id=message_id,
                filename='evidence.txt', stored_name='not-written.txt', size_bytes=8
            )
            self.db.session.add(att)
            self.db.session.commit()
            return att

        with mock.patch('routes.client._save_feedback_attachment', side_effect=fake_save):
            response = self.client.post(
                f'/api/v1/feedback/{own_item.id}/attachment',
                data={'message_id': str(foreign_message.id),
                      'attachment': (io.BytesIO(b'evidence'), 'evidence.txt')},
                headers=self._headers(first_lic),
                content_type='multipart/form-data'
            )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(FeedbackAttachment.query.count(), 0)

    def test_client_support_rejects_foreign_instance(self):
        from models import FeedbackItem, Registration
        own = self._account('own@example.test')
        foreign = self._account('foreign@example.test')
        own_lic = self._license()
        foreign_lic = self._license()
        self.db.session.add_all([
            Registration(org_name='Own', subdomain='own', admin_email=own.email,
                         admin_name='Own', license_id=own_lic.id),
            Registration(org_name='Foreign', subdomain='foreign', admin_email=foreign.email,
                         admin_name='Foreign', license_id=foreign_lic.id),
        ])
        self.db.session.commit()
        foreign_reg = Registration.query.filter_by(subdomain='foreign').one()
        self._client_session(own)
        with mock.patch('routes.admin.notify_new_ticket'):
            response = self.client.post('/dashboard/support', data={
                '_csrf_token': 'test-csrf-token',
                'subject': 'Тестовое обращение',
                'body': 'Проверка принадлежности инстанса',
                'instance_id': str(foreign_reg.id),
            })
        self.assertEqual(response.status_code, 403)
        self.assertEqual(FeedbackItem.query.count(), 0)

    def test_deactivated_client_session_is_revoked(self):
        acc = self._account(active=False)
        self._client_session(acc)
        response = self.client.get('/dashboard')
        self.assertEqual(response.status_code, 302)
        self.assertIn('/login', response.headers['Location'])
        with self.client.session_transaction() as sess:
            self.assertNotIn('client_id', sess)

    def test_deactivated_admin_session_is_revoked(self):
        from models import AdminUser
        admin = AdminUser(username='secondary', email='admin@example.test',
                          is_active=False, is_superadmin=False)
        admin.set_password('test-password-123')
        self.db.session.add(admin)
        self.db.session.commit()
        self._admin_session(username='secondary', superadmin=False)
        response = self.client.get('/admin/')
        self.assertEqual(response.status_code, 302)
        self.assertIn('/admin/login', response.headers['Location'])
        with self.client.session_transaction() as sess:
            self.assertFalse(sess.get('admin_logged_in', False))

    def test_csrf_fails_closed_even_without_optional_env_flag(self):
        from models import FeedbackItem
        acc = self._account()
        self._client_session(acc)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('CSRF_ENFORCE', None)
            with mock.patch('routes.admin.notify_new_ticket'):
                response = self.client.post('/dashboard/support', data={
                    'subject': 'Без CSRF', 'body': 'Запрос должен быть отклонён'
                })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(FeedbackItem.query.count(), 0)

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

    def test_public_browser_posts_require_csrf(self):
        paths = ('/register', '/register/confirm/test-only', '/register/resend',
                 '/survey', '/unsubscribe/confirm')
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('CSRF_ENFORCE', None)
            for path in paths:
                with self.subTest(path=path, token='missing'):
                    self.assertEqual(self.client.post(path).status_code, 400)
            with self.client.session_transaction() as sess:
                sess['csrf_token'] = 'expected-public-csrf-token'
            for path in paths:
                with self.subTest(path=path, token='invalid'):
                    response = self.client.post(path, data={'_csrf_token': 'wrong-token'})
                    self.assertEqual(response.status_code, 400)

    def test_public_posts_accept_valid_csrf(self):
        with self.client.session_transaction() as sess:
            sess['csrf_token'] = 'expected-public-csrf-token'
        response = self.client.post('/register/resend', data={
            '_csrf_token': 'expected-public-csrf-token',
            'email': 'missing@example.test',
        })
        self.assertEqual(response.status_code, 200)
        response = self.client.post('/survey', json={'q1': 'Да'}, headers={
            'X-CSRFToken': 'expected-public-csrf-token',
        })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()['ok'])

    def test_register_page_contains_csrf_token(self):
        response = self.client.get('/register')
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn('name="_csrf_token"', page)
        self.assertIn('name="registration_token"', page)
        self.assertIn('name="website"', page)

    def test_register_rejects_honeypot_and_missing_form_token(self):
        from models import Registration
        token, data = self._registration_form()
        self.client.environ_base['REMOTE_ADDR'] = '203.0.113.51'
        data.update(registration_token=token, website='https://bot.example')
        with mock.patch('routes.public.time.time', return_value=time.time() + 5):
            response = self.client.post('/register', data=data)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Registration.query.count(), 0)

        data.pop('registration_token')
        data.pop('website')
        response = self.client.post('/register', data=data)
        self.assertEqual(response.status_code, 400)
        self.assertIn('Проверка формы не пройдена', response.get_data(as_text=True))
        self.assertEqual(Registration.query.count(), 0)

    def test_register_rejects_fast_post_and_token_replay(self):
        from models import Registration
        token, data = self._registration_form()
        self.client.environ_base['REMOTE_ADDR'] = '203.0.113.52'
        data['registration_token'] = token
        response = self.client.post('/register', data=data)
        self.assertEqual(response.status_code, 400)
        self.assertIn('слишком быстро', response.get_data(as_text=True))
        self.assertEqual(Registration.query.count(), 0)

        with mock.patch('routes.public.time.time', return_value=time.time() + 5), \
                mock.patch('utils._send_registration_confirm') as send_confirm:
            response = self.client.post('/register', data=data)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Registration.query.count(), 1)
        send_confirm.assert_called_once()

        response = self.client.post('/register', data=data)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Registration.query.count(), 1)

    def test_rate_limit_returns_branded_html_page(self):
        self.client.environ_base['REMOTE_ADDR'] = '203.0.113.60'
        for _ in range(5):
            self.assertEqual(self.client.get('/register').status_code, 200)
        response = self.client.get('/register')
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        self.assertGreaterEqual(int(response.headers['Retry-After']), 1)
        page = response.get_data(as_text=True)
        self.assertIn('Нужна короткая пауза', page)
        self.assertIn('Ограничение запросов</p>', page)
        self.assertNotIn('Ограничение запросов · 429', page)
        self.assertIn('id="retryButton"', page)
        self.assertIn('window.location.assign("/register")', page)
        self.assertNotIn('5 per 1 minute', page)

    def test_rate_limit_keeps_json_for_api_clients(self):
        self.client.environ_base['REMOTE_ADDR'] = '203.0.113.61'
        headers = {'Accept': 'application/json'}
        for _ in range(5):
            self.assertEqual(self.client.get('/register', headers=headers).status_code, 200)
        response = self.client.get('/register', headers=headers)
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.content_type, 'application/json')
        self.assertEqual(response.get_json()['error'], 'rate_limit_exceeded')
        self.assertGreaterEqual(response.get_json()['retry_after'], 1)

    def test_release_upload_cannot_escape_releases_directory(self):
        root = os.path.join(self.tempdir.name, 'release-upload')
        releases = os.path.join(root, 'releases')
        os.makedirs(releases)
        self._admin_session()
        with mock.patch('routes.admin.RELEASES_DIR', releases), \
                mock.patch('routes.admin.RELEASE_FILE', os.path.join(root, 'release.json')):
            response = self.client.post('/admin/updates/release', data={
                '_csrf_token': 'test-csrf-token', 'action': 'upload',
                'release_file': (io.BytesIO(b'not-a-tar'), '../outside.tar.gz')
            }, content_type='multipart/form-data')
        self.assertEqual(response.status_code, 302)
        self.assertFalse(os.path.exists(os.path.join(root, 'outside.tar.gz')))
        self.assertEqual(os.listdir(releases), [])

    def _tar_with_member(self, kind):
        path = os.path.join(self.tempdir.name, kind + '.tar.gz')
        with tarfile.open(path, 'w:gz') as tar:
            if kind == 'traversal':
                info = tarfile.TarInfo('../escaped.txt')
                payload = b'escaped'
                info.size = len(payload)
                tar.addfile(info, io.BytesIO(payload))
            else:
                info = tarfile.TarInfo('passwd-link')
                info.type = tarfile.SYMTYPE
                info.linkname = '/etc/passwd'
                tar.addfile(info)
        return path

    def test_tar_extraction_rejects_traversal_and_symlinks(self):
        from utils import _safe_extract_tar
        for kind in ('traversal', 'symlink'):
            with self.subTest(kind=kind):
                destination = os.path.join(self.tempdir.name, 'extract-' + kind)
                os.makedirs(destination)
                with self.assertRaises(ValueError):
                    _safe_extract_tar(self._tar_with_member(kind), destination)
                self.assertEqual(os.listdir(destination), [])

    def test_admin_mutating_content_routes_are_post_only(self):
        expected = {
            'admin.admin_blog_delete', 'admin.admin_blog_toggle',
            'admin.admin_testimonial_delete', 'admin.admin_testimonial_toggle',
        }
        rules = {rule.endpoint: rule for rule in self.app.url_map.iter_rules()}
        for endpoint in expected:
            with self.subTest(endpoint=endpoint):
                self.assertEqual(rules[endpoint].methods - {'HEAD', 'OPTIONS'}, {'POST'})

    def test_deploy_log_escapes_html(self):
        from models import Registration
        reg = Registration(org_name='XSS', subdomain='xss', admin_email='xss@example.test',
                           admin_name='XSS', deploy_log='<img src=x onerror=alert(1)>')
        self.db.session.add(reg)
        self.db.session.commit()
        self._admin_session()
        response = self.client.get(f'/admin/instances/{reg.id}/log')
        self.assertEqual(response.status_code, 200)
        html = response.get_json()['html']
        self.assertNotIn('<img src=x', html)
        self.assertIn('&lt;img', html)

    def test_feedback_polling_does_not_concatenate_untrusted_html(self):
        lic = self._license()
        item = self._feedback(lic)
        self._admin_session()
        response = self.client.get(f'/admin/feedback/{item.id}')
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertNotIn("' + msg.body + '", page)
        self.assertNotIn("' + msg.sender_name + '", page)

    def test_backup_dashboard_renders_operational_controls(self):
        from models import Registration
        Registration.query.delete()
        self.db.session.add(Registration(
            org_name='Тестовый колледж', subdomain='test-college',
            admin_email='backup@example.test', admin_name='Администратор',
            status='active', plan='cloud'
        ))
        self.db.session.commit()
        with tempfile.TemporaryDirectory() as backup_dir:
            paths = {}
            for name in ('license_server_20261229_020000.tar.gz',
                         'instance_test-college_20261229_030000.tar.gz'):
                path = os.path.join(backup_dir, name)
                paths[name] = path
                with open(path, 'wb') as handle:
                    handle.write(b'backup-test')
            now = time.time()
            os.utime(paths['instance_test-college_20261229_030000.tar.gz'],
                     (now, now))
            os.utime(paths['license_server_20261229_020000.tar.gz'],
                     (now + 60, now + 60))
            self._admin_session()
            with mock.patch('routes.admin.BACKUP_DIR', backup_dir):
                response = self.client.get('/admin/backups')
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        for element_id in ('backupSearch', 'backupSort', 'createBackupForm',
                           'backupSchedule', 'backupCleanup', 'backupMigration',
                           'adminMenuButton', 'adminSidebar', 'adminNavBackdrop'):
            self.assertIn(f'id="{element_id}"', page)
        self.assertIn('aria-expanded="false"', page)
        self.assertLess(
            page.index('license_server_20261229_020000.tar.gz'),
            page.index('instance_test-college_20261229_030000.tar.gz')
        )
        self.assertIn('license_server_20261229_020000.tar.gz', page)
        self.assertIn('instance_test-college_20261229_030000.tar.gz', page)
        self.assertIn('test-college — Тестовый колледж', page)
        self.assertIn('name="auto_backup_days"', page)
        self.assertIn('.bk-layout', page)
        self.assertIn('body:has(.backup-page) .page-content { background: #fff; }', page)
        self.assertIn('href="/admin/updates/instances"', page)
        self.assertNotIn('href="/admin/updates"', page)

    def test_backup_cleanup_uses_the_dashboard_directory(self):
        from models import ServerSetting
        with tempfile.TemporaryDirectory() as backup_dir, \
                tempfile.TemporaryDirectory() as unrelated_dir:
            ServerSetting.set('backup_dir', unrelated_dir)
            now = time.time()
            old = now - 40 * 86400
            files = {
                'license_server_old.tar.gz': old,
                'license_server_new.tar.gz': now,
                'instance_demo_old.tar.gz': old,
                'instance_demo_new.tar.gz': now,
            }
            for name, mtime in files.items():
                path = os.path.join(backup_dir, name)
                with open(path, 'wb') as handle:
                    handle.write(b'backup-test')
                os.utime(path, (mtime, mtime))
            unrelated = os.path.join(unrelated_dir, 'license_server_unrelated.tar.gz')
            with open(unrelated, 'wb') as handle:
                handle.write(b'do-not-delete')
            os.utime(unrelated, (old, old))

            self._admin_session()
            with mock.patch('routes.admin.BACKUP_DIR', backup_dir):
                response = self.client.post('/admin/backups/cleanup', data={
                    'days': '30', 'max_per_instance': '10',
                    'csrf_token': 'test-csrf-token',
                }, follow_redirects=True)

            self.assertEqual(response.status_code, 200)
            self.assertIn('Удалено 2 старых бэкапов', response.get_data(as_text=True))
            self.assertFalse(os.path.exists(os.path.join(
                backup_dir, 'license_server_old.tar.gz')))
            self.assertFalse(os.path.exists(os.path.join(
                backup_dir, 'instance_demo_old.tar.gz')))
            self.assertTrue(os.path.exists(os.path.join(
                backup_dir, 'license_server_new.tar.gz')))
            self.assertTrue(os.path.exists(os.path.join(
                backup_dir, 'instance_demo_new.tar.gz')))
            self.assertTrue(os.path.exists(unrelated))

    def test_health_does_not_disclose_database_error(self):
        with mock.patch('extensions.db.session.execute', side_effect=Exception('secret-db-details')):
            response = self.client.get('/health')
        self.assertEqual(response.status_code, 503)
        self.assertNotIn('secret-db-details', response.get_data(as_text=True))
        self.assertEqual(response.get_json()['checks']['db'], 'error')

    def test_security_headers_and_request_body_limit(self):
        response = self.client.get('/')
        self.assertEqual(response.headers.get('X-Content-Type-Options'), 'nosniff')
        self.assertEqual(response.headers.get('X-Frame-Options'), 'SAMEORIGIN')
        self.assertEqual(response.headers.get('Referrer-Policy'),
                         'strict-origin-when-cross-origin')
        self.assertGreater(self.app.config.get('MAX_CONTENT_LENGTH', 0), 0)

    def test_webdav_password_is_not_exposed_in_process_arguments(self):
        from backup_destinations import _webdav_upload
        path = os.path.join(self.tempdir.name, 'backup.tar.gz')
        with open(path, 'wb') as output:
            output.write(b'backup')

        class Response:
            status = 201
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        with mock.patch('urllib.request.urlopen', return_value=Response()) as urlopen, \
                mock.patch('subprocess.run') as subprocess_run:
            uploaded = _webdav_upload(
                path, 'https://webdav.example.test', 'user', 'secret', '/backups'
            )
        self.assertTrue(uploaded)
        subprocess_run.assert_not_called()
        put_request = urlopen.call_args_list[1].args[0]
        self.assertEqual(put_request.get_method(), 'PUT')
        self.assertEqual(put_request.get_header('Content-length'), '6')

    def test_redis_brute_force_state_is_shared_and_unblockable(self):
        from security import (
            blocked_remaining, get_blocked_ips, get_suspicious_ips, is_ip_blocked,
            record_failed_attempt, unblock_ip,
        )
        redis = _FakeRedis()
        with mock.patch('security._get_redis', return_value=redis):
            self.assertFalse(record_failed_attempt('203.0.113.10'))
            self.assertFalse(record_failed_attempt('203.0.113.10'))
            suspicious = get_suspicious_ips()
            self.assertEqual(suspicious[0]['ip'], '203.0.113.10')
            self.assertEqual(suspicious[0]['attempts'], 2)
            self.assertTrue(record_failed_attempt('203.0.113.10'))
            self.assertGreater(blocked_remaining('203.0.113.10'), 3500)
            self.assertTrue(is_ip_blocked('203.0.113.10'))
            blocked = get_blocked_ips()
            self.assertEqual(blocked[0]['ip'], '203.0.113.10')
            self.assertEqual(blocked[0]['attempts'], 3)
            self.assertEqual(get_suspicious_ips(), [])
            self.assertTrue(unblock_ip('203.0.113.10'))
            self.assertFalse(is_ip_blocked('203.0.113.10'))

    def test_redis_outage_fails_closed(self):
        from security import blocked_remaining, record_failed_attempt
        with mock.patch('security._get_redis', side_effect=ConnectionError('unavailable')):
            self.assertGreater(blocked_remaining('203.0.113.11'), 0)
            self.assertTrue(record_failed_attempt('203.0.113.11'))

    def test_external_backup_without_age_recipient_is_not_sent(self):
        import backup_destinations
        path = os.path.join(self.tempdir.name, 'plain-backup.tar.gz')
        with open(path, 'wb') as output:
            output.write(b'backup')

        def settings(key, env_key, default=''):
            return 'true' if key == 'backup_yadisk_enabled' else ''

        with mock.patch.object(backup_destinations, '_gs', side_effect=settings), \
                mock.patch.object(backup_destinations, 'upload_to_sftp') as sftp, \
                mock.patch.object(backup_destinations, 'upload_to_yadisk') as yadisk, \
                mock.patch.object(backup_destinations, 'upload_to_mailcloud') as mailcloud:
            self.assertEqual(backup_destinations.upload_backup(path), [])
        sftp.assert_not_called()
        yadisk.assert_not_called()
        mailcloud.assert_not_called()

    def test_encrypted_external_backup_is_sent(self):
        import backup_destinations
        plain = os.path.join(self.tempdir.name, 'to-encrypt.tar.gz')
        encrypted = plain + '.age'
        with open(plain, 'wb') as output:
            output.write(b'plain')
        with open(encrypted, 'wb') as output:
            output.write(b'encrypted')

        def settings(key, env_key, default=''):
            return 'true' if key == 'backup_yadisk_enabled' else ''

        with mock.patch.object(backup_destinations, '_gs', side_effect=settings), \
                mock.patch.object(backup_destinations, '_encrypt_for_upload', return_value=encrypted), \
                mock.patch.object(backup_destinations, 'upload_to_yadisk', return_value=True) as yadisk, \
                mock.patch.object(backup_destinations, 'upload_to_sftp', return_value=False), \
                mock.patch.object(backup_destinations, 'upload_to_mailcloud', return_value=False):
            self.assertEqual(backup_destinations.upload_backup(plain), ['Яндекс.Диск'])
        yadisk.assert_called_once_with(encrypted)
        self.assertFalse(os.path.exists(encrypted))

    def test_direct_external_destinations_reject_plaintext_backup(self):
        import backup_destinations
        path = os.path.join(self.tempdir.name, 'direct-backup.tar.gz')
        with mock.patch.object(backup_destinations, '_gs', return_value='true'), \
                mock.patch.object(backup_destinations, '_webdav_upload') as webdav:
            self.assertFalse(backup_destinations.upload_to_sftp(path))
            self.assertFalse(backup_destinations.upload_to_yadisk(path))
            self.assertFalse(backup_destinations.upload_to_mailcloud(path))
        webdav.assert_not_called()

    def test_plaintext_password_migration_clears_values_and_preserves_hashes(self):
        from migrations.clear_plaintext_passwords import run
        from models import AdminUser, ClientAccount
        client = ClientAccount(email='migration@example.test', name='Migration', plain_password='old')
        client.set_password('new-password-123')
        client.plain_password = 'legacy-client'
        admin = AdminUser(username='migration-admin', email='migration-admin@example.test')
        admin.set_password('new-password-123')
        admin.plain_password = 'legacy-admin'
        self.db.session.add_all([client, admin])
        self.db.session.commit()
        hashes = (client.password_hash, admin.password_hash)

        self.assertEqual(run(self.db), 2)
        self.assertIsNone(client.plain_password)
        self.assertIsNone(admin.plain_password)
        self.assertEqual((client.password_hash, admin.password_hash), hashes)
        self.assertEqual(run(self.db), 0)

    def test_legacy_plaintext_password_is_never_displayed(self):
        from models import Registration
        from routes.admin import _get_cabinet_password
        acc = self._account('legacy@example.test')
        acc.plain_password = 'legacy-secret'
        reg = Registration(org_name='Legacy', subdomain='legacy', admin_email=acc.email,
                           admin_name='Legacy')
        self.db.session.add(reg)
        self.db.session.commit()
        self.assertEqual(_get_cabinet_password(reg), '—')

    def test_password_change_clears_legacy_plaintext(self):
        from models import AdminUser, ClientAccount
        for obj in (
            ClientAccount(email='plain@example.test', name='Plain', plain_password='old'),
            AdminUser(username='plain', email='plain-admin@example.test', plain_password='old'),
        ):
            with self.subTest(model=type(obj).__name__):
                obj.set_password('new-password-123')
                self.assertIsNone(obj.plain_password)


if __name__ == '__main__':
    unittest.main()
