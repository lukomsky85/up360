"""
Электронный журнал: список журналов, сетка «студенты × занятия», API для оценок,
пропусков и занятий (тема, ДЗ, контрольный урок).
"""
from datetime import date

from flask import Blueprint, render_template, request, jsonify, abort, redirect, url_for, flash

from decorators import login_required
from extensions import db
from models import (StudentGroup, Subject, Student, LessonRecord, Attendance,
                    JournalMark, TimetableEntry)
from utils.journal import (MARK_VALUES, ABSENCE_CODES, VIEW_ALL_ROLES, current_user, teacher_pairs, journal_pairs,
                           _dept_head_pairs, can_view, can_edit, period_range, build_journal,
                           journal_summary)
from utils.ktp import LESSON_TYPES, CONTROL_TYPES

journal_bp = Blueprint('journal', __name__, url_prefix='/journal')

MAX_PAIR = 8


def _pairs_with_names(pairs):
    """[(group, subject)] → список словарей с объектами, отсортированный по группе и предмету."""
    if not pairs:
        return []
    groups = {g.id: g for g in StudentGroup.query.filter(StudentGroup.id.in_({g for g, _ in pairs})).all()}
    subjects = {s.id: s for s in Subject.query.filter(Subject.id.in_({s for _, s in pairs})).all()}
    out = [{'group': groups[g], 'subject': subjects[s]} for g, s in pairs if g in groups and s in subjects]
    return sorted(out, key=lambda x: (x['group'].name or '', _subject_name(x['subject'])))


def _subject_name(subj):
    name = getattr(subj, 'name', None) or getattr(subj, 'title', None) or f'Предмет #{subj.id}'
    try:                                                 # 3.4.11: «лек Гидрография» → «Гидрография»
        from utils.teacher_home import split_kind
        return split_kind(name)[1] or name
    except Exception:
        return name


@journal_bp.app_template_filter('subject_name')
def subject_name_filter(subj):
    return _subject_name(subj) if subj else ''


@journal_bp.route('/')
@login_required
def index():
    user = current_user()
    if not user:
        abort(403)
    period, period_label, d_from, d_to = period_range(request.args.get('period'))
    role = user.role_name
    group_filter = request.args.get('group_id', type=int)
    groups, my_groups, hidden_groups, view, mine = [], [], 0, None, set()

    if role in VIEW_ALL_ROLES:
        # 3.7.39: в списке — только группы, у которых есть журналы (расписание или нагрузка);
        # свои группы (если методист/декан сам ведёт занятия) — первыми, и по умолчанию открываются свои журналы
        from models import Workload
        mine = journal_pairs(user.teacher_id) if user.teacher_id else set()
        with_journals = {g for (g,) in db.session.query(TimetableEntry.group_id)
                         .filter(TimetableEntry.group_id.isnot(None), TimetableEntry.subject_id.isnot(None)).distinct()}
        with_journals |= {g for (g,) in db.session.query(Workload.group_id)
                          .filter(Workload.group_id.isnot(None), Workload.subject_id.isnot(None)).distinct()}
        my_ids = {g for g, _ in mine}
        active = StudentGroup.active().order_by(StudentGroup.name).all()
        my_groups = [g for g in active if g.id in my_ids]
        groups = [g for g in active if g.id in with_journals and g.id not in my_ids]
        hidden_groups = sum(1 for g in active if g.id not in with_journals and g.id not in my_ids)
        if group_filter and not any(g.id == group_filter for g in my_groups + groups):
            g = db.session.get(StudentGroup, group_filter)       # выбранная по ссылке группа без журналов
            if g:
                groups.append(g)
        view = 'all' if (group_filter or not mine or request.args.get('view') == 'all') else 'mine'
        pairs = set()
        if group_filter:
            pairs = set(db.session.query(TimetableEntry.group_id, TimetableEntry.subject_id)
                        .filter(TimetableEntry.group_id == group_filter).distinct().all())
            pairs |= set(db.session.query(Workload.group_id, Workload.subject_id)
                         .filter(Workload.group_id == group_filter,
                                 Workload.subject_id.isnot(None)).distinct().all())
        elif view == 'mine':
            pairs = set(mine)
    elif role == 'department_head':
        pairs = _dept_head_pairs(user)
    elif user.teacher_id:
        pairs = journal_pairs(user.teacher_id)
    else:
        flash('Аккаунт не привязан к преподавателю. Обратитесь к администратору.', 'warning')
        pairs = set()

    from utils import journal_list as JL                 # 3.7.10: сегодня, по группам, что не заполнено
    L = JL.build(pairs, d_from, d_to)
    return render_template('journal/index.html', L=L, groups=groups, my_groups=my_groups, hidden_groups=hidden_groups,
                           view=view, has_mine=bool(mine),
                           group_filter=group_filter, period=period, period_label=period_label,
                           can_pick_group=role in VIEW_ALL_ROLES, today=date.today())


