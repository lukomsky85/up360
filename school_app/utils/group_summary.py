"""Сводная ведомость группы за семестр (3.4.4), как в ММИС: студенты × дисциплины, итоговые оценки.

Колонка — дисциплина с видом контроля (экзамен, зачёт, КР, КП, практика). Если по одной дисциплине и виду
было несколько ведомостей (основная и направления на пересдачу), берётся последняя выставленная оценка.
Долг — «неуд», «не зачтено», неявка или пустая клетка в закрытой ведомости.
"""
import re
from collections import defaultdict

from utils.sheet_view import NUM, PASSED, STATUS_NOTE, _canon, short, tone

KIND_ORDER = ['Экзамен', 'Зачет', 'Курсовой проект', 'Курсовая работа', 'Практика', 'Контрольная работа',
              'Расчетно-графическая работа', 'Реферат', 'Эссе', 'Итоговый экзамен', 'ГосЭкзамен', 'Выпуская работа']
KIND_SHORT = {'Экзамен': 'Экз', 'Зачет': 'Зач', 'Курсовой проект': 'КП', 'Курсовая работа': 'КР', 'Практика': 'Практ',
              'Контрольная работа': 'Контр', 'Расчетно-графическая работа': 'РГР', 'Реферат': 'Реф', 'Эссе': 'Эссе',
              'Итоговый экзамен': 'ИЭ', 'ГосЭкзамен': 'ГЭ', 'Выпуская работа': 'ВКР'}
BAD = {'2', 'незачет', 'н/я'}
SUFFIX = re.compile(r'\s*·\s*\d{2}/\d{2}$')


def base_name(name):
    """«ЭС-322-ОФ · 24/25» → «ЭС-322-ОФ» — одна и та же группа в разные учебные годы."""
    return SUFFIX.sub('', name or '').strip()


def _sem_key(s):
    try:
        return (0, int(s))
    except (TypeError, ValueError):
        return (1, str(s))


def semesters(group_id):
    from extensions import db
    from models import GradeSheet
    sems = {s for (s,) in db.session.query(GradeSheet.semester).filter(GradeSheet.group_id == group_id).distinct()}
    return sorted((s for s in sems if s), key=_sem_key)


def related_groups(group):
    """Та же группа в другие учебные годы (в ММИС у группы своя строка на каждый год)."""
    from models import StudentGroup
    b = base_name(group.name)
    out = [g for g in StudentGroup.query.filter(StudentGroup.name.like(f'{b}%')).all() if base_name(g.name) == b]
    return sorted(out, key=lambda g: (g.academic_year or '', g.name), reverse=True)


