"""Модуль праздников и событий."""
from flask import Blueprint, render_template, request, jsonify, redirect, url_for, flash
from datetime import date, timedelta
from extensions import db
from models import Holiday
from routes.auth import login_required

holidays_bp = Blueprint('holidays', __name__, url_prefix='/holidays')

def _require_admin():
    from routes.auth import _get_current_user
    u = _get_current_user()
    return u and u.role_name in ('admin', 'methodist')

# ── Страница календаря ─────────────────────────────────────────────────────
MONTHS = ['Январь', 'Февраль', 'Март', 'Апрель', 'Май', 'Июнь', 'Июль', 'Август', 'Сентябрь', 'Октябрь', 'Ноябрь', 'Декабрь']
MONTHS_GEN = ['января', 'февраля', 'марта', 'апреля', 'мая', 'июня', 'июля', 'августа', 'сентября', 'октября', 'ноября', 'декабря']
WD = ['пн', 'вт', 'ср', 'чт', 'пт', 'сб', 'вс']


def _range_label(h):
    """«4 ноября, ср» / «22–30 декабря» / «30 декабря – 8 января 2027»."""
    a, b = h.date_start, h.date_end_actual
    if a == b:
        return f'{a.day} {MONTHS_GEN[a.month - 1]}, {WD[a.weekday()]}'
    if a.year != b.year:
        return f'{a.day} {MONTHS_GEN[a.month - 1]} – {b.day} {MONTHS_GEN[b.month - 1]} {b.year}'
    if a.month == b.month:
        return f'{a.day}–{b.day} {MONTHS_GEN[a.month - 1]}'
    return f'{a.day} {MONTHS_GEN[a.month - 1]} – {b.day} {MONTHS_GEN[b.month - 1]}'


def _year_view(year, holidays, today):
    """12 месяцев (неделя с понедельника): у каждого дня — типы событий, нерабочий ли он, подписи."""
    import calendar as _cal
    days = {}
    for h in holidays:
        d, end = max(h.date_start, date(year, 1, 1)), min(h.date_end_actual, date(year, 12, 31))
        while d <= end:
            x = days.setdefault(d, {'types': [], 'off': False, 'titles': [], 'ids': []})
            if h.event_type not in x['types']:
                x['types'].append(h.event_type)
            x['off'] = x['off'] or bool(h.is_day_off)
            x['titles'].append(h.title)
            x['ids'].append(h.id)
            d += timedelta(days=1)
    months = []
    for m in range(1, 13):
        weeks = []
        for wk in _cal.Calendar(firstweekday=0).monthdatescalendar(year, m):
            row = []
            for d in wk:
                if d.month != m:
                    row.append(None)
                    continue
                x = days.get(d, {})
                types = x.get('types', [])
                main = 'federal' if 'federal' in types else 'vacation' if 'vacation' in types else (types[0] if types else '')
                row.append({'d': d, 'day': d.day, 'we': d.weekday() >= 5, 'today': d == today, 'off': x.get('off', False),
                            'main': main, 'dot': bool(types) and not x.get('off', False),
                            'title': '; '.join(dict.fromkeys(x.get('titles', []))), 'hid': (x.get('ids') or [None])[0]})
            weeks.append(row)
        months.append({'n': m, 'name': MONTHS[m - 1], 'weeks': weeks, 'current': today.year == year and today.month == m})
    off_workdays = sum(1 for d, x in days.items() if x['off'] and d.weekday() < 5)
    return months, off_workdays


@holidays_bp.route('/')
@login_required
def index():
    from routes.auth import _get_current_user
    today = date.today()
    year  = request.args.get('year', today.year, type=int)
    if not 2000 <= year <= 2100:
        year = today.year
    holidays = Holiday.query.filter(
        Holiday.date_start <= date(year, 12, 31),
        db.func.coalesce(Holiday.date_end, Holiday.date_start) >= date(year, 1, 1)
    ).order_by(Holiday.date_start, Holiday.title).all()
    upcoming = Holiday.query.filter(
        db.func.coalesce(Holiday.date_end, Holiday.date_start) >= today
    ).order_by(Holiday.date_start).limit(5).all()
    months, off_workdays = _year_view(year, holidays, today)
    groups = []
    for h in holidays:
        m = h.date_start.month if h.date_start.year == year else 1
        if not groups or groups[-1]['n'] != m:
            groups.append({'n': m, 'name': MONTHS[m - 1], 'items': []})
        groups[-1]['items'].append({'h': h, 'label': _range_label(h),
                                    'past': h.date_end_actual < today, 'now': h.date_start <= today <= h.date_end_actual})
    counts = {}
    for h in holidays:
        k = h.event_type if h.event_type in Holiday.TYPES else 'other'
        counts[k] = counts.get(k, 0) + 1
    u = _get_current_user()
    return render_template('holidays/index.html',
        holidays=holidays, year=year, today=today, upcoming=upcoming, months=months, groups=groups,
        off_workdays=off_workdays, counts=counts, types=Holiday.TYPES, weekdays=WD,
        can_edit=bool(u and u.role_name in ('admin', 'methodist')))

# ── API: события для календаря (FullCalendar) ─────────────────────────────
@holidays_bp.route('/api/events')
@login_required
def api_events():
    start = request.args.get('start', '')
    end   = request.args.get('end', '')
    q = Holiday.query
    if start:
        q = q.filter(Holiday.date_start >= start[:10])
    if end:
        q = q.filter(Holiday.date_start <= end[:10])
    return jsonify([h.to_dict() for h in q.all()])

