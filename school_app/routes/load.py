"""Нагрузка в формате ММИС (3.4.1): распределение по кафедре, нагрузка преподавателя, сводная. Выгрузка в Excel."""
from datetime import date
from io import BytesIO

from flask import Blueprint, abort, flash, g, redirect, render_template, request, send_file, url_for

from decorators import login_required
from extensions import db
from utils import load as L
from utils.journal import current_user

load_bp = Blueprint('load', __name__, url_prefix='/load')


def _filters(user):
    from models import Department, Teacher
    ys = L.years()
    year = request.args.get('year') or (L.year_now() if L.year_now() in ys else (ys[0] if ys else L.year_now()))
    all_, depts, own = L.scope(user)
    dq = Department.query.order_by(Department.name)
    departments = dq.all() if all_ else (dq.filter(Department.id.in_(depts)).all() if depts else [])
    f = dict(year=year, department_id=request.args.get('department_id', type=int),
             teacher_id=request.args.get('teacher_id', type=int), group_id=request.args.get('group_id', type=int),
             term=request.args.get('term') or '', kind=request.args.get('kind') or '', vacant=request.args.get('vacant') == '1')
    if f['department_id'] and departments and f['department_id'] not in {d.id for d in departments}:
        f['department_id'] = None
    return f, ys, departments


def _teachers_for(department_id=None):
    from models import Teacher
    q = Teacher.query.order_by(Teacher.name)
    if department_id:
        q = q.filter(Teacher.department_id == department_id)
    return q.all()


@load_bp.route('/')
@login_required
def index():
    user = current_user()
    if not user:
        abort(403)
    all_, depts, own = L.scope(user)
    if not all_ and not depts:
        if own:
            return redirect(url_for('load.teacher', tid=own))
        abort(403)
    f, ys, departments = _filters(user)
    rows = L.query(user, f['year'], f['department_id'], f['teacher_id'], f['group_id'], f['term'], f['kind'], f['vacant'])
    if request.args.get('export') == 'xlsx':
        return _xlsx_rows(rows, f['year'])
    tot = L.totals(rows)
    can_edit = user.role_name in L.EDIT_ROLES or (user.role_name == 'department_head' and bool(depts))
    kinds = L.kinds_sorted({r.kind for r in L.query(user, f['year']) if r.kind})
    return render_template('load/index.html', tab='rows', rows=rows[:3000], cut=len(rows) > 3000, tot=tot, f=f, years=ys,
                           departments=departments, kinds=kinds, can_edit=can_edit,
                           teachers=_teachers_for(f['department_id']) if can_edit else [],
                           all_teachers=_teachers_for() if all_ else _teachers_for(f['department_id']))


@load_bp.route('/<int:rid>/teacher', methods=['POST'])
@login_required
def assign(rid):
    from models import LoadRow, Teacher
    user = current_user()
    r = db.session.get(LoadRow, rid) or abort(404)
    all_, depts, _ = L.scope(user)
    if not (user.role_name in L.EDIT_ROLES or (user.role_name == 'department_head' and r.department_id in depts)):
        abort(403)
    raw = request.form.get('teacher_id') or ''
    tid = int(raw) if raw.isdigit() else None
    new = db.session.get(Teacher, tid) if tid else None
    if tid and not new:
        abort(400)
    old = r.teacher.name if r.teacher else 'вакансия'
    r.teacher_id = tid
    db.session.add(_log(user, f'Нагрузка {r.academic_year}: {r.title}, {r.gname}, {r.kind} {r.hours or 0:g} ч — '
                              f'{old} → {new.name if new else "вакансия"}'))
    db.session.commit()
    flash('Преподаватель назначен' if tid else 'Строка переведена в вакансии', 'success')
    return redirect(request.referrer or url_for('load.index', year=r.academic_year))


def _log(user, text):
    from models import SystemLog
    return SystemLog(user_id=user.id, action='load_assign', resource_type='load', details=text[:500],
                     ip_address=request.remote_addr)


