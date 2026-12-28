"""
КТП: список планов, редактор, утверждение методистом, копирование на группы,
импорт и экспорт Excel, расстановка дат по расписанию.
"""
from datetime import date, datetime, timezone
from io import BytesIO

from flask import (Blueprint, render_template, request, jsonify, abort, redirect, url_for,
                   flash, send_file)

from decorators import login_required
from extensions import db
from models import (StudentGroup, Subject, ThematicPlan, TimetableEntry, Holiday, Workload)
from utils.journal import current_user, teacher_pairs, _dept_head_pairs
from utils import ktp as K

ktp_bp = Blueprint('ktp', __name__, url_prefix='/ktp')

MAX_UPLOAD = 2 * 1024 * 1024


def _sem_args():
    """Семестр из запроса или текущий."""
    cur_sem, cur_year = K.current_semester()
    sem = request.values.get('semester') or cur_sem
    year = request.values.get('year') or cur_year
    if sem not in K.SEMESTERS:
        sem = cur_sem
    try:
        y = int(str(year)[:4])
        year = f'{y}/{y + 1}'
    except ValueError:
        year = cur_year
    return sem, year


def _year_options(year):
    y = int(year[:4])
    return [f'{v}/{v + 1}' for v in (y - 1, y, y + 1)]


def _get_plan(plan_id, edit=False):
    user = current_user()
    plan = db.session.get(ThematicPlan, plan_id) or abort(404)
    if not K.can_view_plan(user, plan):
        abort(403)
    if edit and not K.can_edit_plan(user, plan):
        abort(403)
    return user, plan


def _plan_title(plan):
    return f'{plan.group.name} · {plan.subject.title}'


def _plan_url(plan):
    return url_for('ktp.edit', plan_id=plan.id)


# ── Список ───────────────────────────────────────────────────────────────────

@ktp_bp.route('/')
@login_required
def index():
    user = current_user()
    if not user:
        abort(403)
    sem, year = _sem_args()
    role = user.role_name
    status_filter = request.args.get('status') or ''
    group_filter = request.args.get('group_id', type=int)

    if role in K.VIEW_ALL_ROLES:
        q = db.session.query(Workload.group_id, Workload.subject_id) \
            .filter(Workload.group_id.isnot(None), Workload.subject_id.isnot(None))
        pairs = set(q.distinct().all())
        pairs |= set(db.session.query(TimetableEntry.group_id, TimetableEntry.subject_id).distinct().all())
    elif role == 'department_head':
        pairs = _dept_head_pairs(user)
    elif user.teacher_id:
        pairs = teacher_pairs(user.teacher_id)
    else:
        pairs = set()
    plans = {(p.group_id, p.subject_id): p for p in
             ThematicPlan.query.filter_by(semester=sem, academic_year=year).all()}
    if role in K.VIEW_ALL_ROLES:
        pairs |= set(plans)
    elif user.teacher_id:
        pairs |= {k for k, p in plans.items() if p.teacher_id == user.teacher_id}
    pairs = {(g, s) for g, s in pairs if g and s}
    if group_filter:
        pairs = {(g, s) for g, s in pairs if g == group_filter}

    groups = {g.id: g for g in StudentGroup.query.filter(StudentGroup.id.in_({g for g, _ in pairs})).all()} if pairs else {}
    subjects = {s.id: s for s in Subject.query.filter(Subject.id.in_({s for _, s in pairs})).all()} if pairs else {}
    rows, counts = [], {'none': 0, 'draft': 0, 'review': 0, 'approved': 0, 'returned': 0}
    for g, s in pairs:
        if g not in groups or s not in subjects:
            continue
        plan = plans.get((g, s))
        st = plan.status if plan else 'none'
        counts[st] = counts.get(st, 0) + 1
        if status_filter and st != status_filter:
            continue
        prog = K.progress_for(plan) if plan else None
        rows.append({'group': groups[g], 'subject': subjects[s], 'plan': plan, 'progress': prog,
                     'can_create': not plan and K.can_create(user, g, s)})
    order = {'review': 0, 'returned': 1, 'draft': 2, 'none': 3, 'approved': 4}
    rows.sort(key=lambda r: (order.get(r['plan'].status if r['plan'] else 'none', 9) if K.can_review(user) else 0,
                             r['group'].name or '', r['subject'].title or ''))
    all_groups = StudentGroup.active().order_by(StudentGroup.name).all() if role in K.VIEW_ALL_ROLES else []
    return render_template('ktp/index.html', rows=rows, counts=counts, semester=sem, year=year,
                           semesters=K.SEMESTERS, years=_year_options(year), statuses=K.STATUSES,
                           status_filter=status_filter, group_filter=group_filter, groups=all_groups,
                           is_reviewer=K.can_review(user))


