"""
Маршруты модуля посещаемости.

Роли:
  teacher  — отмечает посещаемость своих занятий
  dean     — просматривает/редактирует посещаемость по группам
  methodist/dept_head — сводные отчёты
"""
from utils.terminology import get_term
from flask import (Blueprint, render_template, request, redirect,
                   url_for, flash, jsonify, session)
from models import (Attendance, Student, StudentGroup, TimetableEntry,
                    Subject, Teacher, User, SystemLog, LessonRecord)
from decorators import login_required, teacher_required, dean_required
from extensions import db
from datetime import datetime, timezone, date, timedelta
from collections import defaultdict
import csv, io
from flask import send_file

attendance_bp = Blueprint('attendance', __name__, url_prefix='/attendance')


# ─────────────────────────────────────────────────────────────────────────────
# Вспомогательные функции
# ─────────────────────────────────────────────────────────────────────────────

def _att_access(group_id, subject_id=None):
    """admin/dean/methodist/department_head — всё; преподаватель — только свои группы (и предметы)."""
    from models import User
    u = db.session.get(User, session.get('user_id'))
    if not u or not u.is_active:
        return False
    if u.role_name in ('admin', 'dean', 'methodist', 'department_head'):
        return True
    if u.role_name != 'teacher' or not u.teacher_id:
        return False
    q = TimetableEntry.query.filter_by(teacher_id=u.teacher_id, group_id=group_id)
    if subject_id is not None:
        q = q.filter_by(subject_id=subject_id)
    return q.first() is not None


def _get_teacher():
    """Возвращает Teacher текущего пользователя через session['user_id']."""
    from flask import session
    from models import User
    user_id = session.get('user_id')
    if not user_id:
        return None
    user = User.query.filter_by(id=user_id).first()
    if not user or not user.teacher_id:
        return None
    return Teacher.query.filter_by(id=user.teacher_id).first()


def _attendance_stats(student_id, subject_id=None, group_id=None,
                      date_from=None, date_to=None):
    """Считает статистику посещаемости для студента."""
    q = Attendance.query.filter_by(student_id=student_id)
    if subject_id:
        q = q.filter_by(subject_id=subject_id)
    if group_id:
        q = q.filter_by(group_id=group_id)
    if date_from:
        q = q.filter(Attendance.lesson_date >= date_from)
    if date_to:
        q = q.filter(Attendance.lesson_date <= date_to)
    rows = q.all()
    total   = len(rows)
    present = sum(1 for r in rows if r.status in ('present', 'late'))
    absent  = sum(1 for r in rows if r.status == 'absent')
    excused = sum(1 for r in rows if r.status == 'excused')
    late    = sum(1 for r in rows if r.status == 'late')
    pct     = round(present / total * 100) if total else 0
    return dict(total=total, present=present, absent=absent,
                excused=excused, late=late, pct=pct)


# ─────────────────────────────────────────────────────────────────────────────
# ПРЕПОДАВАТЕЛЬ — отметка посещаемости
# ─────────────────────────────────────────────────────────────────────────────

@attendance_bp.route('/')
@login_required
def index():
    """Список групп для выбора отчёта (деканат) или переход на отметку (преподаватель)."""
    from flask import session as _s
    from models import User as _U
    _uid = _s.get('user_id')
    _usr = _U.query.filter_by(id=_uid).first() if _uid else None
    role = _usr.role if _usr else ''

    if role == 'teacher':
        return redirect(url_for('teacher.dashboard'))

    # Для деканата и других — показываем список групп
    groups = StudentGroup.active().order_by(StudentGroup.name).all()
    # Статистика по каждой группе
    group_stats = []
    for g in groups:
        students = Student.query.filter_by(group_id=g.id, status='active').count()
        records  = Attendance.query.filter_by(group_id=g.id).count()
        present  = Attendance.query.filter_by(group_id=g.id, status='present').count()
        late     = Attendance.query.filter_by(group_id=g.id, status='late').count()
        pct = round((present+late)/records*100) if records else 0
        group_stats.append({'group': g, 'students': students,
                            'records': records, 'pct': pct})

    return render_template('attendance/index.html', group_stats=group_stats)


