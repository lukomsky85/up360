"""
🏫 Учебный План - Маршруты преподавателя
✅ Исправлено: URL-маршруты, шаблоны, статусы ведомостей
✅ Добавлено: профиль, нагрузка, планы, логирование
✅ Оптимизировано: валидация, безопасность, timezone-aware datetime
"""

from flask import (
    Blueprint, render_template, request, redirect, url_for,
    flash, session, current_app, send_file
)
from models import (
    User, Teacher, Workload, AcademicPlan, PlanSubject,
    GradeSheet, Grade, Student, SystemLog, ClassType, Subject
)
from decorators import login_required
from extensions import db
from datetime import datetime, timezone
import io
import csv

# Создание Blueprint с правильным префиксом
teacher_bp = Blueprint('teacher', __name__, url_prefix='/teacher')


# ============================================================================
# ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ
# ============================================================================

def get_current_teacher():
    """Получить текущего преподавателя из сессии"""
    user = User.query.get(session.get('user_id'))
    if not user or not user.teacher_id:
        return None
    return Teacher.query.get(user.teacher_id)


def log_teacher_action(action, details):
    """Логирование действий преподавателя"""
    log = SystemLog(
        user_id=session.get('user_id'),
        action=action,
        details=details,
        ip_address=request.remote_addr
    )
    db.session.add(log)
    db.session.commit()


# ============================================================================
# ДАШБОРД ПРЕПОДАВАТЕЛЯ
# ============================================================================

@teacher_bp.route('/dashboard')
@login_required
def dashboard():
    """Личный кабинет преподавателя"""
    teacher = get_current_teacher()
    
    if not teacher:
        # Если роль не teacher — редиректим на нужный дашборд
        user = User.query.get(session.get('user_id'))
        if user and user.role != 'teacher':
            return redirect(url_for('auth.dashboard_by_role'))
        flash('Ваш аккаунт не привязан к преподавателю. Обратитесь к администратору.', 'warning')
        return render_template('teacher/no_teacher.html')
    
    # Нагрузка
    workloads = Workload.query.filter_by(teacher_id=teacher.id)\
        .order_by(Workload.created_at.desc()).all()
    total_hours = sum(w.total_hours or 0 for w in workloads)
    
    # Учебные планы
    plan_subjects = PlanSubject.query.filter_by(teacher_id=teacher.id).all()
    plan_ids = [ps.plan_id for ps in plan_subjects]
    plans = AcademicPlan.query.filter(AcademicPlan.id.in_(plan_ids)).all() if plan_ids else []
    
    # Ведомости
    grade_sheets = GradeSheet.query.filter_by(teacher_id=teacher.id)\
        .order_by(GradeSheet.created_at.desc()).limit(10).all()
    
    # Статистика
    stats = {
        'total_hours': total_hours,
        'workloads_count': len(workloads),
        'plans_count': len(plans),
        'grade_sheets_count': GradeSheet.query.filter_by(teacher_id=teacher.id).count()
    }
    
    stats['subjects_count'] = len({w.subject_id for w in workloads if w.subject_id})
    from utils.teacher_home import current_year      # 3.4.10: незакрытые ведомости текущего учебного года
    stats['year'] = current_year()
    stats['drafts'] = GradeSheet.query.filter(GradeSheet.teacher_id == teacher.id, GradeSheet.status != 'signed',
                                              GradeSheet.academic_year == stats['year']).count()
    from utils import teacher_home as TH
    user = User.query.get(session.get('user_id'))
    home = TH.build(teacher, user)
    first_name = ' '.join((teacher.name or '').split()[1:3]) or teacher.name
    try:                                                    # 3.7.30: «Начните здесь»
        from utils.onboarding import steps as _onb_steps
        onboarding = _onb_steps(teacher, user, home.get('journals'))
    except Exception:
        db.session.rollback()
        onboarding = None
    welcome = session.pop('onboarding_welcome', False)

    return render_template('teacher/dashboard.html',
                          teacher=teacher,
                          workloads=workloads,
                          total_hours=total_hours,
                          plans=plans,
                          plan_subjects=plan_subjects,
                          grade_sheets=grade_sheets,
                          stats=stats, home=home, first_name=first_name, onboarding=onboarding, welcome=welcome)


# ============================================================================
# ПРОФИЛЬ ПРЕПОДАВАТЕЛЯ
# ============================================================================

@teacher_bp.route('/profile')
@login_required
def profile():
    """3.7.12: профиль — одна страница для всех (/profile)."""
    return redirect(url_for('account.index'))


