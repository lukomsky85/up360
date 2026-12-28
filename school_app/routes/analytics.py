"""
Аналитика успеваемости: сводка по группам, группа (сводная ведомость), карточка студента,
выполнение КТП. Выгрузка в Excel.
"""
from io import BytesIO

from flask import Blueprint, render_template, request, abort, send_file

from decorators import login_required
from extensions import db
from models import StudentGroup, Student
from utils.journal import current_user, period_range
from utils import analytics as AN
from utils import ktp as K

analytics_bp = Blueprint('analytics', __name__, url_prefix='/analytics')
XLSX_MIME = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
PERIODS = [('autumn', 'Осень'), ('spring', 'Весна'), ('year', 'Год')]


def _ctx():
    user = current_user()
    if not user:
        abort(403)
    period, label, d_from, d_to = period_range(request.args.get('period'))
    return user, AN.scope(user), period, label, d_from, d_to


def _groups_in_scope(sc):
    q = StudentGroup.active().order_by(StudentGroup.name)
    if sc is not None:
        q = q.filter(StudentGroup.id.in_(list(sc) or [-1]))
    return q.all()


def _overview_rows(sc, d_from, d_to):
    rows = []
    for g in _groups_in_scope(sc):
        data = AN.load_group(g.id, d_from, d_to, None if sc is None else sc.get(g.id))
        rows.append({'group': g, 'summary': data['summary'], 'subjects': len(data['subjects']),
                     'partial': sc is not None and sc.get(g.id) is not None})
    return rows


def _xlsx(title_lines, headers, rows, name):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    wb = Workbook()
    ws = wb.active
    ws.title = 'Аналитика'
    r = 1
    for line in title_lines:
        ws.cell(row=r, column=1, value=line).font = Font(bold=(r == 1), size=13 if r == 1 else 11)
        r += 1
    r += 1
    for c, h in enumerate(headers, 1):
        cell = ws.cell(row=r, column=c, value=h)
        cell.font = Font(bold=True)
        cell.fill = PatternFill('solid', fgColor='E8EEF9')
        cell.alignment = Alignment(wrap_text=True, vertical='center')
    head = r
    for row in rows:
        r += 1
        for c, v in enumerate(row, 1):
            ws.cell(row=r, column=c, value=v)
    ws.freeze_panes = ws.cell(row=head + 1, column=2)
    ws.column_dimensions['A'].width = 36
    for i in range(2, len(headers) + 1):
        ws.column_dimensions[ws.cell(row=head, column=i).column_letter].width = 14
    buf = BytesIO()
    wb.save(buf)
    safe = ''.join(ch if ch.isalnum() or ch in '-_' else '_' for ch in name)[:80] + '.xlsx'
    return send_file(BytesIO(buf.getvalue()), mimetype=XLSX_MIME, as_attachment=True, download_name=safe)


# ── Сводка ───────────────────────────────────────────────────────────────────

@analytics_bp.route('/')
@login_required
def index():
    user, sc, period, label, d_from, d_to = _ctx()
    rows = _overview_rows(sc, d_from, d_to)
    with_avg = [r for r in rows if r['summary']['avg'] is not None]
    total = {
        'groups': len(rows),
        'students': sum(r['summary']['students'] for r in rows),
        'avg': round(sum(r['summary']['avg'] for r in with_avg) / len(with_avg), 2) if with_avg else None,
        'risk': sum(r['summary']['risk_count'] for r in rows),
    }
    sort = request.args.get('sort', 'name')
    keys = {
        'avg': lambda r: (r['summary']['avg'] is None, r['summary']['avg'] or 0),
        'progress': lambda r: (r['summary']['progress_pct'] is None, r['summary']['progress_pct'] or 0),
        'quality': lambda r: (r['summary']['quality_pct'] is None, r['summary']['quality_pct'] or 0),
        'absent': lambda r: -(r['summary']['absent_hours_per_student'] or 0),
        'risk': lambda r: -r['summary']['risk_count'],
    }
    if sort in keys:
        rows.sort(key=keys[sort])
    if request.args.get('format') == 'xlsx':
        return _xlsx(['Успеваемость по группам', label],
                     ['Группа', 'Студентов', 'Дисциплин', 'Средний балл', 'Успеваемость, %', 'Качество, %',
                      'Пропуски без причины, ч на студента', 'В группе риска'],
                     [[r['group'].name, r['summary']['students'], r['subjects'], r['summary']['avg'],
                       r['summary']['progress_pct'], r['summary']['quality_pct'],
                       r['summary']['absent_hours_per_student'], r['summary']['risk_count']] for r in rows],
                     f'uspevaemost_{period}')
    return render_template('analytics/index.html', rows=rows, total=total, period=period, period_label=label,
                           periods=PERIODS, sort=sort, risk_hours=AN.RISK_ABSENT_HOURS,
                           can_ktp=K.can_review(user) or user.role_name in ('dean', 'department_head'))


