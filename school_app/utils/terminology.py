"""
utils/terminology.py — Терминология в зависимости от типа учреждения.

Использование в routes:
    from utils.terminology import get_term
    t = get_term()
    flash(f'{t["faculty"]} создан!', 'success')
"""

_TERMS = {
    'spo': {
        'student':        'Студент',
        'students':       'Студенты',
        'student_of':     'студента',
        'students_of':    'студентов',
        'teacher':        'Преподаватель',
        'teachers':       'Преподаватели',
        'curator':        'Куратор',
        'dean':           'Деканат',
        'dean_role':      'Зав. отделением',
        'dept_head':      'Зав. отделением',
        'group':          'Группа',
        'groups':         'Группы',
        'group_of':       'группы',
        'faculty':        'Отделение',
        'faculties':      'Отделения',
        'faculty_of':     'отделения',
        'department':     'Отделение',
        'departments':    'Отделения',
        'specialty':      'Специальность',
        'specialties':    'Специальности',
        'workload':       'Нагрузка преподавателей',
        'academic_plan':  'Учебный план',
        'academic_plans': 'Учебные планы',
        'order':          'Приказ',
        'orders':         'Приказы',
        'grade_sheet':    'Ведомость',
        'lesson':         'Пара',
        'lessons':        'Пары',
        'lesson_ordinal': 'я',
    },
    'vuz': {
        'student':        'Студент',
        'students':       'Студенты',
        'student_of':     'студента',
        'students_of':    'студентов',
        'teacher':        'Преподаватель',
        'teachers':       'Преподаватели',
        'curator':        'Куратор',
        'dean':           'Декан',
        'dean_role':      'Декан',
        'dept_head':      'Зав. кафедрой',
        'group':          'Группа',
        'groups':         'Группы',
        'group_of':       'группы',
        'faculty':        'Факультет',
        'faculties':      'Факультеты',
        'faculty_of':     'факультета',
        'department':     'Кафедра',
        'departments':    'Кафедры',
        'specialty':      'Направление',
        'specialties':    'Направления',
        'workload':       'Нагрузка преподавателей',
        'academic_plan':  'Учебный план',
        'academic_plans': 'Учебные планы',
        'order':          'Приказ',
        'orders':         'Приказы',
        'grade_sheet':    'Ведомость',
        'lesson':         'Пара',
        'lessons':        'Пары',
        'lesson_ordinal': 'я',
    },
}


def _get_setting(key, default):
    try:
        from models import SystemSetting
        return SystemSetting.get(key, default)
    except Exception:
        return default


INSTITUTION_TYPES = ('spo', 'vuz')     # школьный вариант убран в 3.2.85


def normalize_institution_type(value):
    """Тип учреждения: 'spo' или 'vuz'. Любое другое значение (в т.ч. старое школьное) — СПО."""
    return value if value in INSTITUTION_TYPES else 'spo'


def get_institution_type():
    return normalize_institution_type(_get_setting('institution_type', 'spo'))


def get_term():
    """
    Возвращает словарь терминов для текущего типа учреждения (СПО или вуз).
    Читает institution_type из SystemSetting.
    Безопасно вызывать внутри app context (в routes).
    """
    inst_type = get_institution_type()
    term = dict(_TERMS[inst_type])
    term['institution_type'] = inst_type
    term['semester'] = 'Семестр'
    term['semesters'] = 'Семестры'
    term['semester_options'] = ['Осень', 'Весна']
    term['exam_type_label'] = 'Тип'
    term['exam_type_options'] = ['Экзамен', 'Зачёт', 'Зачёт с оценкой', 'КП']
    return term


# Названия ролей с учётом типа учреждения (3.2.94).
# В колледже одно звено структуры — отделение; его руководитель — роль dean («Зав. отделением»).
# Роль department_head (зав. кафедрой) в колледже не предлагается: кафедр в СПО нет.
_ROLE_LABELS = {
    'spo': {'dean': 'Зав. отделением', 'department_head': 'Руководитель подразделения'},
    'vuz': {'dean': 'Деканат', 'department_head': 'Зав. кафедрой'},
}


def role_label(name, inst=None):
    """Название роли по-русски для текущего типа учреждения."""
    from models import ROLE_DISPLAY_NAMES
    inst = normalize_institution_type(inst) if inst else get_institution_type()
    return _ROLE_LABELS[inst].get(name) or ROLE_DISPLAY_NAMES.get(name, name)


def role_labels(inst=None):
    """Словарь {роль: название} для шаблонов."""
    from models import ROLE_DISPLAY_NAMES
    return {n: role_label(n, inst) for n in ROLE_DISPLAY_NAMES}


def roles_for_institution(roles, inst=None, keep=None):
    """Роли, которые показываем в формах: в колледже без department_head (кроме уже назначенной keep)."""
    inst = normalize_institution_type(inst) if inst else get_institution_type()
    return [r for r in roles if not (inst == 'spo' and r.name == 'department_head' and r.name != keep)]


def get_default_semester():
    """Значение семестра/четверти по умолчанию (первый вариант из списка)."""
    return get_term()['semester_options'][0]


_STRUCTURE_URLS = {
    'spo': {
        'faculties':         '/admin/otdeleniya',
        'faculty_create':    '/admin/otdeleniya/sozdat',
        'faculty_edit':      '/admin/otdeleniya/{id}/redaktirovat',
        'faculty_delete':    '/admin/otdeleniya/{id}/udalit',
        'departments':       '/admin/otdely',
        'department_create': '/admin/otdely/sozdat',
        'department_edit':   '/admin/otdely/{id}/redaktirovat',
        'department_delete': '/admin/otdely/{id}/udalit',
    },
    'vuz': {
        'faculties':         '/admin/fakultety',
        'faculty_create':    '/admin/fakultety/sozdat',
        'faculty_edit':      '/admin/fakultety/{id}/redaktirovat',
        'faculty_delete':    '/admin/fakultety/{id}/udalit',
        'departments':       '/admin/kafedry',
        'department_create': '/admin/kafedry/sozdat',
        'department_edit':   '/admin/kafedry/{id}/redaktirovat',
        'department_delete': '/admin/kafedry/{id}/udalit',
    },
}


def get_structure_url(action, **kwargs):
    """Институт-зависимый URL для разделов 'Факультеты/Кафедры' (см. app.py:url_for_structure)."""
    urls = _STRUCTURE_URLS[get_institution_type()]
    url = urls.get(action, '/')
    if 'id' in kwargs:
        url = url.replace('{id}', str(kwargs['id']))
    return url
