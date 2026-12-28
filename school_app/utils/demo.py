"""
Демо-режим (3.2.96): открытая витрина системы для потенциальных клиентов.

Включается переменной DEMO_MODE=true в .env инстанса. В демо-режиме:
  — на странице входа показаны учебные входы с паролями и кнопки «Войти»;
  — на каждой странице плашка «Демо-версия, данные сбрасываются каждый час»;
  — письма не отправляются, обращения в поддержку не уходят;
  — недоступны действия, которые ломают демо для других посетителей или выходят за пределы
    системы: настройки, обновления, резервные копии, роли и права, смена паролей и учебных входов.
Данные восстанавливает deploy/demo_reset.py (раз в час по таймеру).
"""
import os

from flask import (Blueprint, abort, flash, jsonify, redirect, request, session, url_for)

# Учебные входы. Пароли намеренно открыты: они показываются на странице входа.
DEMO_PASSWORD = 'demo360'
DEMO_ACCOUNTS = (
    {'key': 'admin',    'username': 'admin',    'role': 'admin',     'title': 'Администратор',
     'full_name': 'Белов Сергей Аркадьевич', 'hint': 'Структура, люди, филиалы, вся система'},
    {'key': 'metodist', 'username': 'metodist', 'role': 'methodist', 'title': 'Методист',
     'full_name': 'Громова Ирина Павловна', 'hint': 'Учебные планы, нагрузка, проверка КТП'},
    {'key': 'zavotd',   'username': 'zavotd',   'role': 'dean',      'title': 'Зав. отделением',
     'full_name': 'Соколова Марина Викторовна', 'hint': 'Студенты, приказы, ведомости'},
    # 3.7.49: только в демо вуза — зав. кафедрой (нагрузка и РПД кафедры)
    {'key': 'zavkaf',   'username': 'zavkaf',   'role': 'department_head', 'title': 'Зав. кафедрой',
     'full_name': 'Кравцов Денис Олегович', 'hint': 'Преподаватели, нагрузка и РПД кафедры', 'only': 'vuz'},
    {'key': 'prepod',   'username': 'prepod',   'role': 'teacher',   'title': 'Преподаватель',
     'full_name': 'Орлов Андрей Николаевич', 'hint': 'Журнал, КТП, ведомости; ведёт группы и в филиале'},
    {'key': 'dispetcher', 'username': 'dispetcher', 'role': 'dispatcher', 'title': 'Диспетчер',
     'full_name': 'Тихонова Светлана Юрьевна', 'hint': 'Расписание, замены, аудитории'},
    # 3.7.16: Северный филиал
    {'key': 'zavotd_sev', 'username': 'zavotd_sev', 'role': 'dean', 'title': 'Зав. отделением филиала',
     'full_name': 'Волкова Ирина Андреевна', 'hint': 'Видит только Северный филиал', 'branch': True},
    {'key': 'prepod_sev', 'username': 'prepod_sev', 'role': 'teacher', 'title': 'Преподаватель филиала',
     'full_name': 'Беляев Константин Сергеевич', 'hint': 'Журнал и ведомости групп филиала', 'branch': True},
    # 3.7.27: личный кабинет студента
    {'key': 'student', 'username': 'student', 'role': 'student', 'title': 'Студент',
     'full_name': 'Миронов Артём Денисович', 'hint': 'Свои расписание, оценки, задания и зачётка', 'group': ('isp', 2)},
    {'key': 'student_sev', 'username': 'student_sev', 'role': 'student', 'title': 'Студент филиала',
     'full_name': 'Лебедева Дарья Олеговна', 'hint': 'Кабинет студента Северного филиала', 'branch': True,
     'group': ('isps', 2)},
    # 3.7.33: вход родителя — кабинет учебного студента, только просмотр
    {'key': 'roditel', 'username': 'roditel', 'role': 'parent', 'title': 'Родитель',
     'full_name': 'Миронова Елена Викторовна', 'hint': 'Оценки, пропуски, расписание и задания сына', 'child': 'student'},
)
DEMO_USERNAMES = {a['username'] for a in DEMO_ACCOUNTS}
# 3.7.49: у вуза свои названия ролей; демо другого типа — ссылкой на странице входа
VUZ_TITLES = {'zavotd': ('Декан', 'Студенты факультета, приказы, ведомости'),
              'zavotd_sev': ('Декан филиала', 'Видит только Северный филиал')}
OTHER_DEMO = {'spo': ('https://demo-vuz.up-360.ru', 'Это демо колледжа. Есть демо и для вуза: факультеты, кафедры, РПД'),
              'vuz': ('https://demo.up-360.ru', 'Это демо вуза. Есть демо и для колледжа: отделения, МДК, КТП')}


def kind():
    try:
        from utils.terminology import get_institution_type
        return get_institution_type()
    except Exception:
        return 'spo'