def build(group, semester):
    from models import Grade, GradeSheet, Student
    sheets = GradeSheet.query.filter_by(group_id=group.id, semester=semester).all()
    cols, col_of = [], {}
    for s in sheets:
        key = (s.subject_id, s.exam_type or '')
        if key not in col_of:
            col_of[key] = {'key': key, 'subject': s.subject.title if s.subject else '—', 'kind': s.exam_type or '',
                           'kind_short': KIND_SHORT.get(s.exam_type, (s.exam_type or '')[:5]), 'hours': s.hours if hasattr(s, 'hours') else None,
                           'teacher': s.teacher.name if s.teacher else '', 'sheets': [], 'closed': False}
            cols.append(col_of[key])
        c = col_of[key]
        c['sheets'].append(s.id)
        c['closed'] = c['closed'] or s.status == 'signed'
        if not c['hours'] and getattr(s, 'hours', None):
            c['hours'] = s.hours
    cols.sort(key=lambda c: (KIND_ORDER.index(c['kind']) if c['kind'] in KIND_ORDER else 99, c['subject'].lower()))
    sheet_col = {sid: c['key'] for c in cols for sid in c['sheets']}

    grades = Grade.query.filter(Grade.grade_sheet_id.in_(list(sheet_col) or [-1])).all() if sheet_col else []
    cell = {}                                                # (студент, колонка) → Grade с последней оценкой
    students = {}
    for g in sorted(grades, key=lambda g: (g.grade_date is not None, g.grade_date or 0, g.id)):
        if g.student is None:
            continue
        students[g.student_id] = g.student
        k = (g.student_id, sheet_col[g.grade_sheet_id])
        if g.grade or k not in cell:
            cell[k] = g
    if not group.is_archived:
        for s in Student.query.filter_by(group_id=group.id).all():
            if s.status in (None, 'active'):
                students.setdefault(s.id, s)

    rows = []
    for s in sorted(students.values(), key=lambda x: (x.full_name or '').lower()):
        cells, nums, debts = [], [], 0
        for c in cols:
            g = cell.get((s.id, c['key']))
            v = _canon(g.grade) if g and g.grade else ''
            bad = v in BAD or (not v and c['closed'] and g is not None)
            debts += bad
            if v in NUM:
                nums.append(NUM[v])
            cells.append({'value': v, 'short': short(v) if v else '', 'tone': tone(v), 'bad': bad,
                          'date': g.grade_date if g and g.grade else None, 'none': g is None})
        rows.append({'student': s, 'note': STATUS_NOTE.get(s.status or '', ''), 'cells': cells,
                     'avg': round(sum(nums) / len(nums), 2) if nums else None, 'debts': debts,
                     'excellent': bool(cells) and not debts and all(x['value'] in ('5', 'зачет') for x in cells if x['value'])
                                  and any(x['value'] for x in cells)})
    foot = []
    for i, c in enumerate(cols):
        vals = [r['cells'][i]['value'] for r in rows if r['cells'][i]['value']]
        nums = [NUM[v] for v in vals if v in NUM]
        foot.append({'avg': round(sum(nums) / len(nums), 2) if nums else None,
                     'passed': round(100 * sum(1 for v in vals if v in PASSED) / len(vals)) if vals else None,
                     'debts': sum(1 for r in rows if r['cells'][i]['bad'])})
    return {'group': group, 'semester': semester, 'cols': cols, 'rows': rows, 'foot': foot,
            'academic_year': sheets[0].academic_year if sheets else (group.academic_year or ''),
            'course': next((getattr(s, 'course', None) for s in sheets if getattr(s, 'course', None)), None) or group.year,
            'total': len(rows), 'with_debts': sum(1 for r in rows if r['debts']),
            'excellent': sum(1 for r in rows if r['excellent']),
            'avg': (lambda a: round(sum(a) / len(a), 2) if a else None)([r['avg'] for r in rows if r['avg'] is not None])}


def xlsx(d):
    from io import BytesIO
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    thin = Side(style='thin', color='94A3B8')
    B = Border(left=thin, right=thin, top=thin, bottom=thin)
    red = PatternFill('solid', fgColor='FEE2E2')
    wb = Workbook(); ws = wb.active; ws.title = 'Сводная'
    ws.cell(row=1, column=1, value=f"Сводная ведомость группы {d['group'].name}").font = Font(bold=True, size=13)
    ws.cell(row=2, column=1, value=f"Учебный год {d['academic_year']}, курс {d['course'] or '—'}, семестр {d['semester']}")
    head = ['№', 'ФИО студента'] + [f"{c['subject']} ({c['kind_short']})" for c in d['cols']] + ['Средний балл', 'Долгов']
    for j, h in enumerate(head, 1):
        x = ws.cell(row=4, column=j, value=h); x.font = Font(bold=True); x.border = B
        x.alignment = Alignment(text_rotation=90 if 2 < j <= 2 + len(d['cols']) else 0, horizontal='center',
                                vertical='center', wrap_text=True)
    ws.row_dimensions[4].height = 170
    for i, r in enumerate(d['rows'], 5):
        vals = [i - 4, r['student'].full_name + (f" ({r['note']})" if r['note'] else '')] + \
               [x['short'] for x in r['cells']] + [r['avg'], r['debts'] or None]
        for j, v in enumerate(vals, 1):
            x = ws.cell(row=i, column=j, value=v); x.border = B
            if 2 < j <= 2 + len(d['cols']):
                x.alignment = Alignment(horizontal='center')
                if r['cells'][j - 3]['bad']:
                    x.fill = red
    ws.column_dimensions['A'].width = 5; ws.column_dimensions['B'].width = 36
    for j in range(3, 3 + len(d['cols'])):
        ws.column_dimensions[ws.cell(row=4, column=j).column_letter].width = 7
    ws.freeze_panes = 'C5'
    buf = BytesIO(); wb.save(buf); buf.seek(0)
    return buf
