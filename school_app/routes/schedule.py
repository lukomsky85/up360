"""3.7.0: составление расписания.

Шаблон недели на семестр: группа (дни × пары), несколько групп рядом, преподаватель, аудитория.
Слева — нагрузка группы: что поставить и сколько пар в неделю нужно. Пару ставят щелчком по нагрузке и клетке,
переносят перетаскиванием. Конфликты (группа, преподаватель, аудитория) проверяются сразу.
Затем шаблон раскладывается на даты семестра (с учётом праздников, числителя и знаменателя).
"""
from collections import defaultdict
from datetime import date, datetime, timedelta

from flask import Blueprint, Response, abort, current_app, flash, jsonify, redirect, render_template, request, session, url_for

from decorators import login_required
from extensions import db

schedule_bp = Blueprint('schedule', __name__, url_prefix='/schedule')


def _user():
    from models import User
    return User.query.get(session.get('user_id'))


def _role():
    u = _user()
    return (u.role_name if u else None), u


def _need(edit=False):
    from utils import schedule as S
    role, u = _role()
    if role not in (S.EDIT_ROLES if edit else S.VIEW_ROLES):
        if request.is_json or request.path.startswith('/schedule/api'):
            abort(403)
        abort(403)
    return u


def _period():
    from utils import schedule as S
    year = request.values.get('year') or S.year_now()
    term = request.values.get('term') if request.values.get('term') in S.TERMS else S.term_now()
    return year, term


def _ids(s):
    out = []
    for x in str(s or '').split(','):
        x = x.strip()
        if x.isdigit():
            out.append(int(x))
    return out


def _log(action, details):
    from models import SystemLog
    db.session.add(SystemLog(user_id=session.get('user_id'), action=action, resource_type='schedule',
                             details=details[:500], ip_address=request.remote_addr))


