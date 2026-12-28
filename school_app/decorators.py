"""
🏫 Учебный План - Декораторы доступа
✅ ИСПРАВЛЕНО: поддержка AJAX-запросов (JSON вместо редиректа)
✅ ИСПРАВЛЕНО: консистентная проверка session['user_id']
✅ УЛУЧШЕНО: логирование и обработка ошибок
✅ СОВМЕСТИМО: с @csrf.exempt в любом порядке
"""

from functools import wraps
from flask import session, redirect, url_for, flash, request, current_app, jsonify
from extensions import db
from models import User


def _is_ajax():
    """Проверка: это AJAX-запрос?"""
    return request.headers.get('X-Requested-With') == 'XMLHttpRequest'


def _unauthorized_response():
    """Возвращает правильный ответ для неавторизованного запроса"""
    if _is_ajax():
        return jsonify({'status': 'error', 'message': 'Требуется авторизация'}), 401
    flash('Пожалуйста, войдите в систему', 'warning')
    return redirect(url_for('auth.login', next=request.url))


def _forbidden_response(message='Доступ запрещён'):
    """Возвращает правильный ответ для запрещённого доступа"""
    if _is_ajax():
        return jsonify({'status': 'error', 'message': message}), 403
    flash(message, 'danger')
    return redirect(url_for('auth.login'))


def login_required(f):
    """
    Требует авторизации
    ✅ Возвращает JSON 401 для AJAX, редирект для обычных запросов
    """
    @wraps(f)
    def decorated_function(*args, **kwargs):
        user_id = session.get('user_id')
        if user_id is None:
            return _unauthorized_response()
        user = db.session.get(User, user_id)
        if not user or not user.is_active:
            session.clear()
            flash('Сессия завершена: учётная запись недоступна', 'warning')
            return _unauthorized_response()
        return f(*args, **kwargs)
    return decorated_function


def admin_required(f):
    """Требует роль администратора"""
    @wraps(f)
    @login_required  # Сначала проверяем авторизацию
    def decorated_function(*args, **kwargs):
        user = User.query.get(session['user_id'])
        
        if not user:
            current_app.logger.warning(f'User not found for session user_id: {session.get("user_id")}')
            session.pop('user_id', None)
            return _unauthorized_response()
        
        if not user.is_active:
            session.pop('user_id', None)
            flash('Ваша учётная запись деактивирована', 'danger')
            return _unauthorized_response()
        
        role_name = user.role_name
        if not role_name or role_name != 'admin':
            current_app.logger.info(f'Access denied: user {user.username} (role: {role_name}) to admin route')
            return _forbidden_response('Требуются права администратора')
        
        return f(*args, **kwargs)
    return decorated_function


def department_head_required(f):
    """Требует роль заведующего кафедрой или админа"""
    @wraps(f)
    @login_required
    def decorated_function(*args, **kwargs):
        user = User.query.get(session['user_id'])
        
        if not user or not user.is_active:
            session.pop('user_id', None)
            return _unauthorized_response()
        
        role_name = user.role_name
        if not role_name or role_name not in ['admin', 'department_head']:
            current_app.logger.info(f'Access denied: user {user.username} (role: {role_name})')
            return _forbidden_response('Требуются права заведующего кафедрой')
        
        return f(*args, **kwargs)
    return decorated_function


def methodist_required(f):
    """Требует роль методиста или админа"""
    @wraps(f)
    @login_required
    def decorated_function(*args, **kwargs):
        user = User.query.get(session['user_id'])
        
        if not user or not user.is_active:
            session.pop('user_id', None)
            return _unauthorized_response()
        
        role_name = user.role_name
        if not role_name or role_name not in ['admin', 'methodist']:
            current_app.logger.info(f'Access denied: user {user.username} (role: {role_name})')
            return _forbidden_response('Требуются права методиста')
        
        return f(*args, **kwargs)
    return decorated_function


def dean_required(f):
    """Требует роль деканата или админа"""
    @wraps(f)
    @login_required
    def decorated_function(*args, **kwargs):
        user = User.query.get(session['user_id'])
        
        if not user or not user.is_active:
            session.pop('user_id', None)
            return _unauthorized_response()
        
        role_name = user.role_name
        if not role_name or role_name not in ['admin', 'dean']:
            current_app.logger.info(f'Access denied: user {user.username} (role: {role_name})')
            return _forbidden_response('Требуются права деканата')
        
        return f(*args, **kwargs)
    return decorated_function


def dispatcher_required(f):
    """Требует роль диспетчера или админа"""
    @wraps(f)
    @login_required
    def decorated_function(*args, **kwargs):
        user = User.query.get(session['user_id'])
        
        if not user or not user.is_active:
            session.pop('user_id', None)
            return _unauthorized_response()
        
        role_name = user.role_name
        if not role_name or role_name not in ['admin', 'dispatcher']:
            current_app.logger.info(f'Access denied: user {user.username} (role: {role_name})')
            return _forbidden_response('Требуются права диспетчера')
        
        return f(*args, **kwargs)
    return decorated_function


