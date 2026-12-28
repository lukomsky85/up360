"""
🏫 Учебный План - Маршруты деканата
✅ ИСПРАВЛЕНО: datetime.utcnow() → datetime.now(timezone.utc)
✅ ИСПРАВЛЕНО: Heartbeat возвращает 200 даже при ошибке
✅ ИСПРАВЛЕНО: Добавлен импорт csv
✅ ИСПРАВЛЕНО: Убран @dean_required с heartbeat
✅ ИСПРАВЛЕНО: Heartbeat принимает и GET и POST методы
"""
from utils.terminology import get_term
from flask import Blueprint, render_template, request, redirect, url_for, flash, session, send_file, jsonify
from models import (
    Student, StudentGroup, GradeSheet, Grade, Subject, Teacher, SystemLog,
    Order, OrderStudent, Faculty, Department, User, UserActivity, Notification,
    Attendance, LessonTime
)
from decorators import login_required, dean_required
from extensions import db, csrf
from datetime import datetime, timezone, timedelta
import io
import csv

# Создание Blueprint
dean_bp = Blueprint('dean', __name__, url_prefix='/dean')

# ============================================================================
# ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ
# ============================================================================
def notify_role_colleagues(current_user, action, resource_type, resource_id=None, message=None):
    """
    Отправить уведомление всем коллегам с той же ролью
    """
    if not current_user or not current_user.role_name:
        return 0
    
    # Шаблоны сообщений для разных действий
    templates = {
        'create_order': '{user} создал приказ {resource}',
        'sign_order': '{user} подписал приказ {resource}',
        'edit_order': '{user} изменил приказ {resource}',
        'delete_order': '{user} удалил приказ {resource}',
        'create_gradesheet': '{user} создал ведомость {resource}',
        'sign_gradesheet': '{user} подписал ведомость {resource}',
        'edit_student': '{user} изменил данные студента {resource}',
        'delete_student': '{user} отчислил студента {resource}',
        'create_group': '{user} создал группу {resource}',
        'default': '{user} выполнил действие "{action}" с {resource}'
    }
    
    # Формируем сообщение
    resource_str = f"{resource_type} #{resource_id}" if resource_id else resource_type
    template = templates.get(action, templates['default'])
    final_message = message or template.format(
        user=current_user.username,
        action=action,
        resource=resource_str
    )
    
    # Находим коллег с той же ролью (кроме текущего пользователя)
    colleagues = User.query.filter(
        User.role_name == current_user.role_name,
        User.id != current_user.id
    ).all()
    
    # Создаём уведомления
    notifications_created = 0
    for colleague in colleagues:
        notification = Notification(
            user_id=colleague.id,
            title=f"🔄 Действие коллеги",
            message=final_message,
            type='info',
            link=f"/dean/orders/{resource_id}" if resource_id and resource_type == 'order' else None,
            created_at=datetime.now(timezone.utc)
        )
        db.session.add(notification)
        notifications_created += 1
    
    if notifications_created > 0:
        db.session.commit()
    
    return notifications_created


def log_user_action(user_id, action, resource_type=None, resource_id=None, details=None, ip_address=None):
    """
    Записать действие пользователя в журнал
    """
    log = SystemLog(
        user_id=user_id,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        details=details,
        ip_address=ip_address
    )
    db.session.add(log)
    return log


# ============================================================================
# МАРШРУТЫ ДЕКАНАТА
# ============================================================================

def _render_order_students(order):
    """Рендерит строки таблицы студентов в приказе (совместимо с Python 3.10)."""
    rows = []
    for i, os in enumerate(order.order_students_list):
        group = (os.new_group.name if os.new_group else
                 (os.previous_group.name if os.previous_group else '—'))
        reason_td = ('<td>' + (os.reason or '—') + '</td>'
                     if order.order_type == 'expulsion' else '')
        rows.append(
            f'<tr>'
            f'<td>{i+1}</td>'
            f'<td>{os.student.full_name}</td>'
            f'<td>{group}</td>'
            f'{reason_td}'
            f'</tr>'
        )
    return '\n'.join(rows)

@dean_bp.route('/')
@login_required
@dean_required
def dashboard():
    """Главная панель деканата"""
    # Обновляем активность пользователя
    if 'user_id' in session:
        UserActivity.update_activity(session['user_id'], request.path)
    
    students_count = Student.query.count()
    groups_count = StudentGroup.active().count()
    grade_sheets_count = GradeSheet.query.count()
    active_students = Student.query.filter_by(status='active').count()
    orders_count = Order.query.count()
    pending_orders = Order.query.filter_by(status='draft').count()
    
    # Получаем коллег онлайн
    colleagues_online = []
    if session.get('user_id'):
        current_user = User.query.get(session['user_id'])
        if current_user and current_user.role_name:
            colleagues_online = UserActivity.get_online_users_by_role(
                current_user.role_name,
                minutes_threshold=5
            )
    
    # Статистика посещаемости за 30 дней
    from datetime import date as _d, timedelta as _td2
    from sqlalchemy import func as _f2
    _att_pct = 0
    _top_abs = []
    _lt = []
    _t_att = 0
    _a_att = 0
    try:
        _mago = _d.today() - _td2(days=30)
        _t_att = Attendance.query.filter(Attendance.lesson_date >= _mago).count()
        _a_att = Attendance.query.filter(Attendance.lesson_date >= _mago, Attendance.status=='absent').count()
        _att_pct = round((1 - _a_att / _t_att) * 100) if _t_att > 0 else 0
        _rows = db.session.query(Attendance.student_id, _f2.count(Attendance.id).label('c')).filter(
            Attendance.lesson_date >= _mago, Attendance.status=='absent'
        ).group_by(Attendance.student_id).order_by(_f2.count(Attendance.id).desc()).limit(5).all()
        for _r in _rows:
            _s = db.session.get(Student, _r.student_id)
            if _s:
                _top_abs.append({'student': _s, 'absents': _r.c})
        _lt = LessonTime.query.order_by(LessonTime.lesson_number).all()
    except Exception:
        pass

    from utils import dean_home as DH
    from utils.teacher_home import day_label
    home = DH.build(_d.today())
    return render_template('dean/dashboard.html',
        home=home, day=day_label(_d.today(), _d.today()),
        pending_sheets=GradeSheet.query.filter(GradeSheet.status.in_(('pending', 'submitted'))).count(),
        students_count=students_count,
        groups_count=groups_count,
        grade_sheets_count=grade_sheets_count,
        active_students=active_students,
        orders_count=orders_count,
        pending_orders=pending_orders,
        colleagues_online=colleagues_online,
        attendance_pct=_att_pct,
        top_absents=_top_abs,
        lesson_times=_lt,
        absent_count=_a_att,
        total_att=_t_att)


