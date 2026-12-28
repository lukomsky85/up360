"""
Аналитика успеваемости (СПО/вуз) по данным электронного журнала, посещаемости и КТП.

Показатели:
  средний балл    — среднее по студентам их средних по дисциплине (оценки за контрольные ×2);
  успеваемость %  — доля студентов с оценками, у которых рекомендуемая итоговая ≥ 3;
  качество %      — доля студентов с оценками, у которых рекомендуемая итоговая ≥ 4;
  пропуски        — в академических часах (пара = 2 ч), отдельно без причины и по уважительной.

Чистые функции (без БД) покрыты тестами: subject_rows, student_rows, group_summary, weekly_trend.
"""
from collections import defaultdict
from datetime import timedelta

from utils.journal import weighted_average, suggest_final, CONTROL_WEIGHT

PAIR_HOURS = 2
RISK_ABSENT_HOURS = 20          # 10 пар без уважительной причины за период
VIEW_ALL_ROLES = ('admin', 'methodist', 'dean')


# ── Чистые функции ───────────────────────────────────────────────────────────

def _pct(part, whole):
    return round(part * 100 / whole) if whole else None


def per_student_subject(marks, control):
    """marks: [(student_id, subject_id, date, number, value)]; control: {(subject_id, date, number)}.
    → {(student_id, subject_id): {'avg', 'final', 'count', 'twos'}}"""
    acc = defaultdict(list)
    for sid, subj, d, n, v in marks:
        acc[(sid, subj)].append((v, CONTROL_WEIGHT if (subj, d, n or 0) in control else 1))
    out = {}
    for key, items in acc.items():
        avg = weighted_average(items)
        out[key] = {'avg': avg, 'final': suggest_final(avg), 'count': len(items),
                    'twos': sum(1 for v, _ in items if str(v) == '2')}
    return out


def absences_by(absences):
    """absences: [(student_id, subject_id, status)] → {(sid, subj): {'absent','excused','late'}} в парах."""
    out = defaultdict(lambda: {'absent': 0, 'excused': 0, 'late': 0})
    for sid, subj, st in absences:
        if st in ('absent', 'excused', 'late'):
            out[(sid, subj)][st] += 1
    return out


def subject_rows(students, subjects, cells, absent):
    """Строки «дисциплина» для группы: средний, успеваемость, качество, двойки, пропуски."""
    rows = []
    sids = [s['id'] for s in students]
    for subj in subjects:
        stats = [cells[(sid, subj['id'])] for sid in sids if (sid, subj['id']) in cells]
        finals = [c['final'] for c in stats]
        abs_h = sum(absent[(sid, subj['id'])]['absent'] for sid in sids if (sid, subj['id']) in absent) * PAIR_HOURS
        rows.append({
            'id': subj['id'], 'name': subj['name'],
            'avg': round(sum(c['avg'] for c in stats) / len(stats), 2) if stats else None,
            'with_marks': len(stats),
            'progress_pct': _pct(sum(1 for f in finals if f in ('3', '4', '5')), len(finals)),
            'quality_pct': _pct(sum(1 for f in finals if f in ('4', '5')), len(finals)),
            'failing': sum(1 for f in finals if f == '2'),
            'absent_hours': abs_h,
        })
    return rows


def student_rows(students, subjects, cells, absent):
    """Строки «студент» для группы: средние по дисциплинам, общий средний, двойки, пропуски, причины риска."""
    names = {s['id']: s['name'] for s in subjects}
    rows = []
    for st in students:
        per = {}
        for subj in subjects:
            c = cells.get((st['id'], subj['id']))
            if c:
                per[subj['id']] = c
        avgs = [c['avg'] for c in per.values()]
        a = {'absent': 0, 'excused': 0, 'late': 0}
        for (sid, _subj), counts in absent.items():     # все пропуски, в т.ч. без указанной дисциплины
            if sid == st['id']:
                for k, v in counts.items():
                    a[k] += v
        failing = [names[sj] for sj, c in per.items() if c['final'] == '2']
        reasons = []
        if failing:
            reasons.append('«2» по: ' + ', '.join(sorted(failing)))
        if a['absent'] * PAIR_HOURS >= RISK_ABSENT_HOURS:
            reasons.append(f'пропущено без причины {a["absent"] * PAIR_HOURS} ч')
        rows.append({
            'id': st['id'], 'name': st['name'], 'per_subject': per,
            'avg': round(sum(avgs) / len(avgs), 2) if avgs else None,
            'failing_count': len(failing),
            'absent_hours': a['absent'] * PAIR_HOURS, 'excused_hours': a['excused'] * PAIR_HOURS,
            'late': a['late'], 'risk': reasons,
        })
    return rows


def group_summary(student_list):
    """Итог по группе из строк student_rows."""
    with_marks = [r for r in student_list if r['avg'] is not None]
    n = len(student_list)
    return {
        'students': n,
        'avg': round(sum(r['avg'] for r in with_marks) / len(with_marks), 2) if with_marks else None,
        'progress_pct': _pct(sum(1 for r in with_marks if r['failing_count'] == 0), len(with_marks)),
        'quality_pct': _pct(sum(1 for r in with_marks
                                if r['per_subject'] and all(c['final'] in ('4', '5') for c in r['per_subject'].values())),
                            len(with_marks)),
        'absent_hours_per_student': round(sum(r['absent_hours'] for r in student_list) / n, 1) if n else None,
        'risk_count': sum(1 for r in student_list if r['risk']),
    }


