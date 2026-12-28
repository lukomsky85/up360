"""
🏫 Учебный План - Маршруты методиста
✅ Исправлено: InstrumentedList.count() → len()
✅ Исправлено: добавлены декораторы, валидация, логирование
✅ Исправлено: subjects_count определён в edit_academic_plan
"""
from utils.terminology import get_term, get_default_semester
from flask import (
    Blueprint, render_template, request, redirect, url_for,
    flash, session, current_app, send_file, jsonify
)
from models import (
    Teacher, Subject, ClassType, Workload, AcademicPlan, PlanSubject,
    SystemLog, StudentGroup, Department, Faculty, User
)
from decorators import login_required, methodist_required
from extensions import db, csrf
from datetime import datetime, timezone
import io
import re
import csv

# Создание Blueprint
methodist_bp = Blueprint('methodist', __name__, url_prefix='/methodist')

# ============================================================================
# ГЛАВНАЯ ПАНЕЛЬ
# ============================================================================
@methodist_bp.route('/dashboard')
@login_required
@methodist_required
def dashboard():
    """Главная панель методиста"""
    from models import Holiday
    from datetime import date as _date
    teachers_count = Teacher.query.count()
    subjects_count = Subject.query.count()
    total_hours = db.session.query(db.func.sum(Workload.total_hours)).scalar() or 0
    plans_count = AcademicPlan.query.count()
    today = _date.today()
    upcoming_holidays = Holiday.query.filter(
        Holiday.date_start >= today
    ).order_by(Holiday.date_start).limit(5).all()
    from utils import methodist_home as MH
    from utils.teacher_home import day_label
    home = MH.build(today)
    return render_template('methodist/dashboard.html',
                          home=home, day=day_label(today, today),
                          t_count=teachers_count,
                          s_count=subjects_count,
                          h_total=total_hours,
                          plans_count=plans_count,
                          upcoming_holidays=upcoming_holidays,
                          today=today)

# ============================================================================
# ПРЕПОДАВАТЕЛИ
# ============================================================================
@methodist_bp.route('/teachers', methods=['GET', 'POST'])
@login_required
@methodist_required
def teachers():
    """Список преподавателей + создание"""
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        email = request.form.get('email', '').strip() or None
        phone = request.form.get('phone', '').strip() or None
        department_id = request.form.get('department_id', type=int) or None
        
        if not name:
            flash('Имя преподавателя обязательно!', 'danger')
            return redirect(url_for('methodist.teachers'))
        
        if Teacher.query.filter_by(name=name).first():
            flash(f'{get_term()["teacher"]} с таким именем уже существует!', 'warning')
            return redirect(url_for('methodist.teachers'))
        
        teacher = Teacher(name=name, email=email, phone=phone, department_id=department_id)
        db.session.add(teacher)
        
        log = SystemLog(
            user_id=session['user_id'],
            action='create_teacher',
            details=f'Создан преподаватель: {name}',
            ip_address=request.remote_addr
        )
        db.session.add(log)
        db.session.commit()
        
        flash(f'{get_term()["teacher"]} {name} создан!', 'success')
        return redirect(url_for('methodist.teachers'))
    
    if not request.args.get('old'):                    # 3.7.13: список — в разделе «Люди»
        return redirect(url_for('people.index', f='teachers', q=request.args.get('q') or None))
    teachers = Teacher.query.order_by(Teacher.name).all()
    departments = Department.query.order_by(Department.name).all()
    return render_template('methodist/teachers.html',
                          teachers=teachers,
                          departments=departments,
                          total_workloads=Workload.query.count(),
                          departments_count=len(departments))

@methodist_bp.route('/teachers/<int:id>')
@login_required
@methodist_required
def teacher_detail(id):
    """Детали преподавателя"""
    teacher = Teacher.query.get_or_404(id)
    # Журналирование доступа к персональным данным (152-ФЗ)
    if 'user_id' in session:
        db.session.add(SystemLog(
            user_id=session['user_id'],
            action='view_teacher',
            resource_type='teacher',
            resource_id=teacher.id,
            details=f'Просмотр карточки преподавателя: {teacher.name}',
            ip_address=request.remote_addr,
        ))
        db.session.commit()
    workloads = Workload.query.filter_by(teacher_id=id).order_by(Workload.created_at.desc()).all()
    plan_subjects = PlanSubject.query.filter_by(teacher_id=id).all()
    plan_ids = [ps.plan_id for ps in plan_subjects]
    plans = AcademicPlan.query.filter(AcademicPlan.id.in_(plan_ids)).all() if plan_ids else []
    
    total_hours = sum(w.total_hours for w in workloads)
    semester_stats = {}
    for w in workloads:
        sem = w.semester
        if sem not in semester_stats:
            semester_stats[sem] = {'hours': 0, 'subjects': 0}
        semester_stats[sem]['hours'] += w.total_hours
        semester_stats[sem]['subjects'] += 1
    
    from utils import teacher_profile as TP          # 3.4.9: нагрузка из ММИС по годам, дисциплины, ведомости
    me = User.query.get(session['user_id'])
    return render_template('methodist/teacher_detail.html',
                          teacher=teacher,
                          workloads=workloads,
                          plans=plans,
                          total_hours=total_hours,
                          semester_stats=dict(sorted(semester_stats.items(), key=lambda x: (len(str(x[0])), str(x[0])))),
                          p=TP.profile(teacher, request.args.get('year')), is_admin=me.role_name == 'admin')

@methodist_bp.route('/teachers/<int:id>/workload')
@login_required
@methodist_required
def teacher_workload(id):
    """Нагрузка преподавателя"""
    teacher = Teacher.query.get_or_404(id)
    current_user = User.query.get(session['user_id'])
    if current_user.role_name not in ['admin', 'methodist'] and current_user.teacher_id != id:
        flash('Доступ запрещён', 'danger')
        return redirect(url_for('methodist.dashboard'))
    
    workloads = Workload.query.filter_by(teacher_id=id).order_by(Workload.created_at.desc()).all()
    total_hours = sum(w.total_hours for w in workloads)
    
    subject_stats = {}
    for w in workloads:
        subj = w.subject.title if w.subject else 'Без предмета'
        if subj not in subject_stats:
            subject_stats[subj] = {'hours': 0, 'count': 0, 'types': []}
        subject_stats[subj]['hours'] += w.total_hours
        subject_stats[subj]['count'] += 1
        if w.class_type and w.class_type.name not in subject_stats[subj]['types']:
            subject_stats[subj]['types'].append(w.class_type.name)
    
    return render_template('methodist/teacher_workload.html',
                          teacher=teacher,
                          workloads=workloads,
                          total_hours=total_hours,
                          subject_stats=subject_stats)

@methodist_bp.route('/teachers/<int:id>/plans')
@login_required
@methodist_required
def teacher_plans(id):
    """Учебные планы преподавателя"""
    teacher = Teacher.query.get_or_404(id)
    current_user = User.query.get(session['user_id'])
    if current_user.role_name not in ['admin', 'methodist'] and current_user.teacher_id != id:
        flash('Доступ запрещён', 'danger')
        return redirect(url_for('methodist.dashboard'))
    
    plan_subjects = PlanSubject.query.filter_by(teacher_id=id).all()
    plan_ids = [ps.plan_id for ps in plan_subjects]
    plans = AcademicPlan.query.filter(AcademicPlan.id.in_(plan_ids)).all() if plan_ids else []
    
    return render_template('methodist/teacher_plans.html',
                          teacher=teacher,
                          plans=plans,
                          plan_subjects=plan_subjects)

