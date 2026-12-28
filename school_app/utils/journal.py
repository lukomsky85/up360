"""
Электронный журнал: права доступа, учебные периоды, сборка сетки и расчёты.

Урок однозначно определяется четвёркой (группа, предмет, дата, номер пары) —
так же, как в посещаемости (Attendance) и записях уроков (LessonRecord).
Колонки журнала — объединение уроков из всех трёх источников: записи уроков,
отметки посещаемости и текущие оценки.

Функции без обращения к БД (weighted_average, suggest_final, period_range,
assemble_grid) вынесены отдельно и покрыты тестами.
"""
from datetime import date

MARK_VALUES = ('5', '4', '3', '2')
ABSENCE_CODES = {'absent': 'н', 'late': 'оп', 'excused': 'у'}
VIEW_ALL_ROLES = ('admin', 'dean', 'methodist')
CONTROL_WEIGHT = 2          # вес оценки за контрольный урок


# ── Расчёты (без БД) ─────────────────────────────────────────────────────────

def weighted_average(items):
    """items: [(значение, вес)]. Возвращает средневзвешенное или None."""
    total = weight = 0
    for value, w in items:
        try:
            v = int(value)
        except (TypeError, ValueError):
            continue
        total += v * w
        weight += w
    return round(total / weight, 2) if weight else None


def suggest_final(avg):
    """Рекомендуемая итоговая оценка по среднему: 4,50 → 5; 3,50 → 4; 2,50 → 3."""
    if avg is None:
        return None
    if avg >= 4.5:
        return '5'
    if avg >= 3.5:
        return '4'
    if avg >= 2.5:
        return '3'
    return '2'


def period_range(period=None, today=None):
    """Учебный период СПО. period: 'autumn' | 'spring' | 'year' | None (текущий).
    Возвращает (код, подпись, дата_с, дата_по)."""
    # 3.7.24: границы — из «Настройки → Учебный процесс» (utils/study_year.py), по умолчанию прежние
    from utils.study_year import period_range as _pr
    return _pr(period, today)


def assemble_grid(students, lessons, marks, absences):
    """Собирает сетку журнала из готовых данных.

    students: [{'id', 'name'}] (уже отсортированы)
    lessons:  {(date, number): {'topic', 'homework', 'is_control'}} — известные уроки
    marks:    [(student_id, date, number, value)]
    absences: [(student_id, date, number, status)] — status из Attendance

    Возвращает dict: lessons (отсортированный список колонок), cells, rows, lesson_stats.
    """
    keys = set(lessons)
    keys.update((d, n) for _, d, n, _ in marks)
    keys.update((d, n) for _, d, n, s in absences if s in ABSENCE_CODES)
    ordered = sorted(keys, key=lambda k: (k[0], k[1] or 0))

    columns = []
    for d, n in ordered:
        meta = lessons.get((d, n), {})
        columns.append({
            'date': d, 'number': n or 0,
            'key': f'{d.isoformat()}_{n or 0}',
            'topic': meta.get('topic') or '',
            'homework': meta.get('homework') or '',
            'is_control': bool(meta.get('is_control')),
            'ktp_item_id': meta.get('ktp_item_id'),
            'lesson_type': meta.get('lesson_type') or '',
            'planned': bool(meta.get('planned')),          # 3.4.11: занятие из расписания, ещё не заполнено
            'kind': meta.get('kind'),
            'future': d > date.today(),
        })
    control = {(c['date'], c['number']) for c in columns if c['is_control']}
    student_ids = {s['id'] for s in students}

    cells = {}
    for sid, d, n, v in marks:
        if sid in student_ids:
            cells.setdefault((sid, f'{d.isoformat()}_{n or 0}'), {})['mark'] = v
    for sid, d, n, s in absences:
        if sid in student_ids and s in ABSENCE_CODES:
            cells.setdefault((sid, f'{d.isoformat()}_{n or 0}'), {})['absence'] = s

    rows = []
    for s in students:
        own = [(v, CONTROL_WEIGHT if (d, n or 0) in control else 1)
               for sid, d, n, v in marks if sid == s['id']]
        own_abs = [st for sid, _, _, st in absences if sid == s['id']]
        avg = weighted_average(own)
        rows.append({
            'id': s['id'], 'name': s['name'],
            'avg': avg, 'final': suggest_final(avg),
            'marks_count': len(own),
            'absent': own_abs.count('absent'),
            'late': own_abs.count('late'),
            'excused': own_abs.count('excused'),
            'risk': (avg is not None and avg < 3) or own_abs.count('absent') >= 5,
        })

    lesson_stats = {}
    for c in columns:
        vals = [cells.get((s['id'], c['key']), {}).get('mark') for s in students]
        lesson_stats[c['key']] = weighted_average([(v, 1) for v in vals if v])

    return {'lessons': columns, 'cells': cells, 'rows': rows, 'lesson_stats': lesson_stats}