@schedule_bp.route('/build')
@login_required
def index():
    from models import StudentGroup, Teacher, Auditorium, ScheduleSlot
    from utils import schedule as S
    u = _need()
    year, term = _period()
    mode = request.args.get('mode') if request.args.get('mode') in ('group', 'groups', 'teacher', 'room') else 'group'
    d_from, d_to = S.term_dates(year, term)
    weeks = request.args.get('weeks', type=int) or S.weeks_in(d_from, d_to) - 1
    groups = StudentGroup.active().order_by(StudentGroup.name).all()
    gid = request.args.get('g', type=int) or session.get('sched_g')
    if not gid and groups and mode in ('group', 'groups'):
        gid = S.busiest_group(d_from, d_to, year, term) or groups[0].id
    group = StudentGroup.query.get(gid) if gid else None
    if group:
        session['sched_g'] = group.id
    times = S.lesson_times()
    ctx = dict(S=S, year=year, term=term, mode=mode, weeks=weeks, groups=groups, group=group, times=times,
               can_edit=u.role_name in S.EDIT_ROLES, d_from=d_from, d_to=d_to, gen_from=max(d_from, date.today()) if date.today() <= d_to else d_from,
               years=[S.year_now(), f'{int(S.year_now()[:4]) + 1}-{int(S.year_now()[:4]) + 2}', f'{int(S.year_now()[:4]) - 1}-{S.year_now()[:4]}'])
    ctx['all_teachers'] = [{'id': t.id, 'name': t.name} for t in Teacher.query.order_by(Teacher.name).all()]
    conflicts = S.all_conflicts(year, term)
    ctx['conflicts'] = conflicts
    ctx['conflict_list'] = S.conflict_list(year, term)
    ctx['n_limits'] = sum(1 for c in ctx['conflict_list'] if c['kind'] == 'limit')       # 3.7.42
    ctx['n_conflicts'] = len(ctx['conflict_list']) - ctx['n_limits']
    from utils import schedule_plus as SP
    ctx['SP'] = SP
    ctx['faculties'] = _faculties()
    ctx['courses'] = sorted({g.year for g in groups if g.year})
    ctx['all_rooms'] = sorted(Auditorium.query.all(), key=lambda r: S._natural(r.number))
    auto = session.get('sched_auto') or {}
    ctx['auto'] = auto if auto.get('year') == year and auto.get('term') == term else None
    if mode in ('group', 'groups') and group:
        ctx['items'] = S.load_items(year, term, group.id, weeks)
        ctx['group_hours'] = S.group_hours(year, term, group.id)
        try:
            ctx['hc'] = SP.hours_check(year, term, [group.id], weeks).get(group.id)
            SP.for_items(ctx['items'], ctx['hc'])
        except Exception:
            current_app.logger.exception('hours check')
            ctx['hc'] = None
    if mode == 'group' and group:
        ctx['cells'] = S.cells(S.slots(year, term, group_id=group.id))
        if not ctx['cells']:
            ctx['dated_n'], ctx['dated_monday'] = S.dated_info(group.id, d_from, d_to)
    elif mode == 'groups':
        ids = _ids(request.args.get('gs'))
        if not ids and group:
            same = [x for x in groups if x.year == group.year and x.faculty_id == group.faculty_id]
            ids = [x.id for x in same][:10] or [group.id]
        ids = ids[:16]
        cols = [x for x in StudentGroup.query.filter(StudentGroup.id.in_(ids)).all()]
        cols.sort(key=lambda x: x.name)
        by = {}
        for s in S.slots(year, term, group_id=[x.id for x in cols]):
            by.setdefault((s.group_id, s.day, s.pair), []).append(s)
        ctx.update(cols=cols, by=by, gs=','.join(str(x.id) for x in cols))
    elif mode == 'teacher':
        tid = request.args.get('t', type=int)
        tids = {x for (x,) in db.session.query(ScheduleSlot.teacher_id).filter_by(academic_year=year, term=term).distinct() if x}
        teachers = Teacher.query.filter(Teacher.id.in_(tids or {-1})).order_by(Teacher.name).all()
        tid = tid or (teachers[0].id if teachers else None)
        ctx.update(teachers=teachers, teacher=Teacher.query.get(tid) if tid else None,
                   cells=S.cells(S.slots(year, term, teacher_id=tid)) if tid else {})
        L = SP.limits().get(tid) if tid else None
        ctx['tlimit'] = SP.describe(L)
        ctx['lim_cells'] = {(d, p): SP.reason(L, d, p) for d in S.DAYS for p in times if SP.reason(L, d, p)} if L else {}
    elif mode == 'room':
        rid = request.args.get('r', type=int)
        rooms = sorted(Auditorium.query.all(), key=lambda r: S._natural(r.number))
        rid = rid or (rooms[0].id if rooms else None)
        ctx.update(rooms=rooms, room=Auditorium.query.get(rid) if rid else None,
                   cells=S.cells(S.slots(year, term, auditorium_id=rid)) if rid else {})
    for k, v in (('tlimit', ''), ('lim_cells', {}), ('hc', None), ('cells', {}), ('items', []), ('by', {}), ('cols', []), ('gs', ''), ('group_hours', 0), ('dated_n', 0), ('dated_monday', None)):
        ctx.setdefault(k, v)
    shown = []
    if mode == 'group' and ctx.get('cells'):
        shown = [s for v in ctx['cells'].values() for s in v]
    elif mode == 'groups':
        shown = [s for v in ctx['by'].values() for s in v]
    ctx['slots_json'] = {str(s.id): {'id': s.id, 'subject': s.subject.title, 'group': s.group.name, 'day': s.day, 'pair': s.pair,
                                     'kind': s.kind, 'week_type': s.week_type, 'teacher_id': s.teacher_id, 'auditorium_id': s.auditorium_id,
                                     'stream': s.stream, 'note': s.note, 'conflict': '; '.join(conflicts.get(s.id, []))} for s in shown}
    return render_template('schedule/index.html', **ctx)


# ── API шаблона ──────────────────────────────────────────────────────────────

@schedule_bp.route('/api/rooms')
@login_required
def api_rooms():
    from utils import schedule as S
    _need(edit=True)
    year, term = _period()
    rows = S.free_rooms(year, term, request.args.get('day', type=int), request.args.get('pair', type=int),
                        request.args.get('week_type') or 'both', stream=request.args.get('stream') or None,
                        exclude=_ids(request.args.get('exclude')))
    return jsonify([{'id': r.id, 'number': r.number, 'capacity': r.capacity or 0, 'type': r.type or '', 'busy': b} for r, b in rows])