@methodist_bp.route('/teachers/<int:id>/edit', methods=['GET', 'POST'])
@login_required
@methodist_required
def edit_teacher(id):
    """Редактирование преподавателя"""
    teacher = Teacher.query.get_or_404(id)
    
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        if not name:
            flash('Имя не может быть пустым!', 'danger')
            return redirect(url_for('methodist.edit_teacher', id=id))
        
        existing = Teacher.query.filter_by(name=name).first()
        if existing and existing.id != id:
            flash('Преподаватель с таким именем уже существует!', 'warning')
            return redirect(url_for('methodist.edit_teacher', id=id))
        
        email = request.form.get('email', '').strip() or None
        if email and not re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', email):
            flash('Email указан неверно — проверьте адрес', 'warning')
            return redirect(url_for('methodist.edit_teacher', id=id))
        teacher.name = name
        teacher.email = email
        teacher.phone = request.form.get('phone', '').strip() or None
        teacher.department_id = request.form.get('department_id', type=int) or None
        if hasattr(teacher, 'position'):                 # 3.4.8: кадровые сведения
            teacher.position = request.form.get('position', '').strip()[:150] or None
            teacher.degree = request.form.get('degree', '').strip()[:100] or None
            teacher.academic_title = request.form.get('academic_title', '').strip()[:100] or None
            raw = (request.form.get('rate') or '').replace(',', '.').strip()
            try:
                teacher.rate = round(float(raw), 3) if raw else None
            except ValueError:
                flash('Ставка — число, например 1 или 0,5', 'warning')
                return redirect(url_for('methodist.edit_teacher', id=id))
            teacher.employment = request.form.get('employment', '').strip()[:60] or None
            teacher.note = request.form.get('note', '').strip() or None
        if request.form.get('branches_form'):             # 3.7.16: в каких филиалах работает
            from utils import branches as _B
            from models import TeacherBranch
            if _B.locked_branch_id() is None:
                want = {b.id for b in _B.all_branches() if str(b.id) in request.form.getlist('branch_ids')}
                have = {x.branch_id: x for x in TeacherBranch.query.filter_by(teacher_id=teacher.id).all()}
                for bid in want - set(have):
                    db.session.add(TeacherBranch(teacher_id=teacher.id, branch_id=bid))
                for bid in set(have) - want:
                    db.session.delete(have[bid])
        
        log = SystemLog(
            user_id=session['user_id'],
            action='edit_teacher',
            details=f'Обновлён преподаватель: {name}',
            ip_address=request.remote_addr
        )
        db.session.add(log)
        db.session.commit()
        
        flash('Данные преподавателя обновлены!', 'success')
        return redirect(url_for('methodist.teachers'))
    
    departments = Department.query.order_by(Department.name).all()
    from utils import teacher_profile as TP
    from utils import branches as _B
    _tb = _B.teacher_branch_names([teacher.id]).get(teacher.id, []) if _B.enabled() else []
    _tb_ids = set()
    if _B.enabled():
        from models import TeacherBranch
        _tb_ids = {x.branch_id for x in TeacherBranch.query.filter_by(teacher_id=teacher.id).all()}
    return render_template('methodist/teacher_form.html',
                          teacher=teacher, teacher_branches=_tb, teacher_branch_ids=_tb_ids,
                          departments=departments,
                          is_edit=True, tp=TP, info=TP.summary(teacher), similar=TP.similar(teacher),
                          usage=TP.usage_text(TP.usage(teacher.id)),
                          all_teachers=Teacher.query.filter(Teacher.id != teacher.id).order_by(Teacher.name).all(),
                          accounts=User.query.filter_by(teacher_id=teacher.id).order_by(User.is_active.desc(), User.id).all(),
                          me_id=session['user_id'], me_role=User.query.get(session['user_id']).role_name,
                          is_admin=(User.query.get(session['user_id']).role_name == 'admin'))


@methodist_bp.route('/teachers/<int:id>/account/<int:uid>/<action>', methods=['POST'])
@login_required
@methodist_required
def teacher_account_state(id, uid, action):
    """3.7.15: включить или отключить вход, выдать новый пароль — прямо в карточке преподавателя.
    Методист — только учётные записи с ролью «преподаватель»; свою запись так менять нельзя."""
    from utils import people as P
    from utils.users_list import new_password
    me = User.query.get(session['user_id'])
    u = User.query.get_or_404(uid)
    back = redirect(url_for('methodist.edit_teacher', id=id))
    if u.teacher_id != id or action not in ('block', 'unblock', 'reset'):
        flash('Эта учётная запись не относится к преподавателю', 'warning')
        return back
    if u.id == me.id:
        flash('Свою учётную запись так менять нельзя — пароль меняется в «Мой профиль»', 'warning')
        return back
    if not P.can_manage_user(me.role_name, u):
        flash('Эту учётную запись меняет администратор', 'warning')
        return back
    if action == 'block':
        if u.role_name == 'admin' and User.query.filter(User.role == 'admin', User.is_active.is_(True), User.id != u.id).count() == 0:
            flash('Нельзя отключить последнего администратора', 'danger')
            return back
        u.is_active = False
        msg, details = f'Вход отключён: {u.username}. Войти он не сможет, данные сохранены', f'Отключён вход {u.username}'
    elif action == 'unblock':
        u.is_active = True
        msg, details = f'Вход включён: {u.username}', f'Включён вход {u.username}'
    else:
        pwd = new_password()
        u.set_password(pwd)
        if hasattr(u, 'must_change_password'):
            u.must_change_password = True
        msg = (f'Новый пароль для {u.username}: {pwd} — передайте преподавателю, при входе он сменит его на свой. '
               f'Пароль больше нигде не показывается.')
        details = f'Выдан новый пароль {u.username}'
    db.session.add(SystemLog(user_id=me.id, action='teacher_account_' + action, resource_type='user', resource_id=u.id,
                             details=f'{details} (преподаватель #{id})', ip_address=request.remote_addr))
    db.session.commit()
    flash(msg, 'success' if action != 'block' else 'warning')
    return back


@methodist_bp.route('/teachers/<int:id>/merge', methods=['POST'])
@login_required
@methodist_required
def merge_teacher(id):
    """3.4.8: объединить дубль (эту запись) с выбранным преподавателем."""
    from utils import teacher_profile as TP
    src = Teacher.query.get_or_404(id)
    dst = db.session.get(Teacher, request.form.get('target_id', type=int) or 0)
    if not dst or dst.id == src.id:
        flash('Выберите преподавателя, с которым объединить', 'warning')
        return redirect(url_for('methodist.edit_teacher', id=id))
    if (request.form.get('confirm') or '').strip().lower() != 'объединить':
        flash('Для объединения введите слово «объединить»', 'warning')
        return redirect(url_for('methodist.edit_teacher', id=id))
    src_name = src.name
    try:
        moved = TP.merge(src, dst, user_id=session.get('user_id'), ip=request.remote_addr)
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f'merge teacher {id} -> {dst.id}: {e}')
        flash(f'Объединить не удалось: {e}', 'danger')
        return redirect(url_for('methodist.edit_teacher', id=id))
    what = ', '.join(f'{lbl} — {n}' for lbl, n in TP.usage_text(moved)) or 'связанных данных не было'
    flash(f'«{src_name}» объединён с «{dst.name}». Перенесено: {what}.', 'success')
    return redirect(url_for('methodist.edit_teacher', id=dst.id))


@methodist_bp.route('/teachers/<int:id>/account', methods=['POST'])
@login_required
@methodist_required
def teacher_account(id):
    """3.4.8: создать учётную запись преподавателя (администратор или методист — 3.7.13). Пароль показывается один раз."""
    from utils import teacher_profile as TP
    me = User.query.get(session['user_id'])
    if me.role_name not in ('admin', 'methodist'):
        flash('Учётные записи создаёт администратор или методист', 'warning')
        return redirect(url_for('methodist.edit_teacher', id=id))
    t = Teacher.query.get_or_404(id)
    if t.user_account:
        flash('У преподавателя уже есть учётная запись', 'info')
        return redirect(url_for('methodist.edit_teacher', id=id))
    login, pwd = TP.create_account(t)
    db.session.add(SystemLog(user_id=me.id, action='create_user', resource_type='teacher', resource_id=t.id,
                             details=f'Учётная запись {login} для преподавателя {t.name}', ip_address=request.remote_addr))
    db.session.commit()
    flash(f'Учётная запись создана. Логин: {login}, стартовый пароль: {pwd} — передайте преподавателю, '
          f'при первом входе он сменит пароль. Пароль больше нигде не показывается.', 'success')
    return redirect(url_for('methodist.edit_teacher', id=id))

@methodist_bp.route('/teachers/<int:id>/delete', methods=['POST'])
@login_required
@methodist_required
def delete_teacher(id):
    """Удаление преподавателя"""
    teacher = Teacher.query.get_or_404(id)
    
    # ✅ ИСПРАВЛЕНО: len() вместо .count()
    if len(teacher.workloads) > 0 or teacher.user_account:
        flash('Нельзя удалить преподавателя, который имеет нагрузку или аккаунт!', 'danger')
        return redirect(url_for('methodist.teachers'))
    
    log = SystemLog(
        user_id=session['user_id'],
        action='delete_teacher',
        details=f'Удалён преподаватель: {teacher.name}',
        ip_address=request.remote_addr
    )
    db.session.add(log)
    
    try:
        db.session.delete(teacher)
        db.session.commit()
        flash(f'{get_term()["teacher"]} {teacher.name} удалён!', 'success')
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f'Error deleting teacher {id}: {e}')
        flash('Ошибка при удалении преподавателя!', 'danger')
        return redirect(url_for('methodist.teachers'))

# ============================================================================
# ПРЕДМЕТЫ
# ============================================================================
@methodist_bp.route('/subjects', methods=['GET', 'POST'])
@login_required
@methodist_required
def subjects():
    """Управление предметами"""
    if request.method == 'POST':
        title = request.form.get('title', '').strip()
        department_id = request.form.get('department_id', type=int) or None
        faculty_id = request.form.get('faculty_id', type=int) or None
        
        if not title:
            flash('Название предмета обязательно!', 'danger')
            return redirect(url_for('methodist.subjects'))
        
        if Subject.query.filter_by(title=title).first():
            flash('Такой предмет уже существует!', 'warning')
            return redirect(url_for('methodist.subjects'))
        
        new_subject = Subject(title=title, department_id=department_id, faculty_id=faculty_id)
        db.session.add(new_subject)
        
        log = SystemLog(
            user_id=session['user_id'],
            action='create_subject',
            details=f'Создан предмет: {title}',
            ip_address=request.remote_addr
        )
        db.session.add(log)
        db.session.commit()
        
        flash(f'Предмет "{title}" добавлен!', 'success')
        return redirect(url_for('methodist.subjects'))
    
    subjects = Subject.query.order_by(Subject.title).all()
    departments = Department.query.order_by(Department.name).all()
    faculties = Faculty.query.order_by(Faculty.name).all()
    return render_template('methodist/subjects.html',
                          subjects=subjects,
                          departments=departments,
                          faculties=faculties)