# ── Группа ───────────────────────────────────────────────────────────────────

@analytics_bp.route('/group/<int:group_id>')
@login_required
def group(group_id):
    user, sc, period, label, d_from, d_to = _ctx()
    if not AN.allowed(sc, group_id):
        abort(403)
    g = db.session.get(StudentGroup, group_id) or abort(404)
    data = AN.load_group(group_id, d_from, d_to, None if sc is None else sc.get(group_id))
    only_risk = request.args.get('risk') == '1'
    students = [r for r in data['student_rows'] if r['risk']] if only_risk else data['student_rows']
    if request.args.get('format') == 'xlsx':
        subj = data['subjects']
        return _xlsx([f'Сводная ведомость: {g.name}', label],
                     ['Студент'] + [s['name'] for s in subj] + ['Средний', 'Пропуски без причины, ч',
                                                              'Пропуски по уважит., ч', 'Опоздания', 'Риск'],
                     [[r['name']] + [(r['per_subject'].get(s['id']) or {}).get('avg') for s in subj]
                      + [r['avg'], r['absent_hours'], r['excused_hours'], r['late'], '; '.join(r['risk'])]
                      for r in students],
                     f'vedomost_{g.name}_{period}')
    return render_template('analytics/group.html', group=g, data=data, students=students, only_risk=only_risk,
                           period=period, period_label=label, periods=PERIODS,
                           partial=sc is not None and sc.get(group_id) is not None,
                           risk_hours=AN.RISK_ABSENT_HOURS)


# ── Студент ──────────────────────────────────────────────────────────────────

@analytics_bp.route('/student/<int:student_id>')
@login_required
def student(student_id):
    user, sc, period, label, d_from, d_to = _ctx()
    st = db.session.get(Student, student_id) or abort(404)
    if not AN.allowed(sc, st.group_id):
        abort(403)
    data = AN.load_student(st, d_from, d_to, None if sc is None else sc.get(st.group_id))
    names = {s['id']: s['name'] for s in data['group']['subjects']}
    # место в группе по среднему баллу
    ranked = sorted([r for r in data['group']['student_rows'] if r['avg'] is not None], key=lambda r: -r['avg'])
    place = next((i + 1 for i, r in enumerate(ranked) if r['id'] == st.id), None)
    return render_template('analytics/student.html', student=st, data=data, names=names, place=place,
                           ranked_count=len(ranked), period=period, period_label=label, periods=PERIODS,
                           trend=[{'week': w.isoformat(), 'avg': a, 'n': n} for w, a, n in data['trend']])


# ── Выполнение КТП ───────────────────────────────────────────────────────────

@analytics_bp.route('/ktp')
@login_required
def ktp():
    user, sc, period, label, d_from, d_to = _ctx()
    sem, year = K.current_semester(d_from if period != 'year' else None)
    if request.args.get('semester') in K.SEMESTERS:
        sem = request.args['semester']
    if user.role_name in AN.VIEW_ALL_ROLES:
        rows = AN.ktp_rows(sem, year)
    elif user.role_name == 'department_head':
        rows = AN.ktp_rows(sem, year, group_ids=list(sc or {}))
    elif user.teacher_id:
        rows = AN.ktp_rows(sem, year, teacher_id=user.teacher_id)
    else:
        rows = []
    if request.args.get('format') == 'xlsx':
        return _xlsx([f'Выполнение КТП: {K.SEMESTERS[sem]} {year}'],
                     ['Преподаватель', 'Группа', 'Дисциплина', 'Статус КТП', 'Проведено, ч', 'По КТП, ч', '%',
                      'По плану к сегодня, ч', 'Отставание, ч'],
                     [[r['teacher'], r['group'], r['subject'], K.STATUSES.get(r['status'], (r['status'],))[0],
                       r['done'], r['total'], r['percent'], r['expected'], r['lag']] for r in rows],
                     f'vypolnenie_KTP_{sem}')
    by_teacher = {}
    for r in rows:
        t = by_teacher.setdefault(r['teacher'], {'teacher': r['teacher'], 'done': 0, 'total': 0, 'lag': 0, 'plans': 0})
        t['done'] += r['done']; t['total'] += r['total']; t['lag'] += r['lag'] or 0; t['plans'] += 1
    teachers = sorted(by_teacher.values(), key=lambda t: -t['lag'])
    return render_template('analytics/ktp.html', rows=rows, teachers=teachers, semester=sem, year=year,
                           semesters=K.SEMESTERS, statuses=K.STATUSES)