@ktp_bp.route('/create', methods=['POST'])
@login_required
def create():
    user = current_user()
    sem, year = _sem_args()
    group_id = request.form.get('group_id', type=int)
    subject_id = request.form.get('subject_id', type=int)
    if not group_id or not subject_id or not db.session.get(StudentGroup, group_id) \
            or not db.session.get(Subject, subject_id):
        abort(400)
    if not K.can_create(user, group_id, subject_id):
        abort(403)
    plan = K.find_plan(group_id, subject_id, sem, year)
    if not plan:
        teacher_id = user.teacher_id if (user.teacher_id and (group_id, subject_id) in teacher_pairs(user.teacher_id)) \
            else K.teacher_for_pair(group_id, subject_id)
        plan = ThematicPlan(group_id=group_id, subject_id=subject_id, teacher_id=teacher_id,
                            semester=sem, academic_year=year, status='draft', created_by=user.id)
        db.session.add(plan)
        db.session.commit()
    return redirect(_plan_url(plan))


# ── Редактор ─────────────────────────────────────────────────────────────────

def _items_json(plan):
    out = []
    for it in K.plan_items(plan):
        it = dict(it)
        it['planned_date'] = it['planned_date'].isoformat() if it.get('planned_date') else ''
        out.append(it)
    return out


@ktp_bp.route('/<int:plan_id>')
@login_required
def edit(plan_id):
    user, plan = _get_plan(plan_id)
    d_from, d_to = K.plan_period(plan.semester, plan.academic_year)
    progress = K.progress_for(plan)
    copy_targets = []
    if K.can_edit_plan(user, plan) or K.can_review(user) or (user.teacher_id and plan.teacher_id == user.teacher_id):
        if K.can_review(user):
            cand = set(db.session.query(Workload.group_id, Workload.subject_id)
                       .filter(Workload.subject_id == plan.subject_id, Workload.group_id.isnot(None)).distinct().all())
            cand |= set(db.session.query(TimetableEntry.group_id, TimetableEntry.subject_id)
                        .filter(TimetableEntry.subject_id == plan.subject_id).distinct().all())
        else:
            cand = {p for p in teacher_pairs(user.teacher_id) if p[1] == plan.subject_id} if user.teacher_id else set()
        gids = {g for g, _ in cand if g and g != plan.group_id}
        if gids:
            taken = {p.group_id for p in ThematicPlan.query.filter(
                ThematicPlan.subject_id == plan.subject_id, ThematicPlan.semester == plan.semester,
                ThematicPlan.academic_year == plan.academic_year, ThematicPlan.group_id.in_(gids)).all()}
            copy_targets = [{'id': g.id, 'name': g.name, 'taken': g.id in taken}
                            for g in StudentGroup.query.filter(StudentGroup.id.in_(gids)).order_by(StudentGroup.name)]
    return render_template('ktp/edit.html', plan=plan, items=_items_json(plan), progress=progress,
                           editable=K.can_edit_plan(user, plan), reviewer=K.can_review(user),
                           is_owner=bool(user.teacher_id and plan.teacher_id == user.teacher_id),
                           statuses=K.STATUSES, lesson_types=K.LESSON_TYPES,
                           control_types=K.CONTROL_TYPES, self_types=K.SELF_TYPES,
                           semester_label=K.SEMESTERS.get(plan.semester, plan.semester),
                           d_from=d_from, d_to=d_to, pair_hours=K.PAIR_HOURS,
                           workload_hours=K.workload_hours(plan.group_id, plan.subject_id, plan.semester),
                           copy_targets=copy_targets, institution_type=_inst_type())


def _inst_type():
    try:
        from utils.terminology import get_institution_type
        return get_institution_type()
    except Exception:
        return ''


def _err(msg, code=400):
    return jsonify({'ok': False, 'error': msg}), code


@ktp_bp.route('/<int:plan_id>/items', methods=['POST'])
@login_required
def save(plan_id):
    user = current_user()
    plan = db.session.get(ThematicPlan, plan_id) or abort(404)
    if not K.can_edit_plan(user, plan):
        return _err('Нет прав на изменение этого КТП (возможно, он уже на проверке или утверждён)', 403)
    data = request.get_json(silent=True) or {}
    items, errors = K.clean_items(data.get('items'))
    if errors:
        return _err('; '.join(errors[:5]))
    own_ids = {i.id for i in plan.items}
    for it in items:
        if it.get('id') and it['id'] not in own_ids:
            it['id'] = None
    K.save_items(plan, items)
    if plan.status == 'approved' and user.role_name in K.EDIT_ALL_ROLES:
        plan.review_comment = None
    db.session.commit()
    return jsonify({'ok': True, 'items': _items_json(plan), 'progress': _progress_json(plan)})


