"""
🏫 Учебный План - Маршруты диспетчера по расписанию
✅ Исправлено: добавлены импорты, проверены декораторы, оптимизирована логика
"""

from utils.terminology import get_term, get_default_semester
from flask import (
    Blueprint, render_template, request, redirect, url_for, 
    flash, session, send_file, current_app
)
from models import (
    Auditorium, TimetableEntry, StudentGroup, Teacher, Subject, 
    ClassType, Department, Faculty, SystemLog, LessonTime, User
)
from decorators import login_required, admin_required
from extensions import db
from datetime import date, datetime, time
import io
import csv
import calendar

# ============================================================================
# ПРОВЕРКА ДЕКORAТОРА dispatcher_required
# ============================================================================
try:
    from decorators import dispatcher_required
except ImportError:
    # Если декоратора нет — используем admin_required как fallback
    dispatcher_required = admin_required
    current_app.logger.warning('dispatcher_required not found, using admin_required')

# Создание Blueprint
dispatcher_bp = Blueprint('dispatcher', __name__, url_prefix='/dispatcher')


# ============================================================================
# ГЛАВНАЯ ПАНЕЛЬ
# ============================================================================

@dispatcher_bp.route('/dashboard')
@login_required
@dispatcher_required
def dashboard():
    """Главная панель диспетчера"""
    auditoriums_count = Auditorium.query.count()
    timetable_entries_count = TimetableEntry.query.count()
    groups_count = StudentGroup.active().count()
    
    from utils import dispatcher_home as DH
    from utils import schedule as S
    b = DH.board()
    return render_template('dispatcher/dashboard.html', b=b, S=S, auditoriums_count=auditoriums_count,
                          timetable_entries_count=timetable_entries_count, groups_count=groups_count)


# ============================================================================
# АУДИТОРИИ
# ============================================================================

@dispatcher_bp.route('/auditoriums', methods=['GET', 'POST'])
@login_required
@dispatcher_required
def auditoriums():
    """Управление аудиториями"""
    if request.method == 'POST':
        number = request.form.get('number', '').strip()
        building = request.form.get('building', '').strip()
        capacity = request.form.get('capacity', type=int) or 0
        auditorium_type = request.form.get('type', '').strip()
        department_id = request.form.get('department_id') or None
        has_projector = request.form.get('has_projector') == 'on'
        has_computers = request.form.get('has_computers') == 'on'
        
        if not number:
            flash('Номер аудитории обязателен!', 'danger')
            return redirect(url_for('dispatcher.auditoriums'))
        
        # Проверка на дубликат
        from utils import branches as _B           # 3.7.16: номера аудиторий повторяются у разных филиалов
        _sc = _B.scope()
        existing = Auditorium.query.filter_by(
            number=number, 
            building=building or '',
            branch_id=_sc if isinstance(_sc, int) and _sc > 0 else None
        ).first()
        
        if existing:
            flash('Аудитория с таким номером уже существует!', 'warning')
            return redirect(url_for('dispatcher.auditoriums'))
        
        auditorium = Auditorium(
            number=number,
            building=building,
            capacity=capacity,
            type=auditorium_type,
            department_id=department_id,
            has_projector=has_projector,
            has_computers=has_computers
        )
        db.session.add(auditorium)
        
        # Логирование
        log = SystemLog(
            user_id=session['user_id'],
            action='create_auditorium',
            details=f'Создана аудитория {number}',
            ip_address=request.remote_addr
        )
        db.session.add(log)
        db.session.commit()
        
        flash('Аудитория добавлена!', 'success')
        return redirect(url_for('dispatcher.auditoriums'))
    
    auditoriums = Auditorium.query.order_by(Auditorium.building, Auditorium.number).all()
    departments = Department.query.order_by(Department.name).all()
    
    return render_template('dispatcher/auditoriums.html',
                          auditoriums=auditoriums,
                          departments=departments)


@dispatcher_bp.route('/auditoriums/<int:id>/delete', methods=['POST'])
@login_required
@dispatcher_required
def delete_auditorium(id):
    """Удаление аудитории"""
    auditorium = Auditorium.query.get_or_404(id)
    
    # Проверка: используется ли в расписании
    if auditorium.timetable_entries:
        flash('Нельзя удалить аудиторию, которая используется в расписании!', 'danger')
        return redirect(url_for('dispatcher.auditoriums'))
    
    # Логирование
    log = SystemLog(
        user_id=session['user_id'],
        action='delete_auditorium',
        details=f'Удалена аудитория {auditorium.number}',
        ip_address=request.remote_addr
    )
    db.session.add(log)
    
    db.session.delete(auditorium)
    db.session.commit()
    
    flash('Аудитория удалена!', 'success')
    return redirect(url_for('dispatcher.auditoriums'))


