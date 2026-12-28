"""Панель администратора (3.3.5): что требует внимания и состояние системы.

Каждая проверка отдельная и безопасная: ошибка в одной не ломает панель.
"""
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

BACKUP_WARN_DAYS = 7


def _cloud():
    try:
        from utils.email import _is_cloud_plan
        return _is_cloud_plan()
    except Exception:
        return False


def _setting(key, default=''):
    from models import SystemSetting
    s = SystemSetting.query.filter_by(key=key).first()
    return (s.value or default) if s else default


def last_backup():
    """Самая свежая копия базы в instance/backups: (дата, имя) или None."""
    from flask import current_app
    d = Path(current_app.config.get('BACKUP_FOLDER') or os.path.join(current_app.instance_path, 'backups'))
    if not d.is_dir():
        return None
    files = [f for f in d.glob('*.db') if f.is_file()]
    if not files:
        return None
    f = max(files, key=lambda x: x.stat().st_mtime)
    return datetime.fromtimestamp(f.stat().st_mtime), f.name


def db_size():
    from extensions import db
    try:
        p = db.engine.url.database
        if p and os.path.exists(p):
            n = os.path.getsize(p)
            return f'{n / 1024 / 1024:.1f} МБ' if n >= 1024 * 1024 else f'{n / 1024:.0f} КБ'
    except Exception:
        pass
    return '—'


def status(has_update=False):
    """Состояние: версия, лицензия, почта, резервные копии, база."""
    from version import VERSION
    from utils.email import mail_ready
    cloud = _cloud()
    lic = _setting('license_status', '')
    exp = _setting('license_expires_at', '')
    lic_text = {'valid': 'действует', 'grace': 'сервер лицензий недоступен — работает льготный период',
                'invalid': 'недействительна', '': 'не настроена'}.get(lic, lic)
    if lic == 'valid' and exp:
        try:
            lic_text += f' до {datetime.fromisoformat(exp[:10]):%d.%m.%Y}'
        except ValueError:
            pass
    bk = None if cloud else last_backup()
    return {
        'version': VERSION, 'has_update': bool(has_update),
        'license': lic_text, 'license_ok': lic == 'valid', 'customer': _setting('license_customer', ''),
        'plan': _setting('license_plan', '') or ('cloud' if cloud else ''),
        'cloud': cloud, 'mail': mail_ready(),
        'backup': bk, 'backup_days': (datetime.now() - bk[0]).days if bk else None,
        'db_size': db_size(),
    }


def todo(st):
    from flask import url_for
    from models import User, StudentGroup
    items = []
    if st and not st['mail']:
        items.append({'tone': 'bad', 'count': '!', 'text': 'почта не настроена — письма не уходят, сброс пароля не работает',
                      'href': url_for('admin.settings') + '#email-tab'})
    if st and st['has_update']:
        items.append({'tone': 'info', 'count': '↑', 'text': 'доступно обновление системы', 'href': url_for('updates.index')})
    if st and not st['license_ok']:
        items.append({'tone': 'warn', 'count': '!', 'text': f"лицензия: {st['license']}", 'href': url_for('admin.settings')})
    if st and not st['cloud']:
        if st['backup'] is None:
            items.append({'tone': 'bad', 'count': '!', 'text': 'резервных копий базы нет', 'href': url_for('admin.backup')})
        elif st['backup_days'] >= BACKUP_WARN_DAYS:
            items.append({'tone': 'warn', 'count': st['backup_days'], 'text': 'дней с последней резервной копии',
                          'href': url_for('admin.backup')})
    users = User.query.filter(User.is_active == True).all()  # noqa: E712
    unconf = [u for u in users if u.email and not u.email_confirmed_at]
    if unconf:
        items.append({'tone': 'warn', 'count': len(unconf), 'text': 'пользователей не подтвердили email — письма им не отправляются',
                      'sub': ', '.join(u.full_name or u.username for u in unconf[:3]) + ('…' if len(unconf) > 3 else ''),
                      'href': url_for('admin.admin_users')})
    nomail = [u for u in users if not u.email]
    if nomail:
        items.append({'tone': 'info', 'count': len(nomail), 'text': 'пользователей без email — не смогут сами восстановить пароль',
                      'href': url_for('admin.admin_users')})
    unbound = [u for u in users if u.role_name in ('teacher', 'department_head') and not u.teacher_id]
    if unbound:
        items.append({'tone': 'warn', 'count': len(unbound), 'text': 'преподавателей не привязаны к профилю — журнал и нагрузка им не видны',
                      'sub': ', '.join(u.full_name or u.username for u in unbound[:3]), 'href': url_for('admin.admin_users')})
    never = [u for u in users if not u.last_login]
    if never:
        items.append({'tone': 'info', 'count': len(never), 'text': 'пользователей ни разу не входили', 'href': url_for('admin.admin_users')})
    free = StudentGroup.active().filter(StudentGroup.curator_id.is_(None)).count()
    if free:
        items.append({'tone': 'info', 'count': free, 'text': 'групп без куратора', 'href': url_for('dean.groups', no_curator=1)})
    return items


def activity():
    """Кто в системе: всего активных, входили за неделю, сейчас онлайн, по ролям."""
    from collections import Counter
    from models import User, UserActivity
    now = datetime.now(timezone.utc)
    users = User.query.filter(User.is_active == True).all()  # noqa: E712

    def aware(d):
        return d if d is None or d.tzinfo else d.replace(tzinfo=timezone.utc)
    week = sum(1 for u in users if u.last_login and aware(u.last_login) >= now - timedelta(days=7))
    try:
        online = sum(1 for a in UserActivity.query.all() if a.last_seen and aware(a.last_seen) >= now - timedelta(minutes=5))
    except Exception:
        online = 0
    roles = Counter(u.role_name or '—' for u in users)
    return {'active': len(users), 'week': week, 'online': online, 'roles': roles.most_common()}


def build(has_update=False):
    import logging
    from extensions import db
    out = {'status': None, 'todo': None, 'activity': None}
    for key, fn in (('status', lambda: status(has_update)), ('activity', activity)):
        try:
            out[key] = fn()
        except Exception as e:
            logging.getLogger(__name__).warning(f'панель администратора, {key}: {e}')
            db.session.rollback()
    try:
        out['todo'] = todo(out['status'])
    except Exception as e:
        logging.getLogger(__name__).warning(f'панель администратора, todo: {e}')
        db.session.rollback()
    return out
