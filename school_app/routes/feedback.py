"""
🏫 Учебный План - Система обратной связи
✅ Отправка ошибок и пожеланий от пользователей
✅ Админ-панель для разработчиков
✅ Уведомления о новых обращениях
✅ 🌐 Интеграция с удалённым сервером обращений (feedback-server)
✅ 🌍 Поддержка часовых поясов для распределённых инстансов
✅ 🔧 ИСПРАВЛЕНО: настройки читаются из БД при каждом запросе (не из кеша config)
✅ 🔧 ИСПРАВЛЕНО: кеш клиента инвалидируется при изменении конфига в БД
"""

import csv
import hashlib
import io
import json
import re
import time
import os
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional, Dict, Any

import requests
from flask import (
    Blueprint, render_template, request, redirect, url_for,
    flash, session, current_app, jsonify, make_response
)
from sqlalchemy import func

from decorators import login_required, admin_required
from extensions import db, csrf
from models import Feedback, FeedbackMessage, FeedbackAttachment, User, SystemLog, Notification, SystemSetting
from utils.timezone import utc_now, to_utc, format_datetime

feedback_bp = Blueprint('feedback', __name__, url_prefix='/feedback')


# ============================================================================
# 🔧 ЧТЕНИЕ КОНФИГА ИЗ БД (всегда актуально, без кеша app.config)
# ============================================================================

def _get_remote_feedback_config() -> Dict[str, Any]:
    """
    Читает актуальные настройки интеграции из таблицы SystemSetting.

    Почему не из app.config:
    - load_system_settings_into_config() вызывается только в __main__
    - При запуске через WSGI/gunicorn этот блок не выполняется
    - Настройки могут меняться в runtime через админ-панель

    Возвращает словарь с ключами в UPPER_CASE, значения уже приведены к нужным типам.
    """
    keys = [
        'remote_feedback_enabled',
        'remote_feedback_api_url',
        'remote_feedback_api_key',
        'remote_feedback_mode',
        'remote_feedback_timeout',
        'remote_feedback_send_timezone',
        'remote_feedback_queue_path',
    ]

    try:
        settings = SystemSetting.query.filter(
            SystemSetting.key.in_(keys)
        ).all()

        result: Dict[str, Any] = {}
        for s in settings:
            key = s.key.upper()
            val = s.value

            if val is None:
                result[key] = None
            elif val.lower() in ('true', '1', 'yes', 'on'):
                result[key] = True
            elif val.lower() in ('false', '0', 'no', 'off'):
                result[key] = False
            elif val.isdigit():
                result[key] = int(val)
            else:
                result[key] = val

        return result

    except Exception as e:
        current_app.logger.error(f'❌ Failed to read remote feedback config from DB: {e}')
        return {}


# ============================================================================
# 🌐 СЕРВИС ДЛЯ РАБОТЫ С УДАЛЁННЫМ СЕРВЕРОМ ОБРАЩЕНИЙ
# ============================================================================

class RemoteFeedbackClient:
    """Клиент для синхронизации с удалённым сервером обращений"""

    def __init__(self, api_url: str, api_key: str, timeout: int = 30, send_timezone: bool = True):
        self.api_url = api_url.rstrip('/')
        self.api_key = api_key
        self.timeout = timeout
        self.send_timezone = send_timezone
        self.session = requests.Session()
        self.session.headers.update({
            'Authorization': f'Bearer {api_key}',
            'Content-Type': 'application/json',
            'User-Agent': 'SchoolPlan/3.1 Feedback Client'
        })

    def _make_request(self, method: str, endpoint: str, data: Optional[Dict] = None) -> Optional[Dict]:
        """Выполняет HTTP-запрос с обработкой ошибок и повторными попытками"""
        url = f"{self.api_url}/{endpoint.lstrip('/')}"
        max_retries = 3
        retry_delay = 1  # секунды

        # Добавляем часовой пояс в заголовок если нужно
        if self.send_timezone:
            self.session.headers['X-Client-Timezone'] = current_app.config.get('APP_TIMEZONE', 'UTC')

        for attempt in range(max_retries):
            try:
                response = self.session.request(
                    method=method,
                    url=url,
                    json=data,
                    timeout=self.timeout
                )

                if response.status_code in (200, 201, 204):
                    return response.json() if response.content else {'success': True}
                elif response.status_code == 401:
                    current_app.logger.error(f'Authentication failed: {response.text}')
                    return None
                elif response.status_code >= 500:
                    current_app.logger.warning(
                        f'Server error {response.status_code}, retry {attempt + 1}/{max_retries}'
                    )
                    time.sleep(retry_delay * (2 ** attempt))  # Экспоненциальная задержка
                    continue
                else:
                    current_app.logger.error(f'API error {response.status_code}: {response.text[:200]}')
                    return None

            except requests.exceptions.Timeout:
                current_app.logger.warning(f'Timeout on attempt {attempt + 1}/{max_retries}')
                time.sleep(retry_delay * (attempt + 1))
            except requests.exceptions.ConnectionError:
                current_app.logger.warning(f'Connection error on attempt {attempt + 1}/{max_retries}')
                time.sleep(retry_delay * (attempt + 1))
            except Exception as e:
                current_app.logger.error(f'Unexpected error: {e}')
                break

        return None

    def send_feedback(self, feedback: Feedback) -> Optional[str]:
        """
        Отправляет новое обращение на удалённый сервер.
        Возвращает remote_id при успехе, None при ошибке.
        """
        # ✅ Строим webhook_url — куда сервер пришлёт ответ когда закроет обращение
        try:
            webhook_url = url_for('feedback.webhook_receive', _external=True)
        except Exception:
            webhook_url = current_app.config.get('REMOTE_FEEDBACK_WEBHOOK_URL', None)

        payload = {
            'external_id': str(feedback.id),
            'user_id': feedback.user_id,
            'username': feedback.user.username if feedback.user else None,
            'type': feedback.type,
            'title': feedback.title,
            'description': feedback.description,
            'page_url': feedback.page_url,
            'browser_info': feedback.browser_info,
            'priority': feedback.priority,
            # ✅ Даты всегда в UTC с указанием часового пояса
            'created_at': to_utc(feedback.created_at).isoformat() if feedback.created_at else None,
            'client_timezone': current_app.config.get('APP_TIMEZONE', 'UTC'),
            # ✅ Куда сервер отправит ответ (webhook)
            'webhook_url': webhook_url,
        }

        result = self._make_request('POST', '/feedback', payload)

        if result and result.get('id'):
            feedback.remote_id = result['id']
            feedback.synced_at = utc_now()
            db.session.commit()

            log = SystemLog(
                user_id=feedback.user_id,
                action='feedback_synced',
                resource_type='feedback',
                resource_id=feedback.id,
                details=(
                    f'Обращение #{feedback.id} синхронизировано с удалённым сервером '
                    f'(remote_id: {result["id"]})'
                )
            )
            db.session.add(log)

            current_app.logger.info(
                f'✅ Feedback #{feedback.id} synced to remote server as #{result["id"]}'
            )
            return result['id']

        return None

    def update_status(
        self,
        feedback: Feedback,
        new_status: str,
        response_text: Optional[str] = None
    ) -> bool:
        """Обновляет статус и ответ на удалённом сервере"""
        if not feedback.remote_id:
            return False

        payload = {
            'status': new_status,
            'developer_response': response_text,
            'updated_at': utc_now().isoformat(),
            'updated_by': session.get('user_id'),
        }

        result = self._make_request('PATCH', f'/feedback/{feedback.remote_id}', payload)

        if result and result.get('success'):
            feedback.last_synced_at = utc_now()
            db.session.commit()
            current_app.logger.info(f'✅ Feedback #{feedback.id} status updated on remote server')
            return True

        return False

    def fetch_responses(self, limit: int = 50) -> list:
        """Получает новые ответы от удалённого сервера"""
        result = self._make_request('GET', f'/feedback/responses?limit={limit}')

        if result and result.get('items'):
            current_app.logger.info(
                f'Fetched {len(result["items"])} responses from remote server'
            )
            return result['items']

        return []


# ============================================================================
# 🔄 ГЛОБАЛЬНЫЙ ЭКЗЕМПЛЯР КЛИЕНТА (ленивая инициализация с инвалидацией кеша)
# ============================================================================

_remote_client: Optional[RemoteFeedbackClient] = None
_remote_client_config_hash: Optional[str] = None  # для инвалидации кеша при смене конфига


def get_remote_feedback_client() -> Optional[RemoteFeedbackClient]:
    """
    Получает или создаёт экземпляр клиента.

    ✅ Конфиг читается из БД при каждом вызове (не из app.config).
    ✅ Кеш клиента инвалидируется если URL или API-ключ изменились в БД.
    """
    global _remote_client, _remote_client_config_hash

    # Читаем актуальный конфиг из БД
    cfg = _get_remote_feedback_config()

    if not cfg.get('REMOTE_FEEDBACK_ENABLED'):
        current_app.logger.debug('Синхронизация обращений отключена в настройках')
        return None

    api_url = cfg.get('REMOTE_FEEDBACK_API_URL')
    api_key = cfg.get('REMOTE_FEEDBACK_API_KEY')

    if not api_url or not api_key:
        current_app.logger.warning(
            '⚠️ Remote feedback: missing REMOTE_FEEDBACK_API_URL or REMOTE_FEEDBACK_API_KEY in SystemSetting'
        )
        return None

    # Инвалидируем кеш если URL или ключ изменились
    config_hash = hashlib.sha256(f"{api_url}:{api_key}".encode()).hexdigest()

    if _remote_client is None or _remote_client_config_hash != config_hash:
        timeout = cfg.get('REMOTE_FEEDBACK_TIMEOUT', 30)
        send_tz = cfg.get('REMOTE_FEEDBACK_SEND_TIMEZONE', True)

        _remote_client = RemoteFeedbackClient(api_url, api_key, timeout, send_tz)
        _remote_client_config_hash = config_hash
        current_app.logger.info(f'🔌 Remote feedback client (re)initialized → {api_url}')

    return _remote_client


