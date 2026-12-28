"""
🏫 Учебный План - Маршруты администратора
✅ ВСЯ ИНТЕГРАЦИЯ С COLLECTOR УДАЛЕНА
✅ ИСПРАВЛЕНО: datetime.now(timezone.utc) вместо utcnow()
✅ ИСПРАВЛЕНО: Безопасная обработка значений (or '').strip()
✅ ИСПРАВЛЕНО: CSRF токен корректно обрабатывается
✅ ИСПРАВЛЕНО: Heartbeat endpoint exempt от CSRF
✅ ДОБАВЛЕНО: Полная обработка всех маршрутов без пропусков
✅ УБРАНО: Все упоминания Collector Server
✅ ИСПРАВЛЕНО: Убраны дублирующие функции settings()
✅ ИСПРАВЛЕНО: Путь к бэкапам (исправлено дублирование instance/)
✅ ИСПРАВЛЕНО: role_name → role (атрибут модели User)
✅ ИСПРАВЛЕНО: teacher в create_department и edit_department
✅ ИСПРАВЛЕНО: Оптимизация N+1 запросов в экспорте
✅ ИСПРАВЛЕНО: Безопасное восстановление из бэкапа
✅ ИСПРАВЛЕНО: Добавлены дефолтные значения для remote_feedback_* настроек
✅ ИСПРАВЛЕНО: _coerce_value включает remote_feedback в bool_keys
"""

import csv
import io
import os
import shutil
import sqlite3
from datetime import datetime, timezone, timedelta
from pathlib import Path

from utils.terminology import get_term, get_default_semester, get_structure_url, role_label, roles_for_institution
from flask import (
    Blueprint, jsonify, redirect, render_template, request, send_file,
    session, url_for, flash, current_app, has_request_context
)
from sqlalchemy.orm import joinedload

from decorators import admin_required, department_head_required, login_required
from extensions import csrf, db
from config import PASSWORD_MIN_LENGTH
from models import (
    AcademicPlan, Auditorium, ClassType, Department, Faculty, Feedback, Grade,
    GradeSheet, LessonTime, Notification, Order, OrderStudent, Permission,
    PlanSubject, Role, RolePermission, Student, StudentGroup, Subject,
    SystemLog, SystemSetting, Teacher, TimetableEntry, User, UserPermission,
    Workload
)

# ============================================================================
# СОЗДАНИЕ BLUEPRINT
# ============================================================================
admin_bp = Blueprint('admin', __name__, url_prefix='/admin')


# ============================================================================
# ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ
# ============================================================================

def send_admin_notification(title, message, notif_type='info', link=None, recipients=None):
    """Отправить уведомление админам (email + in-app)"""
    # Получаем админов один раз
    admins = User.query.filter_by(role='admin').all()
    
    if recipients is None:
        # Письмо — всем администраторам, кроме того, кто сам сделал это действие (он и так в курсе)
        _me = session.get('user_id') if has_request_context() else None
        from utils.email_confirm import is_confirmed
        recipients = [admin for admin in admins if is_confirmed(admin) and admin.id != _me]
    
    # In-app уведомления (используем уже полученный список)
    for admin in admins:
        notif = Notification(
            user_id=admin.id,
            title=title,
            message=message,
            type=notif_type,
            link=link or url_for('admin.dashboard', _external=False)
        )
        db.session.add(notif)
    
    # Email уведомления
    emails = [r.email for r in recipients if r and r.email]
    if emails:
        try:
            from utils.email import send_template_email
            send_template_email(
                template_name='admin_notification',
                subject=title,
                recipients=emails,
                title=title,
                message=message,
                notif_type=notif_type,
                link=url_for('admin.dashboard', _external=True) if link is None else link
            )
        except Exception as e:
            current_app.logger.error(f'Failed to send admin notification email: {e}')
    
    db.session.commit()


def _coerce_value(setting):
    """Преобразует setting.value (строка) в нужный тип для отображения"""
    val = setting.value or ''
    vtype = getattr(setting, 'value_type', None)
    
    # Булевы ключи
    bool_keys = {
        'smtp_enabled', 'smtp_use_tls', 'maintenance_mode', 'auto_backup_enabled',
        'enable_2fa', 'audit_log_enabled', 'notify_new_user', 'notify_gradesheet_signed',
        'notify_schedule_changed', 'notify_critical_errors',
        'enable_inapp_notifications', 'notification_sound',
        # ✅ Настройки удалённого сервера (булевы)
        'remote_feedback_enabled',
        'remote_feedback_send_timezone',
    }
    
    if vtype == 'bool' or setting.key in bool_keys:
        return val.lower() in ('true', '1', 'yes', 'on')
    if vtype == 'int':
        try:
            return int(val)
        except (ValueError, TypeError):
            return val
    if vtype == 'float':
        try:
            return float(val)
        except (ValueError, TypeError):
            return val
    return val


def _get_category_for_key(key: str) -> str:
    """Определение категории настройки по ключу"""
    if 'smtp' in key or 'mail' in key:
        return 'email'
    if any(x in key for x in ['academic', 'semester', 'vacation', 'max_hours', 'grading']):
        return 'academic'
    if any(x in key for x in ['backup', 'log_retention', 'session', 'upload', 'maintenance']):
        return 'system'
    if any(x in key for x in ['notify', 'notification']):
        return 'notifications'
    if any(x in key for x in ['password', '2fa', 'login_attempts', 'audit']):
        return 'security'
    return 'general'


def _audit_settings(section: str, changed_keys: list):
    """Записывает лог изменения настроек"""
    details = f'Раздел [{section}]: изменено {", ".join(changed_keys)}'
    try:
        from utils.logging_utils import log_info
        log_info(details, source='Admin', module='settings',
                 context={'section': section, 'keys': changed_keys},
                 async_write=True)
    except ImportError:
        try:
            log = SystemLog(
                user_id=session.get('user_id'),
                action='update_settings',
                resource_type='system_settings',
                details=details,
                ip_address=request.remote_addr,
            )
            db.session.add(log)
            db.session.commit()
        except Exception:
            pass


def _backup_dir():
    """Папка бэкапов БД: instance/backups. Старые бэкапы из папки кода переносятся туда."""
    d = Path(current_app.config.get('BACKUP_FOLDER') or os.path.join(current_app.instance_path, 'backups'))
    d.mkdir(parents=True, exist_ok=True)
    for old in Path('.').glob('school_*backup_*.db'):
        try:
            shutil.move(str(old), str(d / old.name))
        except Exception:
            pass
    return d


def _safe_sqlite_copy(src, dst):
    """Консистентная копия работающей SQLite-БД (с учётом WAL)."""
    s, t = sqlite3.connect(str(src)), sqlite3.connect(str(dst))
    try:
        s.backup(t)
    finally:
        t.close()
        s.close()


def validate_backup_file(file_path):
    """Проверяет, что файл является корректной SQLite базой данных"""
    try:
        conn = sqlite3.connect(str(file_path))
        cursor = conn.cursor()
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table';")
        tables = cursor.fetchall()
        conn.close()
        return len(tables) > 0
    except Exception:
        return False


# ============================================================================
# 📊 ДАШБОРД АДМИНИСТРАТОРА
# ============================================================================

@admin_bp.route('')
@admin_bp.route('/')
@login_required
@admin_required
def dashboard():
    """Главная панель администратора"""
    from utils.email import mail_ready
    from utils import admin_home as AH
    from utils.teacher_home import day_label
    from datetime import date as _date
    has_update = False
    try:
        from utils.updater import get_cached_update
        has_update = bool((get_cached_update() or {}).get('has_update'))
    except Exception:
        pass
    return render_template('admin/dashboard.html',
        home=AH.build(has_update), day=day_label(_date.today(), _date.today()),
        mail_not_ready=not mail_ready(),
        users_count=User.query.count(),
        teachers_count=Teacher.query.count(),
        students_count=Student.query.count(),
        groups_count=StudentGroup.active().count(),
        logs_count=SystemLog.query.count(),
        recent_logs=SystemLog.query.order_by(SystemLog.created_at.desc()).limit(10).all()
    )


# ============================================================================
# 👤 УПРАВЛЕНИЕ ПОЛЬЗОВАТЕЛЯМИ
# ============================================================================

# ── Привязка руководителей к структуре (3.2.94) ─────────────────────────────
# dean            → Faculty.dean_id      (колледж: зав. отделением; вуз: декан факультета)
# department_head → Department.head_id   (вуз: зав. кафедрой; в колледже кафедр нет)
# Поле формы трогаем, только если оно пришло; при смене роли с руководящей — снимаем привязку.

def _ensure_teacher_profile(user, full_name=None, email=None):
    """Профиль преподавателя нужен, чтобы назначить руководителем. Нет — создаём."""
    if user.teacher_id:
        return user.teacher_id
    t = Teacher(name=full_name or user.full_name or user.username, email=email or user.email)
    db.session.add(t)
    db.session.flush()
    user.teacher_id = t.id
    return t.id


def _apply_head_bindings(user, role, form, old_role=None, old_teacher_id=None, full_name=None, email=None):
    for want_role, field, model, col in (('dean', 'faculty_dean_id', Faculty, 'dean_id'),
                                         ('department_head', 'department_head_id', Department, 'head_id')):
        if role == want_role and field in form:
            target = form.get(field, type=int) or None
        elif old_role == want_role and role != want_role:
            target = None                                   # роль сменили — привязку снимаем
        else:
            continue
        tid = _ensure_teacher_profile(user, full_name, email) if target else user.teacher_id
        for tid_x in {tid, old_teacher_id} - {None}:
            for obj in model.query.filter(getattr(model, col) == tid_x).all():
                if obj.id != target or tid_x != tid:
                    setattr(obj, col, None)
                    current_app.logger.info(f'{model.__name__} {obj.id}: снят руководитель teacher_id={tid_x}')
        if target:
            obj = db.session.get(model, target)
            if obj:
                setattr(obj, col, tid)
                current_app.logger.info(f'{model.__name__} {obj.id}: руководитель teacher_id={tid}')


def _user_form_context(user=None):
    keep = user.role if user else None
    teacher_id = user.teacher_id if user else None
    return dict(
        edit_teacher_id=teacher_id,
        teachers=Teacher.query.order_by(Teacher.name).all(),
        roles=roles_for_institution(Role.query.order_by(Role.name).all(), keep=keep),
        faculties=Faculty.query.order_by(Faculty.name).all(),
        departments=Department.query.order_by(Department.name).all(),
        cur_faculty_id=(Faculty.query.filter_by(dean_id=teacher_id).first().id
                        if teacher_id and Faculty.query.filter_by(dean_id=teacher_id).first() else None),
        cur_department_id=(Department.query.filter_by(head_id=teacher_id).first().id
                           if teacher_id and Department.query.filter_by(head_id=teacher_id).first() else None),
    )


@admin_bp.route('/users', methods=['GET'])
@login_required
@admin_required
def admin_users():
    """3.7.13: список — в разделе «Люди»; старая страница доступна с ?old=1."""
    if not request.args.get('old'):
        return redirect(url_for('people.index', q=request.args.get('q') or None))
    from utils import users_list as UL
    ctx = _user_form_context()
    ctx['filter_roles'] = Role.query.order_by(Role.name).all()
    users = User.query.options(joinedload(User.teacher), joinedload(User.role_obj)).order_by(User.username).all()
    rows, counts = UL.build(users)
    return render_template('admin/users.html', users=users, rows=rows, counts=counts, me=session.get('user_id'), **ctx)


@admin_bp.route('/users/export.csv')
@login_required
@admin_required
def admin_users_export():
    """3.6.2: список пользователей в CSV (без паролей)."""
    from utils import users_list as UL
    rows, _ = UL.build(User.query.order_by(User.username).all())
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=';')
    w.writerow(['ФИО', 'Логин', 'Email', 'Роль', 'Подразделение', 'Состояние', 'Последний вход', 'Сменить пароль при входе'])
    for r in rows:
        u = r['u']
        w.writerow([u.full_name or '', u.username, u.email or '', role_label(r['role']) if r['role'] else '', ', '.join(r['units']),
                    'активен' if u.is_active else 'заблокирован', r['last'].strftime('%d.%m.%Y %H:%M') if r['last'] else '',
                    'да' if 'mustchange' in r['flags'] else ''])
    data = io.BytesIO(buf.getvalue().encode('utf-8-sig'))
    return send_file(data, as_attachment=True, download_name=f'users_{datetime.now():%Y%m%d}.csv', mimetype='text/csv')


