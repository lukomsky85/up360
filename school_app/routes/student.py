"""Личный кабинет студента (3.7.25) и выдача входов студентам; 3.7.33 — входы родителям и вечерняя сводка."""
import csv
import io
import os
from datetime import date, datetime, timedelta
from functools import wraps

from flask import Blueprint, flash, redirect, render_template, request, send_file, session, url_for

from decorators import login_required
from extensions import db
from utils import student_portal as SP

student_bp = Blueprint('student', __name__, url_prefix='/my')


def student_required(f):
    @wraps(f)
    def inner(*a, **kw):
        role = session.get('role_name') or ''
        if role not in SP.VIEWERS:
            return redirect(url_for('auth.dashboard_by_role'))
        st = SP.viewed_student(session.get('user_id'), role, session.get(SP.CHILD_KEY))
        if st is None:
            return render_template('student/unlinked.html'), 200
        return f(st, *a, **kw)
    return inner


def _ctx(st, **kw):
    g = st.group
    viewer = session.get('role_name') or SP.ROLE
    kw.update(st=st, group=g, first_name=(st.full_name.split() + [''])[1] or st.full_name, viewer=viewer,
              children=SP.children_of(session.get('user_id')) if viewer == SP.PARENT else [])
    return kw


@student_bp.route('/child/<int:sid>')
@login_required
def child(sid):
    """Родитель с несколькими детьми выбирает, чей кабинет смотреть."""
    if (session.get('role_name') or '') == SP.PARENT and any(k.id == sid for k in SP.children_of(session.get('user_id'))):
        session[SP.CHILD_KEY] = sid
    return redirect(url_for('student.home'))


@student_bp.route('/')
@login_required
@student_required
def home(st):
    return render_template('student/home.html', **_ctx(st, d=SP.home(st), active='home'))


@student_bp.route('/schedule')
@login_required
@student_required
def schedule(st):
    off = max(-20, min(request.args.get('w', type=int) or 0, 20))
    return render_template('student/schedule.html', **_ctx(st, wk=SP.week(st.group_id, off), active='schedule'))


@student_bp.route('/grades')
@login_required
@student_required
def grades(st):
    from utils.study_year import period_range
    p = request.args.get('period')
    code, label, d0, d1 = period_range(p if p in ('autumn', 'spring', 'year') else None)
    return render_template('student/grades.html', **_ctx(st, m=SP.marks(st, d0, d1), period=code, period_label=label,
                                                         active='grades'))


@student_bp.route('/homework')
@login_required
@student_required
def homework(st):
    from utils import homework_submit as HS
    items = SP.homework(st.group_id)
    subs = HS.for_student(st.id, {h['id'] for h in items})
    shown = set(subs)
    older = [r for r in HS.recent(st.id) if r['lesson_record_id'] not in shown]
    for h in items:
        h['sub'] = subs.get(h['id'])
        h['late'] = h['date'] < date.today() - timedelta(days=HS.LATE_DAYS)
    return render_template('student/homework.html', **_ctx(st, items=items, older=older, STATUS=HS.STATUS, human_size=HS.human_size,
                                                             max_mb=HS.MAX_SIZE // 1024 // 1024,
                                                             can_send=(session.get('role_name') == SP.ROLE), active='homework'))


@student_bp.route('/homework/submit', methods=['POST'])
@login_required
@student_required
def homework_submit(st):
    """3.7.34: студент сдаёт работу по заданию."""
    from models import LessonRecord
    from utils import homework_submit as HS
    from utils.demo import is_demo
    if session.get('role_name') != SP.ROLE:
        flash('Сдать работу может только сам студент', 'warning')
    elif is_demo():
        flash('В демо-версии файлы не загружаются. Посмотрите, как преподаватель проверяет работы, под входом «Преподаватель».', 'info')
    else:
        rec = db.session.get(LessonRecord, request.form.get('record', type=int) or 0)
        ok, text = HS.submit(st, rec, request.files.get('file'), request.form.get('comment'))
        flash(text, 'success' if ok else 'warning')
    return redirect(url_for('student.homework') + '#hw-' + str(request.form.get('record', type=int) or ''))


@student_bp.route('/homework/file/<int:sub_id>')
@login_required
@student_required
def homework_file(st, sub_id):
    from flask import abort, send_file
    from utils import homework_submit as HS
    sub = HS.get(sub_id)
    if not sub or sub['student_id'] != st.id or not os.path.exists(HS.path_of(sub)):
        abort(404)
    return send_file(HS.path_of(sub), as_attachment=True, download_name=sub['file_name'] or 'work')


@student_bp.route('/record')
@login_required
@student_required
def record(st):
    return render_template('student/record.html', **_ctx(st, rb=SP.record_book(st), active='record'))


# ── Выдача входов студентам (сотрудники) ─────────────────────────────────────

def _issuer():
    from models import User
    me = db.session.get(User, session.get('user_id') or 0)
    if not me or (me.role_name or '') not in SP.ISSUERS:
        flash('Выдавать входы студентам могут администратор, деканат и методист', 'warning')
        return None
    return me