@teacher_bp.route('/profile/edit', methods=['GET', 'POST'])
@login_required
def edit_profile():
    """3.7.12: правка профиля — на общей странице профиля."""
    return redirect(url_for('account.index') + '#personal')


# ============================================================================
# НАГРУЗКА ПРЕПОДАВАТЕЛЯ
# ============================================================================

@teacher_bp.route('/workload')
@login_required
def workload():
    """Моя учебная нагрузка"""
    teacher = get_current_teacher()
    
    if not teacher:
        flash('Доступ запрещён', 'danger')
        return redirect(url_for('teacher.dashboard'))
    
    # Фильтры
    semester = request.args.get('semester', '')
    academic_year = request.args.get('academic_year', '')
    
    query = Workload.query.filter_by(teacher_id=teacher.id)
    if semester:
        query = query.filter_by(semester=semester)
    if academic_year:
        query = query.filter_by(academic_year=academic_year)
    
    workloads = query.order_by(Workload.semester, Workload.subject_id).all()
    
    # Статистика
    total_hours = sum(w.total_hours or 0 for w in workloads)
    subjects = set(w.subject_id for w in workloads)
    
    return render_template('teacher/workload.html',
                          teacher=teacher,
                          workloads=workloads,
                          total_hours=total_hours,
                          subjects_count=len(subjects),
                          filters={'semester': semester, 'academic_year': academic_year})


@teacher_bp.route('/workload/<int:id>')
@login_required
def workload_detail(id):
    """Детали нагрузки"""
    teacher = get_current_teacher()
    
    if not teacher:
        flash('Доступ запрещён', 'danger')
        return redirect(url_for('teacher.dashboard'))
    
    workload = Workload.query.get_or_404(id)
    
    # Проверка: это нагрузка текущего преподавателя
    if workload.teacher_id != teacher.id:
        flash('Доступ запрещён', 'danger')
        return redirect(url_for('teacher.workload'))
    
    return render_template('teacher/workload_detail.html',
                          teacher=teacher,
                          workload=workload)


# ============================================================================
# УЧЕБНЫЕ ПЛАНЫ
# ============================================================================

@teacher_bp.route('/plans')
@login_required
def plans():
    """Мои учебные планы"""
    teacher = get_current_teacher()
    
    if not teacher:
        flash('Доступ запрещён', 'danger')
        return redirect(url_for('teacher.dashboard'))
    
    plan_subjects = PlanSubject.query.filter_by(teacher_id=teacher.id).all()
    plan_ids = list(set(ps.plan_id for ps in plan_subjects))
    plans = AcademicPlan.query.filter(AcademicPlan.id.in_(plan_ids)).all() if plan_ids else []
    
    return render_template('teacher/plans.html',
                          teacher=teacher,
                          plans=plans,
                          plan_subjects=plan_subjects)


@teacher_bp.route('/plan/<int:id>')
@login_required
def plan_detail(id):
    """Детали учебного плана"""
    teacher = get_current_teacher()
    
    if not teacher:
        flash('Доступ запрещён', 'danger')
        return redirect(url_for('teacher.dashboard'))
    
    plan = AcademicPlan.query.get_or_404(id)
    
    # Проверка: преподаватель ведёт предметы в этом плане
    plan_subjects = PlanSubject.query.filter_by(
        plan_id=id,
        teacher_id=teacher.id
    ).all()
    
    if not plan_subjects:
        flash('У вас нет предметов в этом плане', 'warning')
        return redirect(url_for('teacher.plans'))
    
    return render_template('teacher/plan_detail.html',
                          teacher=teacher,
                          plan=plan,
                          plan_subjects=plan_subjects)


# ============================================================================
# ВЕДОМОСТИ
# ============================================================================

@teacher_bp.route('/gradesheets')
@login_required
def gradesheets():
    """Мои ведомости"""
    teacher = get_current_teacher()
    
    if not teacher:
        flash('Доступ запрещён', 'danger')
        return redirect(url_for('teacher.dashboard'))
    
    from utils import sheet_search as ss          # 3.4.5: поиск и страницы
    r = ss.search(GradeSheet.query.filter_by(teacher_id=teacher.id), request.args)
    grade_sheets = r['items']
    status, semester = r['f']['status'], r['f']['semester']
    
    # Статистика по статусам
    stats = {
        'draft': GradeSheet.query.filter_by(teacher_id=teacher.id, status='draft').count(),
        'pending': GradeSheet.query.filter_by(teacher_id=teacher.id, status='pending').count(),
        'signed': GradeSheet.query.filter_by(teacher_id=teacher.id, status='signed').count(),
        'total': r['total_all']
    }
    
    return render_template('teacher/gradesheets.html',
                          teacher=teacher,
                          grade_sheets=grade_sheets, r=r, ss=ss, endpoint='teacher.gradesheets', endpoint_args={},
                          stats=stats,
                          filters={'status': status, 'semester': semester})