# ============================================================================
# РАСПИСАНИЕ (ОБЫЧНОЕ ПРОСМОТР)
# ============================================================================

@dispatcher_bp.route('/timetable')
@login_required
@dispatcher_required
def timetable():
    """Просмотр расписания"""
    group_id = request.args.get('group_id', type=int)
    teacher_id = request.args.get('teacher_id', type=int)
    day = request.args.get('day', type=int)
    
    query = TimetableEntry.query
    
    if group_id:
        query = query.filter_by(group_id=group_id)
    if teacher_id:
        query = query.filter_by(teacher_id=teacher_id)
    if day:
        query = query.filter_by(day_of_week=day)
    
    entries = query.order_by(TimetableEntry.day_of_week, TimetableEntry.lesson_number).all()
    
    groups = StudentGroup.active().order_by(StudentGroup.name).all()
    teachers = Teacher.query.order_by(Teacher.name).all()
    
    return render_template('dispatcher/timetable.html',
                          entries=entries,
                          groups=groups,
                          teachers=teachers,
                          filters={'group_id': group_id, 'teacher_id': teacher_id, 'day': day})


@dispatcher_bp.route('/timetable/create', methods=['GET', 'POST'])
@login_required
@dispatcher_required
def create_timetable_entry():
    """Старый адрес — ведёт на общую форму занятия (3.7.5)."""
    return redirect(url_for('dispatcher.admin_timetable_create', **request.args), code=307 if request.method == 'POST' else 302)


@dispatcher_bp.route('/timetable/<int:id>/edit', methods=['GET', 'POST'])
@login_required
@dispatcher_required
def edit_timetable_entry(id):
    """Старый адрес — ведёт на общую форму занятия (3.7.5)."""
    return redirect(url_for('dispatcher.admin_timetable_edit', id=id, **request.args), code=307 if request.method == 'POST' else 302)


@dispatcher_bp.route('/timetable/<int:id>/delete', methods=['POST'])
@login_required
@dispatcher_required
def delete_timetable_entry(id):
    """Удаление записи расписания"""
    entry = TimetableEntry.query.get_or_404(id)
    
    # Логирование
    log = SystemLog(
        user_id=session['user_id'],
        action='delete_timetable_entry',
        details=f'Удалена запись расписания #{id}',
        ip_address=request.remote_addr
    )
    db.session.add(log)
    
    db.session.delete(entry)
    db.session.commit()
    
    flash('Запись удалена!', 'success')
    return redirect(url_for('dispatcher.timetable'))


@dispatcher_bp.route('/timetable/export')
@login_required
@dispatcher_required
def export_timetable():
    """Экспорт расписания в CSV"""
    group_id = request.args.get('group_id', type=int)
    
    query = TimetableEntry.query
    if group_id:
        query = query.filter_by(group_id=group_id)
    
    entries = query.order_by(TimetableEntry.day_of_week, TimetableEntry.lesson_number).all()
    
    output = io.StringIO()
    writer = csv.writer(output, delimiter=';', quoting=csv.QUOTE_MINIMAL)
    
    # Заголовки
    headers = ['День', 'Пара', get_term()['group'], 'Предмет', get_term()['teacher'], 'Аудитория', 'Тип', 'Недели']
    writer.writerow(headers)
    
    # Данные
    for e in entries:
        row = [
            e.day_name,
            f"{e.lesson_number}",
            e.group.name,
            e.subject.title,
            e.teacher.name,
            str(e.auditorium) if e.auditorium else '',
            e.class_type.name if e.class_type else '',
            e.week_type_label
        ]
        writer.writerow(row)
    
    output.seek(0)
    
    # Логирование экспорта
    log = SystemLog(
        user_id=session['user_id'],
        action='export_timetable',
        details=f'Экспорт расписания ({len(entries)} записей)',
        ip_address=request.remote_addr
    )
    db.session.add(log)
    db.session.commit()
    
    return send_file(
        io.BytesIO(output.getvalue().encode('cp1251')),
        mimetype='text/csv',
        as_attachment=True,
        download_name=f'timetable_{datetime.now().strftime("%Y%m%d")}.csv'
    )


