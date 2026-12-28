"""
Импорт данных из внешних систем:
- Excel (студенты, преподаватели, группы, нагрузка)
- CSV
- 1С (через выгрузку в Excel)
- Сетевой Город (через Excel/CSV)
"""
from flask import Blueprint, render_template, request, redirect, url_for, flash, session, jsonify
from decorators import admin_required, login_required
from extensions import db
from models import (Teacher, Student, StudentGroup, Faculty, Department,
                    Subject, Workload, SystemLog, User, Role)
from datetime import datetime, timezone
import io, os

import_bp = Blueprint('import_data', __name__, url_prefix='/import')

def _norm(s):
    return ' '.join(str(s or '').split()).casefold()


def _find_one(query, attr, value):
    """Точное совпадение без учёта регистра и лишних пробелов.
    Несколько совпадений — ошибка строки, а не случайный выбор."""
    v = _norm(value)
    found = [o for o in query.all() if _norm(getattr(o, attr)) == v]
    if len(found) > 1:
        raise ValueError(f'«{value}» неоднозначно — найдено {len(found)} записей')
    return found[0] if found else None


def log_action(action, details):
    try:
        log = SystemLog(user_id=session.get('user_id'), action=action,
                        details=details, ip_address=request.remote_addr)
        db.session.add(log)
        db.session.commit()
    except Exception:
        pass

def _load_wb(f):
    """3.7.50: книга из загруженного файла — .xlsx как есть, .csv (UTF-8 или Windows-1251, разделитель ; , или табуляция)
    превращается в книгу с одним листом. Старый .xls openpyxl не читает — понятная ошибка вместо трассировки."""
    import openpyxl
    data = f.read()
    name = (getattr(f, 'filename', '') or '').lower()
    if name.endswith('.xls') and not data.startswith(b'PK'):
        raise ValueError('формат .xls не поддерживается — откройте файл в Excel и сохраните как .xlsx')
    if name.endswith('.csv') or (data[:2] != b'PK' and not name.endswith('.xlsx')):
        import csv
        for enc in ('utf-8-sig', 'cp1251'):
            try:
                text = data.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            raise ValueError('не удалось прочитать CSV: сохраните его в кодировке UTF-8')
        try:
            dialect = csv.Sniffer().sniff(text[:4096], delimiters=';,\t')
        except csv.Error:
            class dialect(csv.excel):
                delimiter = ';'
        wb = openpyxl.Workbook()
        ws = wb.active
        for row in csv.reader(io.StringIO(text), dialect):
            ws.append([c.strip() if isinstance(c, str) else c for c in row])
        return wb
    return openpyxl.load_workbook(io.BytesIO(data), data_only=True)


# ─── Шаблоны: колонки и пример строки (пример — под тип учреждения) ────────
def _templates(kind=None):
    if kind is None:
        try:
            from utils.terminology import get_institution_type
            kind = get_institution_type()
        except Exception:
            kind = 'spo'
    v = kind == 'vuz'
    grp, spec = ('ИСТ-21', '09.03.02') if v else ('ИСП-21', '09.02.07')
    fac = 'Факультет информационных технологий' if v else 'Информационные технологии'
    dep = 'Кафедра информационных систем' if v else 'Информационные технологии'
    subj = 'Алгоритмы и структуры данных' if v else 'Основы алгоритмизации и программирования'
    return {
        'groups': {
            'filename': 'шаблон_группы.xlsx',
            'headers': ['Название группы', 'Факультет' if v else 'Отделение', 'Год поступления', 'Направление' if v else 'Специальность'],
            'example': [grp, fac, '2021', spec],
        },
        'teachers': {
            'filename': 'шаблон_преподаватели.xlsx',
            'headers': ['ФИО', 'Email', 'Телефон', 'Кафедра' if v else 'Отделение'],
            'example': ['Петрова Мария Ивановна', 'petrova@example.ru', '+79009876543', dep],
        },
        'students': {
            'filename': 'шаблон_студенты.xlsx',
            'headers': ['ФИО', 'Группа', 'Email', 'Телефон', 'Год поступления', 'Статус'],
            'example': ['Иванов Иван Иванович', grp, 'ivanov@example.ru', '+79001234567', '2021', 'active'],
        },
        'academic_plans': {
            'filename': 'шаблон_учебные_планы.xlsx',
            'headers': ['Название плана', 'Направление' if v else 'Специальность', 'Год', 'Дисциплина', 'Семестр', 'Часы', 'Тип контроля'],
            'example': [f'Учебный план {grp[:3]} 2024', spec, '2024', subj, '1', '72', 'exam'],
        },
        'workload': {
            'filename': 'шаблон_нагрузка.xlsx',
            'headers': ['Преподаватель', 'Дисциплина', 'Группа', 'Часы лекций', 'Часы практик', 'Часы лаб.', 'Семестр'],
            'example': ['Петрова М.И.', subj, grp, '36', '18', '18', '1'],
        },
        'gradesheets': {
            'filename': 'шаблон_ведомости.xlsx',
            'headers': ['Группа', 'Дисциплина', 'Преподаватель', 'Студент', 'Оценка', 'Семестр', 'Уч. год', 'Тип'],
            'example': [grp, subj, 'Петрова М.И.', 'Иванов И.И.', '5', '1', '2024/2025', 'exam'],
        },
    }


