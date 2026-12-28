"""
🏫 Учебный План - Маршруты авторизации
✅ Исправлено: бесконечный редирект при входе
✅ Исправлено: datetime.utcnow() → datetime.now(timezone.utc)
✅ Добавлено: проверка существования маршрутов перед редиректом
"""

from flask import (
    Blueprint, render_template, request, redirect, url_for, 
    flash, session, current_app, jsonify
)
from datetime import datetime, timezone  # ✅ timezone вместо utcnow()
from sqlalchemy.exc import IntegrityError

# ✅ Все нужные модели (только для основной БД)
from models import (
    User, SystemLog, UserActivity,
    Teacher, Subject, AcademicPlan,
    Auditorium, Role, Notification,
    TimetableEntry, Order, Student, StudentGroup
)

from extensions import db, csrf
from decorators import login_required
from config import PASSWORD_MIN_LENGTH

# Создание Blueprint
auth_bp = Blueprint('auth', __name__)


@auth_bp.route('/confirm-email/<token>', methods=['GET', 'POST'])
def confirm_email(token):
    """Подтверждение email по ссылке из письма. GET — страница с кнопкой (почтовые сканеры
    открывают ссылки сами), подтверждение — по нажатию."""
    from utils.email_confirm import read_token, mark_confirmed, is_confirmed
    data, state = read_token(token)
    user = db.session.get(User, data.get('u')) if data else None
    if state == 'ok' and (not user or (user.email or '').lower() != data.get('e')):
        state = 'bad'                                  # адрес в профиле уже другой
    if state != 'ok':
        return render_template('auth/confirm_email.html', state=state), 400
    if is_confirmed(user):
        return render_template('auth/confirm_email.html', state='done', email=user.email)
    if request.method == 'GET':
        return render_template('auth/confirm_email.html', state='ask', email=user.email, username=user.username)
    mark_confirmed(user)
    db.session.commit()
    current_app.logger.info(f'Email подтверждён: {user.username}')
    return render_template('auth/confirm_email.html', state='done', email=user.email)


@auth_bp.route('/forgot-password', methods=['GET', 'POST'])
def forgot_password():
    """Запрос ссылки для нового пароля. Ответ всегда одинаковый — по нему не узнать, есть ли пользователь."""
    from utils.email import _is_cloud_plan
    self_hosted = not _is_cloud_plan()
    if request.method == 'GET':
        return render_template('auth/password_reset.html', state='ask', self_hosted=self_hosted)
    ident = (request.form.get('identifier') or '').strip()[:200]
    if not ident:
        return render_template('auth/password_reset.html', state='ask', error='Укажите логин или email',
                               self_hosted=self_hosted), 400
    from utils.login_guard import LoginGuardError, blocked_for, record_failure
    key = 'pwreset:' + ident.lower()
    try:
        wait = blocked_for(request.remote_addr, key)
        if wait:
            return render_template('auth/password_reset.html', state='ask', identifier=ident, self_hosted=self_hosted,
                                   error='Слишком много запросов. Попробуйте через 15 минут.'), 429
        record_failure(request.remote_addr, key)       # считаем каждый запрос: не больше 5 за 15 минут
    except LoginGuardError:
        return render_template('auth/password_reset.html', state='ask', identifier=ident, self_hosted=self_hosted,
                               error='Защита входа временно недоступна. Попробуйте позже.'), 503
    from utils.password_reset import find_user, send_reset
    user = find_user(ident)
    try:
        sent = send_reset(user)
    except Exception as e:
        current_app.logger.warning(f'Сброс пароля: письмо не отправлено: {e}')
        sent = False
    current_app.logger.info(f'Сброс пароля запрошен: {ident!r} — письмо {"отправлено" if sent else "не отправлено"}')
    return render_template('auth/password_reset.html', state='sent', self_hosted=self_hosted)


