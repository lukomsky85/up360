"""Сброс забытого пароля по ссылке из письма (3.2.97).

Ссылка подписана SECRET_KEY, действует 1 час и одноразовая: в неё зашит отпечаток текущего
пароля — после смены пароля старая ссылка перестаёт подходить.
Письмо уходит только на подтверждённый email. Ответ на запрос всегда одинаковый, чтобы по нему
нельзя было узнать, есть ли такой пользователь.
"""
import hashlib

from flask import current_app, url_for
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from config import PASSWORD_MIN_LENGTH

SALT = 'password-reset-v1'
MAX_AGE = 3600
MIN_LEN = PASSWORD_MIN_LENGTH


def _ser():
    return URLSafeTimedSerializer(current_app.config['SECRET_KEY'], salt=SALT)


def _fp(user):
    return hashlib.sha256((user.password_hash or '').encode()).hexdigest()[:16]


def make_token(user):
    return _ser().dumps({'u': user.id, 'h': _fp(user)})


def read_token(token):
    """→ (пользователь или None, 'ok' | 'expired' | 'bad')."""
    from extensions import db
    from models import User
    try:
        data = _ser().loads(token, max_age=MAX_AGE)
    except SignatureExpired:
        return None, 'expired'
    except BadSignature:
        return None, 'bad'
    user = db.session.get(User, data.get('u'))
    if not user or not user.is_active or data.get('h') != _fp(user):
        return None, 'bad'                       # пароль уже сменили или пользователь отключён
    return user, 'ok'


def find_user(identifier):
    from models import User
    ident = (identifier or '').strip()
    if not ident:
        return None
    if '@' in ident:
        return User.query.filter(User.email.ilike(ident)).first()
    return User.query.filter_by(username=ident).first()


def send_reset(user):
    """Письмо со ссылкой. False — письмо отправить нельзя (нет подтверждённого email или почты)."""
    from utils.email_confirm import is_confirmed
    from utils.email import send_template_email, mail_ready
    if not user or not user.is_active or not is_confirmed(user) or not mail_ready():
        return False
    link = url_for('auth.reset_password', token=make_token(user), _external=True)
    return send_template_email('password_reset', 'Сброс пароля — Учебный План 360°', [user.email],
                               username=user.username, reset_url=link)