@teacher_bp.route('/gradesheet/<int:id>')
@login_required
def gradesheet_detail(id):
    """Просмотр ведомости"""
    teacher = get_current_teacher()
    
    if not teacher:
        flash('Доступ запрещён', 'danger')
        return redirect(url_for('teacher.dashboard'))
    
    grade_sheet = GradeSheet.query.get_or_404(id)
    
    # Проверка: это ведомость текущего преподавателя
    if grade_sheet.teacher_id != teacher.id:
        flash('Доступ запрещён', 'danger')
        return redirect(url_for('teacher.gradesheets'))
    
    from utils import sheet_view as sv
    from utils import sheet_flow as SF
    v = sv.build(grade_sheet)
    return render_template('teacher/gradesheet_detail.html',
                          teacher=teacher,
                          grade_sheet=grade_sheet,
                          v=v, sv=sv, SF=SF, returned=SF.last_return(grade_sheet),
                          n_missing=len(SF.missing(grade_sheet)) if grade_sheet.status == 'draft' else 0)


def _own_sheet(id):
    """Ведомость текущего преподавателя или (None, redirect)."""
    teacher = get_current_teacher()
    if not teacher:
        flash('Доступ запрещён', 'danger')
        return None, None, redirect(url_for('teacher.dashboard'))
    grade_sheet = GradeSheet.query.get_or_404(id)
    if grade_sheet.teacher_id != teacher.id:
        flash('Это не ваша ведомость', 'danger')
        return None, None, redirect(url_for('teacher.gradesheets'))
    return teacher, grade_sheet, None


@teacher_bp.route('/gradesheet/<int:id>/fill', methods=['GET', 'POST'])
@login_required
def fill_gradesheet(id):
    """Заполнение ведомости (3.7.6): «Сохранить» — черновик остаётся у преподавателя,
    «Сохранить и отправить на подпись» — в деканат, если оценки стоят у всего состава."""
    from utils import sheet_flow as SF
    from utils import sheet_view as sv
    teacher, grade_sheet, back = _own_sheet(id)
    if back:
        return back
    if grade_sheet.status == 'signed':
        flash('Ведомость подписана — оценки в ней больше не меняются', 'warning')
        return redirect(url_for('teacher.gradesheet_detail', id=id))
    if grade_sheet.status in ('pending', 'submitted'):
        flash('Ведомость на подписи в деканате. Чтобы изменить оценки, сначала отзовите её', 'warning')
        return redirect(url_for('teacher.gradesheet_detail', id=id))

    rows = sv.build(grade_sheet)['rows']                       # состав ведомости, как в ММИС
    students = [r['student'] for r in rows]
    notes = {r['student'].id: r['note'] for r in rows}
    allowed = {s.id for s in students}
    existing_grades = {g.student_id: g for g in Grade.query.filter_by(grade_sheet_id=grade_sheet.id).all()}

    if request.method == 'POST':
        changed = 0
        for field_name, raw in request.form.items():
            if not field_name.startswith('grade_'):
                continue
            try:
                sid = int(field_name[6:])
            except ValueError:
                continue
            if sid not in allowed:
                continue
            value = SF.canon(raw) or None
            grade = existing_grades.get(sid)
            if grade is not None:
                if (grade.grade or None) != value:
                    grade.grade = value                          # пустое — строка остаётся в составе
                    grade.grade_date = datetime.now(timezone.utc) if value else None
                    changed += 1
            elif value:
                grade = Grade(student_id=sid, subject_id=grade_sheet.subject_id, teacher_id=grade_sheet.teacher_id,
                              group_id=grade_sheet.group_id, grade=value, semester=grade_sheet.semester,
                              academic_year=grade_sheet.academic_year, exam_type=grade_sheet.exam_type,
                              grade_sheet_id=grade_sheet.id)
                db.session.add(grade)
                existing_grades[sid] = grade
                changed += 1
        uid, ip = session.get('user_id'), request.remote_addr
        if changed:
            SF.log('fill_gradesheet', grade_sheet, f'Изменено оценок: {changed}', uid, ip)
        db.session.flush()
        if request.form.get('action') == 'submit':
            miss = SF.missing(grade_sheet)
            if miss:
                db.session.commit()
                names = ', '.join(s.full_name for s in miss[:3]) + (f' и ещё {len(miss) - 3}' if len(miss) > 3 else '')
                flash(f'Оценки сохранены, но ведомость не отправлена: нет оценки у {len(miss)} — {names}. '
                      'Если студент не пришёл — поставьте «неявка»', 'warning')
                return redirect(url_for('teacher.fill_gradesheet', id=id))
            grade_sheet.status = 'pending'
            SF.log('submit_gradesheet', grade_sheet, 'Отправлена на подпись', uid, ip)
            db.session.commit()
            flash('Ведомость отправлена в деканат на подпись', 'success')
            return redirect(url_for('teacher.gradesheet_detail', id=id))
        db.session.commit()
        flash(f'Сохранено: изменено оценок — {changed}. Ведомость остаётся у вас, отправьте её на подпись, когда всё готово'
              if changed else 'Изменений нет', 'success' if changed else 'info')
        return redirect(url_for('teacher.fill_gradesheet', id=id))

    journal_hints = {}
    try:
        from utils.journal import period_for_sheet, journal_hints as _hints
        _from, _to = period_for_sheet(grade_sheet.semester, grade_sheet.academic_year)
        journal_hints = _hints(grade_sheet.group_id, grade_sheet.subject_id, _from, _to)
    except Exception as _e:
        current_app.logger.warning(f'journal hints: {_e}')
    from utils.terminology import get_institution_type
    return render_template('teacher/fill_gradesheet.html', teacher=teacher, grade_sheet=grade_sheet, students=students,
                           notes=notes, existing_grades=existing_grades, journal_hints=journal_hints,
                           choices=SF.choices(grade_sheet, get_institution_type()),
                           returned=SF.last_return(grade_sheet), canon=SF.canon)