@schedule_bp.route('/api/place', methods=['POST'])
@login_required
def api_place():
    from models import ScheduleSlot, StudentGroup
    from utils import schedule as S
    u = _need(edit=True)
    j = request.get_json(silent=True) or {}
    year, term = j.get('year') or S.year_now(), j.get('term') if j.get('term') in S.TERMS else S.term_now()
    try:
        day, pair = int(j['day']), int(j['pair'])
    except (KeyError, TypeError, ValueError):
        return jsonify(ok=False, error='не указана клетка'), 400
    wt = j.get('week_type') if j.get('week_type') in S.WEEK else 'both'
    gids = [int(x) for x in (j.get('group_ids') or []) if str(x).isdigit()]
    gids = [g.id for g in StudentGroup.query.filter(StudentGroup.id.in_(gids or [-1])).all()]
    if not gids:
        return jsonify(ok=False, error='не выбрана группа'), 400
    kind = j.get('kind') if j.get('kind') in S.KINDS else None
    sid = j.get('subject_id')
    sid = int(sid) if str(sid or '').isdigit() else S.subject_id_for(j.get('title'))
    tid = int(j['teacher_id']) if str(j.get('teacher_id') or '').isdigit() else None
    rid = int(j['auditorium_id']) if str(j.get('auditorium_id') or '').isdigit() else None
    sub = int(j['subgroup']) if str(j.get('subgroup') or '').isdigit() else None
    stream = None
    if len(gids) > 1:
        stream = f's{sid}-{tid or 0}-{day}{pair}{wt[0]}-{int(datetime.now().timestamp()) % 100000}'
    cf = S.conflicts_for(year, term, day, pair, wt, set(gids), tid, rid, sub, stream)
    hard = [c for c in cf if c[0] == 'group']
    if hard or (cf and not j.get('force')):
        return jsonify(ok=False, conflicts=[c[1] for c in cf], need_force=not hard)
    ct = S.class_type_id(kind)
    for g in gids:
        db.session.add(ScheduleSlot(academic_year=year, term=term, group_id=g, day=day, pair=pair, week_type=wt, subgroup=sub,
                                    subject_id=sid, kind=kind, class_type_id=ct, teacher_id=tid, auditorium_id=rid, stream=stream,
                                    created_by=u.id))
    _log('schedule_place', f'Шаблон {year} {term}: {S.DAYS_SHORT[day]} {pair} пара, групп {len(gids)}, предмет {sid}')
    db.session.commit()
    return jsonify(ok=True)


@schedule_bp.route('/api/slot/<int:sid>', methods=['POST'])
@login_required
def api_slot(sid):
    from models import ScheduleSlot
    from utils import schedule as S
    _need(edit=True)
    s = ScheduleSlot.query.get_or_404(sid)
    j = request.get_json(silent=True) or {}
    peers = [s]
    if s.stream and j.get('all_stream', True):
        peers = ScheduleSlot.query.filter_by(stream=s.stream, academic_year=s.academic_year, term=s.term).all()
    if j.get('delete'):
        for p in peers:
            db.session.delete(p)
        _log('schedule_delete', f'Шаблон: удалено пар {len(peers)} ({s.subject.title}, {S.DAYS_SHORT.get(s.day)} {s.pair})')
        db.session.commit()
        return jsonify(ok=True)
    day = int(j['day']) if str(j.get('day') or '').isdigit() else s.day
    pair = int(j['pair']) if str(j.get('pair') or '').isdigit() else s.pair
    wt = j.get('week_type') if j.get('week_type') in S.WEEK else s.week_type
    rid = s.auditorium_id
    if 'auditorium_id' in j:
        rid = int(j['auditorium_id']) if str(j.get('auditorium_id') or '').isdigit() else None
    tid = s.teacher_id
    if 'teacher_id' in j:
        tid = int(j['teacher_id']) if str(j.get('teacher_id') or '').isdigit() else None
    group_ids = {p.group_id for p in peers}
    if 'group_id' in j and str(j.get('group_id') or '').isdigit() and len(peers) == 1:
        group_ids = {int(j['group_id'])}
    cf = S.conflicts_for(s.academic_year, s.term, day, pair, wt, group_ids, tid, rid, s.subgroup, s.stream,
                         exclude={p.id for p in peers})
    hard = [c for c in cf if c[0] == 'group']
    if hard or (cf and not j.get('force')):
        return jsonify(ok=False, conflicts=[c[1] for c in cf], need_force=not hard)
    for p in peers:
        p.day, p.pair, p.week_type, p.auditorium_id, p.teacher_id = day, pair, wt, rid, tid
    if len(peers) == 1 and group_ids != {s.group_id}:
        s.group_id = next(iter(group_ids))
    if 'note' in j:
        for p in peers:
            p.note = (j.get('note') or '').strip()[:200] or None
    db.session.commit()
    return jsonify(ok=True)