def _progress_json(plan):
    p = K.progress_for(plan)
    return {k: p[k] for k in ('total_hours', 'auditory_hours', 'self_hours', 'done_hours', 'percent',
                              'expected_hours', 'lag_hours')}


# ── Статусы ──────────────────────────────────────────────────────────────────

@ktp_bp.route('/<int:plan_id>/status', methods=['POST'])
@login_required
def status(plan_id):
    user, plan = _get_plan(plan_id)
    action = request.form.get('action')
    comment = (request.form.get('comment') or '').strip()[:2000]
    reviewer = K.can_review(user)
    owner = bool(user.teacher_id and plan.teacher_id == user.teacher_id) or K.can_edit_plan(user, plan)
    title = _plan_title(plan)
    now = datetime.now(timezone.utc)

    if action == 'submit' and plan.status in ('draft', 'returned') and (owner or reviewer):
        if not any(i.kind == 'topic' for i in plan.items):
            flash('Добавьте темы и сохраните КТП перед отправкой.', 'warning')
            return redirect(_plan_url(plan))
        plan.status, plan.submitted_at = 'review', now
        K.notify(K.methodist_user_ids(), 'КТП на проверку', f'{title}: КТП отправлен на утверждение.', _plan_url(plan))
        flash('КТП отправлен методисту на утверждение.', 'success')
    elif action == 'approve' and reviewer and plan.status in ('review', 'draft', 'returned'):
        plan.status, plan.approved_by, plan.approved_at = 'approved', user.id, now
        plan.review_comment = comment or None
        K.notify(K.teacher_user_ids(plan.teacher_id), 'КТП утверждён', f'{title}: КТП утверждён.', _plan_url(plan))
        flash('КТП утверждён.', 'success')
    elif action == 'return' and reviewer and plan.status in ('review', 'approved'):
        if not comment:
            flash('Укажите, что нужно исправить.', 'warning')
            return redirect(_plan_url(plan))
        plan.status, plan.review_comment = 'returned', comment
        plan.approved_by = plan.approved_at = None
        K.notify(K.teacher_user_ids(plan.teacher_id), 'КТП на доработку',
                 f'{title}: {comment[:300]}', _plan_url(plan))
        flash('КТП возвращён на доработку.', 'success')
    elif action == 'withdraw' and plan.status == 'review' and (owner or reviewer):
        plan.status = 'draft'
        flash('КТП отозван с проверки и снова доступен для правки.', 'success')
    else:
        abort(400)
    db.session.commit()
    return redirect(_plan_url(plan))


@ktp_bp.route('/<int:plan_id>/delete', methods=['POST'])
@login_required
def delete(plan_id):
    user, plan = _get_plan(plan_id)
    if not (K.can_review(user) or (K.can_edit_plan(user, plan) and plan.status in ('draft', 'returned'))):
        abort(403)
    from models import LessonRecord
    ids = [i.id for i in plan.items]
    if ids:
        LessonRecord.query.filter(LessonRecord.ktp_item_id.in_(ids)) \
            .update({LessonRecord.ktp_item_id: None}, synchronize_session=False)
    sem, year = plan.semester, plan.academic_year
    db.session.delete(plan)
    db.session.commit()
    flash('КТП удалён.', 'success')
    return redirect(url_for('ktp.index', semester=sem, year=year))


# ── Копирование ──────────────────────────────────────────────────────────────

@ktp_bp.route('/<int:plan_id>/copy', methods=['POST'])
@login_required
def copy(plan_id):
    user, plan = _get_plan(plan_id)
    targets = [int(x) for x in request.form.getlist('group_ids') if str(x).isdigit()]
    items = K.plan_items(plan)
    made, skipped = [], []
    for gid in targets:
        group = db.session.get(StudentGroup, gid)
        if not group or gid == plan.group_id or not K.can_create(user, gid, plan.subject_id):
            skipped.append(group.name if group else str(gid))
            continue
        if K.find_plan(gid, plan.subject_id, plan.semester, plan.academic_year):
            skipped.append(group.name)
            continue
        teacher_id = user.teacher_id if (user.teacher_id and (gid, plan.subject_id) in teacher_pairs(user.teacher_id)) \
            else K.teacher_for_pair(gid, plan.subject_id)
        new = ThematicPlan(group_id=gid, subject_id=plan.subject_id, teacher_id=teacher_id,
                           semester=plan.semester, academic_year=plan.academic_year,
                           status='draft', created_by=user.id)
        db.session.add(new)
        db.session.flush()
        K.save_items(new, [dict(i, id=None, planned_date=None) for i in items])
        made.append(group.name)
    db.session.commit()
    if made:
        flash('Создан черновик КТП для групп: ' + ', '.join(made) + '. Даты по плану не копируются — '
              'расставьте их по расписанию каждой группы.', 'success')
    if skipped:
        flash('Пропущены (КТП уже есть или нет прав): ' + ', '.join(skipped), 'warning')
    return redirect(_plan_url(plan))


