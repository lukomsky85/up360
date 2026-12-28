"""Расписание 3.7.42: ограничения преподавателей, вычитка часов, печать и Excel.

Ограничения (teacher_limits): методический день, дни работы (совместители), пары, которые не ставить
(например, первую), максимум пар в день. Автосоставление их соблюдает, при ручной постановке — предупреждение
(можно поставить «всё равно»), в списке конфликтов — отдельной строкой.

Вычитка: по каждой дисциплине группы — часы по плану (нагрузка), в расписании по датам, проведено (прошедшие
занятия без отменённых). Если расписание на даты ещё не разложено — прогноз по шаблону недели.
"""
import json
from collections import defaultdict
from datetime import date, timedelta

from extensions import db

DAY_SHORT = {1: 'пн', 2: 'вт', 3: 'ср', 4: 'чт', 5: 'пт', 6: 'сб'}
TOL = 2.0          # расхождение до одной пары (2 ч) — не предупреждаем

_ready = False


def ensure():
    global _ready
    if _ready:
        return
    from sqlalchemy import inspect
    if 'teacher_limits' not in inspect(db.engine).get_table_names():
        with db.engine.begin() as c:                       # отдельное соединение: не задевает текущую транзакцию
            c.execute(db.text(
                'CREATE TABLE IF NOT EXISTS teacher_limits (id INTEGER PRIMARY KEY, teacher_id INTEGER NOT NULL UNIQUE, '
                'method_day INTEGER, work_days VARCHAR(20), no_pairs VARCHAR(30), max_day INTEGER, note VARCHAR(200), '
                'updated_at DATETIME, updated_by INTEGER)'))
    _ready = True


def _ints(s, lo=1, hi=12):
    out = set()
    for x in str(s or '').replace(';', ',').split(','):
        x = x.strip()
        if x.isdigit() and lo <= int(x) <= hi:
            out.add(int(x))
    return out


def limits():
    """{teacher_id: {'method_day', 'days' (разрешённые дни или пусто — любые), 'no_pairs', 'max_day', 'note'}}."""
    try:
        from flask import g
        if hasattr(g, '_tlimits'):
            return g._tlimits
    except Exception:
        g = None
    ensure()
    out = {}
    for tid, md, wd, nop, mx, note in db.session.execute(db.text(
            'SELECT teacher_id, method_day, work_days, no_pairs, max_day, note FROM teacher_limits')).fetchall():
        L = {'method_day': md if md in DAY_SHORT else None, 'days': _ints(wd, 1, 6), 'no_pairs': _ints(nop),
             'max_day': mx if mx and mx > 0 else None, 'note': note or ''}
        if L['method_day'] or L['days'] or L['no_pairs'] or L['max_day'] or L['note']:
            out[tid] = L
    if g is not None:
        g._tlimits = out
    return out


def forget():
    try:
        from flask import g
        g.pop('_tlimits', None)
    except Exception:
        pass


def save(tid, method_day=None, days=(), no_pairs=(), max_day=None, note='', user_id=None):
    from datetime import datetime
    ensure()
    md = method_day if method_day in DAY_SHORT else None
    days = sorted(d for d in set(days) if d in DAY_SHORT)
    if len(days) == 6:
        days = []                                       # все дни — то же, что «любые»
    nop = sorted(p for p in set(no_pairs) if 1 <= p <= 12)
    mx = max_day if max_day and 1 <= max_day <= 8 else None
    note = ' '.join((note or '').split())[:200]
    empty = not (md or days or nop or mx or note)
    if empty:
        db.session.execute(db.text('DELETE FROM teacher_limits WHERE teacher_id=:t'), {'t': tid})
    else:
        p = {'t': tid, 'md': md, 'wd': ','.join(map(str, days)), 'np': ','.join(map(str, nop)), 'mx': mx, 'n': note,
             'at': datetime.utcnow(), 'by': user_id}
        if db.session.execute(db.text('SELECT 1 FROM teacher_limits WHERE teacher_id=:t'), {'t': tid}).first():
            db.session.execute(db.text('UPDATE teacher_limits SET method_day=:md, work_days=:wd, no_pairs=:np, max_day=:mx, '
                                       'note=:n, updated_at=:at, updated_by=:by WHERE teacher_id=:t'), p)
        else:
            db.session.execute(db.text('INSERT INTO teacher_limits (teacher_id, method_day, work_days, no_pairs, max_day, note, '
                                       'updated_at, updated_by) VALUES (:t, :md, :wd, :np, :mx, :n, :at, :by)'), p)
    forget()
    return not empty