@methodist_bp.route('/subjects/<int:id>/edit', methods=['GET', 'POST'])
@login_required
@methodist_required
def edit_subject(id):
    """Редактирование предмета"""
    subject = Subject.query.get_or_404(id)
    
    if request.method == 'POST':
        title = request.form.get('title', '').strip()
        if not title:
            flash('Название предмета обязательно!', 'danger')
            return redirect(url_for('methodist.edit_subject', id=id))
        
        existing = Subject.query.filter_by(title=title).first()
        if existing and existing.id != id:
            flash('Такой предмет уже существует!', 'warning')
            return redirect(url_for('methodist.edit_subject', id=id))
        
        subject.title = title
        subject.department_id = request.form.get('department_id', type=int) or None
        subject.faculty_id = request.form.get('faculty_id', type=int) or None
        
        log = SystemLog(
            user_id=session['user_id'],
            action='edit_subject',
            details=f'Обновлён предмет: {title}',
            ip_address=request.remote_addr
        )
        db.session.add(log)
        db.session.commit()
        
        flash('Предмет обновлён!', 'success')
        return redirect(url_for('methodist.subjects'))
    
    departments = Department.query.order_by(Department.name).all()
    faculties = Faculty.query.order_by(Faculty.name).all()
    return render_template('methodist/subject_form.html',
                          subject=subject,
                          departments=departments,
                          faculties=faculties,
                          is_edit=True)

@methodist_bp.route('/subjects/<int:id>/delete', methods=['POST'])
@login_required
@methodist_required
def delete_subject(id):
    """Удаление предмета"""
    subject = Subject.query.get_or_404(id)
    
    # ✅ ИСПРАВЛЕНО: len() вместо .count()
    if len(subject.workloads) > 0 or len(subject.grades) > 0:
        flash('Нельзя удалить предмет, который используется в нагрузке или оценках!', 'danger')
        return redirect(url_for('methodist.subjects'))
    
    log = SystemLog(
        user_id=session['user_id'],
        action='delete_subject',
        details=f'Удалён предмет: {subject.title}',
        ip_address=request.remote_addr
    )
    db.session.add(log)
    
    try:
        db.session.delete(subject)
        db.session.commit()
        flash(f'Предмет "{subject.title}" удалён!', 'success')
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f'Error deleting subject {id}: {e}')
        flash('Ошибка при удалении предмета!', 'danger')
        return redirect(url_for('methodist.subjects'))

# ============================================================================
# ВИДЫ ЗАНЯТИЙ
# ============================================================================
@methodist_bp.route('/class-types', methods=['GET', 'POST'])
@login_required
@methodist_required
def class_types():
    """Управление видами занятий"""
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        code = request.form.get('code', '').strip().upper() or None
        icon = request.form.get('icon', '📚')
        
        if not name:
            flash('Название вида занятий обязательно!', 'danger')
            return redirect(url_for('methodist.class_types'))
        
        if ClassType.query.filter_by(name=name).first():
            flash('Такой вид занятий уже существует!', 'warning')
            return redirect(url_for('methodist.class_types'))
        
        new_type = ClassType(name=name, code=code, icon=icon)
        db.session.add(new_type)
        
        log = SystemLog(
            user_id=session['user_id'],
            action='create_class_type',
            details=f'Создан вид занятий: {name}',
            ip_address=request.remote_addr
        )
        db.session.add(log)
        db.session.commit()
        
        flash(f'Вид занятий "{name}" добавлен!', 'success')
        return redirect(url_for('methodist.class_types'))
    
    class_types = ClassType.query.order_by(ClassType.name).all()
    return render_template('methodist/class_types.html', class_types=class_types)

@methodist_bp.route('/class-types/<int:id>/edit', methods=['GET', 'POST'])
@login_required
@methodist_required
def edit_class_type(id):
    """Редактирование вида занятий"""
    class_type = ClassType.query.get_or_404(id)
    
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        if not name:
            flash('Название обязательно!', 'danger')
            return redirect(url_for('methodist.edit_class_type', id=id))
        
        existing = ClassType.query.filter_by(name=name).first()
        if existing and existing.id != id:
            flash('Такой вид занятий уже существует!', 'warning')
            return redirect(url_for('methodist.edit_class_type', id=id))
        
        class_type.name = name
        class_type.code = request.form.get('code', '').strip().upper() or None
        class_type.icon = request.form.get('icon', '📚')
        
        log = SystemLog(
            user_id=session['user_id'],
            action='edit_class_type',
            details=f'Обновлён вид занятий: {name}',
            ip_address=request.remote_addr
        )
        db.session.add(log)
        db.session.commit()
        
        flash(f'Вид занятий "{name}" обновлён!', 'success')
        return redirect(url_for('methodist.class_types'))
    
    return render_template('methodist/class_type_form.html',
                          class_type=class_type,
                          is_edit=True)

@methodist_bp.route('/class-types/<int:id>/delete', methods=['POST'])
@login_required
@methodist_required
def delete_class_type(id):
    """Удаление вида занятий"""
    class_type = ClassType.query.get_or_404(id)
    
    # ✅ ИСПРАВЛЕНО: len() вместо .count()
    if len(class_type.workloads) > 0 or len(class_type.timetable_entries) > 0:
        flash('Нельзя удалить вид занятий, который используется в нагрузке или расписании!', 'danger')
        return redirect(url_for('methodist.class_types'))
    
    log = SystemLog(
        user_id=session['user_id'],
        action='delete_class_type',
        details=f'Удалён вид занятий: {class_type.name}',
        ip_address=request.remote_addr
    )
    db.session.add(log)
    
    try:
        db.session.delete(class_type)
        db.session.commit()
        flash(f'Вид занятий "{class_type.name}" удалён!', 'success')
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f'Error deleting class_type {id}: {e}')
        flash('Ошибка при удалении!', 'danger')
        return redirect(url_for('methodist.class_types'))

# ============================================================================
# НАГРУЗКА
# ============================================================================
@methodist_bp.route('/workload')
@login_required
@methodist_required
def workload_list():
    """Список записей нагрузки с фильтрами"""
    faculty_id = request.args.get('faculty_id', type=int)
    department_id = request.args.get('department_id', type=int)
    teacher_id = request.args.get('teacher_id', type=int)
    semester = request.args.get('semester', '')
    course = request.args.get('course', type=int)
    
    query = Workload.query
    if faculty_id:
        query = query.filter_by(faculty_id=faculty_id)
    if department_id:
        query = query.filter_by(department_id=department_id)
    if teacher_id:
        query = query.filter_by(teacher_id=teacher_id)
    if semester:
        query = query.filter_by(semester=semester)
    if course:
        query = query.filter_by(course=course)
    
    workloads = query.order_by(
        Workload.faculty_id,
        Workload.department_id,
        Workload.subject_id
    ).all()
    
    stats = {
        'total_records': len(workloads),
        'total_hours': sum(w.total_hours for w in workloads),
        'total_zet': sum(w.zet for w in workloads),
        'teachers_count': len(set(w.teacher_id for w in workloads)),
    }
    
    faculties = Faculty.query.order_by(Faculty.name).all()
    departments = Department.query.order_by(Department.name).all()
    teachers = Teacher.query.order_by(Teacher.name).all()

    # 3.7.36: часы по видам, семестры по порядку, сводка по преподавателям и ставки (СПО: 720 ч педагогической работы за ставку)
    from utils.terminology import get_institution_type
    inst = get_institution_type()
    from routes.load import rate_norm
    norm = rate_norm(inst)

    def _parts(w):
        aud, cons, exam = w.auditory_hours or 0, w.consultations_spo_hours or 0, w.exam_hours or 0
        return aud, cons, exam, max((w.total_hours or 0) - aud - cons - exam, 0)

    def _sem_key(name):
        n = (name or '').lower()
        if n.startswith('осен'):
            return (0, 0)
        if n.startswith('весн'):
            return (1, 0)
        digits = ''.join(ch for ch in n if ch.isdigit())
        return (2, int(digits) if digits else 99)

    blocks = {}
    for w in workloads:
        blocks.setdefault(w.semester or '', []).append(w)
    sem_blocks = []
    for name in sorted(blocks, key=_sem_key):
        ws = sorted(blocks[name], key=lambda w: ((w.teacher.name if w.teacher else ''), (w.subject.title if w.subject else ''),
                                                 (w.group.name if w.group else '')))
        tot = [sum(_parts(w)[i] for w in ws) for i in range(4)]
        sem_blocks.append({'name': name or 'Без семестра', 'rows': [(w, _parts(w)) for w in ws], 'tot': tot,
                           'total': sum(w.total_hours or 0 for w in ws), 'zet': sum(w.zet or 0 for w in ws)})
    by_t = {}
    for w in workloads:
        if not w.teacher:
            continue
        d = by_t.setdefault(w.teacher_id, {'teacher': w.teacher, 'autumn': 0, 'spring': 0, 'other': 0, 'total': 0, 'aud': 0, 'n': 0})
        k = _sem_key(w.semester)[0]
        d[('autumn', 'spring', 'other')[k]] += w.total_hours or 0
        d['total'] += w.total_hours or 0
        d['aud'] += w.auditory_hours or 0
        d['n'] += 1
    teacher_rows = sorted(by_t.values(), key=lambda d: d['teacher'].name)
    for d in teacher_rows:
        d['rates'] = round(d['total'] / norm, 2) if norm else None
    stats['auditory_hours'] = sum(w.auditory_hours or 0 for w in workloads)
    stats['rates'] = round(stats['total_hours'] / norm, 2) if norm else None

    return render_template('methodist/workload_list.html',
                          workloads=workloads,
                          stats=stats,
                          faculties=faculties,
                          departments=departments,
                          teachers=teachers,
                          sem_blocks=sem_blocks, teacher_rows=teacher_rows, inst=inst, norm=norm,
                          view=request.args.get('view', 'rows'),
                          filters={
                              'faculty_id': faculty_id,
                              'department_id': department_id,
                              'teacher_id': teacher_id,
                              'semester': semester,
                              'course': course
                          })