@journal_bp.route('/<int:group_id>/<int:subject_id>')
@login_required
def grid(group_id, subject_id):
    user = current_user()
    if not can_view(user, group_id, subject_id):
        abort(403)
    group = db.session.get(StudentGroup, group_id) or abort(404)
    subject = db.session.get(Subject, subject_id) or abort(404)
    period, period_label, d_from, d_to = period_range(request.args.get('period'))
    data = build_journal(group_id, subject_id, d_from, d_to)

    # Подсказка номера пары для «+ Занятие»: пары этой группы/предмета в расписании на сегодня
    today = date.today()
    today_pairs = sorted({e.lesson_number for e in TimetableEntry.query.filter_by(
        group_id=group_id, subject_id=subject_id).all()
        if e.lesson_number and ((e.lesson_date == today) or (e.is_recurring and e.day_of_week == today.isoweekday()))})

    ktp = None
    try:
        from routes.ktp import journal_ktp_context
        ktp = journal_ktp_context(group_id, subject_id, d_from)
    except Exception as e:  # КТП не должен ломать журнал
        from flask import current_app
        current_app.logger.warning(f'journal ktp: {e}')

    return render_template('journal/grid.html', group=group, subject=subject, data=data, ktp=ktp,
                           editable=can_edit(user, group_id, subject_id),
                           period=period, period_label=period_label, d_from=d_from, d_to=d_to,
                           today=today, today_pairs=today_pairs, max_pair=MAX_PAIR,
                           mark_values=MARK_VALUES, absence_codes=ABSENCE_CODES,
                           lesson_types=LESSON_TYPES, control_types=CONTROL_TYPES)


# ── API ──────────────────────────────────────────────────────────────────────

def _err(msg, code=400):
    return jsonify({'ok': False, 'error': msg}), code


def _lesson_args(data):
    """Проверяет общие поля запроса. Возвращает (user, group_id, subject_id, date, pair) или ответ-ошибку."""
    try:
        group_id = int(data.get('group_id'))
        subject_id = int(data.get('subject_id'))
        lesson_date = date.fromisoformat(str(data.get('date')))
        pair = int(data.get('number'))
    except (TypeError, ValueError):
        return None, _err('Неверные параметры занятия')
    if not 1 <= pair <= MAX_PAIR:
        return None, _err(f'Номер пары должен быть от 1 до {MAX_PAIR}')
    user = current_user()
    if not can_edit(user, group_id, subject_id):
        return None, _err('Нет прав на изменение этого журнала', 403)
    return (user, group_id, subject_id, lesson_date, pair), None


def _stats(group_id, subject_id, student_id, lesson_date, pair, period):
    """Пересчитанные показатели строки студента и колонки занятия — чтобы страница обновила
    «Ср.», «Итог», «Пропуски» и «Средний по занятию» без перезагрузки. Тексты уже отформатированы
    так же, как при выводе страницы. Сбой здесь не должен мешать сохранению оценки."""
    try:
        _, _, d_from, d_to = period_range(period)
        g = build_journal(group_id, subject_id, d_from, d_to, planned=False)
        row = next((r for r in g['rows'] if r['id'] == student_id), None)
        if row is None:
            return None
        la = g['lesson_stats'].get(f'{lesson_date.isoformat()}_{pair}')
        return {'avg': '%.2f' % row['avg'] if row['avg'] is not None else '—',
                'final': row['final'] or '',
                'absent_text': f"{row['absent']}" + (f" / {row['excused']}" if row['excused'] else ''),
                'risk': bool(row['risk']),
                'lesson_avg': '%.1f' % la if la is not None else ''}
    except Exception as e:
        from flask import current_app
        current_app.logger.warning(f'journal stats: {e}')
        return None


def _student_in_group(student_id, group_id):
    try:
        s = db.session.get(Student, int(student_id))
    except (TypeError, ValueError):
        return None
    return s if s and s.group_id == group_id else None