@schedule_bp.route('/clear', methods=['POST'])
@login_required
def clear():
    from models import ScheduleSlot, StudentGroup
    _need(edit=True)
    year, term = _period()
    g = StudentGroup.query.get_or_404(request.form.get('g', type=int))
    n = ScheduleSlot.query.filter_by(academic_year=year, term=term, group_id=g.id).delete()
    _log('schedule_clear', f'Шаблон {year} {term}: очищен у {g.name} ({n} пар)')
    db.session.commit()
    flash(f'Шаблон группы {g.name} очищен: убрано пар {n}', 'success')
    return redirect(url_for('schedule.index', year=year, term=term, g=g.id))


@schedule_bp.route('/from-dates', methods=['POST'])
@login_required
def from_dates():
    from models import ScheduleSlot
    from utils import schedule as S
    u = _need(edit=True)
    year, term = _period()
    try:
        monday = datetime.strptime(request.form.get('monday') or '', '%Y-%m-%d').date()
    except ValueError:
        flash('Укажите неделю', 'warning')
        return redirect(url_for('schedule.index', year=year, term=term))
    scope = request.form.get('scope')
    if scope == 'all':
        from models import StudentGroup
        gids = [g.id for g in StudentGroup.active().all()]
    elif scope == 'shown':
        gids = _ids(request.form.get('gs'))
    else:
        gids = [request.form.get('g', type=int)] if request.form.get('g', type=int) else []
    res = S.from_dates(year, term, gids, monday, user_id=u.id, replace=request.form.get('replace') == '1')
    _log('schedule_from_dates', f'Шаблон {year} {term} из недели {monday:%d.%m.%Y}: групп {len(gids)}, пар {res["created"]}')
    db.session.commit()
    flash(f'В шаблон добавлено пар: {res["created"]}' + (f'; пропущено (клетка уже занята): {res["skipped"]}' if res['skipped'] else ''),
          'success' if res['created'] else 'warning')
    return redirect(request.form.get('back') or url_for('schedule.index', year=year, term=term))


# ── раскладка на даты ────────────────────────────────────────────────────────

def _gen_args():
    from models import ScheduleSlot
    from utils import schedule as S
    year, term = _period()
    d_from, d_to = S.term_dates(year, term)
    try:
        d_from = datetime.strptime(request.values.get('from') or '', '%Y-%m-%d').date()
        d_to = datetime.strptime(request.values.get('to') or '', '%Y-%m-%d').date()
    except ValueError:
        pass
    scope = request.values.get('scope')
    if scope == 'all':
        gids = [x for (x,) in db.session.query(ScheduleSlot.group_id).filter_by(academic_year=year, term=term).distinct()]
    elif scope == 'shown':
        gids = _ids(request.values.get('gs'))
    else:
        gids = [request.values.get('g', type=int)] if request.values.get('g', type=int) else []
    return year, term, d_from, d_to, gids


@schedule_bp.route('/api/generate-preview')
@login_required
def api_generate_preview():
    from utils import schedule as S
    _need(edit=True)
    year, term, d_from, d_to, gids = _gen_args()
    if d_to < d_from or (d_to - d_from).days > 200:
        return jsonify(ok=False, error='проверьте даты: период до 200 дней')
    plan, skipped = S.plan_dates(year, term, gids, d_from, d_to)
    entries, gen, used = S.existing_dated(gids, d_from, d_to)
    return jsonify(ok=True, groups=len(gids), lessons=len(plan), skipped_days=[d.strftime('%d.%m') for d in skipped],
                   existing=len(entries), generated=len(gen & {e.id for e in entries}),
                   other=len([e for e in entries if e.id not in gen]), used=len(used))