# ============================================================================
# 📦 ОЧЕРЕДЬ ДЛЯ ОФЛАЙН-РЕЖИМА (если REMOTE_FEEDBACK_MODE=queue)
# ============================================================================

def _queue_for_retry(
    action: str,
    feedback_id: int,
    payload: Dict,
    remote_id: Optional[str] = None
):
    """Добавляет запрос в локальную очередь для повторной попытки"""
    cfg = _get_remote_feedback_config()
    if cfg.get('REMOTE_FEEDBACK_MODE') != 'queue':
        return

    queue_path_str = cfg.get('REMOTE_FEEDBACK_QUEUE_PATH') or current_app.config.get('REMOTE_FEEDBACK_QUEUE_PATH')
    if not queue_path_str:
        current_app.logger.warning('⚠️ REMOTE_FEEDBACK_QUEUE_PATH not set, cannot queue item')
        return

    queue_path = Path(queue_path_str)
    queue_path.mkdir(exist_ok=True)

    import uuid
    item = {
        'id': str(uuid.uuid4()),
        'action': action,
        'feedback_id': feedback_id,
        'remote_id': remote_id,
        'payload': payload,
        'created_at': utc_now().isoformat(),
        'retry_count': 0,
        'retry_at': utc_now().timestamp(),
    }

    item_file = queue_path / f"{item['id']}.json"
    with open(item_file, 'w', encoding='utf-8') as f:
        json.dump(item, f, ensure_ascii=False, indent=2)

    current_app.logger.debug(f'📥 Queued {action} for feedback #{feedback_id}')


def _process_feedback_queue() -> int:
    """Обрабатывает очередь отложенных запросов"""
    cfg = _get_remote_feedback_config()
    if cfg.get('REMOTE_FEEDBACK_MODE') != 'queue':
        return 0

    client = get_remote_feedback_client()
    if not client:
        return 0

    queue_path_str = cfg.get('REMOTE_FEEDBACK_QUEUE_PATH') or current_app.config.get('REMOTE_FEEDBACK_QUEUE_PATH')
    if not queue_path_str:
        return 0

    queue_path = Path(queue_path_str)
    if not queue_path.exists():
        return 0

    processed = 0

    for item_file in queue_path.glob('*.json'):
        try:
            with open(item_file, 'r', encoding='utf-8') as f:
                item = json.load(f)

            action = item.get('action')
            feedback_id = item.get('feedback_id')
            payload = item.get('payload')
            remote_id = item.get('remote_id')

            feedback = Feedback.query.get(feedback_id)
            if not feedback:
                item_file.unlink()  # Удаляем несуществующие
                continue

            success = False
            if action == 'send':
                result = client._make_request('POST', '/feedback', payload)
                success = bool(result and result.get('id'))
                if success:
                    feedback.remote_id = result['id']
                    feedback.synced_at = utc_now()

            elif action == 'update' and remote_id:
                result = client._make_request('PATCH', f'/feedback/{remote_id}', payload)
                success = bool(result and result.get('success'))
                if success:
                    feedback.last_synced_at = utc_now()

            if success:
                db.session.commit()
                item_file.unlink()
                processed += 1
                current_app.logger.info(f'✅ Queued item {item_file.name} processed successfully')
            else:
                retry_count = item.get('retry_count', 0) + 1
                if retry_count >= 5:
                    failed_dir = queue_path / 'failed'
                    failed_dir.mkdir(exist_ok=True)
                    item_file.rename(failed_dir / item_file.name)
                    current_app.logger.error(
                        f'❌ Item {item_file.name} moved to failed/ after {retry_count} retries'
                    )
                else:
                    item['retry_count'] = retry_count
                    item['retry_at'] = utc_now().timestamp() + 300  # +5 мин
                    with open(item_file, 'w', encoding='utf-8') as f:
                        json.dump(item, f, ensure_ascii=False, indent=2)

        except Exception as e:
            current_app.logger.error(f'❌ Error processing queue item {item_file}: {e}')

    return processed


# ============================================================================
# 🔔 УВЕДОМЛЕНИЯ И СИНХРОНИЗАЦИЯ
# ============================================================================


def _get_feedback_admin_link(feedback_id):
    """Всегда возвращает локальную ссылку на обращение."""
    try:
        return url_for('feedback.admin_feedback_detail', id=feedback_id)
    except Exception:
        return f'/feedback/admin/{feedback_id}'


def _notify_developers(feedback: Feedback):
    """Отправить уведомление разработчикам о новом обращении"""
    try:
        # In-app уведомления всем админам
        admins = User.query.filter_by(role='admin').all()
        for admin in admins:
            notif = Notification(
                user_id=admin.id,
                title='🐛 Новое обращение',
                message=f'{feedback.type}: {feedback.title[:100]}',
                type='warning' if feedback.type == 'bug' else 'info',
                link=_get_feedback_admin_link(feedback.id)
            )
            db.session.add(notif)

        # Email-уведомления (если настроено)
        try:
            dev_emails = current_app.config.get('DEVELOPER_EMAILS', [])
            if dev_emails and current_app.config.get('MAIL_SERVER'):
                from utils.email import send_template_email
                send_template_email(
                    template_name='new_feedback',
                    subject=f'🔔 {feedback.type.upper()}: {feedback.title}',
                    recipients=dev_emails,
                    feedback=feedback,
                    user=feedback.user.username if feedback.user else 'Аноним',
                    page_url=feedback.page_url,
                    created_at=format_datetime(
                        feedback.created_at,
                        current_app.config.get('DATETIME_FORMAT', '%d.%m.%Y %H:%M'),
                        current_app.config.get('APP_TIMEZONE', 'UTC')
                    )
                )
        except Exception as e:
            current_app.logger.debug(f'Email notification failed (ignored): {e}')

        # ✅ Синхронизация с удалённым сервером
        _sync_feedback_to_remote(feedback)

    except Exception as e:
        current_app.logger.error(f'❌ Notify developers error: {e}')


def _sync_feedback_to_remote(feedback: Feedback):
    """
    Синхронизирует обращение с удалённым сервером.

    ✅ Конфиг читается из БД — актуален всегда, не зависит от момента запуска.
    """
    cfg = _get_remote_feedback_config()

    enabled = cfg.get('REMOTE_FEEDBACK_ENABLED')
    url = cfg.get('REMOTE_FEEDBACK_API_URL')
    key = cfg.get('REMOTE_FEEDBACK_API_KEY')
    mode = cfg.get('REMOTE_FEEDBACK_MODE', 'sync')
    timeout = cfg.get('REMOTE_FEEDBACK_TIMEOUT', 30)

    current_app.logger.info(
        f'🔍 Sync check: enabled={enabled}, url={url}, '
        f'key={"***" if key else None}, mode={mode}, timeout={timeout}'
    )

    if not enabled:
        current_app.logger.warning(
            '⚠️ Remote feedback sync DISABLED (REMOTE_FEEDBACK_ENABLED is False/None in SystemSetting)'
        )
        return

    if not url or not key:
        current_app.logger.warning(
            '⚠️ Remote feedback sync DISABLED (missing URL or API key in SystemSetting)'
        )
        return

    client = get_remote_feedback_client()
    if not client:
        current_app.logger.warning('⚠️ Remote feedback client not initialized')
        return

    try:
        if mode == 'sync':
            current_app.logger.info(f'📤 Sending feedback #{feedback.id} to {url}/feedback')
            remote_id = client.send_feedback(feedback)
            if remote_id:
                current_app.logger.info(
                    f'✅ Feedback #{feedback.id} synced to remote as #{remote_id}'
                )
            else:
                current_app.logger.warning(
                    f'⚠️ Failed to sync feedback #{feedback.id} to remote server'
                )

        elif mode == 'queue':
            payload = {
                'external_id': str(feedback.id),
                'user_id': feedback.user_id,
                'username': feedback.user.username if feedback.user else None,
                'type': feedback.type,
                'title': feedback.title,
                'description': feedback.description,
                'page_url': feedback.page_url,
                'browser_info': feedback.browser_info,
                'priority': feedback.priority,
                'created_at': to_utc(feedback.created_at).isoformat() if feedback.created_at else None,
                'client_timezone': current_app.config.get('APP_TIMEZONE', 'UTC'),
            }
            _queue_for_retry('send', feedback.id, payload)
            current_app.logger.debug(f'📥 Feedback #{feedback.id} queued for sync')

    except Exception as e:
        current_app.logger.error(f'❌ Remote sync error: {e}', exc_info=True)


def _sync_feedback_status_to_remote(
    feedback: Feedback,
    new_status: str,
    response_text: Optional[str] = None
):
    """
    Синхронизирует изменение статуса с удалённым сервером.

    ✅ Конфиг читается из БД.
    """
    cfg = _get_remote_feedback_config()

    if not cfg.get('REMOTE_FEEDBACK_ENABLED') or not feedback.remote_id:
        return

    client = get_remote_feedback_client()
    if not client:
        return

    mode = cfg.get('REMOTE_FEEDBACK_MODE', 'sync')

    try:
        if mode == 'sync':
            success = client.update_status(feedback, new_status, response_text)
            if success:
                current_app.logger.info(f'✅ Status synced for feedback #{feedback.id}')
            else:
                current_app.logger.warning(
                    f'⚠️ Failed to sync status for feedback #{feedback.id}'
                )

        elif mode == 'queue':
            payload = {
                'status': new_status,
                'developer_response': response_text,
                'updated_at': utc_now().isoformat(),
            }
            _queue_for_retry('update', feedback.id, payload, remote_id=feedback.remote_id)

    except Exception as e:
        current_app.logger.error(f'❌ Remote status sync error: {e}')


# ============================================================================
# 🔧 ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ
# ============================================================================

def _get_current_user() -> Optional[User]:
    """Получить текущего пользователя"""
    if 'user_id' not in session:
        return None
    return db.session.get(User, session['user_id'])


def _sanitize_text(text: str, max_length: int = 5000) -> str:
    """Санитизация текста (защита от XSS)"""
    if not text:
        return ''
    text = re.sub(r'<script.*?>.*?</script>', '', text, flags=re.DOTALL)
    text = re.sub(r'[<>{}]', '', text)
    return text[:max_length].strip()


