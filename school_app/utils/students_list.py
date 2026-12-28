"""Список студентов (3.7.14): вкладки по состоянию, поиск, группа, курс, год, страницы, долги.

Поиск сравнивается в Python: SQLite не умеет без учёта регистра сравнивать кириллицу.
Долги — итоговые оценки «2», «не зачтено», «неявка», «не допущен» в ведомостях.
"""
from math import ceil

TABS = [('cur', 'Обучаются', ('active',)), ('academic', 'Академ. отпуск', ('academic', 'academic_leave')),
        ('expelled', 'Отчислены', ('expelled',)), ('graduated', 'Выпускники', ('graduated',)), ('all', 'Все', None)]
STATUS = {'active': ('Обучается', 'ok'), 'academic': ('Академ. отпуск', 'warn'), 'academic_leave': ('Академ. отпуск', 'warn'),
          'expelled': ('Отчислен', 'bad'), 'graduated': ('Выпускник', 'mut'), 'transferred': ('Переведён', 'mut')}
BAD = ('2', 'незачет', 'незач', 'н/я', 'недоп')
PER_PAGE = 50


def norm(s):
    return (s or '').casefold().replace('ё', 'е')


def build(args):
    from extensions import db
    from models import Grade, Student, StudentGroup
    tab = args.get('tab') or 'cur'
    if tab not in {t for t, _, _ in TABS}:
        tab = 'cur'
    q = (args.get('q') or '').strip()
    gid = args.get('group_id', type=int)
    course = args.get('course', type=int)
    page = max(1, args.get('page', 1, type=int) or 1)

    counts = {t: 0 for t, _, _ in TABS}
    for st, n in db.session.query(Student.status, db.func.count(Student.id)).group_by(Student.status):
        for t, _, sts in TABS:
            if sts is None or (st or 'active') in sts:
                counts[t] += n
    sts = dict((t, s) for t, _, s in TABS)[tab]
    groups = {g.id: g for g in StudentGroup.query.all()}
    rows = db.session.query(Student.id, Student.full_name, Student.record_book, Student.email, Student.phone,
                            Student.group_id, Student.enrollment_year, Student.status)
    if sts:
        rows = rows.filter(db.or_(Student.status.in_(sts), Student.status.is_(None)) if 'active' in sts else Student.status.in_(sts))
    if gid:
        rows = rows.filter(Student.group_id == gid)
    rows = rows.all()
    tab_groups = sorted({r.group_id for r in rows} | ({gid} if gid else set()))
    if course:
        rows = [r for r in rows if groups.get(r.group_id) and (groups[r.group_id].year or 0) == course]
    words = [norm(w) for w in q.split() if w]
    if words:
        def hay(r):
            g = groups.get(r.group_id)
            return norm(' '.join(x for x in (r.full_name, r.record_book, r.email, r.phone, g.name if g else '') if x))
        rows = [r for r in rows if all(w in hay(r) for w in words)]
    rows.sort(key=lambda r: norm(r.full_name))
    total = len(rows)
    pages = max(1, ceil(total / PER_PAGE))
    page = min(page, pages)
    part = rows[(page - 1) * PER_PAGE: page * PER_PAGE]
    ids = [r.id for r in part]
    debts = {}
    if ids:
        for sid, n in db.session.query(Grade.student_id, db.func.count(Grade.id)).filter(
                Grade.student_id.in_(ids), Grade.grade.in_(BAD)).group_by(Grade.student_id):
            debts[sid] = n
    items = []
    for r in part:
        g = groups.get(r.group_id)
        lbl, tone = STATUS.get(r.status or 'active', (r.status or '', 'mut'))
        items.append({'id': r.id, 'name': r.full_name, 'book': r.record_book or '', 'email': r.email or '', 'phone': r.phone or '',
                      'group': g, 'course': g.year if g else None, 'year': r.enrollment_year or '', 'status': lbl, 'tone': tone,
                      'debts': debts.get(r.id, 0)})
    courses = sorted({groups[i].year for i in tab_groups if i in groups and groups[i].year})
    return {'tab': tab, 'tabs': [(t, l, counts[t]) for t, l, _ in TABS], 'q': q, 'group_id': gid, 'course': course,
            'groups': sorted((groups[i] for i in tab_groups if i in groups), key=lambda g: g.name),
            'courses': courses, 'rows': items, 'total': total, 'page': page, 'pages': pages,
            'group': groups.get(gid) if gid else None}