@methodist_bp.route('/workload/rate-norm', methods=['POST'])
@login_required
@methodist_required
def workload_rate_norm():
    """Часов педагогической работы за ставку (СПО — 720 по умолчанию; у вуза ставки показываются, только если задано)."""
    from utils.settings import set_setting
    raw = (request.form.get('hours') or '').strip()
    v = int(raw) if raw.isdigit() and 100 <= int(raw) <= 2000 else 0
    if raw and not v:
        flash('Укажите число часов от 100 до 2000', 'warning')
    else:
        set_setting('load_rate_hours', str(v) if v else '', category='documents', description='Часов педагогической работы за ставку')
        db.session.commit()
        flash(f'Ставка: {v} ч в год' if v else 'Норма часов на ставку — по умолчанию', 'success')
    return redirect(url_for('methodist.workload_list', view='teachers'))


@methodist_bp.route('/workload/create', methods=['GET', 'POST'])
@login_required
@methodist_required
def workload_create():
    """Создание записи нагрузки"""
    if request.method == 'POST':
        subject_id = request.form.get('subject_id')
        teacher_id = request.form.get('teacher_id')
        
        if not subject_id or not teacher_id:
            flash('Предмет и преподаватель обязательны!', 'danger')
            return redirect(url_for('methodist.workload_create'))
        
        workload = Workload(
            order_number=request.form.get('order_number', '').strip() or None,
            academic_plan_id=request.form.get('academic_plan_id', type=int) or None,
            faculty_id=request.form.get('faculty_id', type=int) or None,
            block=request.form.get('block', '').strip() or None,
            subject_id=subject_id,
            work_type=request.form.get('work_type', '').strip() or None,
            department_id=request.form.get('department_id', type=int) or None,
            course=request.form.get('course', type=int),
            semester=request.form.get('semester', '').strip() or get_default_semester(),
            session_type=request.form.get('session_type', '').strip() or None,
            group_id=request.form.get('group_id', type=int) or None,
            student_count=request.form.get('student_count', type=int) or 0,
            weeks_count=request.form.get('weeks_count', type=int) or 16,
            class_type_id=request.form.get('class_type_id', type=int) or None,
            hours_per_stream=request.form.get('hours_per_stream', type=int) or 0,
            hours_per_group=request.form.get('hours_per_group', type=int) or 0,
            hours_per_student=request.form.get('hours_per_student', type=int) or 0,
            control_types=request.form.get('control_types', '').strip() or None,
            ksr_hours=request.form.get('ksr_hours', type=int) or 0,
            individual_hours=request.form.get('individual_hours', type=int) or 0,
            control_works_hours=request.form.get('control_works_hours', type=int) or 0,
            rating_assessment_hours=request.form.get('rating_assessment_hours', type=int) or 0,
            essays_hours=request.form.get('essays_hours', type=int) or 0,
            rgr_hours=request.form.get('rgr_hours', type=int) or 0,
            control_works_parttime_hours=request.form.get('control_works_parttime_hours', type=int) or 0,
            consultations_spo_hours=request.form.get('consultations_spo_hours', type=int) or 0,
            auditory_hours=request.form.get('auditory_hours', type=int) or 0,
            other_hours=request.form.get('other_hours', type=int) or 0,
            teacher_id=teacher_id,
            stream_number=request.form.get('stream_number', type=int),
            first_group_indicator=request.form.get('first_group_indicator') == 'on',
            recommended_auditorium=request.form.get('recommended_auditorium', '').strip() or None,
            additional_hours=request.form.get('additional_hours', type=int) or 0,
            actually_completed_hours=request.form.get('actually_completed_hours', type=int) or 0,
            schedule_time=request.form.get('schedule_time', '').strip() or None,
            budget_hours=request.form.get('budget_hours', type=int) or 0,
            extra_budget_hours=request.form.get('extra_budget_hours', type=int) or 0,
            foreign_hours=request.form.get('foreign_hours', type=int) or 0,
            education_level=request.form.get('education_level', '').strip() or None,
            study_form=request.form.get('study_form', '').strip() or None,
            exam_hours=request.form.get('exam_hours', type=int) or 0,
            self_study_hours=request.form.get('self_study_hours', type=int) or 0,
            electronic_hours=request.form.get('electronic_hours', type=int) or 0,
            normalizing_coefficient=request.form.get('normalizing_coefficient', type=float) or 1.0,
            notes=request.form.get('notes', '').strip() or None,
            zet=request.form.get('zet', type=float) or 0,
            exam_questions_count=request.form.get('exam_questions_count', type=int) or 0,
            created_by=session['user_id']
        )
        
        workload.calculate_loads()
        db.session.add(workload)
        
        log = SystemLog(
            user_id=session['user_id'],
            action='create_workload',
            details=f'Создана нагрузка: {workload.subject.title if workload.subject else "Без предмета"}',
            ip_address=request.remote_addr
        )
        db.session.add(log)
        db.session.commit()
        
        flash('Запись нагрузки создана!', 'success')
        return redirect(url_for('methodist.workload_list'))
    
    faculties = Faculty.query.order_by(Faculty.name).all()
    departments = Department.query.order_by(Department.name).all()
    subjects = Subject.query.order_by(Subject.title).all()
    teachers = Teacher.query.order_by(Teacher.name).all()
    groups = StudentGroup.active().order_by(StudentGroup.name).all()
    class_types = ClassType.query.order_by(ClassType.name).all()
    plans = AcademicPlan.query.order_by(AcademicPlan.name).all()
    
    return render_template('methodist/workload_form.html',
                          workload=None,
                          faculties=faculties,
                          departments=departments,
                          subjects=subjects,
                          teachers=teachers,
                          groups=groups,
                          class_types=class_types,
                          plans=plans,
                          is_create=True)