@admin_bp.route('/users/bulk', methods=['POST'])
@login_required
@admin_required
def admin_users_bulk():
    """3.6.2: массово заблокировать, разблокировать или выдать новые пароли (файл CSV, смена при первом входе)."""
    from utils import users_list as UL
    try:
        from utils.demo import is_demo
        if is_demo():
            flash('В демо-версии массовые действия с пользователями недоступны', 'warning')
            return redirect(url_for('admin.admin_users'))
    except Exception:
        pass
    action = request.form.get('action')
    ids = {int(x) for x in request.form.getlist('ids') if str(x).isdigit()}
    me = session.get('user_id')
    skipped_self = me in ids
    ids.discard(me)
    users = User.query.filter(User.id.in_(ids)).all() if ids else []
    if action not in ('block', 'unblock', 'reset') or not users:
        flash('Выберите пользователей и действие' + (' (свою учётную запись менять так нельзя)' if skipped_self else ''), 'warning')
        return redirect(url_for('admin.admin_users'))
    if action == 'block':
        admins_left = User.query.filter(User.role == 'admin', User.is_active.is_(True), ~User.id.in_([u.id for u in users])).count()
        if admins_left == 0:
            flash('Нельзя заблокировать всех администраторов', 'danger')
            return redirect(url_for('admin.admin_users'))
        for u in users:
            u.is_active = False
        msg = f'Заблокировано: {len(users)}'
    elif action == 'unblock':
        for u in users:
            u.is_active = True
        msg = f'Разблокировано: {len(users)}'
    else:
        out = []
        for u in users:
            pwd = UL.new_password()
            u.set_password(pwd)
            if hasattr(u, 'must_change_password'):
                u.must_change_password = True
            out.append([u.full_name or '', u.username, pwd, role_label(u.role_name) if u.role_name else '',
                        'активен' if u.is_active else 'заблокирован'])
        msg = f'Новые пароли выданы: {len(users)}'
    db.session.add(SystemLog(user_id=me, action='users_bulk_' + action, resource_type='user',
                             details=(msg + ': ' + ', '.join(u.username for u in users))[:500], ip_address=request.remote_addr))
    db.session.commit()
    if action == 'reset':
        buf = io.StringIO()
        w = csv.writer(buf, delimiter=';')
        w.writerow(['ФИО', 'Логин', 'Новый пароль', 'Роль', 'Состояние'])
        w.writerows(sorted(out))
        resp = send_file(io.BytesIO(buf.getvalue().encode('utf-8-sig')), as_attachment=True,
                         download_name=f'passwords_{datetime.now():%Y%m%d_%H%M}.csv', mimetype='text/csv')
        resp.headers['Cache-Control'] = 'no-store'
        return resp
    flash(msg + ('. Свою учётную запись пропустили' if skipped_self else ''), 'success')
    return redirect(url_for('admin.admin_users'))


@admin_bp.route('/users', methods=['POST'])
@login_required
@admin_required
def admin_create_user():
    """Создание нового пользователя"""
    username = (request.form.get('username') or '').strip()
    full_name = (request.form.get('full_name') or '').strip() or None
    password = (request.form.get('password') or '').strip()
    role = (request.form.get('role') or 'teacher').strip()
    teacher_id = request.form.get('teacher_id', type=int)
    email = (request.form.get('email') or '').strip() or None
    
    if not username or len(username) < 3:
        flash('Логин должен содержать минимум 3 символа!', 'danger')
        return redirect(url_for('admin.admin_users'))
    if not password or len(password) < PASSWORD_MIN_LENGTH:
        flash(f'Пароль должен содержать минимум {PASSWORD_MIN_LENGTH} символов!', 'danger')
        return redirect(url_for('admin.admin_users'))
    if User.query.filter_by(username=username).first():
        flash('Пользователь с таким логином уже существует!', 'warning')
        return redirect(url_for('admin.admin_users'))
    if email and User.query.filter_by(email=email).first():
        flash('Пользователь с таким email уже существует!', 'warning')
        return redirect(url_for('admin.admin_users'))
    
    role_obj = Role.query.filter_by(name=role).first()
    if not role_obj:
        flash(f'Роль "{role}" не найдена!', 'danger')
        return redirect(url_for('admin.admin_users'))
    
    try:
        new_user = User(
            username=username, full_name=full_name, email=email, role=role,
            role_id=role_obj.id,
            teacher_id=teacher_id if teacher_id else None
        )
        new_user.set_password(password)
        db.session.add(new_user)
        db.session.flush()
        # Автосоздание Teacher если роль teacher и нет привязки
        if role == 'teacher' and not teacher_id:
            from models import Teacher as _T
            auto_teacher = _T(name=full_name or username, email=email)
            db.session.add(auto_teacher)
            db.session.flush()
            new_user.teacher_id = auto_teacher.id
        
        _apply_head_bindings(new_user, role, request.form, full_name=full_name, email=email)
        
        log = SystemLog(
            user_id=session['user_id'], action='create_user', resource_type='user',
            resource_id=new_user.id, details=f'Создан пользователь: {username} (роль: {role_label(role)})',
            ip_address=request.remote_addr
        )
        db.session.add(log)
        db.session.commit()
        
        send_admin_notification(
            title='🆕 Новый пользователь',
            message=f'Создан аккаунт: {username} (роль: {role_label(role)})',
            notif_type='success',
            link=url_for('admin.admin_edit_user', id=new_user.id, _external=False)
        )
        
        if email:
            try:
                from utils.email_confirm import send_confirmation
                send_confirmation(new_user, new_account=True,
                                  role_label=role_label(role))
            except Exception as e:
                current_app.logger.error(f'Failed to send welcome email: {e}')
        
        flash(f'Пользователь {username} создан!', 'success')
        if email:
            from utils.email import mail_ready
            if not mail_ready():
                flash('Почта системы не настроена: письмо со входом и подтверждением email не отправлено. '
                      'Сообщите логин и пароль сами, а email подтвердите в карточке пользователя.', 'warning')
        return redirect(url_for('admin.admin_users'))
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f'Error creating user: {e}')
        flash(f'Ошибка при создании пользователя: {str(e)}', 'danger')
        return redirect(url_for('admin.admin_users'))


@admin_bp.route('/users/<int:id>/edit', methods=['GET', 'POST'])
@login_required
@admin_required
def admin_edit_user(id):
    """Редактирование пользователя"""
    user = User.query.get_or_404(id)
    from utils import branches as _B                    # 3.7.16: админ филиала — только сотрудники своего филиала
    _lb = _B.locked_branch_id()
    if _lb is not None and user.role_name not in _B.FREE_ROLES and user.branch_id != _lb:
        flash('Это сотрудник другого филиала или головной организации', 'warning')
        return redirect(url_for('people.index'))
    if request.method == 'POST':
        username = (request.form.get('username') or '').strip()
        full_name = (request.form.get('full_name') or '').strip() or None
        password = (request.form.get('password') or '').strip()
        role = (request.form.get('role') or 'teacher').strip()
        teacher_id = request.form.get('teacher_id', type=int)
        email = (request.form.get('email') or '').strip() or None
        
        if not username:
            flash('Логин обязателен!', 'danger')
            return redirect(url_for('admin.admin_edit_user', id=id))
        
        existing = User.query.filter_by(username=username).first()
        if existing and existing.id != id:
            flash('Пользователь с таким логином уже существует!', 'warning')
            return redirect(url_for('admin.admin_edit_user', id=id))
        
        if email:
            existing_email = User.query.filter_by(email=email).first()
            if existing_email and existing_email.id != id:
                flash('Пользователь с таким email уже существует!', 'warning')
                return redirect(url_for('admin.admin_edit_user', id=id))
        
        if password and len(password) < PASSWORD_MIN_LENGTH:
            flash(f'Новый пароль должен содержать минимум {PASSWORD_MIN_LENGTH} символов!', 'danger')
            return redirect(url_for('admin.admin_edit_user', id=id))

        old_username = user.username
        old_role = user.role
        old_teacher_id = user.teacher_id
        
        try:
            _email_changed = (email or '').lower() != (user.email or '').lower()
            user.username = username
            user.full_name = full_name
            user.email = email
            if _email_changed:
                from utils.email_confirm import reset as _reset_confirm
                _reset_confirm(user)
            user.role = role
            role_obj = Role.query.filter_by(name=role).first()
            user.role_id = role_obj.id if role_obj else None
            user.teacher_id = teacher_id if teacher_id else None
            if 'branch_id' in request.form and _lb is None:
                _bid = request.form.get('branch_id', type=int)
                from models import Branch as _Br
                user.branch_id = _bid if _bid and db.session.get(_Br, _bid) else None
            
            if old_teacher_id and old_teacher_id != user.teacher_id:
                # профиль преподавателя сменили или отвязали — его руководство снимаем
                for _m, _c in ((Faculty, 'dean_id'), (Department, 'head_id')):
                    for _o in _m.query.filter(getattr(_m, _c) == old_teacher_id).all():
                        setattr(_o, _c, None)
            _apply_head_bindings(user, role, request.form, old_role=old_role,
                                 full_name=full_name, email=email)
            
            if password:
                user.set_password(password)
            
            db.session.flush()
            
            log = SystemLog(
                user_id=session['user_id'], action='edit_user', resource_type='user',
                resource_id=user.id, details=f'Изменён пользователь: {old_username} → {username}',
                ip_address=request.remote_addr
            )
            db.session.add(log)
            db.session.commit()
            if _email_changed and email:
                try:
                    from utils.email_confirm import send_confirmation
                    send_confirmation(user)
                except Exception as _ce:
                    current_app.logger.warning(f'Письмо подтверждения email не отправлено: {_ce}')
            
            if old_username != username or old_role != role:
                send_admin_notification(
                    title='✏️ Пользователь обновлён',
                    message=f'{old_username} → {username} (роль: {role_label(role)})',
                    notif_type='info',
                    link=url_for('admin.admin_edit_user', id=user.id, _external=False)
                )
            
            flash('Пользователь обновлён!', 'success')
            return redirect(url_for('admin.admin_users'))
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(f'Error editing user {id}: {e}')
            flash(f'Ошибка при обновлении пользователя: {str(e)}', 'danger')
            return redirect(url_for('admin.admin_edit_user', id=id))
    
    return render_template('admin/user_edit.html', user=user, **_user_form_context(user))


@admin_bp.route('/users/<int:id>/delete', methods=['POST'])
@login_required
@admin_required
def admin_delete_user(id):
    """Удаление пользователя"""
    user = User.query.get_or_404(id)
    current_user_obj = User.query.get(session['user_id'])
    
    if not current_user_obj:
        flash('Пользователь не найден', 'danger')
        return redirect(url_for('auth.login'))
    if user.id == current_user_obj.id:
        flash('Нельзя удалить собственную учетную запись!', 'danger')
        return redirect(url_for('admin.admin_users'))
    if user.role == 'admin':
        admin_count = User.query.filter_by(role='admin').count()
        if admin_count <= 1:
            flash('Нельзя удалить последнего администратора!', 'danger')
            return redirect(url_for('admin.admin_users'))
    
    try:
        username = user.username
        if user.teacher_id:
            depts = Department.query.filter_by(head_id=user.teacher_id).all()
            for dept in depts:
                dept.head_id = None
                db.session.add(dept)
                current_app.logger.info(f'Removed teacher_id={user.teacher_id} as head of department {dept.name} on user delete')
        
        log = SystemLog(
            user_id=current_user_obj.id, action='delete_user', resource_type='user',
            resource_id=user.id, details=f'Удалён пользователь: {username}',
            ip_address=request.remote_addr
        )
        db.session.add(log)
        db.session.delete(user)
        db.session.commit()
        
        send_admin_notification(
            title='🗑️ Пользователь удалён',
            message=f'Аккаунт {username} удалён администратором',
            notif_type='warning',
            link=url_for('admin.admin_users', _external=False)
        )
        flash(f'Пользователь {username} удалён!', 'success')
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f'Error deleting user {id}: {e}')
        flash(f'Ошибка при удалении: {str(e)}', 'danger')
    
    return redirect(url_for('admin.admin_users'))


