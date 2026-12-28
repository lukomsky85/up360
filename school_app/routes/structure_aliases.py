"""
routes/structure_aliases.py — Красивые URL для структуры учебного заведения.

Регистрирует алиасы в зависимости от типа учреждения:

  spo    /admin/otdeleniya        → faculties
         /admin/otdelenie/...     → faculty CRUD
         /admin/gruppy            → groups (если есть)

  vuz    /admin/fakultety         → faculties
         /admin/fakultet/...      → faculty CRUD
         /admin/kafedry           → departments
         /admin/kafedra/...       → department CRUD

  school /admin/paralleli         → faculties
         /admin/parallel/...      → faculty CRUD
         /admin/klassy            → departments (группы по параллелям)

Все старые /admin/faculties и /admin/departments продолжают работать
(301-редирект на красивый URL текущего типа).

Подключение в app.py:
    from routes.structure_aliases import structure_aliases_bp
    app.register_blueprint(structure_aliases_bp)
"""

from flask import Blueprint, redirect, url_for, request
from models import SystemSetting

structure_aliases_bp = Blueprint('structure_aliases', __name__)

# ── Карта красивых URL для каждого типа ──────────────────────────────────────
#
# Формат: institution_type → {
#   'faculties':           красивый prefix для списка факультетов/отделений,
#   'faculty_create':      красивый URL для создания,
#   'faculty_edit':        красивый URL для редактирования (с <int:id>),
#   'faculty_delete':      красивый URL для удаления (с <int:id>),
#   'departments':         красивый prefix для списка кафедр/отделений,
#   'department_create':   красивый URL для создания,
#   'department_edit':     красивый URL для редактирования (с <int:id>),
#   'department_delete':   красивый URL для удаления (с <int:id>),
# }

_ALIASES = {
    'spo': {
        'faculties':         '/admin/otdeleniya',
        'faculty_create':    '/admin/otdeleniya/sozdat',
        'faculty_edit':      '/admin/otdeleniya/<int:id>/redaktirovat',
        'faculty_delete':    '/admin/otdeleniya/<int:id>/udalit',
        'departments':       '/admin/otdely',
        'department_create': '/admin/otdely/sozdat',
        'department_edit':   '/admin/otdely/<int:id>/redaktirovat',
        'department_delete': '/admin/otdely/<int:id>/udalit',
    },
    'vuz': {
        'faculties':         '/admin/fakultety',
        'faculty_create':    '/admin/fakultety/sozdat',
        'faculty_edit':      '/admin/fakultety/<int:id>/redaktirovat',
        'faculty_delete':    '/admin/fakultety/<int:id>/udalit',
        'departments':       '/admin/kafedry',
        'department_create': '/admin/kafedry/sozdat',
        'department_edit':   '/admin/kafedry/<int:id>/redaktirovat',
        'department_delete': '/admin/kafedry/<int:id>/udalit',
    },
}

_FALLBACK = _ALIASES['spo']


def _get_aliases():
    """Возвращает карту алиасов для текущего типа учреждения."""
    try:
        from utils.terminology import normalize_institution_type
        inst_type = normalize_institution_type(SystemSetting.get('institution_type', 'spo'))
    except Exception:
        inst_type = 'spo'
    return _ALIASES.get(inst_type, _FALLBACK)


# ── Хелпер: строит URL для редиректа с сохранением query string ──────────────

def _redirect_to(endpoint, **kwargs):
    target = url_for(endpoint, **kwargs)
    # Сохраняем query-параметры (например ?faculty_id=3)
    qs = request.query_string.decode()
    if qs:
        target = f'{target}?{qs}'
    return redirect(target, 301)


# ── Старые URL → редирект на красивые ────────────────────────────────────────

@structure_aliases_bp.route('/admin/faculties')
def redirect_faculties():
    a = _get_aliases()
    return redirect(a['faculties'], 301)

@structure_aliases_bp.route('/admin/faculties/create', methods=['GET', 'POST'])
def redirect_faculty_create():
    a = _get_aliases()
    return redirect(a['faculty_create'], 301)

@structure_aliases_bp.route('/admin/faculties/<int:id>/edit', methods=['GET', 'POST'])
def redirect_faculty_edit(id):
    a = _get_aliases()
    return redirect(a['faculty_edit'].replace('<int:id>', str(id)), 301)

@structure_aliases_bp.route('/admin/faculties/<int:id>/delete')
def redirect_faculty_delete(id):
    a = _get_aliases()
    return redirect(a['faculty_delete'].replace('<int:id>', str(id)), 301)

@structure_aliases_bp.route('/admin/departments')
def redirect_departments():
    a = _get_aliases()
    return redirect(a['departments'], 301)

@structure_aliases_bp.route('/admin/departments/create', methods=['GET', 'POST'])
def redirect_department_create():
    a = _get_aliases()
    return redirect(a['department_create'], 301)