@methodist_bp.route('/workload/<int:id>/edit', methods=['GET', 'POST'])
@login_required
@methodist_required
def workload_edit(id):
    """Редактирование записи нагрузки"""
    workload = Workload.query.get_or_404(id)
    
    if request.method == 'POST':
        workload.order_number = request.form.get('order_number', '').strip() or None
        workload.academic_plan_id = request.form.get('academic_plan_id', type=int) or None
        workload.faculty_id = request.form.get('faculty_id', type=int) or None
        workload.block = request.form.get('block', '').strip() or None
        workload.subject_id = request.form.get('subject_id')
        workload.work_type = request.form.get('work_type', '').strip() or None
        workload.department_id = request.form.get('department_id', type=int) or None
        workload.course = request.form.get('course', type=int)
        workload.semester = request.form.get('semester', '').strip() or get_default_semester()
        workload.session_type = request.form.get('session_type', '').strip() or None
        workload.group_id = request.form.get('group_id', type=int) or None
        workload.student_count = request.form.get('student_count', type=int) or 0
        workload.weeks_count = request.form.get('weeks_count', type=int) or 16
        workload.class_type_id = request.form.get('class_type_id', type=int) or None
        workload.hours_per_stream = request.form.get('hours_per_stream', type=int) or 0
        workload.hours_per_group = request.form.get('hours_per_group', type=int) or 0
        workload.hours_per_student = request.form.get('hours_per_student', type=int) or 0
        workload.control_types = request.form.get('control_types', '').strip() or None
        workload.ksr_hours = request.form.get('ksr_hours', type=int) or 0
        workload.individual_hours = request.form.get('individual_hours', type=int) or 0
        workload.control_works_hours = request.form.get('control_works_hours', type=int) or 0
        workload.rating_assessment_hours = request.form.get('rating_assessment_hours', type=int) or 0
        workload.essays_hours = request.form.get('essays_hours', type=int) or 0
        workload.rgr_hours = request.form.get('rgr_hours', type=int) or 0
        workload.control_works_parttime_hours = request.form.get('control_works_parttime_hours', type=int) or 0
        workload.consultations_spo_hours = request.form.get('consultations_spo_hours', type=int) or 0
        workload.auditory_hours = request.form.get('auditory_hours', type=int) or 0
        workload.other_hours = request.form.get('other_hours', type=int) or 0
        workload.teacher_id = request.form.get('teacher_id')
        workload.stream_number = request.form.get('stream_number', type=int)
        workload.first_group_indicator = request.form.get('first_group_indicator') == 'on'
        workload.recommended_auditorium = request.form.get('recommended_auditorium', '').strip() or None
        workload.additional_hours = request.form.get('additional_hours', type=int) or 0
        workload.actually_completed_hours = request.form.get('actually_completed_hours', type=int) or 0
        workload.schedule_time = request.form.get('schedule_time', '').strip() or None
        workload.budget_hours = request.form.get('budget_hours', type=int) or 0
        workload.extra_budget_hours = request.form.get('extra_budget_hours', type=int) or 0
        workload.foreign_hours = request.form.get('foreign_hours', type=int) or 0
        workload.education_level = request.form.get('education_level', '').strip() or None
        workload.study_form = request.form.get('study_form', '').strip() or None
        workload.exam_hours = request.form.get('exam_hours', type=int) or 0
        workload.self_study_hours = request.form.get('self_study_hours', type=int) or 0
        workload.electronic_hours = request.form.get('electronic_hours', type=int) or 0
        workload.normalizing_coefficient = request.form.get('normalizing_coefficient', type=float) or 1.0
        workload.notes = request.form.get('notes', '').strip() or None
        workload.zet = request.form.get('zet', type=float) or 0
        workload.exam_questions_count = request.form.get('exam_questions_count', type=int) or 0
        
        workload.calculate_loads()
        workload.updated_at = datetime.now(timezone.utc)
        
        log = SystemLog(
            user_id=session['user_id'],
            action='edit_workload',
            details=f'Обновлена нагрузка #{workload.id}',
            ip_address=request.remote_addr
        )
        db.session.add(log)
        db.session.commit()
        
        flash('Запись нагрузки обновлена!', 'success')
        return redirect(url_for('methodist.workload_list'))
    
    faculties = Faculty.query.order_by(Faculty.name).all()
    departments = Department.query.order_by(Department.name).all()
    subjects = Subject.query.order_by(Subject.title).all()
    teachers = Teacher.query.order_by(Teacher.name).all()
    groups = StudentGroup.active().order_by(StudentGroup.name).all()
    class_types = ClassType.query.order_by(ClassType.name).all()
    plans = AcademicPlan.query.order_by(AcademicPlan.name).all()
    
    return render_template('methodist/workload_form.html',
                          workload=workload,
                          faculties=faculties,
                          departments=departments,
                          subjects=subjects,
                          teachers=teachers,
                          groups=groups,
                          class_types=class_types,
                          plans=plans,
                          is_create=False)

@methodist_bp.route('/workload/<int:id>/delete', methods=['POST'])
@login_required
@methodist_required
def workload_delete(id):
    """Удаление записи нагрузки"""
    workload = Workload.query.get_or_404(id)
    
    log = SystemLog(
        user_id=session['user_id'],
        action='delete_workload',
        details=f'Удалена нагрузка #{workload.id}: {workload.subject.title if workload.subject else ""}',
        ip_address=request.remote_addr
    )
    db.session.add(log)
    
    try:
        db.session.delete(workload)
        db.session.commit()
        flash('Запись нагрузки удалена', 'success')
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f'Error deleting workload {id}: {e}')
        flash('Ошибка при удалении', 'danger')
    # 3.7.36: раньше при успехе ответа не было (ошибка 500); возвращаемся к тем же фильтрам
    back = request.form.get('back') or ''
    return redirect(back if back.startswith('/methodist/workload') else url_for('methodist.workload_list'))

@methodist_bp.route('/workload/export')
@login_required
@methodist_required
def workload_export():
    """Экспорт нагрузки в CSV"""
    faculty_id = request.args.get('faculty_id', type=int)
    query = Workload.query
    if faculty_id:
        query = query.filter_by(faculty_id=faculty_id)
    workloads = query.all()
    
    output = io.StringIO()
    writer = csv.writer(output, delimiter=';', quoting=csv.QUOTE_MINIMAL)
    
    headers = [
        f'Номер', 'Учебный план', get_term()['faculty'], 'Блок',
        'Дисциплина', get_term()['department'], 'Курс', 'Семестр', get_term()['group'],
        f'{get_term()["students"]}', 'Недель', 'Вид занятий',
        'Часов (поток)', 'Часов (группа)', 'Часов (студент)',
        'Контроль', 'КСР', 'Индив.', 'Контр.работы', 'Рейтинг',
        'Эссе', 'РГР', 'Контр.(заоч)', 'Конс.(СПО)',
        'Ауд.часы', 'Прочие', 'Итого', 'На студента', 'На группу',
        get_term()['teacher'], 'Поток', f'1-я {get_term()["group"].lower()}', 'Аудитория',
        'Доп.часы', 'Факт.часы', 'Время', 'Бюджет', 'Внебюджет',
        'Иностр.', '%Внебюджет', '%Иностр.', 'Уровень', 'Форма',
        'Экзамен', 'Сам.работа', 'Электрон.', 'Коэфф.', 'Прим.',
        'ЗЕТ', 'Вопросов', 'Часов/нед'
    ]
    writer.writerow(headers)
    
    for w in workloads:
        row = [
            w.order_number or '',
            w.academic_plan.name if w.academic_plan else '',
            w.faculty.name if w.faculty else '',
            w.block or '',
            w.subject.title if w.subject else '',
            w.department.name if w.department else '',
            w.course or '',
            w.semester or '',
            w.group.name if w.group else '',
            w.student_count,
            w.weeks_count,
            w.class_type.name if w.class_type else '',
            w.hours_per_stream,
            w.hours_per_group,
            w.hours_per_student,
            w.control_types or '',
            w.ksr_hours,
            w.individual_hours,
            w.control_works_hours,
            w.rating_assessment_hours,
            w.essays_hours,
            w.rgr_hours,
            w.control_works_parttime_hours,
            w.consultations_spo_hours,
            w.auditory_hours,
            w.other_hours,
            w.total_hours,
            w.load_per_student,
            w.load_per_group,
            w.teacher.name if w.teacher else '',
            w.stream_number or '',
            'Да' if w.first_group_indicator else 'Нет',
            w.recommended_auditorium or '',
            w.additional_hours,
            w.actually_completed_hours,
            w.schedule_time or '',
            w.budget_hours,
            w.extra_budget_hours,
            w.foreign_hours,
            w.extra_budget_share,
            w.foreign_share,
            w.education_level or '',
            w.study_form or '',
            w.exam_hours,
            w.self_study_hours,
            w.electronic_hours,
            w.normalizing_coefficient,
            w.notes or '',
            w.zet,
            w.exam_questions_count,
            w.hours_per_week
        ]
        writer.writerow(row)
    
    output.seek(0)
    
    log = SystemLog(
        user_id=session['user_id'],
        action='export_workload',
        details=f'Экспорт нагрузки ({len(workloads)} записей)',
        ip_address=request.remote_addr
    )
    db.session.add(log)
    db.session.commit()
    
    return send_file(
        io.BytesIO(output.getvalue().encode('cp1251')),
        mimetype='text/csv',
        as_attachment=True,
        download_name=f'workload_{datetime.now().strftime("%Y%m%d")}.csv'
    )

# ============================================================================
# УЧЕБНЫЕ ПЛАНЫ
# ============================================================================
@methodist_bp.route('/plans', methods=['GET', 'POST'])
@login_required
@methodist_required
def academic_plans():
    """Управление учебными планами"""
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        specialty = request.form.get('specialty', '').strip() or None
        year = request.form.get('year', '').strip()
        
        if not name or not year:
            flash('Название и учебный год обязательны!', 'danger')
            return redirect(url_for('methodist.academic_plans'))
        
        if AcademicPlan.query.filter_by(name=name, year=year).first():
            flash('Такой учебный план уже существует!', 'warning')
            return redirect(url_for('methodist.academic_plans'))
        
        new_plan = AcademicPlan(name=name, specialty=specialty, year=year, total_hours=0)
        db.session.add(new_plan)
        
        log = SystemLog(
            user_id=session['user_id'],
            action='create_academic_plan',
            details=f'Создан учебный план: {name} ({year})',
            ip_address=request.remote_addr
        )
        db.session.add(log)
        db.session.commit()
        
        flash(f'Учебный план "{name}" создан!', 'success')
        return redirect(url_for('methodist.academic_plans'))
    
    from utils import plan_view as PV            # 3.4.7: поиск, фильтры, страницы; планы из ММИС
    v = PV.plans_list(request.args)
    return render_template('methodist/plans.html', v=v, plans=v['items'])