# ============================================================================
# 📤 ОТПРАВКА ОБРАЩЕНИЯ (для всех авторизованных пользователей)
# ============================================================================

@feedback_bp.route('/submit', methods=['POST'])
@login_required
def submit_feedback():
    """Обработка формы отправки обращения"""
    if 'user_id' not in session:
        flash('Сессия истекла. Войдите заново.', 'danger')
        return redirect(url_for('auth.login'))

    feedback_type = request.form.get('type', 'other')
    title = request.form.get('title', '').strip()
    description = request.form.get('description', '').strip()
    priority = request.form.get('priority', 'medium')
    page_url = request.form.get('page_url', '').strip() or request.referrer

    if not title or len(title) < 5:
        flash('Заголовок должен содержать минимум 5 символов', 'danger')
        return redirect(request.referrer or url_for('teacher.dashboard'))

    if not description or len(description) < 20:
        flash('Описание должно содержать минимум 20 символов', 'danger')
        return redirect(request.referrer or url_for('teacher.dashboard'))

    valid_types = ['bug', 'feature', 'question', 'other']
    if feedback_type not in valid_types:
        feedback_type = 'other'

    valid_priorities = ['low', 'medium', 'high', 'critical']
    if priority not in valid_priorities:
        priority = 'medium'

    title = _sanitize_text(title, max_length=200)
    description = _sanitize_text(description, max_length=5000)
    browser_info = request.headers.get('User-Agent', '')[:200]

    try:
        feedback = Feedback(
            user_id=session['user_id'],
            type=feedback_type,
            title=title,
            description=description,
            priority=priority,
            page_url=page_url[:500] if page_url else None,
            browser_info=browser_info,
            status='new'
        )
        db.session.add(feedback)
        db.session.flush()  # Получаем feedback.id до commit

        log = SystemLog(
            user_id=session['user_id'],
            action='submit_feedback',
            resource_type='feedback',
            resource_id=feedback.id,
            details=f'Отправлено обращение: {feedback_type} - {title[:50]}',
            ip_address=request.remote_addr
        )
        db.session.add(log)

        # ✅ Уведомление админам + синхронизация с удалённым сервером
        _notify_developers(feedback)

        # ✅ Обработка очереди (если режим queue)
        cfg = _get_remote_feedback_config()
        if cfg.get('REMOTE_FEEDBACK_MODE') == 'queue':
            _process_feedback_queue()

        user_notif = Notification(
            user_id=session['user_id'],
            title='📋 Обращение отправлено',
            message=f'Ваше обращение "{title[:50]}" принято в работу',
            type='info',
            link=url_for('feedback.feedback_detail', id=feedback.id)
        )
        db.session.add(user_notif)

        db.session.commit()

        flash(
            'Спасибо! Ваше обращение отправлено разработчикам. Мы свяжемся с вами в ближайшее время.',
            'success'
        )

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f'❌ Error submitting feedback: {e}')
        flash('Ошибка при отправке обращения. Попробуйте ещё раз.', 'danger')

    redirect_url = request.referrer
    if not redirect_url or 'submit' in redirect_url:
        redirect_url = url_for('feedback.my_feedback')

    return redirect(redirect_url)


@feedback_bp.route('/submit-api', methods=['POST'])
@login_required
def submit_feedback_api():
    """API: Отправка обращения через JSON"""
    try:
        data = request.get_json()

        if not data:
            return jsonify({'status': 'error', 'message': 'JSON body required'}), 400

        feedback_type = data.get('type', 'other')
        title = data.get('title', '').strip()
        description = data.get('description', '').strip()
        priority = data.get('priority', 'medium')
        page_url     = data.get('page_url', request.referrer)
        user_role    = data.get('user_role', '')
        user_display = data.get('user_display', '')
        # Если роль не передана — берём из сессии
        if not user_role and 'user_id' in session:
            from models import User as _U
            _u = db.session.get(_U, session['user_id'])
            if _u:
                user_role    = _u.role or ''
                user_display = _u.full_name or _u.username or ''

        if not title or len(title) < 5:
            return jsonify({'status': 'error', 'message': 'Заголовок слишком короткий'}), 400

        if not description or len(description) < 20:
            return jsonify({'status': 'error', 'message': 'Описание слишком короткое'}), 400

        valid_types = ['bug', 'feature', 'question', 'other']
        if feedback_type not in valid_types:
            feedback_type = 'other'

        valid_priorities = ['low', 'medium', 'high', 'critical']
        if priority not in valid_priorities:
            priority = 'medium'

        title = _sanitize_text(title, max_length=200)
        description = _sanitize_text(description, max_length=5000)
        # Роль берётся из сессии
        _uid_fb = session.get('user_id')
        if _uid_fb:
            _u_fb = db.session.get(User, _uid_fb)
            if _u_fb:
                _r = _u_fb.role or ''
                _n = _u_fb.full_name or _u_fb.username or ''
                browser_info = f'role:{_r}|name:{_n}'
            else:
                browser_info = request.headers.get('User-Agent','')[:200]
        else:
            browser_info = request.headers.get('User-Agent','')[:200]

        feedback = Feedback(
            user_id=session['user_id'],
            type=feedback_type,
            title=title,
            description=description,
            priority=priority,
            page_url=page_url[:500] if page_url else None,
            browser_info=browser_info,
            status='new'
        )
        db.session.add(feedback)
        db.session.flush()

        log = SystemLog(
            user_id=session['user_id'],
            action='submit_feedback_api',
            resource_type='feedback',
            resource_id=feedback.id,
            details=f'API: {feedback_type} - {title[:50]}',
            ip_address=request.remote_addr
        )
        db.session.add(log)

        _notify_developers(feedback)

        cfg = _get_remote_feedback_config()
        if cfg.get('REMOTE_FEEDBACK_MODE') == 'queue':
            _process_feedback_queue()

        db.session.commit()

        return jsonify({
            'status': 'ok',
            'message': 'Обращение отправлено',
            'feedback_id': feedback.id
        }), 201

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f'❌ Feedback API error: {e}')
        return jsonify({'status': 'error', 'message': 'Внутренняя ошибка сервера'}), 500


# ============================================================================
# 👤 МОИ ОБРАЩЕНИЯ (для пользователя)
# ============================================================================

@feedback_bp.route('/my')
@login_required
def my_feedback():
    """Список обращений текущего пользователя"""
    page = request.args.get('page', 1, type=int)
    per_page = request.args.get('per_page', 20, type=int)

    feedbacks = Feedback.query.filter_by(user_id=session['user_id'])\
        .order_by(Feedback.updated_at.desc())\
        .paginate(page=page, per_page=per_page, error_out=False)

    stats = {
        'total': Feedback.query.filter_by(user_id=session['user_id']).count(),
        'new': Feedback.query.filter_by(user_id=session['user_id'], status='new').count(),
        'in_progress': Feedback.query.filter_by(user_id=session['user_id'], status='in_progress').count(),
        'resolved': Feedback.query.filter_by(user_id=session['user_id'], status='resolved').count(),
        'with_response': Feedback.query.filter_by(user_id=session['user_id'])
            .filter(Feedback.developer_response != None).count()
    }

    return render_template('feedback/my_feedback.html',
                           feedbacks=feedbacks,
                           stats=stats)


@feedback_bp.route('/<int:id>')
@login_required
def feedback_detail(id):
    """Детали конкретного обращения"""
    feedback = Feedback.query.get_or_404(id)

    current_user = _get_current_user()
    if not current_user:
        flash('Пользователь не найден', 'danger')
        return redirect(url_for('auth.login'))

    is_author = feedback.user_id == current_user.id
    is_admin = current_user.role_name == 'admin'

    if not is_author and not is_admin:
        flash('Доступ запрещён', 'danger')
        return redirect(url_for('feedback.my_feedback'))

    # История переписки
    try:
        from models import FeedbackMessage
        messages = feedback.messages.order_by(
            FeedbackMessage.created_at.asc()
        ).all()
    except Exception:
        messages = []

    if is_admin:
        # Для администратора — расширенный шаблон с историей, similar и LS-ссылкой
        try:
            if not feedback.is_read:
                feedback.is_read = True
                if feedback.status == 'new':
                    feedback.status = 'viewed'
                db.session.commit()
        except Exception as _e:
            current_app.logger.warning(f'mark_read: {_e}')
        try:
            url_setting = SystemSetting.query.filter_by(key='remote_feedback_api_url').first()
            api_url = (url_setting.value or '').strip() if url_setting else ''
            base_url = api_url.rstrip('/')
            if base_url.endswith('/api/v1'):
                base_url = base_url[:-7]
        except Exception:
            base_url = ''
        ls_detail_url = None
        if base_url and feedback.remote_id:
            ls_detail_url = f'{base_url}/admin/feedback/{feedback.remote_id}'
        elif base_url:
            ls_detail_url = f'{base_url}/admin/feedback'
        similar = Feedback.query.filter(
            Feedback.type == feedback.type,
            Feedback.id != feedback.id,
        ).order_by(Feedback.created_at.desc()).limit(5).all()
        last_message_id = messages[-1].id if messages else 0
        return render_template('admin/feedback_detail.html',
                               feedback=feedback,
                               messages=messages,
                               similar=similar,
                               ls_detail_url=ls_detail_url,
                               is_author=is_author,
                               is_admin=is_admin,
                               last_message_id=last_message_id)

    last_message_id = messages[-1].id if messages else 0
    # Публичный адрес сервера лицензий (для ссылок); статус оператора берётся через /feedback/operator-status
    try:
        from utils.ls_url import public_url
        _ls_url = SystemSetting.query.filter_by(key='remote_feedback_api_url').first()
        ls_base_url = public_url(_ls_url.value if _ls_url else '')
    except Exception:
        ls_base_url = 'https://up-360.ru'
    return render_template('feedback/feedback_detail.html',
                           feedback=feedback,
                           messages=messages,
                           ls_base_url=ls_base_url,
                           is_author=is_author,
                           is_admin=is_admin,
                           last_message_id=last_message_id)