def _safe_url(endpoint, **kw):
    try:
        return url_for(endpoint, **kw)
    except Exception:
        return None


def _count(q):
    try:
        return q.count()
    except Exception:
        db.session.rollback()
        return None


# ─── Главная страница импорта ─────────────────────────────────────
@import_bp.route('/')
@login_required
@admin_required
def index():
    """3.7.50: порядок загрузки, что уже есть в системе, последний импорт каждого раздела, другие способы загрузки."""
    from models import AcademicPlan, GradeSheet
    counts = {
        'groups': _count(StudentGroup.query),
        'teachers': _count(Teacher.query),
        'students': _count(Student.query.filter(Student.status == 'active')),
        'academic_plans': _count(AcademicPlan.query),
        'workload': _count(Workload.query),
        'gradesheets': _count(GradeSheet.query),
        'faculties': _count(Faculty.query),
    }
    last = {}
    try:
        rows = (SystemLog.query.filter(SystemLog.action.like('import_%'))
                .order_by(SystemLog.created_at.desc()).limit(200).all())
        for r in rows:
            k = r.action[len('import_'):]
            if k not in last:
                last[k] = {'at': r.created_at, 'details': r.details or '',
                           'who': (r.user.full_name if getattr(r, 'user', None) and getattr(r.user, 'full_name', None) else '')}
    except Exception:
        db.session.rollback()
    try:
        from utils.demo import is_demo
        demo = is_demo()
    except Exception:
        demo = False
    other = [x for x in (
        ('mmis', 'Перенос из ММИС «Деканат»', 'bi-database-down',
         'Всё сразу: структура, люди, планы, оценки. Утилита выгрузки → загрузка архива → пробный перенос с отчётом.',
         _safe_url('mmis.index')),
        ('library', 'Каталог библиотеки', 'bi-book',
         'Подключение к ИРБИС64 или файл выгрузки ISO 2709 — для подбора литературы в РПД и книгообеспеченности.',
         _safe_url('library.settings')),
        ('ktp', 'КТП из Excel', 'bi-file-earmark-spreadsheet',
         'Темы календарно-тематического плана загружаются в самой КТП: «Импорт из Excel» на странице плана.',
         _safe_url('ktp.index')),
        ('backup', 'Восстановление из резервной копии', 'bi-arrow-counterclockwise',
         'Вернуть всю базу из копии, сделанной в Учебном Плане. Текущие данные будут заменены.',
         _safe_url('admin.backup')),
    ) if x[4]]
    return render_template('import/index.html', counts=counts, last=last, cols=_templates(), other=other, demo=demo)

