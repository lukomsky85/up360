"""Замены в расписании (3.2.99): список на ближайшие дни, назначение замены или отмены пары."""
from datetime import date, timedelta

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from decorators import login_required
from extensions import db
from utils import substitutions as SB
from utils.journal import current_user

substitutions_bp = Blueprint('substitutions', __name__, url_prefix='/substitutions')
EDIT_ROLES = ('admin', 'dispatcher', 'methodist', 'dean')


def _parse_date(v, default=None):
    try:
        return date.fromisoformat(v)
    except (TypeError, ValueError):
        return default


@substitutions_bp.route('/')
@login_required
def index():
    from models import Substitution, Teacher, Auditorium, Subject
    user = current_user()
    if not user:
        abort(403)
    can_edit = user.role_name in EDIT_ROLES
    day = _parse_date(request.args.get('date'), date.today())
    mine = request.args.get('mine') == '1' or (not can_edit and user.teacher_id)
    q = Substitution.query.filter(Substitution.date >= date.today() - timedelta(days=7))
    if mine and user.teacher_id:
        q = q.filter((Substitution.teacher_id == user.teacher_id) | (Substitution.new_teacher_id == user.teacher_id))
    subs = q.order_by(Substitution.date, Substitution.lesson_number).limit(300).all()
    ctx = dict(subs=subs, can_edit=can_edit, day=day, mine=bool(mine), current_teacher_id=user.teacher_id, today=date.today(), weekdays=SB.WEEKDAYS)
    if can_edit:
        entries = SB.day_entries(day)
        existing = {(s.group_id, s.lesson_number): s for s in Substitution.query.filter_by(date=day).all()}
        busy = {n: SB.busy_teachers(day, n) for n in {e.lesson_number for e in entries}}
        ctx.update(entries=entries, existing=existing, busy=busy,
                   teachers=Teacher.query.order_by(Teacher.name).all(),
                   auditoriums=Auditorium.query.order_by(Auditorium.number).all(),
                   subjects=Subject.query.order_by(Subject.title).all())
    return render_template('substitutions/index.html', **ctx)


@substitutions_bp.route('/create', methods=['POST'])
@login_required
def create():
    from models import Substitution, TimetableEntry
    user = current_user()
    if not user or user.role_name not in EDIT_ROLES:
        abort(403)
    day = _parse_date(request.form.get('date'))
    entry = db.session.get(TimetableEntry, request.form.get('entry_id', type=int) or 0)
    back = url_for('substitutions.index', date=day.isoformat() if day else None)
    if not day or not entry:
        flash('Выберите дату и пару', 'warning'); return redirect(back)
    if entry not in SB.day_entries(day):
        flash('В этот день у группы нет такой пары по расписанию', 'warning'); return redirect(back)
    kind = 'cancel' if request.form.get('new_teacher_id') == 'cancel' else 'replace'
    new_tid = None if kind == 'cancel' else request.form.get('new_teacher_id', type=int)
    if kind == 'replace':
        if not new_tid:
            flash('Выберите, кто проведёт пару, или «Пара отменяется»', 'warning'); return redirect(back)
        if new_tid == entry.teacher_id:
            flash('Заменяющий совпадает с преподавателем по расписанию', 'warning'); return redirect(back)
        if new_tid in SB.busy_teachers(day, entry.lesson_number):
            flash('Этот преподаватель в это время ведёт другую пару', 'warning'); return redirect(back)
    sub = Substitution.query.filter_by(group_id=entry.group_id, date=day, lesson_number=entry.lesson_number).first()
    prev_new = sub.new_teacher_id if sub else None
    if not sub:
        sub = Substitution(group_id=entry.group_id, date=day, lesson_number=entry.lesson_number)
        db.session.add(sub)
    sub.timetable_id, sub.subject_id, sub.teacher_id = entry.id, entry.subject_id, entry.teacher_id
    sub.kind, sub.new_teacher_id = kind, new_tid
    sub.new_subject_id = (request.form.get('new_subject_id', type=int) or None) if kind == 'replace' else None
    if sub.new_subject_id == entry.subject_id:
        sub.new_subject_id = None
    sub.new_auditorium_id = request.form.get('new_auditorium_id', type=int) or None
    sub.reason = (request.form.get('reason') or '').strip()[:300] or None
    sub.created_by = user.id
    db.session.flush()
    SB.apply_to_lessons(sub, prev_new)
    db.session.commit()
    SB.notify(sub, 'created')
    flash(SB.describe(sub), 'success')
    return redirect(back)


@substitutions_bp.route('/<int:sid>/delete', methods=['POST'])
@login_required
def delete(sid):
    from models import Substitution
    user = current_user()
    if not user or user.role_name not in EDIT_ROLES:
        abort(403)
    sub = db.session.get(Substitution, sid) or abort(404)
    day = sub.date
    prev_new = sub.new_teacher_id
    SB.notify(sub, 'deleted')
    sub.kind, sub.new_teacher_id = 'restore', None
    SB.apply_to_lessons(sub, prev_new)
    db.session.delete(sub)
    db.session.commit()
    flash('Замена снята — пара идёт по расписанию', 'success')
    return redirect(url_for('substitutions.index', date=day.isoformat()))


@substitutions_bp.app_template_global('upcoming_substitutions')
def _upcoming_substitutions(group_id=None, teacher_id=None):
    """Для публичного расписания группы и преподавателя."""
    return SB.upcoming(group_id=group_id, teacher_id=teacher_id)