@auth_bp.route('/reset-password/<token>', methods=['GET', 'POST'])
def reset_password(token):
    """Новый пароль по ссылке из письма. GET — форма, сохранение — по кнопке."""
    from utils.password_reset import read_token, MIN_LEN
    user, state = read_token(token)
    if state != 'ok':
        return render_template('auth/password_reset.html', state=state), 400
    ctx = dict(state='form', username=user.username, min_len=MIN_LEN)
    if request.method == 'GET':
        return render_template('auth/password_reset.html', **ctx)
    p1, p2 = request.form.get('password', ''), request.form.get('password2', '')
    if len(p1) < MIN_LEN:
        return render_template('auth/password_reset.html', error=f'Пароль короче {MIN_LEN} символов', **ctx), 400
    if p1 != p2:
        return render_template('auth/password_reset.html', error='Пароли не совпадают', **ctx), 400
    user.set_password(p1)
    user.must_change_password = False
    db.session.add(SystemLog(user_id=user.id, action='password_reset', resource_type='user', resource_id=user.id,
                             details='Пароль изменён по ссылке из письма', ip_address=request.remote_addr))
    db.session.commit()
    from utils.login_guard import LoginGuardError, reset as reset_guard
    try:
        reset_guard(user.username)
    except LoginGuardError:
        current_app.logger.error('Не удалось сбросить login guard после смены пароля')
    current_app.logger.info(f'Пароль изменён по ссылке: {user.username}')
    return render_template('auth/password_reset.html', state='done')


@auth_bp.route('/invite/<token>', methods=['GET', 'POST'])
def invite(token):
    """3.7.30: приглашение по почте — человек сам задаёт пароль и сразу входит."""
    from utils.invites import read_token, MIN_LEN
    user, state = read_token(token)
    if state != 'ok':
        return render_template('auth/invite.html', state=state), 400
    ctx = dict(state='form', user=user, min_len=MIN_LEN)
    if request.method == 'GET':
        return render_template('auth/invite.html', **ctx)
    p1, p2 = request.form.get('password', ''), request.form.get('password2', '')
    if len(p1) < MIN_LEN:
        return render_template('auth/invite.html', error=f'Пароль короче {MIN_LEN} символов', **ctx), 400
    if p1 != p2:
        return render_template('auth/invite.html', error='Пароли не совпадают', **ctx), 400
    user.set_password(p1)
    if hasattr(user, 'must_change_password'):
        user.must_change_password = False
    from utils.email_confirm import mark_confirmed
    mark_confirmed(user)                                   # ссылка пришла на этот адрес — он подтверждён
    db.session.add(SystemLog(user_id=user.id, action='invite_accepted', resource_type='user', resource_id=user.id,
                             details='Пароль задан по приглашению', ip_address=request.remote_addr))
    db.session.commit()
    try:
        from utils.login_guard import reset as reset_guard
        reset_guard(user.username)
    except Exception:
        pass
    current_app.logger.info(f'Приглашение принято: {user.username}')
    _successful_login(user)
    session['onboarding_welcome'] = True
    return _redirect_by_role(user)


# ============================================================================
# ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ
# ============================================================================

def _get_current_user():
    """
    Получить текущего пользователя из сессии.
    ✅ SQLAlchemy 2.0 compatible
    """
    if 'user_id' not in session:
        return None
    return db.session.get(User, session['user_id'])


def _successful_login(user):
    """Общая функция успешного входа"""
    session.clear()
    
    session['user_id'] = user.id
    session['username'] = user.username  # ✅ Добавлено для надёжности
    session['role_name'] = user.role_name  # ✅ Добавлено для надёжности
    session.permanent = True
    
    # ✅ ИСПРАВЛЕНО: timezone-aware datetime
    user.last_login = datetime.now(timezone.utc)
    
    # Логируем активность
    UserActivity.update_activity(user.id, request.path)
    
    # Логируем вход
    log = SystemLog(
        user_id=user.id,
        action='login',
        details='Успешный вход',
        ip_address=request.remote_addr
    )
    db.session.add(log)
    
    try:
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f'Ошибка коммита при входе: {e}')
    
    flash(f'Добро пожаловать, {user.username}!', 'success')