@attendance_bp.route('/mark', methods=['GET', 'POST'])
@login_required
@teacher_required
def mark():
    """Форма отметки посещаемости для преподавателя.
    3.7.7: пропуски отмечаются в журнале — открытие этой страницы ведёт в журнал нужной пары
    (или в кабинет, где у каждой сегодняшней пары есть кнопка журнала). POST оставлен для открытых вкладок."""
    if request.method == 'GET':
        e = db.session.get(TimetableEntry, request.args.get('entry_id', type=int) or 0)
        if e is not None and e.group_id and e.subject_id:
            d = request.args.get('date') or date.today().isoformat()
            return redirect(url_for('journal.grid', group_id=e.group_id, subject_id=e.subject_id,
                                    focus=f'{d}.{e.lesson_number or 0}'))
        flash('Пропуски теперь отмечаются в журнале: у каждой пары в кабинете есть кнопка «Журнал пары»', 'info')
        from flask import session as _s
        from models import User as _U
        u = db.session.get(_U, _s.get('user_id') or 0)
        return redirect(url_for('teacher.dashboard') if not u or u.role_name == 'teacher' else url_for('attendance.index'))
    teacher = _get_teacher()
    if not teacher:
        flash('Аккаунт не привязан к преподавателю. Обратитесь к администратору.', 'warning')
        return render_template('attendance/mark.html',
                               teacher=None,
                               lesson_date=date.today(),
                               day_entries=[],
                               selected_entry=None,
                               students=[],
                               existing={},
                               marked_dates=[],
                               today=date.today())

    # Занятия этого преподавателя (уникальные группы+предметы)
    today = date.today()
    lesson_date_str = request.args.get('date', today.isoformat())
    try:
        lesson_date = date.fromisoformat(lesson_date_str)
    except ValueError:
        lesson_date = today

    # Пары преподавателя в этот день
    entries = TimetableEntry.query.filter_by(teacher_id=teacher.id).all()
    # Фильтруем по дню недели или конкретной дате
    day_entries = [e for e in entries if (
        (e.lesson_date == lesson_date) or
        (e.is_recurring and e.day_of_week == lesson_date.isoweekday())
    )]

    selected_entry_id = request.args.get('entry_id', type=int)
    selected_entry = None
    students = []
    existing = {}
    lesson_record = None

    if selected_entry_id:
        selected_entry = TimetableEntry.query.get(selected_entry_id)
        if selected_entry and selected_entry.teacher_id == teacher.id:
            students = (Student.query
                        .filter_by(group_id=selected_entry.group_id,
                                   status='active')
                        .order_by(Student.full_name)
                        .all())
            rows = Attendance.query.filter_by(
                lesson_date=lesson_date,
                lesson_number=selected_entry.lesson_number,
                subject_id=selected_entry.subject_id,
                group_id=selected_entry.group_id,
            ).all()
            existing = {r.student_id: r for r in rows}
            lesson_record = LessonRecord.query.filter_by(
                group_id=selected_entry.group_id,
                subject_id=selected_entry.subject_id,
                lesson_date=lesson_date,
                lesson_number=selected_entry.lesson_number,
            ).first()

    if request.method == 'POST':
        entry_id  = request.form.get('entry_id', type=int)
        l_date_s  = request.form.get('lesson_date')
        l_date    = date.fromisoformat(l_date_s) if l_date_s else today
        entry     = TimetableEntry.query.get(entry_id)
        from flask import g
        user_id   = g.current_user.id if hasattr(g, 'current_user') else None

        if not entry or entry.teacher_id != teacher.id:
            flash('Занятие не найдено', 'danger')
            return redirect(url_for('attendance.mark'))

        saved = 0
        for student in Student.query.filter_by(
                group_id=entry.group_id, status='active').all():
            status = request.form.get(f'status_{student.id}', 'present')
            note   = request.form.get(f'note_{student.id}', '').strip()

            rec = Attendance.query.filter_by(
                student_id=student.id,
                lesson_date=l_date,
                lesson_number=entry.lesson_number,
                subject_id=entry.subject_id,
                group_id=entry.group_id,
            ).first()

            if rec:
                rec.status    = status
                rec.note      = note
                rec.marked_by = user_id
            else:
                rec = Attendance(
                    student_id   =student.id,
                    timetable_id =entry.id,
                    subject_id   =entry.subject_id,
                    teacher_id   =teacher.id,
                    group_id     =entry.group_id,
                    lesson_date  =l_date,
                    lesson_number=entry.lesson_number,
                    status       =status,
                    note         =note,
                    marked_by    =user_id,
                )
                db.session.add(rec)
            saved += 1

        # Тема урока и домашнее задание
        topic    = request.form.get('topic', '').strip()
        homework = request.form.get('homework', '').strip()
        lr = LessonRecord.query.filter_by(
            group_id=entry.group_id,
            subject_id=entry.subject_id,
            lesson_date=l_date,
            lesson_number=entry.lesson_number,
        ).first()
        if topic or homework:
            if lr:
                lr.topic    = topic
                lr.homework = homework
            else:
                lr = LessonRecord(
                    timetable_id =entry.id,
                    subject_id   =entry.subject_id,
                    teacher_id   =teacher.id,
                    group_id     =entry.group_id,
                    lesson_date  =l_date,
                    lesson_number=entry.lesson_number,
                    topic        =topic,
                    homework     =homework,
                )
                db.session.add(lr)
        elif lr:
            lr.topic, lr.homework = None, None   # занятие остаётся в журнале

        db.session.commit()
        flash(f'✅ Посещаемость сохранена: {saved} студентов', 'success')
        return redirect(url_for('attendance.mark',
                                date=l_date_s, entry_id=entry_id))

    # Даты с уже выставленными отметками (для подсветки в календаре)
    from sqlalchemy import func as _func
    marked_dates = []
    try:
        _rows = db.session.query(Attendance.lesson_date).filter_by(
            teacher_id=teacher.id
        ).distinct().all()
        marked_dates = [r.lesson_date.isoformat() for r in _rows if r.lesson_date]
    except Exception:
        pass

    return render_template('attendance/mark.html',
                           teacher=teacher,
                           lesson_date=lesson_date,
                           day_entries=day_entries,
                           selected_entry=selected_entry,
                           students=students,
                           existing=existing,
                           today=today,
                           marked_dates=marked_dates,
                           lesson_record=lesson_record)


