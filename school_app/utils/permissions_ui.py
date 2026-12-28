"""Права ролей по-русски (3.7.21): разбор кода права на «что» и «действие», сводная таблица «раздел × роль»."""

# действие → (столбец в форме роли, глагол для ячейки таблицы)
ACTIONS = [
    ('view', 'Просмотр', 'смотрит'),
    ('create', 'Добавление', 'добавляет'),
    ('edit', 'Изменение', 'меняет'),
    ('delete', 'Удаление', 'удаляет'),
    ('sign', 'Подпись', 'подписывает'),
    ('export', 'Выгрузка', 'выгружает'),
    ('restore', 'Восстановление', 'восстанавливает'),
]
ACTION_KEYS = [a[0] for a in ACTIONS]
VERB = {a[0]: a[2] for a in ACTIONS}

# объект → (группа, название); faculty/department — по типу учреждения
OBJECTS = [
    ('user', 'Люди', 'Пользователи'),
    ('teacher', 'Люди', 'Преподаватели'),
    ('student', 'Люди', 'Студенты'),
    ('group', 'Люди', 'Группы'),
    ('faculty', 'Структура', None),
    ('department', 'Структура', None),
    ('subject', 'Учёба', 'Дисциплины'),
    ('plan', 'Учёба', 'Учебные планы'),
    ('workload', 'Учёба', 'Нагрузка'),
    ('schedule', 'Учёба', 'Расписание'),
    ('timetable', 'Учёба', 'Занятия в расписании'),
    ('auditorium', 'Учёба', 'Аудитории'),
    ('grade', 'Успеваемость', 'Оценки'),
    ('gradesheet', 'Успеваемость', 'Ведомости'),
    ('order', 'Документы', 'Приказы'),
    ('report', 'Документы', 'Отчёты'),
    ('setting', 'Система', 'Настройки'),
    ('log', 'Система', 'Журнал действий'),
    ('backup', 'Система', 'Резервные копии'),
]
OBJ_KEYS = [o[0] for o in OBJECTS]

CATEGORY_LABELS = {
    'users': 'Пользователи', 'teachers': 'Преподаватели', 'students': 'Студенты', 'groups': 'Группы',
    'subjects': 'Дисциплины', 'workload': 'Нагрузка', 'plans': 'Учебные планы', 'gradesheets': 'Ведомости',
    'grades': 'Оценки', 'reports': 'Отчёты', 'settings': 'Настройки', 'logs': 'Журнал действий',
    'backups': 'Резервные копии', 'orders': 'Приказы', 'schedule': 'Расписание', 'timetable': 'Занятия в расписании',
    'general': 'Общие', 'academic': 'Учебный процесс', 'system': 'Система',
}

SYSTEM_ROLES = ['admin', 'methodist', 'dispatcher', 'dean', 'department_head', 'teacher', 'student', 'parent']
SYSTEM_DESCRIPTIONS = {
    'admin': 'Все разделы и настройки системы, пользователи и резервные копии',
    'methodist': 'Учебные планы, дисциплины, нагрузка, РПД и КТП',
    'dispatcher': 'Расписание, замены и аудитории',
    'dean': 'Студенты, группы, ведомости и приказы своего подразделения',
    'department_head': 'Нагрузка и преподаватели своего подразделения',
    'teacher': 'Свои занятия, журнал, оценки и ведомости',
    'student': 'Личный кабинет: своё расписание, оценки, задания и зачётка',
    'parent': 'Кабинет родителя: оценки, пропуски, расписание и задания своего ребёнка, только просмотр',
}


def _singular(s):
    if s.endswith('ies'):
        return s[:-3] + 'y'
    if s.endswith('s') and s[:-1] in OBJ_KEYS:
        return s[:-1]
    return s


def parse(code):
    """'view_faculties' → ('view', 'faculty'); непонятный код → (None, None)."""
    code = (code or '').strip().lower()
    act, _, obj = code.partition('_')
    if act not in ACTION_KEYS or not obj:
        return None, None
    obj = _singular(obj)
    return (act, obj) if obj in OBJ_KEYS else (None, None)


def object_labels(term=None):
    term = term or {}
    out = {}
    for key, grp, label in OBJECTS:
        if key == 'faculty':
            label = term.get('faculties') or 'Факультеты'
        elif key == 'department':
            label = term.get('departments') or 'Кафедры'
        out[key] = (grp, label)
    return out


def category_label(cat, term=None):
    term = term or {}
    if cat == 'faculties':
        return term.get('faculties') or 'Факультеты'
    if cat == 'departments':
        return term.get('departments') or 'Кафедры'
    return CATEGORY_LABELS.get(cat, (cat or 'Прочее').replace('_', ' ').capitalize())


def perm_label(p, term=None):
    """Понятное русское название права."""
    act, obj = parse(p.name)
    desc = (p.description or '').strip()
    if desc and not desc.isascii():
        return desc
    if act:
        return f'{dict((a[0], a[1]) for a in ACTIONS)[act]}: {object_labels(term)[obj][1].lower()}'
    return desc or p.name.replace('_', ' ')


def sort_roles(roles):
    order = {n: i for i, n in enumerate(SYSTEM_ROLES)}
    return sorted(roles, key=lambda r: (order.get(r.name, 99), r.name))


def level(have, avail):
    """Подпись ячейки по набору действий роли над разделом."""
    if not have:
        return 'none', '—'
    if have >= avail:
        return 'full', 'всё'
    if have == {'view'}:
        return 'view', 'смотрит'
    if have <= {'view', 'create', 'edit', 'export'} and 'view' in have and 'edit' in have:
        return 'edit', 'смотрит и меняет'
    return 'part', ', '.join(VERB[a] for a in ACTION_KEYS if a in have)


def matrix(perms, roles, term=None):
    """Группы разделов со строками «раздел × роль» + список прав, которые не разобрать."""
    labels = object_labels(term)
    by_obj, other = {}, []
    for p in perms:
        act, obj = parse(p.name)
        if act:
            by_obj.setdefault(obj, {})[act] = p
        else:
            other.append(p)
    groups = []
    for key, grp, _l in OBJECTS:
        acts = by_obj.get(key)
        if not acts:
            continue
        avail = set(acts)
        cells = []
        for r in roles:
            have = {a for a, p in acts.items() if r in p.roles}
            kind, text = level(have, avail)
            cells.append({'kind': kind, 'text': text, 'rid': r.id,
                          'detail': [(VERB[a], a in have) for a in ACTION_KEYS if a in avail]})
        row = {'key': key, 'label': labels[key][1], 'cells': cells,
               'actions': [dict(code=a, label=dict((x[0], x[1]) for x in ACTIONS)[a], perm=acts[a]) for a in ACTION_KEYS if a in acts]}
        if not groups or groups[-1]['name'] != grp:
            groups.append({'name': grp, 'rows': []})
        groups[-1]['rows'].append(row)
    other_rows = [{'perm': p, 'label': perm_label(p, term), 'cat': category_label(p.category, term),
                   'roles': [r for r in roles if r in p.roles]} for p in other]
    return groups, other_rows


def form_grid(perms, term=None):
    """Для формы роли: строки разделов со столбцами действий + прочие права."""
    groups, other = matrix(perms, [], term)
    return groups, other, [(a[0], a[1]) for a in ACTIONS
                           if any(a[0] in {x['code'] for x in row['actions']} for g in groups for row in g['rows'])]