# ── Работа с БД ──────────────────────────────────────────────────────────────

def current_user():
    from flask import session
    from extensions import db
    from models import User
    uid = session.get('user_id')
    return db.session.get(User, uid) if uid else None


def teacher_pairs(teacher_id):
    """Множество (group_id, subject_id), которые ведёт преподаватель (расписание + нагрузка)."""
    from extensions import db
    from models import TimetableEntry, Workload
    pairs = set(db.session.query(TimetableEntry.group_id, TimetableEntry.subject_id)
                .filter(TimetableEntry.teacher_id == teacher_id).distinct().all())
    pairs |= set(db.session.query(Workload.group_id, Workload.subject_id)
                 .filter(Workload.teacher_id == teacher_id,
                         Workload.group_id.isnot(None),
                         Workload.subject_id.isnot(None)).distinct().all())
    return {(g, s) for g, s in pairs if g and s}


def journal_pairs(teacher_id):
    """Журналы преподавателя: свои пары плюс пары, которые он недавно вёл или скоро ведёт на замене (3.2.99)."""
    from utils.substitutions import recent_pairs
    return teacher_pairs(teacher_id) | recent_pairs(teacher_id)


def _dept_head_pairs(user):
    """Пары (группа, предмет) преподавателей отделения, которым руководит пользователь."""
    from extensions import db
    from models import Department, Teacher
    if not user.teacher_id:
        return set()
    dept_ids = [d.id for d in Department.query.filter_by(head_id=user.teacher_id).all()]
    if not dept_ids:
        return set()
    pairs = set()
    for t in Teacher.query.filter(Teacher.department_id.in_(dept_ids)).all():
        pairs |= teacher_pairs(t.id)
    return pairs


def can_view(user, group_id, subject_id):
    if not user or not user.is_active:
        return False
    role = user.role_name
    if role in VIEW_ALL_ROLES:
        return True
    if role == 'department_head':
        return (group_id, subject_id) in _dept_head_pairs(user)
    if role == 'teacher' and user.teacher_id:
        return (group_id, subject_id) in journal_pairs(user.teacher_id)
    return False


def can_edit(user, group_id, subject_id):
    """Ставить оценки может преподаватель своей группы/предмета и администратор."""
    if not user or not user.is_active:
        return False
    if user.role_name == 'admin':
        return True
    return bool(user.teacher_id) and (group_id, subject_id) in journal_pairs(user.teacher_id)


PLANNED_AHEAD_DAYS = 7          # занятия из расписания показываем до недели вперёд


def schedule_lessons(group_id, subject_id, d_from, d_to, today=None):
    """3.4.11: занятия группы по дисциплине из расписания за период — {(дата, пара): вид занятия}.
    Учитываются и записи расписания с тем же названием дисциплины, но с «лек/пр/лаб» в начале (так приходит из ММИС).
    Отменённые заменой пары не показываются."""
    from datetime import timedelta
    from models import Subject, TimetableEntry
    try:
        from utils.teacher_home import split_kind
    except Exception:                                    # без кабинета 3.4.10 — только точное совпадение
        def split_kind(t):
            return None, (t or '').strip()
    today = today or date.today()
    d_to = min(d_to, today + timedelta(days=PLANNED_AHEAD_DAYS))
    if d_to < d_from:
        return {}
    subj = Subject.query.get(subject_id)
    if not subj:
        return {}
    title = split_kind(subj.title)[1].casefold()
    entries = []
    for e in TimetableEntry.query.filter_by(group_id=group_id).all():
        if e.subject_id == subject_id or (e.subject and split_kind(e.subject.title)[1].casefold() == title):
            entries.append(e)
    if not entries:
        return {}
    out = {}
    from utils.substitutions import _odd_week
    rec = [e for e in entries if e.is_recurring]
    for e in entries:
        if not e.is_recurring and e.lesson_date and d_from <= e.lesson_date <= d_to:
            out[(e.lesson_date, e.lesson_number or 0)] = (e.class_type.name.lower() if e.class_type else None) \
                or (split_kind(e.subject.title)[0] if e.subject else None)
    if rec:
        d = d_from
        while d <= d_to:
            odd = None
            for e in rec:
                if e.day_of_week != d.isoweekday():
                    continue
                wt = e.week_type or 'both'
                if wt != 'both':
                    odd = _odd_week(d) if odd is None else odd
                    if (wt == 'odd') != odd:
                        continue
                out.setdefault((d, e.lesson_number or 0), (e.class_type.name.lower() if e.class_type else None))
            d += timedelta(days=1)
    try:
        from models import Substitution
        for c in Substitution.query.filter(Substitution.group_id == group_id, Substitution.kind == 'cancel',
                                           Substitution.date >= d_from, Substitution.date <= d_to).all():
            out.pop((c.date, c.lesson_number or 0), None)
    except Exception:
        pass
    return {k: v for k, v in out.items() if k[1]}