@structure_aliases_bp.route('/admin/departments/<int:id>/edit', methods=['GET', 'POST'])
def redirect_department_edit(id):
    a = _get_aliases()
    return redirect(a['department_edit'].replace('<int:id>', str(id)), 301)

@structure_aliases_bp.route('/admin/departments/<int:id>/delete')
def redirect_department_delete(id):
    a = _get_aliases()
    return redirect(a['department_delete'].replace('<int:id>', str(id)), 301)


# ── Красивые URL → реальные обработчики ──────────────────────────────────────
# SPO -------------------------------------------------------------------------

@structure_aliases_bp.route('/admin/otdeleniya')
def spo_faculties():
    return _redirect_to('admin.faculties')

@structure_aliases_bp.route('/admin/otdeleniya/sozdat', methods=['GET', 'POST'])
def spo_faculty_create():
    return _redirect_to('admin.create_faculty')

@structure_aliases_bp.route('/admin/otdeleniya/<int:id>/redaktirovat', methods=['GET', 'POST'])
def spo_faculty_edit(id):
    return _redirect_to('admin.edit_faculty', id=id)

@structure_aliases_bp.route('/admin/otdeleniya/<int:id>/udalit')
def spo_faculty_delete(id):
    return _redirect_to('admin.delete_faculty', id=id)

@structure_aliases_bp.route('/admin/otdely')
def spo_departments():
    return _redirect_to('admin.departments')

@structure_aliases_bp.route('/admin/otdely/sozdat', methods=['GET', 'POST'])
def spo_department_create():
    return _redirect_to('admin.create_department')

@structure_aliases_bp.route('/admin/otdely/<int:id>/redaktirovat', methods=['GET', 'POST'])
def spo_department_edit(id):
    return _redirect_to('admin.edit_department', id=id)

@structure_aliases_bp.route('/admin/otdely/<int:id>/udalit')
def spo_department_delete(id):
    return _redirect_to('admin.delete_department', id=id)


# VUZ -------------------------------------------------------------------------

@structure_aliases_bp.route('/admin/fakultety')
def vuz_faculties():
    return _redirect_to('admin.faculties')

@structure_aliases_bp.route('/admin/fakultety/sozdat', methods=['GET', 'POST'])
def vuz_faculty_create():
    return _redirect_to('admin.create_faculty')

@structure_aliases_bp.route('/admin/fakultety/<int:id>/redaktirovat', methods=['GET', 'POST'])
def vuz_faculty_edit(id):
    return _redirect_to('admin.edit_faculty', id=id)

@structure_aliases_bp.route('/admin/fakultety/<int:id>/udalit')
def vuz_faculty_delete(id):
    return _redirect_to('admin.delete_faculty', id=id)

@structure_aliases_bp.route('/admin/kafedry')
def vuz_departments():
    return _redirect_to('admin.departments')

@structure_aliases_bp.route('/admin/kafedry/sozdat', methods=['GET', 'POST'])
def vuz_department_create():
    return _redirect_to('admin.create_department')

@structure_aliases_bp.route('/admin/kafedry/<int:id>/redaktirovat', methods=['GET', 'POST'])
def vuz_department_edit(id):
    return _redirect_to('admin.edit_department', id=id)

@structure_aliases_bp.route('/admin/kafedry/<int:id>/udalit')
def vuz_department_delete(id):
    return _redirect_to('admin.delete_department', id=id)


# SCHOOL ----------------------------------------------------------------------

@structure_aliases_bp.route('/admin/paralleli')
def school_faculties():
    return _redirect_to('admin.faculties')

@structure_aliases_bp.route('/admin/paralleli/sozdat', methods=['GET', 'POST'])
def school_faculty_create():
    return _redirect_to('admin.create_faculty')

@structure_aliases_bp.route('/admin/paralleli/<int:id>/redaktirovat', methods=['GET', 'POST'])
def school_faculty_edit(id):
    return _redirect_to('admin.edit_faculty', id=id)

@structure_aliases_bp.route('/admin/paralleli/<int:id>/udalit')
def school_faculty_delete(id):
    return _redirect_to('admin.delete_faculty', id=id)

@structure_aliases_bp.route('/admin/paralleli-gruppy')
def school_departments():
    return _redirect_to('admin.departments')

@structure_aliases_bp.route('/admin/paralleli-gruppy/sozdat', methods=['GET', 'POST'])
def school_department_create():
    return _redirect_to('admin.create_department')

@structure_aliases_bp.route('/admin/paralleli-gruppy/<int:id>/redaktirovat', methods=['GET', 'POST'])
def school_department_edit(id):
    return _redirect_to('admin.edit_department', id=id)

@structure_aliases_bp.route('/admin/paralleli-gruppy/<int:id>/udalit')
def school_department_delete(id):
    return _redirect_to('admin.delete_department', id=id)