@schedule_bp.route('/generate', methods=['POST'])
@login_required
def generate():
    from utils import schedule as S
    u = _need(edit=True)
    year, term, d_from, d_to, gids = _gen_args()
    if not gids or d_to < d_from or (d_to - d_from).days > 200:
        flash('Раскладка не выполнена: выберите группы и период до 200 дней', 'warning')
        return redirect(url_for('schedule.index', year=year, term=term))
    res = S.generate(year, term, gids, d_from, d_to, replace_all=request.form.get('replace') == 'all', user_id=u.id)
    _log('schedule_generate', f'Раскладка {year} {term} {d_from:%d.%m.%Y}–{d_to:%d.%m.%Y}: групп {len(gids)}, '
                              f'создано {res["created"]}, убрано {res["removed"]}, оставлено {res["kept"]}')
    db.session.commit()
    flash(f'Расписание по датам готово: создано занятий {res["created"]}, убрано прежних {res["removed"]}'
          + (f', оставлено {res["kept"]} (журнал, посещаемость или введены вручную)' if res['kept'] else '')
          + (f', пропущено праздничных дней {res["skipped_days"]}' if res['skipped_days'] else ''), 'success')
    return redirect(request.form.get('back') or url_for('schedule.index', year=year, term=term))


# ── 3.7.2: доступность клеток и автосоставление ─────────────────────────────

@schedule_bp.route('/api/availability')
@login_required
def api_availability():
    from utils import schedule as S
    _need(edit=True)
    year, term = _period()
    gids = _ids(request.args.get('groups'))
    tid = request.args.get('teacher', type=int)
    return jsonify(S.availability(year, term, gids, tid, request.args.get('subgroup', type=int), request.args.get('stream') or None))


@schedule_bp.route('/auto', methods=['POST'])
@login_required
def auto():
    from models import ScheduleSlot, LoadRow, StudentGroup
    from utils import schedule as S
    u = _need(edit=True)
    year, term = _period()
    scope = request.form.get('scope')
    if scope == 'all':
        gids = [x for (x,) in db.session.query(LoadRow.group_id).filter(LoadRow.academic_year == year,
                                                                       LoadRow.group_id.isnot(None)).distinct()]
        active = {g.id for g in StudentGroup.active().all()}
        gids = [g for g in gids if g in active]
    elif scope == 'shown':
        gids = _ids(request.form.get('gs'))
    else:
        gids = [request.form.get('g', type=int)] if request.form.get('g', type=int) else []
    if not gids:
        flash('Автосоставление: не выбраны группы', 'warning')
        return redirect(request.form.get('back') or url_for('schedule.index', year=year, term=term))
    days = (1, 2, 3, 4, 5) if request.form.get('days') == '5' else (1, 2, 3, 4, 5, 6)
    started = datetime.utcnow().isoformat()
    ids, failed = S.auto_fill(year, term, gids, request.form.get('weeks', type=int) or 16, days=days,
                              max_per_day=max(1, min(request.form.get('max_per_day', type=int) or 4, 8)),
                              last_pair=request.form.get('last_pair', type=int), rooms=request.form.get('rooms') == '1',
                              rebuild=request.form.get('rebuild') == '1', user_id=u.id)
    _log('schedule_auto', f'Автосоставление {year} {term}: групп {len(gids)}, поставлено пар {len(ids)}, не поставлено {len(failed)}'
                          + (' (перестроено заново)' if request.form.get('rebuild') == '1' else ''))
    db.session.commit()
    session['sched_auto'] = {'year': year, 'term': term, 'ids_from': min(ids) if ids else None, 'ids_to': max(ids) if ids else None,
                             'user': u.id, 'placed': len(ids), 'groups': len(gids), 'rebuild': request.form.get('rebuild') == '1',
                             'failed': [list(f) for f in failed[:40]], 'failed_n': len(failed), 'at': started}
    flash(f'Автосоставление: поставлено пар {len(ids)} у групп: {len(gids)}'
          + (f'; не удалось поставить {len(failed)} — список над сеткой' if failed else '') + '. Проверьте и при необходимости поправьте вручную.',
          'success' if ids else 'warning')
    return redirect(request.form.get('back') or url_for('schedule.index', year=year, term=term))


@schedule_bp.route('/auto/undo', methods=['POST'])
@login_required
def auto_undo():
    from models import ScheduleSlot
    u = _need(edit=True)
    a = session.get('sched_auto') or {}
    n = 0
    if a.get('ids_from') and not a.get('rebuild'):
        n = ScheduleSlot.query.filter(ScheduleSlot.id >= a['ids_from'], ScheduleSlot.id <= a['ids_to'],
                                      ScheduleSlot.created_by == a.get('user')).delete(synchronize_session=False)
        _log('schedule_auto_undo', f'Отменено автосоставление: убрано пар {n}')
        db.session.commit()
    session.pop('sched_auto', None)
    flash(f'Автосоставление отменено: убрано пар {n}' if n else 'Отменять нечего', 'success' if n else 'info')
    return redirect(request.form.get('back') or url_for('schedule.index'))


