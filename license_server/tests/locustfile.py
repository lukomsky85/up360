"""Нагрузочный сценарий Locust для отдельного тестового стенда.

Перед запуском задайте LS_TEST_HOST, SCHOOL_TEST_HOST, SCHOOL_TEST_USERNAME и
SCHOOL_TEST_PASSWORD. Не запускайте сценарий против рабочего контура.
"""
import os
import re

from locust import HttpUser, between, task


class LandingUser(HttpUser):
    """Обычный посетитель лендинга."""

    wait_time = between(1, 3)
    host = os.environ.get('LS_TEST_HOST', 'http://127.0.0.1:5001')

    @task(5)
    def landing(self):
        self.client.get('/', name='Лендинг')

    @task(2)
    def robots(self):
        self.client.get('/robots.txt', name='robots.txt')

    @task(1)
    def sitemap(self):
        self.client.get('/sitemap.xml', name='sitemap.xml')


class SchoolPlanUser(HttpUser):
    """Авторизованный пользователь отдельного тестового инстанса."""

    wait_time = between(2, 5)
    host = os.environ.get('SCHOOL_TEST_HOST', 'http://127.0.0.1:5000')
    feedback_id = int(os.environ.get('SCHOOL_TEST_FEEDBACK_ID', '1'))

    def on_start(self):
        response = self.client.get('/login', name='[setup] Страница логина')
        match = re.search(r'name="csrf_token" value="([^"]+)"', response.text)
        csrf_token = match.group(1) if match else ''
        self.client.post('/login', data={
            'username': os.environ.get('SCHOOL_TEST_USERNAME', 'admin'),
            'password': os.environ.get('SCHOOL_TEST_PASSWORD', ''),
            'csrf_token': csrf_token,
        }, allow_redirects=True, name='Логин')

    @task(4)
    def dashboard(self):
        self.client.get('/', name='Дашборд')

    @task(3)
    def feedback_list(self):
        self.client.get('/feedback/my', name='Мои обращения')

    @task(2)
    def feedback_detail(self):
        self.client.get(f'/feedback/{self.feedback_id}', name='Тикет')

    @task(1)
    def poll_messages(self):
        self.client.get(
            f'/feedback/api/{self.feedback_id}/messages?since=0',
            headers={'X-Requested-With': 'XMLHttpRequest'},
            name='Polling сообщений',
        )