def reason(L, day, pair):
    """Почему преподавателю нельзя в эту клетку (без учёта «пар в день») — текст или None."""
    if not L:
        return None
    if L['method_day'] and day == L['method_day']:
        return 'методический день'
    if L['days'] and day not in L['days']:
        return 'не его день (работает: ' + ', '.join(DAY_SHORT[d] for d in sorted(L['days'])) + ')'
    if pair in L['no_pairs']:
        return f'просил не ставить {pair} пару'
    return None


def describe(L):
    if not L:
        return ''
    parts = []
    if L['method_day']:
        parts.append('методдень ' + DAY_SHORT[L['method_day']])
    if L['days']:
        parts.append('только ' + ', '.join(DAY_SHORT[d] for d in sorted(L['days'])))
    if L['no_pairs']:
        parts.append('не ' + ', '.join(str(p) for p in sorted(L['no_pairs'])) + ' пара')
    if L['max_day']:
        parts.append(f'до {L["max_day"]} пар в день')
    if L['note']:
        parts.append(L['note'])
    return ' · '.join(parts)


def violations(year, term):
    """Пары шаблона, нарушающие ограничения: ({id пары: [текст]}, [строки для списка])."""
    from utils import schedule as S
    lim = limits()
    if not lim:
        return {}, []
    marks, items, per_day = defaultdict(list), [], defaultdict(set)
    rows = [s for s in S.slots(year, term) if s.teacher_id in lim]
    for s in rows:
        per_day[(s.teacher_id, s.day)].add((s.pair, s.week_type, s.stream or f'#{s.id}'))
    seen = set()
    for s in sorted(rows, key=lambda x: (x.day, x.pair)):
        L = lim[s.teacher_id]
        why = reason(L, s.day, s.pair)
        if not why and L['max_day']:
            n = len({p for p, _w, _k in per_day[(s.teacher_id, s.day)]})
            if n > L['max_day']:
                why = f'{n} пар в {DAY_SHORT[s.day]}, просил не больше {L["max_day"]}'
        if not why:
            continue
        text = f'{s.teacher.name}: {why}'
        marks[s.id].append(text)
        key = (s.day, s.pair if 'пар в' not in why else 0, text)
        if key in seen:
            continue
        seen.add(key)
        items.append({'kind': 'limit', 'text': text, 'day': s.day, 'pair': s.pair, 'groups': [(s.group_id, s.group.name)]})
    return marks, items


# ── вычитка ─────────────────────────────────────────────────────────────────

def _plan_rows(year, term, only, norm):
    """План часов: нагрузка (ММИС) за учебный год, а если её нет — «Распределение нагрузки» (аудиторные часы)."""
    from models import LoadRow
    from utils import schedule as S
    from utils.load import term_of
    rows = {}

    def add(gid, title, kind, hours, teacher, sub=None):
        key = (gid, norm(title), kind)
        it = rows.setdefault(key, {'title': S.clean_title(title), 'kind': kind, 'teachers': set(), 'plan': 0.0,
                                   'tmpl': 0.0, 'sched': 0, 'held': 0, 'subgroups': set()})
        it['plan'] += hours or 0
        if sub:
            it['subgroups'].add(sub)
        if teacher:
            it['teachers'].add(teacher)

    q = LoadRow.query.filter(LoadRow.academic_year == year, LoadRow.group_id.isnot(None), LoadRow.kind.in_(S.KINDS))
    if only:
        q = q.filter(LoadRow.group_id.in_(list(only)))
    lr = q.all()
    for r in lr:
        t = term_of(r.semester)
        if t and t != term:
            continue
        add(r.group_id, r.title, r.kind, r.hours, r.teacher.name if r.teacher else (r.teacher_name or ''), r.subgroup)
    if lr or LoadRow.query.filter(LoadRow.academic_year == year).first():
        return rows, 'load'
    try:
        from models import Workload
        from routes.load import _wk_kind, _wk_sem
    except Exception:
        return rows, 'load'
    qw = Workload.query.filter(Workload.group_id.isnot(None), Workload.auditory_hours > 0)
    if only:
        qw = qw.filter(Workload.group_id.in_(list(only)))
    for w in qw.all():
        t = term_of(_wk_sem(w))
        if t and t != term:
            continue
        add(w.group_id, w.subject.title if w.subject else '', _wk_kind(w), w.auditory_hours,
            w.teacher.name if w.teacher else '')
    return rows, 'workload'


