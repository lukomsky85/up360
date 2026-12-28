"""Обязательная смена стартового пароля (3.4.2).

Пользователю со стартовым паролем (выдан при переносе учётных записей) до смены пароля открыта
только страница смены пароля и выход."""
from flask import flash, g, redirect, request, session, url_for

ALLOWED = {'auth.change_password', 'auth.logout', 'static', 'auth.login', 'demo.demo_login', 'auth.forgot_password',
           'auth.reset_password', 'main.healthz', 'healthz'}


def init_app(app):
    @app.before_request
    def _must_change_password():
        uid = session.get('user_id')
        if not uid or request.endpoint in ALLOWED or (request.endpoint or '').endswith('.static'):
            return None
        try:
            from extensions import db
            from models import User
            u = db.session.get(User, uid)
            if u is not None and getattr(u, 'must_change_password', False):
                if request.method == 'GET':
                    flash('Сначала смените стартовый пароль на свой.', 'warning')
                return redirect(url_for('auth.change_password'))
        except Exception:
            from extensions import db
            db.session.rollback()
        return None
