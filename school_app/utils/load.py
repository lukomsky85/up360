"""Нагрузка в формате ММИС (3.4.1): выборки, итоги, карточка преподавателя, сводная по кафедре.

Строка нагрузки — дисциплина × группа × вид занятий за учебный год. Нечётный семестр — осенний, чётный — весенний.
"""
from collections import OrderedDict, defaultdict
from datetime import date

# Порядок видов как в ведомостях нагрузки ММИС; неизвестные виды идут в конце по алфавиту
KIND_ORDER = ['Лек', 'Пр', 'Лаб', 'Сем', 'КСР', 'Конс', 'Экз', 'Зач', 'КР', 'КП', 'Прак', 'ВКР', 'ГЭК', 'ГАК', 'Доб', 'КоР']
KIND_TITLES = {'Лек': 'Лекции', 'Пр': 'Практические', 'Лаб': 'Лабораторные', 'Сем': 'Семинары', 'КСР': 'КСР',
               'Конс': 'Консультации', 'Экз': 'Экзамены', 'Зач': 'Зачёты', 'КР': 'Курсовые работы',
               'КП': 'Курсовые проекты', 'Прак': 'Практики', 'ВКР': 'ВКР', 'ГЭК': 'ГЭК', 'ГАК': 'ГАК',
               'Доб': 'Дополнительно', 'КоР': 'Контрольные работы'}
AUDITORY = {'Лек', 'Пр', 'Лаб', 'Сем'}
VIEW_ALL_ROLES = ('admin', 'methodist', 'dean')
EDIT_ROLES = ('admin', 'methodist')


def year_now(today=None):
    from utils.study_year import current
    return current(today)['year']


def term_of(semester):
    """1, 3, 5… — осень; 2, 4, 6… — весна."""
    if not semester:
        return None
    return 'autumn' if int(semester) % 2 == 1 else 'spring'


def kinds_sorted(kinds):
    known = [k for k in KIND_ORDER if k in kinds]
    return known + sorted(k for k in kinds if k not in KIND_ORDER and k)


def has_rows():
    try:
        from models import LoadRow
        return LoadRow.query.with_entities(LoadRow.id).first() is not None
    except Exception:
        from extensions import db
        db.session.rollback()
        return False


def years():
    from extensions import db
    from models import LoadRow
    ys = [y for (y,) in db.session.query(LoadRow.academic_year).distinct().all() if y]
    return sorted(ys, reverse=True)


def scope(user):
    """(все кафедры?, множество кафедр, преподаватель) — что пользователь может видеть."""
    from models import Department
    role = user.role_name if user else None
    if role in VIEW_ALL_ROLES:
        return True, set(), None
    if role == 'department_head' and user.teacher_id:
        return False, {d.id for d in Department.query.filter_by(head_id=user.teacher_id).all()}, None
    return False, set(), user.teacher_id if user else None


def query(user, year, department_id=None, teacher_id=None, group_id=None, term=None, kind=None, vacant=False):
    from models import LoadRow
    q = LoadRow.query.filter(LoadRow.academic_year == year)
    all_, depts, own = scope(user)
    if not all_:
        if depts:
            q = q.filter(LoadRow.department_id.in_(depts) | (LoadRow.teacher_id == (own or -1)))
        elif own:
            q = q.filter(LoadRow.teacher_id == own)
        else:
            return []
    if department_id:
        q = q.filter(LoadRow.department_id == department_id)
    if teacher_id:
        q = q.filter(LoadRow.teacher_id == teacher_id)
    if group_id:
        q = q.filter(LoadRow.group_id == group_id)
    if kind:
        q = q.filter(LoadRow.kind == kind)
    if vacant:
        q = q.filter(LoadRow.teacher_id.is_(None))
    rows = q.all()
    if term in ('autumn', 'spring'):
        rows = [r for r in rows if term_of(r.semester) == term]
    rows.sort(key=lambda r: (r.title.lower(), r.course or 0, r.semester or 0, r.gname,
                             KIND_ORDER.index(r.kind) if r.kind in KIND_ORDER else 99))
    return rows


def totals(rows):
    by_kind = defaultdict(float)
    for r in rows:
        by_kind[r.kind or '—'] += r.hours or 0
    kinds = kinds_sorted(set(by_kind))
    total = sum(by_kind.values())
    aud = sum(v for k, v in by_kind.items() if k in AUDITORY)
    return {'by_kind': OrderedDict((k, round(by_kind[k], 2)) for k in kinds), 'total': round(total, 2),
            'auditory': round(aud, 2), 'other': round(total - aud, 2), 'rows': len(rows)}


def teacher_card(rows):
    """Виды × (осень, весна, год) — как индивидуальная нагрузка преподавателя."""
    m = defaultdict(lambda: {'autumn': 0.0, 'spring': 0.0, 'none': 0.0})
    for r in rows:
        m[r.kind or '—'][term_of(r.semester) or 'none'] += r.hours or 0
    kinds = kinds_sorted(set(m))
    out = []
    for k in kinds:
        a, s, n = m[k]['autumn'], m[k]['spring'], m[k]['none']
        out.append({'kind': k, 'title': KIND_TITLES.get(k, k), 'autumn': round(a, 2), 'spring': round(s + n, 2),
                    'year': round(a + s + n, 2)})
    tot = {t: round(sum(x[t] for x in out), 2) for t in ('autumn', 'spring', 'year')}
    aud = {t: round(sum(x[t] for x in out if x['kind'] in AUDITORY), 2) for t in ('autumn', 'spring', 'year')}
    return {'kinds': out, 'total': tot, 'auditory': aud}


def department_summary(rows):
    """Преподаватели × виды для сводной по кафедре. Вакансии — отдельной строкой."""
    by_t = defaultdict(lambda: defaultdict(float))
    names = {}
    for r in rows:
        key = r.teacher_id or 0
        names[key] = r.teacher.name if r.teacher else ('Вакансия' + (f' ({r.teacher_name})' if r.teacher_name else ''))
        by_t[key][r.kind or '—'] += r.hours or 0
    kinds = kinds_sorted({k for v in by_t.values() for k in v})
    out = []
    for key in sorted(by_t, key=lambda k: (k == 0, names[k])):
        vals = by_t[key]
        out.append({'teacher_id': key or None, 'name': names[key] if key else 'Вакансии',
                    'by_kind': [round(vals.get(k, 0), 2) for k in kinds],
                    'auditory': round(sum(v for k, v in vals.items() if k in AUDITORY), 2),
                    'total': round(sum(vals.values()), 2)})
    col = [round(sum(o['by_kind'][i] for o in out), 2) for i in range(len(kinds))]
    return {'kinds': kinds, 'rows': out, 'col_totals': col,
            'auditory': round(sum(o['auditory'] for o in out), 2), 'total': round(sum(o['total'] for o in out), 2)}


def plan_for_hours(period_code, year):
    """План для табеля «выполнение нагрузки»: {(преподаватель, группа, дисциплина): ауд. часы} или None, если строк нет."""
    from models import LoadRow
    rows = LoadRow.query.filter(LoadRow.academic_year == year, LoadRow.kind.in_(AUDITORY),
                                LoadRow.teacher_id.isnot(None)).all()
    if not rows:
        return None
    plan = defaultdict(float)
    for r in rows:
        if period_code in ('autumn', 'spring') and term_of(r.semester) not in (period_code, None):
            continue
        plan[(r.teacher_id, r.group_id, r.subject_id)] += r.hours or 0
    return {k: int(round(v)) for k, v in plan.items()}
