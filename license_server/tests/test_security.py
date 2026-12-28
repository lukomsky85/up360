"""Регрессионные проверки безопасности License Server.

Тесты работают только с временной SQLite-базой. Планировщики, внешние
уведомления и операции с рабочими инстансами отключены или заменены mock-ами.
"""
import atexit
import io
import os
import tarfile
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from unittest import mock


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