# ── Даты по расписанию ───────────────────────────────────────────────────────

@ktp_bp.route('/<int:plan_id>/autodates', methods=['POST'])
@login_required
def autodates(plan_id):
    user = current_user()
    plan = db.session.get(ThematicPlan, plan_id) or abort(404)
    if not K.can_edit_plan(user, plan):
        return _err('Нет прав на изменение этого КТП', 403)
    data = request.get_json(silent=True) or {}
    items, errors = K.clean_items(data.get('items'))
    if errors:
        return _err('; '.join(errors[:5]))
    d_from, d_to = K.plan_period(plan.semester, plan.academic_year)
    start = None
    if data.get('start'):
        try:
            start = date.fromisoformat(str(data['start']))
        except ValueError:
            return _err('Неверная дата начала')
    entries = [{'lesson_date': e.lesson_date, 'is_recurring': e.is_recurring, 'day_of_week': e.day_of_week,
                'lesson_number': e.lesson_number, 'week_type': e.week_type}
               for e in TimetableEntry.query.filter_by(group_id=plan.group_id, subject_id=plan.subject_id).all()
               if not e.is_recurring or K.semester_matches(e.semester, plan.semester)]
    if not entries:
        return _err('В расписании нет занятий этой группы по этой дисциплине — даты не из чего расставить.')
    holidays = [(h.date_start, h.date_end) for h in Holiday.query.filter_by(is_day_off=True).all()]
    slots = K.timetable_slots(entries, holidays, d_from, d_to, start)
    dates, missing = K.assign_dates(items, slots)
    return jsonify({'ok': True, 'dates': [d.isoformat() if d else '' for d in dates],
                    'slots': len(slots), 'missing_pairs': missing})


# ── Excel ────────────────────────────────────────────────────────────────────

XLSX_MIME = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'


@ktp_bp.route('/template.xlsx')
@login_required
def template():
    data = K.build_xlsx(['Календарно-тематический план', 'Группа: ____   Дисциплина: ____   Семестр: ____'], [])
    return send_file(BytesIO(data), mimetype=XLSX_MIME, as_attachment=True, download_name='KTP_shablon.xlsx')


@ktp_bp.route('/<int:plan_id>/export.xlsx')
@login_required
def export(plan_id):
    user, plan = _get_plan(plan_id)
    st = K.STATUSES.get(plan.status, (plan.status,))[0]
    lines = ['Календарно-тематический план',
             f'Дисциплина: {plan.subject.title}',
             f'Группа: {plan.group.name}   ·   {K.SEMESTERS.get(plan.semester, "")} {plan.academic_year}',
             f'Преподаватель: {plan.teacher.name if plan.teacher else "—"}   ·   Статус: {st}']
    data = K.build_xlsx(lines, K.plan_items(plan))
    name = f'KTP_{plan.group.name}_{plan.subject.title}'[:80]
    name = ''.join(c if c.isalnum() or c in '-_' else '_' for c in name) + '.xlsx'
    return send_file(BytesIO(data), mimetype=XLSX_MIME, as_attachment=True, download_name=name)


@ktp_bp.route('/<int:plan_id>/import', methods=['POST'])
@login_required
def import_xlsx(plan_id):
    """Разбирает загруженный файл и возвращает строки в редактор (без сохранения)."""
    user = current_user()
    plan = db.session.get(ThematicPlan, plan_id) or abort(404)
    if not K.can_edit_plan(user, plan):
        return _err('Нет прав на изменение этого КТП', 403)
    f = request.files.get('file')
    if not f or not f.filename.lower().endswith(('.xlsx', '.xlsm')):
        return _err('Нужен файл Excel .xlsx (старый формат .xls сохраните как .xlsx)')
    raw = f.read(MAX_UPLOAD + 1)
    if len(raw) > MAX_UPLOAD:
        return _err('Файл больше 2 МБ')
    try:
        items, warnings = K.read_xlsx(BytesIO(raw))
    except Exception:
        return _err('Не удалось прочитать файл. Проверьте, что это книга Excel .xlsx.')
    if not items:
        return _err('; '.join(warnings) or 'В файле нет строк КТП')
    return jsonify({'ok': True, 'items': items, 'warnings': warnings[:20]})