def accounts(k=None):
    """Учебные входы для типа учреждения: у вуза «Декан» вместо «Зав. отделением» и есть «Зав. кафедрой»."""
    k = k or kind()
    out = []
    for a in DEMO_ACCOUNTS:
        if a.get('only') and a['only'] != k:
            continue
        if k == 'vuz' and a['key'] in VUZ_TITLES:
            a = dict(a, title=VUZ_TITLES[a['key']][0], hint=VUZ_TITLES[a['key']][1])
        out.append(a)
    return out
MSG = 'В демо-версии это действие недоступно.'

# Недоступно при любом методе запроса
_BLOCK_ANY = {
    'auth.register', 'admin.backup_download', 'updates.test_download', 'admin.logs',
    'auth.forgot_password', 'auth.reset_password',
}
# Недоступно на запись (POST и т. п.)
_BLOCK_WRITE = {
    'admin.settings_section', 'admin.settings_logo', 'admin.add_setting', 'admin.test_email',
    'admin.notify_maintenance', 'admin.test_license', 'admin.backup', 'admin.backup_delete',
    'admin.backup_restore', 'admin.backup_upload', 'admin.backup_auto', 'admin.admin_create_role', 'admin.admin_edit_role', 'admin.admin_delete_role',
    'admin.admin_create_permission', 'admin.admin_delete_permission',
    'admin.profile_edit', 'admin.profile_resend_confirm', 'teacher.profile_edit', 'auth.change_password',
    'account.save', 'account.password', 'account.resend',
    'curator.settings', 'curator.send_now',
}
# Целые разделы, где запись недоступна (кроме перечисленных безобидных действий)
_BLOCK_WRITE_BP = {'updates', 'update', 'feedback'}
_ALLOW_WRITE = {'updates.dismiss_update_notice', 'feedback.feedback_message_mark_read'}
# Действия над пользователем: нельзя трогать учебные входы
_USER_EP = {'admin.admin_edit_user', 'admin.admin_delete_user', 'admin.admin_user_mark_confirmed',
            'admin.admin_user_send_confirm'}


def is_demo():
    return os.environ.get('DEMO_MODE', '').strip().lower() in ('1', 'true', 'yes', 'on')


def _deny():
    wants_json = (request.is_json or '/api/' in request.path
                  or 'application/json' in (request.headers.get('Accept') or '')
                  or request.headers.get('X-Requested-With') == 'XMLHttpRequest')
    if wants_json:
        return jsonify({'status': 'error', 'success': False, 'message': MSG}), 403
    flash(MSG, 'warning')
    back = request.referrer
    if not back or back.rstrip('/') == request.url.rstrip('/'):
        back = url_for('auth.login') if request.endpoint == 'auth.register' else '/'
    return redirect(back)


def _guard():
    ep = request.endpoint or ''
    write = request.method not in ('GET', 'HEAD', 'OPTIONS')
    if ep in _BLOCK_ANY:
        return _deny()
    if write and ep not in _ALLOW_WRITE and (ep in _BLOCK_WRITE or ep.split('.')[0] in _BLOCK_WRITE_BP):
        return _deny()
    if write and ep in _USER_EP:
        from extensions import db
        from models import User
        u = db.session.get(User, (request.view_args or {}).get('id'))
        if u and u.username in DEMO_USERNAMES:
            return _deny()
    return None


demo_bp = Blueprint('demo', __name__)


@demo_bp.route('/demo-login/<key>', methods=['POST'])
def demo_login(key):
    """Вход учебным пользователем одной кнопкой (без ввода пароля и без блокировки за чужие ошибки)."""
    if not is_demo():
        abort(404)
    acc = next((a for a in accounts() if a['key'] == key), None)
    if not acc:
        abort(404)
    from models import User
    from routes.auth import _successful_login, _redirect_by_role
    user = User.query.filter_by(username=acc['username']).first()
    if not user or not user.is_active:
        flash('Демо-данные обновляются, попробуйте через минуту.', 'warning')
        return redirect(url_for('auth.login'))
    _successful_login(user)
    return _redirect_by_role(user)


def init_app(app):
    """Подключается всегда; включается только при DEMO_MODE=true."""
    app.register_blueprint(demo_bp)

    @app.context_processor
    def _demo_ctx():
        on = is_demo()
        k = kind() if on else 'spo'
        other = OTHER_DEMO.get(k) if on else None
        if other and os.environ.get('DEMO_OTHER_URL', '').strip():
            other = (os.environ['DEMO_OTHER_URL'].strip(), other[1])
        return {'demo_mode': on, 'demo_accounts': accounts(k) if on else (), 'demo_other': other,
                'demo_password': DEMO_PASSWORD if on else ''}

    @app.before_request
    def _demo_guard():
        if is_demo():
            return _guard()
        return None