# ============================================================================
# ПУБЛИЧНОЕ РАСПИСАНИЕ (БЕЗ АВТОРИЗАЦИИ)
# ============================================================================

@dispatcher_bp.route('/public/timetable')
def public_timetable():
    """3.7.3: публичное расписание переехало на /schedule/ — старые ссылки ведут туда."""
    group_id = request.args.get('group_id', type=int)
    teacher_id = request.args.get('teacher_id', type=int)
    if group_id:
        return redirect(url_for('public.by_group', group_id=group_id))
    if teacher_id:
        return redirect(url_for('public.by_teacher', teacher_id=teacher_id))
    return redirect(url_for('public.index'))


@dispatcher_bp.route('/public/timetable/group/<int:group_id>')
def public_timetable_by_group(group_id):
    return redirect(url_for('public.by_group', group_id=group_id))


@dispatcher_bp.route('/public/timetable/teacher/<int:teacher_id>')
def public_timetable_by_teacher(teacher_id):
    return redirect(url_for('public.by_teacher', teacher_id=teacher_id))


# ============================================================================
# АДМИН-ПАНЕЛЬ ДИСПЕТЧЕРА: РЕДАКТИРОВАНИЕ РАСПИСАНИЯ
# ============================================================================

@dispatcher_bp.route('/admin/timetable')
@login_required
@dispatcher_required
def admin_timetable():
    """Админ-панель: управление расписанием (календарь + таблица)"""
    
    # === Получаем параметры ===
    group_id = request.args.get('group_id', type=int)
    teacher_id = request.args.get('teacher_id', type=int)
    day = request.args.get('day', type=int)
    week = request.args.get('week', type=str)
    
    # 🔥 Получаем view из запроса (по умолчанию 'table')
    view = request.args.get('view', 'table')
    
    # === Календарь: параметры месяца ===
    now = datetime.now()
    current_month = request.args.get('month', type=int) or now.month
    current_year = now.year
    
    # Навигация по месяцам
    prev_month = current_month - 1 if current_month > 1 else 12
    prev_year = current_year - 1 if current_month == 1 else current_year
    next_month = current_month + 1 if current_month < 12 else 1
    next_year = current_year + 1 if current_month == 12 else current_year
    
    month_names = ['', 'Январь', 'Февраль', 'Март', 'Апрель', 'Май', 'Июнь',
                   'Июль', 'Август', 'Сентябрь', 'Октябрь', 'Ноябрь', 'Декабрь']
    
    # === Запрос записей ===
    query = TimetableEntry.query
    if group_id:
        query = query.filter_by(group_id=group_id)
    if teacher_id:
        query = query.filter_by(teacher_id=teacher_id)
    if day:
        query = query.filter_by(day_of_week=day)
    if week and week in ['both', 'odd', 'even']:
        query = query.filter_by(week_type=week)
    
    entries = query.order_by(TimetableEntry.day_of_week, TimetableEntry.lesson_number).all()
    
    # === Генерация календаря (только если view='calendar') ===
    calendar_weeks = []
    if view == 'calendar':
        first_day, num_days = calendar.monthrange(current_year, current_month)
        start_offset = first_day
        calendar_days = []
        
        # Дни предыдущего месяца
        for i in range(start_offset):
            calendar_days.append({
                'date': None, 'is_current_month': False, 'is_today': False,
                'entries': [], 'has_entries': False, 'entry_count': 0
            })
        
        # Дни текущего месяца
        today = now.date()
        for day_num in range(1, num_days + 1):
            date = datetime(current_year, current_month, day_num).date()
            is_today = (date == today)
            
            day_entries = []
            
            # Разовые занятия на эту дату
            one_time = [e for e in entries if e.lesson_date == date and not e.is_recurring]
            day_entries.extend(one_time)
            
            # Регулярные занятия в этот день недели
            python_weekday = date.weekday()  # 0=Пн, 6=Вс
            db_day = python_weekday + 1 if python_weekday < 6 else None  # 1=Пн, 6=Сб
            
            if db_day:
                recurring = [e for e in entries if e.day_of_week == db_day and e.is_recurring]
                day_entries.extend(recurring)
            
            # Сортировка по номеру пары
            day_entries.sort(key=lambda x: x.lesson_number or 99)
            
            calendar_days.append({
                'date': date, 'is_current_month': True, 'is_today': is_today,
                'entries': day_entries, 'has_entries': len(day_entries) > 0,
                'entry_count': len(day_entries)
            })
        
        # Дни следующего месяца (добиваем до 6 недель)
        while len(calendar_days) < 42:
            calendar_days.append({
                'date': None, 'is_current_month': False, 'is_today': False,
                'entries': [], 'has_entries': False, 'entry_count': 0
            })
        
        # Разбиваем на недели
        for i in range(0, 42, 7):
            calendar_weeks.append(calendar_days[i:i+7])
    
    # === Списки для фильтров ===
    groups = StudentGroup.active().order_by(StudentGroup.name).all()
    teachers = Teacher.query.order_by(Teacher.name).all()
    
    return render_template('dispatcher/admin_timetable.html',
                          entries=entries,
                          groups=groups,
                          teachers=teachers,
                          filters={'group_id': group_id, 'teacher_id': teacher_id, 
                                  'day': day, 'week': week},
                          view=view,
                          calendar_weeks=calendar_weeks,
                          current_month=current_month,
                          current_year=current_year,
                          current_month_name=month_names[current_month],
                          prev_month=prev_month,
                          next_month=next_month,
                          prev_year=prev_year,
                          next_year=next_year)


