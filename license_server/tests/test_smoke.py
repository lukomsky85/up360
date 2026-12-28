import os
import tempfile
import unittest
from unittest import mock


class LicenseServerSmokeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tempdir = tempfile.TemporaryDirectory()
        os.environ['SECRET_KEY'] = 'test-secret-key-' + '0' * 48
        os.environ['ADMIN_PASSWORD'] = 'test-only-password'
        os.environ['DATABASE_URL'] = 'sqlite:///' + os.path.join(cls.tempdir.name, 'test.db')
        os.environ['LS_BASE_DIR'] = cls.tempdir.name
        os.environ['LOG_FILE'] = os.path.join(cls.tempdir.name, 'test.log')
        os.environ['LS_ENABLE_SCHEDULERS'] = '0'
        os.environ['CSRF_ENFORCE'] = '1'
        os.environ['MESSAGE_ENCRYPTION_KEY'] = 'license-server-smoke-test-only-key'

        from app import app
        cls.app = app
        cls.app.config.update(TESTING=True)
        from extensions import db
        with cls.app.app_context():
            db.create_all()
        cls.client = cls.app.test_client()

    @classmethod
    def tearDownClass(cls):
        from extensions import db
        with cls.app.app_context():
            db.session.remove()
            db.engine.dispose()
        cls.tempdir.cleanup()

    def test_landing_page(self):
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)

    def test_admin_login_page(self):
        # Для smoke-теста страницы эмулируем доступное общее хранилище Redis.
        with mock.patch('security.blocked_remaining', return_value=0):
            response = self.client.get('/admin/login')
        self.assertEqual(response.status_code, 200)

    def test_metrics_local_access(self):
        response = self.client.get('/metrics')
        self.assertEqual(response.status_code, 200)

    def test_metrics_reject_forwarded_request(self):
        response = self.client.get('/metrics', headers={'X-Forwarded-For': '203.0.113.10'})
        self.assertEqual(response.status_code, 404)


if __name__ == '__main__':
    unittest.main()
