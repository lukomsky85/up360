"""Табель вычитанных часов (3.2.98).

Проведённая пара — занятие в журнале (LessonRecord). Одна пара = PAIR_HOURS академических часа.
Пара засчитывается тому, кто указан в занятии; если не указан (занятие создал администратор) —
преподавателю этой группы и дисциплины по нагрузке, иначе по расписанию.
План — аудиторные часы из нагрузки (Workload) за семестр.
"""
from collections import defaultdict
from datetime import date, timedelta

from utils.ktp import PAIR_HOURS, semester_matches

MONTHS = ['январь', 'февраль', 'март', 'апрель', 'май', 'июнь', 'июль', 'август', 'сентябрь', 'октябрь',
          'ноябрь', 'декабрь']


def scope_teacher_ids(user):
    """None — все преподаватели; множество id — только эти; пустое множество — нет доступа."""
    from models import Department, Teacher
    role = user.role_name if user else None
    if role in ('admin', 'methodist', 'dean'):
        return None
    if role == 'department_head' and user.teacher_id:
        dept_ids = [d.id for d in Department.query.filter_by(head_id=user.teacher_id).all()]
        ids = {t.id for t in Teacher.query.filter(Teacher.department_id.in_(dept_ids or [-1])).all()}
        return ids | {user.teacher_id}
    if user and user.teacher_id:
        return {user.teacher_id}
    return set()


def _fallback_teachers():
    """(группа, дисциплина) → преподаватель по нагрузке, иначе по расписанию."""
    from models import Workload, TimetableEntry
    m = {}
    for e in TimetableEntry.query.filter(TimetableEntry.teacher_id.isnot(None)).all():
        m.setdefault((e.group_id, e.subject_id), e.teacher_id)
    for w in Workload.query.filter(Workload.teacher_id.isnot(None), Workload.group_id.isnot(None)).all():
        m[(w.group_id, w.subject_id)] = w.teacher_id
    return m


def _substitutes(d_from, d_to):
    """Заменяющие за период (3.2.99): занятие без преподавателя засчитывается тому, кто вёл по замене."""
    try:
        from models import Substitution
        return {(x.group_id, x.lesson_subject_id, x.date, x.lesson_number): x.new_teacher_id
                for x in Substitution.query.filter(Substitution.date >= d_from, Substitution.date <= d_to,
                                                   Substitution.kind == 'replace').all() if x.new_teacher_id}
    except Exception:
        from extensions import db
        db.session.rollback()
        return {}


def lessons(d_from, d_to, teacher_ids=None):
    """[(teacher_id, group_id, subject_id, дата, пара)] проведённых пар за период."""
    from models import LessonRecord
    fb = _fallback_teachers()
    subs = _substitutes(d_from, d_to)
    out = []
    for lr in LessonRecord.query.filter(LessonRecord.lesson_date >= d_from, LessonRecord.lesson_date <= d_to).all():
        tid = (lr.teacher_id or subs.get((lr.group_id, lr.subject_id, lr.lesson_date, lr.lesson_number))
               or fb.get((lr.group_id, lr.subject_id)))
        if tid is None or (teacher_ids is not None and tid not in teacher_ids):
            continue
        out.append((tid, lr.group_id, lr.subject_id, lr.lesson_date, lr.lesson_number or 0))
    return out


def _names():
    from models import Teacher, StudentGroup, Subject
    return ({t.id: t.name for t in Teacher.query.all()},
            {g.id: g.name for g in StudentGroup.query.all()},
            {s.id: (getattr(s, 'title', None) or getattr(s, 'name', None) or f'#{s.id}') for s in Subject.query.all()})


def month_range(ym=None):
    """'2026-10' → (1 октября, 31 октября, 'октябрь 2026')."""
    today = date.today()
    try:
        y, m = (int(x) for x in (ym or '').split('-'))
        first = date(y, m, 1)
    except ValueError:
        first = today.replace(day=1)
    nxt = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
    return first, nxt - timedelta(days=1), f'{MONTHS[first.month - 1]} {first.year}'


