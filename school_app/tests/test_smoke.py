import os
import tempfile
import unittest


class SchoolAppSmokeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tempdir = tempfile.TemporaryDirectory()
        os.environ['SECRET_KEY'] = 'test-secret-key-' + '0' * 48
        os.environ['INSTANCE_DIR'] = os.path.join(cls.tempdir.name, 'instance')
        os.environ['DATABASE_URL'] = 'sqlite:///' + os.path.join(cls.tempdir.name, 'test.db')
        os.environ['REMOTE_FEEDBACK_ENABLED'] = 'false'
        os.environ['SQLITE_WAL'] = '0'

        from app import create_app
        from config import TestingConfig
        from extensions import db

        cls.db = db
        cls.app = create_app(TestingConfig)
        cls.app.config.update(SERVER_NAME=None)
        with cls.app.app_context():
            db.create_all()
        cls.client = cls.app.test_client()

    @classmethod
    def tearDownClass(cls):
        with cls.app.app_context():
            cls.db.session.remove()
            cls.db.engine.dispose()
        cls.tempdir.cleanup()

    def test_login_page(self):
        response = self.client.get('/login')
        self.assertEqual(response.status_code, 200)
        self.assertIn('text/html', response.content_type)

    def test_database_is_empty_and_available(self):
        from models import User
        with self.app.app_context():
            self.assertEqual(User.query.count(), 0)


if __name__ == '__main__':
    unittest.main()