@feedback_bp.route('/<int:id>/message', methods=['POST'])
@login_required
def feedback_add_message(id):
    """Отправка сообщения клиентом в существующем обращении (продолжение переписки)."""
    feedback = Feedback.query.get_or_404(id)
    current_user = _get_current_user()
    if not current_user:
        flash('Пользователь не найден', 'danger')
        return redirect(url_for('auth.login'))

    is_author = feedback.user_id == current_user.id
    is_admin = current_user.role_name == 'admin'
    if not is_author and not is_admin:
        flash('Доступ запрещён', 'danger')
        return redirect(url_for('feedback.my_feedback'))

    from utils.attachments import MAX_MESSAGE_LEN, MAX_FILES, check_upload
    body = (request.form.get('body') or '').strip()
    new_files = [f for f in request.files.getlist('attachment') if f and f.filename]
    if len(body) > MAX_MESSAGE_LEN:
        flash(f'Сообщение слишком длинное: {len(body)} символов, максимум {MAX_MESSAGE_LEN}', 'warning')
        return redirect(url_for('feedback.feedback_detail', id=id))
    if not body and not new_files and not request.form.getlist('attachment_id'):
        flash('Напишите сообщение или прикрепите файл', 'warning')
        return redirect(url_for('feedback.feedback_detail', id=id))
    if not body:
        body = '(файл)'
    failed = []          # «имя: причина» для файлов, которые не удалось принять или доставить

    from crypto_utils import _compute_body_hash
    msg = FeedbackMessage(
        feedback_id=feedback.id,
        body_hash=_compute_body_hash(body),
        sender_type='user',
        sender_name=current_user.username,
        body=body,
    )
    db.session.add(msg)
    feedback.updated_at = datetime.utcnow()
    db.session.flush()  # получаем msg.id
    # Файлы, пришедшие вместе с сообщением: проверяем и сохраняем сразу привязанными к нему
    if new_files:
        import secrets as _secrets
        _updir = os.path.join(current_app.config['UPLOAD_FOLDER'], 'feedback')
        os.makedirs(_updir, exist_ok=True)
        for _f in new_files[:MAX_FILES]:
            _name, _ext, _size, _why = check_upload(_f)
            if _why:
                failed.append(f'{_name or _f.filename}: {_why}')
                continue
            _stored = f'{_secrets.token_hex(12)}.{_ext}'
            _f.save(os.path.join(_updir, _stored))
            db.session.add(FeedbackAttachment(
                feedback_id=feedback.id, message_id=msg.id, filename=_name, stored_name=_stored,
                size_bytes=_size, uploaded_by='support' if current_user.role_name == 'admin' else 'user'))
        for _f in new_files[MAX_FILES:]:
            failed.append(f'{_f.filename}: не больше {MAX_FILES} файлов за раз')
        db.session.flush()
    # Вложения, загруженные старым способом (по одному, до отправки): привязываем к сообщению
    pending_att_ids = request.form.getlist('attachment_id')
    if pending_att_ids:
        for att_id in pending_att_ids:
            try:
                att = FeedbackAttachment.query.filter_by(
                    id=int(att_id), feedback_id=feedback.id, message_id=None
                ).first()
                if att:
                    att.message_id = msg.id
            except Exception:
                pass
    db.session.commit()

    # Отправляем на License Server, если обращение синхронизировано
    if feedback.remote_id:
        try:
            cfg = _get_remote_feedback_config()
            api_url = cfg.get('REMOTE_FEEDBACK_API_URL', '').rstrip('/')
            api_key = cfg.get('REMOTE_FEEDBACK_API_KEY', '')
            if api_url and api_key:
                import requests as _req
                resp = _req.post(
                    f'{api_url}/feedback/{feedback.remote_id}/message',
                    headers={'Authorization': f'Bearer {api_key}'},
                    json={'body': body, 'sender_name': current_user.username},
                    timeout=10
                )
                if resp.status_code == 200:
                    result = resp.json()
                    remote_msg_id = str(result.get('message', {}).get('id', ''))
                    if remote_msg_id:
                        # Отправляем вложения на LS
                        atts = FeedbackAttachment.query.filter_by(message_id=msg.id).all()
                        for att in atts:
                            try:
                                _updir = os.path.join(current_app.config['UPLOAD_FOLDER'], 'feedback')
                                _fpath = os.path.join(_updir, att.stored_name)
                                if os.path.exists(_fpath):
                                    with open(_fpath, 'rb') as _f:
                                        _ar = _req.post(
                                            f'{api_url}/feedback/{feedback.remote_id}/attachment',
                                            headers={'Authorization': f'Bearer {api_key}'},
                                            files={'attachment': (att.filename, _f)},
                                            data={'message_id': remote_msg_id},
                                            timeout=30
                                        )
                                    if _ar.status_code != 200:
                                        try:
                                            _why = (_ar.json() or {}).get('error') or f'HTTP {_ar.status_code}'
                                        except Exception:
                                            _why = f'HTTP {_ar.status_code}'
                                        failed.append(f'{att.filename}: поддержка не приняла файл ({_why})')
                            except Exception as _ae:
                                failed.append(f'{att.filename}: нет связи с поддержкой')
                                current_app.logger.warning(f'Не удалось отправить вложение на LS: {_ae}')
                        msg.remote_msg_id = remote_msg_id
                        db.session.commit()
                else:
                    current_app.logger.warning(
                        f'Не удалось отправить сообщение на LS: HTTP {resp.status_code}'
                    )
        except Exception as e:
            current_app.logger.error(f'Ошибка отправки сообщения на LS: {e}')

    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        from crypto_utils import decrypt_text as restore_plaintext_body
        return jsonify({
            'ok': True,
            'warnings': failed,
            'message': {
                'id': msg.id,
                'sender_type': msg.sender_type,
                'sender_name': msg.sender_name or '',
                'body': restore_plaintext_body(msg.body),
                'created_at': msg.created_at.strftime('%d.%m.%Y %H:%M') if msg.created_at else ''
            }
        })
    if failed:
        flash('Сообщение отправлено, но не все файлы дошли: ' + '; '.join(failed), 'warning')
    else:
        flash('Сообщение отправлено', 'success')
    return redirect(url_for('feedback.feedback_detail', id=id))



# ============================================================================
# 🔐 АДМИН-ПАНЕЛЬ: УПРАВЛЕНИЕ ОБРАЩЕНИЯМИ
# ============================================================================

@feedback_bp.route('/admin')
@login_required
@admin_required
def admin_feedback_list():
    """
    Управление всеми обращениями — на License Server.
    Если сервер настроен — редиректим. Иначе — локальный список.
    """
    # Показываем локальный список + ссылку на License Server
    ls_feedback_url = None
    try:
        from models import SystemSetting
        url_setting = SystemSetting.query.filter_by(
            key='remote_feedback_api_url'
        ).first()
        api_url = (url_setting.value or '').strip() if url_setting else ''
        base_url = api_url.rstrip('/')
        if base_url.endswith('/api/v1'):
            base_url = base_url[:-7]
        if base_url:
            ls_feedback_url = f'{base_url}/admin/feedback'
    except Exception:
        pass
    feedback_type = request.args.get('type', '')
    status = request.args.get('status', '')
    priority = request.args.get('priority', '')
    search = request.args.get('search', '')

    page = request.args.get('page', 1, type=int)
    per_page = request.args.get('per_page', 20, type=int)

    query = Feedback.query

    if feedback_type:
        query = query.filter_by(type=feedback_type)
    if status:
        query = query.filter_by(status=status)
    if priority:
        query = query.filter_by(priority=priority)
    if search:
        query = query.filter(
            (Feedback.title.ilike(f'%{search}%')) |
            (Feedback.description.ilike(f'%{search}%'))
        )

    feedbacks = query.order_by(
        Feedback.priority.desc(),
        Feedback.created_at.desc()
    ).paginate(page=page, per_page=per_page, error_out=False)

    stats = {
        'total': Feedback.query.count(),
        'new': Feedback.query.filter_by(status='new').count(),
        'in_progress': Feedback.query.filter_by(status='in_progress').count(),
        'resolved': Feedback.query.filter_by(status='resolved').count(),
        'rejected': Feedback.query.filter_by(status='rejected').count(),
        'bugs': Feedback.query.filter_by(type='bug').count(),
        'features': Feedback.query.filter_by(type='feature').count(),
        'critical': Feedback.query.filter_by(priority='critical').count(),
    }

    # Передаём settings_dict для получения URL License Server в шаблоне
    try:
        from models import SystemSetting
        settings_dict = {s.key: s.value for s in SystemSetting.query.all()}
    except Exception:
        settings_dict = {}

    return render_template('admin/feedback.html',
                           feedbacks=feedbacks,
                           stats=stats,
                           settings_dict=settings_dict,
                           ls_feedback_url=ls_feedback_url,
                           filters={
                               'type': feedback_type,
                               'status': status,
                               'priority': priority,
                               'search': search
                           })


@feedback_bp.route('/admin/<int:id>')
@login_required
@admin_required
def admin_feedback_detail(id):
    return redirect(url_for('feedback.feedback_detail', id=id))


@feedback_bp.route('/admin/<int:id>/status', methods=['POST'])
@login_required
@admin_required
def update_feedback_status(id):
    """Изменение статуса обращения"""
    feedback = Feedback.query.get_or_404(id)
    new_status = request.form.get('status')

    valid_statuses = ['new', 'in_progress', 'resolved', 'rejected']
    if new_status not in valid_statuses:
        flash('Неверный статус', 'danger')
        return redirect(url_for('feedback.admin_feedback_list'))

    old_status = feedback.status
    feedback.status = new_status

    if new_status == 'resolved':
        feedback.resolved_at = utc_now()
    elif new_status == 'in_progress':
        feedback.updated_at = utc_now()

    log = SystemLog(
        user_id=session['user_id'],
        action='update_feedback_status',
        resource_type='feedback',
        resource_id=feedback.id,
        details=f'Статус изменён: {old_status} → {new_status}',
        ip_address=request.remote_addr
    )
    db.session.add(log)

    # ✅ Синхронизация статуса с удалённым сервером
    _sync_feedback_status_to_remote(feedback, new_status)

    if feedback.user_id and new_status in ['resolved', 'rejected', 'in_progress']:
        notif = Notification(
            user_id=feedback.user_id,
            title='📬 Статус обращения обновлён',
            message=f'Ваше обращение "{feedback.title}" переведено в статус: {new_status}',
            type='success' if new_status == 'resolved' else 'info',
            link=url_for('feedback.feedback_detail', id=feedback.id)
        )
        db.session.add(notif)

    db.session.commit()

    flash(f'Статус обновлён: {new_status}', 'success')
    return redirect(url_for('feedback.admin_feedback_detail', id=id))