# ── Admin: создать событие ────────────────────────────────────────────────
@holidays_bp.route('/admin/create', methods=['GET', 'POST'])
def admin_create():
    if not _require_admin():
        return redirect(url_for('holidays.index'))
    if request.method == 'POST':
        try:
            date_start = date.fromisoformat(request.form['date_start'])
            date_end_s = request.form.get('date_end', '').strip()
            date_end   = date.fromisoformat(date_end_s) if date_end_s else None
            h = Holiday(
                title       = request.form['title'].strip(),
                date_start  = date_start,
                date_end    = date_end,
                event_type  = request.form.get('event_type', 'other'),
                description = request.form.get('description', '').strip(),
                is_day_off  = bool(request.form.get('is_day_off')),
                created_by  = request.form.get('created_by', ''),
            )
            db.session.add(h)
            db.session.commit()
            flash('Событие добавлено', 'success')
            return redirect(url_for('holidays.index', year=date_start.year))
        except Exception as e:
            flash(f'Ошибка: {e}', 'danger')
    return render_template('holidays/form.html', holiday=None, action='create')

# ── Admin: редактировать ──────────────────────────────────────────────────
@holidays_bp.route('/admin/<int:hid>/edit', methods=['GET', 'POST'])
def admin_edit(hid):
    if not _require_admin():
        return redirect(url_for('holidays.index'))
    h = Holiday.query.get_or_404(hid)
    if request.method == 'POST':
        try:
            h.title       = request.form['title'].strip()
            h.date_start  = date.fromisoformat(request.form['date_start'])
            date_end_s    = request.form.get('date_end', '').strip()
            h.date_end    = date.fromisoformat(date_end_s) if date_end_s else None
            h.event_type  = request.form.get('event_type', 'other')
            h.description = request.form.get('description', '').strip()
            h.is_day_off  = bool(request.form.get('is_day_off'))
            db.session.commit()
            flash('Событие сохранено', 'success')
            return redirect(url_for('holidays.index', year=h.date_start.year))
        except Exception as e:
            flash(f'Ошибка: {e}', 'danger')
    return render_template('holidays/form.html', holiday=h, action='edit')

# ── Admin: удалить ────────────────────────────────────────────────────────
@holidays_bp.route('/admin/<int:hid>/delete', methods=['POST'])
def admin_delete(hid):
    if not _require_admin():
        return jsonify({'ok': False}), 403
    h = Holiday.query.get_or_404(hid)
    y, title = h.date_start.year, h.title
    db.session.delete(h)
    db.session.commit()
    flash(f'Событие «{title}» удалено', 'success')
    return redirect(url_for('holidays.index', year=y))

# ── Admin: предзаполнить российскими праздниками ──────────────────────────
@holidays_bp.route('/admin/seed', methods=['POST'])
def admin_seed():
    if not _require_admin():
        return jsonify({'ok': False}), 403
    year = request.form.get('year', date.today().year, type=int)
    n = _seed_russian_holidays(year)
    flash(f'Праздники {year} года добавлены: {n}. Переносы выходных по постановлению Правительства, каникулы и сессии '
          f'добавьте сами — они у каждого свои', 'success' if n else 'info')
    return redirect(url_for('holidays.index', year=year))

def _seed_russian_holidays(year: int):
    """Праздничные дни по ст. 112 ТК РФ и День знаний. Возвращает, сколько добавлено (уже внесённые не дублирует)."""
    existing = {h.title + str(h.date_start) for h in
                Holiday.query.filter(db.func.strftime('%Y', Holiday.date_start) == str(year)).all()}

    federal = [
        (f'{year}-01-01', f'{year}-01-08', 'Новогодние праздники и Рождество', True),
        (f'{year}-02-23', None,             'День защитника Отечества', True),
        (f'{year}-03-08', None,             'Международный женский день', True),
        (f'{year}-05-01', None,             'Праздник Весны и Труда', True),
        (f'{year}-05-09', None,             'День Победы', True),
        (f'{year}-06-12', None,             'День России', True),
        (f'{year}-11-04', None,             'День народного единства', True),
    ]

    # Каникулы и сессии у каждого колледжа и вуза свои — их не подставляем: нерабочие дни выпадают из КТП
    # и расписания по датам, а школьные «осенние каникулы» в колледже — учебные дни.
    vacations = []

    school_events = [
        (f'{year}-09-01', None, 'День знаний'),
    ]

    for ds, de, title, *rest in federal:
        key = title + ds
        if key not in existing:
            db.session.add(Holiday(
                title=title, date_start=date.fromisoformat(ds),
                date_end=date.fromisoformat(de) if de else None,
                event_type='federal', is_day_off=True))

    for ds, de, title in vacations:
        key = title + ds
        if key not in existing:
            db.session.add(Holiday(
                title=title, date_start=date.fromisoformat(ds),
                date_end=date.fromisoformat(de),
                event_type='vacation', is_day_off=True))

    for ds, de, title in school_events:
        key = title + ds
        if key not in existing:
            db.session.add(Holiday(
                title=title, date_start=date.fromisoformat(ds),
                date_end=date.fromisoformat(de) if de else None,
                event_type='school', is_day_off=False))

    added = len([o for o in db.session.new if isinstance(o, Holiday)])
    db.session.commit()
    return added