# ✅ СТАЛО:
def _redirect_by_role(user):
    """Перенаправление на дашборд по роли"""
    role_name = getattr(user, 'role_name', None) or getattr(user, 'role', 'user')
    
    routes = {
        'admin': 'admin.dashboard',
        'methodist': 'methodist.dashboard',
        'dean': 'dean.dashboard',
        'dispatcher': 'dispatcher.dashboard',
        'teacher': 'teacher.dashboard',
        'department_head': 'dept_head.dashboard',
        'student': 'student.home',               # 3.7.25: личный кабинет студента
        'parent': 'student.home',                # 3.7.33: кабинет родителя
    }
    
    try:
        endpoint = routes.get(role_name, 'teacher.dashboard')
        if endpoint in current_app.view_functions:
            return redirect(url_for(endpoint))
    except Exception as e:
        current_app.logger.error(f'Redirect error: {e}')
    
    # ✅ БЕЗОПАСНЫЙ FALLBACK — пробуем несколько вариантов
    for profile_endpoint in ['profile', 'admin.profile', 'teacher.profile', 'auth.login']:
        if profile_endpoint in current_app.view_functions:
            return redirect(url_for(profile_endpoint))
    
    # ✅ Последний вариант — логин
    return redirect(url_for('auth.login'))


# ============================================================================
# РЕГИСТРАЦИЯ (в основную БД)
# ============================================================================

@auth_bp.route('/register', methods=['GET', 'POST'])
def register():
    """
    РЕГИСТРАЦИЯ НОВОГО ПОЛЬЗОВАТЕЛЯ
    ✅ Создаётся в основной базе данных school.db
    """
    
    from models import SystemSetting as _SS
    _reg = _SS.query.filter_by(key='allow_self_registration').first()
    if not (_reg and (_reg.value or '').strip().lower() in ('1', 'true', 'yes', 'on')):
        from flask import abort
        abort(404)

    if 'user_id' in session:
        return redirect(url_for('auth.dashboard_by_role'))
    
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')
        confirm_password = request.form.get('confirm_password', '')
        full_name = request.form.get('full_name', '').strip()
        organization = request.form.get('organization', '').strip()
        
        # === ВАЛИДАЦИЯ ===
        errors = []
        if not username or len(username) < 3:
            errors.append('Логин должен содержать минимум 3 символа')
        if not email or '@' not in email:
            errors.append('Введите корректный email')
        if not password or len(password) < PASSWORD_MIN_LENGTH:
            errors.append(f'Пароль должен содержать минимум {PASSWORD_MIN_LENGTH} символов')
        if password != confirm_password:
            errors.append('Пароли не совпадают')
        
        # Проверка уникальности email и username
        if User.query.filter_by(email=email).first():
            errors.append('Этот email уже зарегистрирован!')
        if User.query.filter_by(username=username).first():
            errors.append('Пользователь с таким логином уже существует!')
        
        if errors:
            for error in errors:
                flash(error, 'danger')
            return redirect(url_for('auth.register'))
        
        try:
            # === Создаём пользователя ===
            role = Role.query.filter_by(name='teacher').first()
            
            new_user = User(
                username=username,
                email=email,
                role='teacher',
                role_id=role.id if role else None,
                is_active=True,
                is_verified=True,  # ✅ Авто-подтверждение для упрощения
                registration_ip=request.remote_addr,
                organization=organization
            )
            new_user.set_password(password)
            db.session.add(new_user)
            db.session.flush()
            
            # === Создаём запись преподавателя если указано ФИО ===
            if full_name:
                teacher = Teacher(name=full_name, email=email, department_id=None)
                db.session.add(teacher)
                db.session.flush()
                new_user.teacher_id = teacher.id
            
            # === Уведомление для админа о новой регистрации ===
            admin = User.query.filter_by(role='admin').first()
            if admin:
                notification = Notification(
                    user_id=admin.id,
                    title='🆕 Новый пользователь',
                    message=f'Зарегистрирован: {username} ({email})',
                    type='info',
                    link=url_for('admin.admin_users')  # ✅ Исправлено: admin.admin_users
                )
                db.session.add(notification)
            
            db.session.commit()
            try:
                from utils.email_confirm import send_confirmation
                send_confirmation(new_user)
            except Exception as _ce:
                current_app.logger.warning(f'Письмо подтверждения email не отправлено: {_ce}')
            
            flash('✅ Регистрация успешна! Мы отправили письмо для подтверждения email. Теперь войдите в систему.', 'success')
            return redirect(url_for('auth.login'))
            
        except IntegrityError as e:
            db.session.rollback()
            current_app.logger.error(f'Ошибка регистрации: {e}')
            flash('Ошибка при регистрации. Попробуйте позже.', 'danger')
            return redirect(url_for('auth.register'))
            
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(f'Ошибка регистрации: {e}')
            flash('Ошибка при регистрации. Попробуйте позже.', 'danger')
            return redirect(url_for('auth.register'))
    
    return render_template('auth/register.html')