@journal_bp.route('/api/mark', methods=['POST'])
@login_required
def api_mark():
    data = request.get_json(silent=True) or {}
    args, err = _lesson_args(data)
    if err:
        return err
    user, group_id, subject_id, lesson_date, pair = args
    student = _student_in_group(data.get('student_id'), group_id)
    if not student:
        return _err('Студент не найден в этой группе')
    value = str(data.get('value') or '').strip()
    if value and value not in MARK_VALUES:
        return _err('Допустимые оценки: ' + ', '.join(MARK_VALUES))

    mark = JournalMark.query.filter_by(student_id=student.id, group_id=group_id, subject_id=subject_id,
                                       lesson_date=lesson_date, lesson_number=pair).first()
    if not value:
        if mark:
            db.session.delete(mark)
    elif mark:
        mark.value = value
        mark.created_by = user.id
    else:
        db.session.add(JournalMark(student_id=student.id, group_id=group_id, subject_id=subject_id,
                                   teacher_id=user.teacher_id, lesson_date=lesson_date,
                                   lesson_number=pair, value=value, created_by=user.id))
    _ensure_lesson(user, group_id, subject_id, lesson_date, pair)
    db.session.commit()
    return jsonify({'ok': True, 'value': value,
                    'stats': _stats(group_id, subject_id, student.id, lesson_date, pair, data.get('period'))})


@journal_bp.route('/api/absence', methods=['POST'])
@login_required
def api_absence():
    data = request.get_json(silent=True) or {}
    args, err = _lesson_args(data)
    if err:
        return err
    user, group_id, subject_id, lesson_date, pair = args
    student = _student_in_group(data.get('student_id'), group_id)
    if not student:
        return _err('Студент не найден в этой группе')
    status = str(data.get('status') or 'present')
    if status not in ('present',) + tuple(ABSENCE_CODES):
        return _err('Неверный статус посещения')

    rec = Attendance.query.filter_by(student_id=student.id, lesson_date=lesson_date,
                                     lesson_number=pair).first()
    if rec and rec.subject_id not in (None, subject_id):
        return _err('У студента в это время отмечено другое занятие', 409)
    if rec:
        rec.status = status
        rec.marked_by = user.id
        rec.subject_id = subject_id
    elif status != 'present':
        db.session.add(Attendance(student_id=student.id, subject_id=subject_id, group_id=group_id,
                                  teacher_id=user.teacher_id, lesson_date=lesson_date,
                                  lesson_number=pair, status=status, marked_by=user.id))
    _ensure_lesson(user, group_id, subject_id, lesson_date, pair)
    db.session.commit()
    return jsonify({'ok': True, 'status': status,
                    'stats': _stats(group_id, subject_id, student.id, lesson_date, pair, data.get('period'))})


def _ensure_lesson(user, group_id, subject_id, lesson_date, pair):
    lr = LessonRecord.query.filter_by(group_id=group_id, subject_id=subject_id,
                                      lesson_date=lesson_date, lesson_number=pair).first()
    if not lr:
        lr = LessonRecord(group_id=group_id, subject_id=subject_id, lesson_date=lesson_date,
                          lesson_number=pair, teacher_id=user.teacher_id)
        from utils.substitutions import teacher_for_lesson
        lr.teacher_id = teacher_for_lesson(group_id, subject_id, lesson_date, pair) or lr.teacher_id
        db.session.add(lr)
    return lr


@journal_bp.route('/api/lesson', methods=['POST'])
@login_required
def api_lesson():
    """Создание/изменение занятия. Если переданы old_date/old_number — перенос занятия
    вместе с оценками и пропусками."""
    data = request.get_json(silent=True) or {}
    args, err = _lesson_args(data)
    if err:
        return err
    user, group_id, subject_id, lesson_date, pair = args
    topic = str(data.get('topic') or '').strip()[:500]
    homework = str(data.get('homework') or '').strip()[:5000]
    is_control = bool(data.get('is_control'))
    lesson_type = str(data.get('lesson_type') or '').strip()
    if lesson_type and lesson_type not in LESSON_TYPES:
        return _err('Неизвестный вид занятия')
    ktp_item_id = None
    if data.get('ktp_item_id') not in (None, ''):
        from models import ThematicPlanItem
        try:
            item = db.session.get(ThematicPlanItem, int(data['ktp_item_id']))
        except (TypeError, ValueError):
            item = None
        if not item or item.kind != 'topic' or item.plan.group_id != group_id or item.plan.subject_id != subject_id:
            return _err('Тема КТП не относится к этому журналу')
        ktp_item_id = item.id

    old = None
    if data.get('old_date'):
        try:
            old = (date.fromisoformat(str(data['old_date'])), int(data.get('old_number')))
        except (TypeError, ValueError):
            return _err('Неверные параметры переносимого занятия')

    if old and old != (lesson_date, pair):
        clash = LessonRecord.query.filter_by(group_id=group_id, subject_id=subject_id,
                                             lesson_date=lesson_date, lesson_number=pair).first()
        if clash:
            return _err('На эту дату и пару уже есть занятие', 409)
        common = dict(group_id=group_id, subject_id=subject_id, lesson_date=old[0], lesson_number=old[1])
        for m in JournalMark.query.filter_by(**common).all():
            m.lesson_date, m.lesson_number = lesson_date, pair
        for a in Attendance.query.filter_by(**common).all():
            a.lesson_date, a.lesson_number = lesson_date, pair
        lr = LessonRecord.query.filter_by(**common).first()
        if lr:
            lr.lesson_date, lr.lesson_number = lesson_date, pair
        else:
            lr = _ensure_lesson(user, group_id, subject_id, lesson_date, pair)
    else:
        lr = _ensure_lesson(user, group_id, subject_id, lesson_date, pair)

    lr.topic, lr.homework, lr.is_control = topic or None, homework or None, is_control
    lr.ktp_item_id = ktp_item_id
    lr.lesson_type = lesson_type or None
    db.session.commit()
    return jsonify({'ok': True})