@schedule_bp.route('/auto/hide', methods=['POST'])
@login_required
def auto_hide():
    _need(edit=True)
    session.pop('sched_auto', None)
    return redirect(request.form.get('back') or url_for('schedule.index'))


# ── неделя по датам ──────────────────────────────────────────────────────────

@schedule_bp.route('/week')
@login_required
def week():
    """Текущее расписание: неделя занятий по датам — группа, группы рядом, преподаватель, аудитория."""
    from models import StudentGroup, Teacher, Auditorium
    from utils import schedule as S
    u = _need()
    mode = request.args.get('mode') if request.args.get('mode') in ('group', 'groups', 'teacher', 'room') else 'group'
    now = S.local_now()
    today = now.date()
    try:
        d = datetime.strptime(request.args.get('d') or '', '%Y-%m-%d').date()
    except ValueError:
        d = today
    monday = d - timedelta(days=d.weekday())
    groups = StudentGroup.active().order_by(StudentGroup.name).all()
    teachers = Teacher.query.order_by(Teacher.name).all()
    rooms = sorted(Auditorium.query.all(), key=lambda r: S._natural(r.number))
    times = S.lesson_times()
    obj, cells, cols, by = None, {}, [], {}
    gid = request.args.get('g', type=int) or session.get('sched_g')
    if mode in ('group', 'groups') and not gid:
        gid = S.busiest_group(monday - timedelta(days=60), monday + timedelta(days=60)) or (groups[0].id if groups else None)
    if mode == 'group':
        obj = StudentGroup.query.get(gid) if gid else None
        cells = S.week_entries(monday, group_id=obj.id) if obj else {}
    elif mode == 'groups':
        obj = StudentGroup.query.get(gid) if gid else None
        if obj:
            ids = _ids(request.args.get('gs')) or [x.id for x in groups if x.year == obj.year and x.faculty_id == obj.faculty_id][:10]
            cols = sorted(StudentGroup.query.filter(StudentGroup.id.in_(ids or [obj.id])).all(), key=lambda x: x.name)
            for c in cols:
                for k, v in S.week_entries(monday, group_id=c.id).items():
                    by[(c.id,) + k] = [S.view_item(e) for e in v]
    elif mode == 'teacher':
        obj = Teacher.query.get(request.args.get('t', type=int) or session.get('sched_t') or 0)
        cells = S.week_entries(monday, teacher_id=obj.id) if obj else {}
    else:
        obj = Auditorium.query.get(request.args.get('r', type=int) or (rooms[0].id if rooms else 0))
        cells = S.week_entries_room(monday, obj.id) if obj else {}
    if obj is not None and mode in ('group', 'groups'):
        session['sched_g'] = obj.id
    if obj is not None and mode == 'teacher':
        session['sched_t'] = obj.id
    cmarks, clist = S.dated_conflicts(monday)
    cells = {k: [S.view_item(e) for e in v] for k, v in cells.items()}
    days = [(i + 1, monday + timedelta(days=i)) for i in range(6)]
    per_day = {dn: sum(len(v) for (dd, _), v in cells.items() if dd == dn) for dn, _ in days}
    return render_template('schedule/week.html', S=S, mode=mode, obj=obj, cells=cells, days=days, monday=monday,
                           groups=groups, teachers=teachers, rooms=rooms, times=times, today=today, cols=cols, by=by,
                           now_pair=S.now_pair(times, now) if monday <= today <= monday + timedelta(days=5) else None,
                           per_day=per_day, total=sum(per_day.values()), odd=S.is_odd(monday),
                           can_edit=u.role_name in S.EDIT_ROLES, timedelta=timedelta,
                           gs=','.join(str(c.id) for c in cols), cmarks=cmarks, clist=clist)


# ── 3.7.42: ограничения преподавателей, вычитка, печать и Excel ─────────────

def _faculties():
    from models import Faculty
    try:
        return Faculty.query.order_by(Faculty.name).all()
    except Exception:
        return []


