"""Ведомость в виде, как в ММИС (3.4.3): реквизиты, состав, сдача и пересдачи, итоги.

Состав ведомости — студенты, у которых в ней есть строка (в том числе без оценки, как в ММИС),
а у неподписанной ведомости — ещё и нынешний состав группы. Отчисленные и выпускники остаются
в старых ведомостях с пометкой, как в бумажной ведомости.
"""
from collections import Counter

STATUS_NOTE = {'expelled': 'отчислен', 'graduated': 'выпускник', 'academic': 'академ. отпуск',
               'academic_leave': 'академ. отпуск', 'transferred': 'переведён'}
NUM = {'5': 5, '4': 4, '3': 3, '2': 2, 'отл': 5, 'хор': 4, 'уд': 3, 'удовл': 3, 'неуд': 2}
PASSED = {'5', '4', '3', 'отл', 'хор', 'уд', 'удовл', 'зачет', 'зач', 'зачёт'}
LABEL = {'5': 'отл', '4': 'хор', '3': 'удовл', '2': 'неуд', 'зачет': 'зачтено', 'зач': 'зачтено', 'зачёт': 'зачтено',
         'незачет': 'не зачтено', 'незач': 'не зачтено', 'н/я': 'неявка', 'не изуч': 'не изучал', 'недоп': 'не допущен'}
TITLE = {'Экзамен': 'Экзаменационная ведомость', 'Зачет': 'Зачётная ведомость', 'Практика': 'Ведомость по практике',
         'Курсовая работа': 'Ведомость защиты курсовых работ', 'Курсовой проект': 'Ведомость защиты курсовых проектов',
         'Итоговый экзамен': 'Ведомость итогового экзамена', 'ГосЭкзамен': 'Ведомость государственного экзамена',
         'Выпуская работа': 'Ведомость защиты выпускных работ', 'Контрольная работа': 'Ведомость контрольных работ'}
SHORT = {'5': 'Отл', '4': 'Хор', '3': 'Удв', '2': 'Неуд', 'зачет': 'Зач', 'незачет': 'Н/з', 'н/я': 'Н/я', 'недоп': 'Н/д',
         'не изуч': 'Н/и'}
ORDER = ['5', '4', '3', '2', 'зачет', 'незачет', 'н/я', 'недоп', 'не изуч']


def tone(v):
    v = (v or '').lower()
    if v in ('5', 'отл', 'зачет', 'зач', 'зачёт'):
        return 'g5'
    if v in ('4', 'хор'):
        return 'g4'
    if v in ('3', 'уд', 'удовл'):
        return 'g3'
    if v in ('2', 'неуд', 'незачет', 'незач'):
        return 'g2'
    return 'g0' if v else ''


def label(v):
    return LABEL.get((v or '').lower(), v or '')


def short(v):
    """Сокращение, как в шкале оценок ММИС: Отл, Хор, Удв, Неуд, Зач, Н/з, Н/я."""
    return SHORT.get(_canon(v), v or '')


def _canon(v):
    v = (v or '').lower()
    return {'зач': 'зачет', 'зачёт': 'зачет', 'незач': 'незачет', 'отл': '5', 'хор': '4', 'уд': '3', 'удовл': '3',
            'неуд': '2'}.get(v, v)


def build(sheet):
    from models import Grade, Student
    grades = Grade.query.filter_by(grade_sheet_id=sheet.id).all()
    by_student = {g.student_id: g for g in grades}
    students = {g.student_id: g.student for g in grades if g.student}
    if sheet.status not in ('signed', 'archived'):
        for s in Student.query.filter_by(group_id=sheet.group_id).all():
            if s.status in (None, 'active') and s.id not in students:
                students[s.id] = s
    rows = []
    for s in sorted(students.values(), key=lambda x: (x.full_name or '').lower()):
        g = by_student.get(s.id)
        tries = sorted(getattr(g, 'attempts', None) or [], key=lambda a: a.attempt) if g else []
        first = tries[0] if tries else None
        retakes = tries[1:4]
        exam_v = first.value if first else (g.grade if g else None)
        exam_d = first.date if first else (g.grade_date.date() if g and g.grade_date else None)
        rows.append({'student': s, 'record_book': getattr(s, 'record_book', None) or '',
                     'note': STATUS_NOTE.get(s.status or '', ''),
                     'exam': exam_v, 'exam_date': exam_d,
                     'retakes': [{'value': a.value, 'date': a.date} for a in retakes],
                     'final': g.grade if g else None,
                     'final_date': g.grade_date.date() if g and g.grade_date else None,
                     'topic': (getattr(g, 'course_topic', None) or '') if g else '',          # 3.7.11
                     'examiner': g.teacher.name if g and g.teacher_id and g.teacher_id != sheet.teacher_id and g.teacher else ''})
    n_retakes = max([len(r['retakes']) for r in rows] + [0])
    cnt = Counter(_canon(r['final']) for r in rows if r['final'])
    graded = sum(cnt.values())
    nums = [NUM[_canon(r['final'])] for r in rows if _canon(r['final']) in NUM]
    passed = sum(1 for r in rows if (r['final'] or '').lower() in PASSED)
    quality = sum(1 for r in rows if _canon(r['final']) in ('5', '4'))
    totals = [{'value': k, 'label': label(k), 'count': cnt[k]} for k in ORDER if cnt.get(k)]
    totals += [{'value': k, 'label': label(k), 'count': v} for k, v in cnt.items() if k not in ORDER]
    group = sheet.group
    return {
        'sheet': sheet,
        'title': TITLE.get(sheet.exam_type, f'Ведомость: {sheet.exam_type}' if sheet.exam_type else 'Ведомость'),
        'faculty': group.faculty.name if group is not None and group.faculty else '',
        'group': group.name if group is not None else '—',
        'course': getattr(sheet, 'course', None) or (group.year if group is not None else None),
        'department': (sheet.subject.department.name if sheet.subject and sheet.subject.department else ''),
        'rows': rows, 'n_retakes': max(n_retakes, 1 if sheet.exam_type in ('Экзамен', 'Зачет') else 0),
        'has_topic': any(r['topic'] for r in rows) or 'курсов' in (sheet.exam_type or '').lower(),
        'has_examiner': any(r['examiner'] for r in rows),
        'totals': totals, 'graded': graded, 'total': len(rows), 'no_grade': len(rows) - graded,
        'avg': round(sum(nums) / len(nums), 2) if nums else None,
        'success': round(100 * passed / len(rows)) if rows else None,
        'quality': round(100 * quality / len(nums)) if nums else None,
    }
