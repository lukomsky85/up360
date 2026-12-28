"""Филиалы (3.7.16): список, карточка филиала (реквизиты, руководитель, отделения, сотрудники),
переключатель «какой филиал смотрю» для сотрудников головной организации."""
from urllib.parse import urlparse

from flask import Blueprint, flash, redirect, render_template, request, session, url_for

from decorators import admin_required, login_required
from extensions import db

branches_bp = Blueprint('branches', __name__)

FIELDS = ('name', 'full_name', 'address', 'head_name', 'head_position', 'phone', 'email', 'kpp')


def _head_admin():
    """Филиалами управляет администратор головной организации."""
    from utils import branches as B
    if B.locked_branch_id() is not None:
        flash('Филиалами управляет администратор головной организации', 'warning')
        return redirect(url_for('auth.dashboard_by_role'))
    B.unscoped()
    return None


def _log(action, details):
    from models import SystemLog
    db.session.add(SystemLog(user_id=session.get('user_id'), action=action, resource_type='branch',
                             details=details[:500], ip_address=request.remote_addr))


def _stats():
    from models import Auditorium, Faculty, Student, StudentGroup, TeacherBranch, User
    from utils import branches as B
    out = {}
    fac = dict(db.session.query(Faculty.branch_id, db.func.count(Faculty.id)).group_by(Faculty.branch_id).all())
    grp = dict(db.session.query(Faculty.branch_id, db.func.count(StudentGroup.id)).select_from(StudentGroup)
               .outerjoin(Faculty, Faculty.id == StudentGroup.faculty_id)
               .filter(db.or_(StudentGroup.is_archived.is_(False), StudentGroup.is_archived.is_(None)))
               .group_by(Faculty.branch_id).all())
    stu = dict(db.session.query(Faculty.branch_id, db.func.count(Student.id)).select_from(Student)
               .join(StudentGroup, StudentGroup.id == Student.group_id).outerjoin(Faculty, Faculty.id == StudentGroup.faculty_id)
               .filter(db.or_(Student.status == 'active', Student.status.is_(None))).group_by(Faculty.branch_id).all())
    aud = dict(db.session.query(Auditorium.branch_id, db.func.count(Auditorium.id)).group_by(Auditorium.branch_id).all())
    usr = dict(db.session.query(User.branch_id, db.func.count(User.id)).filter(User.branch_id.isnot(None))
               .group_by(User.branch_id).all())
    tch = dict(db.session.query(TeacherBranch.branch_id, db.func.count(TeacherBranch.id)).group_by(TeacherBranch.branch_id).all())
    for b in B.all_branches():
        out[b.id] = {'faculties': fac.get(b.id, 0), 'groups': grp.get(b.id, 0), 'students': stu.get(b.id, 0),
                     'rooms': aud.get(b.id, 0), 'staff': usr.get(b.id, 0), 'teachers': tch.get(b.id, 0)}
    out[0] = {'faculties': fac.get(None, 0), 'groups': grp.get(None, 0), 'students': stu.get(None, 0),
              'rooms': aud.get(None, 0)}
    return out


@branches_bp.route('/admin/branches')
@login_required
@admin_required
def index():
    back = _head_admin()
    if back:
        return back
    from utils import branches as B
    return render_template('admin/branches.html', branches=B.all_branches(), stats=_stats(), org=B.org_name())


def _form(br):
    from models import Faculty, User
    from utils.terminology import role_label
    staff = User.query.filter(User.branch_id == br.id).order_by(User.full_name).all() if br and br.id else []
    peer = None
    if br and br.id:
        try:
            from utils.sync import peers
            peer = peers().get(br.id)
        except Exception:
            peer = None
    bst = None
    if br and br.id:
        from models import Order
        bst = dict(_stats().get(br.id) or {})
        bst['orders'] = Order.query.filter_by(branch_id=br.id).count()
        bst['empty'] = not any(bst.get(k) for k in ('faculties', 'rooms', 'staff', 'orders'))
    return render_template('admin/branch_form.html', br=br, faculties=Faculty.query.order_by(Faculty.name).all(),
                           staff=staff, role_label=role_label, peer=peer, bst=bst)


def _save(br, is_new):
    from models import Faculty, LessonTime
    vals = {k: (request.form.get(k) or '').strip() for k in FIELDS}
    if not vals['name']:
        flash('Укажите название филиала', 'danger')
        return None
    if vals['kpp'] and not (vals['kpp'].isdigit() and len(vals['kpp']) == 9):
        flash('КПП — 9 цифр', 'danger')
        return None
    for k, v in vals.items():
        setattr(br, k, (v or None) if k != 'name' else v[:120])
    br.is_active = request.form.get('is_active') == '1' or is_new
    br.sort_order = request.form.get('sort_order', type=int) or 0
    if is_new:
        db.session.add(br)
        db.session.flush()
        for lt in LessonTime.query.filter(LessonTime.branch_id.is_(None)).order_by(LessonTime.lesson_number).all():
            db.session.add(LessonTime(lesson_number=lt.lesson_number, start_time=lt.start_time, end_time=lt.end_time,
                                      is_active=lt.is_active, break_duration=lt.break_duration, branch_id=br.id))
    chosen = {int(x) for x in request.form.getlist('faculty_ids') if x.isdigit()}
    moved = 0
    for f in Faculty.query.all():
        if f.id in chosen and f.branch_id != br.id:
            f.branch_id = br.id
            moved += 1
        elif f.id not in chosen and f.branch_id == br.id:
            f.branch_id = None
            moved += 1
    _log('branch_create' if is_new else 'branch_edit',
         f'{"Создан" if is_new else "Изменён"} филиал «{br.name}»' + (f', отделений перенесено: {moved}' if moved else ''))
    db.session.commit()
    return br