def teacher_required(f):
    """Требует роль преподавателя или админа"""
    @wraps(f)
    @login_required
    def decorated_function(*args, **kwargs):
        user = User.query.get(session['user_id'])
        
        if not user or not user.is_active:
            session.pop('user_id', None)
            return _unauthorized_response()
        
        role_name = user.role_name
        if not role_name or role_name not in ['admin', 'teacher']:
            current_app.logger.info(f'Access denied: user {user.username} (role: {role_name})')
            return _forbidden_response('Требуются права преподавателя')
        
        return f(*args, **kwargs)
    return decorated_function


def trial_required(f):
    """Требует активный пробный период"""
    @wraps(f)
    @login_required
    def decorated_function(*args, **kwargs):
        user = User.query.get(session['user_id'])
        
        if not user:
            return _unauthorized_response()
        
        if hasattr(user, 'is_trial_expired') and user.is_trial_expired:
            if _is_ajax():
                return jsonify({'status': 'error', 'message': 'Пробный период истёк'}), 403
            flash('Ваш пробный период истёк. Пожалуйста, выберите тариф.', 'warning')
            return redirect(url_for('auth.trial_expired'))
        
        return f(*args, **kwargs)
    return decorated_function


def trial_limits_required(f):
    """Проверка ограничений пробного периода"""
    @wraps(f)
    @login_required
    def decorated_function(*args, **kwargs):
        user = User.query.get(session['user_id'])
        
        if not user:
            return _unauthorized_response()
        
        if hasattr(user, 'is_trial_active') and user.is_trial_active:
            from models import Student, StudentGroup
            
            if User.query.count() > 50:
                if _is_ajax():
                    return jsonify({'status': 'error', 'message': 'Trial limit: users'}), 403
                flash('⚠️ В пробном периоде максимум 50 пользователей.', 'warning')
                return redirect(url_for('auth.trial_expired'))
            
            if Student.query.count() > 100:
                if _is_ajax():
                    return jsonify({'status': 'error', 'message': 'Trial limit: students'}), 403
                flash('⚠️ В пробном периоде максимум 100 студентов.', 'warning')
                return redirect(url_for('auth.trial_expired'))
            
            if StudentGroup.query.count() > 10:
                if _is_ajax():
                    return jsonify({'status': 'error', 'message': 'Trial limit: groups'}), 403
                flash('⚠️ В пробном периоде максимум 10 групп.', 'warning')
                return redirect(url_for('auth.trial_expired'))
        
        if hasattr(user, 'is_trial_expired') and user.is_trial_expired:
            if _is_ajax():
                return jsonify({'status': 'error', 'message': 'Пробный период истёк'}), 403
            flash('Ваш пробный период истёк.', 'warning')
            return redirect(url_for('auth.trial_expired'))
        
        return f(*args, **kwargs)
    return decorated_function


def demo_required(f):
    """Декоратор для маршрутов с проверкой демо-лимитов"""
    @wraps(f)
    @login_required
    def decorated_function(*args, **kwargs):
        from utils.demo_db import switch_to_demo_db, switch_to_main_db, check_demo_limits, get_demo_status
        
        user = User.query.get(session['user_id'])
        if not user:
            return _unauthorized_response()
        
        demo_status = get_demo_status(user)
        
        if demo_status.get('is_demo'):
            if not switch_to_demo_db(user.id):
                if _is_ajax():
                    return jsonify({'status': 'error', 'message': 'Ошибка инициализации демо'}), 500
                flash('Ошибка инициализации демо-режима', 'danger')
                switch_to_main_db()
                return redirect(url_for('auth.trial_expired'))
            
            limits = check_demo_limits(user)
            exceeded = [k for k, v in limits.items() if not v.get('ok')]
            
            if exceeded and request.method == 'POST':
                if _is_ajax():
                    return jsonify({'status': 'error', 'message': f'Demo limit: {", ".join(exceeded)}'}), 403
                flash(f'Превышен лимит демо-режима: {", ".join(exceeded)}', 'warning')
                switch_to_main_db()
                return redirect(url_for('auth.pricing'))
            
            session['demo_mode'] = True
            session['demo_limits'] = limits
            session['demo_days_left'] = demo_status.get('days_left', 0)
        else:
            switch_to_main_db()
            session.pop('demo_mode', None)
            session.pop('demo_limits', None)
            session.pop('demo_days_left', None)
        
        try:
            return f(*args, **kwargs)
        finally:
            switch_to_main_db()
    
    return decorated_function