@schedule_bp.route('/limits', methods=['GET', 'POST'])
@login_required
def limits():
    """Ограничения преподавателей: методический день, дни работы, пары, которые не ставить, пар в день."""
    from models import LoadRow, ScheduleSlot, Teacher
    from utils import schedule as S
    from utils import schedule_plus as SP
    u = _need()
    can = u.role_name in S.EDIT_ROLES
    year, term = _period()
    if request.method == 'POST':
        if not can:
            abort(403)
        n = 0
        for tid in _ids(request.form.get('ids')):
            f = lambda k: request.form.get(f'{k}_{tid}')
            md = int(f('md')) if str(f('md') or '').isdigit() else None
            mx = int(f('mx')) if str(f('mx') or '').isdigit() else None
            days = [int(x) for x in request.form.getlist(f'wd_{tid}') if x.isdigit()]
            nop = [int(x) for x in request.form.getlist(f'np_{tid}') if x.isdigit()]
            if SP.save(tid, md, days, nop, mx, f('note') or '', user_id=u.id):
                n += 1
        _log('schedule_limits', f'Ограничения преподавателей сохранены: заданы у {n}')
        db.session.commit()
        flash(f'Сохранено. Ограничения заданы у преподавателей: {n}. Автосоставление их учитывает, '
              f'при ручной постановке будет предупреждение.', 'success')
        return redirect(url_for('schedule.limits', year=year, term=term, q=request.form.get('q') or None,
                                all=request.form.get('all') or None))
    lim = SP.limits()
    show_all = request.args.get('all') == '1'
    q = (request.args.get('q') or '').strip().lower()
    ids = set(lim)
    ids |= {x for (x,) in db.session.query(LoadRow.teacher_id).filter(LoadRow.academic_year == year, LoadRow.teacher_id.isnot(None)).distinct()}
    ids |= {x for (x,) in db.session.query(ScheduleSlot.teacher_id).filter_by(academic_year=year, term=term).distinct() if x}
    qt = Teacher.query.order_by(Teacher.name)
    teachers = [t for t in qt.all() if t.name != 'Преподаватель не указан' and (show_all or t.id in ids)
                and (not q or q in t.name.lower())]
    per_week = defaultdict(float)
    seen = set()
    for sl in S.slots(year, term):
        k = sl.stream or f'#{sl.id}'
        if sl.teacher_id and (sl.teacher_id, k) not in seen:
            seen.add((sl.teacher_id, k))
            per_week[sl.teacher_id] += S.per_week(sl.week_type) * S.PAIR_HOURS
    _m, viol = SP.violations(year, term)
    return render_template('schedule/limits.html', S=S, SP=SP, teachers=teachers, lim=lim, can_edit=can, year=year, term=term,
                           q=request.args.get('q') or '', show_all=show_all, times=S.lesson_times(), per_week=per_week,
                           n_set=len(lim), viol=viol)


def _print_args():
    """Что печатать: groups (курс/отделение/группы), teacher, teachers (все), room."""
    from models import ScheduleSlot, StudentGroup, Teacher
    from utils import schedule as S
    year, term = _period()
    what = request.args.get('what') or 'groups'
    label = ''
    if what == 'groups':
        ids = _ids(request.args.get('gs'))
        course = request.args.get('course', type=int)
        fac = request.args.get('faculty', type=int)
        if not ids:
            have = {x for (x,) in db.session.query(ScheduleSlot.group_id).filter_by(academic_year=year, term=term).distinct()}
            gq = [g for g in StudentGroup.active().all() if g.id in have]
            if course:
                gq = [g for g in gq if g.year == course]
            if fac:
                gq = [g for g in gq if g.faculty_id == fac]
            ids = [g.id for g in gq]
            parts = []
            if course:
                parts.append(f'{course} курс')
            if fac:
                f = next((x for x in _faculties() if x.id == fac), None)
                if f:
                    parts.append(f.name)
            label = ', '.join(parts)
        return year, term, 'groups', ids[:24], label
    if what in ('teacher', 'teachers'):
        if what == 'teachers':
            ids = sorted({x for (x,) in db.session.query(ScheduleSlot.teacher_id).filter_by(academic_year=year, term=term).distinct() if x})
            names = {t.id: t.name for t in Teacher.query.filter(Teacher.id.in_(ids or [-1])).all()}
            ids = sorted([i for i in ids if names.get(i) and names[i] != 'Преподаватель не указан'], key=lambda i: names[i])
        else:
            ids = _ids(request.args.get('t'))
        return year, term, 'teacher', ids, ''
    return year, term, 'room', _ids(request.args.get('r')), ''