def _same_term(e, year, term):
    y = (e.academic_year or '').replace('/', '-')
    if y and y != year:
        return False
    sem = (e.semester or '').strip().lower()
    if not sem:
        return True
    return sem.startswith('осен') if term == 'autumn' else sem.startswith('весн')


def hours_check(year, term, group_ids=None, weeks=None, today=None):
    """{group_id: {'laid': bool, 'basis': dates|recurring|template, 'rows': [...]}}.
    row: {title, kind, teachers, plan, tmpl, sched, held, forecast, diff, state: ok|less|more|none|extra}.
    Что считается расписанием группы: занятия по датам; если их нет — повторяющееся расписание (каждую неделю
    по дням, без праздников и каникул); если нет и его — шаблон недели × число недель."""
    from models import ScheduleSlot, Substitution, TimetableEntry
    from utils import schedule as S
    today = today or date.today()
    d_from, d_to = S.term_dates(year, term)
    weeks = weeks or (S.weeks_in(d_from, d_to) - 1)
    only = set(group_ids) if group_ids else None
    norm = lambda t: S.clean_title(t or '').lower().strip()
    rows, source = _plan_rows(year, term, only, norm)
    kinds_of = defaultdict(set)
    for (g, t, k) in rows:
        kinds_of[(g, t)].add(k)

    def kind_for(gid, t, k):
        """Вид занятия в расписании → вид строки плана (в плане часто «теория», в расписании «практика»)."""
        if (gid, t, k) in rows:
            return k
        ks = kinds_of.get((gid, t), set())
        if len(ks) == 1:
            return next(iter(ks))
        return 'Ауд' if 'Ауд' in ks else (k or '')

    # шаблон недели
    qs = ScheduleSlot.query.filter_by(academic_year=year, term=term)
    if only:
        qs = qs.filter(ScheduleSlot.group_id.in_(list(only)))
    tmpl = defaultdict(float)
    for sl in qs.all():
        t = norm(sl.subject.title if sl.subject else '')
        tmpl[(sl.group_id, t, kind_for(sl.group_id, t, sl.kind))] += S.per_week(sl.week_type)
    cancel = set()
    try:
        for c in Substitution.query.filter(Substitution.kind == 'cancel', Substitution.date >= d_from, Substitution.date <= d_to).all():
            cancel.add((c.group_id, c.date, c.lesson_number))
    except Exception:
        pass
    sched, held = defaultdict(int), defaultdict(int)
    basis = {}

    def count(gid, t, k, d, num, seen):
        cell = (gid, d, num, t, k)
        if cell in seen:                           # подгруппы в одно время — одна пара по часам группы
            return
        seen.add(cell)
        if (gid, d, num) in cancel:
            return
        sched[(gid, t, k)] += 1
        if d < today:
            held[(gid, t, k)] += 1

    # по датам
    qd = TimetableEntry.query.filter(TimetableEntry.is_recurring.is_(False), TimetableEntry.lesson_date >= d_from,
                                     TimetableEntry.lesson_date <= d_to)
    if only:
        qd = qd.filter(TimetableEntry.group_id.in_(list(only)))
    seen = set()
    for e in qd.all():
        basis[e.group_id] = 'dates'
        t = norm(e.subject.title if e.subject else '')
        count(e.group_id, t, kind_for(e.group_id, t, S.kind_of_entry(e)), e.lesson_date, e.lesson_number, seen)
    # повторяющееся расписание (каждую неделю) — у групп без занятий по датам
    qr = TimetableEntry.query.filter(TimetableEntry.is_recurring.is_(True), TimetableEntry.group_id.isnot(None))
    if only:
        qr = qr.filter(TimetableEntry.group_id.in_(list(only)))
    rec = [e for e in qr.all() if e.group_id not in basis and e.day_of_week and _same_term(e, year, term)]
    if rec:
        off = S.days_off(d_from, d_to)
        by_dow = defaultdict(list)
        for e in rec:
            basis[e.group_id] = 'recurring'
            by_dow[e.day_of_week].append(e)
        d, seen = d_from, set()
        while d <= d_to:
            if d not in off:
                odd = None
                for e in by_dow.get(d.isoweekday(), ()):
                    wt = e.week_type or 'both'
                    if wt != 'both':
                        odd = S.is_odd(d) if odd is None else odd
                        if (wt == 'odd') != odd:
                            continue
                    t = norm(e.subject.title if e.subject else '')
                    count(e.group_id, t, kind_for(e.group_id, t, S.kind_of_entry(e)), d, e.lesson_number, seen)
            d += timedelta(days=1)
    for key in set(sched) - set(rows):
        if only is None or key[0] in only:
            rows[key] = {'title': key[1][:1].upper() + key[1][1:], 'kind': key[2] or '—', 'teachers': set(), 'plan': 0.0,
                         'tmpl': 0.0, 'sched': 0, 'held': 0, 'subgroups': set()}
    out = defaultdict(lambda: {'laid': False, 'basis': 'template', 'rows': []})
    for key, it in rows.items():
        g = key[0]
        it['tmpl'] = round(tmpl.get(key, 0.0) * weeks * S.PAIR_HOURS, 1)
        it['sched'] = sched.get(key, 0) * S.PAIR_HOURS
        it['held'] = held.get(key, 0) * S.PAIR_HOURS
        b = basis.get(g, 'template')
        it['forecast'] = it['tmpl'] if b == 'template' else it['sched']
        it['basis'] = b
        it['diff'] = round(it['forecast'] - it['plan'], 1)
        if not it['plan']:
            it['state'] = 'extra'
        elif not it['forecast']:
            it['state'] = 'none'
        elif abs(it['diff']) <= TOL:
            it['state'] = 'ok'
        else:
            it['state'] = 'less' if it['diff'] < 0 else 'more'
        it['teachers'] = ', '.join(sorted(it['teachers']))
        it['subgroups'] = len(it['subgroups'])
        out[g]['laid'] = b != 'template'
        out[g]['basis'] = b
        out[g]['rows'].append(it)
    order = {'none': 0, 'less': 1, 'more': 2, 'extra': 3, 'ok': 4}
    for v in out.values():
        v['rows'].sort(key=lambda x: (order[x['state']], x['title'].lower(), x['kind']))
        v['source'] = source
    return dict(out)