@admin_bp.route('/users/<int:id>')
@login_required
@admin_required
def admin_user_detail(id):
    """Страница деталей пользователя"""
    user = User.query.get_or_404(id)
    stats = {
        'login_count': SystemLog.query.filter_by(user_id=user.id, action='login').count(),
        'feedback_count': Feedback.query.filter_by(user_id=user.id).count() if Feedback else 0,
        'notifications_count': Notification.query.filter_by(user_id=user.id).count(),
    }
    recent_logs = SystemLog.query.filter_by(user_id=user.id).order_by(SystemLog.created_at.desc()).limit(10).all()
    return render_template('admin/user_detail.html', user=user, stats=stats, recent_logs=recent_logs)


# ============================================================================
# 🔐 УПРАВЛЕНИЕ РОЛЯМИ
# ============================================================================

@admin_bp.route('/roles')
@login_required
@admin_required
def admin_roles():
    """Список ролей"""
    from utils import permissions_ui as PU
    from utils.terminology import get_term
    term = get_term()
    roles = PU.sort_roles(Role.query.all())
    perms = Permission.query.all()
    groups, _other = PU.matrix(perms, roles, term)
    role_info = {}
    for i, r in enumerate(roles):
        secs = [row['label'] for g in groups for row in g['rows'] if row['cells'][i]['kind'] != 'none']
        role_info[r.id] = {'title': _role_title(r), 'sections': secs,
                           'desc': r.description or PU.SYSTEM_DESCRIPTIONS.get(r.name) or 'Описание не указано'}
    return render_template('admin/roles.html', roles=roles, system_roles=PU.SYSTEM_ROLES, role_info=role_info)


def _role_title(role):
    """Название роли по-русски: встроенные — по типу учреждения, свои — как ввели."""
    from utils import permissions_ui as PU
    if role.name in PU.SYSTEM_ROLES:
        return role.display_name
    n = role.name or ''
    return n[:1].upper() + n[1:]


def _role_form(role=None, selected=None, is_system_role=False):
    from utils import permissions_ui as PU
    from utils.terminology import get_term
    groups, other, cols = PU.form_grid(Permission.query.all(), get_term())
    return render_template('admin/role_form.html', role=role, groups=groups, other=other, action_cols=cols,
                           selected_permissions=selected or [], is_system_role=is_system_role,
                           role_title=_role_title(role) if role else '',
                           role_hint=PU.SYSTEM_DESCRIPTIONS.get(role.name) if role else None)


@admin_bp.route('/roles/create', methods=['GET', 'POST'])
@login_required
@admin_required
def admin_create_role():
    """Создание новой роли"""
    if request.method == 'POST':
        name = (request.form.get('name') or '').strip().lower()
        description = (request.form.get('description') or '').strip()
        is_default = request.form.get('is_default') == 'on'
        permission_ids = request.form.getlist('permissions')
        
        if not name or len(name) < 3:
            flash('Название роли должно содержать минимум 3 символа!', 'danger')
            return redirect(url_for('admin.admin_create_role'))
        if Role.query.filter_by(name=name).first():
            flash('Роль с таким названием уже существует!', 'warning')
            return redirect(url_for('admin.admin_create_role'))
        
        new_role = Role(name=name, description=description, is_default=is_default)
        db.session.add(new_role)
        db.session.flush()
        
        for perm_id in permission_ids:
            role_perm = RolePermission(role_id=new_role.id, permission_id=int(perm_id))
            db.session.add(role_perm)
        
        current_user_obj = User.query.get(session['user_id'])
        user_id = current_user_obj.id if current_user_obj else None
        log = SystemLog(
            user_id=user_id, action='create_role', resource_type='role',
            resource_id=new_role.id, details=f'Создана роль: {name}',
            ip_address=request.remote_addr
        )
        db.session.add(log)
        db.session.commit()
        
        send_admin_notification(
            title='🆕 Новая роль',
            message=f'Создана роль: {name}',
            notif_type='success',
            link=url_for('admin.admin_roles', _external=False)
        )
        flash(f'Роль "{name}" создана!', 'success')
        return redirect(url_for('admin.admin_roles'))
    
    return _role_form()


@admin_bp.route('/roles/<int:id>/edit', methods=['GET', 'POST'])
@login_required
@admin_required
def admin_edit_role(id):
    """Редактирование роли"""
    role = Role.query.get_or_404(id)
    system_roles = ['admin', 'teacher', 'methodist', 'dean', 'dispatcher', 'department_head']
    is_system_role = role.name in system_roles
    
    if request.method == 'POST':
        old_name = role.name
        role.description = (request.form.get('description') or '').strip()
        role.is_default = request.form.get('is_default') == 'on'
        
        if not is_system_role:
            new_name = (request.form.get('name') or '').strip().lower()
            if new_name and new_name != old_name:
                if Role.query.filter_by(name=new_name).first():
                    flash('Роль с таким названием уже существует!', 'warning')
                    return redirect(url_for('admin.admin_edit_role', id=id))
                role.name = new_name
        
        permission_ids = request.form.getlist('permissions')
        RolePermission.query.filter_by(role_id=role.id).delete()
        for perm_id in permission_ids:
            role_perm = RolePermission(role_id=role.id, permission_id=int(perm_id))
            db.session.add(role_perm)
        
        current_user_obj = User.query.get(session['user_id'])
        user_id = current_user_obj.id if current_user_obj else None
        log = SystemLog(
            user_id=user_id, action='edit_role', resource_type='role',
            resource_id=role.id, details=f'Изменена роль: {old_name}',
            ip_address=request.remote_addr
        )
        db.session.add(log)
        db.session.commit()
        
        send_admin_notification(
            title='✏️ Роль обновлена',
            message=f'Роль «{_role_title(role)}» обновлена',
            notif_type='info',
            link=url_for('admin.admin_roles', _external=False)
        )
        flash(f'Роль «{_role_title(role)}» сохранена', 'success')
        return redirect(url_for('admin.admin_roles'))
    
    return _role_form(role, [p.id for p in role.permissions], is_system_role)


@admin_bp.route('/roles/<int:id>/delete', methods=['POST'])
@login_required
@admin_required
def admin_delete_role(id):
    """Удаление роли"""
    role = Role.query.get_or_404(id)
    system_roles = ['admin', 'teacher', 'methodist', 'dean', 'dispatcher', 'department_head']
    
    if role.name in system_roles:
        flash('❌ Системные роли нельзя удалять!', 'danger')
        return redirect(url_for('admin.admin_roles'))
    
    users_count = User.query.filter_by(role=role.name).count()
    if users_count > 0:
        flash(f'Нельзя удалить роль, к которой привязано {users_count} пользователей!', 'danger')
        return redirect(url_for('admin.admin_roles'))
    
    role_name = _role_title(role)
    RolePermission.query.filter_by(role_id=role.id).delete()
    
    current_user_obj = User.query.get(session['user_id'])
    user_id = current_user_obj.id if current_user_obj else None
    log = SystemLog(
        user_id=user_id, action='delete_role', resource_type='role',
        resource_id=role.id, details=f'Удалена роль: {role_name}',
        ip_address=request.remote_addr
    )
    db.session.add(log)
    db.session.delete(role)
    db.session.commit()
    
    send_admin_notification(
        title='🗑️ Роль удалена',
        message=f'Роль «{role_name}» удалена',
        notif_type='warning',
        link=url_for('admin.admin_roles', _external=False)
    )
    flash(f'Роль «{role_name}» удалена', 'success')
    return redirect(url_for('admin.admin_roles'))


# ============================================================================
# 🔐 УПРАВЛЕНИЕ РАЗРЕШЕНИЯМИ
# ============================================================================

@admin_bp.route('/permissions')
@login_required
@admin_required
def admin_permissions():
    """Права ролей: таблица «раздел × роль» по-русски (3.7.21)."""
    from utils import permissions_ui as PU
    from utils.terminology import get_term
    roles = PU.sort_roles(Role.query.all())
    groups, other = PU.matrix(Permission.query.all(), roles, get_term())
    users_count = dict(db.session.query(User.role_id, db.func.count(User.id))
                       .filter(User.is_active.isnot(False)).group_by(User.role_id).all())
    return render_template('admin/permissions.html', roles=roles, groups=groups, other=other,
                           role_names={r.id: _role_title(r) for r in roles}, users_count=users_count)


@admin_bp.route('/permissions/create', methods=['GET', 'POST'])
@login_required
@admin_required
def admin_create_permission():
    """Создание нового разрешения"""
    if request.method == 'POST':
        name = (request.form.get('name') or '').strip().lower()
        description = (request.form.get('description') or '').strip()
        category = (request.form.get('category') or 'general').strip()
        if len(description) < 3:
            flash('Напишите, что разрешает право (не короче 3 знаков)', 'danger')
            return redirect(url_for('admin.admin_create_permission'))
        if not name:
            import re as _re
            nums = [int(n[7:]) for (n,) in db.session.query(Permission.name).filter(Permission.name.like('custom_%')).all()
                    if _re.fullmatch(r'custom_\d+', n or '')]
            name = f'custom_{max(nums, default=0) + 1}'
        if len(name) < 3:
            flash('Код права — не короче 3 знаков', 'danger')
            return redirect(url_for('admin.admin_create_permission'))
        if Permission.query.filter_by(name=name).first():
            flash('Разрешение с таким названием уже существует!', 'warning')
            return redirect(url_for('admin.admin_create_permission'))
        
        new_perm = Permission(name=name, description=description, category=category)
        db.session.add(new_perm)
        
        log = SystemLog(
            user_id=session['user_id'], action='create_permission', resource_type='permission',
            resource_id=new_perm.id, details=f'Создано разрешение: {name}',
            ip_address=request.remote_addr
        )
        db.session.add(log)
        db.session.commit()
        
        send_admin_notification(
            title='🔐 Новое разрешение',
            message=f'Добавлено право: {description}',
            notif_type='success',
            link=url_for('admin.admin_permissions', _external=False)
        )
        flash(f'Право «{description}» добавлено', 'success')
        return redirect(url_for('admin.admin_permissions'))
    
    return render_template('admin/permission_form.html', permission=None)


@admin_bp.route('/permissions/<int:id>/delete', methods=['POST'])
@login_required
@admin_required
def admin_delete_permission(id):
    """Удаление разрешения"""
    permission = Permission.query.get_or_404(id)
    
    if permission.roles:
        flash('Нельзя удалить разрешение, которое назначено ролям!', 'danger')
        return redirect(url_for('admin.admin_permissions'))
    
    perm_name = permission.name
    from utils.permissions_ui import perm_label as _pl
    perm_label = _pl(permission)
    log = SystemLog(
        user_id=session['user_id'], action='delete_permission', resource_type='permission',
        resource_id=permission.id, details=f'Удалено разрешение: {perm_name}',
        ip_address=request.remote_addr
    )
    db.session.add(log)
    
    try:
        db.session.delete(permission)
        db.session.commit()
        send_admin_notification(
            title='🗑️ Разрешение удалено',
            message=f'Право «{perm_label}» удалено',
            notif_type='warning',
            link=url_for('admin.admin_permissions', _external=False)
        )
        flash(f'Право «{perm_label}» удалено', 'success')
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f'Error deleting permission {id}: {e}')
        flash('Ошибка при удалении разрешения!', 'danger')
    
    return redirect(url_for('admin.admin_permissions'))


# ============================================================================
# ⚙️ НАСТРОЙКИ СИСТЕМЫ — ПО РАЗДЕЛАМ
# ============================================================================

@admin_bp.route('/settings/study-year', methods=['POST'])
@login_required
@admin_required
def study_year_save():
    """Учебный год: границы семестров и день перехода на следующий год (3.7.24)."""
    from utils import study_year as SYR
    errs = SYR.save(request.form, session.get('user_id'))
    if errs:
        for e in errs:
            flash(e, 'danger')
    else:
        c = SYR.current()
        db.session.add(SystemLog(user_id=session['user_id'], action='update_settings',
                                 details='Учебный год: ' + ', '.join(f'{k}={request.form.get(k)}' for k in SYR.DEFAULTS),
                                 ip_address=request.remote_addr))
        db.session.commit()
        flash(f'Учебный год сохранён: сейчас {c["year_slash"]}, '
              + ('осенний' if c['semester'] == 'autumn' else 'весенний') + ' семестр', 'success')
    return redirect(url_for('admin.settings') + '#academic-tab')


