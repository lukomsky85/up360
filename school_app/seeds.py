"""
seeds.py — Инициализация базы данных

При первом запуске:
  - ВСЕГДА: системные настройки, роли, права, время пар, admin-пользователь
  - ТОЛЬКО если DEMO_DATA=true в .env: факультеты, кафедры, преподаватели, студенты и т.д.
"""
from flask import current_app
from extensions import db
from datetime import datetime, timezone
from models import (
    User, SystemSetting, ClassType, Teacher, Subject, Student, StudentGroup,
    Notification, Grade, GradeSheet, Workload, AcademicPlan, PlanSubject,
    Faculty, Department, Permission, Role, RolePermission, LessonTime
)
import os


def _safe_count(model):
    try:
        return model.query.count()
    except Exception:
        return 0


def _safe_query(model, **filters):
    try:
        return model.query.filter_by(**filters).first()
    except Exception:
        return None


def _is_demo():
    """Проверяет нужно ли создавать демо-данные."""
    val = os.environ.get('DEMO_DATA', 'false').lower().strip()
    if val in ('true', '1', 'yes'):
        return True
    try:
        s = SystemSetting.query.filter_by(key='demo_data').first()
        return s and s.value == 'true'
    except Exception:
        return False



PERM_DESCRIPTIONS = {
    # users
    'view_users':           'Просмотр пользователей',
    'create_user':          'Создание пользователя',
    'edit_user':            'Редактирование пользователя',
    'delete_user':          'Удаление пользователя',
    # teachers
    'view_teachers':        'Просмотр преподавателей',
    'create_teacher':       'Добавление преподавателя',
    'edit_teacher':         'Редактирование преподавателя',
    'delete_teacher':       'Удаление преподавателя',
    # students
    'view_students':        'Просмотр студентов',
    'create_student':       'Добавление студента',
    'edit_student':         'Редактирование студента',
    'delete_student':       'Удаление студента',
    # groups
    'view_groups':          'Просмотр групп',
    'create_group':         'Создание группы',
    'edit_group':           'Редактирование группы',
    'delete_group':         'Удаление группы',
    # subjects
    'view_subjects':        'Просмотр дисциплин',
    'create_subject':       'Создание дисциплины',
    'edit_subject':         'Редактирование дисциплины',
    'delete_subject':       'Удаление дисциплины',
    # workload
    'view_workload':        'Просмотр нагрузки',
    'create_workload':      'Создание нагрузки',
    'edit_workload':        'Редактирование нагрузки',
    'delete_workload':      'Удаление нагрузки',
    # plans
    'view_plans':           'Просмотр учебных планов',
    'create_plan':          'Создание учебного плана',
    'edit_plan':            'Редактирование учебного плана',
    'delete_plan':          'Удаление учебного плана',
    # gradesheets
    'view_gradesheets':     'Просмотр ведомостей',
    'create_gradesheet':    'Создание ведомости',
    'edit_gradesheet':      'Редактирование ведомости',
    'delete_gradesheet':    'Удаление ведомости',
    'sign_gradesheet':      'Подпись ведомости',
    # grades
    'view_grades':          'Просмотр оценок',
    'create_grade':         'Выставление оценки',
    'edit_grade':           'Редактирование оценки',
    'delete_grade':         'Удаление оценки',
    # reports
    'view_reports':         'Просмотр отчётов',
    'export_reports':       'Экспорт отчётов',
    # settings
    'view_settings':        'Просмотр настроек',
    'edit_settings':        'Изменение настроек',
    # logs
    'view_logs':            'Просмотр журнала событий',
    # backups
    'create_backup':        'Создание резервной копии',
    'restore_backup':       'Восстановление из резервной копии',
    # faculties
    'view_faculties':       'Просмотр факультетов',
    'create_faculty':       'Создание факультета',
    'edit_faculty':         'Редактирование факультета',
    'delete_faculty':       'Удаление факультета',
    # departments
    'view_departments':     'Просмотр кафедр',
    'create_department':    'Создание кафедры',
    'edit_department':      'Редактирование кафедры',
    'delete_department':    'Удаление кафедры',
    # orders
    'view_orders':          'Просмотр приказов',
    'create_order':         'Создание приказа',
    'edit_order':           'Редактирование приказа',
    'delete_order':         'Удаление приказа',
    'sign_order':           'Подпись приказа',
    # schedule
    'view_schedule':        'Просмотр расписания',
    'create_schedule':      'Создание расписания',
    'edit_schedule':        'Редактирование расписания',
    'delete_schedule':      'Удаление расписания',
    'view_auditoriums':     'Просмотр аудиторий',
    'create_auditorium':    'Добавление аудитории',
    'edit_auditorium':      'Редактирование аудитории',
    'delete_auditorium':    'Удаление аудитории',
    # timetable
    'view_timetable':       'Просмотр учебного плана занятий',
    'create_timetable':     'Создание учебного плана занятий',
    'edit_timetable':       'Редактирование учебного плана занятий',
    'export_timetable':     'Экспорт учебного плана занятий',
}