def for_items(items, check):
    """Подписать вычитку к пунктам нагрузки на странице составления (ключ — дисциплина и вид)."""
    from utils import schedule as S
    by = {(r['title'].lower(), r['kind']): r for r in (check or {}).get('rows', [])}
    for it in items:
        it['hc'] = by.get((S.clean_title(it['title']).lower(), it['kind']))
    return items


# ── печать и Excel ──────────────────────────────────────────────────────────

def short_name(name):
    p = (name or '').split()
    if not p or name == 'Преподаватель не указан':
        return ''
    return p[0] + (' ' + ''.join(x[0] + '.' for x in p[1:3] if x) if len(p) > 1 else '')


def cell_text(s, show='group'):
    """Строки для клетки печати: дисциплина, вид, кто/где."""
    from utils import schedule as S
    title = S.clean_title(s.subject.title if s.subject else '') or '—'
    who = []
    if show == 'group':
        who.append(short_name(s.teacher.name if s.teacher else ''))
    else:
        who.append(s.group.name if s.group else '')
    if show != 'room' and s.auditorium:
        who.append(s.auditorium.number)
    if show == 'room':
        who.append(short_name(s.teacher.name if s.teacher else ''))
    return {'title': title, 'kind': (s.kind or '').lower(), 'week': S.WEEK_SHORT.get(s.week_type, ''),
            'sub': f'п/г {s.subgroup}' if s.subgroup else '', 'who': ' · '.join(x for x in who if x)}


