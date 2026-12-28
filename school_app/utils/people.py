"""«Люди» (3.7.13): один список вместо «Пользователей» и «Преподавателей».

Человек = карточка преподавателя (нагрузка, расписание, ведомости) и/или учётная запись для входа.
В базе это по-прежнему две записи, связанные users.teacher_id, — на экране одна строка.
Администратор видит всех; методист — преподавателей и может вести их входы (только учётные записи
с ролью «преподаватель»: администрацию методист не видит и не меняет).
"""
import re
from collections import Counter
from datetime import datetime, timezone

PLACEHOLDER = 'Преподаватель не указан'
TEACHER_ROLES = ('teacher',)


def _aware(dt):
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def state(u):
    """none — нет входа; blocked; new — ещё не входил или стартовый пароль; active."""
    if u is None:
        return 'none'
    if not u.is_active:
        return 'blocked'
    if getattr(u, 'must_change_password', False) or not u.last_login:
        return 'new'
    return 'active'


def can_manage_user(me_role, u):
    return me_role == 'admin' or (me_role == 'methodist' and u is not None and (u.role_name or '') in TEACHER_ROLES)


def build(me_role):
    from models import Department, Faculty, Teacher, User
    from utils.teacher_profile import fio_key
    from utils.users_list import ago
    try:
        from utils.terminology import role_label
    except Exception:
        def role_label(n):
            return n
    heads = {d.head_id: d for d in Department.query.filter(Department.head_id.isnot(None)).all()}
    deans = {f.dean_id: f for f in Faculty.query.filter(Faculty.dean_id.isnot(None)).all()}
    users = User.query.all()
    by_teacher = {}
    for u in users:
        if u.teacher_id:
            by_teacher.setdefault(u.teacher_id, []).append(u)
    from utils import branches as B                         # 3.7.16: в филиале — его преподаватели и сотрудники
    sc = B.scope()
    tq = Teacher.query
    if isinstance(sc, int) and sc > 0:
        tq = tq.filter(B.teacher_ids_in(sc))
    teachers = [t for t in tq.all() if t.name != PLACEHOLDER]
    br_on = B.enabled()
    br_names = {b.id: b.name for b in B.all_branches()} if br_on else {}
    t_br = B.teacher_branch_names([t.id for t in teachers]) if br_on else {}
    keys = Counter(fio_key(t.name) for t in teachers if fio_key(t.name))
    now = datetime.now(timezone.utc)
    rows, used = [], set()
    for t in teachers:
        us = sorted(by_teacher.get(t.id, []), key=lambda u: (not u.is_active, u.id))
        u = us[0] if us else None
        if u and me_role != 'admin' and (u.role_name or '') not in TEACHER_ROLES:
            u_vis = None                                       # вход администрации методисту не показываем
        else:
            u_vis = u
        for x in us[:1]:
            used.add(x.id)
        k = fio_key(t.name)
        unit = []
        if t.id in heads:
            unit.append('заведует: ' + (heads[t.id].short_name or heads[t.id].name))
        if t.id in deans:
            unit.append('декан: ' + (deans[t.id].short_name or deans[t.id].name))
        st = state(u) if (u_vis is not None or u is None) else 'hidden'
        last = _aware(u.last_login) if u_vis else None
        rows.append({'kind': 'teacher', 'id': f't{t.id}', 't': t, 'u': u_vis, 'name': t.name,
                     'sub': t.position or '', 'dept': t.department.name if t.department else '',
                     'role': (u.role_name if u else 'teacher') if u_vis or not u else 'teacher',
                     'unit': unit, 'state': st, 'last': last, 'ago': ago(last, now) if u_vis else '',
                     'email': (u_vis.email if u_vis and u_vis.email else t.email) or '',
                     'dup': bool(k and keys[k] > 1), 'manage': u is None or can_manage_user(me_role, u),
                     'branch': ', '.join(t_br.get(t.id, []))})
    if me_role == 'admin':
        for u in users:
            if u.id in used:
                continue
            if isinstance(sc, int) and sc > 0 and u.branch_id != sc and not (u.teacher_id and u.role_name in TEACHER_ROLES):
                continue
            if sc == 0 and u.branch_id:
                continue
            last = _aware(u.last_login)
            rows.append({'kind': 'account', 'id': f'u{u.id}', 't': None, 'u': u, 'name': u.full_name or u.username,
                         'sub': '', 'dept': (u.department.name if getattr(u, 'department', None) else ''),
                         'role': u.role_name or '', 'unit': [], 'state': state(u), 'last': last, 'ago': ago(last, now),
                         'email': u.email or '', 'dup': False, 'manage': True,
                         'branch': br_names.get(u.branch_id, '') if u.branch_id else ('Головная' if br_on else '')})
    for r in rows:
        r['role_label'] = role_label(r['role']) if r['role'] else ''
        if r['u'] is not None and r['kind'] == 'teacher' and r['u'].branch_id and (r['u'].role_name or '') not in TEACHER_ROLES:
            r['branch'] = br_names.get(r['u'].branch_id, '')
        r['search'] = ' '.join(x for x in (r['name'], r['sub'], r['dept'], r['email'], r['u'].username if r['u'] else '',
                                          r['role_label'], ' '.join(r['unit']), r.get('branch', '')) if x).lower().replace('ё', 'е')
        groups = {'all'}
        groups.add('teachers' if r['kind'] == 'teacher' else 'staff')
        groups.add({'none': 'nologin', 'blocked': 'blocked', 'new': 'new', 'active': 'active'}.get(r['state'], 'active'))
        if not r['email']:
            groups.add('noemail')
        if r['dup']:
            groups.add('dup')
        r['groups'] = groups
    rows.sort(key=lambda r: (r['state'] == 'blocked', re.sub(r'\s+', ' ', r['name'].lower().replace('ё', 'е'))))
    counts = Counter(g for r in rows for g in r['groups'])
    return rows, counts