@admin_bp.route('/settings/section/<section>', methods=['POST'])
@login_required
@admin_required
def settings_section(section):
    """Сохранение настроек конкретного раздела"""
    
    SECTIONS = {
        'email': ['smtp_enabled', 'smtp_server', 'smtp_port', 'smtp_use_tls',
                  'smtp_username', 'smtp_password', 'smtp_sender_name', 'smtp_reply_to'],
        'academic': ['school_period_system'],      # 3.7.24: год и семестры — admin.study_year_save
        'system': ['system_name', 'timezone', 'language', 'session_timeout',
                   'log_retention_days', 'max_upload_mb', 'maintenance_mode'],
        'notifications': ['notify_new_user', 'notify_gradesheet_signed',
                          'notify_schedule_changed', 'notify_critical_errors',
                          'enable_inapp_notifications', 'notification_sound'],
        'backup': ['auto_backup_enabled', 'backup_frequency', 'backup_time', 'backup_retention'],
        'security': ['password_policy', 'password_expiry_days', 'max_login_attempts',
                     'enable_2fa', 'audit_log_enabled'],
        # ✅ НОВЫЙ РАЗДЕЛ: Удалённый сервер обращений
        'remote_feedback': [
            'remote_feedback_api_url',
            'remote_feedback_api_key', 
            'remote_feedback_timeout',
            'remote_feedback_enabled',
            'remote_feedback_mode',
            'remote_feedback_send_timezone',
        ],
    }
    
    if section not in SECTIONS:
        flash('❌ Неверный раздел настроек', 'danger')
        return redirect(url_for('admin.settings'))
    
    # Булевы ключи (true/false)
    BOOL_KEYS = {
        'smtp_enabled', 'smtp_use_tls', 'maintenance_mode', 'auto_backup_enabled',
        'enable_2fa', 'audit_log_enabled', 'notify_new_user', 'notify_gradesheet_signed',
        'notify_schedule_changed', 'notify_critical_errors',
        'enable_inapp_notifications', 'notification_sound',
        # ✅ Настройки удалённого сервера (булевы)
        'remote_feedback_enabled',
        'remote_feedback_send_timezone',
    }
    
    # Целочисленные ключи с валидацией диапазона
    INT_KEYS = {
        'smtp_port': (1, 65535),
        'max_hours': (1, 100),
        'max_upload_mb': (1, 500),
        'session_timeout': (5, 1440),
        'log_retention_days': (1, 3650),
        'min_students_group': (1, 100),
        'max_students_group': (1, 200),
        'password_expiry_days': (0, 365),
        'max_login_attempts': (1, 50),
        'backup_retention': (1, 3650),
        # ✅ Настройки удалённого сервера (целые числа)
        'remote_feedback_timeout': (5, 300),
    }
    
    changed = []
    errors = []
    
    for key in SECTIONS[section]:
        form_key = f'setting_{key}'
        
        # Обработка булевых значений
        if key in BOOL_KEYS:
            raw = request.form.get(form_key, 'off')
            new_value = 'true' if raw.lower() in ('on', 'true', '1', 'yes') else 'false'
        
        # Обработка целочисленных значений с валидацией
        elif key in INT_KEYS:
            raw = request.form.get(form_key, '').strip()
            if not raw:
                continue
            try:
                int_val = int(raw)
            except ValueError:
                errors.append(f'{key}: ожидается целое число')
                continue
            mn, mx = INT_KEYS[key]
            if not (mn <= int_val <= mx):
                errors.append(f'{key}: значение должно быть от {mn} до {mx}')
                continue
            new_value = str(int_val)
        
        # Обработка строковых значений
        else:
            if form_key not in request.form:
                continue
            new_value = request.form[form_key].strip()
            # Не перезаписывать секретные поля пустой строкой
            if not new_value and key in ('remote_feedback_api_key', 'smtp_password'):
                continue
        
        # Сохранение в БД
        try:
            setting = SystemSetting.query.filter_by(key=key).first()
            if setting:
                if setting.value != new_value:
                    setting.value = new_value
                    setting.updated_at = datetime.now(timezone.utc)
                    if hasattr(setting, 'updated_by'):
                        setting.updated_by = session.get('user_id')
                    db.session.add(setting)
                    changed.append(key)
            else:
                kwargs = dict(key=key, value=new_value, description=f'Настройка: {key}')
                if hasattr(SystemSetting, 'category'):
                    kwargs['category'] = _get_category_for_key(key)
                if hasattr(SystemSetting, 'value_type'):
                    if key in BOOL_KEYS:
                        kwargs['value_type'] = 'bool'
                    elif key in INT_KEYS:
                        kwargs['value_type'] = 'int'
                    else:
                        kwargs['value_type'] = 'string'
                if hasattr(SystemSetting, 'created_by'):
                    kwargs['created_by'] = session.get('user_id')
                db.session.add(SystemSetting(**kwargs))
                changed.append(key)
        except Exception as e:
            errors.append(f'{key}: {e}')
            current_app.logger.error(f'[settings] Error saving {key}: {e}')
    
    # Обработка ошибок
    if errors:
        db.session.rollback()
        for err in errors:
            flash(f'⚠️ {err}', 'warning')
        return redirect(url_for('admin.settings') + f'#{section}-tab')
    
    # Успешное сохранение
    if changed:
        try:
            db.session.commit()
            _audit_settings(section, changed)
            
            section_names = {
                'email': '📧 Email', 
                'academic': '📅 Учебный процесс',
                'system': '⚙️ Система', 
                'notifications': '🔔 Уведомления',
                'backup': '💾 Резервные копии', 
                'security': '🔐 Безопасность',
                # ✅ Название нового раздела
                'remote_feedback': '🌐 Сервер обращений',
            }
            flash(f'✅ Раздел "{section_names.get(section, section)}": сохранено {len(changed)} изменений', 'success')
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(f'[settings] Commit error: {e}')
            flash('❌ Ошибка при сохранении в базу данных', 'danger')
    else:
        flash('ℹ️ Нет изменений для сохранения', 'info')
    
    return redirect(url_for('admin.settings') + f'#{section}-tab')


@admin_bp.route('/settings', methods=['GET'])
@login_required
@admin_required
def settings():
    """Отображение страницы настроек (только GET)"""
    all_settings = SystemSetting.query.all()
    settings_dict = {s.key: _coerce_value(s) for s in all_settings}
    
    # ✅ ДОБАВЛЯЕМ ЗНАЧЕНИЯ ПО УМОЛЧАНИЮ
    defaults = {
        # 🌐 Удалённый сервер обращений
        'remote_feedback_api_url': '',
        'remote_feedback_api_key': '',
        'remote_feedback_timeout': '30',
        'remote_feedback_enabled': 'false',
        'remote_feedback_mode': 'sync',
        'remote_feedback_send_timezone': 'true',
        'remote_feedback_queue_path': 'instance/feedback_queue',
        
        # 📧 Email
        'smtp_enabled': 'false',
        'smtp_server': 'smtp.yandex.ru',
        'smtp_port': '465',
        'smtp_use_tls': 'true',
        'smtp_username': '',
        'smtp_sender_name': 'Учебный План',
        
        # 📅 Учебный процесс
        'academic_year': '2023-2024',
        'semester': get_default_semester(),
        'max_hours': '30',
        'min_students_group': '15',
        'max_students_group': '30',
        'grading_scale': '5',
        
        # ⚙️ Система
        'system_name': 'Учебный План',
        'timezone': 'Europe/Moscow',
        'language': 'ru',
        'session_timeout': '120',
        'log_retention_days': '90',
        'max_upload_mb': '10',
        'maintenance_mode': 'false',
        
        # 🔔 Уведомления
        'notify_new_user': 'true',
        'notify_gradesheet_signed': 'true',
        'notify_schedule_changed': 'true',
        'enable_inapp_notifications': 'true',
        
        # 💾 Резервные копии
        'auto_backup_enabled': 'true',
        'backup_frequency': 'daily',
        'backup_time': '02:00',
        'backup_retention': '30',
        
        # 🔐 Безопасность
        'password_policy': 'basic',
        'password_expiry_days': '90',
        'max_login_attempts': '5',
        'enable_2fa': 'false',
    }
    
    for key, default_value in defaults.items():
        if key not in settings_dict:
            settings_dict[key] = default_value
    
    # Путь к БД
    db_uri = current_app.config.get('SQLALCHEMY_DATABASE_URI', '')
    if db_uri.startswith('sqlite:///'):
        db_relative = db_uri.replace('sqlite:///', '')
        if not os.path.isabs(db_relative):
            db_path = Path(current_app.instance_path) / db_relative
        else:
            db_path = Path(db_relative)
    else:
        db_path = Path('school.db')
    
    last_backup = SystemSetting.query.filter_by(key='last_backup_time').first()
    
    # Определяем тариф из настроек лицензии
    license_plan = 'self_hosted'
    try:
        plan_setting = SystemSetting.query.filter_by(key='license_plan').first()
        if plan_setting and plan_setting.value:
            license_plan = plan_setting.value
        else:
            import os as _os
            license_plan = _os.environ.get('LICENSE_PLAN', 'self_hosted')
    except Exception:
        pass
    from utils.email import _is_cloud_plan
    is_cloud = _is_cloud_plan()

    from utils.ls_url import is_internal as _ls_is_internal, public_url as _ls_public_url
    _ls_cur = str(settings_dict.get('remote_feedback_api_url') or '')
    _ls_internal = _ls_is_internal(_ls_cur)
    _ls_public = _ls_public_url(_ls_cur)
    try:
        from utils.study_year import overview as _sy_overview
        _sy = _sy_overview()
    except Exception as _e:
        current_app.logger.warning(f'Учебный год: {_e}')
        _sy = None
    return render_template('admin/settings.html',
        study_year=_sy,
        settings_dict=settings_dict,
        last_backup_date=last_backup.value if last_backup else None,
        db_size=f'{db_path.stat().st_size / 1024 / 1024:.2f} MB' if db_path.exists() else None,
        license_plan=license_plan,
        is_cloud=is_cloud,
        ls_internal=_ls_internal,
        ls_public=_ls_public,
    )

@admin_bp.route('/settings/logo', methods=['POST'])
@login_required
@admin_required
def settings_logo():
    """Загрузка/удаление логотипа организации."""
    action = request.form.get('action', 'upload')
    if action == 'remove':
        try:
            setting = SystemSetting.query.filter_by(key='org_logo_url').first()
            if setting:
                setting.value = ''
                db.session.commit()
            flash('✅ Логотип удалён', 'success')
        except Exception as e:
            current_app.logger.error(f'[settings_logo] remove error: {e}')
            flash('❌ Ошибка при удалении логотипа', 'danger')
        return redirect(url_for('admin.settings') + '#general-tab')
    logo_file = request.files.get('logo_file')
    if not logo_file or not logo_file.filename:
        flash('❌ Файл не выбран', 'danger')
        return redirect(url_for('admin.settings') + '#general-tab')
    ext = logo_file.filename.rsplit('.', 1)[-1].lower() if '.' in logo_file.filename else ''
    if ext not in ('png', 'jpg', 'jpeg', 'svg', 'webp'):
        flash('❌ Поддерживаются только PNG, JPG, SVG, WEBP', 'danger')
        return redirect(url_for('admin.settings') + '#general-tab')
    try:
        import time as _time_logo
        upload_dir = os.path.join(current_app.static_folder, 'org-assets')
        os.makedirs(upload_dir, exist_ok=True)
        fname_disk = f'logo_{int(_time_logo.time())}.{ext}'
        save_path = os.path.join(upload_dir, fname_disk)
        logo_file.save(save_path)
        if ext != 'svg':
            try:
                from PIL import Image
                img = Image.open(save_path)
                if img.mode in ('RGBA', 'P') and ext in ('jpg', 'jpeg'):
                    img = img.convert('RGB')
                img.thumbnail((512, 512))
                img.save(save_path, optimize=True)
            except Exception as e:
                current_app.logger.warning(f'[settings_logo] resize skipped: {e}')
        logo_url = url_for('static', filename=f'org-assets/{fname_disk}')
        setting = SystemSetting.query.filter_by(key='org_logo_url').first()
        if setting:
            setting.value = logo_url
        else:
            db.session.add(SystemSetting(key='org_logo_url', value=logo_url,
                                          description='URL логотипа организации',
                                          category='system'))
        db.session.commit()
        flash('✅ Логотип загружен', 'success')
    except Exception as e:
        current_app.logger.error(f'[settings_logo] upload error: {e}')
        flash('❌ Ошибка при загрузке логотипа', 'danger')
    return redirect(url_for('admin.settings') + '#general-tab')

# Настройки, которые задаёт сервер лицензий; менять их из интерфейса инстанса нельзя
PROTECTED_SETTING_KEYS = {'institution_type'}