def poster(year, term, kind, ids):
    """Данные для печати и Excel. kind: groups (ids групп) | teacher | room (ids — один или несколько)."""
    from models import Auditorium, StudentGroup, Teacher
    from utils import schedule as S
    times = S.lesson_times()
    pairs = list(times)
    if kind == 'groups':
        cols = sorted(StudentGroup.query.filter(StudentGroup.id.in_(ids or [-1])).all(), key=lambda g: S._natural(g.name))
        by = defaultdict(list)
        for s in sorted(S.slots(year, term, group_id=[g.id for g in cols]),
                        key=lambda x: ({'both': 0, 'odd': 1, 'even': 2}.get(x.week_type, 3), x.subgroup or 0)):
            by[(s.group_id, s.day, s.pair)].append(cell_text(s, 'group'))
        used_days = sorted({d for (_g, d, _p) in by}) or [1, 2, 3, 4, 5]
        used_pairs = [p for p in pairs if any(p == pp for (_g, _d, pp) in by)] or pairs[:4]
        pages = [{'title': '', 'cols': cols, 'by': by}]
        return {'kind': kind, 'pages': pages, 'days': used_days, 'pairs': list(range(min(used_pairs), max(used_pairs) + 1)),
                'times': times}
    pages = []
    for oid in ids:
        if kind == 'teacher':
            obj = db.session.get(Teacher, oid)
            sl = S.slots(year, term, teacher_id=oid) if obj else []
        else:
            obj = db.session.get(Auditorium, oid)
            sl = S.slots(year, term, auditorium_id=oid) if obj else []
        if not obj:
            continue
        by = defaultdict(list)
        seen = set()
        for s in sl:
            k = (s.day, s.pair, s.stream or f'#{s.id}', s.week_type)
            if s.stream and k in seen:                  # поток — одной строкой, все группы через запятую
                for x in by[(s.day, s.pair)]:
                    if x['_k'] == k:
                        x['who'] = x['who'].replace(x['_g'], x['_g'] + ', ' + s.group.name, 1)
                        x['_g'] = x['_g'] + ', ' + s.group.name
                continue
            seen.add(k)
            c = cell_text(s, 'teacher' if kind == 'teacher' else 'room')
            c['_k'], c['_g'] = k, s.group.name if s.group else ''
            by[(s.day, s.pair)].append(c)
        hours = sum(S.per_week(s.week_type) for s in {(s.stream or f'#{s.id}'): s for s in sl}.values()) * S.PAIR_HOURS
        pages.append({'title': obj.name if kind == 'teacher' else f'Аудитория {obj.number}', 'obj': obj, 'by': by, 'hours': hours})
    used = {(d, p) for pg in pages for (d, p) in pg['by']}
    days = sorted({d for d, _ in used}) or [1, 2, 3, 4, 5]
    ps = [p for _d, p in used] or pairs[:4]
    return {'kind': kind, 'pages': pages, 'days': days if len(pages) == 1 else [1, 2, 3, 4, 5, 6][:max(days[-1], 5)],
            'pairs': list(range(min(ps), max(ps) + 1)) if len(pages) == 1 else pairs, 'times': times}


