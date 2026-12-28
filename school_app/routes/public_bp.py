"""
routes/public_bp.py — публичное расписание без входа (3.7.3).

/schedule/                  — поиск группы, преподавателя или аудитории
/schedule/group/<id>?d=…    — неделя группы (занятия по датам, с заменами и отменами)
/schedule/teacher/<id>?d=…  — неделя преподавателя
/schedule/room/<id>?d=…     — неделя аудитории
Старые ссылки ?group_id= и ?teacher_id= ведут на новые страницы.
"""
from datetime import datetime, timedelta

from flask import Blueprint, abort, redirect, render_template, request, url_for

public_bp = Blueprint('public', __name__, template_folder='../templates', url_prefix='/schedule')


def _org():
    try:
        from utils.settings import get_setting
        return str(get_setting('org_name') or get_setting('license_customer') or '')
    except Exception:
        return ''


def _monday():
    from utils import schedule as S
    today = S.local_now().date()
    try:
        d = datetime.strptime(request.args.get('d') or '', '%Y-%m-%d').date()
    except ValueError:
        d = today
        if today.isoweekday() == 7:                       # в воскресенье показываем следующую неделю
            d = today + timedelta(days=1)
    return d - timedelta(days=d.weekday()), today


@public_bp.route('/')
@public_bp.route('')
def index():
    from utils import schedule as S
    if request.args.get('group_id', type=int):
        return redirect(url_for('public.by_group', group_id=request.args.get('group_id', type=int)))
    if request.args.get('teacher_id', type=int):
        return redirect(url_for('public.by_teacher', teacher_id=request.args.get('teacher_id', type=int)))
    now = S.local_now()
    groups, teachers, rooms, by_course = S.public_directory(now.date())
    return render_template('public/schedule_index.html', S=S, org=_org(), now=now, odd=S.is_odd(now.date()),
                           groups=groups, teachers=teachers, rooms=rooms, by_course=by_course)


def _view(kind, obj, title, subtitle):
    from utils import schedule as S
    monday, today = _monday()
    now = S.local_now()
    days = S.public_week(kind, obj.id, monday)
    cur, nxt, mins = S.now_next(days, now) if monday <= today <= monday + timedelta(days=6) else (None, None, None)
    this_week = monday <= today <= monday + timedelta(days=6)
    show_beacon = this_week and today.isoweekday() <= 6 and bool(days[today.isoweekday() - 1]['items'])
    sel = request.args.get('day', type=int)
    if not sel:
        sel = today.isoweekday() if monday <= today <= monday + timedelta(days=5) else 1
    return render_template('public/schedule_view.html', S=S, org=_org(), kind=kind, obj=obj, title=title, subtitle=subtitle,
                           days=days, monday=monday, today=today, now=now, show_beacon=show_beacon, odd=S.is_odd(monday), cur=cur, nxt=nxt, mins=mins,
                           sel=min(max(sel, 1), 6), total=sum(len(d['items']) for d in days), timedelta=timedelta,
                           endpoint={'group': 'public.by_group', 'teacher': 'public.by_teacher', 'room': 'public.by_room'}[kind],
                           key={'group': 'group_id', 'teacher': 'teacher_id', 'room': 'room_id'}[kind])


@public_bp.route('/group/<int:group_id>')
def by_group(group_id):
    from models import StudentGroup
    g = StudentGroup.query.get_or_404(group_id)
    sub = ', '.join(x for x in (f'{g.year} курс' if g.year else '', g.specialty or '') if x)
    return _view('group', g, g.name, sub)


@public_bp.route('/teacher/<int:teacher_id>')
def by_teacher(teacher_id):
    from models import Teacher
    t = Teacher.query.get_or_404(teacher_id)
    dep = getattr(t, 'department', None)
    return _view('teacher', t, t.name, dep.name if dep else '')


@public_bp.route('/room/<int:room_id>')
def by_room(room_id):
    from models import Auditorium
    r = Auditorium.query.get_or_404(room_id)
    sub = ', '.join(x for x in (r.building or '', f'{r.capacity} мест' if r.capacity else '') if x)
    return _view('room', r, f'Аудитория {r.number}', sub)