def seed_database():
    """
    Инициализация БД. Идемпотентна — проверяет наличие данных.

    Production: только необходимый минимум (роли, права, admin, время пар).
    Demo (DEMO_DATA=true): + факультеты, кафедры, преподаватели, студенты.
    """
    app = current_app._get_current_object() if current_app else None

    try:
        if _safe_count(SystemSetting) > 0:
            print("✅ База данных уже существует, пропускаем инициализацию.")
            return

        print("🌱 Инициализация базы данных...")
        demo = _is_demo()

        # ── Системные настройки ───────────────────────────────────────────────
        settings = [
            SystemSetting(key='system_name',    value='Учебный План 360°',
                          description='Название системы'),
            SystemSetting(key='academic_year',  value='2024-2025',
                          description='Текущий учебный год'),
            SystemSetting(key='semester',       value='Осень',
                          description='Текущий семестр'),
            SystemSetting(key='max_hours',      value='30',
                          description='Максимальная нагрузка в неделю'),
            SystemSetting(key='smtp_enabled',   value='false',   category='email'),
            SystemSetting(key='smtp_server',    value='',        category='email'),
            SystemSetting(key='smtp_port',      value='587',     category='email'),
            SystemSetting(key='smtp_use_tls',   value='true',    category='email'),
            SystemSetting(key='smtp_username',  value='',        category='email'),
            SystemSetting(key='smtp_password',  value='',        category='email'),
            SystemSetting(key='smtp_sender',    value='',        category='email'),
            SystemSetting(key='smtp_sender_name', value='Учебный План 360°', category='email'),
            SystemSetting(key='remote_feedback_enabled',   value='false', category='feedback'),
            SystemSetting(key='remote_feedback_api_url',   value='',      category='feedback'),
            SystemSetting(key='remote_feedback_api_key',   value='',      category='feedback'),
            SystemSetting(key='remote_feedback_mode',      value='sync',  category='feedback'),
            SystemSetting(key='remote_feedback_timeout',   value='30',    category='feedback'),
        ]
        db.session.add_all(settings)
        db.session.commit()
        print("⚙️  Системные настройки созданы")

        # ── Права доступа ─────────────────────────────────────────────────────
        if _safe_count(Permission) == 0:
            permissions = []
            for cat, perms in {
                'users':       ['view_users','create_user','edit_user','delete_user'],
                'teachers':    ['view_teachers','create_teacher','edit_teacher','delete_teacher'],
                'students':    ['view_students','create_student','edit_student','delete_student'],
                'groups':      ['view_groups','create_group','edit_group','delete_group'],
                'subjects':    ['view_subjects','create_subject','edit_subject','delete_subject'],
                'workload':    ['view_workload','create_workload','edit_workload','delete_workload'],
                'plans':       ['view_plans','create_plan','edit_plan','delete_plan'],
                'gradesheets': ['view_gradesheets','create_gradesheet','edit_gradesheet',
                                'delete_gradesheet','sign_gradesheet'],
                'grades':      ['view_grades','create_grade','edit_grade','delete_grade'],
                'reports':     ['view_reports','export_reports'],
                'settings':    ['view_settings','edit_settings'],
                'logs':        ['view_logs'],
                'backups':     ['create_backup','restore_backup'],
                'faculties':   ['view_faculties','create_faculty','edit_faculty','delete_faculty'],
                'departments': ['view_departments','create_department','edit_department','delete_department'],
                'orders':      ['view_orders','create_order','edit_order','delete_order','sign_order'],
                'schedule':    ['view_schedule','create_schedule','edit_schedule','delete_schedule',
                                'view_auditoriums','create_auditorium','edit_auditorium','delete_auditorium'],
                'timetable':   ['view_timetable','create_timetable','edit_timetable','export_timetable'],
            }.items():
                for perm in perms:
                    permissions.append(Permission(name=perm, category=cat,
                                                  description=PERM_DESCRIPTIONS.get(perm, perm.replace('_',' ').capitalize())))
            db.session.add_all(permissions)
            db.session.flush()
            print(f"🔐 Создано {len(permissions)} прав доступа")

        # ── Роли ──────────────────────────────────────────────────────────────
        all_perms = [p.name for p in Permission.query.all()]
        roles_data = {
            'admin':          {'desc': 'Администратор',       'default': False, 'perms': all_perms},
            'methodist':      {'desc': 'Методист',            'default': False, 'perms': [
                'view_teachers','create_teacher','edit_teacher','delete_teacher',
                'view_subjects','create_subject','edit_subject','delete_subject',
                'view_workload','create_workload','edit_workload','delete_workload',
                'view_plans','create_plan','edit_plan','delete_plan',
                'view_groups','create_group','edit_group',
                'view_students','create_student','edit_student',
                'view_gradesheets','view_grades','view_reports','export_reports',
                'view_faculties','create_faculty','edit_faculty',
                'view_departments','create_department','edit_department',
            ]},
            'dean':           {'desc': 'Деканат',             'default': False, 'perms': [
                'view_students','create_student','edit_student','delete_student',
                'view_groups','create_group','edit_group','delete_group',
                'view_gradesheets','create_gradesheet','edit_gradesheet',
                'delete_gradesheet','sign_gradesheet',
                'view_grades','create_grade','edit_grade','delete_grade',
                'view_reports','export_reports','view_teachers','view_subjects',
                'view_orders','create_order','sign_order',
            ]},
            'teacher':        {'desc': 'Преподаватель',       'default': True,  'perms': [
                'view_teachers','view_subjects','view_workload',
                'view_gradesheets','create_gradesheet','edit_gradesheet',
                'view_grades','create_grade','edit_grade',
                'view_students','view_groups',
            ]},
            'dispatcher':     {'desc': 'Диспетчер',           'default': False, 'perms': [
                'view_schedule','create_schedule','edit_schedule','delete_schedule',
                'view_auditoriums','create_auditorium','edit_auditorium','delete_auditorium',
                'view_timetable','create_timetable','edit_timetable','export_timetable',
                'view_teachers','view_students','view_groups','view_subjects',
                'view_faculties','view_departments',
            ]},
            'department_head':{'desc': 'Заведующий кафедрой', 'default': False, 'perms': [
                'view_teachers','view_subjects','view_workload',
                'view_gradesheets','view_grades',
                'view_students','view_groups',
                'view_reports','export_reports',
                'view_departments','edit_department','view_faculties',
            ]},
        }
        for role_name, rd in roles_data.items():
            role = _safe_query(Role, name=role_name)
            if not role:
                role = Role(name=role_name, description=rd['desc'], is_default=rd['default'])
                db.session.add(role)
                db.session.flush()
            for perm_name in rd['perms']:
                perm = _safe_query(Permission, name=perm_name)
                if perm:
                    db.session.add(RolePermission(role_id=role.id, permission_id=perm.id))
        db.session.commit()
        print(f"👥 Создано {len(roles_data)} ролей")

        # ── Время пар ─────────────────────────────────────────────────────────
        if _safe_count(LessonTime) == 0:
            for n, (s, e) in enumerate([
                ('09:00','10:30'), ('10:40','12:10'), ('12:20','13:50'),
                ('14:10','15:40'), ('15:50','17:20'), ('17:30','19:00'),
            ], 1):
                db.session.add(LessonTime(lesson_number=n, start_time=s, end_time=e,
                                          break_duration=10 if n != 3 else 20))
            db.session.commit()
            print("⏰ Время пар создано")

        # ── Виды занятий ──────────────────────────────────────────────────────
        if _safe_count(ClassType) == 0:
            for name, code, icon in [
                ('Лекция','Л','📖'), ('Практическое занятие','ПЗ','✏️'),
                ('Лабораторная работа','ЛР','🔬'), ('Семинар','С','💬'),
                ('Консультация','К','❓'), ('Экзамен','Э','📝'),
                ('Зачет','З','✅'), ('Курсовая работа','КР','📄'),
            ]:
                db.session.add(ClassType(name=name, code=code, icon=icon))
            db.session.commit()
            print("📋 Виды занятий созданы")

        # ── Пользователь admin ────────────────────────────────────────────────
        if _safe_count(User) == 0:
            admin_role = _safe_query(Role, name='admin')
            admin_pass = os.environ.get('ADMIN_PASSWORD', '').strip()
            if not admin_pass:
                import secrets as _secrets
                from config import INSTANCE_DIR as _IDIR
                admin_pass = _secrets.token_urlsafe(12)
                _pf = os.path.join(_IDIR, 'initial_admin_password.txt')
                try:
                    _fd = os.open(_pf, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                    with os.fdopen(_fd, 'w') as _f:
                        _f.write(f'admin / {admin_pass}\n')
                except Exception:
                    pass
                print(f"🔑 Пароль администратора сгенерирован: {admin_pass}")
                print(f"   (сохранён в {_pf} — удалите файл после первого входа)")
            admin = User(
                username='admin',
                email=(os.environ.get('ADMIN_EMAIL', '').strip()
                       or os.environ.get('ADMIN_USERNAME', 'admin') + '@school.local'),
                role='admin',
                role_id=admin_role.id if admin_role else None,
                is_active=True,
                is_verified=True,
            )
            admin.set_password(admin_pass)
            db.session.add(admin)
            db.session.commit()
            print(f"👑 Пользователь admin создан")

        # ── Демо-данные (только если DEMO_DATA=true) ──────────────────────────
        if demo:
            print("\n🎭 Создание демо-данных (DEMO_DATA=true)...")
            _seed_demo()
        else:
            print("\n✅ Инициализация завершена.")
            print("   ℹ️  Демо-данные не создаются (установите DEMO_DATA=true для демо-режима)")

    except Exception as e:
        db.session.rollback()
        if app:
            app.logger.error(f'seed_database error: {e}')
        print(f'❌ Ошибка инициализации: {e}')
        raise


def _seed_demo():
    """Создаёт демо-данные для тестирования."""

    # Факультеты
    if _safe_count(Faculty) == 0:
        faculties = [
            Faculty(name='Факультет информационных технологий', short_name='ФИТ'),
            Faculty(name='Инженерно-технический факультет',      short_name='ИТФ'),
            Faculty(name='Экономический факультет',              short_name='ЭФ'),
        ]
        db.session.add_all(faculties)
        db.session.flush()
        print(f"   🏛️  {len(faculties)} факультета")

    # Кафедры
    if _safe_count(Department) == 0:
        fit = _safe_query(Faculty, short_name='ФИТ')
        itf = _safe_query(Faculty, short_name='ИТФ')
        depts = [
            Department(name='Кафедра информатики и ВТ', short_name='КиВТ',
                       faculty_id=fit.id if fit else None, room='301', phone='12-34'),
            Department(name='Кафедра программного обеспечения', short_name='КПО',
                       faculty_id=fit.id if fit else None, room='305', phone='12-35'),
            Department(name='Кафедра математики', short_name='КМ',
                       faculty_id=itf.id if itf else None, room='201', phone='12-21'),
        ]
        db.session.add_all(depts)
        db.session.flush()
        print(f"   🏢 {len(depts)} кафедры")

    # Все роли
    roles = {r.name: r for r in Role.query.all()}
    dept = _safe_query(Department)

    # Доп. пользователи
    for username, role_name, pwd in [
        ('methodist',  'methodist',       'methodist'),
        ('dean',       'dean',            'dean'),
        ('dispatcher', 'dispatcher',      'dispatcher'),
        ('dept_head',  'department_head', 'dept_head'),
    ]:
        if not _safe_query(User, username=username):
            r = roles.get(role_name)
            u = User(username=username, email=f'{username}@school.local',
                     role=role_name, role_id=r.id if r else None,
                     is_active=True, is_verified=True)
            u.set_password(pwd)
            db.session.add(u)
    db.session.flush()

    # Преподаватели
    if _safe_count(Teacher) == 0:
        teachers = []
        for name, email in [
            ('Иванов И.И.', 'ivanov@school.ru'),
            ('Петрова А.С.','petrova@school.ru'),
            ('Сидоров В.К.','sidorov@school.ru'),
        ]:
            t = Teacher(name=name, email=email,
                        department_id=dept.id if dept else None)
            db.session.add(t)
            teachers.append(t)
        db.session.flush()

        # Пользователи-преподаватели
        tr = roles.get('teacher')
        for username, teacher in zip(['ivanov','petrova','sidorov'], teachers):
            u = User(username=username, email=teacher.email,
                     role='teacher', role_id=tr.id if tr else None,
                     teacher_id=teacher.id, is_active=True, is_verified=True)
            u.set_password('teacher123')
            db.session.add(u)
        db.session.flush()
        print(f"   👨‍🏫 3 преподавателя + 3 аккаунта")

    # Предметы
    if _safe_count(Subject) == 0:
        for title in ['Математика','Физика','Информатика','Химия','Биология']:
            db.session.add(Subject(title=title))
        db.session.flush()
        print("   📚 5 предметов")

    # Группы и студенты
    if _safe_count(StudentGroup) == 0:
        fit = _safe_query(Faculty, short_name='ФИТ')
        groups = [
            StudentGroup(name='ИВТ-101', specialty='Информатика', year=1,
                         faculty_id=fit.id if fit else None),
            StudentGroup(name='ИВТ-201', specialty='Информатика', year=2,
                         faculty_id=fit.id if fit else None),
            StudentGroup(name='ПОВ-101', specialty='Программное обеспечение', year=1,
                         faculty_id=fit.id if fit else None),
        ]
        db.session.add_all(groups)
        db.session.flush()

        students_data = [
            ('Студентов А.А.', groups[0].id, '2024'),
            ('Студентова Б.Б.', groups[0].id, '2024'),
            ('Студентов В.В.', groups[0].id, '2024'),
            ('Студентова Г.Г.', groups[1].id, '2023'),
            ('Студентов Д.Д.', groups[1].id, '2023'),
            ('Студентова Е.Е.', groups[2].id, '2024'),
        ]
        for full_name, group_id, year in students_data:
            db.session.add(Student(full_name=full_name, group_id=group_id,
                                   enrollment_year=year))
        db.session.flush()
        print(f"   👥 3 группы, 6 студентов")

    db.session.commit()
    print("\n✅ Демо-данные созданы!")
    print("   Логины для входа:")
    print("   admin / admin  |  methodist / methodist  |  dean / dean")
    print("   dispatcher / dispatcher  |  ivanov / teacher123")

    # ── Тип учреждения ────────────────────────────────────────────────
    if not SystemSetting.get('institution_type'):
        db.session.add(SystemSetting(
            key='institution_type', value='spo',
            value_type='string',
            description='Тип учреждения: school, spo, vuz',
            category='general', is_public=True,
        ))
        db.session.commit()
