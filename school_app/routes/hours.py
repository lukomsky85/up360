"""Табель вычитанных часов: месячный табель и выполнение нагрузки (3.2.98). Выгрузка в Excel."""
from datetime import date, timedelta
from io import BytesIO

from flask import Blueprint, abort, redirect, render_template, request, send_file, url_for

from decorators import login_required
from utils import hours as H
from utils.journal import current_user, period_range

hours_bp = Blueprint('hours', __name__, url_prefix='/hours')


@hours_bp.app_template_global('timedelta_days')
def _timedelta_days(n):
    return timedelta(days=n)
XLSX_MIME = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'


def _scope():
    user = current_user()
    if not user:
        abort(403)
    ids = H.scope_teacher_ids(user)
    if ids is not None and not ids:
        abort(403)
    picked = request.args.get('teacher_id', type=int)
    if picked and (ids is None or picked in ids):
        ids = {picked}
    return user, ids, picked


def _teacher_choices(user):
    from models import Teacher
    ids = H.scope_teacher_ids(user)
    if ids is not None and len(ids) <= 1:
        return []
    q = Teacher.query.order_by(Teacher.name)
    if ids is not None:
        q = q.filter(Teacher.id.in_(ids))
    return q.all()


def _send(wb, name):
    buf = BytesIO(); wb.save(buf)
    safe = ''.join(ch if ch.isalnum() or ch in '-_' else '_' for ch in name)[:80] + '.xlsx'
    return send_file(BytesIO(buf.getvalue()), mimetype=XLSX_MIME, as_attachment=True, download_name=safe)


@hours_bp.route('/')
@login_required
def index():
    return redirect(url_for('hours.month'))


@hours_bp.route('/month')
@login_required
def month():
    user, ids, picked = _scope()
    sheet = H.month_sheet(request.args.get('ym'), ids)
    if request.args.get('export') == 'xlsx':
        return _month_xlsx(sheet)
    first = sheet['from']
    prev_ym = f'{(first - timedelta(days=1)):%Y-%m}'
    nxt = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
    return render_template('hours/month.html', sheet=sheet, teachers=_teacher_choices(user), picked=picked,
                           prev_ym=prev_ym, next_ym=f'{nxt:%Y-%m}', is_future=nxt > date.today())


@hours_bp.route('/load')
@login_required
def load():
    user, ids, picked = _scope()
    period, label, d_from, d_to = period_range(request.args.get('period'))
    rows = H.load_status(period, d_from, d_to, ids)
    if request.args.get('export') == 'xlsx':
        return _load_xlsx(rows, label)
    return render_template('hours/load.html', rows=rows, period=period, label=label,
                           teachers=_teacher_choices(user), picked=picked, today=date.today())


def _style():
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    thin = Side(style='thin', color='CBD5E1')
    return dict(head=Font(bold=True), fill=PatternFill('solid', fgColor='E8EEF9'),
                tot=PatternFill('solid', fgColor='F1F5F9'), border=Border(left=thin, right=thin, top=thin, bottom=thin),
                center=Alignment(horizontal='center', vertical='center', wrap_text=True), Font=Font)


def _month_xlsx(sheet):
    from openpyxl import Workbook
    st = _style()
    wb = Workbook(); ws = wb.active; ws.title = 'Табель'
    ws.cell(row=1, column=1, value=f'Табель учёта вычитанных часов — {sheet["label"]}').font = st['Font'](bold=True, size=13)
    ws.cell(row=2, column=1, value='Часы — академические (одна пара = 2 часа), по занятиям в электронном журнале.')
    head = ['Преподаватель', 'Группа', 'Дисциплина'] + [str(i) for i in range(1, sheet['days'] + 1)] + ['Итого']
    r = 4
    for c, h in enumerate(head, 1):
        cell = ws.cell(row=r, column=c, value=h); cell.font = st['head']; cell.fill = st['fill']
        cell.border = st['border']; cell.alignment = st['center']
    for t in sheet['teachers']:
        for row in t['rows']:
            r += 1
            vals = [t['name'], row['group'], row['subject']] + [h or None for h in row['days']] + [row['total']]
            for c, v in enumerate(vals, 1):
                cell = ws.cell(row=r, column=c, value=v); cell.border = st['border']
                if c > 3:
                    cell.alignment = st['center']
        r += 1
        ws.cell(row=r, column=1, value=f'Итого: {t["name"]}').font = st['head']
        for c in range(1, len(head) + 1):
            ws.cell(row=r, column=c).fill = st['tot']; ws.cell(row=r, column=c).border = st['border']
        cell = ws.cell(row=r, column=len(head), value=t['total']); cell.font = st['head']; cell.alignment = st['center']
    r += 2
    ws.cell(row=r, column=1, value='Всего часов').font = st['head']
    ws.cell(row=r, column=len(head), value=sheet['total']).font = st['head']
    ws.column_dimensions['A'].width = 32; ws.column_dimensions['B'].width = 12; ws.column_dimensions['C'].width = 36
    for c in range(4, len(head)):
        ws.column_dimensions[ws.cell(row=4, column=c).column_letter].width = 4.2
    ws.column_dimensions[ws.cell(row=4, column=len(head)).column_letter].width = 8
    ws.freeze_panes = ws.cell(row=5, column=4)
    return _send(wb, f'Табель_{sheet["ym"]}')


def _load_xlsx(rows, label):
    from openpyxl import Workbook
    st = _style()
    wb = Workbook(); ws = wb.active; ws.title = 'Выполнение нагрузки'
    ws.cell(row=1, column=1, value=f'Выполнение нагрузки — {label}').font = st['Font'](bold=True, size=13)
    ws.cell(row=2, column=1, value=f'План — аудиторные часы по нагрузке; вычитано — по журналу на {date.today():%d.%m.%Y}.')
    head = ['Преподаватель', 'Группа', 'Дисциплина', 'План, ч', 'Вычитано, ч', 'Осталось, ч', 'Сверх плана, ч', '%']
    r = 4
    for c, h in enumerate(head, 1):
        cell = ws.cell(row=r, column=c, value=h); cell.font = st['head']; cell.fill = st['fill']
        cell.border = st['border']; cell.alignment = st['center']
    for t in rows:
        for row in t['rows']:
            r += 1
            vals = [t['name'], row['group'], row['subject'], row['plan'] or None, row['fact'], row['left'] or None,
                    (row['over'] or None) if not row['no_plan'] else 'нет в нагрузке', row['percent']]
            for c, v in enumerate(vals, 1):
                ws.cell(row=r, column=c, value=v).border = st['border']
        r += 1
        vals = [f'Итого: {t["name"]}', '', '', t['plan'], t['fact'], t['left'], t['over'] or None, t['percent']]
        for c, v in enumerate(vals, 1):
            cell = ws.cell(row=r, column=c, value=v); cell.font = st['head']; cell.fill = st['tot']; cell.border = st['border']
    for col, w in zip('ABCDEFGH', (32, 12, 40, 10, 12, 12, 14, 8)):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = 'D5'
    return _send(wb, f'Выполнение_нагрузки_{label}')
