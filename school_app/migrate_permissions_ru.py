"""
Скрипт для перевода описаний разрешений в существующей БД на русский язык.
Запускать один раз: python migrate_permissions_ru.py
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

PERM_DESCRIPTIONS = {
    'view_users': 'Просмотр пользователей',
    'create_user': 'Создание пользователя',
    'edit_user': 'Редактирование пользователя',
    'delete_user': 'Удаление пользователя',
    'view_teachers': 'Просмотр преподавателей',
    'create_teacher': 'Добавление преподавателя',
    'edit_teacher': 'Редактирование преподавателя',
    'delete_teacher': 'Удаление преподавателя',
    'view_students': 'Просмотр студентов',
    'create_student': 'Добавление студента',
    'edit_student': 'Редактирование студента',
    'delete_student': 'Удаление студента',
    'view_groups': 'Просмотр групп',
    'create_group': 'Создание группы',
    'edit_group': 'Редактирование группы',
    'delete_group': 'Удаление группы',
    'view_subjects': 'Просмотр дисциплин',
    'create_subject': 'Создание дисциплины',
    'edit_subject': 'Редактирование дисциплины',
    'delete_subject': 'Удаление дисциплины',
    'view_workload': 'Просмотр нагрузки',
    'create_workload': 'Создание нагрузки',
    'edit_workload': 'Редактирование нагрузки',
    'delete_workload': 'Удаление нагрузки',
    'view_plans': 'Просмотр учебных планов',
    'create_plan': 'Создание учебного плана',
    'edit_plan': 'Редактирование учебного плана',
    'delete_plan': 'Удаление учебного плана',
    'view_gradesheets': 'Просмотр ведомостей',
    'create_gradesheet': 'Создание ведомости',
    'edit_gradesheet': 'Редактирование ведомости',
    'delete_gradesheet': 'Удаление ведомости',
    'sign_gradesheet': 'Подпись ведомости',
    'view_grades': 'Просмотр оценок',
    'create_grade': 'Выставление оценки',
    'edit_grade': 'Редактирование оценки',
    'delete_grade': 'Удаление оценки',
    'view_reports': 'Просмотр отчётов',
    'export_reports': 'Экспорт отчётов',
    'view_settings': 'Просмотр настроек',
    'edit_settings': 'Изменение настроек',
    'view_logs': 'Просмотр журнала событий',
    'create_backup': 'Создание резервной копии',
    'restore_backup': 'Восстановление из резервной копии',
    'view_faculties': 'Просмотр факультетов',
    'create_faculty': 'Создание факультета',
    'edit_faculty': 'Редактирование факультета',
    'delete_faculty': 'Удаление факультета',
    'view_departments': 'Просмотр кафедр',
    'create_department': 'Создание кафедры',
    'edit_department': 'Редактирование кафедры',
    'delete_department': 'Удаление кафедры',
    'view_orders': 'Просмотр приказов',
    'create_order': 'Создание приказа',
    'edit_order': 'Редактирование приказа',
    'delete_order': 'Удаление приказа',
    'sign_order': 'Подпись приказа',
    'view_schedule': 'Просмотр расписания',
    'create_schedule': 'Создание расписания',
    'edit_schedule': 'Редактирование расписания',
    'delete_schedule': 'Удаление расписания',
    'view_auditoriums': 'Просмотр аудиторий',
    'create_auditorium': 'Добавление аудитории',
    'edit_auditorium': 'Редактирование аудитории',
    'delete_auditorium': 'Удаление аудитории',
    'view_timetable': 'Просмотр учебного плана занятий',
    'create_timetable': 'Создание учебного плана занятий',
    'edit_timetable': 'Редактирование учебного плана занятий',
    'export_timetable': 'Экспорт учебного плана занятий',
}

for line in open('.env'):
    line = line.strip()
    if line and not line.startswith('#') and '=' in line:
        k, _, v = line.partition('=')
        os.environ.setdefault(k.strip(), v.strip())

from app import create_app
from extensions import db

app = create_app()
with app.app_context():
    from models import Permission
    updated = 0
    for perm in Permission.query.all():
        ru = PERM_DESCRIPTIONS.get(perm.name)
        if ru and perm.description != ru:
            perm.description = ru
            updated += 1
    db.session.commit()
    print(f'✅ Обновлено {updated} описаний разрешений')