@admin_bp.route('/settings/add', methods=['POST'])
@login_required
@admin_required
def add_setting():
    """Добавление новой настройки"""
    key = (request.form.get('key') or '').strip()
    value = (request.form.get('value') or '').strip()
    description = (request.form.get('description') or '').strip()
    category = (request.form.get('category') or 'general').strip()
    
    if not key or not value:
        flash('Ключ и значение обязательны!', 'danger')
        return redirect(url_for('admin.settings'))
    if key.lower() in PROTECTED_SETTING_KEYS:
        flash('Эту настройку нельзя менять из инстанса — она задаётся при подключении.', 'danger')
        return redirect(url_for('admin.settings'))
    if SystemSetting.query.filter_by(key=key).first():
        flash('Настройка с таким ключом уже существует!', 'warning')
        return redirect(url_for('admin.settings'))
    
    kwargs = dict(key=key, value=value, description=description)
    if hasattr(SystemSetting, 'category'):
        kwargs['category'] = category
    
    new_setting = SystemSetting(**kwargs)
    db.session.add(new_setting)
    _audit_settings('manual', [key])
    db.session.commit()
    
    flash('Настройка добавлена!', 'success')
    return redirect(url_for('admin.settings'))


@admin_bp.route('/settings/test-email', methods=['POST'])
@login_required
@admin_required
@csrf.exempt
def test_email():
    """Тестовое письмо: проверяет сохранённые настройки почты и объясняет ошибку."""
    import re as _re
    data = request.get_json(silent=True) or {}
    to = (data.get('email') or '').strip()
    if not _re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', to):
        return jsonify({'status': 'error', 'message': 'Укажите адрес, на который отправить тестовое письмо'}), 400
    from utils.email import _is_cloud_plan, send_email, smtp_send, html_to_text
    now = datetime.now(timezone.utc).strftime('%d.%m.%Y %H:%M UTC')
    try:
        html = render_template('emails/admin_notification.html', title='Тестовое письмо',
                               message=f'Почта настроена правильно: это письмо отправлено из Учебного Плана 360° ({now}).',
                               notif_type='success', link=None)
    except Exception:
        html = f'<p>Почта настроена правильно: это письмо отправлено из Учебного Плана 360° ({now}).</p>'
    subject = 'Тестовое письмо — Учебный План 360°'
    try:
        if _is_cloud_plan():
            ok, err = send_email(subject, [to], html_body=html, text_body=html_to_text(html)), \
                      'Сервер лицензий не отправил письмо. Напишите в поддержку.'
        else:
            ok, err = smtp_send(subject, [to], html, html_to_text(html))
    except Exception as e:
        current_app.logger.error(f'Test email error: {e}')
        ok, err = False, f'Ошибка: {e}'
    if ok:
        current_app.logger.info(f'Тестовое письмо отправлено на {to}')
        return jsonify({'status': 'ok', 'message': f'Письмо отправлено на {to}. Если его нет во «Входящих» '
                                                   f'через минуту — проверьте «Спам».'})
    return jsonify({'status': 'error', 'message': err}), 200


# ============================================================================
# 📡 API: АКТИВНОСТЬ ПОЛЬЗОВАТЕЛЯ
# ============================================================================

@admin_bp.route('/api/activity/heartbeat', methods=['GET', 'POST'])
@login_required
@csrf.exempt
def activity_heartbeat():
    """API: обновить активность пользователя"""
    try:
        if 'user_id' in session:
            data = request.get_json(silent=True) or {}
            try:
                from models import UserActivity
                UserActivity.update_activity(session['user_id'], data.get('page', request.path))
            except Exception as e:
                current_app.logger.debug(f'UserActivity update error (ignored): {e}')
            return jsonify({'status': 'ok', 'timestamp': datetime.now(timezone.utc).isoformat()}), 200
    except Exception as e:
        current_app.logger.debug(f'Heartbeat error (ignored): {e}')
    return jsonify({'status': 'ok'}), 200


# ============================================================================
# 📋 ЖУРНАЛ СОБЫТИЙ
# ============================================================================

@admin_bp.route('/logs')
@login_required
@admin_required
def logs():
    """Журнал событий"""
    page = request.args.get('page', 1, type=int)
    action_filter = request.args.get('action', '')
    query = SystemLog.query
    if action_filter:
        query = query.filter(SystemLog.action.ilike(f'%{action_filter}%'))
    
    logs_paginated = query.order_by(SystemLog.created_at.desc()).paginate(page=page, per_page=50)
    actions = [a[0] for a in db.session.query(SystemLog.action.distinct()).all() if a[0]]
    
    return render_template('admin/logs.html', logs=logs_paginated, actions=actions, action_filter=action_filter)


# ============================================================================
# 💾 РЕЗЕРВНОЕ КОПИРОВАНИЕ
# ============================================================================

@admin_bp.route('/backup', methods=['GET', 'POST'])
@login_required
@admin_required
def backup():
    """Резервные копии (3.7.22): состояние, автокопия, список всех копий с типами."""
    from utils import backups as BK
    from utils.demo import is_demo
    if request.method == 'POST':
        try:
            f = BK.make_backup('school_backup_')
        except Exception as e:
            flash(f'Копия не создана: {e}', 'danger')
            return redirect(url_for('admin.backup'))
        db.session.add(SystemLog(user_id=session['user_id'], action='create_backup',
                                 details=f'Создана копия {f.name}', ip_address=request.remote_addr))
        db.session.commit()
        flash(f'Копия базы создана ({BK.human_size(f.stat().st_size)})', 'success')
        return redirect(url_for('admin.backup'))
    now = datetime.now()
    items = BK.list_backups()
    for it in items:
        it['ago'] = BK.ago(it['mtime'], now)
        it['when'] = it['mtime'].strftime('%d.%m.%Y %H:%M')
        it['hsize'] = BK.human_size(it['size'])
    live = BK.db_path()
    d = BK.backup_dir()
    cfg = BK.auto_settings()
    last = items[0] if items else None
    age_h = (now - last['mtime']).total_seconds() / 3600 if last else None
    state = 'none' if last is None else 'ok' if age_h <= 26 else 'old' if age_h <= 24 * 8 else 'bad'
    try:
        free = shutil.disk_usage(d).free
    except OSError:
        free = None
    return render_template('admin/backup.html', items=items, last=last, state=state, auto=cfg,
                           next_auto=BK.next_slot(cfg, now) if cfg['enabled'] else None,
                           auto_count=sum(1 for x in items if x['kind'] == 'auto'),
                           db_size=BK.human_size(live.stat().st_size) if live and live.exists() else '—',
                           used=BK.human_size(sum(x['size'] for x in items)), free=BK.human_size(free) if free is not None else '—',
                           upload_limit=BK.human_size(BK.upload_limit()),
                           demo=is_demo())


@admin_bp.route('/backup/auto', methods=['POST'])
@login_required
@admin_required
def backup_auto():
    """Настройки автокопии (те же, что в «Настройки → Резервные копии»)."""
    import re as _re
    from models import SystemSetting
    vals = {'auto_backup_enabled': 'true' if request.form.get('enabled') else 'false',
            'backup_frequency': request.form.get('freq') if request.form.get('freq') in ('daily', 'weekly', 'monthly') else 'daily',
            'backup_time': (request.form.get('time') or '02:00').strip()[:5],
            'backup_retention': str(max(1, min(request.form.get('keep', type=int) or 30, 365)))}
    if not _re.fullmatch(r'([01]\d|2[0-3]):[0-5]\d', vals['backup_time']):
        vals['backup_time'] = '02:00'
    for k, v in vals.items():
        row = SystemSetting.query.filter_by(key=k).first()
        if row:
            row.value = v
        else:
            db.session.add(SystemSetting(key=k, value=v))
    db.session.add(SystemLog(user_id=session['user_id'], action='update_settings',
                             details='Автокопия: ' + ', '.join(f'{k}={v}' for k, v in vals.items()), ip_address=request.remote_addr))
    db.session.commit()
    current_app._get_current_object()._autobk_next_check = None
    flash('Автокопия включена' if vals['auto_backup_enabled'] == 'true' else 'Автокопия выключена', 'success')
    return redirect(url_for('admin.backup'))


@admin_bp.route('/backup/upload', methods=['POST'])
@csrf.exempt
@login_required
@admin_required
def backup_upload():
    """Загрузить копию из файла (например, с другого сервера). Восстановление — отдельной кнопкой.
    Копия бывает больше общего лимита загрузки (16 МБ): лимит поднимается до 2 ГБ только здесь, поэтому
    токен формы проверяется уже после этого, вручную."""
    from flask_wtf.csrf import validate_csrf
    from utils import backups as BK
    try:
        request.max_content_length = BK.UPLOAD_MAX
    except Exception:
        pass
    if current_app.config.get('WTF_CSRF_ENABLED', True):
        try:
            validate_csrf(request.form.get('csrf_token'))
        except Exception:
            flash('Страница устарела — обновите её и загрузите файл ещё раз', 'warning')
            return redirect(url_for('admin.backup'))
    fs = request.files.get('file')
    if not fs or not fs.filename:
        flash('Выберите файл копии (.db)', 'warning')
        return redirect(url_for('admin.backup'))
    try:
        name, info = BK.accept_upload(fs)
    except Exception as e:
        flash(f'Файл не принят: {e}', 'danger')
        return redirect(url_for('admin.backup'))
    db.session.add(SystemLog(user_id=session['user_id'], action='upload_backup',
                             details=f'Загружена копия {name} ({info})', ip_address=request.remote_addr))
    db.session.commit()
    flash(f'Копия загружена ({info}). Чтобы вернуть систему к ней, нажмите «Восстановить» в списке.', 'success')
    return redirect(url_for('admin.backup'))


@admin_bp.route('/backup/download/<filename>')
@login_required
@admin_required
def backup_download(filename):
    """Скачать копию"""
    from utils import backups as BK
    f = BK.backup_dir() / Path(filename).name
    if BK.is_backup_name(filename) and f.exists():
        db.session.add(SystemLog(user_id=session['user_id'], action='download_backup',
                                 details=f'Скачана копия {filename}', ip_address=request.remote_addr))
        db.session.commit()
        return send_file(f, as_attachment=True, download_name=filename)
    flash('Копия не найдена', 'danger')
    return redirect(url_for('admin.backup'))


@admin_bp.route('/backup/delete/<filename>', methods=['POST'])
@login_required
@admin_required
def backup_delete(filename):
    """Удалить копию"""
    from utils import backups as BK
    f = BK.backup_dir() / Path(filename).name
    if BK.is_backup_name(filename) and f.exists():
        f.unlink()
        db.session.add(SystemLog(user_id=session['user_id'], action='delete_backup',
                                 details=f'Удалена копия {filename}', ip_address=request.remote_addr))
        db.session.commit()
        flash('Копия удалена', 'success')
    else:
        flash('Копия не найдена', 'danger')
    return redirect(url_for('admin.backup'))


@admin_bp.route('/backup/restore/<filename>', methods=['POST'])
@login_required
@admin_required
def backup_restore(filename):
    """Вернуть базу к копии. Текущая база сначала сохраняется как «Перед восстановлением»."""
    from utils import backups as BK
    if request.form.get('confirm') != '1':
        flash('Подтвердите восстановление', 'warning')
        return redirect(url_for('admin.backup'))
    uid, ip = session.get('user_id'), request.remote_addr
    try:
        safety, added = BK.restore(Path(filename).name)
    except Exception as e:
        db.session.rollback()
        flash(f'База не восстановлена: {e}. Текущие данные не изменились.', 'danger')
        return redirect(url_for('admin.backup'))
    try:
        exists = uid and db.session.get(User, uid) is not None
        db.session.add(SystemLog(user_id=uid if exists else None, action='restore_backup',
                                 details=f'Восстановлено из {filename}; прежняя база — {safety}', ip_address=ip))
        db.session.commit()
    except Exception:
        db.session.rollback()
    send_admin_notification(title='🔄 База данных восстановлена',
                            message=f'Из копии {filename}. Прежняя база сохранена как {safety}',
                            notif_type='danger', link=url_for('admin.backup', _external=False))
    flash(f'База возвращена к копии. Прежняя база сохранена — она первая в списке «Перед восстановлением».'
          + (' Копия была из старой версии — недостающие поля добавлены.' if added else ''), 'success')
    return redirect(url_for('admin.backup'))