@methodist_bp.route('/plans/<int:id>')
@login_required
@methodist_required
def plan_detail(id):
    """Детали учебного плана"""
    plan = AcademicPlan.query.get_or_404(id)
    if getattr(plan, 'rows', None):                      # 3.4.7: план из ММИС — вид как в ММИС
        from utils import plan_view as PV
        return render_template('methodist/plan_mmis.html', plan=plan, v=PV.build(plan, request.args.get('sem', type=int)),
                               fmt=PV.fmt)
    subjects = Subject.query.order_by(Subject.title).all()
    teachers = Teacher.query.order_by(Teacher.name).all()
    class_types = ClassType.query.order_by(ClassType.name).all()
    
    plan_subjects = PlanSubject.query.filter_by(plan_id=id)\
        .order_by(PlanSubject.semester, PlanSubject.subject_id).all()
    
    return render_template('methodist/plan_detail.html',
                          plan=plan,
                          subjects=subjects,
                          teachers=teachers,
                          class_types=class_types,
                          plan_subjects=plan_subjects)

@methodist_bp.route('/plans/<int:id>/edit', methods=['GET', 'POST'])
@login_required
@methodist_required
def edit_academic_plan(id):
    """Редактирование учебного плана"""
    plan = AcademicPlan.query.get_or_404(id)
    
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        specialty = request.form.get('specialty', '').strip() or None
        year = request.form.get('year', '').strip()
        
        if not name or not year:
            flash('Название и учебный год обязательны!', 'danger')
            return redirect(url_for('methodist.edit_academic_plan', id=id))
        
        existing = AcademicPlan.query.filter_by(name=name, year=year).first()
        if existing and existing.id != id:
            flash('Такой учебный план уже существует!', 'warning')
            return redirect(url_for('methodist.edit_academic_plan', id=id))
        
        old_name = plan.name
        old_year = plan.year
        old_specialty = plan.specialty
        
        plan.name = name
        plan.specialty = specialty
        plan.year = year
        
        changes = []
        if old_name != name:
            changes.append(f"название: {old_name} → {name}")
        if old_year != year:
            changes.append(f"год: {old_year} → {year}")
        if old_specialty != specialty:
            changes.append(f"специальность: {old_specialty} → {specialty}")
        
        log = SystemLog(
            user_id=session['user_id'],
            action='edit_academic_plan',
            resource_type='academic_plan',
            resource_id=plan.id,
            details=f'Обновлён учебный план #{id}: {"; ".join(changes) if changes else "без изменений"}',
            ip_address=request.remote_addr
        )
        db.session.add(log)
        db.session.commit()
        
        flash('Учебный план обновлён!', 'success')
        return redirect(url_for('methodist.plan_detail', id=id))
    
    # ✅ ИСПРАВЛЕНО: определяем subjects_count
    subjects_count = PlanSubject.query.filter_by(plan_id=id).count()
    
    return render_template('methodist/plan_edit.html', 
                          plan=plan, 
                          is_edit=True, 
                          subjects_count=subjects_count)

@methodist_bp.route('/plans/<int:plan_id>/add_subject', methods=['POST'])
@login_required
@methodist_required
def plan_add_subject(plan_id):
    """Добавить предмет в учебный план"""
    plan = AcademicPlan.query.get_or_404(plan_id)
    subject_id = request.form.get('subject_id')
    class_type_id = request.form.get('class_type_id', type=int) or None
    semester = request.form.get('semester')
    hours = request.form.get('hours', type=int)
    exam_type = request.form.get('exam_type') or None
    teacher_id = request.form.get('teacher_id', type=int) or None
    
    if not all([subject_id, semester, hours]):
        flash('Предмет, семестр и часы обязательны!', 'danger')
        return redirect(url_for('methodist.plan_detail', id=plan_id))
    
    existing = PlanSubject.query.filter_by(
        plan_id=plan_id,
        subject_id=subject_id,
        semester=semester
    ).first()
    
    if existing:
        flash('Этот предмет уже добавлен в план на этот семестр!', 'warning')
        return redirect(url_for('methodist.plan_detail', id=plan_id))
    
    plan_subject = PlanSubject(
        plan_id=plan_id,
        subject_id=subject_id,
        class_type_id=class_type_id,
        semester=semester,
        hours=hours,
        exam_type=exam_type,
        teacher_id=teacher_id
    )
    db.session.add(plan_subject)
    
    total = db.session.query(db.func.sum(PlanSubject.hours))\
        .filter_by(plan_id=plan_id).scalar() or 0
    plan.total_hours = total
    
    log = SystemLog(
        user_id=session['user_id'],
        action='add_plan_subject',
        details=f'Добавлен предмет в план #{plan_id}: {Subject.query.get(subject_id).title}',
        ip_address=request.remote_addr
    )
    db.session.add(log)
    db.session.commit()
    
    flash('Предмет добавлен в учебный план!', 'success')
    return redirect(url_for('methodist.plan_detail', id=plan_id))

@methodist_bp.route('/plans/subject/<int:id>/edit', methods=['GET', 'POST'])
@login_required
@methodist_required
def edit_plan_subject(id):
    """Редактирование предмета в учебном плане"""
    plan_subject = PlanSubject.query.get_or_404(id)
    plan_id = plan_subject.plan_id
    
    if request.method == 'POST':
        hours = request.form.get('hours', type=int)
        semester = request.form.get('semester')
        class_type_id = request.form.get('class_type_id', type=int) or None
        exam_type = request.form.get('exam_type') or None
        teacher_id = request.form.get('teacher_id', type=int) or None
        
        if not hours or not semester:
            flash('Часы и семестр обязательны!', 'danger')
            return redirect(url_for('methodist.edit_plan_subject', id=id))
        
        old_hours = plan_subject.hours
        old_semester = plan_subject.semester
        old_teacher = plan_subject.teacher.name if plan_subject.teacher else None
        
        plan_subject.hours = hours
        plan_subject.semester = semester
        plan_subject.class_type_id = class_type_id
        plan_subject.exam_type = exam_type
        plan_subject.teacher_id = teacher_id
        
        total = db.session.query(db.func.sum(PlanSubject.hours))\
            .filter_by(plan_id=plan_id).scalar() or 0
        plan = AcademicPlan.query.get(plan_id)
        if plan:
            plan.total_hours = total
        
        changes = []
        if old_hours != hours:
            changes.append(f"часы: {old_hours} → {hours}")
        if old_semester != semester:
            changes.append(f"семестр: {old_semester} → {semester}")
        if old_teacher != (plan_subject.teacher.name if plan_subject.teacher else None):
            changes.append(f"преподаватель: {old_teacher} → {plan_subject.teacher.name if plan_subject.teacher else None}")
        
        log = SystemLog(
            user_id=session['user_id'],
            action='edit_plan_subject',
            resource_type='plan_subject',
            resource_id=plan_subject.id,
            details=f'Обновлён предмет в плане #{plan_id}: {"; ".join(changes) if changes else "без изменений"}',
            ip_address=request.remote_addr
        )
        db.session.add(log)
        db.session.commit()
        
        flash('Предмет в плане обновлён!', 'success')
        return redirect(url_for('methodist.plan_detail', id=plan_id))
    
    subjects = Subject.query.order_by(Subject.title).all()
    teachers = Teacher.query.order_by(Teacher.name).all()
    class_types = ClassType.query.order_by(ClassType.name).all()
    
    return render_template('methodist/plan_subject_edit.html',
                          plan_subject=plan_subject,
                          subjects=subjects,
                          teachers=teachers,
                          class_types=class_types)

@methodist_bp.route('/plans/<int:plan_id>/generate_workload', methods=['POST'])
@login_required
@methodist_required
def generate_workload_from_plan(plan_id):
    """Генерация нагрузки из учебного плана"""
    plan = AcademicPlan.query.get_or_404(plan_id)
    plan_subjects = PlanSubject.query.filter_by(plan_id=plan_id).all()
    
    if not plan_subjects:
        flash('В плане нет предметов для генерации нагрузки!', 'warning')
        return redirect(url_for('methodist.plan_detail', id=plan_id))
    
    created_count = 0
    skipped_count = 0
    
    for ps in plan_subjects:
        if ps.teacher_id:
            existing = Workload.query.filter_by(
                teacher_id=ps.teacher_id,
                subject_id=ps.subject_id,
                semester=f"Семестр {ps.semester}"
            ).first()
            
            if not existing:
                workload = Workload(
                    teacher_id=ps.teacher_id,
                    subject_id=ps.subject_id,
                    class_type_id=ps.class_type_id,
                    auditory_hours=ps.hours,
                    semester=f"Семестр {ps.semester}",
                    academic_plan_id=plan.id,
                    created_by=session['user_id']
                )
                workload.calculate_loads()
                db.session.add(workload)
                created_count += 1
            else:
                skipped_count += 1
    
    if created_count > 0:
        log = SystemLog(
            user_id=session['user_id'],
            action='generate_workload_from_plan',
            details=f'Сгенерировано {created_count} записей нагрузки из плана #{plan_id}',
            ip_address=request.remote_addr
        )
        db.session.add(log)
        db.session.commit()
        flash(f'Нагрузка сгенерирована! Создано: {created_count}, Пропущено: {skipped_count}', 'success')
        return redirect(url_for('methodist.workload_list'))
    else:
        flash(f'Нагрузка не сгенерирована. Все записи уже существуют (пропущено: {skipped_count})', 'info')
        return redirect(url_for('methodist.plan_detail', id=plan_id))