# ─── Шаблоны для скачивания ──────────────────────────────────────
@import_bp.route('/template/<name>')
@login_required
@admin_required
def download_template(name):
    import openpyxl
    from flask import send_file

    templates = _templates()

    if name not in templates:
        flash('Шаблон не найден', 'danger')
        return redirect(url_for('import_data.index'))

    t = templates[name]
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'Данные'

    # Заголовки
    from openpyxl.styles import Font, PatternFill, Alignment
    header_fill = PatternFill(start_color='1A56DB', end_color='1A56DB', fill_type='solid')
    for col, h in enumerate(t['headers'], 1):
        cell = ws.cell(row=1, column=col, value=h)
        cell.font = Font(bold=True, color='FFFFFF')
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal='center')
        ws.column_dimensions[cell.column_letter].width = max(15, len(h) + 5)

    # Пример
    for col, v in enumerate(t['example'], 1):
        ws.cell(row=2, column=col, value=v)

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return send_file(buf, as_attachment=True, download_name=t['filename'],
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')

# ─── Импорт студентов ────────────────────────────────────────────
@import_bp.route('/students', methods=['GET', 'POST'])
@login_required
@admin_required
def import_students():
    if request.method == 'POST':
        f = request.files.get('file')
        if not f:
            flash('Файл не выбран', 'warning')
            return redirect(request.url)

        mode = request.form.get('mode', 'skip')  # skip / update / replace
        results = {'added': 0, 'updated': 0, 'skipped': 0, 'errors': []}

        try:
            import openpyxl
            wb = _load_wb(f)
            ws = wb.active
            rows = list(ws.iter_rows(min_row=2, values_only=True))

            for row_num, row in enumerate(rows, 2):
                if not row or not row[0]:
                    continue
                try:
                    full_name = str(row[0]).strip() if row[0] else None
                    group_name = str(row[1]).strip() if len(row) > 1 and row[1] else None
                    email = str(row[2]).strip() if len(row) > 2 and row[2] else None
                    phone = str(row[3]).strip() if len(row) > 3 and row[3] else None
                    enroll_year = str(row[4]).strip() if len(row) > 4 and row[4] else str(datetime.now().year)
                    status = str(row[5]).strip() if len(row) > 5 and row[5] else 'active'

                    if not full_name:
                        continue

                    # Находим или создаём группу
                    group = None
                    if group_name:
                        group = StudentGroup.query.filter_by(name=group_name).first()
                        if not group:
                            group = StudentGroup(name=group_name)
                            db.session.add(group)
                            db.session.flush()

                    # Проверяем существующего студента
                    existing = Student.query.filter_by(full_name=full_name).first()
                    if existing:
                        if mode == 'skip':
                            results['skipped'] += 1
                            continue
                        elif mode == 'update':
                            if email: existing.email = email
                            if phone: existing.phone = phone
                            if group: existing.group_id = group.id
                            existing.status = status
                            results['updated'] += 1
                    else:
                        if not group:
                            results['errors'].append(f'Строка {row_num}: группа не указана для {full_name}')
                            continue
                        student = Student(
                            full_name=full_name, group_id=group.id,
                            email=email, phone=phone,
                            enrollment_year=enroll_year[:4] if enroll_year else str(datetime.now().year),
                            status=status
                        )
                        db.session.add(student)
                        results['added'] += 1

                except Exception as e:
                    results['errors'].append(f'Строка {row_num}: {str(e)}')

            db.session.commit()
            log_action('import_students', f"Импорт: +{results['added']} обновл:{results['updated']} пропуск:{results['skipped']}")
            flash(f"✅ Добавлено: {results['added']}, обновлено: {results['updated']}, пропущено: {results['skipped']}", 'success')
            if results['errors']:
                flash(f"⚠️ Ошибки в {len(results['errors'])} строках: {'; '.join(results['errors'][:3])}", 'warning')

        except Exception as e:
            db.session.rollback()
            flash(f'❌ Ошибка обработки файла: {str(e)}', 'danger')

        return redirect(url_for('import_data.index'))

    groups = StudentGroup.active().order_by(StudentGroup.name).all()
    return render_template('import/students.html', groups=groups)

# ─── Импорт преподавателей ───────────────────────────────────────
@import_bp.route('/teachers', methods=['GET', 'POST'])
@login_required
@admin_required
def import_teachers():
    if request.method == 'POST':
        f = request.files.get('file')
        if not f:
            flash('Файл не выбран', 'warning')
            return redirect(request.url)

        mode = request.form.get('mode', 'skip')
        results = {'added': 0, 'updated': 0, 'skipped': 0, 'errors': []}

        try:
            import openpyxl
            wb = _load_wb(f)
            ws = wb.active

            for row_num, row in enumerate(ws.iter_rows(min_row=2, values_only=True), 2):
                if not row or not row[0]:
                    continue
                try:
                    name = str(row[0]).strip()
                    email = str(row[1]).strip() if len(row) > 1 and row[1] else None
                    phone = str(row[2]).strip() if len(row) > 2 and row[2] else None
                    dept_name = str(row[3]).strip() if len(row) > 3 and row[3] else None

                    if not name:
                        continue

                    # Кафедра/отделение
                    dept = None
                    if dept_name:
                        dept = _find_one(Department.query, 'name', dept_name)
                        if not dept:
                            dept = Department(name=dept_name)
                            db.session.add(dept)
                            db.session.flush()

                    existing = Teacher.query.filter_by(name=name).first()
                    if existing:
                        if mode == 'skip':
                            results['skipped'] += 1
                            continue
                        elif mode == 'update':
                            if email: existing.email = email
                            if phone: existing.phone = phone
                            if dept: existing.department_id = dept.id
                            results['updated'] += 1
                    else:
                        teacher = Teacher(
                            name=name, email=email, phone=phone,
                            department_id=dept.id if dept else None
                        )
                        db.session.add(teacher)
                        results['added'] += 1

                except Exception as e:
                    results['errors'].append(f'Строка {row_num}: {str(e)}')

            db.session.commit()
            log_action('import_teachers', f"+{results['added']} обновл:{results['updated']}")
            flash(f"✅ Добавлено: {results['added']}, обновлено: {results['updated']}, пропущено: {results['skipped']}", 'success')
            if results['errors']:
                flash(f"⚠️ Ошибки: {'; '.join(results['errors'][:3])}", 'warning')

        except Exception as e:
            db.session.rollback()
            flash(f'❌ Ошибка: {str(e)}', 'danger')

        return redirect(url_for('import_data.index'))

    return render_template('import/teachers.html')

# ─── Импорт групп ────────────────────────────────────────────────
@import_bp.route('/groups', methods=['GET', 'POST'])
@login_required
@admin_required
def import_groups():
    if request.method == 'POST':
        f = request.files.get('file')
        if not f:
            flash('Файл не выбран', 'warning')
            return redirect(request.url)

        mode = request.form.get('mode', 'skip')
        results = {'added': 0, 'updated': 0, 'skipped': 0, 'errors': []}

        try:
            import openpyxl
            wb = _load_wb(f)
            ws = wb.active

            for row_num, row in enumerate(ws.iter_rows(min_row=2, values_only=True), 2):
                if not row or not row[0]:
                    continue
                try:
                    name = str(row[0]).strip()
                    faculty_name = str(row[1]).strip() if len(row) > 1 and row[1] else None
                    enroll_year = str(row[2]).strip() if len(row) > 2 and row[2] else str(datetime.now().year)
                    specialty = str(row[3]).strip() if len(row) > 3 and row[3] else None

                    if not name:
                        continue

                    # Факультет/отделение
                    faculty = None
                    if faculty_name:
                        faculty = _find_one(Faculty.query, 'name', faculty_name)
                        if not faculty:
                            faculty = Faculty(name=faculty_name)
                            db.session.add(faculty)
                            db.session.flush()

                    existing = StudentGroup.query.filter_by(name=name).first()
                    if existing:
                        if mode == 'skip':
                            results['skipped'] += 1
                            continue
                        elif mode == 'update':
                            if faculty: existing.faculty_id = faculty.id
                            if specialty: existing.specialty = specialty
                            results['updated'] += 1
                    else:
                        group = StudentGroup(
                            name=name,
                            faculty_id=faculty.id if faculty else None,
                            specialty=specialty
                        )
                        db.session.add(group)
                        results['added'] += 1

                except Exception as e:
                    results['errors'].append(f'Строка {row_num}: {str(e)}')

            db.session.commit()
            log_action('import_groups', f"+{results['added']}")
            flash(f"✅ Добавлено: {results['added']}, обновлено: {results['updated']}, пропущено: {results['skipped']}", 'success')

        except Exception as e:
            db.session.rollback()
            flash(f'❌ Ошибка: {str(e)}', 'danger')

        return redirect(url_for('import_data.index'))

    return render_template('import/groups.html')

# ─── Предпросмотр файла (AJAX) ───────────────────────────────────
@import_bp.route('/preview', methods=['POST'])
@login_required
@admin_required
def preview():
    f = request.files.get('file')
    if not f:
        return jsonify({'error': 'Файл не выбран'}), 400
    try:
        import openpyxl
        wb = _load_wb(f)
        ws = wb.active
        rows = []
        for i, row in enumerate(ws.iter_rows(values_only=True)):
            if i > 10: break
            rows.append([str(c) if c is not None else '' for c in row])
        return jsonify({'headers': rows[0] if rows else [], 'rows': rows[1:], 'total': ws.max_row - 1})
    except Exception as e:
        return jsonify({'error': str(e)}), 400

# ─── Импорт нагрузки ─────────────────────────────────────────────
@import_bp.route('/workload', methods=['GET', 'POST'])
@login_required
@admin_required
def import_workload():
    if request.method == 'POST':
        f = request.files.get('file')
        if not f:
            flash('Файл не выбран', 'warning')
            return redirect(request.url)

        results = {'added': 0, 'updated': 0, 'skipped': 0, 'errors': []}

        try:
            import openpyxl
            wb = _load_wb(f)
            ws = wb.active

            for row_num, row in enumerate(ws.iter_rows(min_row=2, values_only=True), 2):
                if not row or not row[0]:
                    continue
                try:
                    teacher_name = str(row[0]).strip() if row[0] else None
                    subject_name = str(row[1]).strip() if len(row) > 1 and row[1] else None
                    group_name   = str(row[2]).strip() if len(row) > 2 and row[2] else None
                    lec_hours    = int(row[3]) if len(row) > 3 and row[3] else 0
                    prac_hours   = int(row[4]) if len(row) > 4 and row[4] else 0
                    lab_hours    = int(row[5]) if len(row) > 5 and row[5] else 0
                    semester     = str(row[6]).strip() if len(row) > 6 and row[6] else '1'

                    if not teacher_name or not subject_name:
                        continue

                    # Находим/создаём преподавателя
                    teacher = _find_one(Teacher.query, 'name', teacher_name)
                    if not teacher:
                        teacher = Teacher(name=teacher_name)
                        db.session.add(teacher)
                        db.session.flush()

                    # Находим/создаём предмет
                    subject = _find_one(Subject.query, 'title', subject_name)
                    if not subject:
                        subject = Subject(title=subject_name)
                        db.session.add(subject)
                        db.session.flush()

                    # Находим группу
                    group = None
                    if group_name:
                        group = _find_one(StudentGroup.query, 'name', group_name)

                    # 3.7.50: повторная загрузка обновляет часы, а не дублирует строку
                    same = Workload.query.filter_by(subject_id=subject.id, teacher_id=teacher.id,
                                                    group_id=group.id if group else None, semester=semester).first()
                    if same:
                        same.auditory_hours = lec_hours + prac_hours + lab_hours
                        same.hours_per_group = prac_hours + lab_hours
                        same.total_hours = lec_hours + prac_hours + lab_hours
                        results['updated'] += 1
                        continue

                    workload = Workload(
                        subject_id=subject.id,
                        teacher_id=teacher.id,
                        group_id=group.id if group else None,
                        auditory_hours=lec_hours + prac_hours + lab_hours,
                        hours_per_group=prac_hours + lab_hours,
                        total_hours=lec_hours + prac_hours + lab_hours,
                        semester=semester,
                        created_by=session.get('user_id'),
                    )
                    db.session.add(workload)
                    results['added'] += 1

                except Exception as e:
                    results['errors'].append(f'Строка {row_num}: {str(e)}')

            db.session.commit()
            log_action('import_workload', f"+{results['added']} обновл:{results['updated']}")
            flash(f"✅ Добавлено записей нагрузки: {results['added']}, обновлено: {results['updated']}", 'success')
            if results['errors']:
                flash(f"⚠️ Ошибки: {'; '.join(results['errors'][:3])}", 'warning')

        except Exception as e:
            db.session.rollback()
            flash(f'❌ Ошибка: {str(e)}', 'danger')

        return redirect(url_for('import_data.index'))

    teachers = Teacher.query.order_by(Teacher.name).all()
    return render_template('import/workload.html', teachers=teachers)

# ─── Импорт учебных планов ───────────────────────────────────────
@import_bp.route('/academic_plans', methods=['GET', 'POST'])
@login_required
@admin_required
def import_academic_plans():
    if request.method == 'POST':
        f = request.files.get('file')
        if not f:
            flash('Файл не выбран', 'warning')
            return redirect(request.url)

        results = {'added': 0, 'updated': 0, 'errors': []}

        try:
            import openpyxl
            from models import AcademicPlan, PlanSubject
            wb = _load_wb(f)
            ws = wb.active

            # Группируем по плану (первые 2 колонки — план и специальность)
            current_plan = None

            for row_num, row in enumerate(ws.iter_rows(min_row=2, values_only=True), 2):
                if not row or not row[0]:
                    continue
                try:
                    plan_name    = str(row[0]).strip() if row[0] else None
                    specialty    = str(row[1]).strip() if len(row) > 1 and row[1] else None
                    year         = str(row[2]).strip() if len(row) > 2 and row[2] else str(datetime.now().year)
                    subject_name = str(row[3]).strip() if len(row) > 3 and row[3] else None
                    semester     = str(row[4]).strip() if len(row) > 4 and row[4] else '1'
                    hours        = int(row[5]) if len(row) > 5 and row[5] else 0
                    exam_type    = str(row[6]).strip() if len(row) > 6 and row[6] else 'exam'

                    if not plan_name:
                        continue

                    # Находим или создаём план
                    plan = AcademicPlan.query.filter_by(name=plan_name, year=year[:4]).first()
                    if not plan:
                        plan = AcademicPlan(name=plan_name, specialty=specialty,
                                           year=year[:4], total_hours=0)
                        db.session.add(plan)
                        db.session.flush()
                        results['added'] += 1
                    else:
                        results['updated'] += 1

                    # Добавляем предмет в план
                    if subject_name:
                        subject = _find_one(Subject.query, 'title', subject_name)
                        if not subject:
                            subject = Subject(title=subject_name)
                            db.session.add(subject)
                            db.session.flush()

                        # Проверяем дубль
                        existing_ps = PlanSubject.query.filter_by(
                            plan_id=plan.id, subject_id=subject.id, semester=semester
                        ).first()
                        if not existing_ps:
                            ps = PlanSubject(plan_id=plan.id, subject_id=subject.id,
                                            semester=semester, hours=hours, exam_type=exam_type)
                            db.session.add(ps)

                except Exception as e:
                    results['errors'].append(f'Строка {row_num}: {str(e)}')

            db.session.commit()
            log_action('import_academic_plans', f"+{results['added']} планов")
            flash(f"✅ Добавлено планов: {results['added']}, обновлено: {results['updated']}", 'success')
            if results['errors']:
                flash(f"⚠️ Ошибки: {'; '.join(results['errors'][:3])}", 'warning')

        except Exception as e:
            db.session.rollback()
            flash(f'❌ Ошибка: {str(e)}', 'danger')

        return redirect(url_for('import_data.index'))

    return render_template('import/academic_plans.html')


# ─── Импорт ведомостей (оценок) ──────────────────────────────────
@import_bp.route('/gradesheets', methods=['GET', 'POST'])
@login_required
@admin_required
def import_gradesheets():
    if request.method == 'POST':
        f = request.files.get('file')
        if not f:
            flash('Файл не выбран', 'warning')
            return redirect(request.url)

        results = {'added': 0, 'grades': 0, 'errors': []}

        try:
            import openpyxl
            from models import GradeSheet, Grade
            wb = _load_wb(f)
            ws = wb.active

            for row_num, row in enumerate(ws.iter_rows(min_row=2, values_only=True), 2):
                if not row or not row[0]:
                    continue
                try:
                    group_name    = str(row[0]).strip() if row[0] else None
                    subject_name  = str(row[1]).strip() if len(row) > 1 and row[1] else None
                    teacher_name  = str(row[2]).strip() if len(row) > 2 and row[2] else None
                    student_name  = str(row[3]).strip() if len(row) > 3 and row[3] else None
                    grade_value   = str(row[4]).strip() if len(row) > 4 and row[4] else None
                    semester      = str(row[5]).strip() if len(row) > 5 and row[5] else '1'
                    acad_year     = str(row[6]).strip() if len(row) > 6 and row[6] else '2024/2025'
                    exam_type     = str(row[7]).strip() if len(row) > 7 and row[7] else 'exam'

                    if not group_name or not subject_name:
                        continue

                    # Находим группу
                    group = StudentGroup.query.filter_by(name=group_name).first()
                    if not group:
                        results['errors'].append(f'Строка {row_num}: группа {group_name} не найдена')
                        continue

                    # Находим предмет
                    subject = _find_one(Subject.query, 'title', subject_name)
                    if not subject:
                        subject = Subject(title=subject_name)
                        db.session.add(subject)
                        db.session.flush()

                    # Находим преподавателя
                    teacher = None
                    if teacher_name:
                        teacher = _find_one(Teacher.query, 'name', teacher_name)
                        if not teacher:
                            teacher = Teacher(name=teacher_name)
                            db.session.add(teacher)
                            db.session.flush()

                    if not teacher:
                        results['errors'].append(f'Строка {row_num}: преподаватель не указан')
                        continue

                    # Находим или создаём ведомость
                    sheet = GradeSheet.query.filter_by(
                        group_id=group.id, subject_id=subject.id,
                        teacher_id=teacher.id, semester=semester
                    ).first()
                    if not sheet:
                        sheet = GradeSheet(
                            name=f'{subject_name} — {group_name} — {semester} сем.',
                            group_id=group.id, subject_id=subject.id,
                            teacher_id=teacher.id, semester=semester,
                            academic_year=acad_year, exam_type=exam_type,
                            status='signed'
                        )
                        db.session.add(sheet)
                        db.session.flush()
                        results['added'] += 1

                    # Добавляем оценку студенту
                    if student_name and grade_value:
                        student = _find_one(Student.query.filter(Student.group_id == group.id),
                                            'full_name', student_name)
                        if not student:
                            results['errors'].append(f'Строка {row_num}: «{student_name}» не найден в группе {group_name}')
                        if student:
                            existing_grade = Grade.query.filter_by(
                                grade_sheet_id=sheet.id, student_id=student.id
                            ).first()
                            if not existing_grade:
                                grade = Grade(
                                    grade_sheet_id=sheet.id,
                                    student_id=student.id,
                                    teacher_id=teacher.id,
                                    value=grade_value,
                                )
                                db.session.add(grade)
                                results['grades'] += 1

                except Exception as e:
                    results['errors'].append(f'Строка {row_num}: {str(e)}')

            db.session.commit()
            log_action('import_gradesheets', f"+{results['added']} ведомостей, {results['grades']} оценок")
            flash(f"✅ Ведомостей: {results['added']}, оценок: {results['grades']}", 'success')
            if results['errors']:
                flash(f"⚠️ Ошибки: {'; '.join(results['errors'][:3])}", 'warning')

        except Exception as e:
            db.session.rollback()
            flash(f'❌ Ошибка: {str(e)}', 'danger')

        return redirect(url_for('import_data.index'))

    return render_template('import/gradesheets.html')