@admin_bp.before_app_request
def _auto_backup_tick():
    """Автокопия по расписанию из настроек (проверка раз в 5 минут, сама копия — в фоне)."""
    if current_app.testing or request.endpoint in (None, 'static'):
        return None
    try:
        from utils import backups as BK
        BK.maybe_auto(current_app._get_current_object())
    except Exception as e:
        current_app.logger.warning(f'Автокопия: {e}')
    return None


# ============================================================================
# 🏛️ ФАКУЛЬТЕТЫ И КАФЕДРЫ
# ============================================================================

def _faculty_branch_from_form(current=None):
    """3.7.16: филиал отделения. Сотрудник филиала — всегда свой филиал; головной — из формы."""
    from utils import branches as _B
    from models import Branch as _Br
    lb = _B.locked_branch_id()
    if lb is not None:
        return lb
    if 'branch_id' not in request.form:
        sc = _B.scope()
        return sc if isinstance(sc, int) and sc > 0 else current
    bid = request.form.get('branch_id', type=int)
    return bid if bid and db.session.get(_Br, bid) else None


@admin_bp.route('/faculties')
@admin_bp.route('/otdeleniya')
@admin_bp.route('/fakultety')
@admin_bp.route('/paralleli')
@login_required
@admin_required
def faculties():
    """Список факультетов"""
    return render_template('admin/faculties.html', faculties=Faculty.query.order_by(Faculty.name).all())


@admin_bp.route('/faculties/create', methods=['GET', 'POST'])
@admin_bp.route('/otdeleniya/sozdat', methods=['GET', 'POST'])
@admin_bp.route('/fakultety/sozdat', methods=['GET', 'POST'])
@admin_bp.route('/paralleli/sozdat', methods=['GET', 'POST'])
@login_required
@admin_required
def create_faculty():
    """Создание факультета"""
    if request.method == 'POST':
        name = (request.form.get('name') or '').strip()
        short_name = (request.form.get('short_name') or '').strip()
        description = (request.form.get('description') or '').strip()
        dean_id = request.form.get('dean_id') or None
        
        if not name:
            flash('Название факультета обязательно!', 'danger')
            return redirect(get_structure_url('faculty_create'))
        _bid = _faculty_branch_from_form()
        if Faculty.query.filter_by(name=name, branch_id=_bid).first():
            flash(f'{get_term()["faculty"]} с таким названием уже существует!', 'warning')
            return redirect(get_structure_url('faculty_create'))
        
        faculty = Faculty(name=name, short_name=short_name, description=description, dean_id=dean_id, branch_id=_bid)
        db.session.add(faculty)
        db.session.commit()
        
        send_admin_notification(title=f'🏛️ Новый {get_term()["faculty"].lower()}', message=f'Создан {get_term()["faculty"].lower()}: {name}',
                               notif_type='success', link=get_structure_url('faculty_edit', id=faculty.id))
        flash(f'{get_term()["faculty"]} "{name}" создан!', 'success')
        return redirect(get_structure_url('faculties'))
    
    return render_template('admin/faculty_form.html', faculty=None, deans=Teacher.query.order_by(Teacher.name).all())


@admin_bp.route('/faculties/<int:id>/edit', methods=['GET', 'POST'])
@admin_bp.route('/otdeleniya/<int:id>/redaktirovat', methods=['GET', 'POST'])
@admin_bp.route('/fakultety/<int:id>/redaktirovat', methods=['GET', 'POST'])
@admin_bp.route('/paralleli/<int:id>/redaktirovat', methods=['GET', 'POST'])
@login_required
@admin_required
def edit_faculty(id):
    """Редактирование факультета"""
    faculty = Faculty.query.get_or_404(id)
    if request.method == 'POST':
        old_name = faculty.name
        faculty.name = (request.form.get('name') or '').strip()
        faculty.short_name = (request.form.get('short_name') or '').strip()
        faculty.description = (request.form.get('description') or '').strip()
        faculty.dean_id = request.form.get('dean_id') or None
        if 'branch_id' in request.form:
            faculty.branch_id = _faculty_branch_from_form(faculty.branch_id)
        db.session.commit()
        
        if old_name != faculty.name:
            send_admin_notification(title=f'✏️ {get_term()["faculty"]} обновлён', message=f'{old_name} → {faculty.name}',
                                   notif_type='info', link=get_structure_url('faculty_edit', id=faculty.id))
        flash(f'{get_term()["faculty"]} обновлён!', 'success')
        return redirect(get_structure_url('faculties'))
    
    return render_template('admin/faculty_form.html', faculty=faculty, deans=Teacher.query.order_by(Teacher.name).all())


@admin_bp.route('/faculties/<int:id>/delete', methods=['POST'])
@admin_bp.route('/otdeleniya/<int:id>/udalit', methods=['POST'])
@admin_bp.route('/fakultety/<int:id>/udalit', methods=['POST'])
@admin_bp.route('/paralleli/<int:id>/udalit', methods=['POST'])
@login_required
@admin_required
def delete_faculty(id):
    """Удаление факультета"""
    faculty = Faculty.query.get_or_404(id)
    if faculty.departments.count() > 0 or faculty.groups.count() > 0:
        flash(f'Нельзя удалить {get_term()["faculty"].lower()}, к которому привязаны {get_term()["departments"].lower()} или {get_term()["groups"].lower()}!', 'danger')
        return redirect(get_structure_url('faculties'))
    
    faculty_name = faculty.name
    db.session.delete(faculty)
    db.session.commit()
    send_admin_notification(title=f'🗑️ {get_term()["faculty"]} удалён', message=f'{get_term()["faculty"]} "{faculty_name}" удалён',
                           notif_type='warning', link=get_structure_url('faculties'))
    flash(f'{get_term()["faculty"]} удалён!', 'success')
    return redirect(get_structure_url('faculties'))


@admin_bp.route('/departments')
@admin_bp.route('/otdely')
@admin_bp.route('/kafedry')
@admin_bp.route('/paralleli-gruppy')
@login_required
@admin_required
def departments():
    """Список кафедр (3.7.52): по факультетам, поиск, правка в окне, объединение дублей, удаление."""
    import re as _re
    from sqlalchemy import func
    faculty_id = request.args.get('faculty_id', type=int)
    query = Department.query
    if faculty_id:
        query = query.filter_by(faculty_id=faculty_id)
    departments = query.outerjoin(Faculty).order_by(Faculty.name, Department.name).all()
    faculties = Faculty.query.order_by(Faculty.name).all()
    selected_faculty_obj = Faculty.query.get(faculty_id) if faculty_id else None
    n_teach = dict(db.session.query(Teacher.department_id, func.count(Teacher.id)).group_by(Teacher.department_id).all())
    n_subj = dict(db.session.query(Subject.department_id, func.count(Subject.id)).group_by(Subject.department_id).all())
    norm = lambda x: _re.sub(r'\s+', ' ', _re.sub(r'^кафедра\s+', '', (x or '').strip().lower().replace('ё', 'е')))
    groups = {}
    for d in departments:
        groups.setdefault((d.faculty_id, norm(d.name)), []).append(d)
    dup_ids = {d.id for g in groups.values() if len(g) > 1 for d in g}
    dups = [g for g in groups.values() if len(g) > 1]
    teachers = Teacher.query.order_by(Teacher.name).all()
    sections, idx = [], {}
    for d in departments:                                   # уже отсортированы по названию факультета
        if d.faculty_id not in idx:
            idx[d.faculty_id] = len(sections)
            sections.append((d.faculty, []))
        sections[idx[d.faculty_id]][1].append(d)
    data = {
        'depts': [{'id': d.id, 'name': d.name, 'short': d.short_name or '', 'faculty_id': d.faculty_id, 'head_id': d.head_id,
                   'room': d.room or '', 'phone': d.phone or '', 'email': d.email or '',
                   'n_teachers': n_teach.get(d.id, 0), 'n_subjects': n_subj.get(d.id, 0),
                   'edit_url': get_structure_url('department_edit', id=d.id),
                   'merge_url': url_for('admin.merge_department', id=d.id)} for d in departments],
        'teachers': [{'id': t.id, 'name': t.name, 'dept': t.department_id} for t in teachers],
        'create_url': get_structure_url('department_create'),
    }
    return render_template('admin/departments.html',
        departments=departments, faculties=faculties, n_teach=n_teach, n_subj=n_subj, dup_ids=dup_ids, dups=dups, sections=sections,
        total_teachers=sum(n_teach.get(d.id, 0) for d in departments),
        selected_faculty=faculty_id, selected_faculty_obj=selected_faculty_obj, page_data=data,
        no_head=sum(1 for d in departments if not d.head_id))


def _dept_next(default):
    """Куда вернуться после сохранения: только адреса этого сайта."""
    nxt = (request.form.get('next') or '').strip()
    return nxt if nxt.startswith('/') and not nxt.startswith('//') else default


def _dept_form_errors():
    name = (request.form.get('name') or '').strip()
    errs = []
    if not name:
        errs.append('укажите название')
    elif len(name) > 100:
        errs.append('название длиннее 100 символов')
    if len((request.form.get('short_name') or '').strip()) > 20:
        errs.append('сокращение длиннее 20 символов')
    if not request.form.get('faculty_id', type=int):
        errs.append(f'выберите {get_term()["faculty"].lower()}')
    for k, n in (('room', 20), ('phone', 20), ('email', 100)):
        if len((request.form.get(k) or '').strip()) > n:
            errs.append(f'поле «{ {"room": "кабинет", "phone": "телефон", "email": "email"}[k] }» длиннее {n} символов')
    return errs


@admin_bp.route('/departments/create', methods=['GET', 'POST'])
@admin_bp.route('/otdely/sozdat', methods=['GET', 'POST'])
@admin_bp.route('/kafedry/sozdat', methods=['GET', 'POST'])
@admin_bp.route('/paralleli-gruppy/sozdat', methods=['GET', 'POST'])
@login_required
@admin_required
def create_department():
    """Создание кафедры"""
    if request.method == 'POST':
        name = (request.form.get('name') or '').strip()
        short_name = (request.form.get('short_name') or '').strip()
        faculty_id = request.form.get('faculty_id', type=int)
        head_id = request.form.get('head_id', type=int) or None
        room = (request.form.get('room') or '').strip()
        phone = (request.form.get('phone') or '').strip()
        email = (request.form.get('email') or '').strip()
        
        errs = _dept_form_errors()
        if errs:
            flash('Не сохранено: ' + '; '.join(errs), 'danger')
            return redirect(_dept_next(url_for('admin.create_department')))
        
        try:
            department = Department(name=name, short_name=short_name, faculty_id=faculty_id,
                                   head_id=head_id, room=room, phone=phone, email=email)
            db.session.add(department)
            db.session.flush()
            
            teacher = None
            if head_id:
                teacher = Teacher.query.get(head_id)
                if teacher:
                    current_app.logger.info(f'Assigned teacher_id={head_id} ({teacher.name}) as head of department_id={department.id}')
            db.session.commit()
            
            send_admin_notification(title=f'🏢 Новый {get_term()["department"].lower()}',
                                   message=f'Создан {get_term()["department"].lower()}: {name}' + (f' (зав. {teacher.name})' if teacher else ''),
                                   notif_type='success', link=url_for('admin.edit_department', id=department.id, _external=False))
            flash(f'{get_term()["department"]} «{name}» добавлена' + (f', заведующий — {teacher.name}' if teacher else ''), 'success')
            return redirect(_dept_next(url_for('admin.departments')))
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(f'Error creating department: {e}')
            flash(f'Ошибка при создании {get_term()["department"].lower()}: {str(e)}', 'danger')
            return redirect(url_for('admin.create_department'))
    
    return render_template('admin/department_form.html',
        department=None,
        faculties=Faculty.query.order_by(Faculty.name).all(),
        teachers=Teacher.query.order_by(Teacher.name).all())