@dean_bp.route('/groups', methods=['GET', 'POST'])
@login_required
@dean_required
def groups():
    """Управление учебными группами"""
    if 'user_id' in session:
        UserActivity.update_activity(session['user_id'], request.path)
    
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        specialty = request.form.get('specialty', '').strip()
        year = request.form.get('year', '')
        department = request.form.get('department', '').strip()
        curator_id = request.form.get('curator_id')
        faculty_id = request.form.get('faculty_id')
        
        if not name or not specialty or not year:
            flash('Название, специальность и курс обязательны!', 'danger')
            return redirect(url_for('dean.groups'))
        
        if StudentGroup.query.filter_by(name=name).first():
            flash('Группа с таким названием уже существует!', 'warning')
            return redirect(url_for('dean.groups'))
        
        new_group = StudentGroup(
            name=name,
            specialty=specialty,
            year=int(year),
            department=department,
            curator_id=curator_id if curator_id else None,
            faculty_id=faculty_id if faculty_id else None
        )
        db.session.add(new_group)
        db.session.flush()
        
        # Логируем создание группы
        log_user_action(
            user_id=session['user_id'],
            action='create_group',
            resource_type='group',
            resource_id=new_group.id,
            details=f'Создана группа {name}',
            ip_address=request.remote_addr
        )
        
        # Уведомляем коллег
        current_user = User.query.get(session['user_id'])
        if current_user:
            notify_role_colleagues(
                current_user=current_user,
                action='create_group',
                resource_type='group',
                resource_id=new_group.id
            )
        
        db.session.commit()
        flash('Группа создана! Коллеги уведомлены.', 'success')
        return redirect(url_for('dean.groups'))
    
    from utils import groups_list as GL           # 3.4.6: поиск, фильтры, разделы по факультетам
    v = GL.build(request.args)
    teachers = Teacher.query.order_by(Teacher.name).all()
    faculties = Faculty.query.order_by(Faculty.name).all()
    return render_template('dean/groups.html', v=v, teachers=teachers, faculties=faculties,
                           show_archive=v['archive'], only_free=v['f']['no_curator'])


@dean_bp.route('/groups/<int:group_id>/curator', methods=['POST'])
@login_required
@dean_required
def group_curator(group_id):
    """Назначить, сменить или снять куратора группы (3.3.1)."""
    group = db.session.get(StudentGroup, group_id)
    if not group:
        flash('Группа не найдена', 'warning')
        return redirect(url_for('dean.groups'))
    raw = (request.form.get('curator_id') or '').strip()
    new_id = int(raw) if raw.isdigit() else None
    teacher = db.session.get(Teacher, new_id) if new_id else None
    if new_id and not teacher:
        flash('Преподаватель не найден', 'warning')
        return redirect(request.referrer or url_for('dean.groups'))
    old = group.curator
    if (old.id if old else None) == new_id:
        return redirect(request.referrer or url_for('dean.groups'))
    group.curator_id = new_id
    log_user_action(user_id=session['user_id'], action='group_curator', resource_type='group', resource_id=group.id,
                    details=f'Куратор группы {group.name}: {old.name if old else "—"} → {teacher.name if teacher else "—"}',
                    ip_address=request.remote_addr)
    if teacher:
        for u in User.query.filter(User.teacher_id == teacher.id, User.is_active == True).all():  # noqa: E712
            db.session.add(Notification(user_id=u.id, title='Вы назначены куратором',
                                        message=f'Вы назначены куратором группы {group.name}. Сводка группы — в разделе «Куратору».',
                                        type='info', link=f'/curator/?group_id={group.id}'))
    if old:
        for u in User.query.filter(User.teacher_id == old.id, User.is_active == True).all():  # noqa: E712
            db.session.add(Notification(user_id=u.id, title='Кураторство снято',
                                        message=f'Вы больше не куратор группы {group.name}.', type='info'))
    db.session.commit()
    if teacher:
        flash(f'{group.name}: куратор — {teacher.name}', 'success')
    else:
        flash(f'{group.name}: куратор снят', 'success')
    return redirect(request.referrer or url_for('dean.groups'))