@journal_bp.route('/api/lesson/delete', methods=['POST'])
@login_required
def api_lesson_delete():
    data = request.get_json(silent=True) or {}
    args, err = _lesson_args(data)
    if err:
        return err
    user, group_id, subject_id, lesson_date, pair = args
    common = dict(group_id=group_id, subject_id=subject_id, lesson_date=lesson_date, lesson_number=pair)
    removed = 0
    for model in (JournalMark, Attendance, LessonRecord):     # по одной записи — чтобы удаление попало в историю
        for obj in model.query.filter_by(**common).all():
            removed += isinstance(obj, JournalMark)
            db.session.delete(obj)
    db.session.commit()
    return jsonify({'ok': True, 'marks_removed': removed})


# ── История изменений (3.2.98) ───────────────────────────────────────────────

def _history_rows(q, limit=300):
    from models import MarkHistory, GradeSheet
    from utils.mark_history import describe
    from utils.journal import ABSENCE_CODES as _AB
    rows = q.order_by(MarkHistory.created_at.desc(), MarkHistory.id.desc()).limit(limit).all()
    sheets = {g.id: g.name for g in GradeSheet.query.filter(
        GradeSheet.id.in_({r.grade_sheet_id for r in rows if r.grade_sheet_id})).all()} if rows else {}
    kinds = {'mark': 'Оценка', 'absence': 'Посещаемость', 'grade': 'Ведомость', 'move': 'Перенос занятия'}
    out = []
    for r in rows:
        if r.kind == 'grade':
            where = sheets.get(r.grade_sheet_id, 'ведомость')
        elif r.lesson_date:
            where = f'{r.lesson_date:%d.%m.%Y} · {r.lesson_number} пара'
        else:
            where = ''
        out.append({'id': r.id, 'kind': kinds.get(r.kind, r.kind), 'student': r.student_name or '—',
                    'where': where, 'old': describe(r.old_value, r.kind), 'new': describe(r.new_value, r.kind),
                    'who': r.user_name or '—',
                    'at': (r.created_at.replace(tzinfo=None) if r.created_at else None),
                    'iso': (r.created_at.isoformat() + ('' if r.created_at.tzinfo else 'Z')) if r.created_at else ''})
    return out


@journal_bp.route('/<int:group_id>/<int:subject_id>/history')
@login_required
def history(group_id, subject_id):
    """Все изменения оценок и пропусков в журнале (последние 300), с отбором по студенту."""
    from models import MarkHistory
    user = current_user()
    if not can_view(user, group_id, subject_id):
        abort(403)
    group = db.session.get(StudentGroup, group_id) or abort(404)
    subject = db.session.get(Subject, subject_id) or abort(404)
    q = MarkHistory.query.filter(MarkHistory.group_id == group_id, MarkHistory.subject_id == subject_id)
    student_id = request.args.get('student_id', type=int)
    if student_id:
        q = q.filter(MarkHistory.student_id == student_id)
    students = Student.query.filter_by(group_id=group_id).order_by(Student.full_name).all()
    return render_template('journal/history.html', group=group, subject=subject, rows=_history_rows(q),
                           students=students, student_id=student_id)


@journal_bp.route('/api/history')
@login_required
def api_history():
    """История одной клетки журнала: студент, дата, пара."""
    from models import MarkHistory
    try:
        group_id = int(request.args.get('group_id')); subject_id = int(request.args.get('subject_id'))
        student_id = int(request.args.get('student_id'))
        lesson_date = date.fromisoformat(request.args.get('date', '')); pair = int(request.args.get('number'))
    except (TypeError, ValueError):
        return _err('Неверные параметры')
    if not can_view(current_user(), group_id, subject_id):
        return _err('Нет доступа', 403)
    q = MarkHistory.query.filter(MarkHistory.group_id == group_id, MarkHistory.subject_id == subject_id,
                                 MarkHistory.student_id == student_id, MarkHistory.lesson_date == lesson_date,
                                 MarkHistory.lesson_number == pair)
    rows = _history_rows(q, 50)
    for r in rows:
        r.pop('at', None)
    return jsonify({'ok': True, 'rows': rows})