# ============================================================================
# ВХОД В СИСТЕМУ
# ============================================================================

@auth_bp.route('/login', methods=['GET', 'POST'])
def login():
    """
    ВХОД В СИСТЕМУ
    ✅ Простая аутентификация через основную БД
    """
    
    # ✅ Если пользователь уже в сессии — сразу редирект на дашборд
    if 'user_id' in session:
        user = _get_current_user()
        if user:
            return _redirect_by_role(user)
        else:
            # Сессия есть, но пользователь не найден — очищаем
            session.clear()
    
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '')
        
        if not username or not password:
            flash('Логин и пароль обязательны!', 'danger')
            return redirect(url_for('auth.login'))
        
        from utils.login_guard import (
            LoginGuardError, blocked_for, record_failure, reset as reset_guard,
        )
        try:
            _wait = blocked_for(request.remote_addr, username)
        except LoginGuardError:
            flash('Защита входа временно недоступна. Попробуйте позже.', 'danger')
            return render_template('auth/login.html'), 503
        if _wait:
            flash(f'Слишком много неудачных попыток входа. Повторите через {_wait // 60 + 1} мин.', 'danger')
            return redirect(url_for('auth.login'))

        email_or_username = username.lower() if '@' in username else username
        
        # Ищем пользователя по email или username
        if '@' in email_or_username:
            user = User.query.filter_by(email=email_or_username).first()
        else:
            user = User.query.filter_by(username=email_or_username).first()
            if user is None:                       # 3.4.2: «ДОМЕН\\логин» и логин в другом регистре, как в Windows
                bare = email_or_username.split('\\')[-1].strip()
                from sqlalchemy import func
                user = User.query.filter(func.lower(User.username) == bare.lower()).first()
        
        if user and user.check_password(password):
            if not user.is_active:
                flash('Аккаунт деактивирован. Обратитесь к администратору.', 'danger')
                return redirect(url_for('auth.login'))
            
            try:
                reset_guard(username)
            except LoginGuardError:
                flash('Защита входа временно недоступна. Попробуйте позже.', 'danger')
                return render_template('auth/login.html'), 503
            _weak = user.username == 'admin' and password == 'admin'
            _successful_login(user)
            if _weak:
                flash('⚠️ Используется пароль по умолчанию «admin». Смените его в профиле прямо сейчас.', 'danger')
            if getattr(user, 'must_change_password', False):
                flash('Вы вошли со стартовым паролем. Придумайте свой пароль — это нужно сделать один раз.', 'warning')
                return redirect(url_for('auth.change_password'))
            return _redirect_by_role(user)
        else:
            try:
                record_failure(request.remote_addr, username)
            except LoginGuardError:
                flash('Защита входа временно недоступна. Попробуйте позже.', 'danger')
                return render_template('auth/login.html'), 503
            flash('Неверный логин или пароль!', 'danger')
            return redirect(url_for('auth.login'))
    
    return render_template('auth/login.html')


# ============================================================================
# ВЫХОД И ДАШБОРД
# ============================================================================

@auth_bp.route('/logout')
def logout():
    """Выход из системы"""
    user_id = session.get('user_id')
    
    if user_id:
        try:
            log = SystemLog(
                user_id=user_id,
                action='logout',
                details='Пользователь вышел из системы',
                ip_address=request.remote_addr
            )
            db.session.add(log)
            db.session.commit()
        except Exception as e:
            current_app.logger.error(f'Ошибка при логауте: {e}')
    
    session.clear()
    flash('Вы вышли из системы', 'info')
    return redirect(url_for('auth.login'))