# ── Одно занятие: добавить, изменить, удалить (3.7.5) ─────────────────────────
# После сохранения возвращаемся туда, откуда пришли (обычно — неделя группы в «Расписании»).

def _tt_back(e=None):
    from utils import tt_edit as TE
    nxt = TE.safe_next(request.values.get('next'))
    if nxt:
        return nxt
    if e is not None and e.group_id:
        return url_for('schedule.week', g=e.group_id, d=e.lesson_date) if e.lesson_date else url_for('schedule.week', g=e.group_id)
    return url_for('schedule.week')


def _tt_render(entry, v, conflicts=None, errors=None, status=200):
    from utils import tt_edit as TE
    from utils import schedule as S
    times = S.lesson_times()
    busy_rooms = {}
    if v.get('lesson_number') and (v.get('lesson_date') or v.get('day_of_week')):
        _, busy_rooms = TE.check(v, entry.id if entry else None)
    return render_template('dispatcher/admin_timetable_form.html', entry=entry, v=v, is_create=entry is None,
                           groups=StudentGroup.active().order_by(StudentGroup.name).all(),
                           teachers=Teacher.query.order_by(Teacher.name).all(),
                           subjects=Subject.query.order_by(Subject.title).all(),
                           auditoriums=sorted(Auditorium.query.all(), key=lambda a: S._natural(a.number)),
                           class_types=ClassType.query.order_by(ClassType.name).all(),
                           times=times, pairs=sorted(set(times) | set(range(1, 7))), busy_rooms=busy_rooms,
                           conflicts=conflicts or [], errors=errors or [], back=_tt_back(entry),
                           nxt=TE.safe_next(request.values.get('next')) or '',
                           from_mmis=bool(entry and TE.from_mmis(entry.id)), describe=TE.describe, S=S), status


def _tt_save(entry):
    """Общая обработка формы: проверка, конфликты (можно сохранить всё равно), запись, журнал, возврат."""
    from utils import tt_edit as TE
    v = TE.from_form(request.form)
    miss = TE.missing(v)
    if miss:
        return _tt_render(entry, v, errors=['Заполните: ' + ', '.join(miss)], status=400)
    conflicts, _ = TE.check(v, entry.id if entry else None)
    if conflicts and request.form.get('force') != '1':
        return _tt_render(entry, v, conflicts=conflicts, status=409)
    created = entry is None
    if created:
        entry = TimetableEntry(created_by=session['user_id'])
        db.session.add(entry)
    before = TE.describe(entry) if not created else ''
    TE.apply(entry, v)
    db.session.flush()
    after = TE.describe(entry)
    db.session.add(SystemLog(user_id=session['user_id'], action='create_timetable_admin' if created else 'edit_timetable_admin',
                             resource_type='timetable', resource_id=entry.id, ip_address=request.remote_addr,
                             details=(f'Добавлено занятие #{entry.id}: {after}' if created else
                                      f'Изменено занятие #{entry.id}: {before}' + (f' → {after}' if after != before else ''))
                                     + (' (несмотря на конфликт)' if conflicts else '')))
    db.session.commit()
    g = entry.group.name if entry.group else ''
    flash(f'{"Занятие добавлено" if created else "Изменения сохранены"}: {g}, {after}'
          + ('. Конфликт оставлен — он виден в расписании' if conflicts else ''), 'warning' if conflicts else 'success')
    return redirect(_tt_back(entry))


