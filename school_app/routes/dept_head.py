"""
🏫 Учебный План - Маршруты заведующего кафедрой
✅ Отдельный blueprint для department_head
✅ Безопасная изоляция от admin
✅ Специфичные шаблоны и функции
"""

from utils.terminology import get_term
from flask import (
    Blueprint, render_template, request, redirect, url_for,
    flash, session, current_app, send_file
)
from models import (
    User, Teacher, Student, StudentGroup, SystemLog,
    Faculty, Department, LessonTime, Notification,
    Workload, GradeSheet, AcademicPlan, PlanSubject, Grade
)
from decorators import login_required, department_head_required
from extensions import db
from datetime import datetime, timezone
import io
import csv

# ✅ Отдельный Blueprint
dept_head_bp = Blueprint('dept_head', __name__, url_prefix='/dept-head')


# ============================================================================
# ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ
# ============================================================================

def get_current_dept_head():
    """Получить текущего заведующего кафедрой"""
    user = User.query.get(session.get('user_id'))
    if not user or not user.teacher_id:
        return None
    
    # Проверяем, является ли заведующим
    department = Department.query.filter_by(head_id=user.teacher_id).first()
    if not department:
        return None
    
    return {
        'user': user,
        'teacher': Teacher.query.get(user.teacher_id),
        'department': department
    }


def log_dept_head_action(action, details):
    """Логирование действий заведующего"""
    log = SystemLog(
        user_id=session.get('user_id'),
        action=action,
        resource_type='department_head',
        details=details,
        ip_address=request.remote_addr
    )
    db.session.add(log)
    # ❌ Не делаем commit() — это делает вызывающая функция


# ============================================================================
# ДАШБОРД
# ============================================================================

@dept_head_bp.route('/dashboard')
@login_required
@department_head_required
def dashboard():
    """Дашборд заведующего кафедрой"""
    ctx = get_current_dept_head()
    
    if not ctx:
        flash('Вы не являетесь заведующим кафедрой', 'danger')
        return redirect(url_for('teacher.dashboard'))
    
    department = ctx['department']
    teacher = ctx['teacher']
    
    # Преподаватели кафедры
    teachers = Teacher.query.filter_by(department_id=department.id).all()
    
    # Нагрузка преподавателей
    teacher_workloads = {}
    for t in teachers:
        workloads = Workload.query.filter_by(teacher_id=t.id).all()
        total_hours = sum(w.total_hours for w in workloads) if workloads else 0
        teacher_workloads[t.id] = {
            'teacher': t,
            'workloads': workloads,
            'total_hours': total_hours
        }
    
    # Ведомости преподавателей
    teacher_gradesheets = {}
    for t in teachers:
        gs = GradeSheet.query.filter_by(teacher_id=t.id)\
            .order_by(GradeSheet.created_at.desc()).limit(5).all()
        teacher_gradesheets[t.id] = gs
    
    # Учебные планы
    plan_subjects = PlanSubject.query.filter(
        PlanSubject.teacher_id.in_([t.id for t in teachers])
    ).all()
    plan_ids = list(set(ps.plan_id for ps in plan_subjects))
    plans = AcademicPlan.query.filter(AcademicPlan.id.in_(plan_ids)).all() if plan_ids else []
    
    # Статистика
    stats = {
        'teachers_count': len(teachers),
        'total_workload_hours': sum(tw['total_hours'] for tw in teacher_workloads.values()),
        'gradesheets_count': sum(len(gs) for gs in teacher_gradesheets.values()),
        'plans_count': len(plans)
    }
    
    return render_template('dept_head/dashboard.html',
                          department=department,
                          teacher=teacher,
                          teachers=teachers,
                          teacher_workloads=teacher_workloads,
                          teacher_gradesheets=teacher_gradesheets,
                          plans=plans,
                          stats=stats)


# ============================================================================
# КАФЕДРА
# ============================================================================

@dept_head_bp.route('/department')
@login_required
@department_head_required
def department_info():
    """Информация о кафедре"""
    ctx = get_current_dept_head()
    
    if not ctx:
        flash('Доступ запрещён', 'danger')
        return redirect(url_for('teacher.dashboard'))
    
    department = ctx['department']
    teachers = Teacher.query.filter_by(department_id=department.id)\
        .order_by(Teacher.name).all()
    
    # Статистика кафедры
    stats = {
        'teachers_count': len(teachers),
        'total_workload': sum(
            sum(w.total_hours for w in t.workloads) for t in teachers
        ),
        'subjects_count': len(set(
            w.subject_id for t in teachers for w in t.workloads
        ))
    }
    
    return render_template('dept_head/department.html',
                          department=department,
                          teachers=teachers,
                          stats=stats)


# ============================================================================
# ПРЕПОДАВАТЕЛИ КАФЕДРЫ
# ============================================================================