@load_bp.route('/teacher/<int:tid>')
@login_required
def teacher(tid):
    from models import Teacher
    user = current_user()
    t = db.session.get(Teacher, tid) or abort(404)
    all_, depts, own = L.scope(user)
    if not (all_ or own == tid or (depts and t.department_id in depts)):
        abort(403)
    ys = L.years()
    year = request.args.get('year') or (L.year_now() if L.year_now() in ys else (ys[0] if ys else L.year_now()))
    from models import LoadRow
    rows = LoadRow.query.filter_by(academic_year=year, teacher_id=tid).all()
    rows.sort(key=lambda r: (r.semester or 0, r.title.lower(), r.gname,
                             L.KIND_ORDER.index(r.kind) if r.kind in L.KIND_ORDER else 99))
    card = L.teacher_card(rows)
    if request.args.get('export') == 'xlsx':
        return _xlsx_teacher(t, year, card, rows)
    return render_template('load/teacher.html', tab='teacher', t=t, year=year, years=ys, card=card, rows=rows,
                           back=all_ or bool(depts))


@load_bp.route('/my')
@login_required
def my():
    user = current_user()
    if not user or not user.teacher_id:
        flash('Учётная запись не привязана к преподавателю', 'warning')
        return redirect('/')
    return redirect(url_for('load.teacher', tid=user.teacher_id))


@load_bp.route('/summary')
@login_required
def summary():
    user = current_user()
    all_, depts, own = L.scope(user)
    if not all_ and not depts:
        abort(403)
    f, ys, departments = _filters(user)
    rows = L.query(user, f['year'], f['department_id'], term=f['term'])
    s = L.department_summary(rows)
    if request.args.get('export') == 'xlsx':
        return _xlsx_summary(s, f, departments)
    return render_template('load/summary.html', tab='summary', s=s, f=f, years=ys, departments=departments)


# ── Excel ────────────────────────────────────────────────────────────────────

def _wb(title, head, rows, widths, subtitle=''):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    thin = Side(style='thin', color='CBD5E1')
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    wb = Workbook(); ws = wb.active; ws.title = 'Нагрузка'
    ws.cell(row=1, column=1, value=title).font = Font(bold=True, size=13)
    if subtitle:
        ws.cell(row=2, column=1, value=subtitle)
    for c, h in enumerate(head, 1):
        cell = ws.cell(row=4, column=c, value=h); cell.font = Font(bold=True); cell.border = border
        cell.fill = PatternFill('solid', fgColor='E8EEF9'); cell.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
    for i, row in enumerate(rows, 5):
        bold = bool(row and isinstance(row[0], str) and row[0].startswith('Итого'))
        for c, v in enumerate(row, 1):
            cell = ws.cell(row=i, column=c, value=v); cell.border = border
            if bold:
                cell.font = Font(bold=True); cell.fill = PatternFill('solid', fgColor='F1F5F9')
    for c, w in enumerate(widths, 1):
        ws.column_dimensions[ws.cell(row=4, column=c).column_letter].width = w
    ws.freeze_panes = ws.cell(row=5, column=2)
    return wb