@dispatcher_bp.route('/admin/timetable/create', methods=['GET', 'POST'])
@login_required
@dispatcher_required
def admin_timetable_create():
    """Новое занятие: разовое (на дату) или повторяющееся. Дату, пару и группу можно передать в адресе."""
    from utils import tt_edit as TE
    if request.method == 'POST':
        return _tt_save(None)
    d = TE.parse_date(request.args.get('date'))
    v = TE.from_form({'is_recurring': '' if d or not request.args.get('day') else 'on',
                      'lesson_date': request.args.get('date'), 'day_of_week': request.args.get('day'),
                      'lesson_number': request.args.get('pair'), 'group_id': request.args.get('g'),
                      'teacher_id': request.args.get('t'), 'auditorium_id': request.args.get('r')})
    if not d and not request.args.get('day'):
        v['lesson_date'] = date.today(); v['day_of_week'] = date.today().isoweekday()
    return _tt_render(None, v)


@dispatcher_bp.route('/admin/timetable/<int:id>/edit', methods=['GET', 'POST'])
@login_required
@dispatcher_required
def admin_timetable_edit(id):
    """Изменить занятие. Разовое остаётся разовым, повторяющееся — повторяющимся (если не переключить)."""
    from utils import tt_edit as TE
    entry = TimetableEntry.query.get_or_404(id)
    if request.method == 'POST':
        return _tt_save(entry)
    return _tt_render(entry, TE.from_entry(entry))


@dispatcher_bp.route('/admin/timetable/check')
@login_required
@dispatcher_required
def admin_timetable_check():
    """Проверка «на лету» для формы: конфликты и занятые аудитории в выбранное время."""
    from flask import jsonify
    from utils import tt_edit as TE
    v = TE.from_form(request.args)
    if not v['lesson_number'] or not (v['lesson_date'] or (v['is_recurring'] and v['day_of_week'])):
        return jsonify({'conflicts': [], 'rooms': {}})
    conflicts, rooms = TE.check(v, request.args.get('id', type=int))
    return jsonify({'conflicts': conflicts, 'rooms': {str(k): x for k, x in rooms.items()}})


@dispatcher_bp.route('/admin/timetable/<int:id>/delete', methods=['POST'])
@login_required
@dispatcher_required
def admin_timetable_delete(id):
    """Удалить занятие. Если оно перенесено из ММИС — повторный перенос его не вернёт."""
    from utils import tt_edit as TE
    entry = TimetableEntry.query.get_or_404(id)
    back = _tt_back(entry)
    what = f'{entry.group.name if entry.group else ""}, {TE.describe(entry)}'
    db.session.add(SystemLog(user_id=session['user_id'], action='delete_timetable_admin', resource_type='timetable',
                             resource_id=id, details=f'Удалено занятие #{id}: {what}', ip_address=request.remote_addr))
    try:
        from models import ScheduleGen
        ScheduleGen.query.filter_by(entry_id=id).delete()
    except Exception:
        pass
    TE.forget_import(id)
    db.session.delete(entry)
    db.session.commit()
    flash(f'Занятие удалено: {what}', 'success')
    return redirect(back)


@dispatcher_bp.route('/admin/timetable/bulk-delete', methods=['POST'])
@login_required
@dispatcher_required
def admin_timetable_bulk_delete():
    """Массовое удаление записей"""
    entry_ids = request.form.getlist('entry_ids')
    
    if not entry_ids:
        flash('Не выбрано ни одной записи для удаления', 'warning')
        return redirect(url_for('dispatcher.admin_timetable'))
    
    deleted_count = 0
    for entry_id in entry_ids:
        entry = TimetableEntry.query.get(int(entry_id))
        if entry:
            db.session.delete(entry)
            deleted_count += 1
    
    # Логирование
    log = SystemLog(
        user_id=session['user_id'],
        action='bulk_delete_timetable',
        details=f'Удалено {deleted_count} записей расписания',
        ip_address=request.remote_addr
    )
    db.session.add(log)
    db.session.commit()
    
    flash(f'Удалено {deleted_count} записей!', 'success')
    return redirect(url_for('dispatcher.admin_timetable'))