@dept_head_bp.route('/teachers')
@login_required
@department_head_required
def teachers():
    """Преподаватели кафедры"""
    ctx = get_current_dept_head()
    
    if not ctx:
        flash('Доступ запрещён', 'danger')
        return redirect(url_for('teacher.dashboard'))
    
    department = ctx['department']
    teachers = Teacher.query.filter_by(department_id=department.id)\
        .order_by(Teacher.name).all()
    
    # Нагрузка для каждого
    teacher_stats = []
    for t in teachers:
        workloads = Workload.query.filter_by(teacher_id=t.id).all()
        total_hours = sum(w.total_hours for w in workloads) if workloads else 0
        gradesheets = GradeSheet.query.filter_by(teacher_id=t.id).count()
        
        teacher_stats.append({
            'teacher': t,
            'total_hours': total_hours,
            'gradesheets_count': gradesheets,
            'workloads_count': len(workloads)
        })
    
    return render_template('dept_head/teachers.html',
                          department=department,
                          teacher_stats=teacher_stats)


@dept_head_bp.route('/teacher/<int:id>')
@login_required
@department_head_required
def teacher_detail(id):
    """Детали преподавателя кафедры"""
    ctx = get_current_dept_head()
    
    if not ctx:
        flash('Доступ запрещён', 'danger')
        return redirect(url_for('teacher.dashboard'))
    
    department = ctx['department']
    teacher = Teacher.query.get_or_404(id)
    
    # Проверка: преподаватель из этой кафедры
    if teacher.department_id != department.id:
        flash(f'{get_term()["teacher"]} не из вашего {get_term()["department"].lower()}', 'warning')
        return redirect(url_for('dept_head.teachers'))
    # Журналирование доступа к персональным данным (152-ФЗ)
    db.session.add(SystemLog(
        user_id=session.get('user_id'),
        action='view_teacher',
        resource_type='teacher',
        resource_id=teacher.id,
        details=f'Просмотр карточки преподавателя: {teacher.name}',
        ip_address=request.remote_addr,
    ))
    db.session.commit()
    
    workloads = Workload.query.filter_by(teacher_id=teacher.id).all()
    gradesheets = GradeSheet.query.filter_by(teacher_id=teacher.id)\
        .order_by(GradeSheet.created_at.desc()).limit(10).all()
    
    return render_template('dept_head/teacher_detail.html',
                          department=department,
                          teacher=teacher,
                          workloads=workloads,
                          gradesheets=gradesheets)


# ============================================================================
# НАГРУЗКА
# ============================================================================

@dept_head_bp.route('/workload')
@login_required
@department_head_required
def workload():
    """Нагрузка кафедры"""
    ctx = get_current_dept_head()
    
    if not ctx:
        flash('Доступ запрещён', 'danger')
        return redirect(url_for('teacher.dashboard'))
    
    department = ctx['department']
    teachers = Teacher.query.filter_by(department_id=department.id).all()
    teacher_ids = [t.id for t in teachers]
    
    # Фильтры
    semester = request.args.get('semester', '')
    academic_year = request.args.get('academic_year', '')
    
    query = Workload.query.filter(Workload.teacher_id.in_(teacher_ids))
    if semester:
        query = query.filter_by(semester=semester)
    if academic_year:
        query = query.filter_by(academic_year=academic_year)
    
    workloads = query.order_by(Workload.semester, Workload.subject_id).all()
    
    total_hours = sum(w.total_hours for w in workloads)
    
    return render_template('dept_head/workload.html',
                          department=department,
                          workloads=workloads,
                          total_hours=total_hours,
                          filters={'semester': semester, 'academic_year': academic_year})


# ============================================================================
# ВЕДОМОСТИ
# ============================================================================

@dept_head_bp.route('/gradesheets')
@login_required
@department_head_required
def gradesheets():
    """Ведомости кафедры"""
    ctx = get_current_dept_head()
    
    if not ctx:
        flash('Доступ запрещён', 'danger')
        return redirect(url_for('teacher.dashboard'))
    
    department = ctx['department']
    teachers = Teacher.query.filter_by(department_id=department.id).all()
    teacher_ids = [t.id for t in teachers]
    
    from utils import sheet_search as ss          # 3.4.5: поиск и страницы
    r = ss.search(GradeSheet.query.filter(GradeSheet.teacher_id.in_(teacher_ids or [-1])), request.args)
    grade_sheets = r['items']
    status, semester = r['f']['status'], r['f']['semester']
    
    # Статистика по статусам
    stats = {
        'draft': GradeSheet.query.filter(
            GradeSheet.teacher_id.in_(teacher_ids),
            GradeSheet.status == 'draft'
        ).count(),
        'pending': GradeSheet.query.filter(
            GradeSheet.teacher_id.in_(teacher_ids),
            GradeSheet.status == 'pending'
        ).count(),
        'signed': GradeSheet.query.filter(
            GradeSheet.teacher_id.in_(teacher_ids),
            GradeSheet.status == 'signed'
        ).count(),
    }
    
    stats['total'] = r['total_all']
    return render_template('dept_head/gradesheets.html',
                          department=department,
                          grade_sheets=grade_sheets, r=r, ss=ss, endpoint='dept_head.gradesheets', endpoint_args={},
                          teachers=sorted(teachers, key=lambda t: t.name or ''),
                          stats=stats,
                          filters={'status': status, 'semester': semester})


