"""«Люди» (3.7.13): один раздел вместо «Пользователей» и «Преподавателей».

Список всех, фильтры, поиск, добавление, массовые действия: создать вход, новый пароль, заблокировать,
разблокировать. Пароли выдаются файлом CSV (при первом входе человек меняет пароль на свой).
"""
import csv
import io
from datetime import datetime

from flask import Blueprint, flash, redirect, render_template, request, send_file, session, url_for

from decorators import login_required
from extensions import db

people_bp = Blueprint('people', __name__, url_prefix='/people')


def _me():
    from models import User
    return db.session.get(User, session.get('user_id') or 0)


def _guard():
    me = _me()
    if not me or me.role_name not in ('admin', 'methodist'):
        flash('Раздел «Люди» доступен администратору и методисту', 'warning')
        return None, redirect(url_for('auth.dashboard_by_role'))
    return me, None


@people_bp.route('/')
@login_required
def index():
    from models import Department, Role
    me, back = _guard()
    if back:
        return back
    from utils import people as P
    rows, counts = P.build(me.role_name)
    roles = []
    if me.role_name == 'admin':
        try:
            from utils.terminology import role_label
        except Exception:
            def role_label(n):
                return n
        roles = [(r.name, role_label(r.name)) for r in Role.query.order_by(Role.name).all() if r.name not in ('teacher',)]
    return render_template('people/index.html', rows=rows, counts=counts, is_admin=me.role_name == 'admin', me_id=me.id,
                           departments=Department.query.order_by(Department.name).all(), roles=roles,
                           invite=_invite_status(me.id),
                           f=request.args.get('f') or 'all', q=request.args.get('q') or '')


def _invite_status(uid):
    try:
        from utils.invites import status
        return status(uid)
    except Exception:
        return None


def _csv(rows, name):
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=';')
    w.writerow(['ФИО', 'Логин', 'Пароль', 'Что сделано'])
    w.writerows(sorted(rows))
    resp = send_file(io.BytesIO(buf.getvalue().encode('utf-8-sig')), as_attachment=True,
                     download_name=f'{name}_{datetime.now():%Y%m%d_%H%M}.csv', mimetype='text/csv')
    resp.headers['Cache-Control'] = 'no-store'
    return resp


@people_bp.route('/bulk', methods=['POST'])
@login_required
def bulk():
    from models import SystemLog, Teacher, User
    from utils import people as P
    from utils import teacher_profile as TP
    from utils.users_list import new_password
    me, back = _guard()
    if back:
        return back
    try:
        from utils.demo import is_demo
        if is_demo():
            flash('В демо-версии массовые действия недоступны', 'warning')
            return redirect(url_for('people.index'))
    except Exception:
        pass
    action = request.form.get('action')
    ids = request.form.getlist('ids')
    tids = {int(x[1:]) for x in ids if x[:1] == 't' and x[1:].isdigit()}
    uids = {int(x[1:]) for x in ids if x[:1] == 'u' and x[1:].isdigit()}
    teachers = Teacher.query.filter(Teacher.id.in_(tids)).all() if tids else []
    # учётные записи выбранных: свои строки и входы выбранных преподавателей
    users = User.query.filter(User.id.in_(uids)).all() if uids else []
    for t in teachers:
        if t.user_account and t.user_account not in users:
            users.append(t.user_account)
    from utils import branches as B
    lb = B.locked_branch_id()                                # 3.7.16: сотрудник филиала — только свой филиал
    skipped = [u for u in users if not P.can_manage_user(me.role_name, u) or u.id == me.id
               or (lb is not None and (u.role_name or '') not in P.TEACHER_ROLES and u.branch_id != lb)]
    users = [u for u in users if u not in skipped]
    back = redirect(url_for('people.index', f=request.form.get('f') or None))
    out, done = [], 0
    if action == 'create':
        for t in teachers:
            if t.user_account or t.name == P.PLACEHOLDER:
                continue
            login, pwd = TP.create_account(t)
            out.append([t.name, login, pwd, 'создан вход'])
            done += 1
        if not done:
            flash('У выбранных уже есть вход — выберите тех, у кого «нет входа»', 'info')
            return back
    elif action == 'reset':
        for u in users:
            pwd = new_password()
            u.set_password(pwd)
            if hasattr(u, 'must_change_password'):
                u.must_change_password = True
            out.append([u.full_name or u.username, u.username, pwd, 'новый пароль'])
            done += 1
    elif action == 'invite':
        return _invite(me, teachers, users, skipped, back)
    elif action in ('block', 'unblock'):
        if action == 'block':
            left = User.query.filter(User.role == 'admin', User.is_active.is_(True),
                                     ~User.id.in_([u.id for u in users] or [0])).count()
            if left == 0:
                flash('Нельзя заблокировать всех администраторов', 'danger')
                return back
        for u in users:
            u.is_active = action == 'unblock'
            done += 1
    else:
        flash('Выберите действие', 'warning')
        return back
    if not done:
        flash('Среди выбранных нет учётных записей, которые вы можете менять', 'warning')
        return back
    label = {'create': 'Созданы входы', 'reset': 'Выданы новые пароли', 'block': 'Заблокировано', 'unblock': 'Разблокировано'}[action]
    db.session.add(SystemLog(user_id=me.id, action='people_' + action, resource_type='user',
                             details=f'{label}: {done}' + (': ' + ', '.join(r[1] for r in out))[:400] if out else f'{label}: {done}',
                             ip_address=request.remote_addr))
    db.session.commit()
    if out:
        return _csv(out, 'logins' if action == 'create' else 'passwords')
    flash(f'{label}: {done}' + (f'. Пропущено (нет прав или своя запись): {len(skipped)}' if skipped else ''), 'success')
    return back


