"""Библиотека и РПД (3.7.45): настройки ИРБИС, загрузка каталога, подбор литературы, обеспеченность, отчёт."""
import io

from flask import Blueprint, Response, abort, flash, jsonify, redirect, render_template, request, session, url_for

from decorators import login_required
from extensions import db

library_bp = Blueprint('library', __name__, url_prefix='/library')
ADMIN = ('admin', 'methodist')
REPORT = ('admin', 'methodist', 'dean', 'department_head')
MAX_FILE = 200 * 1024 * 1024


def _user():
    from models import User
    return User.query.get(session.get('user_id'))


def _need(roles):
    u = _user()
    if not u or u.role_name not in roles:
        abort(403)
    return u


def _log(action, details):
    try:
        from models import SystemLog
        db.session.add(SystemLog(user_id=session.get('user_id'), action=action, resource_type='library',
                                 details=details[:500], ip_address=request.remote_addr))
        db.session.commit()
    except Exception:
        db.session.rollback()


def _save(f):
    """Сохранить настройки из формы (и для кнопки «Проверить связь» — чтобы проверялось то, что введено)."""
    from utils.settings import set_setting
    for k in ('irbis_host', 'irbis_port', 'irbis_user', 'irbis_db'):
        set_setting(k, (f.get(k) or '').strip()[:200], category='library')
    if (f.get('irbis_password') or '') != '':
        set_setting('irbis_password', f.get('irbis_password'), category='library')
    if f.get('irbis_password_clear') == '1':
        set_setting('irbis_password', '', category='library')
    for k, lo, hi in (('library_norm', 0.05, 5), ('library_years', 1, 30)):
        try:
            v = float((f.get(k) or '').replace(',', '.'))
            if lo <= v <= hi:
                set_setting(k, str(int(v) if k == 'library_years' else v), category='library')
        except ValueError:
            pass
    db.session.commit()


@library_bp.route('/', methods=['GET', 'POST'])
@login_required
def settings():
    from utils import library as LB
    from utils.settings import set_setting
    _need(ADMIN)
    LB.ensure()
    if request.method == 'POST':
        _save(request.form)
        _log('library_settings', 'Настройки библиотеки (ИРБИС) изменены')
        flash('Настройки сохранены', 'success')
        return redirect(url_for('library.settings'))
    S = LB.settings()
    n, last = LB.count()
    by_src = dict(db.session.execute(db.text('SELECT source, COUNT(*) FROM library_books GROUP BY source')).fetchall())
    return render_template('library/settings.html', S=S, n=n or 0, last=last, by_src=by_src, has_pwd=bool(S['password']))


@library_bp.route('/test', methods=['POST'])
@login_required
def test():
    from utils import library as LB
    _need(ADMIN)
    if 'irbis_host' in request.form:
        _save(request.form)
    S = LB.settings()
    if not S['host']:
        flash('Укажите адрес сервера ИРБИС64', 'warning')
        return redirect(url_for('library.settings'))
    try:
        found = LB.test_connection(S)
        flash(f'Связь с ИРБИС есть: база {S["db"]}, записей по пробному запросу — {found}. '
              f'Теперь книги можно искать прямо из РПД.', 'success')
    except LB.IrbisError as e:
        flash(f'Нет связи с ИРБИС: {e}. Если Учебный План в облаке, а ИРБИС в сети колледжа — библиотеке нужно открыть '
              f'доступ к порту {S["port"]} для адреса нашего сервера, или загружайте каталог файлом.', 'danger')
    return redirect(url_for('library.settings'))


@library_bp.route('/import', methods=['POST'])
@login_required
def import_file():
    from utils import library as LB
    _need(ADMIN)
    fs = request.files.get('file')
    if not fs or not fs.filename:
        flash('Выберите файл выгрузки каталога', 'warning')
        return redirect(url_for('library.settings'))
    data = fs.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        flash('Файл больше 200 МБ — выгрузите каталог частями', 'warning')
        return redirect(url_for('library.settings'))
    ok, bad = LB.import_file(data, fs.filename)
    _log('library_import', f'Каталог библиотеки из файла {fs.filename}: {ok} книг')
    if ok:
        flash(f'Загружено книг: {ok}' + (f', пропущено записей без заглавия: {bad}' if bad else ''), 'success')
    else:
        flash('В файле не нашлось книг. Нужна выгрузка из ИРБИС в формате ISO 2709 (RUSMARC) или текстовом формате ИРБИС.', 'danger')
    return redirect(url_for('library.settings'))