@feedback_bp.route('/admin/<int:id>/respond', methods=['POST'])
@login_required
@admin_required
def respond_to_feedback(id):
    """Ответ разработчика на обращение"""
    feedback = Feedback.query.get_or_404(id)
    response = request.form.get('response', '').strip()
    new_status = request.form.get('status', feedback.status)

    if not response:
        flash('Ответ не может быть пустым', 'warning')
        return redirect(url_for('feedback.admin_feedback_detail', id=id))

    # Сохраняем ответ в историю переписки
    try:
        from models import FeedbackMessage
        msg = FeedbackMessage(
            feedback_id = feedback.id,
            sender_type = 'support',
            sender_name = 'Служба поддержки',
            body        = response,
        )
        db.session.add(msg)
    except Exception as _msg_err:
        current_app.logger.warning(f'FeedbackMessage save failed: {_msg_err}')

    # Обновляем поле developer_response для обратной совместимости
    feedback.developer_response = response
    feedback.updated_at = utc_now()

    valid_statuses = ['new', 'in_progress', 'resolved', 'rejected']
    if new_status and new_status in valid_statuses:
        feedback.status = new_status
        if new_status == 'resolved':
            feedback.resolved_at = utc_now()

    if feedback.user_id:
        notif = Notification(
            user_id=feedback.user_id,
            title='💬 Ответ на обращение',
            message=f'На ваше обращение "{feedback.title}" получен ответ от поддержки',
            type='info',
            link=url_for('feedback.feedback_detail', id=feedback.id)
        )
        db.session.add(notif)

        if feedback.user and feedback.user.email and current_app.config.get('MAIL_SERVER'):
            try:
                from utils.email import send_template_email
                send_template_email(
                    template_name='feedback_response',
                    subject=f'📋 Ответ на обращение #{feedback.id}',
                    recipients=[feedback.user.email],
                    feedback_title=feedback.title,
                    response=response,
                    feedback_url=url_for(
                        'feedback.feedback_detail', id=feedback.id, _external=True
                    )
                )
            except Exception as e:
                current_app.logger.error(f'Failed to send feedback response email: {e}')

    # ✅ Синхронизация ответа с удалённым сервером
    _sync_feedback_status_to_remote(feedback, feedback.status, response)

    log = SystemLog(
        user_id=session['user_id'],
        action='respond_to_feedback',
        resource_type='feedback',
        resource_id=feedback.id,
        details=f'Отправлен ответ на обращение #{id}',
        ip_address=request.remote_addr
    )
    db.session.add(log)

    db.session.commit()

    flash('Ответ отправлен пользователю', 'success')
    return redirect(url_for('feedback.admin_feedback_detail', id=id))


@feedback_bp.route('/admin/<int:id>/delete', methods=['GET', 'POST'])
@login_required
@admin_required
def delete_feedback(id):
    """Удаление обращения"""
    feedback = Feedback.query.get_or_404(id)

    if request.method == 'POST':
        log = SystemLog(
            user_id=session['user_id'],
            action='delete_feedback',
            resource_type='feedback',
            resource_id=feedback.id,
            details=f'Удалено обращение: {feedback.title}',
            ip_address=request.remote_addr
        )
        db.session.add(log)

        db.session.delete(feedback)
        db.session.commit()

        flash('Обращение удалено', 'success')
        return redirect(url_for('feedback.admin_feedback_list'))

    return render_template('admin/feedback_confirm_delete.html', feedback=feedback)


@feedback_bp.route('/admin/<int:id>/toggle-priority', methods=['POST'])
@login_required
@admin_required
def toggle_feedback_priority(id):
    """Изменение приоритета обращения"""
    feedback = Feedback.query.get_or_404(id)
    new_priority = request.form.get('priority')

    valid_priorities = ['low', 'medium', 'high', 'critical']
    if new_priority not in valid_priorities:
        flash('Неверный приоритет', 'danger')
        return redirect(url_for('feedback.admin_feedback_detail', id=id))

    old_priority = feedback.priority
    feedback.priority = new_priority
    feedback.updated_at = utc_now()

    log = SystemLog(
        user_id=session['user_id'],
        action='update_feedback_priority',
        resource_type='feedback',
        resource_id=feedback.id,
        details=f'Приоритет изменён: {old_priority} → {new_priority}',
        ip_address=request.remote_addr
    )
    db.session.add(log)

    db.session.commit()

    flash(f'Приоритет обновлён: {new_priority}', 'success')
    return redirect(url_for('feedback.admin_feedback_detail', id=id))


# ============================================================================
# 📡 API ДЛЯ REAL-TIME ФУНКЦИЙ
# ============================================================================

@feedback_bp.route('/api/count')
@login_required
def feedback_count_api():
    """API: количество новых обращений (для админов)"""
    current_user = _get_current_user()
    if not current_user or current_user.role_name != 'admin':
        return jsonify({'count': 0, 'unread': 0})

    count = Feedback.query.filter_by(status='new').count()
    return jsonify({'count': count, 'unread': count})


@feedback_bp.route('/api/stats')
@login_required
@admin_required
def feedback_stats_api():
    """API: Статистика обращений"""
    by_type = dict(db.session.query(
        Feedback.type, func.count(Feedback.id)
    ).group_by(Feedback.type).all())

    by_status = dict(db.session.query(
        Feedback.status, func.count(Feedback.id)
    ).group_by(Feedback.status).all())

    by_priority = dict(db.session.query(
        Feedback.priority, func.count(Feedback.id)
    ).group_by(Feedback.priority).all())

    week_ago = utc_now() - timedelta(days=7)
    recent = Feedback.query.filter(Feedback.created_at >= week_ago).count()

    return jsonify({
        'status': 'ok',
        'stats': {
            'by_type': by_type,
            'by_status': by_status,
            'by_priority': by_priority,
            'total': Feedback.query.count(),
            'recent_7days': recent,
            'new': by_status.get('new', 0),
            'resolved': by_status.get('resolved', 0)
        }
    })


@feedback_bp.route('/api/<int:id>')
@login_required
def feedback_api_detail(id):
    """API: Детали обращения"""
    feedback = Feedback.query.get_or_404(id)

    current_user = _get_current_user()
    if not current_user:
        return jsonify({'status': 'error', 'message': 'Не авторизован'}), 401

    is_author = feedback.user_id == current_user.id
    is_admin = current_user.role_name == 'admin'

    if not is_author and not is_admin:
        return jsonify({'status': 'error', 'message': 'Доступ запрещён'}), 403

    tz = current_app.config.get('APP_TIMEZONE', 'UTC')

    return jsonify({
        'status': 'ok',
        'feedback': {
            'id': feedback.id,
            'type': feedback.type,
            'title': feedback.title,
            'description': feedback.description,
            'status': feedback.status,
            'priority': feedback.priority,
            'created_at': format_datetime(feedback.created_at, '%Y-%m-%dT%H:%M:%S%z', tz),
            'updated_at': format_datetime(feedback.updated_at, '%Y-%m-%dT%H:%M:%S%z', tz)
                if feedback.updated_at else None,
            'resolved_at': format_datetime(feedback.resolved_at, '%Y-%m-%dT%H:%M:%S%z', tz)
                if feedback.resolved_at else None,
            'developer_response': feedback.developer_response,
            'user': feedback.user.username if feedback.user else 'Аноним'
        }
    })


# ============================================================================
# 📤 ЭКСПОРТ ДАННЫХ
# ============================================================================

@feedback_bp.route('/api/<int:id>/messages/<int:mid>/read', methods=['POST'])
@login_required
def feedback_message_mark_read(id, mid):
    """Отмечает сообщение как прочитанное и синхронизирует с LS."""
    from datetime import datetime, timezone
    feedback = Feedback.query.get_or_404(id)
    current_user = _get_current_user()
    if not current_user:
        return jsonify({'ok': False}), 401
    if feedback.user_id != current_user.id and current_user.role_name != 'admin':
        return jsonify({'ok': False}), 403
    msg = FeedbackMessage.query.filter_by(id=mid, feedback_id=id).first_or_404()
    if not msg.is_read:
        msg.is_read = True
        msg.read_at = datetime.now(timezone.utc)
        db.session.commit()
        # Синхронизируем с LS если есть remote_msg_id
        if feedback.remote_id and msg.remote_msg_id:
            try:
                cfg = _get_remote_feedback_config()
                api_url = cfg.get('REMOTE_FEEDBACK_API_URL', '').rstrip('/')
                api_key = cfg.get('REMOTE_FEEDBACK_API_KEY', '')
                if api_url and api_key:
                    import requests as _req
                    _req.post(
                        f'{api_url}/feedback/{feedback.remote_id}/messages/{msg.remote_msg_id}/read',
                        headers={'Authorization': f'Bearer {api_key}'},
                        timeout=5
                    )
            except Exception as e:
                current_app.logger.debug(f'Read receipt sync failed: {e}')
    return jsonify({'ok': True, 'message_id': mid})


# Кэш синхронизации: {feedback_id: last_sync_time}
_ls_sync_cache: dict = {}
LS_SYNC_INTERVAL = 5  # секунд между синхронизациями с LS

_att_backfill_cache: dict = {}   # feedback.id -> время последней догрузки вложений
ATT_BACKFILL_INTERVAL = 60       # секунд