def xlsx(data, title, sub):
    """Excel той же раскладки. → bytes."""
    import io
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    from utils import schedule as S
    wb = Workbook()
    wb.remove(wb.active)
    thin = Side(style='thin', color='94A3B8')
    box = Border(left=thin, right=thin, top=thin, bottom=thin)
    head = PatternFill('solid', fgColor='E2E8F0')
    wrap = Alignment(wrap_text=True, vertical='top')
    center = Alignment(horizontal='center', vertical='center', wrap_text=True)
    times = data['times']

    def tline(p):
        lt = times.get(p)
        return f'{p}\n{lt.start_time}–{lt.end_time}' if lt else str(p)

    def txt(c):
        mark = ' '.join(x for x in (c['week'], c['sub']) if x)
        return f'{c["title"]}{" (" + c["kind"] + ")" if c["kind"] else ""}' + (f' [{mark}]' if mark else '') + \
            (f'\n{c["who"]}' if c['who'] else '')

    if data['kind'] == 'groups':
        pg = data['pages'][0]
        ws = wb.create_sheet('Расписание')
        ws['A1'] = title; ws['A1'].font = Font(bold=True, size=13)
        ws['A2'] = sub
        r0 = 4
        ws.cell(r0, 1, 'День').font = Font(bold=True)
        ws.cell(r0, 2, 'Пара').font = Font(bold=True)
        for i, g in enumerate(pg['cols']):
            c = ws.cell(r0, 3 + i, g.name); c.font = Font(bold=True); c.alignment = center; c.fill = head; c.border = box
            ws.column_dimensions[get_column_letter(3 + i)].width = 26
        ws.cell(r0, 1).fill = ws.cell(r0, 2).fill = head
        ws.column_dimensions['A'].width = 6
        ws.column_dimensions['B'].width = 11
        r = r0 + 1
        for d in data['days']:
            start = r
            for p in data['pairs']:
                ws.cell(r, 2, tline(p)).alignment = center
                ws.cell(r, 2).border = box
                for i, g in enumerate(pg['cols']):
                    items = pg['by'].get((g.id, d, p), [])
                    c = ws.cell(r, 3 + i, '\n'.join(txt(x) for x in items))
                    c.alignment = wrap; c.border = box
                ws.row_dimensions[r].height = 46
                r += 1
            ws.merge_cells(start_row=start, start_column=1, end_row=r - 1, end_column=1)
            c = ws.cell(start, 1, S.DAYS_SHORT[d]); c.alignment = Alignment(text_rotation=90, horizontal='center', vertical='center')
            c.font = Font(bold=True); c.border = box
        ws.freeze_panes = ws.cell(r0 + 1, 3)
    else:
        for pg in data['pages']:
            name = ''.join(ch for ch in pg['title'] if ch not in '[]:*?/\\')[:31] or 'Лист'
            n, base = 2, name
            while name in wb.sheetnames:
                name = f'{base[:28]} {n}'; n += 1
            ws = wb.create_sheet(name)
            ws['A1'] = f'{title}: {pg["title"]}'; ws['A1'].font = Font(bold=True, size=13)
            ws['A2'] = sub + (f' · {pg["hours"]:g} ч в неделю' if pg.get('hours') else '')
            r0 = 4
            ws.cell(r0, 1, 'Пара').font = Font(bold=True)
            ws.cell(r0, 1).fill = head
            ws.column_dimensions['A'].width = 11
            for i, d in enumerate(data['days']):
                c = ws.cell(r0, 2 + i, S.DAYS[d]); c.font = Font(bold=True); c.alignment = center; c.fill = head; c.border = box
                ws.column_dimensions[get_column_letter(2 + i)].width = 24
            for j, p in enumerate(data['pairs']):
                r = r0 + 1 + j
                c = ws.cell(r, 1, tline(p)); c.alignment = center; c.border = box
                for i, d in enumerate(data['days']):
                    c = ws.cell(r, 2 + i, '\n'.join(txt(x) for x in pg['by'].get((d, p), [])))
                    c.alignment = wrap; c.border = box
                ws.row_dimensions[r].height = 46
            ws.freeze_panes = ws.cell(r0 + 1, 2)
    if not wb.sheetnames:
        wb.create_sheet('Пусто')
    for ws in wb.worksheets:
        ws.page_setup.orientation = 'landscape'
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0
        ws.sheet_properties.pageSetUpPr.fitToPage = True
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