def weekly_trend(marks, control):
    """marks: [(subject_id, date, number, value)] одного студента → [(понедельник недели, средний, кол-во)]."""
    weeks = defaultdict(list)
    for subj, d, n, v in marks:
        monday = d - timedelta(days=d.weekday())
        weeks[monday].append((v, CONTROL_WEIGHT if (subj, d, n or 0) in control else 1))
    return [(w, weighted_average(items), len(items)) for w, items in sorted(weeks.items())]


# ── Доступ ───────────────────────────────────────────────────────────────────

def scope(user):
    """Какие группы и дисциплины видит пользователь.
    → None (всё) или {group_id: None (все дисциплины) | set(subject_id)}"""
    from utils.journal import teacher_pairs, _dept_head_pairs
    from models import StudentGroup
    if not user or not user.is_active:
        return {}
    if user.role_name in VIEW_ALL_ROLES:
        return None
    out = {}
    if user.role_name == 'department_head':
        for g, _ in _dept_head_pairs(user):
            out[g] = None                       # заведующий видит группы отделения целиком
    if user.teacher_id:
        for g in StudentGroup.query.filter_by(curator_id=user.teacher_id).all():
            out[g.id] = None                    # куратор видит свою группу целиком
        for g, s in teacher_pairs(user.teacher_id):
            if g in out and out[g] is None:
                continue
            out.setdefault(g, set()).add(s)
    return out


def allowed(sc, group_id, subject_id=None):
    if sc is None:
        return True
    if group_id not in sc:
        return False
    return subject_id is None or sc[group_id] is None or subject_id in sc[group_id]


# ── Загрузка из БД ───────────────────────────────────────────────────────────

def load_group(group_id, d_from, d_to, subject_filter=None):
    """Данные одной группы за период. subject_filter: None или set(subject_id)."""
    from extensions import db
    from models import Student, Subject, JournalMark, LessonRecord, Attendance
    students = [{'id': s.id, 'name': s.full_name} for s in
                Student.query.filter_by(group_id=group_id, status='active').order_by(Student.full_name).all()]

    def rng(model):
        q = model.query.filter(model.group_id == group_id, model.lesson_date >= d_from, model.lesson_date <= d_to)
        if subject_filter is not None:
            q = q.filter(model.subject_id.in_(subject_filter or [-1]))
        return q

    marks = [(m.student_id, m.subject_id, m.lesson_date, m.lesson_number or 0, m.value) for m in rng(JournalMark).all()]
    control = {(r.subject_id, r.lesson_date, r.lesson_number or 0) for r in rng(LessonRecord).filter(LessonRecord.is_control.is_(True)).all()}
    att = [(a.student_id, a.subject_id, a.status) for a in rng(Attendance).all()]
    subj_ids = {m[1] for m in marks} | {a[1] for a in att if a[1]}
    subj_ids |= {r.subject_id for r in rng(LessonRecord).with_entities(LessonRecord.subject_id).distinct()}
    if subject_filter is not None:
        subj_ids &= set(subject_filter)
    subjects = [{'id': s.id, 'name': s.title} for s in
                Subject.query.filter(Subject.id.in_(subj_ids or [-1])).order_by(Subject.title).all()]
    cells = per_student_subject(marks, control)
    absent = absences_by(att)
    srows = student_rows(students, subjects, cells, absent)
    return {'students': students, 'subjects': subjects, 'cells': cells,
            'subject_rows': subject_rows(students, subjects, cells, absent),
            'student_rows': srows, 'summary': group_summary(srows),
            'marks': marks, 'control': control}


def load_student(student, d_from, d_to, subject_filter=None):
    data = load_group(student.group_id, d_from, d_to, subject_filter)
    row = next((r for r in data['student_rows'] if r['id'] == student.id), None)
    own = [(subj, d, n, v) for sid, subj, d, n, v in data['marks'] if sid == student.id]
    from models import Attendance
    q = Attendance.query.filter(Attendance.student_id == student.id,
                                Attendance.lesson_date >= d_from, Attendance.lesson_date <= d_to,
                                Attendance.status.in_(('absent', 'excused', 'late')))
    if subject_filter is not None:
        q = q.filter(Attendance.subject_id.in_(subject_filter or [-1]))
    misses = sorted(((a.lesson_date, a.lesson_number or 0, a.subject_id, a.status) for a in q.all()), reverse=True)
    return {'group': data, 'row': row, 'trend': weekly_trend(own, data['control']), 'misses': misses}


def ktp_rows(semester, year, group_ids=None, teacher_id=None):
    """Выполнение КТП: по плану на семестр."""
    from models import ThematicPlan
    from utils import ktp as K
    q = ThematicPlan.query.filter_by(semester=semester, academic_year=year)
    if group_ids is not None:
        q = q.filter(ThematicPlan.group_id.in_(group_ids or [-1]))
    if teacher_id:
        q = q.filter_by(teacher_id=teacher_id)
    rows = []
    for p in q.all():
        pr = K.progress_for(p)
        rows.append({'plan': p, 'group': p.group.name, 'subject': p.subject.title,
                     'teacher': p.teacher.name if p.teacher else '—', 'status': p.status,
                     'done': pr['done_hours'], 'total': pr['auditory_hours'], 'percent': pr['percent'],
                     'expected': pr['expected_hours'], 'lag': pr['lag_hours']})
    rows.sort(key=lambda r: (-(r['lag'] or 0), r['teacher'], r['group']))
    return rows