@dept_head_bp.route('/gradesheet/<int:id>')
@login_required
@department_head_required
def gradesheet_detail(id):
    """Детали ведомости"""
    ctx = get_current_dept_head()
    
    if not ctx:
        flash('Доступ запрещён', 'danger')
        return redirect(url_for('teacher.dashboard'))
    
    department = ctx['department']
    teachers = Teacher.query.filter_by(department_id=department.id).all()
    teacher_ids = [t.id for t in teachers]
    
    grade_sheet = GradeSheet.query.get_or_404(id)
    
    # Проверка: ведомость преподавателя из этой кафедры
    if grade_sheet.teacher_id not in teacher_ids:
        flash('Доступ запрещён', 'danger')
        return redirect(url_for('dept_head.gradesheets'))
    
    from utils import sheet_view as sv
    return render_template('dept_head/gradesheet_detail.html',
                          department=department,
                          grade_sheet=grade_sheet,
                          v=sv.build(grade_sheet), sv=sv)


# ============================================================================
# УЧЕБНЫЕ ПЛАНЫ
# ============================================================================

@dept_head_bp.route('/plans')
@login_required
@department_head_required
def plans():
    """Учебные планы кафедры"""
    ctx = get_current_dept_head()
    
    if not ctx:
        flash('Доступ запрещён', 'danger')
        return redirect(url_for('teacher.dashboard'))
    
    department = ctx['department']
    teachers = Teacher.query.filter_by(department_id=department.id).all()
    teacher_ids = [t.id for t in teachers]
    
    plan_subjects = PlanSubject.query.filter(
        PlanSubject.teacher_id.in_(teacher_ids)
    ).all()
    plan_ids = list(set(ps.plan_id for ps in plan_subjects))
    plans = AcademicPlan.query.filter(AcademicPlan.id.in_(plan_ids)).all() if plan_ids else []
    
    return render_template('dept_head/plans.html',
                          department=department,
                          plans=plans,
                          plan_subjects=plan_subjects)


# ============================================================================
# ОТЧЁТЫ
# ============================================================================

@dept_head_bp.route('/report/workload')
@login_required
@department_head_required
def report_workload():
    """Отчёт по нагрузке кафедры"""
    ctx = get_current_dept_head()
    
    if not ctx:
        flash('Доступ запрещён', 'danger')
        return redirect(url_for('teacher.dashboard'))
    
    department = ctx['department']
    teachers = Teacher.query.filter_by(department_id=department.id).all()
    teacher_ids = [t.id for t in teachers]
    
    academic_year = request.args.get('academic_year', '')
    
    query = Workload.query.filter(Workload.teacher_id.in_(teacher_ids))
    if academic_year:
        query = query.filter_by(academic_year=academic_year)
    
    workloads = query.all()
    
    output = io.StringIO()
    writer = csv.writer(output, delimiter=';')
    writer.writerow([get_term()['teacher'], 'Предмет', get_term()['group'], 'Семестр', 'Часы', 'Тип'])
    
    for w in workloads:
        writer.writerow([
            w.teacher.name if w.teacher else '',
            w.subject.title if w.subject else '',
            w.group.name if w.group else '',
            w.semester,
            w.total_hours,
            w.class_type.name if w.class_type else ''
        ])
    
    output.seek(0)
    
    log_dept_head_action(
        'report_workload',
        f'Экспортирован отчёт по нагрузке: {len(workloads)} записей'
    )
    db.session.commit()
    
    return send_file(
        io.BytesIO(output.getvalue().encode('utf-8-sig')),
        mimetype='text/csv',
        as_attachment=True,
        download_name=f'dept_workload_{datetime.now(timezone.utc).strftime("%Y%m%d")}.csv'
    )


# ============================================================================
# УВЕДОМЛЕНИЯ
# ============================================================================

@dept_head_bp.route('/notifications')
@login_required
@department_head_required
def notifications():
    """Уведомления заведующего"""
    ctx = get_current_dept_head()
    
    if not ctx:
        flash('Доступ запрещён', 'danger')
        return redirect(url_for('teacher.dashboard'))
    
    user = ctx['user']
    notifications = Notification.query.filter_by(user_id=user.id)\
        .order_by(Notification.created_at.desc()).limit(50).all()
    
    unread_count = Notification.query.filter_by(
        user_id=user.id,
        is_read=False
    ).count()
    
    return render_template('dept_head/notifications.html',
                          notifications=notifications,
                          unread_count=unread_count)