def _pull_remote_attachments(feedback, local_msg, rmsg, api_url, api_key):
    """Скачивает с License Server вложения сообщения, которых ещё нет локально. Возвращает число новых файлов."""
    import requests as _req
    import secrets as _secrets
    n = 0
    for ratt in rmsg.get('attachments') or []:
        ratt_id = ratt.get('id')
        if not ratt_id:
            continue
        fname = ratt.get('filename') or f'file_{ratt_id}'
        if FeedbackAttachment.query.filter_by(feedback_id=feedback.id, message_id=local_msg.id, filename=fname).first():
            continue
        try:
            r = _req.get(f'{api_url}/feedback/attachment/{ratt_id}',
                         headers={'Authorization': f'Bearer {api_key}'}, timeout=15)
            if r.status_code != 200:
                current_app.logger.warning(f'Вложение {ratt_id}: сервер лицензий ответил {r.status_code}')
                continue
            ext = re.sub(r'[^a-z0-9]', '', fname.rsplit('.', 1)[-1].lower())[:10] if '.' in fname else ''
            stored = f'{_secrets.token_hex(12)}.{ext or "bin"}'
            updir = os.path.join(current_app.config['UPLOAD_FOLDER'], 'feedback')
            os.makedirs(updir, exist_ok=True)
            with open(os.path.join(updir, stored), 'wb') as out:
                out.write(r.content)
            db.session.add(FeedbackAttachment(
                feedback_id=feedback.id, message_id=local_msg.id, filename=fname, stored_name=stored,
                size_bytes=len(r.content), uploaded_by='support'))
            n += 1
        except Exception as e:
            current_app.logger.warning(f'Не удалось скачать вложение {ratt_id}: {e}')
    return n


def _backfill_remote_attachments(feedback, api_url, api_key):
    """Докачивает вложения сообщений, которые уже есть локально (создала ручная синхронизация или вложение
    появилось на сервере лицензий позже сообщения). Возвращает число новых файлов."""
    if not feedback.remote_id:
        return 0
    import requests as _req
    try:
        resp = _req.get(f'{api_url}/feedback/{feedback.remote_id}/messages',
                        headers={'Authorization': f'Bearer {api_key}'}, params={'since': 0}, timeout=8)
        if resp.status_code != 200:
            return 0
        total = 0
        for rmsg in resp.json().get('messages', []):
            if not rmsg.get('attachments'):
                continue
            local = FeedbackMessage.query.filter_by(feedback_id=feedback.id, remote_msg_id=str(rmsg.get('id', ''))).first()
            if local:
                total += _pull_remote_attachments(feedback, local, rmsg, api_url, api_key)
        if total:
            db.session.commit()
        return total
    except Exception as e:
        current_app.logger.warning(f'Догрузка вложений обращения {feedback.id}: {e}')
        return 0


@feedback_bp.route('/api/<int:id>/messages')
@login_required
def feedback_messages_api(id):
    feedback = Feedback.query.get_or_404(id)
    current_user = _get_current_user()
    if not current_user:
        return jsonify({'status': 'error'}), 401
    if feedback.user_id != current_user.id and current_user.role_name != 'admin':
        return jsonify({'status': 'error'}), 403
    since_id = request.args.get('since', 0, type=int)
    if feedback.remote_id:
        try:
            import time as _time
            now = _time.monotonic()
            last_sync = _ls_sync_cache.get(feedback.id, 0)
            _should_sync = (now - last_sync) >= LS_SYNC_INTERVAL
            cfg = _get_remote_feedback_config()
            api_url = cfg.get('REMOTE_FEEDBACK_API_URL', '').rstrip('/')
            api_key = cfg.get('REMOTE_FEEDBACK_API_KEY', '')
            if api_url and api_key and _should_sync:
                _ls_sync_cache[feedback.id] = now
                last_remote = db.session.query(
                    db.func.max(db.func.cast(FeedbackMessage.remote_msg_id, db.Integer))
                ).filter(
                    FeedbackMessage.feedback_id == feedback.id,
                    FeedbackMessage.remote_msg_id.isnot(None)
                ).scalar() or 0
                import requests as _req
                resp = _req.get(
                    f'{api_url}/feedback/{feedback.remote_id}/messages',
                    headers={'Authorization': f'Bearer {api_key}'},
                    params={'since': last_remote},
                    timeout=5
                )
                if resp.status_code == 200:
                    for rmsg in resp.json().get('messages', []):
                        rmsg_id = str(rmsg.get('id', ''))
                        if not rmsg_id:
                            continue
                        local_msg = None
                        # Дедупликация по remote_msg_id
                        exists = FeedbackMessage.query.filter_by(
                            feedback_id=feedback.id,
                            remote_msg_id=rmsg_id
                        ).first()
                        if exists:
                            local_msg = exists
                        else:
                            # Дедупликация по body_hash для недавних сообщений (race condition)
                            body_text = rmsg.get('body', '')
                            sender = rmsg.get('sender_type', 'support')
                            from crypto_utils import _compute_body_hash
                            recent_dup = FeedbackMessage.query.filter_by(
                                feedback_id=feedback.id,
                                body_hash=_compute_body_hash(body_text),
                                sender_type='user' if sender == 'client' else sender
                            ).filter(
                                FeedbackMessage.remote_msg_id.is_(None)
                            ).first()
                            if recent_dup:
                                recent_dup.remote_msg_id = rmsg_id
                                local_msg = recent_dup
                            else:
                                local_msg = FeedbackMessage(
                                    feedback_id=feedback.id,
                                    sender_type=sender,
                                    sender_name='Служба поддержки' if sender == 'support' else rmsg.get('sender_name') or '',
                                    body=body_text,
                                    body_hash=_compute_body_hash(body_text),
                                    remote_msg_id=rmsg_id,
                                )
                                db.session.add(local_msg)
                                db.session.flush()  # получаем local_msg.id
                        # Вложения сообщения (если есть) — скачиваем сразу
                        _pull_remote_attachments(feedback, local_msg, rmsg, api_url, api_key)
                    db.session.commit()
                # Раз в минуту проверяем, не появились ли вложения у уже известных сообщений
                if now - _att_backfill_cache.get(feedback.id, 0) >= ATT_BACKFILL_INTERVAL:
                    _att_backfill_cache[feedback.id] = now
                    _backfill_remote_attachments(feedback, api_url, api_key)
        except Exception as e:
            db.session.rollback()
            current_app.logger.warning(f'feedback_messages_api sync: {e}')
    messages = FeedbackMessage.query.filter(
        FeedbackMessage.feedback_id == id,
        FeedbackMessage.id > since_id
    ).order_by(FeedbackMessage.created_at.asc()).all()
    from crypto_utils import decrypt_text as restore_plaintext_body
    def _msg_to_dict(m):
        atts = []
        for a in m.attachments:
            ext = a.filename.rsplit('.', 1)[-1].lower() if '.' in a.filename else ''
            atts.append({
                'id': a.id,
                'filename': a.filename,
                'size_human': a.size_human,
                'is_image': ext in ('png', 'jpg', 'jpeg', 'gif', 'webp'),
                'url': url_for('feedback.feedback_download_attachment', att_id=a.id)
            })
        return {
            'id': m.id,
            'sender_type': m.sender_type,
            'sender_name': m.sender_name or '',
            'body': restore_plaintext_body(m.body),
            'created_at': m.created_at.strftime('%d.%m.%Y %H:%M') if m.created_at else '',
            'attachments': atts
        }
    return jsonify({
        'status': 'ok',
        'messages': [_msg_to_dict(m) for m in messages]
    })
@feedback_bp.route('/<int:id>/upload', methods=['POST'])
@login_required
def feedback_upload_attachment(id):
    """Загрузка вложения к обращению (опционально к конкретному сообщению)."""
    import secrets
    from werkzeug.utils import secure_filename
    feedback = Feedback.query.get_or_404(id)
    current_user = _get_current_user()
    if not current_user:
        return jsonify({'ok': False, 'error': 'Не авторизован'}), 401
    if feedback.user_id != current_user.id and current_user.role_name != 'admin':
        return jsonify({'ok': False, 'error': 'Доступ запрещён'}), 403

    f = request.files.get('attachment')
    if not f or not f.filename:
        return jsonify({'ok': False, 'error': 'Файл не выбран'}), 400

    from utils.attachments import check_upload
    filename, ext, size, _why = check_upload(f)
    if _why:
        return jsonify({'ok': False, 'error': _why[0].upper() + _why[1:]}), 400

    upload_dir = os.path.join(current_app.config['UPLOAD_FOLDER'], 'feedback')
    os.makedirs(upload_dir, exist_ok=True)
    stored_name = f'{secrets.token_hex(12)}.{ext}'
    f.save(os.path.join(upload_dir, stored_name))

    message_id = request.form.get('message_id', type=int)
    att = FeedbackAttachment(
        feedback_id=feedback.id,
        message_id=message_id,
        filename=filename,
        stored_name=stored_name,
        size_bytes=size,
        uploaded_by='support' if current_user.role_name == 'admin' else 'user',
    )
    db.session.add(att)
    db.session.commit()

    # Пересылаем файл на License Server, только если он сразу привязан к сообщению.
    # «Висячие» файлы (message_id нет) уйдут вместе с сообщением — иначе они доставлялись дважды.
    if feedback.remote_id and message_id:
        try:
            cfg = _get_remote_feedback_config()
            api_url = cfg.get('REMOTE_FEEDBACK_API_URL', '').rstrip('/')
            api_key = cfg.get('REMOTE_FEEDBACK_API_KEY', '')
            if api_url and api_key:
                import requests as _req
                remote_message_id = None
                if message_id:
                    _msg = FeedbackMessage.query.get(message_id)
                    if _msg and _msg.remote_msg_id:
                        remote_message_id = _msg.remote_msg_id
                with open(os.path.join(upload_dir, stored_name), 'rb') as _fh:
                    _files = {'attachment': (filename, _fh)}
                    _data = {'message_id': remote_message_id} if remote_message_id else {}
                    _resp = _req.post(
                        f'{api_url}/feedback/{feedback.remote_id}/attachment',
                        headers={'Authorization': f'Bearer {api_key}'},
                        files=_files,
                        data=_data,
                        timeout=15
                    )
                if _resp.status_code != 200:
                    current_app.logger.warning(
                        f'Не удалось переслать вложение на LS: HTTP {_resp.status_code}'
                    )
        except Exception as e:
            current_app.logger.error(f'Ошибка пересылки вложения на LS: {e}')

    return jsonify({
        'ok': True,
        'attachment': {
            'id': att.id,
            'filename': att.filename,
            'size_human': att.size_human,
        }
    })