# ── Из РПД (3.7.8) ───────────────────────────────────────────────────────────

@ktp_bp.route('/<int:plan_id>/rpd-options')
@login_required
def rpd_options(plan_id):
    """РПД этой дисциплины с темами нужного семестра — для выбора в окне «Из РПД»."""
    from utils import ktp_rpd as KR
    from utils.rpd import STATUS as RS
    user = current_user()
    plan = db.session.get(ThematicPlan, plan_id) or abort(404)
    if not K.can_edit_plan(user, plan):
        return _err('Нет прав на изменение этого КТП', 403)
    opts = KR.candidates(plan)
    for o in opts:
        o['status_label'] = RS.get(o['status'], (o['status'],))[0]
    sems, _ = KR.plan_semesters(plan)
    return jsonify({'ok': True, 'options': opts[:30], 'plan_sems': sorted(sems),
                    'workload': K.workload_hours(plan.group_id, plan.subject_id, plan.semester)})


@ktp_bp.route('/<int:plan_id>/from-rpd', methods=['POST'])
@login_required
def from_rpd(plan_id):
    """Строки КТП из выбранной РПД — в редактор (без сохранения, как загрузка из Excel)."""
    from models import Rpd
    from utils import ktp_rpd as KR
    user = current_user()
    plan = db.session.get(ThematicPlan, plan_id) or abort(404)
    if not K.can_edit_plan(user, plan):
        return _err('Нет прав на изменение этого КТП', 403)
    data = request.get_json(silent=True) or {}
    try:
        rid, sem = int(data.get('rpd_id')), int(data.get('sem') or 0)
    except (TypeError, ValueError):
        return _err('Не выбрана РПД')
    if not any(o['rpd_id'] == rid and o['sem'] == sem for o in KR.candidates(plan)):
        return _err('Эта РПД не подходит к дисциплине КТП')
    rpd = db.session.get(Rpd, rid) or abort(404)
    items = KR.to_items(rpd, sem, per_pair=bool(data.get('per_pair', True)), with_self=bool(data.get('with_self')),
                        pair_hours=K.PAIR_HOURS)
    if not any(i['kind'] == 'topic' for i in items):
        return _err('В РПД нет тем с часами аудиторных занятий для этого семестра')
    aud = sum(i['hours'] for i in items if i['kind'] == 'topic' and i['lesson_type'] != 'Самостоятельная работа')
    wl = K.workload_hours(plan.group_id, plan.subject_id, plan.semester)
    warnings = []
    if wl and abs(wl - aud) >= 2:
        warnings.append(f'Аудиторных часов в РПД — {aud}, по нагрузке группы — {wl}. Проверьте, тот ли семестр выбран.')
    return jsonify({'ok': True, 'items': items, 'warnings': warnings,
                    'info': f'РПД «{rpd.title}», {sem} семестр: тем {sum(1 for i in items if i["kind"] == "topic")}, аудиторных часов {aud}'})


# ── Для журнала ──────────────────────────────────────────────────────────────

def journal_ktp_context(group_id, subject_id, d_from):
    """КТП для сетки журнала: прогресс и список ещё не пройденных тем для выбора в окне занятия."""
    sem, year = K.semester_of(d_from)
    plan = K.find_plan(group_id, subject_id, sem, year)
    if not plan:
        return None
    items = K.plan_items(plan)
    prog = K.plan_progress(items, K.done_by_item(plan))
    topics = []
    for it in items:
        if not K.is_auditory(it):
            continue
        covered = prog['covered'].get(it['id'], 0)
        topics.append({'id': it['id'], 'title': it['title'], 'homework': it['homework'],
                       'hours': it['hours'], 'covered': covered, 'done': covered >= it['hours'],
                       'control': it['lesson_type'] in K.CONTROL_TYPES,
                       'lesson_type': it['lesson_type'],
                       'planned_date': it['planned_date'].isoformat() if it['planned_date'] else ''})
    return {'plan': plan, 'progress': prog, 'topics': topics,
            'next_id': prog['next_item']['id'] if prog['next_item'] else None,
            'status_label': K.STATUSES.get(plan.status, (plan.status, 'secondary'))}