@teacher_bp.route('/gradesheet/<int:id>/submit', methods=['POST'])
@login_required
def submit_gradesheet(id):
    """Отправить ведомость на подпись (оценки должны стоять у всего состава ведомости)."""
    from utils import sheet_flow as SF
    teacher, grade_sheet, back = _own_sheet(id)
    if back:
        return back
    if grade_sheet.status != 'draft':
        flash('Ведомость уже на подписи или подписана', 'info')
        return redirect(url_for('teacher.gradesheet_detail', id=id))
    miss = SF.missing(grade_sheet)
    if miss:
        flash(f'Не отправлено: нет оценки у {len(miss)} студентов. Заполните или поставьте «неявка»', 'warning')
        return redirect(url_for('teacher.fill_gradesheet', id=id))
    grade_sheet.status = 'pending'
    SF.log('submit_gradesheet', grade_sheet, 'Отправлена на подпись', session.get('user_id'), request.remote_addr)
    db.session.commit()
    flash('Ведомость отправлена в деканат на подпись', 'success')
    return redirect(url_for('teacher.gradesheet_detail', id=id))


@teacher_bp.route('/gradesheet/<int:id>/withdraw', methods=['POST'])
@login_required
def withdraw_gradesheet(id):
    """Отозвать ведомость с подписи, чтобы исправить оценки."""
    from utils import sheet_flow as SF
    teacher, grade_sheet, back = _own_sheet(id)
    if back:
        return back
    if grade_sheet.status not in ('pending', 'submitted'):
        flash('Отозвать можно только ведомость, которая на подписи', 'info')
        return redirect(url_for('teacher.gradesheet_detail', id=id))
    grade_sheet.status = 'draft'
    SF.log('withdraw_gradesheet', grade_sheet, 'Отозвана преподавателем с подписи', session.get('user_id'), request.remote_addr)
    db.session.commit()
    flash('Ведомость отозвана — можно исправить оценки и отправить снова', 'success')
    return redirect(url_for('teacher.fill_gradesheet', id=id))


@teacher_bp.route('/gradesheet/<int:id>/export')
@login_required
def export_gradesheet(id):
    """Экспорт ведомости в CSV"""
    teacher = get_current_teacher()
    
    if not teacher:
        flash('Доступ запрещён', 'danger')
        return redirect(url_for('teacher.dashboard'))
    
    grade_sheet = GradeSheet.query.get_or_404(id)
    
    # Проверка прав
    if grade_sheet.teacher_id != teacher.id:
        flash('Доступ запрещён!', 'danger')
        return redirect(url_for('teacher.gradesheets'))
    
    students = Student.query.filter_by(group_id=grade_sheet.group_id)\
        .order_by(Student.full_name).all()
    grades = {g.student_id: g for g in Grade.query.filter_by(
        grade_sheet_id=grade_sheet.id
    ).all()}
    
    output = io.StringIO()
    writer = csv.writer(output, delimiter=';', quoting=csv.QUOTE_MINIMAL)
    
    # Заголовки
    writer.writerow([
        '№', 'ФИО студента', 'Оценка', 'Дата', 'Примечание'
    ])
    
    # Данные
    for i, student in enumerate(students, 1):
        grade = grades.get(student.id)
        writer.writerow([
            i,
            student.full_name,
            grade.grade if grade else '',
            grade.created_at.strftime('%d.%m.%Y') if grade and grade.created_at else '',
            grade.comment if grade and grade.comment else ''
        ])
    
    output.seek(0)
    
    # Логирование
    log_teacher_action(
        'export_gradesheet',
        f'Экспортирована ведомость #{id}'
    )
    
    return send_file(
        io.BytesIO(output.getvalue().encode('utf-8-sig')),
        mimetype='text/csv',
        as_attachment=True,
        download_name=f'vedomost_{grade_sheet.id}_{datetime.now(timezone.utc).strftime("%Y%m%d")}.csv'
    )