@admin_bp.route('/departments/<int:id>/edit', methods=['GET', 'POST'])
@admin_bp.route('/otdely/<int:id>/redaktirovat', methods=['GET', 'POST'])
@admin_bp.route('/kafedry/<int:id>/redaktirovat', methods=['GET', 'POST'])
@admin_bp.route('/paralleli-gruppy/<int:id>/redaktirovat', methods=['GET', 'POST'])
@login_required
@admin_required
def edit_department(id):
    """Редактирование кафедры"""
    department = Department.query.get_or_404(id)
    if request.method == 'POST':
        errs = _dept_form_errors()
        if errs:
            flash('Не сохранено: ' + '; '.join(errs), 'danger')
            return redirect(_dept_next(url_for('admin.edit_department', id=id)))
        old_name = department.name
        old_head_id = department.head_id
        
        department.name = (request.form.get('name') or '').strip()
        department.short_name = (request.form.get('short_name') or '').strip()
        department.faculty_id = request.form.get('faculty_id', type=int)
        department.head_id = request.form.get('head_id', type=int) or None
        department.room = (request.form.get('room') or '').strip()
        department.phone = (request.form.get('phone') or '').strip()
        department.email = (request.form.get('email') or '').strip()
        
        try:
            if old_head_id != department.head_id:
                if old_head_id:
                    old_head = Teacher.query.get(old_head_id)
                    if old_head:
                        current_app.logger.info(f'Removed teacher_id={old_head_id} ({old_head.name}) as head of department {department.name}')
                if department.head_id:
                    new_head = Teacher.query.get(department.head_id)
                    if new_head:
                        current_app.logger.info(f'Assigned teacher_id={department.head_id} ({new_head.name}) as head of department {department.name}')
            db.session.commit()
            
            if old_name != department.name:
                send_admin_notification(title=f'✏️ {get_term()["department"]} обновлена', message=f'{old_name} → {department.name}',
                                       notif_type='info', link=url_for('admin.edit_department', id=department.id, _external=False))
            flash(f'{get_term()["department"]} «{department.name}» сохранена', 'success')
            return redirect(_dept_next(url_for('admin.departments')))
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(f'Error editing department: {e}')
            flash(f'Ошибка при обновлении {get_term()["department"].lower()}: {str(e)}', 'danger')
            return redirect(url_for('admin.edit_department', id=id))
    
    return render_template('admin/department_form.html',
        department=department,
        faculties=Faculty.query.order_by(Faculty.name).all(),
        teachers=Teacher.query.order_by(Teacher.name).all())


@admin_bp.route('/departments/<int:id>/delete', methods=['POST'])
@admin_bp.route('/otdely/<int:id>/udalit', methods=['POST'])
@admin_bp.route('/kafedry/<int:id>/udalit', methods=['POST'])
@admin_bp.route('/paralleli-gruppy/<int:id>/udalit', methods=['POST'])
@login_required
@admin_required
def delete_department(id):
    """Удаление кафедры — только пустой; с людьми и предметами — объединить с другой."""
    department = Department.query.get_or_404(id)
    nt = Teacher.query.filter_by(department_id=id).count()
    ns = Subject.query.filter_by(department_id=id).count()
    back = _dept_next(url_for('admin.departments'))
    if nt or ns:
        flash(f'«{department.name}» не удалена: в ней {get_term()["teachers"].lower()} ({nt}) и предметы ({ns}). '
              f'Чтобы убрать дубль, объедините её с другой — всё перейдёт туда.', 'warning')
        return redirect(back)
    dept_name = department.name
    try:
        for tbl, col in _dept_refs():
            if (tbl, col) != ('departments', 'id'):
                db.session.execute(db.text(f'UPDATE "{tbl}" SET "{col}" = NULL WHERE "{col}" = :i'), {'i': id})
        db.session.delete(department)
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f'delete_department {id}: {e}')
        flash(f'Не удалось удалить «{dept_name}»: {e}', 'danger')
        return redirect(back)
    send_admin_notification(title=f'🗑️ {get_term()["department"]} удалена', message=f'{get_term()["department"]} "{dept_name}" удалена',
                           notif_type='warning', link=url_for('admin.departments', _external=False))
    flash(f'{get_term()["department"]} «{dept_name}» удалена', 'success')
    return redirect(back)