def month_sheet(ym, teacher_ids=None):
    """Табель за месяц: по преподавателю — строки (группа, дисциплина) с часами по дням."""
    d_from, d_to, label = month_range(ym)
    T, G, S = _names()
    days = (d_to - d_from).days + 1
    per = defaultdict(lambda: defaultdict(lambda: [0] * days))
    for tid, gid, sid, d, _n in lessons(d_from, d_to, teacher_ids):
        per[tid][(gid, sid)][(d - d_from).days] += PAIR_HOURS
    teachers = []
    for tid in sorted(per, key=lambda t: T.get(t, '')):
        rows = [{'group': G.get(g, '—'), 'subject': S.get(s, '—'), 'days': hrs, 'total': sum(hrs)}
                for (g, s), hrs in sorted(per[tid].items(), key=lambda kv: (G.get(kv[0][0], ''), S.get(kv[0][1], '')))]
        teachers.append({'id': tid, 'name': T.get(tid, f'#{tid}'), 'rows': rows, 'total': sum(r['total'] for r in rows)})
    return {'label': label, 'from': d_from, 'to': d_to, 'days': days, 'teachers': teachers,
            'total': sum(t['total'] for t in teachers), 'ym': f'{d_from:%Y-%m}'}


def load_status(period_code, d_from, d_to, teacher_ids=None, today=None):
    """Выполнение нагрузки за семестр: план (нагрузка) и факт (журнал) по преподавателю и дисциплине."""
    from models import Workload
    today = today or date.today()
    T, G, S = _names()
    plan = defaultdict(int)
    # 3.4.1: если есть нагрузка в формате ММИС (по учебным годам) — план берём из неё за нужный год
    ay_start = d_from.year if period_code != 'spring' else d_from.year - 1
    try:
        from utils.load import plan_for_hours
        load_plan = plan_for_hours(period_code, f'{ay_start}-{ay_start + 1}')
    except Exception:
        from extensions import db
        db.session.rollback()
        load_plan = None
    if load_plan is not None:
        for key, h in load_plan.items():
            if teacher_ids is None or key[0] in teacher_ids:
                plan[key] += h
    for w in ([] if load_plan is not None else
              Workload.query.filter(Workload.teacher_id.isnot(None), Workload.group_id.isnot(None)).all()):
        if teacher_ids is not None and w.teacher_id not in teacher_ids:
            continue
        if period_code != 'year' and not semester_matches(w.semester, period_code):
            continue
        plan[(w.teacher_id, w.group_id, w.subject_id)] += (w.auditory_hours or 0) or (w.total_hours or 0)
    fact = defaultdict(int)
    for tid, gid, sid, _d, _n in lessons(d_from, min(d_to, today), teacher_ids):
        fact[(tid, gid, sid)] += PAIR_HOURS
    by_t = defaultdict(list)
    for key in set(plan) | set(fact):
        tid, gid, sid = key
        p, f = plan.get(key, 0), fact.get(key, 0)
        by_t[tid].append({'group': G.get(gid, '—'), 'subject': S.get(sid, '—'), 'plan': p, 'fact': f,
                          'left': max(0, p - f), 'over': max(0, f - p) if p else 0, 'no_plan': not p,
                          'percent': round(f * 100 / p) if p else None})
    teachers = []
    for tid in sorted(by_t, key=lambda t: T.get(t, '')):
        rows = sorted(by_t[tid], key=lambda r: (r['group'], r['subject']))
        p, f = sum(r['plan'] for r in rows), sum(r['fact'] for r in rows)
        teachers.append({'id': tid, 'name': T.get(tid, f'#{tid}'), 'rows': rows, 'plan': p, 'fact': f,
                         'left': sum(r['left'] for r in rows), 'over': sum(r['over'] for r in rows),
                         'percent': round(f * 100 / p) if p else None})
    return teachers
