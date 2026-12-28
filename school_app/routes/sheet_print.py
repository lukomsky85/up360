"""Печатная форма ведомости (3.7.44): отдельная страница A4 без меню, плашек и адреса страницы.

Как бумажная ведомость: шапка организации, реквизиты, таблица «оценка цифрой и прописью, подпись экзаменатора»,
итоги (явились, не явились, по оценкам, средний балл), подписи. Можно распечатать пустой бланк — с составом
группы, но без оценок, чтобы заполнить от руки."""
from flask import Blueprint, abort, render_template, request, session

sheet_print_bp = Blueprint('sheet_print', __name__)

WORD = {'5': 'отлично', '4': 'хорошо', '3': 'удовлетворительно', '2': 'неудовлетворительно', 'зачет': 'зачтено',
        'незачет': 'не зачтено', 'н/я': 'не явился', 'недоп': 'не допущен', 'не изуч': 'не изучал'}
VIEW_ALL = ('admin', 'dean', 'methodist', 'dispatcher')


def _allowed(user, sheet):
    if user is None:
        return False
    role = user.role_name
    if role in VIEW_ALL:
        return True
    if user.teacher_id and sheet.teacher_id == user.teacher_id:
        return True
    if role == 'department_head' and user.teacher_id:
        from models import Teacher
        me = Teacher.query.get(user.teacher_id)
        t = sheet.teacher
        return bool(me and t and me.department_id and t.department_id == me.department_id)
    if role == 'curator' and sheet.group is not None and user.teacher_id and sheet.group.curator_id == user.teacher_id:
        return True
    return False


def short_name(name):
    p = (name or '').split()
    if not p or name == 'Преподаватель не указан':
        return ''
    return p[0] + (' ' + ' '.join(x[0] + '.' for x in p[1:3] if x) if len(p) > 1 else '')


@sheet_print_bp.route('/gradesheet/<int:id>/print')
def print_sheet(id):
    from models import GradeSheet, User
    from utils import sheet_view as sv
    uid = session.get('user_id')
    user = User.query.get(uid) if uid else None
    if user is None:
        abort(401)
    sheet = GradeSheet.query.get_or_404(id)
    if not _allowed(user, sheet):
        abort(403)
    v = sv.build(sheet)
    blank = request.args.get('blank') == '1'
    exam_like = sheet.exam_type not in ('Зачет', 'Практика') or any(sv._canon(r['final']) in ('5', '4', '3', '2') for r in v['rows'])
    zachet = not exam_like
    rows = []
    for r in v['rows']:
        c = sv._canon(r['final']) if r['final'] and not blank else ''
        rows.append({'name': r['student'].full_name, 'book': r['record_book'], 'note': r['note'],
                     'digit': c if c in ('5', '4', '3', '2') else '', 'word': WORD.get(c, r['final'] or '') if c else '',
                     'date': r['final_date'] if c else None, 'topic': r['topic'],
                     'retake': bool(r['retakes']) and not blank, 'code': c})
    cnt = {k: sum(1 for x in rows if x['code'] == k) for k in WORD}
    came = sum(cnt[k] for k in ('5', '4', '3', '2', 'зачет', 'незачет'))
    try:
        from utils.branches import doc_org
        D = doc_org(sheet.group)
    except Exception:
        D = {'org': '', 'branch': '', 'head': '', 'head_position': ''}
    try:
        from utils.terminology import get_term
        T = get_term()
    except Exception:
        T = {}
    dates = sorted({x['date'] for x in rows if x['date']})
    exam_date = sheet.exam_date or (dates[-1] if dates and len(dates) == 1 else None)
    return render_template('gradesheets/print.html', gs=sheet, v=v, rows=rows, cnt=cnt, came=came, blank=blank,
                           zachet=zachet, D=D, dean_role=(T.get('dean_role') if isinstance(T, dict) else None) or 'Декан',
                           teacher_short=short_name(sheet.teacher.name if sheet.teacher else ''),
                           exam_date=exam_date, has_topic=v['has_topic'], title=v['title'],
                           fac_label=(T.get('faculty') if isinstance(T, dict) else None) or 'Факультет')