# ─────────────────────────────────────────────────────────────────────────────
# ДЕКАНАТ — просмотр и отчёты
# ─────────────────────────────────────────────────────────────────────────────

@attendance_bp.route('/group/<int:group_id>')
@login_required
@dean_required
def group_report(group_id):
    """Отчёт по посещаемости группы."""
    group = StudentGroup.query.get_or_404(group_id)
    students = (Student.query
                .filter_by(group_id=group_id, status='active')
                .order_by(Student.full_name)
                .all())

    # Период
    date_from_s = request.args.get('from', '')
    date_to_s   = request.args.get('to', '')
    subject_id  = request.args.get('subject_id', type=int)
    try:
        date_from = date.fromisoformat(date_from_s) if date_from_s else None
        date_to   = date.fromisoformat(date_to_s)   if date_to_s   else None
    except ValueError:
        date_from = date_to = None

    # Статистика по каждому студенту
    stats = {}
    for s in students:
        stats[s.id] = _attendance_stats(s.id, subject_id=subject_id,
                                         group_id=group_id,
                                         date_from=date_from, date_to=date_to)

    # Предметы группы для фильтра
    subjects = (Subject.query
                .join(TimetableEntry, TimetableEntry.subject_id == Subject.id)
                .filter(TimetableEntry.group_id == group_id)
                .distinct().all())

    # Даты занятий (для таблицы-журнала)
    q = Attendance.query.filter_by(group_id=group_id)
    if date_from: q = q.filter(Attendance.lesson_date >= date_from)
    if date_to:   q = q.filter(Attendance.lesson_date <= date_to)
    if subject_id: q = q.filter_by(subject_id=subject_id)

    # Строим матрицу: student_id → {(date, lesson_number) → status}
    records = q.order_by(Attendance.lesson_date, Attendance.lesson_number).all()
    dates_set = sorted({(r.lesson_date, r.lesson_number or 0) for r in records})
    matrix = defaultdict(dict)
    for r in records:
        matrix[r.student_id][(r.lesson_date, r.lesson_number or 0)] = r

    groups = StudentGroup.active().order_by(StudentGroup.name).all()

    return render_template('attendance/group_report.html',
                           group=group, students=students,
                           stats=stats, dates_set=dates_set,
                           matrix=matrix, subjects=subjects,
                           selected_subject=subject_id,
                           date_from=date_from_s, date_to=date_to_s,
                           groups=groups)


