"""3.6.2: список пользователей для администратора — сводка, подразделения, дубли ФИО, массовые действия."""
import re
import secrets
from collections import Counter
from datetime import datetime, timezone
from config import PASSWORD_MIN_LENGTH

ALPHABET = 'abcdefghjkmnpqrstuvwxyzABCDEFGHJKMNPQRSTUVWXYZ23456789'


def _aware(dt):
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def ago(dt, now=None):
    """«сегодня», «вчера», «5 дн. назад», «3 мес. назад», «2 г. назад»."""
    dt = _aware(dt)
    if not dt:
        return 'не входил'
    now = now or datetime.now(timezone.utc)
    d = (now - dt).days
    if d <= 0:
        return 'сегодня'
    if d == 1:
        return 'вчера'
    if d < 31:
        return f'{d} дн. назад'
    if d < 365:
        return f'{d // 30} мес. назад'
    return f'{d // 365} г. назад'


def initials(u):
    words = re.findall(r'[A-Za-zА-Яа-яЁё]+', u.full_name or '') or re.findall(r'[A-Za-zА-Яа-яЁё]+', u.username or '')
    return ''.join(w[0] for w in words[:2]).upper() or '?'


def name_key(s):
    return ' '.join((s or '').lower().replace('ё', 'е').split())


def build(users):
    """Строки списка и счётчики для фильтров."""
    from models import Department, Faculty
    heads, deans = {}, {}
    for d in Department.query.filter(Department.head_id.isnot(None)).all():
        heads.setdefault(d.head_id, []).append(d.short_name or d.name)
    for f in Faculty.query.filter(Faculty.dean_id.isnot(None)).all():
        deans.setdefault(f.dean_id, []).append(f.short_name or f.name)
    names = Counter(name_key(u.full_name) for u in users if u.full_name)
    now = datetime.now(timezone.utc)
    rows = []
    for u in users:
        role = u.role_name or ''
        units = []
        if u.teacher_id:
            units = heads.get(u.teacher_id, []) + deans.get(u.teacher_id, [])
        if not units and getattr(u, 'department', None):
            units = [u.department.short_name or u.department.name]
        last = _aware(u.last_login)
        flags = set()
        flags.add('active' if u.is_active else 'blocked')
        if not last:
            flags.add('never')
        if getattr(u, 'must_change_password', False):
            flags.add('mustchange')
        if u.is_active and role in ('teacher', 'department_head') and not u.teacher_id:
            flags.add('noteacher')
        if u.full_name and names[name_key(u.full_name)] > 1:
            flags.add('dup')
        rows.append({'u': u, 'role': role, 'units': units, 'last': last, 'ago': ago(last, now), 'flags': flags,
                     'initials': initials(u), 'dups': names[name_key(u.full_name)] if u.full_name else 0,
                     'search': ' '.join(x for x in (u.username, u.full_name, u.email, u.teacher.name if u.teacher else '',
                                                    ' '.join(units)) if x).lower()})
    rows.sort(key=lambda r: (0 if r['u'].is_active else 1, name_key(r['u'].full_name or r['u'].username)))
    counts = Counter()
    for r in rows:
        counts['all'] += 1
        for f in r['flags']:
            counts[f] += 1
    return rows, counts


def new_password():
    return ''.join(secrets.choice(ALPHABET) for _ in range(PASSWORD_MIN_LENGTH))