def _dept_refs():
    """Все столбцы базы, которые ссылаются на кафедру: внешние ключи на departments и столбцы department_id."""
    out = set()
    tables = [r[0] for r in db.session.execute(db.text(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")).fetchall()]
    for t in tables:
        if t == 'departments':
            continue
        for row in db.session.execute(db.text(f'PRAGMA foreign_key_list("{t}")')).fetchall():
            if row[2] == 'departments':
                out.add((t, row[3]))
        for row in db.session.execute(db.text(f'PRAGMA table_info("{t}")')).fetchall():
            if row[1] == 'department_id':
                out.add((t, row[1]))
    return sorted(out)


@admin_bp.route('/departments/<int:id>/merge', methods=['POST'])
@admin_bp.route('/otdely/<int:id>/obedinit', methods=['POST'])
@admin_bp.route('/kafedry/<int:id>/obedinit', methods=['POST'])
@login_required
@admin_required
def merge_department(id):
    """Объединить кафедру с другой того же факультета: преподаватели, предметы, нагрузка и всё остальное переходят
    в выбранную, эта удаляется. Заведующий и контакты переносятся, если у выбранной их нет."""
    src = Department.query.get_or_404(id)
    back = _dept_next(url_for('admin.departments'))
    dst = Department.query.get(request.form.get('target_id', type=int) or 0)
    if not dst or dst.id == src.id:
        flash('Выберите, с чем объединить', 'warning')
        return redirect(back)
    if dst.faculty_id != src.faculty_id:
        flash(f'Объединять можно только внутри одного раздела «{get_term()["faculty"]}»', 'danger')
        return redirect(back)
    name, moved = src.name, 0
    try:
        for tbl, col in _dept_refs():
            r = db.session.execute(db.text(f'UPDATE "{tbl}" SET "{col}" = :d WHERE "{col}" = :s'), {'d': dst.id, 's': src.id})
            moved += r.rowcount or 0
        for k in ('head_id', 'room', 'phone', 'email', 'short_name'):
            if not getattr(dst, k) and getattr(src, k):
                setattr(dst, k, getattr(src, k))
        db.session.flush()
        db.session.delete(src)
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f'merge_department {id}->{dst.id}: {e}')
        flash(f'Не удалось объединить: {e}', 'danger')
        return redirect(back)
    current_app.logger.info(f'Кафедра «{name}» (id={id}) объединена с «{dst.name}» (id={dst.id}), ссылок перенесено {moved}')
    flash(f'«{name}» объединена с «{dst.name}»: перенесено записей — {moved}', 'success')
    return redirect(back)


# ============================================================================
# ⏰ ВРЕМЯ ПАР
# ============================================================================

@admin_bp.route('/lesson-times')
@login_required
@admin_required
def lesson_times():
    """Время пар: лента дня, таблица звонков, проверка, правка всей сетки разом (3.7.20)."""
    from utils import lesson_times as LT
    from utils.branches import current as _branch_current
    return render_template('admin/lesson_times.html', save_url=url_for('admin.save_lesson_times'),
                           copy_url=url_for('admin.copy_head_lesson_times'), can_delete=True,
                           **LT.page_context(_branch_current()))


def _lesson_times_save(endpoint):
    """Общая часть сохранения сетки звонков (администратор, заведующий отделением)."""
    from utils import lesson_times as LT
    items, errs = LT.parse_form(request.form)
    if errs:
        flash('Звонки не сохранены: ' + '; '.join(errs[:5]), 'danger')
        return redirect(url_for(endpoint, edit=1))
    added, removed = LT.save_items(items)
    if not added and not removed:
        db.session.rollback()
        flash('Изменений нет', 'info')
        return redirect(url_for(endpoint))
    db.session.add(SystemLog(user_id=session['user_id'], action='save_lesson_times',
                             details=f'Время пар сохранено: {len(items)} пар, изменено строк {max(added, removed)}',
                             ip_address=request.remote_addr))
    db.session.commit()
    flash(f'Звонки сохранены: {len(items)} {LT.plural(len(items), "пара", "пары", "пар")}', 'success')
    return redirect(url_for(endpoint))


@admin_bp.route('/lesson-times/save-all', methods=['POST'])
@login_required
@admin_required
def save_lesson_times():
    """Сохранить всю сетку звонков разом (форма «Изменить»)."""
    return _lesson_times_save('admin.lesson_times')


@admin_bp.route('/lesson-times/copy-head', methods=['POST'])
@login_required
@admin_required
def copy_head_lesson_times():
    """Филиал: взять звонки головной организации."""
    from utils import branches as B
    from utils import lesson_times as LT
    sc = B.scope()
    if not (isinstance(sc, int) and not isinstance(sc, bool) and sc > 0):
        flash('Выберите филиал в шапке — звонки копируются в филиал', 'warning')
        return redirect(url_for('admin.lesson_times'))
    n = LT.copy_head(sc)
    if not n:
        db.session.rollback()
        flash('У головной организации звонки не настроены', 'warning')
        return redirect(url_for('admin.lesson_times'))
    db.session.add(SystemLog(user_id=session['user_id'], action='save_lesson_times',
                             details=f'Филиалу скопированы звонки головной организации: {n} пар',
                             ip_address=request.remote_addr))
    db.session.commit()
    flash('Звонки филиала теперь как в головной организации', 'success')
    return redirect(url_for('admin.lesson_times'))


@admin_bp.route('/lesson-times/create', methods=['GET', 'POST'])
@login_required
@admin_required
def create_lesson_time():
    """Создание времени пары"""
    if request.method == 'POST':
        lesson_number = request.form.get('lesson_number', type=int)
        start_time = (request.form.get('start_time') or '').strip()
        end_time = (request.form.get('end_time') or '').strip()
        break_duration = request.form.get('break_duration', type=int) or 10
        is_active = request.form.get('is_active') == 'on'
        
        if not all([lesson_number, start_time, end_time]):
            flash('Все обязательные поля должны быть заполнены!', 'danger')
            return redirect(url_for('admin.create_lesson_time'))
        if LessonTime.query.filter_by(lesson_number=lesson_number).first():
            flash('Пара с таким номером уже существует!', 'warning')
            return redirect(url_for('admin.create_lesson_time'))
        from utils.lesson_times import fmt as _lt_fmt, to_min as _lt_min
        if _lt_min(start_time) is None or _lt_min(end_time) is None or _lt_min(end_time) <= _lt_min(start_time):
            flash('Конец пары должен быть позже начала', 'danger')
            return redirect(url_for('admin.create_lesson_time'))
        start_time, end_time = _lt_fmt(_lt_min(start_time)), _lt_fmt(_lt_min(end_time))
        
        lesson_time = LessonTime(lesson_number=lesson_number, start_time=start_time,
                                end_time=end_time, break_duration=break_duration, is_active=is_active)
        db.session.add(lesson_time)
        
        log = SystemLog(user_id=session['user_id'], action='create_lesson_time',
                       details=f'Создана {lesson_number} пара: {start_time}-{end_time}',
                       ip_address=request.remote_addr)
        db.session.add(log)
        db.session.commit()
        
        send_admin_notification(title='⏰ Новая пара', message=f'{lesson_number} пара: {start_time}-{end_time}',
                               notif_type='success', link=url_for('admin.lesson_times', _external=False))
        flash(f'Время {lesson_number} пары создано!', 'success')
        return redirect(url_for('admin.lesson_times'))
    
    return render_template('admin/lesson_time_form.html', lesson_time=None)


@admin_bp.route('/lesson-times/<int:id>/edit', methods=['GET', 'POST'])
@login_required
@admin_required
def edit_lesson_time(id):
    """Редактирование времени пары"""
    lesson_time = LessonTime.query.get_or_404(id)
    if request.method == 'POST':
        old_time = f"{lesson_time.start_time}-{lesson_time.end_time}"
        from utils.lesson_times import fmt as _lt_fmt, to_min as _lt_min
        _num = request.form.get('lesson_number', type=int)
        _s, _e = _lt_min(request.form.get('start_time')), _lt_min(request.form.get('end_time'))
        if not _num or _s is None or _e is None or _e <= _s:
            flash('Укажите номер пары, а конец — позже начала', 'danger')
            return redirect(url_for('admin.edit_lesson_time', id=id))
        if LessonTime.query.filter(LessonTime.lesson_number == _num, LessonTime.id != lesson_time.id).first():
            flash(f'{_num} пара уже есть', 'warning')
            return redirect(url_for('admin.edit_lesson_time', id=id))
        lesson_time.lesson_number = _num
        lesson_time.start_time = _lt_fmt(_s)
        lesson_time.end_time = _lt_fmt(_e)
        lesson_time.break_duration = request.form.get('break_duration', type=int) or 10
        lesson_time.is_active = request.form.get('is_active') == 'on'
        
        log = SystemLog(user_id=session['user_id'], action='edit_lesson_time',
                       details=f'Обновлена {lesson_time.lesson_number} пара: {old_time} → {lesson_time.start_time}-{lesson_time.end_time}',
                       ip_address=request.remote_addr)
        db.session.add(log)
        db.session.commit()
        
        send_admin_notification(title='✏️ Время пары обновлено',
                               message=f'{lesson_time.lesson_number} пара: {old_time} → {lesson_time.start_time}-{lesson_time.end_time}',
                               notif_type='info', link=url_for('admin.lesson_times', _external=False))
        flash(f'Время {lesson_time.lesson_number} пары обновлено!', 'success')
        return redirect(url_for('admin.lesson_times'))
    
    return render_template('admin/lesson_time_form.html', lesson_time=lesson_time)


@admin_bp.route('/lesson-times/<int:id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_lesson_time(id):
    """Удаление времени пары"""
    lesson_time = LessonTime.query.get_or_404(id)
    lesson_info = f"{lesson_time.lesson_number} пара ({lesson_time.start_time}-{lesson_time.end_time})"
    
    log = SystemLog(user_id=session['user_id'], action='delete_lesson_time',
                   details=f'Удалена {lesson_info}', ip_address=request.remote_addr)
    db.session.add(log)
    db.session.delete(lesson_time)
    db.session.commit()
    
    send_admin_notification(title='🗑️ Время пары удалено', message=f'Удалена {lesson_info}',
                           notif_type='warning', link=url_for('admin.lesson_times', _external=False))
    flash(f'Время {lesson_time.lesson_number} пары удалено!', 'success')
    return redirect(url_for('admin.lesson_times'))


@admin_bp.route('/lesson-times/reset-defaults', methods=['POST'])
@login_required
@admin_required
def reset_lesson_times():
    """Сброс к времени по умолчанию"""
    LessonTime.query.delete()
    defaults = [
        {'lesson_number': 1, 'start_time': '09:00', 'end_time': '10:30', 'break_duration': 10},
        {'lesson_number': 2, 'start_time': '10:40', 'end_time': '12:10', 'break_duration': 10},
        {'lesson_number': 3, 'start_time': '12:20', 'end_time': '13:50', 'break_duration': 20},
        {'lesson_number': 4, 'start_time': '14:10', 'end_time': '15:40', 'break_duration': 10},
        {'lesson_number': 5, 'start_time': '15:50', 'end_time': '17:20', 'break_duration': 10},
        {'lesson_number': 6, 'start_time': '17:30', 'end_time': '19:00', 'break_duration': 10},
        {'lesson_number': 7, 'start_time': '19:10', 'end_time': '20:40', 'break_duration': 10},
        {'lesson_number': 8, 'start_time': '20:50', 'end_time': '22:20', 'break_duration': 10},
    ]
    for d in defaults:
        db.session.add(LessonTime(**d))
    
    log = SystemLog(user_id=session['user_id'], action='reset_lesson_times',
                   details='Время пар сброшено к стандартному', ip_address=request.remote_addr)
    db.session.add(log)
    db.session.commit()
    
    send_admin_notification(title='🔄 Время пар сброшено', message='Установлено стандартное расписание пар',
                           notif_type='info', link=url_for('admin.lesson_times', _external=False))
    flash('Время пар сброшено к стандартному!', 'success')
    return redirect(url_for('admin.lesson_times'))


# ============================================================================
# 📤 ЭКСПОРТ ДАННЫХ (с оптимизацией N+1)
# ============================================================================

@admin_bp.route('/teachers/export')
@login_required
@admin_required
def export_teachers():
    """Экспорт преподавателей в CSV (оптимизированный)"""
    department_id = request.args.get('department_id', type=int)
    query = Teacher.query.options(joinedload(Teacher.workloads), joinedload(Teacher.department))
    if department_id:
        query = query.filter_by(department_id=department_id)
    
    teachers = query.order_by(Teacher.name).all()
    output = io.StringIO()
    writer = csv.writer(output, delimiter=';')
    writer.writerow(['ID', 'ФИО', get_term()['department'], 'Email', 'Телефон', 'Часов нагрузки', get_term()['dept_head']])
    
    for t in teachers:
        total_hours = sum(w.total_hours for w in t.workloads) if t.workloads else 0
        is_head = 'Да' if t.headed_departments else 'Нет'
        writer.writerow([t.id, t.name, t.department.full_name if t.department else '',
                        t.email or '', t.phone or '', total_hours, is_head])
    
    output.seek(0)
    log = SystemLog(user_id=session['user_id'], action='export_teachers',
                   details=f'Экспортировано {len(teachers)} преподавателей', ip_address=request.remote_addr)
    db.session.add(log)
    db.session.commit()
    
    return send_file(io.BytesIO(output.getvalue().encode('utf-8-sig')),
                    mimetype='text/csv', as_attachment=True,
                    download_name=f'prepodavateli_{datetime.now(timezone.utc).strftime("%Y%m%d")}.csv')


# ============================================================================
# 🔧 ТЕХНИЧЕСКОЕ ОБСЛУЖИВАНИЕ (оптимизированное)
# ============================================================================

@admin_bp.route('/maintenance/notify', methods=['POST'])
@login_required
@admin_required
def notify_maintenance():
    """Уведомление о техническом обслуживании (с пагинацией)"""
    try:
        data = request.get_json(silent=True) or {}
        message = data.get('message', 'Плановые технические работы')
        start_time = data.get('start_time', '')
        end_time = data.get('end_time', '')
        
        page = 1
        per_page = 100
        total_users = 0
        
        while True:
            users_page = User.query.paginate(page=page, per_page=per_page, error_out=False)
            if not users_page.items:
                break
            
            for user in users_page.items:
                notif = Notification(user_id=user.id, title='🔧 Технические работы', message=message,
                                    type='warning', link=url_for('auth.login', _external=False))
                db.session.add(notif)
                total_users += 1
            
            db.session.commit()
            page += 1
        
        try:
            from utils.email import notify_system_maintenance
            from utils.email_confirm import confirmed as _confirmed
            admins = _confirmed(User.query.filter_by(role='admin').all())
            notify_system_maintenance(
                admins=admins,
                maintenance_info={'message': message, 'start_time': start_time, 'end_time': end_time,
                                 'scheduled_by': User.query.get(session['user_id']).username if session.get('user_id') else 'System'}
            )
        except ImportError:
            pass
        
        return jsonify({'status': 'ok', 'message': f'Уведомлено {total_users} пользователей'})
    except Exception as e:
        current_app.logger.error(f'Maintenance notification error: {e}')
        return jsonify({'status': 'error', 'message': 'Ошибка отправки уведомлений'}), 500


# ============================================================================
# 👨‍💼 ДАШБОРД ЗАВЕДУЮЩЕГО КАФЕДРОЙ
# ============================================================================

@admin_bp.route('/department-head/dashboard')
@login_required
@department_head_required
def department_head_dashboard():
    """Дашборд заведующего кафедрой"""
    user = User.query.get(session['user_id'])
    if not user or not user.teacher_id:
        flash('У вас нет привязки к преподавателю', 'danger')
        return redirect(url_for('admin.dashboard'))
    
    department = Department.query.filter_by(head_id=user.teacher_id).first()
    if not department:
        flash('Вы не являетесь заведующим кафедрой', 'danger')
        return redirect(url_for('admin.dashboard'))
    
    teachers = Teacher.query.filter_by(department_id=department.id).all()
    teacher_workloads = {}
    for teacher in teachers:
        workloads = Workload.query.filter_by(teacher_id=teacher.id).all()
        total_hours = sum(w.total_hours for w in workloads) if workloads else 0
        teacher_workloads[teacher.id] = {'teacher': teacher, 'workloads': workloads, 'total_hours': total_hours}
    
    teacher_gradesheets = {
        t.id: GradeSheet.query.filter_by(teacher_id=t.id).order_by(GradeSheet.created_at.desc()).limit(5).all()
        for t in teachers
    }
    
    plans = AcademicPlan.query.join(PlanSubject).filter(
        PlanSubject.teacher_id.in_([t.id for t in teachers])
    ).distinct().order_by(AcademicPlan.year.desc()).limit(10).all()
    
    stats = {
        'teachers_count': len(teachers),
        'total_workload_hours': sum(tw['total_hours'] for tw in teacher_workloads.values()),
        'gradesheets_count': sum(len(gs) for gs in teacher_gradesheets.values()),
        'plans_count': len(plans)
    }
    
    return render_template('admin/department_head_dashboard.html',
        department=department, teachers=teachers,
        teacher_workloads=teacher_workloads, teacher_gradesheets=teacher_gradesheets,
        plans=plans, stats=stats)


# ============================================================================
# 📝 ПРОФИЛЬ ПОЛЬЗОВАТЕЛЯ
# ============================================================================

@admin_bp.route('/profile')
@login_required
def profile():
    """3.7.12: профиль — одна страница для всех (/profile)."""
    return redirect(url_for('account.index'))


@admin_bp.route('/profile/edit', methods=['GET', 'POST'])
@login_required
def profile_edit():
    """3.7.12: правка профиля — на общей странице профиля."""
    return redirect(url_for('account.index') + '#personal')


def _send_confirm_quiet(user):
    try:
        from utils.email_confirm import send_confirmation
        return send_confirmation(user)
    except Exception as e:
        current_app.logger.warning(f'Письмо подтверждения email не отправлено: {e}')
        return False


@admin_bp.route('/profile/resend-confirm', methods=['POST'])
@login_required
def profile_resend_confirm():
    """Отправить письмо подтверждения email ещё раз (себе)."""
    user = db.session.get(User, session['user_id'])
    if user and user.email and not user.email_confirmed_at:
        if _send_confirm_quiet(user):
            flash(f'Письмо для подтверждения отправлено на {user.email}', 'success')
        else:
            flash('Письмо не отправлено: почта системы не настроена. Обратитесь к администратору.', 'warning')
    return redirect(url_for('account.index') + '#personal')


@admin_bp.route('/users/<int:id>/send-confirm', methods=['POST'])
@login_required
@admin_required
def admin_user_send_confirm(id):
    """Администратор: отправить пользователю письмо подтверждения email."""
    user = User.query.get_or_404(id)
    if not user.email:
        flash('У пользователя не указан email', 'warning')
    elif user.email_confirmed_at:
        flash('Email уже подтверждён', 'info')
    elif _send_confirm_quiet(user):
        flash(f'Письмо для подтверждения отправлено на {user.email}', 'success')
    else:
        flash('Письмо не отправлено: проверьте настройки почты', 'warning')
    return redirect(url_for('admin.admin_edit_user', id=id))


@admin_bp.route('/users/<int:id>/mark-confirmed', methods=['POST'])
@login_required
@admin_required
def admin_user_mark_confirmed(id):
    """Администратор подтверждает email вручную (почты нет или пользователь подтвердил адрес лично)."""
    user = User.query.get_or_404(id)
    if not user.email:
        flash('У пользователя не указан email', 'warning')
    elif user.email_confirmed_at:
        flash('Email уже подтверждён', 'info')
    else:
        from utils.email_confirm import mark_confirmed
        mark_confirmed(user)
        db.session.add(SystemLog(user_id=session['user_id'], action='email_confirm_manual', resource_type='user',
                                 resource_id=user.id, details=f'Email {user.email} подтверждён администратором',
                                 ip_address=request.remote_addr))
        db.session.commit()
        flash(f'Email {user.email} отмечен подтверждённым', 'success')
    return redirect(url_for('admin.admin_edit_user', id=id))


@admin_bp.route('/test-license', methods=['POST'])
@login_required
@admin_required
def test_license():
    """Проверить подключение к серверу лицензий."""
    try:
        from utils.license_client import check_and_save_license
        result = check_and_save_license(current_app._get_current_object())
        st = result.get('status')
        if st == 'valid':
            lic = result.get('license', {})
            flash(
                f"✅ Лицензия активна: {lic.get('customer')} / {lic.get('plan')} "
                f"(до: {lic.get('expires_at', 'бессрочно')})", 'success'
            )
        elif st == 'grace':
            flash(f"⚠️ Сервер недоступен: {result.get('error')}", 'warning')
        elif st == 'not_configured':
            flash('ℹ️ Лицензионный ключ не настроен', 'info')
        else:
            flash(f"❌ Лицензия недействительна: {result.get('error')}", 'danger')
    except Exception as e:
        flash(f'❌ Ошибка: {e}', 'danger')
    return redirect(url_for('admin.settings') + '#remote-tab')