@methodist_bp.route('/plans/generate-bulk', methods=['GET', 'POST'])
@login_required
@methodist_required
def generate_workload_bulk():
    """Генерация нагрузки из нескольких учебных планов"""
    if request.method == 'POST':
        plan_ids = request.form.getlist('plan_ids')
        
        if not plan_ids:
            flash('Выберите хотя бы один учебный план!', 'warning')
            return redirect(url_for('methodist.generate_workload_bulk'))
        
        total_created = 0
        total_skipped = 0
        results = []
        
        for plan_id in plan_ids:
            plan = AcademicPlan.query.get_or_404(plan_id)
            plan_subjects = PlanSubject.query.filter_by(plan_id=plan_id).all()
            created_count = 0
            skipped_count = 0
            
            for ps in plan_subjects:
                if ps.teacher_id:
                    existing = Workload.query.filter_by(
                        teacher_id=ps.teacher_id,
                        subject_id=ps.subject_id,
                        semester=f"Семестр {ps.semester}"
                    ).first()
                    
                    if not existing:
                        workload = Workload(
                            teacher_id=ps.teacher_id,
                            subject_id=ps.subject_id,
                            class_type_id=ps.class_type_id,
                            auditory_hours=ps.hours,
                            semester=f"Семестр {ps.semester}",
                            academic_plan_id=plan.id,
                            created_by=session['user_id']
                        )
                        workload.calculate_loads()
                        db.session.add(workload)
                        created_count += 1
                    else:
                        skipped_count += 1
            
            results.append({
                'plan_name': plan.name,
                'plan_year': plan.year,
                'created': created_count,
                'skipped': skipped_count
            })
            total_created += created_count
            total_skipped += skipped_count
        
        if total_created > 0:
            log = SystemLog(
                user_id=session['user_id'],
                action='generate_workload_bulk',
                details=f'Сгенерировано {total_created} записей нагрузки из {len(plan_ids)} планов',
                ip_address=request.remote_addr
            )
            db.session.add(log)
            db.session.commit()
            flash(f'Нагрузка сгенерирована! Создано: {total_created}, Пропущено: {total_skipped}', 'success')
            return redirect(url_for('methodist.workload_list'))
        else:
            flash(f'Нагрузка не сгенерирована. Все записи уже существуют (пропущено: {total_skipped})', 'info')
            return redirect(url_for('methodist.academic_plans'))
    
    plans = AcademicPlan.query.order_by(AcademicPlan.year.desc(), AcademicPlan.name).all()
    return render_template('methodist/generate_workload_bulk.html', plans=plans)

@methodist_bp.route('/plans/subject/<int:id>/delete', methods=['POST'])
@login_required
@methodist_required
def plan_delete_subject(id):
    """Удалить предмет из учебного плана"""
    plan_subject = PlanSubject.query.get_or_404(id)
    plan_id = plan_subject.plan_id
    subject_title = plan_subject.subject.title if plan_subject.subject else ''
    
    db.session.delete(plan_subject)
    
    total = db.session.query(db.func.sum(PlanSubject.hours))\
        .filter_by(plan_id=plan_id).scalar() or 0
    plan = AcademicPlan.query.get(plan_id)
    if plan:
        plan.total_hours = total
    
    log = SystemLog(
        user_id=session['user_id'],
        action='delete_plan_subject',
        details=f'Удалён предмет из плана #{plan_id}: {subject_title}',
        ip_address=request.remote_addr
    )
    db.session.add(log)
    db.session.commit()
    
    flash('Предмет удалён из плана!', 'success')
    return redirect(url_for('methodist.plan_detail', id=plan_id))

@methodist_bp.route('/plans/<int:id>/delete', methods=['POST'])
@login_required
@methodist_required
def delete_academic_plan(id):
    """Удалить учебный план"""
    plan = AcademicPlan.query.get_or_404(id)
    
    # ✅ ИСПРАВЛЕНО: len() вместо .count()
    if len(plan.subjects) > 0:
        flash('Нельзя удалить план, в котором есть предметы! Сначала удалите все предметы.', 'danger')
        return redirect(url_for('methodist.academic_plans'))
    
    log = SystemLog(
        user_id=session['user_id'],
        action='delete_academic_plan',
        details=f'Удалён учебный план: {plan.name} ({plan.year})',
        ip_address=request.remote_addr
    )
    db.session.add(log)
    
    try:
        db.session.delete(plan)
        db.session.commit()
        flash(f'Учебный план "{plan.name}" удалён!', 'success')
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f'Error deleting plan {id}: {e}')
        flash('Ошибка при удалении учебного плана!', 'danger')
        return redirect(url_for('methodist.academic_plans'))

# ============================================================================
# API ENDPOINTS
# ============================================================================
@methodist_bp.route('/api/activity/heartbeat', methods=['POST'])
@csrf.exempt
@login_required
@methodist_required
def activity_heartbeat():
    """API: обновить активность пользователя"""
    from models import UserActivity
    
    if 'user_id' not in session:
        return jsonify({'status': 'error', 'message': 'Не авторизован'}), 401
    
    try:
        data = request.get_json() or {}
        page = data.get('page', request.referrer or '/')
        UserActivity.update_activity(session['user_id'], page)
        
        return jsonify({
            'status': 'ok',
            'timestamp': datetime.now(timezone.utc).isoformat(),
            'user_id': session['user_id']
        })
    except Exception as e:
        current_app.logger.error(f'Heartbeat error: {e}')
        return jsonify({'status': 'error', 'message': str(e)}), 500

@methodist_bp.route('/api/colleagues/online')
@login_required
@methodist_required
def colleagues_online_api():
    """API: список коллег онлайн"""
    from models import UserActivity, User
    
    current_user = User.query.get(session['user_id'])
    if not current_user or not current_user.role_name:
        return jsonify({'html': '', 'count': 0})
    
    colleagues = UserActivity.get_online_users_by_role(
        current_user.role_name,
        minutes_threshold=5
    )
    
    html = ''
    count = 0
    for activity in colleagues:
        if activity.user_id != current_user.id:
            page_short = (activity.current_page or '').split('/')[-1][:25]
            html += f'''
            <li class="list-group-item d-flex justify-content-between align-items-center py-2">
                <div>
                    <span class="badge bg-success rounded-circle me-2" style="width:8px;height:8px;"></span>
                    <strong>{activity.user.username}</strong>
                    {f'<br><small class="text-muted">{page_short}</small>' if page_short else ''}
                </div>
                <small class="text-muted">{activity.last_seen.strftime('%H:%M')}</small>
            </li>
            '''
            count += 1
    
    if not html:
        html = '<li class="list-group-item text-center text-muted py-3">Нет коллег онлайн</li>'
    
    return jsonify({'html': html.strip(), 'count': count})

@methodist_bp.route('/workload/print')
@login_required
@methodist_required
def workload_print():
    """Печатная версия нагрузки"""
    faculty_id = request.args.get('faculty_id', type=int)
    department_id = request.args.get('department_id', type=int)
    teacher_id = request.args.get('teacher_id', type=int)
    semester = request.args.get('semester', '')
    course = request.args.get('course', type=int)
    
    query = Workload.query
    if faculty_id:
        query = query.filter_by(faculty_id=faculty_id)
    if department_id:
        query = query.filter_by(department_id=department_id)
    if teacher_id:
        query = query.filter_by(teacher_id=teacher_id)
    if semester:
        query = query.filter_by(semester=semester)
    if course:
        query = query.filter_by(course=course)
    
    workloads = query.order_by(
        Workload.faculty_id,
        Workload.department_id,
        Workload.subject_id
    ).all()
    
    stats = {
        'total_records': len(workloads),
        'total_hours': sum(w.total_hours for w in workloads),
        'total_zet': sum(w.zet for w in workloads),
        'teachers_count': len(set(w.teacher_id for w in workloads)),
    }
    
    filters = {}
    if semester:
        filters['semester'] = semester
    if course:
        filters['course'] = f'{course} курс'
    if faculty_id:
        faculty = Faculty.query.get(faculty_id)
        if faculty:
            filters['faculty'] = faculty.name
    
    return render_template('methodist/workload_print.html',
                          workloads=workloads,
                          stats=stats,
                          filters=filters,
                          now=datetime.now())