@attendance_bp.route('/student/<int:student_id>')
@login_required
def student_report(student_id):
    """Подробный отчёт по одному студенту."""
    student = Student.query.get_or_404(student_id)
    if not _att_access(student.group_id):
        from flask import abort
        abort(403)
    records = (Attendance.query
               .filter_by(student_id=student_id)
               .order_by(Attendance.lesson_date.desc(),
                         Attendance.lesson_number)
               .all())

    # Статистика по предметам
    by_subject = defaultdict(list)
    for r in records:
        by_subject[r.subject_id].append(r)

    subject_stats = {}
    for sid, recs in by_subject.items():
        total   = len(recs)
        present = sum(1 for r in recs if r.status in ('present','late'))
        subject_stats[sid] = {
            'subject': recs[0].subject,
            'total':   total,
            'present': present,
            'absent':  sum(1 for r in recs if r.status == 'absent'),
            'pct':     round(present/total*100) if total else 0,
        }

    overall = _attendance_stats(student_id)

    return render_template('attendance/student_report.html',
                           student=student,
                           records=records,
                           subject_stats=subject_stats,
                           overall=overall)


@attendance_bp.route('/group/<int:group_id>/export')
@login_required
@dean_required
def export_csv(group_id):
    """Экспорт посещаемости группы в CSV."""
    group    = StudentGroup.query.get_or_404(group_id)
    students = (Student.query
                .filter_by(group_id=group_id, status='active')
                .order_by(Student.full_name).all())

    records = (Attendance.query
               .filter_by(group_id=group_id)
               .order_by(Attendance.lesson_date,
                         Attendance.lesson_number).all())

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([get_term()['student'], 'Дата', get_term()['lesson'], 'Предмет',
                     'Статус', 'Примечание'])
    status_map = {'present':'Присутствовал','absent':'Отсутствовал',
                  'late':'Опоздал','excused':'Уважительная'}
    for r in records:
        writer.writerow([
            r.student.full_name if r.student else '',
            r.lesson_date.strftime('%d.%m.%Y'),
            r.lesson_number or '',
            r.subject.title if r.subject else '',
            status_map.get(r.status, r.status),
            r.note or '',
        ])

    output.seek(0)
    fname = f'attendance_{group.name}_{date.today().isoformat()}.csv'
    return send_file(
        io.BytesIO(output.getvalue().encode('utf-8-sig')),
        mimetype='text/csv',
        as_attachment=True,
        download_name=fname,
    )


# ─────────────────────────────────────────────────────────────────────────────
# API — быстрое обновление статуса (AJAX)
# ─────────────────────────────────────────────────────────────────────────────