def _send(wb, name):
    buf = BytesIO(); wb.save(buf); buf.seek(0)
    return send_file(buf, as_attachment=True, download_name=f'{name}.xlsx',
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


def _num(v):
    return None if v in (None, 0, 0.0) else (int(v) if float(v).is_integer() else round(v, 2))


def _xlsx_rows(rows, year):
    head = ['Дисциплина', 'Группа', 'Курс', 'Сем.', 'Студ.', 'Вид', 'Часов', 'Преподаватель', 'Поток', 'Контроль',
            'Кафедра', 'Примечание']
    data = [[r.title, r.gname, r.course, r.semester, r.students, r.kind, _num(r.hours),
             r.teacher.name if r.teacher else ('Вакансия' + (f' ({r.teacher_name})' if r.teacher_name else '')),
             r.stream, r.control, r.department.name if r.department else '', r.note] for r in rows]
    t = L.totals(rows)
    data.append(['Итого', '', '', '', '', '', _num(t['total'])])
    return _send(_wb(f'Нагрузка {year}', head, data, [44, 14, 6, 6, 6, 7, 8, 30, 6, 12, 28, 30]), f'Нагрузка_{year}')


def _xlsx_teacher(t, year, card, rows):
    head = ['Вид работы', 'Осень', 'Весна', 'Год']
    data = [[k['title'], _num(k['autumn']), _num(k['spring']), _num(k['year'])] for k in card['kinds']]
    data.append(['Итого аудиторных', _num(card['auditory']['autumn']), _num(card['auditory']['spring']), _num(card['auditory']['year'])])
    data.append(['Итого', _num(card['total']['autumn']), _num(card['total']['spring']), _num(card['total']['year'])])
    data.append([])
    data.append(['Дисциплина', 'Группа', 'Сем.', 'Вид', 'Часов'])
    data += [[r.title, r.gname, r.semester, r.kind, _num(r.hours)] for r in rows]
    return _send(_wb(f'Нагрузка преподавателя: {t.name}', head, data, [44, 14, 8, 8, 8], f'Учебный год {year}'),
                 f'Нагрузка_{t.name}_{year}')


def _xlsx_summary(s, f, departments):
    head = ['Преподаватель'] + s['kinds'] + ['Аудиторных', 'Всего']
    data = [[r['name']] + [_num(v) for v in r['by_kind']] + [_num(r['auditory']), _num(r['total'])] for r in s['rows']]
    data.append(['Итого'] + [_num(v) for v in s['col_totals']] + [_num(s['auditory']), _num(s['total'])])
    dep = next((d.name for d in departments if d.id == f['department_id']), 'все кафедры')
    return _send(_wb(f'Сводная нагрузка {f["year"]} — {dep}', head, data, [34] + [8] * (len(s['kinds']) + 2)),
                 f'Сводная_нагрузка_{f["year"]}')


# ── Печатные формы (3.7.36) ─────────────────────────────────────────────────
PRINT_KEYS = {  # подписи в шапке и внизу печатных форм; хранятся в настройках системы
    'approver_title': ('load_print_approver_title', ''),        # по умолчанию — из DOC_WORDS (СПО / вуз)
    'approver_name': ('load_print_approver_name', ''),
    'compiler_title': ('load_print_compiler_title', 'Методист'),
    'compiler_name': ('load_print_compiler_name', ''),
}


# Источник строк: нагрузка ММИС (load_rows), а если её нет — «Распределение нагрузки» методиста (workloads)
L.KIND_TITLES.setdefault('Ауд', 'Аудиторные занятия')
L.KIND_TITLES.setdefault('Инд', 'Индивидуальные занятия')
if 'Ауд' not in L.KIND_ORDER:
    L.KIND_ORDER.insert(L.KIND_ORDER.index('Сем') + 1, 'Ауд')
L.AUDITORY.add('Ауд')


class _WRow:
    """Строка «Распределения нагрузки» в виде строки нагрузки ММИС — для печатных форм."""
    __slots__ = ('title', 'gname', 'course', 'semester', 'students', 'kind', 'hours', 'teacher', 'teacher_id', 'teacher_name',
                 'department_id', 'department', 'stream', 'control', 'note')

    def __init__(self, w, kind, hours, sem):
        self.title = w.subject.title if w.subject else '—'
        self.gname = w.group.name if w.group else '—'
        self.course, self.semester, self.students = w.course, sem, w.student_count or None
        self.kind, self.hours = kind, float(hours or 0)
        self.teacher, self.teacher_id, self.teacher_name = w.teacher, w.teacher_id, None
        self.department_id, self.department = w.department_id, w.department
        self.stream, self.control, self.note = w.stream_number, w.control_types, w.notes


def _wk_kind(w):
    n = ((w.class_type.code or '') + ' ' + (w.class_type.name or '')).lower() if w.class_type else ''
    for key, kind in (('лек', 'Лек'), ('теор', 'Лек'), ('лаб', 'Лаб'), ('практ', 'Пр'), ('семин', 'Сем')):
        if key in n:
            return kind
    return 'Ауд'


def _wk_sem(w):
    raw = str(w.semester or '').strip().lower()
    if raw.isdigit():
        return int(raw)
    c = w.course or 1
    if raw.startswith('осен') or raw.startswith('1 сем') or raw == 'i':
        return c * 2 - 1
    if raw.startswith('весн') or raw.startswith('2 сем') or raw == 'ii':
        return c * 2
    return None


def _wk_rows(user, department_id=None, teacher_id=None, group_id=None, term=None, kind=None, vacant=False):
    from models import Workload
    if vacant:
        return []
    q = Workload.query
    all_, depts, own = L.scope(user)
    if not all_:
        if depts:
            q = q.filter(Workload.department_id.in_(depts) | (Workload.teacher_id == (own or -1)))
        elif own:
            q = q.filter(Workload.teacher_id == own)
        else:
            return []
    if department_id:
        q = q.filter(Workload.department_id == department_id)
    if teacher_id:
        q = q.filter(Workload.teacher_id == teacher_id)
    if group_id:
        q = q.filter(Workload.group_id == group_id)
    out = []
    for w in q.all():
        sem = _wk_sem(w)
        parts = [(_wk_kind(w), w.auditory_hours), ('Конс', w.consultations_spo_hours), ('Экз', w.exam_hours), ('КСР', w.ksr_hours),
                 ('Инд', w.individual_hours), ('КоР', w.control_works_hours), ('Доб', w.additional_hours)]
        parts = [(k, h or 0) for k, h in parts if h]
        rest = (w.total_hours or 0) - sum(h for _, h in parts)
        if rest > 0:
            parts.append(('Доб', rest))
        out += [_WRow(w, k, h, sem) for k, h in parts]
    if term in ('autumn', 'spring'):
        out = [r for r in out if L.term_of(r.semester) == term]
    if kind:
        out = [r for r in out if r.kind == kind]
    out.sort(key=lambda r: (r.title.lower(), r.course or 0, r.semester or 0, r.gname,
                            L.KIND_ORDER.index(r.kind) if r.kind in L.KIND_ORDER else 99))
    return out


def _src(user, year, department_id=None, teacher_id=None, group_id=None, term=None, kind=None, vacant=False):
    if L.has_rows():
        return L.query(user, year, department_id, teacher_id, group_id, term, kind, vacant)
    return _wk_rows(user, department_id, teacher_id, group_id, term, kind, vacant)


def _print_year():
    ys = L.years() if L.has_rows() else []
    return request.args.get('year') if ys and request.args.get('year') else (L.year_now() if not ys or L.year_now() in ys else ys[0])


def _print_term():
    t = (request.args.get('term') or '').strip()
    sem = (request.args.get('semester') or '').strip().lower()
    return t if t in ('autumn', 'spring') else ('autumn' if sem.startswith('осен') else ('spring' if sem.startswith('весн') else ''))


# СПО и вуз: свои слова в печатных формах
DOC_WORDS = {
    'spo': {'unit': 'отделение', 'unit_of': 'отделения', 'unit_title': 'Отделение', 'head': 'Заведующий отделением',
            'approver': 'Заместитель директора по учебной работе', 'card_title': 'Педагогическая нагрузка преподавателя',
            'summary_title': 'Сводная педагогическая нагрузка', 'rows_title': 'Распределение педагогической нагрузки',
            'kinds': {'Лек': 'Теоретические занятия', 'Пр': 'Практические занятия', 'Лаб': 'Лабораторные занятия',
                      'Сем': 'Семинарские занятия', 'Ауд': 'Аудиторные занятия', 'Конс': 'Консультации', 'Экз': 'Экзамены',
                      'Зач': 'Зачёты', 'КР': 'Курсовые работы', 'КП': 'Курсовое проектирование', 'Прак': 'Учебная и производственная практика',
                      'ГЭК': 'Государственная итоговая аттестация', 'ВКР': 'Дипломное проектирование', 'Инд': 'Индивидуальные занятия',
                      'КоР': 'Контрольные работы', 'Доб': 'Прочая педагогическая работа', 'КСР': 'Самостоятельная работа под руководством'}},
    'vuz': {'unit': 'кафедра', 'unit_of': 'кафедры', 'unit_title': 'Кафедра', 'head': 'Заведующий кафедрой',
            'approver': 'Проректор по учебной работе', 'card_title': 'Индивидуальная учебная нагрузка преподавателя',
            'summary_title': 'Сводная учебная нагрузка', 'rows_title': 'Распределение учебной нагрузки',
            'kinds': {'Ауд': 'Аудиторные занятия', 'Инд': 'Индивидуальные занятия'}},
}


def _inst():
    try:
        from utils.terminology import get_institution_type
        return get_institution_type()
    except Exception:
        return 'spo'


def rate_norm(inst=None):
    """Часов педагогической работы за ставку: СПО — 720 по умолчанию, вуз — только если задано в настройках."""
    inst = inst or _inst()
    try:
        from utils.settings import get_setting
        v = int(get_setting('load_rate_hours') or 0)
    except Exception:
        v = 0
    return v or (720 if inst == 'spo' else 0)


def _print_ctx(department=None):
    from utils.settings import get_setting
    from utils.branches import doc_org
    inst = _inst()
    words = DOC_WORDS.get(inst, DOC_WORDS['spo'])
    sig = {}
    for k, (key, default) in PRINT_KEYS.items():
        if k == 'approver_title':
            default = words['approver']
        try:
            sig[k] = get_setting(key) or default
        except Exception:
            sig[k] = default
    br = None
    try:
        br = department.faculty.branch if department is not None and department.faculty is not None else None
    except Exception:
        br = None
    head = None
    if department is not None and department.head_id:
        from models import Teacher
        head = db.session.get(Teacher, department.head_id)
    user = current_user()
    kt = dict(L.KIND_TITLES)
    kt.update(words['kinds'])
    return {'sig': sig, 'org': doc_org(branch=br), 'dept': department, 'dept_head': head, 'inst': inst, 'W': words,
            'kind_titles': kt, 'norm': rate_norm(inst),
            'can_save_sig': bool(user and user.role_name in L.EDIT_ROLES + ('department_head',)),
            'today': date.today()}


def _print_teacher_data(t, year, user=None):
    data = _print_teacher_rows(t, year)
    kt = dict(L.KIND_TITLES)
    kt.update(DOC_WORDS.get(_inst(), DOC_WORDS['spo'])['kinds'])
    for k in data['card']['kinds']:
        k['title'] = kt.get(k['kind'], k['title'])
    return data


def _print_teacher_rows(t, year):
    if L.has_rows():
        from models import LoadRow
        rows = LoadRow.query.filter_by(academic_year=year, teacher_id=t.id).all()
    else:
        rows = _wk_all_for_teacher(t.id)
    rows.sort(key=lambda r: (L.term_of(r.semester) != 'autumn', r.semester or 0, r.title.lower(), r.gname,
                             L.KIND_ORDER.index(r.kind) if r.kind in L.KIND_ORDER else 99))
    terms = []
    for code, label in (('autumn', 'Осенний семестр'), ('spring', 'Весенний семестр')):
        part = [r for r in rows if (L.term_of(r.semester) or 'spring') == code]
        if part:
            terms.append({'label': label, 'rows': part, 'total': round(sum(r.hours or 0 for r in part), 2)})
    return {'t': t, 'rows': rows, 'terms': terms, 'card': L.teacher_card(rows)}


def _wk_all_for_teacher(tid):
    """Строки преподавателя без ограничения роли (права проверены в маршруте)."""
    class _All:
        role_name = 'admin'
        teacher_id = None
    return _wk_rows(_All(), teacher_id=tid)


@load_bp.route('/print/teacher/<int:tid>')
@login_required
def print_teacher(tid):
    """Индивидуальная учебная нагрузка преподавателя — для подписи."""
    from models import Teacher
    user = current_user()
    t = db.session.get(Teacher, tid) or abort(404)
    all_, depts, own = L.scope(user)
    if not (all_ or own == tid or (depts and t.department_id in depts)):
        abort(403)
    year = _print_year()
    return render_template('load/print_teacher.html', year=year, cards=[_print_teacher_data(t, year)],
                           detail=request.args.get('detail', '1') != '0', **_print_ctx(t.department))


@load_bp.route('/print/teachers')
@login_required
def print_teachers():
    """Карточки нагрузки всех преподавателей кафедры — каждая на своём листе."""
    from models import Department, LoadRow, Teacher
    user = current_user()
    all_, depts, own = L.scope(user)
    if not all_ and not depts:
        abort(403)
    f, ys, departments = _filters(user)
    f['year'] = _print_year()
    dep = db.session.get(Department, f['department_id']) if f['department_id'] else None
    rows = _src(user, f['year'], f['department_id'], f['teacher_id'])
    tids = sorted({r.teacher_id for r in rows if r.teacher_id})
    teachers = sorted(Teacher.query.filter(Teacher.id.in_(tids or [0])).all(), key=lambda x: x.name)
    cards = [_print_teacher_data(t, f['year']) for t in teachers]
    return render_template('load/print_teacher.html', year=f['year'], cards=cards, detail=request.args.get('detail', '1') != '0',
                           **_print_ctx(dep))


@load_bp.route('/print/summary')
@login_required
def print_summary():
    """Сводная нагрузка кафедры по преподавателям."""
    from models import Department, Teacher
    user = current_user()
    all_, depts, own = L.scope(user)
    if not all_ and not depts:
        abort(403)
    f, ys, departments = _filters(user)
    f['year'], f['term'] = _print_year(), _print_term()
    dep = db.session.get(Department, f['department_id']) if f['department_id'] else None
    s = L.department_summary(_src(user, f['year'], f['department_id'], term=f['term']))
    info = {t.id: t for t in Teacher.query.filter(Teacher.id.in_([r['teacher_id'] for r in s['rows'] if r['teacher_id']] or [0])).all()}
    return render_template('load/print_summary.html', year=f['year'], f=f, s=s, info=info, **_print_ctx(dep))


@load_bp.route('/print/rows')
@login_required
def print_rows():
    """Распределение нагрузки: дисциплина × группа × вид — с фильтрами страницы «Распределение»."""
    from models import Department
    user = current_user()
    all_, depts, own = L.scope(user)
    if not all_ and not depts:
        abort(403)
    f, ys, departments = _filters(user)
    f['year'], f['term'] = _print_year(), _print_term()
    dep = db.session.get(Department, f['department_id']) if f['department_id'] else None
    rows = _src(user, f['year'], f['department_id'], f['teacher_id'], f['group_id'], f['term'], f['kind'], f['vacant'])
    course = request.args.get('course', type=int)
    if course:
        rows = [r for r in rows if r.course == course]
    return render_template('load/print_rows.html', year=f['year'], f=f, rows=rows, tot=L.totals(rows), **_print_ctx(dep))


@load_bp.route('/print/settings', methods=['POST'])
@login_required
def print_settings():
    """Запомнить подписи печатных форм для всех."""
    from utils.settings import set_setting
    user = current_user()
    if not user or user.role_name not in L.EDIT_ROLES + ('department_head',):
        abort(403)
    for k, (key, default) in PRINT_KEYS.items():
        v = ' '.join((request.form.get(k) or '').split())[:200]
        try:
            set_setting(key, v, category='documents', description='Печатные формы нагрузки')
        except TypeError:
            set_setting(key, v)
    db.session.commit()
    return {'ok': True}


def init_app(app):
    app.register_blueprint(load_bp)

    @app.context_processor
    def _load_ctx():
        if 'has_load' not in g:
            from flask import session
            g.has_load = bool(session.get('user_id')) and L.has_rows()
        return {'has_load': g.has_load}