@library_bp.route('/refresh', methods=['POST'])
@login_required
def refresh():
    """Обновить экземпляры из ИРБИС у книг, которые есть в РПД."""
    from models import Rpd
    from utils import library as LB
    _need(ADMIN)
    ids = set()
    for r in Rpd.query.filter(Rpd.lit.isnot(None)).all():
        for k in ('main', 'extra', 'method'):
            for it in (r.j('lit', {}) or {}).get(k) or []:
                b = LB.match(it.get('text'))
                if b and b['source'] == 'irbis':
                    ids.add(b['id'])
    try:
        n = LB.refresh_irbis(sorted(ids))
        flash(f'Обновлено из ИРБИС: {n} книг из РПД', 'success')
    except LB.IrbisError as e:
        flash(f'Нет связи с ИРБИС: {e}', 'danger')
    return redirect(url_for('library.settings'))


def _book_json(b, S, students=0):
    from datetime import date
    old = bool(b.get('year') and b['year'] < date.today().year - S['years'])
    return {'id': b['id'], 'gost': b['gost'], 'title': b['title'], 'authors': b['authors'], 'year': b['year'], 'copies': b['copies'],
            'url': b['url'], 'electronic': b['electronic'], 'old': old,
            'ratio': round(b['copies'] / students, 2) if students and not b['electronic'] else None}


@library_bp.route('/api/search')
@login_required
def api_search():
    from utils import library as LB
    if not _user():
        abort(403)
    q = (request.args.get('q') or '').strip()[:200]
    students = request.args.get('n', type=int) or 0
    S = LB.settings()
    out, found, err, source = [], 0, None, 'catalog'
    if len(q) < 2:
        return jsonify({'books': [], 'found': 0, 'source': source})
    if S['host']:
        try:
            out, found = LB.search_irbis(q)
            source = 'irbis'
        except LB.IrbisError as e:
            err = f'ИРБИС не ответил ({e}) — показаны книги из загруженного каталога'
    if not out:
        out = LB.search_local(q)
        found = len(out)
        source = 'catalog' if source != 'irbis' or err else source
    return jsonify({'books': [_book_json(b, S, students) for b in out if b], 'found': found, 'source': source, 'error': err})


@library_bp.route('/api/rpd/<int:rid>')
@login_required
def api_rpd(rid):
    from models import Rpd
    from utils import library as LB
    from utils.rpd import Access
    acc = Access(_user())
    r = Rpd.query.get_or_404(rid)
    if not acc.can_view(r):
        abort(403)
    c = LB.check_rpd(r)
    for rows in c['lists'].values():
        for x in rows:
            x['book'] = {'id': x['book']['id'], 'copies': x['book']['copies'], 'year': x['book']['year'],
                         'source': x['book']['source']} if x['book'] else None
    return jsonify(c)