@branches_bp.route('/admin/branches/new', methods=['GET', 'POST'])
@login_required
@admin_required
def create():
    back = _head_admin()
    if back:
        return back
    from models import Branch
    br = Branch()
    if request.method == 'POST':
        if _save(br, True):
            flash(f'Филиал «{br.name}» создан. Звонки скопированы из головной организации — их можно изменить, '
                  f'переключившись на филиал', 'success')
            return redirect(url_for('branches.edit', id=br.id))
    return _form(br)


@branches_bp.route('/admin/branches/<int:id>', methods=['GET', 'POST'])
@login_required
@admin_required
def edit(id):
    back = _head_admin()
    if back:
        return back
    from models import Branch
    br = db.session.get(Branch, id)
    if br is None:
        flash('Филиал не найден', 'warning')
        return redirect(url_for('branches.index'))
    if request.method == 'POST':
        if _save(br, False):
            flash('Филиал сохранён', 'success')
            return redirect(url_for('branches.edit', id=br.id))
    return _form(br)


@branches_bp.route('/admin/branches/<int:id>/delete', methods=['POST'])
@login_required
@admin_required
def delete(id):
    back = _head_admin()
    if back:
        return back
    from models import Auditorium, Branch, Faculty, LessonTime, Order, TeacherBranch, User
    br = db.session.get(Branch, id)
    if br is None:
        return redirect(url_for('branches.index'))
    busy = [(Faculty.query.filter_by(branch_id=id).count(), 'отделения'), (Auditorium.query.filter_by(branch_id=id).count(), 'аудитории'),
            (User.query.filter_by(branch_id=id).count(), 'сотрудники'), (Order.query.filter_by(branch_id=id).count(), 'приказы')]
    busy = [f'{w} ({n})' for n, w in busy if n]
    if busy:
        flash('Филиал не удалён: к нему привязаны ' + ', '.join(busy) + '. Перенесите их в головную организацию или '
              'другой филиал, либо отключите филиал', 'warning')
        return redirect(url_for('branches.edit', id=id))
    name = br.name
    LessonTime.query.filter_by(branch_id=id).delete(synchronize_session=False)
    TeacherBranch.query.filter_by(branch_id=id).delete(synchronize_session=False)
    db.session.delete(br)
    if str(session.get('branch_view')) == str(id):
        session.pop('branch_view', None)
    _log('branch_delete', f'Удалён филиал «{name}»')
    db.session.commit()
    flash(f'Филиал «{name}» удалён', 'success')
    return redirect(url_for('branches.index'))


@branches_bp.route('/admin/branches/<int:id>/purge', methods=['POST'])
@login_required
@admin_required
def purge(id):
    """3.7.41: удалить филиал вместе со всеми его данными (после резервной копии)."""
    back = _head_admin()
    if back:
        return back
    from models import Branch
    from utils import branch_ops as BO
    br = db.session.get(Branch, id)
    if br is None:
        return redirect(url_for('branches.index'))
    name = br.name
    if (request.form.get('confirm_name') or '').strip().lower() != name.strip().lower():
        flash('Филиал не удалён: название для подтверждения введено неверно', 'warning')
        return redirect(url_for('branches.edit', id=id) + '#bfGone')
    try:
        res = BO.purge_branch(id)
    except BO.BranchOpError as e:
        flash(f'Филиал не удалён: {e}', 'warning')
        return redirect(url_for('branches.edit', id=id) + '#bfGone')
    except Exception as e:
        from flask import current_app
        current_app.logger.exception('branch purge')
        flash(f'Филиал не удалён, данные не изменились: {e}', 'danger')
        return redirect(url_for('branches.edit', id=id) + '#bfGone')
    if str(session.get('branch_view')) == str(id):
        session.pop('branch_view', None)
    t = res['tables']
    _log('branch_purge', f'Удалён филиал «{name}» с данными: отделений {t.get("faculties", 0)}, групп {t.get("student_groups", 0)}, '
                         f'студентов {t.get("students", 0)}, сотрудников {t.get("users", 0)}; копия {res["backup"]}')
    flash(f'Филиал «{name}» удалён вместе с данными: отделений {t.get("faculties", 0)}, групп {t.get("student_groups", 0)}, '
          f'студентов {t.get("students", 0)}. Резервная копия до удаления — {res["backup"]} (раздел «Резервные копии»).', 'success')
    return redirect(url_for('branches.index'))


@branches_bp.route('/branch-view', methods=['POST'])
@login_required
def switch():
    """Сотрудник головной организации выбирает, какой филиал смотреть."""
    from utils import branches as B
    back = request.form.get('next') or request.referrer or '/'
    u = urlparse(back)
    if u.netloc and u.netloc != request.host:
        back = '/'
    if not B.can_switch():
        flash('Вы закреплены за филиалом — переключение недоступно', 'warning')
        return redirect(back)
    v = (request.form.get('branch') or 'all').strip()
    if v == 'all':
        session.pop(B.SCOPE_KEY, None)
    elif v == '0' or (v.isdigit() and any(b.id == int(v) for b in B.all_branches())):
        session[B.SCOPE_KEY] = v
    else:
        session.pop(B.SCOPE_KEY, None)
    return redirect(back)