@student_bp.route('/accounts')
@login_required
def accounts():
    from models import StudentGroup
    me = _issuer()
    if not me:
        return redirect(url_for('auth.dashboard_by_role'))
    groups = StudentGroup.query.filter(db.or_(StudentGroup.is_archived.is_(False), StudentGroup.is_archived.is_(None))) \
        .order_by(StudentGroup.name).all()
    gid = request.args.get('group', type=int) or (groups[0].id if groups else None)
    group = next((g for g in groups if g.id == gid), None)
    rows = SP.accounts_for_group(group.id) if group else []
    counts = {k: sum(1 for r in rows if r['state'] == k) for k in ('none', 'new', 'ok', 'blocked')}
    stats = {}
    if groups:
        ids = [g.id for g in groups]
        for g_id, total, linked in db.session.execute(db.text(
                f'SELECT group_id, COUNT(*), SUM(CASE WHEN user_id IS NOT NULL THEN 1 ELSE 0 END) FROM students '
                f'WHERE group_id IN ({",".join(str(int(i)) for i in ids)}) GROUP BY group_id')).all():
            stats[g_id] = (total, linked or 0)
    from utils import student_notify as SN
    return render_template('student/accounts.html', groups=groups, group=group, rows=rows, counts=counts, stats=stats,
                           digest_on=SN.enabled(), is_admin=(me.role_name or '') == 'admin')


@student_bp.route('/accounts/digest', methods=['POST'])
@login_required
def digest_toggle():
    from utils import student_notify as SN
    me = _issuer()
    if me and (me.role_name or '') == 'admin':
        on = request.form.get('on') == '1'
        SN.set_enabled(on)
        flash('Вечерняя сводка студентам и родителям ' + ('включена' if on else 'выключена'), 'success')
    return redirect(url_for('student.accounts', group=request.form.get('group', type=int)))


def _csv(rows, name):
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=';')
    w.writerow(['ФИО', 'Группа', 'Логин', 'Пароль', 'Что сделано'])
    w.writerows(rows)
    resp = send_file(io.BytesIO(buf.getvalue().encode('utf-8-sig')), as_attachment=True,
                     download_name=f'{name}_{datetime.now():%Y%m%d_%H%M}.csv', mimetype='text/csv')
    resp.headers['Cache-Control'] = 'no-store'
    return resp


@student_bp.route('/accounts/action', methods=['POST'])
@login_required
def accounts_action():
    from models import Student, SystemLog
    from utils.users_list import new_password
    me = _issuer()
    if not me:
        return redirect(url_for('auth.dashboard_by_role'))
    gid = request.form.get('group', type=int)
    back = redirect(url_for('student.accounts', group=gid))
    try:
        from utils.demo import is_demo
        if is_demo():
            flash('В демо-версии входы студентам не выдаются', 'warning')
            return back
    except Exception:
        pass
    action = request.form.get('action')
    ids = [int(x) for x in request.form.getlist('ids') if x.isdigit()]
    if not ids:
        flash('Отметьте студентов в списке', 'warning')
        return back
    students = Student.query.filter(Student.id.in_(ids)).all()
    out, done = [], 0
    parent_user = None
    if action == 'link_parent':
        from models import User
        login = (request.form.get('parent_login') or '').strip().lower()
        parent_user = User.query.filter(db.func.lower(User.username) == login).first() if login else None
        if not parent_user or (parent_user.role_name or '') != SP.PARENT:
            flash('Не найден вход родителя с таким логином', 'warning')
            return back
    for s in sorted(students, key=lambda x: x.full_name):
        u = SP.user_of(s.id)
        gname = s.group.name if s.group else ''
        if action == 'create':
            if u:
                continue
            login, pwd = SP.create_account(s)
            out.append([s.full_name, gname, login, pwd, 'создан вход']); done += 1
        elif action == 'reset' and u:
            pwd = new_password()
            u.set_password(pwd)
            if hasattr(u, 'must_change_password'):
                u.must_change_password = True
            u.is_active = True
            out.append([s.full_name, gname, u.username, pwd, 'новый пароль']); done += 1
        elif action in ('block', 'unblock') and u:
            u.is_active = action == 'unblock'
            done += 1
        elif action == 'parent':
            pu = SP.parents_of(s.id)
            if pu:
                pwd = new_password()
                pu[0].set_password(pwd)
                if hasattr(pu[0], 'must_change_password'):
                    pu[0].must_change_password = True
                pu[0].is_active = True
                out.append([s.full_name, gname, pu[0].username, pwd, 'новый пароль родителю'])
            else:
                login, pwd = SP.create_parent_account(s)
                out.append([s.full_name, gname, login, pwd, 'создан вход родителю'])
            done += 1
        elif action == 'link_parent':
            if SP.link_parent(parent_user.id, s.id):
                done += 1
    if not done:
        flash('Нечего делать: ' + {'create': 'у выбранных уже есть вход', 'link_parent': 'эти студенты уже привязаны к этому входу'}
              .get(action, 'у выбранных нет входа'), 'info')
        return back
    label = {'create': 'Созданы входы студентам', 'reset': 'Новые пароли студентам', 'block': 'Заблокированы входы студентов',
             'unblock': 'Разблокированы входы студентов', 'parent': 'Входы родителям',
             'link_parent': f'Привязаны к входу родителя {parent_user.username if parent_user else ""}'}.get(action, action)
    db.session.add(SystemLog(user_id=me.id, action='student_accounts_' + str(action), resource_type='user',
                             details=f'{label}: {done}', ip_address=request.remote_addr))
    db.session.commit()
    if out:
        return _csv(out, {'create': 'student_logins', 'parent': 'parent_logins'}.get(action, 'student_passwords'))
    flash(f'{label}: {done}', 'success')
    return back