def _invite(me, teachers, users, skipped, back):
    """3.7.30: приглашения по почте. Нет входа — создаём (стартовый пароль никому не показывается),
    затем письмо со ссылкой, по которой человек сам задаёт пароль. Отправка — в фоне."""
    from flask import current_app
    from models import SystemLog, Teacher, User
    from utils import invites as INV
    from utils import people as P
    from utils import teacher_profile as TP
    from utils.email import mail_ready, _is_cloud_plan
    if not mail_ready():
        flash('Почта не настроена: «Система → Настройки → Почта». Пока можно выдать вход файлом.', 'warning')
        return back
    created = 0
    for t in teachers:
        if t.user_account or t.name == P.PLACEHOLDER:
            continue
        TP.create_account(t)
        created += 1
    db.session.flush()
    pool = {u.id: u for u in users}
    for t in teachers:
        u = User.query.filter_by(teacher_id=t.id).first()
        if u and u.id not in pool and P.can_manage_user(me.role_name, u) and u.id != me.id:
            pool[u.id] = u
    already, pairs = [], []
    for u in pool.values():
        if not u.is_active:
            continue
        if P.state(u) == 'active':
            already.append(u.full_name or u.username)
            continue
        t = db.session.get(Teacher, u.teacher_id) if u.teacher_id else None
        pairs.append((u, t))
    letters, no_mail = INV.prepare(pairs)
    later = []
    if _is_cloud_plan() and len(letters) > 190:              # облачная почта: не больше 200 писем в сутки
        later = [x[5] for x in letters[190:]]
        letters = letters[:190]
    msg = []
    if letters:
        db.session.add(SystemLog(user_id=me.id, action='people_invite', resource_type='user',
                                 details=f'Приглашения отправляются: {len(letters)}', ip_address=request.remote_addr))
    db.session.commit()
    if letters:
        INV.send_in_background(current_app._get_current_object(), letters, me.id)
        msg.append(f'Отправляю приглашения: {len(letters)} (около {max(1, round(len(letters) * INV.PAUSE / 60))} мин)')
    if created:
        msg.append(f'создано входов: {created}')
    if no_mail:
        msg.append(f'без email — не отправлено {len(no_mail)}: ' + ', '.join(no_mail[:5]) + (' …' if len(no_mail) > 5 else '')
                   + ' (впишите email в карточку или выдайте вход файлом)')
    if already:
        msg.append(f'уже работают в системе — пропущено {len(already)}')
    if later:
        msg.append(f'ещё {len(later)} — завтра: лимит облачной почты 200 писем в сутки')
    if skipped:
        msg.append(f'нет прав или своя запись — пропущено {len(skipped)}')
    flash('. '.join(m[0].upper() + m[1:] for m in msg[:1]) + ('; ' + '; '.join(msg[1:]) if msg[1:] else '') if msg
          else 'Некого приглашать', 'success' if letters else 'warning')
    return back