def _print_head(year, term, kind, label):
    from utils import schedule as S
    t = {'groups': 'Расписание учебных занятий', 'teacher': 'Расписание преподавателя', 'room': 'Расписание аудитории'}[kind]
    y = f'{year[:4]}/{year[5:9]}' if len(year) >= 9 else year
    sub = f'{S.TERMS[term].lower()} {y} учебного года' + (f' · {label}' if label else '')
    return t, sub


@schedule_bp.route('/print')
@login_required
def print_view():
    from utils import schedule as S
    from utils import schedule_plus as SP
    _need()
    year, term, kind, ids, label = _print_args()
    data = SP.poster(year, term, kind, ids)
    title, sub = _print_head(year, term, kind, label)
    org, sig = {'org': '', 'branch': ''}, {'approver_title': '', 'approver_name': ''}
    try:
        from utils.branches import doc_org
        from utils.settings import get_setting
        org = doc_org()
        sig = {'approver_title': get_setting('load_print_approver_title') or
               ('Заместитель директора по учебной работе' if _inst() == 'spo' else 'Проректор по учебной работе'),
               'approver_name': get_setting('load_print_approver_name') or ''}
    except Exception:
        pass
    paper = request.args.get('paper') if request.args.get('paper') in ('a4', 'a3') else 'a4'
    return render_template('schedule/print.html', S=S, SP=SP, data=data, title=title, sub=sub, org=org, sig=sig, paper=paper,
                           year=year, term=term, kind=kind, approve=request.args.get('approve', '1') == '1',
                           xlsx_url=url_for('schedule.export_xlsx', **request.args.to_dict()))


def _inst():
    try:
        from utils.terminology import get_institution_type
        return get_institution_type()
    except Exception:
        return 'spo'


@schedule_bp.route('/export.xlsx')
@login_required
def export_xlsx():
    from utils import schedule_plus as SP
    _need()
    year, term, kind, ids, label = _print_args()
    data = SP.poster(year, term, kind, ids)
    title, sub = _print_head(year, term, kind, label)
    body = SP.xlsx(data, title, sub)
    from urllib.parse import quote
    name = {'groups': 'расписание_групп', 'teacher': 'расписание_преподавателей', 'room': 'расписание_аудиторий'}[kind]
    fn = f'{name}_{year}_{term}.xlsx'
    return Response(body, mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                    headers={'Content-Disposition': f"attachment; filename=schedule.xlsx; filename*=UTF-8''{quote(fn)}"})


@schedule_bp.route('/hours')
@login_required
def hours():
    """Вычитка часов: где расписание расходится с планом — по всем группам семестра."""
    from models import StudentGroup
    from utils import schedule as S
    from utils import schedule_plus as SP
    _need()
    year, term = _period()
    d_from, d_to = S.term_dates(year, term)
    weeks = request.args.get('weeks', type=int) or S.weeks_in(d_from, d_to) - 1
    only_bad = request.args.get('all') != '1'
    data = SP.hours_check(year, term, weeks=weeks)
    active = {g.id: g for g in StudentGroup.active().all()}
    blocks, tot = [], {'none': 0, 'less': 0, 'more': 0, 'extra': 0, 'ok': 0}
    for gid, v in data.items():
        g = active.get(gid)
        if not g:
            continue
        for r in v['rows']:
            tot[r['state']] += 1
        rows = [r for r in v['rows'] if r['state'] != 'ok'] if only_bad else v['rows']
        if rows:
            blocks.append({'g': g, 'laid': v['laid'], 'basis': v.get('basis', 'template'), 'rows': rows,
                           'bad': sum(1 for r in v['rows'] if r['state'] in ('none', 'less', 'more'))})
    blocks.sort(key=lambda b: (-b['bad'], S._natural(b['g'].name)))
    source = next((v.get('source') for v in data.values()), None)
    return render_template('schedule/hours.html', S=S, blocks=blocks, tot=tot, year=year, term=term, weeks=weeks, source=source,
                           only_bad=only_bad, d_from=d_from, d_to=d_to, today=date.today(),
                           years=[S.year_now(), f'{int(S.year_now()[:4]) - 1}-{S.year_now()[:4]}'])