def build_journal(group_id, subject_id, d_from, d_to, planned=True):
    from models import Student, LessonRecord, Attendance, JournalMark
    students = [{'id': s.id, 'name': s.full_name} for s in
                Student.query.filter_by(group_id=group_id, status='active')
                .order_by(Student.full_name).all()]

    def in_range(model):
        return model.query.filter(model.group_id == group_id, model.subject_id == subject_id,
                                  model.lesson_date >= d_from, model.lesson_date <= d_to)

    lessons = {(r.lesson_date, r.lesson_number or 0): {
                   'topic': r.topic, 'homework': r.homework,
                   'is_control': getattr(r, 'is_control', False),
                   'ktp_item_id': getattr(r, 'ktp_item_id', None),
                   'lesson_type': getattr(r, 'lesson_type', None)}
               for r in in_range(LessonRecord).all()}
    marks = [(m.student_id, m.lesson_date, m.lesson_number or 0, m.value)
             for m in in_range(JournalMark).all()]
    absences = [(a.student_id, a.lesson_date, a.lesson_number or 0, a.status)
                for a in in_range(Attendance).all()]
    if planned:                                          # 3.4.11: пары из расписания — сразу колонками для заполнения
        try:
            for key, kind in schedule_lessons(group_id, subject_id, d_from, d_to).items():
                if key in lessons:
                    lessons[key].setdefault('kind', kind)
                else:
                    lessons[key] = {'planned': True, 'kind': kind}
        except Exception as e:
            from flask import current_app
            current_app.logger.warning(f'journal schedule: {e}')
    return assemble_grid(students, lessons, marks, absences)


def journal_summary(group_id, subject_id, d_from, d_to):
    """Короткая сводка для карточки журнала в списке."""
    from extensions import db
    from models import LessonRecord, JournalMark
    lessons = (db.session.query(LessonRecord.lesson_date)
               .filter(LessonRecord.group_id == group_id, LessonRecord.subject_id == subject_id,
                       LessonRecord.lesson_date >= d_from, LessonRecord.lesson_date <= d_to).all())
    marks = (db.session.query(JournalMark.value)
             .filter(JournalMark.group_id == group_id, JournalMark.subject_id == subject_id,
                     JournalMark.lesson_date >= d_from, JournalMark.lesson_date <= d_to).all())
    dates = sorted(d for (d,) in lessons)
    return {'lessons': len(dates), 'last': dates[-1] if dates else None,
            'avg': weighted_average([(v, 1) for (v,) in marks])}


def period_for_sheet(semester, academic_year):
    """Даты периода для ведомости: семестр ('Осень'/'Весна') и учебный год ('2026/2027')."""
    import re
    sem = str(semester or '').strip().lower()
    code = ('autumn' if sem.startswith(('осен', '1')) else
            'spring' if sem.startswith(('вес', '2')) else 'year')
    m = re.match(r'\s*(\d{4})', str(academic_year or ''))
    ref = date(int(m.group(1)), 10, 1) if m else None
    return period_range(code, ref)[2:]


def journal_hints(group_id, subject_id, d_from, d_to):
    """{student_id: {'avg': 4.25, 'final': '4'}} — для подсказок в ведомости."""
    rows = build_journal(group_id, subject_id, d_from, d_to, planned=False)['rows']
    return {r['id']: {'avg': r['avg'], 'final': r['final']} for r in rows if r['avg'] is not None}
