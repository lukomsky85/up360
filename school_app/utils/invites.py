"""Приглашения по почте (3.7.30): вместо файла с паролями — письмо со ссылкой, по которой человек сам задаёт пароль.

Ссылка подписана SECRET_KEY, действует 14 дней и одноразовая: в неё зашит отпечаток текущего пароля
(после установки пароля ссылка перестаёт подходить) и адрес, на который ушло письмо (сменили адрес — ссылка
не подходит). Переход по ссылке из письма заодно подтверждает этот адрес.

Отправка идёт в фоне и с паузами: облачная почта пропускает не больше 30 писем в минуту и 200 в сутки
на учреждение. Итог записывается в журнал событий (people_invite_done) и виден в «Людях»."""
import hashlib
import threading
import time
from datetime import datetime, timedelta, timezone

from flask import current_app, url_for
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from config import PASSWORD_MIN_LENGTH

SALT = 'invite-v1'
MAX_DAYS = 14
MAX_AGE = MAX_DAYS * 24 * 3600
MIN_LEN = PASSWORD_MIN_LENGTH
PAUSE = 2.5                      # секунд между письмами: ≤ 24 в минуту
BAD_DOMAINS = ('local', 'localhost', 'invalid', 'test', 'example', 'lan', 'internal')

GUIDE = {'admin': 'admin', 'methodist': 'methodist', 'dispatcher': 'dispatcher', 'teacher': 'teacher',
         'department_head': 'dept', 'dean': 'dean', 'student': 'student', 'parent': 'parent', 'curator': 'teacher-curator'}


def guide_url(role):
    return 'https://up-360.ru/guide#' + GUIDE.get(role or '', 'start')


def _ser():
    return URLSafeTimedSerializer(current_app.config['SECRET_KEY'], salt=SALT)


def _fp(user):
    return hashlib.sha256((user.password_hash or '').encode()).hexdigest()[:16]


def make_token(user):
    return _ser().dumps({'u': user.id, 'h': _fp(user), 'e': (user.email or '').lower()})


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
    if (not user or not user.is_active or data.get('h') != _fp(user)
            or data.get('e') != (user.email or '').lower()):
        return None, 'bad'
    return user, 'ok'


def usable_email(addr):
    a = (addr or '').strip().lower()
    if not a or '@' not in a or len(a) > 254 or any(c in a for c in ' ,;<>'):
        return ''
    if a.rsplit('@', 1)[1].rsplit('.', 1)[-1] in BAD_DOMAINS or a.endswith('@school.local'):
        return ''
    return a


def org_name():
    try:
        from utils.settings import get_setting
        return str(get_setting('org_name') or get_setting('license_customer') or '')
    except Exception:
        return ''


def prepare(users_with_teacher):
    """[(user, teacher|None)] → (готовые письма [(user_id, email, subject, html, text, name)], без почты [имена]).
    Почта берётся из учётной записи, а если её нет — из карточки преподавателя (и записывается в учётную запись,
    если такой адрес ни у кого больше не занят). Письма собираются здесь, в запросе: в фоне нет адреса сайта."""
    from flask import render_template
    from extensions import db
    from models import User
    from utils.email import html_to_text
    from utils.terminology import role_label
    org = org_name()
    ready, no_mail = [], []
    for u, t in users_with_teacher:
        addr = usable_email(u.email) or usable_email(getattr(t, 'email', None))
        if not addr:
            no_mail.append(u.full_name or u.username)
            continue
        if (u.email or '').lower() != addr:
            taken = User.query.filter(db.func.lower(User.email) == addr, User.id != u.id).first()
            if taken:
                no_mail.append(u.full_name or u.username)
                continue
            u.email = addr
            u.email_confirmed_at = None
        db.session.flush()
        link = url_for('auth.invite', token=make_token(u), _external=True)
        parts = (u.full_name or '').split()
        call = ' '.join(parts[1:3]) if len(parts) >= 3 else (u.full_name or u.username)
        html = render_template('emails/invite.html', name=call, username=u.username,
                               role=role_label(u.role_name or ''), org=org, link=link, days=MAX_DAYS,
                               login_url=url_for('auth.login', _external=True), guide=guide_url(u.role_name))
        subj = f'Приглашение в Учебный План 360°' + (f' — {org}' if org else '')
        ready.append((u.id, addr, subj, html, html_to_text(html), u.full_name or u.username))
    return ready, no_mail


def send_in_background(app, letters, by_user_id):
    """Отправка в фоне с паузами. Итог — запись people_invite_done в журнале событий."""
    def run():
        with app.app_context():
            from extensions import db
            from models import SystemLog
            from utils.email import send_email
            sent, failed = 0, []
            for i, (uid, addr, subj, html, text, name) in enumerate(letters):
                ok = False
                try:
                    ok = send_email(subj, [addr], html_body=html, text_body=text)
                except Exception as e:
                    current_app.logger.warning(f'Приглашение {addr}: {e}')
                if ok:
                    sent += 1
                    db.session.add(SystemLog(user_id=uid, action='invite_sent', resource_type='user', resource_id=uid,
                                             details='Отправлено приглашение по почте'))
                else:
                    failed.append(name)
                if i < len(letters) - 1:
                    time.sleep(PAUSE)
            details = f'Приглашения: отправлено {sent} из {len(letters)}'
            if failed:
                details += '. Не ушли: ' + ', '.join(failed)[:600]
            db.session.add(SystemLog(user_id=by_user_id, action='people_invite_done', resource_type='user', details=details))
            try:
                db.session.commit()
            except Exception:
                db.session.rollback()
            current_app.logger.info(details)
    th = threading.Thread(target=run, name='invites', daemon=True)
    th.start()
    return th


def status(user_id):
    """Последняя рассылка за сутки: {'running': bool, 'text': str} или None."""
    from models import SystemLog
    since = datetime.now(timezone.utc) - timedelta(days=1)
    try:
        last = (SystemLog.query.filter(SystemLog.user_id == user_id,
                                       SystemLog.action.in_(('people_invite', 'people_invite_done')))
                .order_by(SystemLog.id.desc()).first())
    except Exception:
        return None
    if not last:
        return None
    ts = last.created_at if last.created_at is None or last.created_at.tzinfo else last.created_at.replace(tzinfo=timezone.utc)
    if ts and ts < since:
        return None
    if last.action == 'people_invite':
        return {'running': True, 'text': last.details or 'Приглашения отправляются'}
    return {'running': False, 'text': last.details or ''}