# ============================================================================
# РАСПИСАНИЕ ПРЕПОДАВАТЕЛЯ
# ============================================================================

@teacher_bp.route('/timetable')
@login_required
def timetable():
    """Моё расписание"""
    teacher = get_current_teacher()
    
    if not teacher:
        flash('Доступ запрещён', 'danger')
        return redirect(url_for('teacher.dashboard'))
    
    # Получаем расписание из модели TimetableEntry если существует
    try:
        from models import TimetableEntry
        entries = TimetableEntry.query.filter_by(teacher_id=teacher.id)\
            .order_by(TimetableEntry.day_of_week, TimetableEntry.lesson_number).all()
    except:
        entries = []
    
    return render_template('teacher/timetable.html',
                          teacher=teacher,
                          entries=entries)


# ============================================================================
# СТАТИСТИКА И ОТЧЁТЫ
# ============================================================================

@teacher_bp.route('/stats')
@login_required
def stats():
    """Статистика преподавателя"""
    teacher = get_current_teacher()
    
    if not teacher:
        flash('Доступ запрещён', 'danger')
        return redirect(url_for('teacher.dashboard'))
    
    # Общая статистика
    workloads = Workload.query.filter_by(teacher_id=teacher.id).all()
    total_hours = sum(w.total_hours or 0 for w in workloads)
    
    # По семестрам
    semester_stats = {}
    for w in workloads:
        sem = w.semester
        if sem not in semester_stats:
            semester_stats[sem] = {'hours': 0, 'subjects': 0}
        semester_stats[sem]['hours'] += w.total_hours or 0
        semester_stats[sem]['subjects'] += 1
    
    # Ведомости
    grade_sheets = GradeSheet.query.filter_by(teacher_id=teacher.id).all()
    grades_count = Grade.query.join(GradeSheet).filter(
        GradeSheet.teacher_id == teacher.id, Grade.grade.isnot(None), Grade.grade != ''
    ).count()
    
    return render_template('teacher/stats.html',
                          teacher=teacher,
                          total_hours=total_hours,
                          workloads_count=len(workloads),
                          semester_stats=semester_stats,
                          grade_sheets_count=len(grade_sheets),
                          grades_count=grades_count)


@teacher_bp.route('/report/hours')
@login_required
def report_hours():
    """Отчёт по часам"""
    teacher = get_current_teacher()
    
    if not teacher:
        flash('Доступ запрещён', 'danger')
        return redirect(url_for('teacher.dashboard'))
    
    academic_year = request.args.get('academic_year', '')
    
    query = Workload.query.filter_by(teacher_id=teacher.id)
    if academic_year:
        query = query.filter_by(academic_year=academic_year)
    
    workloads = query.all()
    
    output = io.StringIO()
    writer = csv.writer(output, delimiter=';')
    writer.writerow(['Предмет', 'Группа', 'Семестр', 'Часы', 'Тип занятий'])
    
    for w in workloads:
        writer.writerow([
            w.subject.title if w.subject else '',
            w.group.name if w.group else '',
            w.semester,
            w.total_hours,
            w.class_type.name if w.class_type else ''
        ])
    
    output.seek(0)
    
    return send_file(
        io.BytesIO(output.getvalue().encode('utf-8-sig')),
        mimetype='text/csv',
        as_attachment=True,
        download_name=f'hours_report_{datetime.now(timezone.utc).strftime("%Y%m%d")}.csv'
    )


@teacher_bp.route('/onboarding/hide', methods=['POST'])
@login_required
def onboarding_hide():
    """3.7.30: скрыть карточку «Начните здесь»."""
    from utils.onboarding import hide
    if session.get('user_id'):
        hide(session['user_id'])
    return redirect(url_for('teacher.dashboard'))