@feedback_bp.route('/attachment/<int:att_id>')
@login_required
def feedback_download_attachment(att_id):
    """Скачать вложение."""
    att = FeedbackAttachment.query.get_or_404(att_id)
    feedback = Feedback.query.get_or_404(att.feedback_id)
    current_user = _get_current_user()
    if not current_user:
        return redirect(url_for('auth.login'))
    if feedback.user_id != current_user.id and current_user.role_name != 'admin':
        flash('Доступ запрещён', 'danger')
        return redirect(url_for('feedback.my_feedback'))
    upload_dir = os.path.join(current_app.config['UPLOAD_FOLDER'], 'feedback')
    from flask import send_from_directory
    return send_from_directory(upload_dir, att.stored_name,
                               as_attachment=True,
                               download_name=att.filename)




@feedback_bp.route('/admin/export')
@login_required
@admin_required
def export_feedback():
    """Экспорт обращений в CSV"""
    feedback_type = request.args.get('type', '')
    status = request.args.get('status', '')

    query = Feedback.query
    if feedback_type:
        query = query.filter_by(type=feedback_type)
    if status:
        query = query.filter_by(status=status)

    feedbacks = query.order_by(Feedback.created_at.desc()).all()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['ID', 'Тип', 'Заголовок', 'Статус', 'Приоритет', 'Автор', 'Дата', 'Ответ'])

    tz = current_app.config.get('APP_TIMEZONE', 'UTC')
    fmt = current_app.config.get('DATETIME_FORMAT', '%d.%m.%Y %H:%M')

    for f in feedbacks:
        writer.writerow([
            f.id,
            f.type,
            f.title,
            f.status,
            f.priority,
            f.user.username if f.user else 'Аноним',
            format_datetime(f.created_at, fmt, tz),
            f.developer_response[:100] if f.developer_response else ''
        ])

    output.seek(0)

    response = make_response(output.getvalue())
    response.headers['Content-Disposition'] = 'attachment; filename=feedback_export.csv'
    response.headers['Content-type'] = 'text/csv'

    return response



# ============================================================================
# 🔔 WEBHOOK — приём ответов от удалённого сервера
# ============================================================================