@dean_bp.route('/groups/<int:group_id>/summary')
@login_required
@dean_required
def group_summary(group_id):
    """Сводная ведомость группы за семестр (3.4.4), как в ММИС."""
    from utils import group_summary as GS
    group = StudentGroup.query.get_or_404(group_id)
    sems = GS.semesters(group.id)
    sem = request.args.get('semester') or (sems[-1] if sems else '')
    if sems and sem not in sems:
        sem = sems[-1]
    d = GS.build(group, sem) if sem else None
    if d and request.args.get('export') == 'xlsx':
        from flask import send_file
        return send_file(GS.xlsx(d), as_attachment=True, download_name=f'Сводная_{GS.base_name(group.name)}_{sem}сем.xlsx',
                         mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    return render_template('dean/group_summary.html', group=group, d=d, semesters=sems, semester=sem,
                           related=GS.related_groups(group))


@dean_bp.route('/students', methods=['GET', 'POST'])
@login_required
@dean_required
def students():
    """Управление студентами"""
    if 'user_id' in session:
        UserActivity.update_activity(session['user_id'], request.path)
    
    if request.method == 'POST':
        full_name = request.form.get('full_name', '').strip()
        group_id = request.form.get('group_id')
        email = request.form.get('email', '').strip()
        phone = request.form.get('phone', '').strip()
        enrollment_year = request.form.get('enrollment_year', '').strip()[:4]
        record_book = request.form.get('record_book', '').strip()[:30] or None
        
        if not full_name or not group_id or not enrollment_year:
            flash('ФИО, группа и год поступления обязательны!', 'danger')
            return redirect(url_for('dean.students'))
        
        new_student = Student(
            full_name=full_name,
            group_id=group_id,
            email=email,
            phone=phone,
            enrollment_year=enrollment_year
        )
        if record_book and hasattr(Student, 'record_book'):
            new_student.record_book = record_book
        db.session.add(new_student)
        db.session.flush()
        
        # Логируем создание студента
        log_user_action(
            user_id=session['user_id'],
            action='create_student',
            resource_type='student',
            resource_id=new_student.id,
            details=f'Создан студент {full_name}',
            ip_address=request.remote_addr
        )
        
        # Уведомляем коллег
        current_user = User.query.get(session['user_id'])
        if current_user:
            notify_role_colleagues(
                current_user=current_user,
                action='create_student',
                resource_type='student',
                resource_id=new_student.id
            )
        
        db.session.commit()
        flash(f'{get_term()["student"]} {full_name} добавлен', 'success')
        return redirect(url_for('dean.students', group_id=group_id))
    
    from utils import students_list as SL          # 3.7.14: вкладки, поиск, страницы, долги
    L = SL.build(request.args)
    groups = StudentGroup.active().order_by(StudentGroup.name).all()
    return render_template('dean/students.html', L=L, groups=groups)


@dean_bp.route('/students/<int:id>')
@login_required
@dean_required
def student_detail(id):
    """Детальная информация о студенте"""
    if 'user_id' in session:
        UserActivity.update_activity(session['user_id'], request.path)
    
    student = Student.query.get_or_404(id)
    # Журналирование доступа к персональным данным (152-ФЗ)
    if 'user_id' in session:
        db.session.add(SystemLog(
            user_id=session['user_id'],
            action='view_student',
            resource_type='student',
            resource_id=student.id,
            details=f'Просмотр карточки студента: {student.full_name}',
            ip_address=request.remote_addr,
        ))
        db.session.commit()
    grades = Grade.query.filter_by(student_id=id).filter(Grade.grade.isnot(None), Grade.grade != '').order_by(Grade.academic_year.desc(), Grade.grade_date.desc()).all()
    
    # Группировка оценок по предметам
    subject_grades = {}
    for grade in grades:
        subject = grade.subject.title
        if subject not in subject_grades:
            subject_grades[subject] = {
                'grades': [], 'count': 0, 'excellent': 0, 'good': 0,
                'satisfactory': 0, 'unsatisfactory': 0, 'numeric_grades': []
            }
        subject_grades[subject]['grades'].append(grade)
        subject_grades[subject]['count'] += 1
        
        if grade.grade == '5':
            subject_grades[subject]['excellent'] += 1
            subject_grades[subject]['numeric_grades'].append(5)
        elif grade.grade == '4':
            subject_grades[subject]['good'] += 1
            subject_grades[subject]['numeric_grades'].append(4)
        elif grade.grade == '3':
            subject_grades[subject]['satisfactory'] += 1
            subject_grades[subject]['numeric_grades'].append(3)
        elif grade.grade in ['2', 'н/я']:
            subject_grades[subject]['unsatisfactory'] += 1
            subject_grades[subject]['numeric_grades'].append(2)
        
        numeric = subject_grades[subject]['numeric_grades']
        subject_grades[subject]['avg'] = round(sum(numeric) / len(numeric), 2) if numeric else 0
    
    total_grades = len(grades)
    excellent = len([g for g in grades if g.grade == '5'])
    good = len([g for g in grades if g.grade == '4'])
    satisfactory = len([g for g in grades if g.grade == '3'])
    unsatisfactory = len([g for g in grades if g.grade in ['2', 'н/я']])
    numeric_grades = [int(g.grade) for g in grades if g.grade in ['2', '3', '4', '5']]
    avg_grade = round(sum(numeric_grades) / len(numeric_grades), 2) if numeric_grades else 0
    
    grade_sheets = GradeSheet.query.filter_by(group_id=student.group_id).order_by(GradeSheet.created_at.desc()).all()
    try:                                                    # 3.4.0: история движения
        from models import StudentMovement
        movements = StudentMovement.query.filter_by(student_id=id) \
            .order_by(StudentMovement.date.is_(None), StudentMovement.date, StudentMovement.id).all()
    except Exception:
        db.session.rollback()
        movements = []
    
    return render_template('dean/student_detail.html', movements=movements,
                         student=student, grades=grades, subject_grades=subject_grades,
                         total_grades=total_grades, excellent=excellent, good=good,
                         satisfactory=satisfactory, unsatisfactory=unsatisfactory,
                         avg_grade=avg_grade, grade_sheets=grade_sheets)


@dean_bp.route('/students/<int:id>/edit', methods=['GET', 'POST'])
@login_required
@dean_required
def student_edit(id):
    """Редактирование студента"""
    if 'user_id' in session:
        UserActivity.update_activity(session['user_id'], request.path)
    
    student = Student.query.get_or_404(id)
    
    if request.method == 'POST':
        full_name = request.form.get('full_name', '').strip()
        email = request.form.get('email', '').strip()
        phone = request.form.get('phone', '').strip()
        group_id = request.form.get('group_id')
        status = request.form.get('status')
        enrollment_year = request.form.get('enrollment_year', '').strip()
        
        if not full_name:
            flash('ФИО студента обязательно!', 'danger')
            return redirect(url_for('dean.student_edit', id=id))
        
        # Проверяем изменения для логирования
        changes = []
        if student.full_name != full_name:
            changes.append(f"ФИО: {student.full_name} → {full_name}")
        if student.group_id != int(group_id) if group_id else False:
            changes.append(f"Группа: {student.group_id} → {group_id}")
        if student.status != status:
            changes.append(f"Статус: {student.status} → {status}")
        
        student.full_name = full_name
        student.email = email
        student.phone = phone
        student.group_id = group_id
        student.status = status
        student.enrollment_year = enrollment_year
        db.session.flush()
        
        # Логируем изменения
        if changes:
            log_user_action(
                user_id=session['user_id'],
                action='edit_student',
                resource_type='student',
                resource_id=student.id,
                details=f'Изменения: {"; ".join(changes)}',
                ip_address=request.remote_addr
            )
        
        # Уведомляем коллег
        current_user = User.query.get(session['user_id'])
        if current_user:
            notify_role_colleagues(
                current_user=current_user,
                action='edit_student',
                resource_type='student',
                resource_id=student.id
            )
        
        db.session.commit()
        flash('Данные студента обновлены! Коллеги уведомлены.', 'success')
        return redirect(url_for('dean.student_detail', id=id))
    
    groups = StudentGroup.active().order_by(StudentGroup.name).all()
    return render_template('dean/student_edit.html', student=student, groups=groups)


@dean_bp.route('/students/<int:id>/delete', methods=['POST'])
@login_required
@dean_required
def student_delete(id):
    """Удаление студента (мягкое)"""
    if 'user_id' in session:
        UserActivity.update_activity(session['user_id'], request.path)
    
    student = Student.query.get_or_404(id)
    
    try:
        student.status = 'expelled'
        
        # Логируем отчисление
        log_user_action(
            user_id=session['user_id'],
            action='delete_student',
            resource_type='student',
            resource_id=student.id,
            details=f'Студент {student.full_name} помечен как отчисленный',
            ip_address=request.remote_addr
        )
        
        # Уведомляем коллег
        current_user = User.query.get(session['user_id'])
        if current_user:
            notify_role_colleagues(
                current_user=current_user,
                action='delete_student',
                resource_type='student',
                resource_id=student.id
            )
        
        db.session.commit()
        flash(f'{get_term()["student"]} помечен как отчисленный! Коллеги уведомлены.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Ошибка: {str(e)}', 'danger')
    
    return redirect(url_for('dean.students'))


@dean_bp.route('/gradesheets', methods=['GET', 'POST'])
@login_required
@dean_required
def gradesheets():
    """Управление ведомостями"""
    if 'user_id' in session:
        UserActivity.update_activity(session['user_id'], request.path)
    
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        group_id = request.form.get('group_id')
        subject_id = request.form.get('subject_id')
        teacher_id = request.form.get('teacher_id')
        semester = request.form.get('semester')
        academic_year = request.form.get('academic_year')
        exam_type = request.form.get('exam_type')
        
        if not all([name, group_id, subject_id, teacher_id, semester, academic_year, exam_type]):
            flash('Все поля обязательны!', 'danger')
            return redirect(url_for('dean.gradesheets'))
        
        new_sheet = GradeSheet(
            name=name, group_id=group_id, subject_id=subject_id, teacher_id=teacher_id,
            semester=semester, academic_year=academic_year, exam_type=exam_type
        )
        db.session.add(new_sheet)
        db.session.flush()
        
        # Логируем создание ведомости
        log_user_action(
            user_id=session['user_id'],
            action='create_gradesheet',
            resource_type='gradesheet',
            resource_id=new_sheet.id,
            details=f'Создана ведомость {name}',
            ip_address=request.remote_addr
        )
        
        # Уведомляем коллег
        current_user = User.query.get(session['user_id'])
        if current_user:
            notify_role_colleagues(
                current_user=current_user,
                action='create_gradesheet',
                resource_type='gradesheet',
                resource_id=new_sheet.id
            )
        
        db.session.commit()
        flash('Ведомость создана! Коллеги уведомлены.', 'success')
        return redirect(url_for('dean.gradesheets'))
    
    from utils import sheet_search as ss          # 3.4.5: поиск и страницы вместо всего списка
    r = ss.search(GradeSheet.query, request.args)
    groups = StudentGroup.active().order_by(StudentGroup.name).all()
    subjects = Subject.query.order_by(Subject.title).all()
    teachers = Teacher.query.order_by(Teacher.name).all()
    
    # 3.7.11: ведомости, где перенос из ММИС не смог определить преподавателя
    ph = Teacher.query.filter_by(name='Преподаватель не указан').first()
    no_teacher = None
    if ph:
        q_ph = GradeSheet.query.filter_by(teacher_id=ph.id)
        no_teacher = {'id': ph.id, 'all': q_ph.count(), 'open': q_ph.filter(GradeSheet.status.notin_(('signed', 'archived'))).count()}
    return render_template('dean/gradesheets.html',
                         grade_sheets=r['items'], r=r, ss=ss, endpoint='dean.gradesheets', endpoint_args={},
                         groups=groups, subjects=subjects, teachers=teachers, no_teacher=no_teacher,
                         arch=_arch_info())


@dean_bp.route('/gradesheets/pending')
@login_required
@dean_required
def pending_gradesheets():
    """Ведомости на подписании"""
    if 'user_id' in session:
        UserActivity.update_activity(session['user_id'], request.path)
    
    # 3.7.6: здесь ведомости, которые преподаватели отправили на подпись (раньше по ошибке показывались черновики)
    from utils import sheet_flow as SF
    from utils import sheet_view as sv
    grade_sheets = GradeSheet.query.filter(GradeSheet.status.in_(('pending', 'submitted'))).all()
    sent = {}
    for gs in grade_sheets:
        x = SF.last_submit(gs)
        sent[gs.id] = x.created_at if x else None
    grade_sheets.sort(key=lambda g: (sent.get(g.id) is None, str(sent.get(g.id) or g.created_at or ''), g.id))   # давно ждущие — сверху
    info = {gs.id: sv.build(gs) for gs in grade_sheets[:200]}
    from utils.sheet_archive import current_year as _cy                  # 3.7.32: черновики текущего года
    drafts = GradeSheet.query.filter(GradeSheet.status == 'draft', GradeSheet.academic_year == _cy()).count()
    return render_template('dean/pending_gradesheets.html', grade_sheets=grade_sheets, sent=sent, info=info, drafts=drafts)


@dean_bp.route('/gradesheet/<int:id>')
@login_required
@dean_required
def gradesheet_detail(id):
    """Детали ведомости"""
    if 'user_id' in session:
        UserActivity.update_activity(session['user_id'], request.path)
    
    grade_sheet = GradeSheet.query.get_or_404(id)
    from utils import sheet_view as sv
    no_teacher = bool(grade_sheet.teacher and grade_sheet.teacher.name == 'Преподаватель не указан')
    teachers = Teacher.query.filter(Teacher.name != 'Преподаватель не указан').order_by(Teacher.name).all()
    return render_template('dean/gradesheet_detail.html', grade_sheet=grade_sheet, v=sv.build(grade_sheet), sv=sv,
                           teachers=teachers, no_teacher=no_teacher)


@dean_bp.route('/gradesheet/<int:id>/teacher', methods=['POST'])
@login_required
@dean_required
def assign_gradesheet_teacher(id):
    """3.7.11: назначить преподавателя ведомости. Повторный перенос из ММИС его не перезапишет."""
    from utils import sheet_flow as SF
    grade_sheet = GradeSheet.query.get_or_404(id)
    t = db.session.get(Teacher, request.form.get('teacher_id', type=int) or 0)
    if not t:
        flash('Выберите преподавателя', 'warning')
        return redirect(url_for('dean.gradesheet_detail', id=id))
    old = grade_sheet.teacher_id
    if old == t.id:
        return redirect(url_for('dean.gradesheet_detail', id=id))
    grade_sheet.teacher_id = t.id
    n = Grade.query.filter_by(grade_sheet_id=id, teacher_id=old).update({'teacher_id': t.id}, synchronize_session=False)
    SF.log('assign_gradesheet_teacher', grade_sheet, f'Назначен преподаватель: {t.name}', session['user_id'], request.remote_addr)
    db.session.commit()
    flash(f'Преподаватель ведомости — {t.name}. Теперь он видит её у себя и может заполнить'
          + (f' (оценок переназначено: {n})' if n else ''), 'success')
    nxt = request.form.get('next') or ''
    return redirect(nxt if nxt.startswith('/dean/') else url_for('dean.gradesheet_detail', id=id))


@dean_bp.route('/gradesheet/<int:id>/save', methods=['POST'])
@login_required
@dean_required
def save_gradesheet(id):
    """Сохранение оценок в ведомости"""
    if 'user_id' in session:
        UserActivity.update_activity(session['user_id'], request.path)
    
    grade_sheet = GradeSheet.query.get_or_404(id)
    grades_changed = 0
    
    for student_id, grade_value in request.form.items():
        if student_id.startswith('student_'):
            sid = student_id.replace('student_', '')
            grade = Grade.query.filter_by(
                student_id=sid, subject_id=grade_sheet.subject_id,
                group_id=grade_sheet.group_id, semester=grade_sheet.semester
            ).first()
            
            if grade:
                if grade.grade != grade_value:
                    grade.grade = grade_value
                    grades_changed += 1
            elif grade_value:
                grade = Grade(
                    student_id=sid, subject_id=grade_sheet.subject_id,
                    teacher_id=grade_sheet.teacher_id, group_id=grade_sheet.group_id,
                    grade=grade_value, semester=grade_sheet.semester,
                    academic_year=grade_sheet.academic_year, exam_type=grade_sheet.exam_type
                )
                db.session.add(grade)
                grades_changed += 1
    
    db.session.flush()
    
    # Логируем сохранение оценок
    if grades_changed > 0:
        log_user_action(
            user_id=session['user_id'],
            action='edit_gradesheet',
            resource_type='gradesheet',
            resource_id=grade_sheet.id,
            details=f'Изменено оценок: {grades_changed}',
            ip_address=request.remote_addr
        )
        
        # Уведомляем коллег
        current_user = User.query.get(session['user_id'])
        if current_user:
            notify_role_colleagues(
                current_user=current_user,
                action='edit_gradesheet',
                resource_type='gradesheet',
                resource_id=grade_sheet.id
            )
    
    db.session.commit()
    flash(f'Оценки сохранены! Изменено: {grades_changed}', 'success')
    return redirect(url_for('dean.gradesheet_detail', id=id))


@dean_bp.route('/gradesheet/<int:id>/sign', methods=['POST'])
@login_required
@dean_required
def sign_gradesheet(id):
    """Подписание ведомости"""
    if 'user_id' in session:
        UserActivity.update_activity(session['user_id'], request.path)
    
    grade_sheet = GradeSheet.query.get_or_404(id)
    action = request.form.get('action')
    
    if action == 'sign':
        if grade_sheet.status == 'signed':
            flash('Ведомость уже подписана', 'info')
            return redirect(url_for('dean.gradesheet_detail', id=id))
        grade_sheet.status = 'signed'
        
        # Логируем подписание
        log_user_action(
            user_id=session['user_id'],
            action='sign_gradesheet',
            resource_type='gradesheet',
            resource_id=grade_sheet.id,
            details=f'Подписана ведомость {grade_sheet.name}',
            ip_address=request.remote_addr
        )
        
        # Уведомляем коллег
        current_user = User.query.get(session['user_id'])
        if current_user:
            notify_role_colleagues(
                current_user=current_user,
                action='sign_gradesheet',
                resource_type='gradesheet',
                resource_id=grade_sheet.id
            )
        
        db.session.commit()
        flash('Ведомость подписана! Коллеги уведомлены.', 'success')
    
    elif action == 'reject':
        from utils import sheet_flow as SF
        reason = (request.form.get('reason') or '').strip()[:300]
        if grade_sheet.status == 'signed':
            flash('Подписанную ведомость вернуть нельзя', 'warning')
            return redirect(url_for('dean.gradesheet_detail', id=id))
        grade_sheet.status = 'draft'
        SF.log('return_gradesheet', grade_sheet, f'Возвращена на доработку: {reason}', session['user_id'], request.remote_addr)
        db.session.commit()
        flash(f'Ведомость возвращена преподавателю на доработку{": " + reason if reason else ""}', 'warning')
    else:
        flash('Не выбрано действие', 'warning')
        return redirect(url_for('dean.gradesheet_detail', id=id))
    
    return redirect(url_for('dean.pending_gradesheets'))


@dean_bp.route('/gradesheet/<int:id>/export')
@login_required
@dean_required
def export_gradesheet(id):
    """Экспорт ведомости в CSV"""
    if 'user_id' in session:
        UserActivity.update_activity(session['user_id'], request.path)
    
    grade_sheet = GradeSheet.query.get_or_404(id)
    students = Student.query.filter_by(group_id=grade_sheet.group_id).order_by(Student.full_name).all()
    grades = {g.student_id: g.grade for g in Grade.query.filter_by(grade_sheet_id=grade_sheet.id).all()}
    
    lines = []
    lines.append(f'Ведомость,{grade_sheet.name}')
    lines.append(f'Группа,{grade_sheet.group.name}')
    lines.append(f'Предмет,{grade_sheet.subject.title}')
    lines.append(f'{get_term()["teacher"]},{grade_sheet.teacher.name}')
    lines.append(f'Семестр,{grade_sheet.semester}')
    lines.append(f'Учебный год,{grade_sheet.academic_year}')
    lines.append(f'Тип контроля,{grade_sheet.exam_type}')
    lines.append(f'Статус,{grade_sheet.status}')
    lines.append('')
    lines.append('№,ФИО студента,Оценка')
    
    for i, student in enumerate(students, 1):
        grade = grades.get(student.id, '')
        lines.append(f'{i},{student.full_name},{grade}')
    
    output = io.BytesIO('\n'.join(lines).encode('utf-8-sig'))
    
    # Логируем экспорт
    log_user_action(
        user_id=session['user_id'],
        action='export_gradesheet',
        resource_type='gradesheet',
        resource_id=grade_sheet.id,
        details=f'Экспортирована ведомость {grade_sheet.name}',
        ip_address=request.remote_addr
    )
    
    db.session.commit()
    return send_file(
        output,
        mimetype='text/csv',
        as_attachment=True,
        download_name=f'vedomost_{grade_sheet.id}_{grade_sheet.status}.csv'
    )


@dean_bp.route('/orders')
@login_required
@dean_required
def orders():
    """Список всех приказов"""
    if 'user_id' in session:
        UserActivity.update_activity(session['user_id'], request.path)
    
    order_type = request.args.get('type', '')
    status = request.args.get('status', '')
    q = (request.args.get('q') or '').strip()
    
    query = Order.query
    if order_type:
        query = query.filter_by(order_type=order_type)
    if q:                                              # 3.7.35: поиск по номеру, названию и ФИО студента
        like = f'%{q}%'
        in_students = db.session.query(OrderStudent.order_id).join(Student, Student.id == OrderStudent.student_id) \
            .filter(Student.full_name.ilike(like))
        query = query.filter(db.or_(Order.order_number.ilike(like), Order.title.ilike(like), Order.id.in_(in_students)))
    counts = {k: n for k, n in query.with_entities(Order.status, db.func.count(Order.id)).group_by(Order.status).all()}
    if status:
        query = query.filter_by(status=status)
    
    orders = query.order_by(Order.date.desc(), Order.order_number.desc()).all()
    # сколько студентов в каждом приказе и кто первые — одним запросом
    people = {}
    if orders:
        for oid, name in (db.session.query(OrderStudent.order_id, Student.full_name)
                          .join(Student, Student.id == OrderStudent.student_id)
                          .filter(OrderStudent.order_id.in_([o.id for o in orders])).order_by(Student.full_name).all()):
            people.setdefault(oid, []).append(name)
    # одинаковый номер в одном филиале — подсветить
    seen, dups = {}, set()
    for o in Order.query.with_entities(Order.id, Order.order_number, Order.branch_id).all():
        key = ((o.order_number or '').strip().lower(), o.branch_id)
        if key in seen:
            dups.update({o.id, seen[key]})
        seen[key] = o.id
    branches = {}
    try:
        from models import Branch
        branches = {b.id: b.name for b in Branch.query.all()}
    except Exception:
        pass
    
    return render_template('dean/orders.html',
                         orders=orders, people=people, counts=counts, dups=dups, branches=branches,
                         filters={'type': order_type, 'status': status, 'q': q})


@dean_bp.route('/orders/create', methods=['GET', 'POST'])
@login_required
@dean_required
def create_order():
    """Создание нового приказа"""
    if 'user_id' in session:
        UserActivity.update_activity(session['user_id'], request.path)
    
    if request.method == 'POST':
        order_type = request.form.get('order_type')
        order_number = request.form.get('order_number', '').strip()
        title = request.form.get('title', '').strip()
        content = request.form.get('content', '').strip()
        date = request.form.get('date')
        effective_date = request.form.get('effective_date')
        student_ids = request.form.getlist('students')
        
        if not all([order_type, order_number, title, date]):
            flash('Все обязательные поля должны быть заполнены!', 'danger')
            return redirect(url_for('dean.create_order'))
        
        if Order.query.filter_by(order_number=order_number).first():
            flash('Приказ с таким номером уже существует!', 'warning')
            return redirect(url_for('dean.create_order'))
        
        try:
            order = Order(
                order_number=order_number,
                order_type=order_type,
                title=title,
                content=content,
                date=datetime.strptime(date, '%Y-%m-%d').date(),
                effective_date=datetime.strptime(effective_date, '%Y-%m-%d').date() if effective_date else None,
                created_by=session['user_id'],
                status='draft'
            )
            db.session.add(order)
            db.session.flush()
            
            students_added = 0
            for student_id in student_ids:
                if student_id:
                    reason = request.form.get(f'reason_{student_id}', '')
                    previous_group = request.form.get(f'previous_group_{student_id}', None)
                    new_group = request.form.get(f'new_group_{student_id}', None)
                    
                    order_student = OrderStudent(
                        order_id=order.id,
                        student_id=int(student_id),
                        reason=reason if order_type == 'expulsion' else None,
                        previous_group_id=int(previous_group) if previous_group else None,
                        new_group_id=int(new_group) if new_group else None
                    )
                    db.session.add(order_student)
                    students_added += 1
            
            # Логируем создание приказа
            log_user_action(
                user_id=session['user_id'],
                action='create_order',
                resource_type='order',
                resource_id=order.id,
                details=f'Создан приказ №{order_number}: {title} ({students_added} студентов)',
                ip_address=request.remote_addr
            )
            
            # Уведомляем коллег
            current_user = User.query.get(session['user_id'])
            if current_user:
                notify_role_colleagues(
                    current_user=current_user,
                    action='create_order',
                    resource_type='order',
                    resource_id=order.id,
                    message=f'{current_user.username} создал приказ №{order_number} "{title}" ({students_added} студентов)'
                )
            
            db.session.commit()
            flash(f'Приказ {order_number} создан! Коллеги уведомлены.', 'success')
            return redirect(url_for('dean.orders'))
        
        except ValueError as e:
            db.session.rollback()
            flash(f'Ошибка формата даты: {str(e)}', 'danger')
            return redirect(url_for('dean.create_order'))
        
        except Exception as e:
            db.session.rollback()
            flash(f'Ошибка при создании приказа: {str(e)}', 'danger')
            return redirect(url_for('dean.create_order'))
    
    students = Student.query.filter_by(status='active').order_by(Student.full_name).all()
    groups = StudentGroup.active().order_by(StudentGroup.name).all()
    
    return render_template('dean/order_create.html',
                         students=students,
                         groups=groups)


@dean_bp.route('/orders/<int:id>')
@login_required
@dean_required
def order_detail(id):
    """Детальная информация о приказе"""
    if 'user_id' in session:
        UserActivity.update_activity(session['user_id'], request.path)
    
    order = Order.query.get_or_404(id)
    return render_template('dean/order_detail.html', order=order)


@dean_bp.route('/orders/<int:id>/sign', methods=['POST'])
@login_required
@dean_required
def sign_order(id):
    """Подписание приказа"""
    if 'user_id' in session:
        UserActivity.update_activity(session['user_id'], request.path)
    
    order = Order.query.get_or_404(id)
    
    if order.status != 'draft':
        flash('Нельзя подписать этот приказ!', 'warning')
        return redirect(url_for('dean.order_detail', id=id))
    
    try:
        order.status = 'signed'
        students_affected = 0
        
        for os in order.order_students_list:
            student = Student.query.get(os.student_id)
            if student:
                if order.order_type == 'enrollment':
                    student.status = 'active'
                    if os.new_group_id:
                        student.group_id = os.new_group_id
                elif order.order_type == 'expulsion':
                    student.status = 'expelled'
                elif order.order_type == 'transfer':
                    if os.new_group_id:
                        student.group_id = os.new_group_id
                elif order.order_type == 'restoration':
                    student.status = 'active'
                    if os.new_group_id:
                        student.group_id = os.new_group_id
                students_affected += 1
        
        # Логируем подписание
        log_user_action(
            user_id=session['user_id'],
            action='sign_order',
            resource_type='order',
            resource_id=order.id,
            details=f'Подписан приказ №{order.order_number} ({students_affected} студентов)',
            ip_address=request.remote_addr
        )
        
        # Уведомляем коллег
        current_user = User.query.get(session['user_id'])
        if current_user:
            notify_role_colleagues(
                current_user=current_user,
                action='sign_order',
                resource_type='order',
                resource_id=order.id,
                message=f'{current_user.username} подписал приказ №{order.order_number} "{order.title}"'
            )
        
        db.session.commit()
        flash(f'Приказ {order.order_number} подписан! Коллеги уведомлены.', 'success')
        return redirect(url_for('dean.order_detail', id=id))
    
    except Exception as e:
        db.session.rollback()
        flash(f'Ошибка при подписании: {str(e)}', 'danger')
        return redirect(url_for('dean.order_detail', id=id))


@dean_bp.route('/orders/<int:id>/archive', methods=['POST'])
@login_required
@dean_required
def archive_order(id):
    """Архивация приказа"""
    if 'user_id' in session:
        UserActivity.update_activity(session['user_id'], request.path)
    
    order = Order.query.get_or_404(id)
    
    if order.status != 'signed':
        flash('Можно архивировать только подписанные приказы!', 'warning')
        return redirect(url_for('dean.order_detail', id=id))
    
    try:
        order.status = 'archived'
        
        # Логируем архивацию
        log_user_action(
            user_id=session['user_id'],
            action='archive_order',
            resource_type='order',
            resource_id=order.id,
            details=f'Архивирован приказ №{order.order_number}',
            ip_address=request.remote_addr
        )
        
        db.session.commit()
        flash('Приказ отправлен в архив', 'success')
        return redirect(url_for('dean.orders'))
    
    except Exception as e:
        db.session.rollback()
        flash(f'Ошибка: {str(e)}', 'danger')
        return redirect(url_for('dean.order_detail', id=id))


@dean_bp.route('/orders/<int:id>/export')
@login_required
@dean_required
def export_order(id):
    """Экспорт приказа в HTML"""
    if 'user_id' in session:
        UserActivity.update_activity(session['user_id'], request.path)
    
    order = Order.query.get_or_404(id)
    
    html_content = f"""
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="utf-8">
        <title>Приказ №{order.order_number}</title>
        <style>
            body {{ font-family: Arial, sans-serif; padding: 40px; line-height: 1.5; }}
            .header {{ text-align: center; margin-bottom: 40px; border-bottom: 2px solid #000; padding-bottom: 20px; }}
            .title {{ font-size: 18pt; font-weight: bold; margin: 20px 0; }}
            .number {{ font-size: 14pt; margin: 10px 0; }}
            .date {{ font-size: 12pt; margin: 10px 0; }}
            .content {{ font-size: 12pt; margin: 30px 0; text-align: justify; }}
            .students {{ margin: 20px 0; }}
            table {{ width: 100%; border-collapse: collapse; }}
            th, td {{ border: 1px solid #000; padding: 8px; text-align: left; }}
            th {{ background-color: #f0f0f0; font-weight: bold; }}
            .signature {{ margin-top: 50px; }}
            .sign-line {{ border-top: 1px solid #000; width: 300px; margin-top: 40px; }}
            .footer {{ margin-top: 60px; font-size: 10pt; color: #666; }}
        </style>
    </head>
    <body>
        <div class="header">
            <h2>УЧЕБНОЕ ЗАВЕДЕНИЕ</h2>
            <div class="title">ПРИКАЗ</div>
            <div class="number">№ {order.order_number}</div>
            <div class="date">{order.date.strftime('%d.%m.%Y')}</div>
        </div>
        <div class="content">
            <p><strong>{order.title}</strong></p>
            <p>{order.content or ''}</p>
        </div>
        <div class="students">
            <table>
                <tr>
                    <th>№</th>
                    <th>ФИО студента</th>
                    <th>Группа</th>
                    {'<th>Причина</th>' if order.order_type == 'expulsion' else ''}
                </tr>
                {_render_order_students(order)}
            </table>
        </div>
        <div class="signature">
            <p>Декан: _________________ / _________________</p>
            <div class="sign-line"></div>
            <p style="font-size: 10pt; color: #666;">Подпись / ФИО</p>
        </div>
        <div class="footer">
            <p>Создан: {order.creator.username if order.creator else '—'} |
            Статус: {order.status_label} |
            Экспорт: {datetime.now(timezone.utc).strftime('%d.%m.%Y %H:%M')}</p>
        </div>
    </body>
    </html>
    """
    
    # Логируем экспорт
    log_user_action(
        user_id=session['user_id'],
        action='export_order',
        resource_type='order',
        resource_id=order.id,
        details=f'Экспортирован приказ №{order.order_number}',
        ip_address=request.remote_addr
    )
    
    db.session.commit()
    return send_file(
        io.BytesIO(html_content.encode('utf-8')),
        mimetype='text/html',
        as_attachment=True,
        download_name=f'prikaz_{order.order_number}.html'
    )


@dean_bp.route('/orders/<int:id>/delete', methods=['POST'])
@login_required
@dean_required
def delete_order(id):
    """Удаление приказа (только черновики)"""
    if 'user_id' in session:
        UserActivity.update_activity(session['user_id'], request.path)
    
    order = Order.query.get_or_404(id)
    
    if order.status != 'draft':
        flash('Можно удалить только черновики!', 'warning')
        return redirect(url_for('dean.orders'))
    
    try:
        order_number = order.order_number
        order_title = order.title
        
        # Логируем перед удалением
        log_user_action(
            user_id=session['user_id'],
            action='delete_order',
            resource_type='order',
            resource_id=order.id,
            details=f'Удалён приказ №{order_number}: {order_title}',
            ip_address=request.remote_addr
        )
        
        # Уведомляем коллег
        current_user = User.query.get(session['user_id'])
        if current_user:
            notify_role_colleagues(
                current_user=current_user,
                action='delete_order',
                resource_type='order',
                resource_id=order.id,
                message=f'{current_user.username} удалил черновик приказа №{order_number}'
            )
        
        db.session.delete(order)
        db.session.commit()
        flash('Приказ удалён! Коллеги уведомлены.', 'success')
        return redirect(url_for('dean.orders'))
    
    except Exception as e:
        db.session.rollback()
        flash(f'Ошибка: {str(e)}', 'danger')
        return redirect(url_for('dean.orders'))


@dean_bp.route('/reports')
@login_required
@dean_required
def reports():
    """Отчеты по успеваемости"""
    if 'user_id' in session:
        UserActivity.update_activity(session['user_id'], request.path)
    
    groups = StudentGroup.active().all()
    group_stats = []
    
    for group in groups:
        students = Student.query.filter_by(group_id=group.id, status='active').all()
        grades = Grade.query.filter_by(group_id=group.id).all()
        
        excellent = len([g for g in grades if g.grade == '5'])
        good = len([g for g in grades if g.grade == '4'])
        satisfactory = len([g for g in grades if g.grade == '3'])
        unsatisfactory = len([g for g in grades if g.grade in ['2', 'н/я']])
        
        group_stats.append({
            'group': group, 'students': len(students),
            'excellent': excellent, 'good': good,
            'satisfactory': satisfactory, 'unsatisfactory': unsatisfactory
        })
    
    return render_template('dean/reports.html', group_stats=group_stats)


# ============================================================================
# API ENDPOINTS ДЛЯ REAL-TIME ФУНКЦИЙ
# ============================================================================
@dean_bp.route('/api/colleagues/online')
@login_required
@dean_required
def colleagues_online_api():
    """API: список коллег онлайн"""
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


# ✅ ИСПРАВЛЕННЫЙ HEARTBEAT - принимает и GET и POST
@csrf.exempt
@dean_bp.route('/api/activity/heartbeat', methods=['GET', 'POST'])
@login_required  # ✅ ТОЛЬКО @login_required (НЕ @dean_required)
def activity_heartbeat():
    """API: обновить активность пользователя"""
    try:
        # ✅ Используем silent=True чтобы избежать ошибок при пустом JSON
        data = request.get_json(silent=True) or {}
        
        if 'user_id' in session:
            UserActivity.update_activity(
                session['user_id'],
                data.get('page', request.path)
            )
        
        # ✅ Всегда возвращаем 200 — heartbeat не критичен
        return jsonify({
            'status': 'ok',
            'timestamp': datetime.now(timezone.utc).isoformat()
        }), 200
    
    except Exception as e:
        # ✅ Тихо игнорируем все ошибки
        return jsonify({'status': 'ok'}), 200


def _arch_info():
    try:
        from utils.sheet_archive import info
        return info()
    except Exception:
        return None


@dean_bp.route('/gradesheets/archive-old', methods=['POST'])
@login_required
@dean_required
def gradesheets_archive_old():
    """3.7.32: пустые черновики прошлых учебных лет — в архив."""
    from utils.sheet_archive import archive
    n = archive(session.get('user_id'))
    flash(f'В архив убрано пустых черновиков прошлых лет: {n}. Вернуть — кнопкой «Вернуть из архива».' if n
          else 'Пустых черновиков прошлых лет нет', 'success' if n else 'info')
    return redirect(url_for('dean.gradesheets'))


@dean_bp.route('/gradesheets/unarchive', methods=['POST'])
@login_required
@dean_required
def gradesheets_unarchive():
    from utils.sheet_archive import unarchive
    n = unarchive(session.get('user_id'))
    flash(f'Из архива возвращено в черновики: {n}', 'success')
    return redirect(url_for('dean.gradesheets'))


@dean_bp.route('/gradesheets/bulk-delete', methods=['POST'])
@login_required
@dean_required
def gradesheets_bulk_delete():
    """Массовое удаление ведомостей"""
    sheet_ids = request.form.get('sheet_ids', '').split(',')
    sheet_ids = [int(sid) for sid in sheet_ids if sid.strip().isdigit()]
    
    if not sheet_ids:
        flash('Не выбрано ни одной ведомости для удаления', 'warning')
        return redirect(url_for('dean.gradesheets'))
    
    deleted_count = 0
    
    for sheet_id in sheet_ids:
        sheet = GradeSheet.query.get(sheet_id)
        if sheet:
            # Проверка прав: можно удалять только черновики
            if sheet.status != 'draft':
                flash(f'Нельзя удалить подписанную ведомость "{sheet.name}"', 'warning')
                continue
            
            # Удаляем связанные оценки
            Grade.query.filter_by(grade_sheet_id=sheet.id).delete()
            
            # Логируем удаление
            log = SystemLog(
                user_id=session['user_id'],
                action='bulk_delete_gradesheet',
                details=f'Удалена ведомость #{sheet.id}: {sheet.name}',
                ip_address=request.remote_addr
            )
            db.session.add(log)
            
            # Удаляем саму ведомость
            db.session.delete(sheet)
            deleted_count += 1
    
    db.session.commit()
    flash(f'Удалено {deleted_count} ведомостей', 'success')
    return redirect(url_for('dean.gradesheets'))


@dean_bp.route('/gradesheets/export')
@login_required
@dean_required
def gradesheets_bulk_export():
    """Массовый экспорт выбранных ведомостей в CSV"""
    ids = request.args.get('ids', '').split(',')
    ids = [int(sid) for sid in ids if sid.strip().isdigit()]
    
    if not ids:
        flash('Не выбрано ни одной ведомости для экспорта', 'warning')
        return redirect(url_for('dean.gradesheets'))
    
    sheets = GradeSheet.query.filter(GradeSheet.id.in_(ids)).all()
    
    output = io.StringIO()
    writer = csv.writer(output, delimiter=';', quoting=csv.QUOTE_MINIMAL)
    
    # Заголовки
    writer.writerow(['Ведомость', get_term()['group'], 'Предмет', get_term()['teacher'], 'Семестр', 'Тип', 'Статус', 'Оценок'])
    
    for sheet in sheets:
        grades_count = Grade.query.filter_by(grade_sheet_id=sheet.id).count()
        writer.writerow([
            sheet.name,
            sheet.group.name,
            sheet.subject.title,
            sheet.teacher.name,
            sheet.semester,
            sheet.exam_type,
            sheet.status,
            grades_count
        ])
    
    output.seek(0)
    
    # Логирование
    log = SystemLog(
        user_id=session['user_id'],
        action='bulk_export_gradesheets',
        details=f'Экспортировано {len(sheets)} ведомостей',
        ip_address=request.remote_addr
    )
    db.session.add(log)
    db.session.commit()
    
    return send_file(
        io.BytesIO(output.getvalue().encode('cp1251')),
        mimetype='text/csv',
        as_attachment=True,
        download_name=f'gradesheets_export_{datetime.now(timezone.utc).strftime("%Y%m%d")}.csv'
    )

@dean_bp.route('/lesson-times')
@login_required
@dean_required
def lesson_times():
    """Расписание звонков — та же страница, что у администратора (3.7.20), без удаления по одной паре."""
    from utils import lesson_times as LT
    from utils.branches import current as _branch_current
    ctx = LT.page_context(_branch_current())
    ctx['branches_panel'] = None
    return render_template('admin/lesson_times.html', save_url=url_for('dean.save_lesson_times'),
                           copy_url=None, can_delete=False, **ctx)


@dean_bp.route('/lesson-times/save', methods=['POST'])
@login_required
@dean_required
def save_lesson_times():
    """Сохранить расписание звонков (вся сетка; перемены и выключенные пары сохраняются)."""
    from routes.admin import _lesson_times_save
    return _lesson_times_save('dean.lesson_times')


@dean_bp.route('/students/<int:id>/report')
@login_required
@dean_required
def student_report(id):
    """Электронный зачётный лист студента."""
    student = Student.query.get_or_404(id)
    from models import Grade, GradeSheet, Subject, Attendance
    from datetime import date, timedelta
    from sqlalchemy import func

    # Оценки по семестрам
    grades = Grade.query.filter_by(student_id=id).filter(Grade.grade.isnot(None), Grade.grade != '').order_by(Grade.academic_year.desc(), Grade.semester.desc()).all()

    # Группируем по семестру
    by_semester = {}
    for g in grades:
        key = f"{g.academic_year} / {g.semester}"
        if key not in by_semester:
            by_semester[key] = []
        by_semester[key].append(g)

    # Посещаемость по предметам
    att_stats = {}
    try:
        att_rows = db.session.query(
            Attendance.subject_id,
            func.count(Attendance.id).label('total'),
            func.sum(
                db.case((Attendance.status.in_(['present','late']), 1), else_=0)
            ).label('present')
        ).filter_by(student_id=id)         .group_by(Attendance.subject_id).all()

        for row in att_rows:
            subj = Subject.query.get(row.subject_id)
            if subj:
                pct = round(row.present / row.total * 100) if row.total else 0
                att_stats[subj.title] = {
                    'total': row.total,
                    'present': row.present,
                    'absent': row.total - row.present,
                    'pct': pct,
                }
    except Exception:
        pass

    # Общая статистика посещаемости
    total_att  = sum(v['total']   for v in att_stats.values())
    total_pres = sum(v['present'] for v in att_stats.values())
    overall_pct = round(total_pres / total_att * 100) if total_att else 0

    # Средний балл
    numeric_grades = []
    grade_map = {'отл':5,'хор':4,'уд':3,'неуд':2,'5':5,'4':4,'3':3,'2':2,
                 'зачёт':5,'зачет':5,'незачёт':2,'незачет':2}
    for g in grades:
        v = grade_map.get((g.grade or '').lower().strip())
        if v:
            numeric_grades.append(v)
    avg_grade = round(sum(numeric_grades)/len(numeric_grades), 2) if numeric_grades else None

    return render_template('dean/student_report.html',
        student=student,
        by_semester=by_semester,
        att_stats=att_stats,
        overall_pct=overall_pct,
        total_att=total_att,
        total_pres=total_pres,
        avg_grade=avg_grade,
    )


@dean_bp.route('/auto-notify', methods=['POST'])
@login_required
@dean_required
def auto_notify():
    """Отправить автоматические уведомления."""
    from models import GradeSheet, Attendance, Notification
    from datetime import date, timedelta
    from sqlalchemy import func

    notify_type = request.form.get('type', 'all')
    sent = 0

    # 1. Ведомости не сданы X дней
    if notify_type in ('all', 'overdue_sheets'):
        days = int(request.form.get('overdue_days', 14))
        cutoff = date.today() - timedelta(days=days)
        overdue = GradeSheet.query.filter(
            GradeSheet.status == 'draft',
            GradeSheet.created_at <= cutoff
        ).all()
        for sheet in overdue:
            if sheet.teacher:
                user = sheet.teacher.user if hasattr(sheet.teacher, 'user') else None
                if user:
                    notif = Notification(
                        user_id=user.id,
                        title=f'Ведомость не сдана {days}+ дней',
                        message=f'"{sheet.name}" — {sheet.group.name if sheet.group else ""}, {sheet.subject.title if sheet.subject else ""}',
                        notif_type='warning',
                        link=f'/teacher/gradesheets'
                    )
                    db.session.add(notif)
                    sent += 1

    # 2. Студенты с 3+ пропусками подряд
    if notify_type in ('all', 'absences'):
        streak = int(request.form.get('streak', 3))
        students = Student.query.filter_by(status='active').all()
        for st in students:
            recs = Attendance.query.filter_by(student_id=st.id)                .order_by(Attendance.lesson_date.desc(), Attendance.lesson_number.desc())                .limit(streak * 2).all()
            count = 0
            for r in recs:
                if r.status == 'absent':
                    count += 1
                else:
                    break
            if count >= streak:
                # Уведомляем деканат
                dean_users = User.query.filter_by(role='dean').all()
                for du in dean_users:
                    notif = Notification(
                        user_id=du.id,
                        title=f'Пропуски: {st.full_name}',
                        message=f'{count} пропусков подряд — {st.group.name if st.group else ""}',
                        notif_type='warning',
                        link=f'/attendance/student/{st.id}'
                    )
                    db.session.add(notif)
                    sent += 1

    db.session.commit()
    flash(f'✅ Отправлено {sent} уведомлений', 'success')
    return redirect(url_for('dean.dashboard'))


@dean_bp.route('/compare')
@login_required
@dean_required
def compare_groups():
    """Сравнение успеваемости групп."""
    from models import Grade, Attendance
    from sqlalchemy import func

    groups = StudentGroup.active().order_by(StudentGroup.name).all()
    group1_id = request.args.get('group1', type=int)
    group2_id = request.args.get('group2', type=int)
    academic_year = request.args.get('academic_year', '')
    semester = request.args.get('semester', '')

    stats = {}
    for gid in [group1_id, group2_id]:
        if not gid:
            continue
        group = StudentGroup.query.get(gid)
        if not group:
            continue

        q = Grade.query.filter_by(group_id=gid)
        if academic_year:
            q = q.filter_by(academic_year=academic_year)
        if semester:
            q = q.filter_by(semester=semester)
        grades = q.all()

        grade_map = {'5':5,'отл':5,'4':4,'хор':4,'3':3,'уд':3,'2':2,'неуд':2,
                     'зачёт':5,'зачет':5,'незачёт':2,'незачет':2}
        nums = [grade_map.get((g.grade or '').lower().strip()) for g in grades]
        nums = [n for n in nums if n]
        avg = round(sum(nums)/len(nums), 2) if nums else 0

        # Посещаемость
        att_q = Attendance.query.filter_by(group_id=gid)
        total_att = att_q.count()
        pres_att  = att_q.filter(Attendance.status.in_(['present','late'])).count()
        att_pct   = round(pres_att/total_att*100) if total_att else 0

        # По предметам
        by_subj = {}
        for g in grades:
            if not g.subject:
                continue
            n = grade_map.get((g.grade or '').lower().strip())
            if n:
                key = g.subject.title
                if key not in by_subj:
                    by_subj[key] = []
                by_subj[key].append(n)
        subj_avgs = {k: round(sum(v)/len(v), 2) for k,v in by_subj.items()}

        stats[gid] = {
            'group': group,
            'avg': avg,
            'att_pct': att_pct,
            'total_grades': len(nums),
            'excellent': sum(1 for n in nums if n==5),
            'good':      sum(1 for n in nums if n==4),
            'satisf':    sum(1 for n in nums if n==3),
            'fail':      sum(1 for n in nums if n==2),
            'by_subj':   subj_avgs,
        }

    return render_template('dean/compare.html',
        groups=groups,
        group1_id=group1_id,
        group2_id=group2_id,
        stats=stats,
        academic_year=academic_year,
        semester=semester,
    )


@dean_bp.route('/calendar')
@login_required
@dean_required
def academic_calendar():
    """Учебный календарь — дедлайны ведомостей и уведомления."""
    from models import GradeSheet
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    from utils.sheet_archive import current_year as _cy                  # 3.7.32: только текущий учебный год
    sheets = GradeSheet.query.filter(GradeSheet.status == 'draft', GradeSheet.academic_year == _cy()) \
        .order_by(GradeSheet.created_at.asc()).all()

    draft_sheets = []
    for sheet in sheets:
        created = sheet.created_at
        if created and created.tzinfo is None:
            from datetime import timezone as _tz
            created = created.replace(tzinfo=_tz.utc)
        days_old = (now - created).days if created else 0
        draft_sheets.append((sheet, days_old))

    return render_template('dean/calendar.html',
        draft_sheets=draft_sheets,
        overdue_sheets=[s for s, d in draft_sheets if d > 14],
    )