@methodist_bp.route('/workload/export-excel')
@login_required
@methodist_required
def workload_export_excel():
    """Экспорт нагрузки в Excel"""
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font, Alignment, Border, Side, PatternFill
        from openpyxl.utils import get_column_letter
    except ImportError:
        flash('Библиотека openpyxl не установлена! Установите: pip install openpyxl', 'danger')
        return redirect(url_for('methodist.workload_list'))
    
    faculty_id = request.args.get('faculty_id', type=int)
    department_id = request.args.get('department_id', type=int)
    teacher_id = request.args.get('teacher_id', type=int)
    semester = request.args.get('semester', '')
    course = request.args.get('course', type=int)
    
    query = Workload.query
    if faculty_id:
        query = query.filter_by(faculty_id=faculty_id)
    if department_id:
        query = query.filter_by(department_id=department_id)
    if teacher_id:
        query = query.filter_by(teacher_id=teacher_id)
    if semester:
        query = query.filter_by(semester=semester)
    if course:
        query = query.filter_by(course=course)
    
    workloads = query.order_by(
        Workload.semester,
        Workload.faculty_id,
        Workload.department_id,
        Workload.subject_id
    ).all()
    
    from collections import OrderedDict
    semesters = OrderedDict()
    for w in workloads:
        sem_name = w.semester or 'Без семестра'
        if sem_name not in semesters:
            semesters[sem_name] = []
        semesters[sem_name].append(w)
    
    wb = Workbook()
    
    header_font = Font(bold=True, size=11, color="FFFFFF")
    header_fill = PatternFill(start_color="1e2b37", end_color="1e2b37", fill_type="solid")
    header_alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    cell_font = Font(size=10)
    cell_alignment = Alignment(horizontal="left", vertical="center")
    cell_alignment_center = Alignment(horizontal="center", vertical="center")
    thin_border = Border(
        left=Side(style='thin'),
        right=Side(style='thin'),
        top=Side(style='thin'),
        bottom=Side(style='thin')
    )
    total_font = Font(bold=True, size=10)
    total_fill = PatternFill(start_color="f8f9fa", end_color="f8f9fa", fill_type="solid")
    
    if 'Sheet' in wb.sheetnames:
        del wb['Sheet']
    
    for sem_idx, (sem_name, sem_workloads) in enumerate(semesters.items(), 1):
        ws = wb.create_sheet(title=sem_name[:31])
        
        ws.merge_cells('A1:H1')
        ws['A1'] = 'Учебный План 360°'
        ws['A1'].font = Font(bold=True, size=16)
        ws['A1'].alignment = Alignment(horizontal="center")
        
        ws.merge_cells('A2:H2')
        ws['A2'] = f'Отчёт по учебной нагрузке — {sem_name}'
        ws['A2'].font = Font(bold=True, size=12)
        ws['A2'].alignment = Alignment(horizontal="center")
        
        ws['A3'] = f'Сформирован: {datetime.now().strftime("%d.%m.%Y %H:%M")}'
        ws['A3'].font = Font(italic=True, size=10)
        
        headers = ['№', get_term()['teacher'], get_term()['department'], 'Предмет', get_term()['group'], 'Курс', 'Семестр', 'Часов', 'ЗЕТ', 'План']
        for col, header in enumerate(headers, 1):
            cell = ws.cell(row=6, column=col, value=header)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = header_alignment
            cell.border = thin_border
        
        for row_idx, load in enumerate(sem_workloads, 1):
            ws.cell(row=row_idx + 6, column=1, value=row_idx).alignment = cell_alignment_center
            ws.cell(row=row_idx + 6, column=2, value=load.teacher.name if load.teacher else '—').font = Font(bold=True)
            ws.cell(row=row_idx + 6, column=3, value=load.teacher.department.name if load.teacher and load.teacher.department else '—')
            ws.cell(row=row_idx + 6, column=4, value=load.subject.title if load.subject else '—')
            ws.cell(row=row_idx + 6, column=5, value=load.group.name if load.group else '—')
            ws.cell(row=row_idx + 6, column=6, value=f'{load.course} курс' if load.course else '—').alignment = cell_alignment_center
            ws.cell(row=row_idx + 6, column=7, value=load.semester or '—').alignment = cell_alignment_center
            ws.cell(row=row_idx + 6, column=8, value=load.total_hours or 0).alignment = cell_alignment_center
            ws.cell(row=row_idx + 6, column=9, value=round(load.zet, 1) if load.zet else 0).alignment = cell_alignment_center
            ws.cell(row=row_idx + 6, column=10, value=load.academic_plan.name if load.academic_plan else '—')
            
            for col in range(1, 11):
                cell = ws.cell(row=row_idx + 6, column=col)
                cell.font = cell_font
                cell.alignment = cell_alignment if col not in [1, 6, 7, 8, 9] else cell_alignment_center
                cell.border = thin_border
        
        total_row = len(sem_workloads) + 7
        ws.merge_cells(f'A{total_row}:G{total_row}')
        ws.cell(row=total_row, column=1, value=f'Итого за семестр "{sem_name}":').font = Font(bold=True, size=11)
        ws.cell(row=total_row, column=1).alignment = Alignment(horizontal="right")
        ws.cell(row=total_row, column=1).border = thin_border
        ws.cell(row=total_row, column=1).fill = total_fill
        
        sem_total_hours = sum(w.total_hours or 0 for w in sem_workloads)
        sem_total_zet = round(sum(w.zet or 0 for w in sem_workloads), 1)
        
        ws.cell(row=total_row, column=8, value=sem_total_hours).font = total_font
        ws.cell(row=total_row, column=8).alignment = cell_alignment_center
        ws.cell(row=total_row, column=8).border = thin_border
        ws.cell(row=total_row, column=8).fill = total_fill
        
        ws.cell(row=total_row, column=9, value=sem_total_zet).font = total_font
        ws.cell(row=total_row, column=9).alignment = cell_alignment_center
        ws.cell(row=total_row, column=9).border = thin_border
        ws.cell(row=total_row, column=9).fill = total_fill
        
        column_widths = [5, 30, 25, 35, 15, 10, 12, 10, 8, 30]
        for i, width in enumerate(column_widths, 1):
            ws.column_dimensions[get_column_letter(i)].width = width
        
        ws.auto_filter.ref = ws.dimensions
    
    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    
    log = SystemLog(
        user_id=session['user_id'],
        action='export_workload_excel',
        details=f'Экспорт нагрузки в Excel ({len(workloads)} записей, {len(semesters)} семестров)',
        ip_address=request.remote_addr
    )
    db.session.add(log)
    db.session.commit()
    
    filename = f'workload_{datetime.now().strftime("%Y%m%d_%H%M%S")}.xlsx'
    return send_file(
        output,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        as_attachment=True,
        download_name=filename
    )

# ============================================================================
# ЗАВЕДУЮЩИЕ КАФЕДРАМИ
# ============================================================================
@methodist_bp.route('/departments/<int:id>/set-head', methods=['GET', 'POST'])
@login_required
@methodist_required
def set_department_head(id):
    """Назначить заведующего кафедрой"""
    department = Department.query.get_or_404(id)
    
    if request.method == 'POST':
        teacher_id = request.form.get('teacher_id', type=int)
        old_head = department.head_teacher.name if department.head_teacher else None
        department.head_teacher_id = teacher_id
        
        new_head = Teacher.query.get(teacher_id).name if teacher_id else None
        log = SystemLog(
            user_id=session['user_id'],
            action='set_department_head',
            resource_type='department',
            resource_id=department.id,
            details=f'{get_term()["department"]} "{department.name}": {get_term()["dept_head"].lower()} {old_head or "не назначен"} → {new_head or "не назначен"}',
            ip_address=request.remote_addr
        )
        db.session.add(log)
        db.session.commit()
        
        flash(f'Заведующий кафедрой назначен: {new_head or "не назначен"}', 'success')
        return redirect(url_for('methodist.departments'))
    
    teachers = Teacher.query.order_by(Teacher.name).all()
    return render_template('methodist/set_department_head.html',
                          department=department,
                          teachers=teachers)

@methodist_bp.route('/departments/<int:id>/remove-head', methods=['POST'])
@login_required
@methodist_required
def remove_department_head(id):
    """Снять заведующего кафедрой"""
    department = Department.query.get_or_404(id)
    old_head = department.head_teacher.name if department.head_teacher else None
    department.head_teacher_id = None
    
    log = SystemLog(
        user_id=session['user_id'],
        action='remove_department_head',
        resource_type='department',
        resource_id=department.id,
        details=f'{get_term()["department"]} "{department.name}": {get_term()["dept_head"].lower()} {old_head} снят',
        ip_address=request.remote_addr
    )
    db.session.add(log)
    db.session.commit()
    
    flash(f'Заведующий кафедрой снят: {old_head}', 'success')
    return redirect(url_for('methodist.departments'))