@feedback_bp.route('/webhook', methods=['POST'])
@csrf.exempt   # Внешний webhook от License Server не имеет CSRF-токена
def webhook_receive():
    """
    Принимает входящий webhook от feedback-server когда обращение получило ответ.

    Сервер вызывает этот endpoint автоматически при изменении статуса
    на resolved/rejected и заполнении developer_response.

    Ожидаемый payload от сервера:
    {
        "id": 5,                          # ID на удалённом сервере
        "remote_id": "123",               # external_id = наш локальный ID
        "status": "resolved",
        "developer_response": "Исправлено в версии 3.2",
        "responded_at": "2026-04-13T..."
    }
    """
    # Принимаем только запросы, подписанные сервером лицензий: заголовок X-Webhook-Secret =
    # HMAC-SHA256(секрет, тело запроса). Без настроенного секрета вебхук выключен —
    # статусы и ответы всё равно приходят опросом (sync_feedback_from_remote).
    import hmac
    webhook_secret = (os.environ.get('REMOTE_FEEDBACK_WEBHOOK_SECRET')
                      or current_app.config.get('REMOTE_FEEDBACK_WEBHOOK_SECRET') or '')
    if not webhook_secret:
        return jsonify({'error': 'Webhook отключён'}), 403
    expected = hmac.new(webhook_secret.encode(), request.get_data(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(request.headers.get('X-Webhook-Secret', ''), expected):
        current_app.logger.warning(f'⚠️ Webhook с неверной подписью от {request.remote_addr}')
        return jsonify({'error': 'Не авторизован'}), 401

    try:
        data = request.get_json()
        if not data:
            return jsonify({'error': 'Пустое тело запроса'}), 400

        current_app.logger.info(f'📥 Webhook received: {data}')

        # Находим локальное обращение по remote_id (= наш external_id)
        local_id = data.get('remote_id')  # сервер хранит наш external_id как remote_id
        server_id = data.get('id')

        feedback = None

        if local_id:
            try:
                feedback = Feedback.query.get(int(local_id))
            except (ValueError, TypeError):
                pass

        # Фолбэк — ищем по сохранённому remote_id
        if not feedback and server_id:
            feedback = Feedback.query.filter_by(remote_id=str(server_id)).first()

        if not feedback:
            current_app.logger.warning(
                f'⚠️ Webhook: feedback not found (local_id={local_id}, server_id={server_id})'
            )
            # Возвращаем 200 чтобы сервер не повторял попытки
            return jsonify({'status': 'not_found', 'message': 'Обращение не найдено локально'}), 200

        # Обновляем локальную запись
        changed = False

        new_status = data.get('status')
        valid_statuses = ['new', 'in_progress', 'resolved', 'rejected']
        if new_status and new_status in valid_statuses and feedback.status != new_status:
            feedback.status = new_status
            if new_status == 'resolved':
                feedback.resolved_at = utc_now()
            changed = True

        developer_response = data.get('developer_response')
        if developer_response and feedback.developer_response != developer_response:
            feedback.developer_response = developer_response
            changed = True
            # Сохраняем в историю переписки
            try:
                from models import FeedbackMessage
                from crypto_utils import _compute_body_hash
                # Сообщение будет получено через polling (feedback_messages_api)
                # Не сохраняем здесь чтобы избежать дублирования
                pass
            except Exception as _e:
                current_app.logger.warning(f'FeedbackMessage webhook save: {_e}')

        if changed:
            feedback.updated_at = utc_now()

            # Уведомление пользователю
            if feedback.user_id:
                notif = Notification(
                    user_id=feedback.user_id,
                    title='💬 Ответ на ваше обращение',
                    message=f'На обращение "{feedback.title[:60]}" получен ответ от разработчика.',
                    type='success' if feedback.status == 'resolved' else 'info',
                    link=url_for('feedback.admin_feedback_detail', id=feedback.id) if feedback.remote_id else url_for('feedback.feedback_detail', id=feedback.id)
                )
                db.session.add(notif)

            log = SystemLog(
                user_id=None,
                action='webhook_feedback_updated',
                resource_type='feedback',
                resource_id=feedback.id,
                details=(
                    f'Webhook: статус={new_status}, '
                    f'ответ={bool(developer_response)}, '
                    f'от сервера #{server_id}'
                ),
                ip_address=request.remote_addr
            )
            db.session.add(log)
            db.session.commit()

            current_app.logger.info(
                f'✅ Webhook: feedback #{feedback.id} updated ' 
                f'(status={new_status}, response={bool(developer_response)})'
            )

        return jsonify({'status': 'ok', 'feedback_id': feedback.id}), 200

    except Exception as e:
        current_app.logger.error(f'❌ Webhook processing error: {e}', exc_info=True)
        db.session.rollback()
        return jsonify({'error': 'Внутренняя ошибка'}), 500


# ============================================================================
# 🔧 CLI КОМАНДЫ ДЛЯ СИНХРОНИЗАЦИИ
# ============================================================================

def cli_sync_feedback_queue():
    """Обработать очередь отложенных запросов (flask sync-feedback-queue)"""
    count = _process_feedback_queue()
    current_app.logger.info(f'✅ Processed {count} pending feedback sync items')
    return {'status': 'ok', 'processed': count}


def cli_fetch_feedback_responses():
    """Получить новые ответы от удалённого сервера (flask fetch-feedback-responses)"""
    client = get_remote_feedback_client()
    if not client:
        return {'status': 'disabled', 'fetched': 0}

    try:
        responses = client.fetch_responses(limit=50)
        fetched = 0

        for resp in responses:
            feedback = Feedback.query.filter(
                (Feedback.remote_id == resp.get('id')) |
                (Feedback.id == int(resp.get('external_id', 0)))
            ).first()

            if feedback and resp.get('developer_response'):
                feedback.developer_response = resp['developer_response']
                feedback.status = resp.get('status', feedback.status)
                feedback.last_synced_at = utc_now()

                if feedback.user_id:
                    notif = Notification(
                        user_id=feedback.user_id,
                        title='💬 Ответ на ваше обращение',
                        message=f'На обращение "#{feedback.id}: {feedback.title}" получен ответ от разработчика.',
                        type='info',
                        link=url_for('feedback.admin_feedback_detail', id=feedback.id) if feedback.remote_id else url_for('feedback.feedback_detail', id=feedback.id)
                    )
                    db.session.add(notif)

                fetched += 1

        if fetched > 0:
            db.session.commit()
            current_app.logger.info(f'✅ Fetched and processed {fetched} remote responses')

        return {'status': 'ok', 'fetched': fetched}

    except Exception as e:
        current_app.logger.error(f'❌ Fetch responses error: {e}')
        return {'status': 'error', 'message': str(e)}

# ============================================================================
# 🔑 ЛИЦЕНЗИЯ — API для панели настроек
# ============================================================================

_operator_cache = {'at': 0.0, 'data': {'online': False}}


@feedback_bp.route('/operator-status')
@login_required
def operator_status():
    """Онлайн ли поддержка. Запрос к серверу лицензий идёт с сервера школы (по внутреннему адресу),
    браузеру не нужно обращаться к серверу лицензий напрямую. Кеш 30 секунд."""
    now = time.time()
    if now - _operator_cache['at'] > 30:
        _operator_cache['at'] = now
        try:
            from utils.ls_url import base_url
            from utils.license_client import _read_setting
            url = _read_setting('remote_feedback_api_url', '')
            if url:
                r = requests.get(base_url(url) + '/admin/operator-status', timeout=3)
                if r.ok:
                    _operator_cache['data'] = {'online': bool(r.json().get('online'))}
        except Exception:
            _operator_cache['data'] = {'online': False}
    return jsonify(_operator_cache['data'])


@feedback_bp.route('/license/status')
@login_required
@admin_required
def license_status():
    """Текущий статус лицензии из SystemSetting."""
    try:
        from models import SystemSetting
        def gs(k, d=''):
            s = SystemSetting.query.filter_by(key=k).first()
            return (s.value or d) if s else d
        return jsonify({
            'status':     gs('license_status', 'not_configured'),
            'customer':   gs('license_customer'),
            'plan':       gs('license_plan'),
            'expires_at': gs('license_expires_at'),
            'max_users':  gs('license_max_users'),
        })
    except Exception as e:
        return jsonify({'status': 'error', 'error': str(e)}), 500


@feedback_bp.route('/license/check', methods=['POST'])
@login_required
@admin_required
def license_check():
    """Ручная проверка лицензии из панели настроек."""
    try:
        from utils.license_client import get_license_client, _read_setting
        import socket

        url = _read_setting('remote_feedback_api_url', '')
        key = _read_setting('remote_feedback_api_key', '')

        if not url or not key:
            return jsonify({'ok': False, 'message': 'URL или ключ не заданы'})

        base = url.rstrip('/')
        if base.endswith('/api/v1'):
            base = base[:-7]

        from utils.license_client import LicenseClient
        client = LicenseClient(base, key)
        valid, data = client.validate()

        if valid is True:
            # Сохраняем в SystemSetting
            try:
                from models import SystemSetting
                from extensions import db
                mapping = {
                    'license_status':     'valid',
                    'license_customer':   data.get('customer', ''),
                    'license_plan':       data.get('plan', ''),
                    'license_expires_at': data.get('expires_at', '') or '',
                    'license_max_users':  str(data.get('max_users', '')),
                }
                for k, v in mapping.items():
                    s = SystemSetting.query.filter_by(key=k).first()
                    if s:
                        s.value = str(v)
                    else:
                        db.session.add(SystemSetting(
                            key=k, value=str(v), category='license'
                        ))
                db.session.commit()
            except Exception:
                pass
            return jsonify({
                'ok': True,
                'message': f"Лицензия активна: {data.get('customer')} / {data.get('plan')}",
                'license': data,
            })
        elif valid is False:
            return jsonify({'ok': False, 'message': data.get('error', 'Лицензия недействительна')})
        else:
            return jsonify({'ok': True, 'message': f"Сервер недоступен (grace-режим): {data.get('error')}"})

    except Exception as e:
        current_app.logger.error(f'license_check error: {e}', exc_info=True)
        return jsonify({'ok': False, 'message': str(e)}), 500


@feedback_bp.route('/license/activate', methods=['POST'])
@login_required
@admin_required
def license_activate():
    """Активация лицензии на этом инстансе."""
    try:
        from utils.license_client import _read_setting, LicenseClient

        url = _read_setting('remote_feedback_api_url', '')
        key = _read_setting('remote_feedback_api_key', '')

        if not url or not key:
            return jsonify({'ok': False, 'message': 'URL или ключ не заданы'}), 400

        base = url.rstrip('/')
        if base.endswith('/api/v1'):
            base = base[:-7]

        client = LicenseClient(base, key)
        ok, data = client.activate()

        if ok is True:
            try:
                from models import SystemSetting
                from extensions import db
                mapping = {
                    'license_status':     'valid',
                    'license_customer':   data.get('customer', ''),
                    'license_plan':       data.get('plan', ''),
                    'license_expires_at': data.get('expires_at', '') or '',
                    'license_max_users':  str(data.get('max_users', '')),
                    'license_instance_id': client.instance_id,
                }
                for k, v in mapping.items():
                    s = SystemSetting.query.filter_by(key=k).first()
                    if s:
                        s.value = str(v)
                    else:
                        db.session.add(SystemSetting(
                            key=k, value=str(v), category='license'
                        ))
                db.session.commit()
            except Exception:
                pass
            customer = data.get('customer', '')
            plan     = data.get('plan', '')
            expires  = (data.get('expires_at', '') or 'бессрочно')[:10]
            return jsonify({
                'ok': True,
                'message': f"Лицензия активна: {customer} / {plan} (до {expires})",
                'license': data,
            })
        elif ok is False:
            return jsonify({'ok': False, 'message': data.get('error', 'Ошибка активации')}), 400
        else:
            return jsonify({'ok': None, 'message': 'Сервер лицензий недоступен'}), 503

    except Exception as e:
        current_app.logger.error(f'license_activate error: {e}', exc_info=True)
        return jsonify({'ok': False, 'message': str(e)}), 500


@feedback_bp.route('/license/deactivate', methods=['POST'])
@login_required
@admin_required
def license_deactivate():
    """Деактивация лицензии — освобождает инсталляцию для переноса на другой сервер."""
    try:
        from utils.license_client import _read_setting, LicenseClient, _get_instance_id
        from models import SystemSetting
        from extensions import db

        url = _read_setting('remote_feedback_api_url', '')
        key = _read_setting('remote_feedback_api_key', '')

        if not url or not key:
            return jsonify({'ok': False, 'message': 'Настройте URL и ключ сервера'}), 400

        base = url.rstrip('/')
        if base.endswith('/api/v1'):
            base = base[:-7]

        # Отправляем запрос деактивации на License Server
        import urllib.request, json as _json
        instance_id = _get_instance_id()
        payload = _json.dumps({'instance_id': instance_id}).encode('utf-8')
        req = urllib.request.Request(
            f'{base}/api/v1/license/deactivate',
            data=payload,
            headers={
                'Authorization':  f'Bearer {key}',
                'Content-Type':   'application/json',
                'User-Agent':     'SchoolPlan/3.2.1',
            },
            method='POST'
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                result = _json.loads(resp.read())
                server_ok = result.get('deactivated', True)
        except Exception as e:
            # Если сервер недоступен — деактивируем локально всё равно
            current_app.logger.warning(f'License server deactivate error: {e}')
            server_ok = False

        # Очищаем локальный статус лицензии
        keys_to_clear = [
            'license_status', 'license_customer', 'license_plan',
            'license_expires_at', 'license_max_users', 'license_instance_id',
        ]
        for k in keys_to_clear:
            s = SystemSetting.query.filter_by(key=k).first()
            if s:
                s.value = ''
        db.session.commit()

        msg = 'Лицензия деактивирована — инсталляция освобождена'
        if not server_ok:
            msg += ' (локально; сервер недоступен)'

        current_app.logger.info(f'License deactivated: instance_id={instance_id}')
        return jsonify({'ok': True, 'message': msg})

    except Exception as e:
        current_app.logger.error(f'license_deactivate error: {e}', exc_info=True)
        return jsonify({'ok': False, 'message': str(e)}), 500


@feedback_bp.route('/sync', methods=['POST'])
@login_required
@admin_required
def sync_feedback_from_remote():
    """
    Синхронизация через /api/v1/feedback/responses —
    получаем все ответы операторов с License Server.
    """
    cfg = _get_remote_feedback_config()
    api_url = cfg.get('REMOTE_FEEDBACK_API_URL', '').rstrip('/')
    api_key  = cfg.get('REMOTE_FEEDBACK_API_KEY', '')

    if not api_url or not api_key:
        return jsonify({'status': 'error', 'message': 'License Server не настроен'}), 400

    import requests as _req
    updated = 0
    errors  = 0
    total_checked = 0
    _backfill_left = 30     # не больше 30 запросов к серверу лицензий за одну синхронизацию

    try:
        # Запрашиваем все ответы с LS одним запросом
        resp = _req.get(
            f'{api_url}/feedback/responses',
            headers={'Authorization': f'Bearer {api_key}', 'X-API-Key': api_key},
            timeout=10
        )

        if resp.status_code != 200:
            return jsonify({
                'status': 'error',
                'message': f'LS вернул {resp.status_code}: {resp.text[:100]}'
            }), 400

        data = resp.json()
        items = data.get('items', [])
        total_checked = len(items)

        for item in items:
            # item содержит: id, status, response, license_id, external_id
            remote_id    = item.get('id')
            new_status   = item.get('status')
            dev_response = item.get('response') or item.get('developer_response', '')
            external_id  = item.get('external_id')

            # Ищем локальное обращение по remote_id или external_id
            fb = None
            if remote_id:
                fb = Feedback.query.filter_by(remote_id=str(remote_id)).first()
            if not fb and external_id:
                try:
                    fb = Feedback.query.get(int(external_id))
                except Exception:
                    pass
            if not fb:
                continue

            changed = False

            # Обновляем статус
            if new_status and new_status not in ('new', 'viewed') and new_status != fb.status:
                fb.status = new_status
                changed = True

            # Обновляем ответ оператора (для совместимости со старым полем)
            if dev_response and dev_response != fb.developer_response:
                fb.developer_response = dev_response
                changed = True

            # Синхронизируем ВСЕ сообщения переписки (поддержка + клиент)
            remote_messages = item.get('messages', [])
            for rmsg in remote_messages:
                rmsg_id = str(rmsg.get('id', ''))
                if not rmsg_id:
                    continue
                try:
                    from models import FeedbackMessage
                    exists = FeedbackMessage.query.filter_by(
                        feedback_id=fb.id,
                        remote_msg_id=rmsg_id,
                    ).first()
                    if not exists:
                        db.session.add(FeedbackMessage(
                            feedback_id=fb.id,
                            sender_type=rmsg.get('sender_type', 'support'),
                            sender_name=rmsg.get('sender_name') or 'Служба поддержки',
                            body=rmsg.get('body', ''),
                            remote_msg_id=rmsg_id,
                        ))
                        changed = True
                except Exception:
                    pass

            if remote_messages and _backfill_left > 0:
                _backfill_left -= 1
                try:
                    db.session.flush()
                    if _backfill_remote_attachments(fb, api_url, api_key):
                        changed = True
                except Exception as _be:
                    current_app.logger.warning(f'Догрузка вложений: {_be}')

            if changed:
                db.session.commit()
                updated += 1

    except Exception as e:
        current_app.logger.error(f'Sync error: {e}')
        return jsonify({'status': 'error', 'message': str(e)}), 500

    return jsonify({
        'status': 'ok',
        'updated': updated,
        'errors': errors,
        'total_checked': total_checked,
        'synced_ids': [],
    })