def _report_rows(year=None, dep=None):
    from models import Rpd
    from utils import library as LB
    S = LB.settings()
    q = Rpd.query.filter(db.or_(Rpd.archived.is_(False), Rpd.archived.is_(None)))
    if year:
        q = q.filter(Rpd.academic_year == year)
    if dep:
        q = q.filter(Rpd.department_id == dep)
    rows, demand = [], {}
    for r in q.order_by(Rpd.title).all():
        c = LB.check_rpd(r, S)
        main = c['lists'].get('main', [])
        ratios = [x['ratio'] for x in main if x['ratio'] is not None]
        rows.append({'r': r, 'c': c, 'n_main': len(main), 'n_all': sum(len(v) for v in c['lists'].values()),
                     'min_ratio': min(ratios) if ratios else None, 'el': sum(1 for x in main if x['electronic'])})
        for x in main:
            b = x['book']
            if b and not x['electronic']:
                d = demand.setdefault(b['id'], {'b': b, 'students': 0, 'rpd': []})
                d['students'] += c['students'] or 0
                d['rpd'].append(r.title)
    buy = []
    for d in demand.values():
        need = int(-(-d['students'] * S['norm'] // 1))           # округление вверх
        if d['b']['copies'] < need:
            buy.append({**d, 'need': need, 'deficit': need - d['b']['copies']})
    buy.sort(key=lambda x: -x['deficit'])
    return rows, buy, S


@library_bp.route('/report')
@login_required
def report():
    from models import Department, Rpd
    _need(REPORT)
    year = request.args.get('year') or None
    dep = request.args.get('dep', type=int)
    only = request.args.get('only') or ''
    rows, buy, S = _report_rows(year, dep)
    if only == 'bad':
        rows = [x for x in rows if not x['c']['ok']]
    years = [y for (y,) in db.session.query(Rpd.academic_year).filter(Rpd.academic_year.isnot(None)).distinct().order_by(Rpd.academic_year.desc())]
    tot = {'rpd': len(rows), 'ok': sum(1 for x in rows if x['c']['ok']), 'empty': sum(1 for x in rows if not x['n_main']),
           'short': sum(1 for x in rows if x['c']['flags']['short']), 'old': sum(1 for x in rows if x['c']['flags']['old']),
           'missing': sum(1 for x in rows if x['c']['flags']['missing'])}
    return render_template('library/report.html', rows=rows, buy=buy[:100], S=S, tot=tot, year=year, dep=dep, only=only,
                           years=years, deps=Department.query.order_by(Department.name).all())


@library_bp.route('/report.xlsx')
@login_required
def report_xlsx():
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    _need(REPORT)
    rows, buy, S = _report_rows(request.args.get('year') or None, request.args.get('dep', type=int))
    wb = Workbook()
    ws = wb.active
    ws.title = 'Обеспеченность'
    head = ['Дисциплина', 'Индекс', 'Учебный год', 'Студентов', 'Основная литература', 'Электронных', 'Мин. экз. на студента',
            'Не хватает экз.', f'Старше {S["years"]} лет', 'Нет в библиотеке', 'Итог']
    ws.append(head)
    for x in rows:
        c = x['c']
        ws.append([x['r'].title, x['r'].code or '', x['r'].academic_year or '', c['students'], x['n_main'], x['el'],
                   x['min_ratio'], c['flags']['short'], c['flags']['old'], c['flags']['missing'],
                   'обеспечена' if c['ok'] else ('нет основной литературы' if not x['n_main'] else 'есть замечания')])
    ws2 = wb.create_sheet('Что докупить')
    ws2.append(['Издание', 'Год', 'Есть экз.', 'Нужно экз.', 'Не хватает', 'Студентов', 'РПД'])
    for d in buy:
        ws2.append([d['b']['gost'], d['b']['year'], d['b']['copies'], d['need'], d['deficit'], d['students'], '; '.join(sorted(set(d['rpd'])))])
    ws3 = wb.create_sheet('Литература РПД')
    ws3.append(['Дисциплина', 'Раздел', 'Издание', 'Год', 'Экз.', 'Экз. на студента', 'Электронное', 'Замечания'])
    names = {'main': 'основная', 'extra': 'дополнительная', 'method': 'методическая'}
    marks = {'missing': 'нет в библиотеке', 'old': 'старше нормы', 'short': 'не хватает экземпляров'}
    for x in rows:
        for k, items in x['c']['lists'].items():
            for it in items:
                ws3.append([x['r'].title, names[k], it['text'], it['year'], it['copies'], it['ratio'],
                            'да' if it['electronic'] else '', ', '.join(marks[s] for s in it['st'])])
    for w in (ws, ws2, ws3):
        for cell in w[1]:
            cell.font = Font(bold=True)
            cell.fill = PatternFill('solid', fgColor='E2E8F0')
            cell.alignment = Alignment(wrap_text=True, vertical='center')
        w.freeze_panes = 'A2'
        for i, col in enumerate(w.columns, 1):
            width = max((len(str(c.value or '')) for c in list(col)[:300]), default=8)
            w.column_dimensions[get_column_letter(i)].width = min(max(width + 2, 9), 70)
    buf = io.BytesIO()
    wb.save(buf)
    from urllib.parse import quote
    return Response(buf.getvalue(), mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                    headers={'Content-Disposition': "attachment; filename=library.xlsx; filename*=UTF-8''"
                             + quote('книгообеспеченность_РПД.xlsx')})