@auth_bp.route('/change-password', methods=['GET', 'POST'])
@login_required
def change_password():
    """Смена пароля пользователя"""
    user = db.session.get(User, session['user_id'])  # ✅ SQLAlchemy 2.0 style
    
    if not user:
        flash('Пользователь не найден', 'danger')
        return redirect(url_for('auth.login'))
    
    # 3.7.12: обычная смена пароля — в профиле; эта страница остаётся для обязательной смены стартового пароля
    if request.method == 'GET' and not getattr(user, 'must_change_password', False):
        return redirect(url_for('account.index') + '#password')
    
    if request.method == 'POST':
        current_password = request.form.get('current_password', '')
        new_password = request.form.get('new_password', '')
        confirm_password = request.form.get('confirm_password', '')
        
        # Проверка текущего пароля
        if not user.check_password(current_password):
            flash('Текущий пароль указан неверно!', 'danger')
            return redirect(url_for('auth.change_password'))
        
        # Валидация нового пароля
        if not new_password or len(new_password) < PASSWORD_MIN_LENGTH:
            flash(f'Новый пароль должен содержать минимум {PASSWORD_MIN_LENGTH} символов!', 'danger')
            return redirect(url_for('auth.change_password'))
        
        if new_password != confirm_password:
            flash('Новые пароли не совпадают!', 'danger')
            return redirect(url_for('auth.change_password'))
        
        # Обновление пароля
        user.set_password(new_password)
        user.must_change_password = False
        
        # Логирование
        log = SystemLog(
            user_id=user.id,
            action='change_password',
            details='Пользователь сменил пароль',
            ip_address=request.remote_addr
        )
        db.session.add(log)
        db.session.commit()
        
        flash('Пароль успешно изменён!', 'success')
        return redirect(url_for('auth.dashboard_by_role'))
    
    return render_template('auth/change_password.html')


@auth_bp.route('/dashboard')
@login_required
def dashboard_by_role():
    """Перенаправление на дашборд по роли"""
    
    user = db.session.get(User, session['user_id'])
    if not user:
        session.clear()
        flash('Пользователь не найден', 'danger')
        return redirect(url_for('auth.login'))
    
    return _redirect_by_role(user)


# ============================================================================
# ✅ ЛЕНДИНГ — ТЕПЕРЬ ПРОСТО РЕДИРЕКТ
# ============================================================================

@auth_bp.route('/')
def landing():
    """Главная страница — переадресация на вход"""
    
    # Если пользователь авторизован — редирект на дашборд
    if 'user_id' in session:
        user = _get_current_user()
        if user:
            return _redirect_by_role(user)
        else:
            session.clear()
    
    # ✅ Если не авторизован — редирект на страницу входа
    return redirect(url_for('auth.login'))


# ============================================================================
# API ENDPOINTS
# ============================================================================

@auth_bp.route('/api/activity/heartbeat', methods=['POST'])
@csrf.exempt
@login_required
def activity_heartbeat():
    """API: обновить активность пользователя"""
    if 'user_id' not in session:
        return jsonify({'status': 'error', 'message': 'Не авторизован'}), 401
    
    try:
        data = request.get_json() or {}
        page = data.get('page', request.referrer or '/')
        UserActivity.update_activity(session['user_id'], page)
        
        # ✅ ИСПРАВЛЕНО: timezone-aware datetime
        return jsonify({
            'status': 'ok',
            'timestamp': datetime.now(timezone.utc).isoformat(),
            'user_id': session['user_id']
        })
    except Exception as e:
        current_app.logger.error(f'Heartbeat error: {e}')
        return jsonify({'status': 'error', 'message': str(e)}), 500


@auth_bp.route('/api/notifications/count')
@login_required
def notifications_count_api():
    """API: количество непрочитанных уведомлений"""
    unread = Notification.query.filter_by(
        user_id=session['user_id'],
        is_read=False
    ).count()
    return jsonify({'unread': unread})