@attendance_bp.route('/api/update', methods=['POST'])
@login_required
def api_update():
    """Обновить один статус посещаемости (AJAX)."""
    data = request.get_json(silent=True) or {}
    student_id    = data.get('student_id')
    lesson_date_s = data.get('lesson_date')
    lesson_number = data.get('lesson_number')
    subject_id    = data.get('subject_id')
    group_id      = data.get('group_id')
    status        = data.get('status', 'present')
    note          = data.get('note', '')

    if not all([student_id, lesson_date_s, subject_id, group_id]):
        return jsonify({'error': 'Недостаточно данных'}), 400
    if status not in ('present', 'absent', 'late', 'excused'):
        return jsonify({'error': 'Неверный статус'}), 400
    try:
        student_id, subject_id, group_id = int(student_id), int(subject_id), int(group_id)
    except (TypeError, ValueError):
        return jsonify({'error': 'Неверные данные'}), 400
    _st = db.session.get(Student, student_id)
    if not _st or _st.group_id != group_id:
        return jsonify({'error': 'Студент не из этой группы'}), 400
    if not _att_access(group_id, subject_id):
        return jsonify({'error': 'Доступ запрещён'}), 403

    try:
        l_date = date.fromisoformat(lesson_date_s)
    except ValueError:
        return jsonify({'error': 'Неверный формат даты'}), 400

    from flask import session as _sess
    user_id = _sess.get('user_id')

    rec = Attendance.query.filter_by(
        student_id=student_id, lesson_date=l_date,
        lesson_number=lesson_number, subject_id=subject_id,
        group_id=group_id,
    ).first()

    if rec:
        rec.status = status
        rec.note   = note
        rec.marked_by = user_id
    else:
        rec = Attendance(
            student_id=student_id, lesson_date=l_date,
            lesson_number=lesson_number, subject_id=subject_id,
            group_id=group_id, status=status, note=note,
            marked_by=user_id,
        )
        db.session.add(rec)
    db.session.commit()
    return jsonify({'ok': True, 'status': status})


@attendance_bp.route('/alerts')
@login_required
@dean_required
def alerts():
    """Участники с критической посещаемостью (< 75%) или 3+ пропусками подряд."""
    from collections import defaultdict
    from datetime import date, timedelta

    threshold_pct  = 75   # порог % посещаемости
    streak_absent  = 3    # пропусков подряд для алерта
    today          = date.today()
    month_ago      = today - timedelta(days=30)

    students = Student.query.filter_by(status='active').all()
    alerts_list = []

    for st in students:
        recs = (Attendance.query
                .filter_by(student_id=st.id)
                .filter(Attendance.lesson_date >= month_ago)
                .order_by(Attendance.lesson_date.desc(),
                          Attendance.lesson_number.desc())
                .all())

        if not recs:
            continue

        total   = len(recs)
        present = sum(1 for r in recs if r.status in ('present','late'))
        pct     = round(present / total * 100) if total else 0

        # Подряд идущие пропуски
        streak = 0
        max_streak = 0
        for r in recs:
            if r.status == 'absent':
                streak += 1
                max_streak = max(max_streak, streak)
            else:
                streak = 0

        reasons = []
        if pct < threshold_pct:
            reasons.append(f'Посещаемость {pct}% (менее {threshold_pct}%)')
        if max_streak >= streak_absent:
            reasons.append(f'{max_streak} пропуска подряд')

        if reasons:
            alerts_list.append({
                'student':    st,
                'pct':        pct,
                'total':      total,
                'absent':     total - present,
                'max_streak': max_streak,
                'reasons':    reasons,
                'last_absent': next((r.lesson_date for r in recs if r.status=='absent'), None),
            })

    # Сортируем по проценту посещаемости (худшие первые)
    alerts_list.sort(key=lambda x: x['pct'])

    return render_template('attendance/alerts.html',
                           alerts_list=alerts_list,
                           threshold_pct=threshold_pct,
                           streak_absent=streak_absent,
                           period_days=30)
