"""Подтверждение email пользователей.

Письма системы (уведомления администраторам, техработы) уходят только на подтверждённые адреса.
Ссылка подписана SECRET_KEY и привязана к адресу: если email сменили — старая ссылка не сработает.
"""
from datetime import datetime, timezone

from flask import current_app, url_for
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

SALT = 'email-confirm-v1'
MAX_AGE = 7 * 24 * 3600          # неделя: преподаватели открывают почту не каждый день


def _ser():
    return URLSafeTimedSerializer(current_app.config['SECRET_KEY'], salt=SALT)


def make_token(user):
    return _ser().dumps({'u': user.id, 'e': (user.email or '').lower()})


def read_token(token):
    """→ (данные или None, 'ok' | 'expired' | 'bad')."""
    try:
        return _ser().loads(token, max_age=MAX_AGE), 'ok'
    except SignatureExpired:
        return None, 'expired'
    except BadSignature:
        return None, 'bad'


def is_confirmed(user):
    return bool(user and user.email and getattr(user, 'email_confirmed_at', None))


def confirmed(users):
    """Только пользователи с подтверждённым email — им можно писать."""
    return [u for u in users if is_confirmed(u)]


def reset(user):
    """Email изменён — нужно подтвердить заново."""
    user.email_confirmed_at = None


def mark_confirmed(user):
    user.email_confirmed_at = datetime.now(timezone.utc)


def send_confirmation(user, new_account=False, role_label=None):
    """Письмо со ссылкой подтверждения. При создании аккаунта — вместе с данными для входа."""
    if not user or not user.email or user.email.lower().endswith('@school.local'):
        return False
    from utils.email import send_template_email
    link = url_for('auth.confirm_email', token=make_token(user), _external=True)
    if new_account:
        return send_template_email('account_created', 'Ваш аккаунт в Учебном Плане 360° создан', [user.email],
                                   username=user.username, role=role_label or user.role,
                                   login_url=url_for('auth.login', _external=True), confirm_url=link)
    return send_template_email('email_confirm', 'Подтвердите email — Учебный План 360°', [user.email],
                               username=user.username, confirm_url=link)
