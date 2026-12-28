"""
🏫 Учебный План - Маршруты уведомлений
✅ ИСПРАВЛЕНО: порядок декораторов @csrf.exempt ДО @login_required
✅ Консистентно: session['user_id'] везде
✅ Надёжно: возврат JSON даже при ошибках
✅ Пагинация: .items для шаблона
"""

from flask import (
    Blueprint, render_template, request, redirect, url_for,
    flash, jsonify, current_app, session
)
from decorators import login_required
from models import Notification
from extensions import db, csrf
from datetime import datetime, timezone

notifications_bp = Blueprint('notifications', __name__, url_prefix='/notifications')


# ============================================================================
# 📋 СПИСОК УВЕДОМЛЕНИЙ
# ============================================================================
@notifications_bp.route('/')
@login_required
def notifications_list():
    """Список уведомлений пользователя"""
    try:
        user_id = session.get('user_id')
        if not user_id:
            return redirect(url_for('auth.login'))
        
        page = request.args.get('page', 1, type=int)
        per_page = min(request.args.get('per_page', 50, type=int), 100)
        
        pagination = Notification.query.filter_by(user_id=user_id)\
            .order_by(Notification.created_at.desc())\
            .paginate(page=page, per_page=per_page, error_out=False)
        
        notifications = pagination.items
        unread_count = Notification.query.filter_by(user_id=user_id, is_read=False).count()
        
        return render_template('notifications/list.html',
                              notifications=notifications,
                              unread_count=unread_count,
                              page=page,
                              pagination=pagination)
                              
    except Exception as e:
        current_app.logger.error(f'notifications_list error: {e}', exc_info=True)
        flash('Ошибка загрузки уведомлений', 'danger')
        return redirect(url_for('teacher.dashboard'))


# ============================================================================
# ✅ API: КОЛИЧЕСТВО НЕПРОЧИТАННЫХ (ИСПРАВЛЕНО: порядок декораторов)
# ============================================================================
@notifications_bp.route('/api/count')
@csrf.exempt      # ✅ СНАЧАЛА отключаем CSRF (применяется последним = внешняя обёртка)
@login_required   # ✅ ПОТОМ проверяем авторизацию (применяется первым = внутренняя)
def notifications_count():
    """API: количество непрочитанных"""
    try:
        user_id = session.get('user_id')
        if not user_id:
            return jsonify({'unread': 0, 'status': 'error'}), 401
        
        count = Notification.query.filter_by(user_id=user_id, is_read=False).count()
        return jsonify({'unread': count, 'status': 'ok'})
        
    except Exception as e:
        current_app.logger.error(f'notifications_count error: {e}', exc_info=True)
        return jsonify({'unread': 0, 'status': 'error', 'message': str(e)}), 500


# ============================================================================
# ✅ ПРОЧЕСТЬ ОДНО (порядок декораторов исправлен)
# ============================================================================
@notifications_bp.route('/read/<int:id>', methods=['POST'])
@login_required   # ✅ Потом авторизация
def mark_notification_read(id):
    """Отметить как прочитанное"""
    try:
        user_id = session.get('user_id')
        if not user_id:
            return jsonify({'status': 'error'}), 401
        
        notification = Notification.query.get_or_404(id)
        if notification.user_id != user_id:
            return jsonify({'status': 'error', 'message': 'Доступ запрещён'}), 403
        
        if not notification.is_read:
            notification.is_read = True
            notification.read_at = datetime.now(timezone.utc)
            db.session.commit()
        
        return jsonify({'status': 'ok'})
        
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f'mark_notification_read error: {e}')
        return jsonify({'status': 'error', 'message': str(e)}), 500


# ============================================================================
# ✅ ПРОЧЕСТЬ ВСЕ (порядок декораторов исправлен)
# ============================================================================
@notifications_bp.route('/mark-all-read', methods=['POST'])
@login_required
def mark_all_read():
    try:
        user_id = session.get('user_id')
        if not user_id:
            return jsonify({'status': 'error'}), 401
        
        count = Notification.query.filter_by(user_id=user_id, is_read=False)\
            .update({'is_read': True, 'read_at': datetime.now(timezone.utc)},
                   synchronize_session=False)
        db.session.commit()
        
        if request.headers.get('X-Requested-With') != 'XMLHttpRequest':   # обычная форма (профиль)
            from flask import redirect, url_for
            return redirect(url_for('notifications.notifications_list'))
        return jsonify({'status': 'ok', 'count': count})
        
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f'mark_all_read error: {e}')
        return jsonify({'status': 'error'}), 500


# ============================================================================
# 🗑️ ОЧИСТКА ВСЕХ (порядок декораторов исправлен)
# ============================================================================
@notifications_bp.route('/clear', methods=['POST'])
@login_required   # ✅ Потом авторизация
def clear_notifications():
    """Удалить все уведомления"""
    try:
        user_id = session.get('user_id')
        if not user_id:
            return jsonify({'status': 'error'}), 401
        
        Notification.query.filter_by(user_id=user_id).delete(synchronize_session=False)
        db.session.commit()
        
        return jsonify({'status': 'ok'})
        
    except Exception as e:
        db.session.rollback()
        return jsonify({'status': 'error', 'message': str(e)}), 500


# ============================================================================
# 🔍 ДЕТАЛИ УВЕДОМЛЕНИЯ (не AJAX, порядок не критичен)
# ============================================================================
@notifications_bp.route('/<int:id>')
@login_required
def notification_detail(id):
    """Просмотр уведомления"""
    try:
        user_id = session.get('user_id')
        if not user_id:
            return redirect(url_for('auth.login'))
        
        notification = Notification.query.get_or_404(id)
        if notification.user_id != user_id:
            flash('Доступ запрещён', 'danger')
            return redirect(url_for('notifications.notifications_list'))
        
        if not notification.is_read:
            notification.is_read = True
            notification.read_at = datetime.now(timezone.utc)
            db.session.commit()
        
        return render_template('notifications/detail.html', notification=notification)
        
    except Exception as e:
        current_app.logger.error(f'notification_detail error: {e}')
        flash('Ошибка', 'danger')
        return redirect(url_for('notifications.notifications_list'))


# ============================================================================
# 🔄 УДАЛЕНИЕ ОДНОГО (порядок декораторов исправлен)
# ============================================================================
@notifications_bp.route('/<int:id>/delete', methods=['POST'])
@login_required   # ✅ Потом авторизация
def delete_notification(id):
    """Удалить уведомление"""
    try:
        user_id = session.get('user_id')
        if not user_id:
            return jsonify({'status': 'error'}), 401
        
        notification = Notification.query.get_or_404(id)
        if notification.user_id != user_id:
            return jsonify({'status': 'error'}), 403
        
        db.session.delete(notification)
        db.session.commit()
        
        return jsonify({'status': 'ok'})
        
    except Exception as e:
        db.session.rollback()
        return jsonify({'status': 'error', 'message': str(e)}), 500