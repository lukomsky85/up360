"""License Server — маршруты API."""
import os, json, logging, secrets, subprocess, threading
from functools import wraps
from datetime import datetime, timezone, timedelta
from flask import (request, session, redirect, url_for,
                   render_template, jsonify, flash, send_file, Blueprint, abort)
from extensions import db, limiter
from log_config import webhook_log, license_log, feedback_log, api_log
from models import utcnow
from models import (utcnow, License, LicenseInstall, FeedbackItem, FeedbackMessage,
                    FeedbackAttachment, Registration, ClientAccount, AdminUser, ServerSetting)
from utils import (_school_webhook_url, _webhook_url_allowed,
    
    _send_email, _render_email, _make_license_key, _csrf_check, _csrf_token,
    _send_webhook, _deploy_instance, _find_free_port, _make_aware, _notify,
    _send_welcome_email, _create_client_account, _backup_license_server,
    _backup_instance, _update_instance, _load_release, _save_release,
    _get_release, _get_release_file, _get_server_ip, _send_telegram,
    _instance_states, _update_jobs
)

log = logging.getLogger(__name__)
bp  = Blueprint('api', __name__)

def require_api_key(f):
    """Проверка лицензионного ключа в заголовке Authorization: Bearer <key>"""
    @wraps(f)
    def decorated(*args, **kwargs):
        auth = request.headers.get('Authorization', '')
        if not auth.startswith('Bearer '):
            return jsonify({'error': 'Missing authorization header'}), 401
        api_key = auth[7:].strip()
        lic = License.query.filter_by(key=api_key).first()
        if not lic:
            return jsonify({'error': 'Invalid license key'}), 401
        if not lic.is_valid:
            reason = 'expired' if lic.is_expired else 'inactive'
            return jsonify({'error': f'License {reason}'}), 403
        request.license = lic
        return f(*args, **kwargs)
    return decorated





def require_client(f):
    """Декоратор — только авторизованный клиент."""
    import functools
    @functools.wraps(f)
    def decorated(*args, **kwargs):
        if not session.get('client_id'):
            return redirect(url_for('client.client_login'))
        return f(*args, **kwargs)
    return decorated


def require_admin(f):
    """Проверка сессии для веб-панели"""
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get('admin_logged_in'):
            return redirect(url_for('admin.admin_login'))
        return f(*args, **kwargs)
    return decorated




@bp.route('/api/v1/notify/send-email', methods=['POST'])
@limiter.limit('30 per minute')
@require_api_key
def notify_send_email():
    """
    Проксирующая отправка email для cloud-инстансов SchoolPlan.
    Пароль SMTP никогда не покидает License Server — инстанс присылает
    только готовое содержимое письма.

    Request:
        Authorization: Bearer <license_key>
        { "to": "user@example.com", "subject": "...", "html": "...", "text": "..." }
    Response 200:
        { "sent": true }
    Response 403:
        { "sent": false, "error": "Доступно только для cloud-плана" }
    """
    lic = request.license
    if lic.plan != 'cloud':
        log.warning(f'notify_send_email отклонён для self_hosted: {lic.customer}')
        return jsonify({'sent': False, 'error': 'Доступно только для cloud-плана'}), 403

    data = request.get_json(silent=True) or {}
    to = (data.get('to') or '').strip()
    subject = (data.get('subject') or '').strip()
    html_body = data.get('html', '')
    text_body = data.get('text', '')

    if not to or not subject or not (html_body or text_body):
        return jsonify({'sent': False, 'error': 'Не заполнены обязательные поля: to, subject, html/text'}), 400

    import re as _re_mail
    if len(to) > 254 or not _re_mail.fullmatch(r'[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+', to):
        return jsonify({'sent': False, 'error': 'Некорректный адрес получателя'}), 400
    if to.lower().rsplit('@', 1)[-1].rsplit('.', 1)[-1] in ('local', 'localhost', 'invalid', 'test', 'example', 'lan', 'internal'):
        return jsonify({'sent': False, 'error': 'Адрес на служебном домене — письмо не отправлено. '
                                                 'Укажите реальный email в профиле.'}), 400
    if '\n' in subject or '\r' in subject or len(subject) > 300:
        return jsonify({'sent': False, 'error': 'Некорректная тема письма'}), 400

    # Суточный лимит на лицензию (хранится в БД — общий для всех воркеров)
    _key = f"mailrelay_{lic.id}_{utcnow().strftime('%Y%m%d')}"
    try:
        _limit = int(ServerSetting.get('mail_relay_daily_limit', '200') or 200)
    except ValueError:
        _limit = 200
    _used = int(ServerSetting.get(_key, '0') or 0)
    if _used >= _limit:
        log.warning(f'notify_send_email: суточный лимит {_limit} исчерпан — {lic.customer} (lic {lic.id})')
        return jsonify({'sent': False, 'error': 'Превышен суточный лимит отправки'}), 429
    ServerSetting.set(_key, str(_used + 1), 'mail_relay')

    ok = _send_email(to=to, subject=subject, body=text_body or '', html=html_body or None)
    if ok:
        log.info(f'notify_send_email OK — {lic.customer} → {to} ({subject})')
        return jsonify({'sent': True})
    else:
        return jsonify({'sent': False, 'error': 'SMTP не настроен или отправка не удалась'}), 502


@bp.route('/api/v1/ping')
def ping():
    """Healthcheck"""
    return jsonify({'status': 'ok', 'ts': utcnow().isoformat(), 'version': '1.0'})



@bp.route('/api/v1/license/validate', methods=['POST'])
@limiter.limit('30 per minute')
def license_validate():
    """
    Проверка лицензии при запуске приложения.

    Request:
        Authorization: Bearer <license_key>
        { "instance_id": "uuid", "hostname": "...", "app_version": "3.1" }

    Response 200:
        { "valid": true, "license": {...}, "message": "License valid" }
    Response 403:
        { "valid": false, "error": "License expired" }
    """
    auth = request.headers.get('Authorization', '')
    if not auth.startswith('Bearer '):
        return jsonify({'valid': False, 'error': 'Missing license key'}), 401

    key = auth[7:].strip()
    lic = License.query.filter_by(key=key).first()

    if not lic:
        log.warning(f'License validate FAIL — unknown key from {request.remote_addr}')
        license_log.warning('license_invalid', reason='unknown_key', ip=request.remote_addr)
        return jsonify({'valid': False, 'error': 'Unknown license key'}), 404

    if not lic.is_active:
        return jsonify({'valid': False, 'error': 'License deactivated'}), 403

    if lic.is_expired:
        return jsonify({
            'valid':      False,
            'error':      'License expired',
            'expired_at': lic.expires_at.isoformat(),
        }), 403

    # Обновляем last_seen для известной инсталляции
    data = request.get_json(silent=True) or {}
    instance_id  = data.get('instance_id', '')
    hostname     = data.get('hostname', request.remote_addr)
    app_version  = data.get('app_version', '')

    if instance_id:
        install = LicenseInstall.query.filter_by(
            license_id=lic.id, instance_id=instance_id
        ).first()
        if install:
            if not install.is_active:
                return jsonify({
                    'valid': False,
                    'error': 'Installation deactivated',
                }), 403
            install.last_seen   = utcnow()
            install.app_version = app_version
            db.session.commit()

    log.info(f'License validate OK — {lic.customer} ({lic.plan}) from {hostname}')
    license_log.info('license_validated', customer=lic.customer, plan=lic.plan, hostname=hostname)
    return jsonify({
        'valid':   True,
        'license': lic.to_dict(),
        'message': 'License valid',
    })



@bp.route('/api/v1/license/activate', methods=['POST'])
@limiter.limit('10 per minute')
def license_activate():
    """
    Первичная активация лицензии на конкретной инсталляции.

    Request:
        Authorization: Bearer <license_key>
        {
            "instance_id": "uuid",
            "hostname": "server.local",
            "app_version": "3.1"
        }

    Response 201: активация прошла
    Response 409: превышен лимит инсталляций
    """
    auth = request.headers.get('Authorization', '')
    if not auth.startswith('Bearer '):
        return jsonify({'error': 'Missing license key'}), 401

    key = auth[7:].strip()
    # Блокировка строки лицензии сериализует count + activate в MySQL/PostgreSQL.
    # SQLite эту конструкцию игнорирует; уникальный индекс остаётся последним барьером.
    lic = License.query.filter_by(key=key).with_for_update().first()

    if not lic or not lic.is_valid:
        return jsonify({'error': 'Invalid or inactive license'}), 403

    data = request.get_json(silent=True) or {}
    instance_id = data.get('instance_id', '').strip()
    hostname    = data.get('hostname', request.remote_addr)
    app_version = data.get('app_version', '')

    if not instance_id:
        return jsonify({'error': 'instance_id required'}), 400

    # Уже активирована?
    existing = LicenseInstall.query.filter_by(
        license_id=lic.id, instance_id=instance_id
    ).first()

    if existing and existing.is_active:
        existing.last_seen   = utcnow()
        existing.app_version = app_version
        db.session.commit()
        log.info(f'License re-activated — {lic.customer} / {hostname}')
        return jsonify({
            'activated': True,
            'message':   'Already activated, session refreshed',
            'license':   lic.to_dict(),
        })

    # Проверяем лимит и для новой, и для ранее деактивированной инсталляции.
    active_installs = LicenseInstall.query.filter_by(
        license_id=lic.id, is_active=True
    ).count()

    if active_installs >= lic.max_installs:
        log.warning(
            f'License install limit exceeded — {lic.customer}: '
            f'{active_installs}/{lic.max_installs}'
        )
        return jsonify({
            'error':    'Installation limit exceeded',
            'limit':    lic.max_installs,
            'current':  active_installs,
        }), 409

    if existing:
        existing.last_seen   = utcnow()
        existing.is_active   = True
        existing.app_version = app_version
        db.session.commit()
        log.info(f'License re-activated — {lic.customer} / {hostname}')
        return jsonify({
            'activated': True,
            'message':   'Installation reactivated',
            'license':   lic.to_dict(),
        })

    install = LicenseInstall(
        license_id  = lic.id,
        instance_id = instance_id,
        hostname    = hostname,
        ip_address  = request.remote_addr,
        app_version = app_version,
    )
    db.session.add(install)
    db.session.commit()

    log.info(f'License activated — {lic.customer} ({lic.plan}) / {hostname}')
    return jsonify({
        'activated': True,
        'message':   'License activated successfully',
        'license':   lic.to_dict(),
    }), 201



@bp.route('/api/v1/license/<string:key>', methods=['GET'])
@require_api_key
def license_status(key):
    """Статус конкретной лицензии (для авторизованных запросов)"""
    if not secrets.compare_digest(key, request.license.key):
        return jsonify({'error': 'License key mismatch'}), 403
    return jsonify({'license': request.license.to_dict()})


# ══════════════════════════════════════════════════════════════════════════════
# API: ОБРАТНАЯ СВЯЗЬ
# ══════════════════════════════════════════════════════════════════════════════


@bp.route('/api/v1/feedback', methods=['GET'])
@require_api_key
def feedback_list():
    """Возвращает все обращения данной лицензии."""
    limit = request.args.get('limit', 100, type=int)
    limit = max(1, min(100 if limit is None else limit, 100))
    items = FeedbackItem.query.filter_by(license_id=request.license.id)        .order_by(FeedbackItem.created_at.desc()).limit(limit).all()
    return jsonify({
        'items': [{
            'id': i.id,
            'external_id': i.external_id,
            'type': i.type,
            'title': i.title,
            'description': i.description,
            'priority': i.priority,
            'status': i.status,
            'developer_response': i.developer_response,
            'created_at': i.created_at.isoformat() if i.created_at else None,
            'messages': [m.to_dict() for m in i.messages.order_by(FeedbackMessage.created_at).all()],
        } for i in items],
        'count': len(items),
    })




@bp.route('/api/v1/feedback', methods=['POST'])
@require_api_key
def feedback_receive():
    """
    Приём обращения от клиентского приложения.

    Request (JSON):
        {
            "external_id":   "42",
            "type":          "bug",
            "title":         "Ошибка при сохранении",
            "description":   "...",
            "priority":      "high",
            "username":      "ivanov",
            "user_id":       "5",
            "page_url":      "/admin/users",
            "browser_info":  "Mozilla/5.0 ...",
            "client_timezone": "Europe/Moscow",
            "app_version":   "3.1",
            "webhook_url":   "http://192.168.1.10:5000/feedback/webhook"
        }

    Response 201:
        { "id": 17, "status": "new", "message": "Feedback received" }
    """
    data = request.get_json(silent=True)
    if not data:
        return jsonify({'error': 'JSON body required'}), 400

    # Валидация
    title       = (data.get('title', '') or '').strip()
    description = (data.get('description', '') or '').strip()
    fb_type     = data.get('type', 'other')
    priority    = data.get('priority', 'medium')

    if not title or len(title) < 3:
        return jsonify({'error': 'title required (min 3 chars)'}), 400
    if not description or len(description) < 10:
        return jsonify({'error': 'description required (min 10 chars)'}), 400
    title = title[:200]
    if len(description) > 10000:
        return jsonify({'error': 'description too long (max 10000 chars)'}), 400
    if fb_type not in ('bug', 'feature', 'question', 'other'):
        fb_type = 'other'
    if priority not in ('low', 'medium', 'high', 'critical'):
        priority = 'medium'

    lic = request.license

    item = FeedbackItem(
        external_id      = str(data.get('external_id', '')),
        license_id       = lic.id,
        type             = fb_type,
        title            = title[:200],
        description      = description[:5000],
        priority         = priority,
        username         = str(data.get('username', ''))[:100],
        user_id          = str(data.get('user_id', ''))[:50],
        page_url         = str(data.get('page_url', ''))[:500],
        browser_info     = str(data.get('browser_info', ''))[:300],
        client_timezone  = str(data.get('client_timezone', 'UTC'))[:50],
        app_version      = str(data.get('app_version', ''))[:30],
        webhook_url      = _school_webhook_url(lic.id) if data.get('webhook_url') else '',   # адрес клиента не принимаем
        status           = 'new',
        is_read          = False,
    )
    db.session.add(item)
    db.session.commit()

    log.info(
        f'Feedback received #{item.id} — [{fb_type}/{priority}] '
        f'"{title[:50]}" from {lic.customer}'
    )


    # Уведомление оператору о новом обращении
    try:
        priority_icons = {"critical": "🔴", "high": "🟠", "medium": "🟡", "low": "⚪"}
        type_names = {"bug": "Ошибка", "feature": "Предложение", "question": "Вопрос", "other": "Другое"}
        icon = priority_icons.get(priority, "🟡")
        type_name = type_names.get(fb_type, fb_type)
        base_domain = ServerSetting.get("base_domain",
                      os.environ.get("BASE_DOMAIN", "example.ru"))
        subject = f"{icon} Новое обращение #{item.id}: {title[:60]}"
        body = (
            f"Новое обращение в поддержку\n\n"
            f"#{item.id} · {type_name} · Приоритет: {priority}\n"
            f"Тема: {title}\n\n"
            f"Описание:\n{description[:500]}\n\n"
            f"От: {lic.customer}\n"
            f"Пользователь: {data.get('username', '—')}\n"
            f"Страница: {data.get('page_url', '—')}\n"
            f"Версия: {data.get('app_version', '—')}\n\n"
            f"Ответить: https://{base_domain}/admin/feedback/{item.id}"
        )
        tg = (
            f"{icon} *Новое обращение #{item.id}*\n"
            f"*{title[:60]}*\n"
            f"Тип: {type_name} · Приоритет: {priority}\n"
            f"От: {lic.customer}\n"
            f"_{description[:200]}_"
        )
        _notify(subject, body, telegram_text=tg)
    except Exception as _ne:
        log.warning(f"Feedback notify failed: {_ne}")

    return jsonify({
        'id':      item.id,
        'status':  'new',
        'message': 'Feedback received',
    }), 201



@bp.route('/api/v1/feedback/<int:item_id>', methods=['PATCH'])
@require_api_key
def feedback_update(item_id):
    """
    Обновление статуса/ответа (вызывается клиентом при изменении на его стороне).

    Request (JSON):
        { "status": "resolved", "developer_response": "Исправлено" }
    """
    item = FeedbackItem.query.filter_by(
        id=item_id, license_id=request.license.id
    ).first_or_404()

    data = request.get_json(silent=True) or {}

    if 'status' in data and data['status'] in ('new', 'in_progress', 'resolved', 'rejected'):
        item.status = data['status']
        if data['status'] == 'resolved' and not item.resolved_at:
            item.resolved_at = utcnow()

    if 'developer_response' in data:
        item.developer_response = data['developer_response']
        item.responded_at       = utcnow()

    item.updated_at = utcnow()
    db.session.commit()

    return jsonify({'success': True, 'id': item.id, 'status': item.status})



@bp.route('/api/v1/feedback/responses', methods=['GET'])
@require_api_key
def feedback_responses():
    """
    Возвращает ответы разработчика которые ещё не были доставлены клиенту.
    Клиент вызывает периодически для получения новых ответов (polling).

    Query: ?limit=50&since=2026-01-01T00:00:00Z
    """
    limit = request.args.get('limit', 50, type=int)
    limit = max(1, min(50 if limit is None else limit, 200))

    since_str = request.args.get('since')
    q = FeedbackItem.query.filter_by(license_id=request.license.id)
    q = q.filter(FeedbackItem.developer_response != None)

    if since_str:
        try:
            since_dt = datetime.fromisoformat(since_str.replace('Z', '+00:00'))
            q = q.filter(FeedbackItem.responded_at >= since_dt)
        except ValueError:
            pass

    items = q.order_by(FeedbackItem.responded_at.desc()).limit(limit).all()

    return jsonify({
        'items': [
            {
                'id':                 i.id,
                'external_id':        i.external_id,
                'status':             i.status,
                'developer_response': i.developer_response,
                'responded_at':       _make_aware(i.responded_at).isoformat() if i.responded_at else None,
                'messages':           [m.to_dict() for m in i.messages.order_by(FeedbackMessage.created_at).all()],
            }
            for i in items
        ],
        'count': len(items),
    })


@bp.route('/api/v1/feedback/<int:fid>/attachment', methods=['POST'])
@require_api_key
def feedback_upload_attachment_api(fid):
    """Приём вложения от клиента (SchoolPlan) к сообщению переписки.

    Request:
        Authorization: Bearer <license_key>
        multipart/form-data:
            attachment: файл
            message_id: ID сообщения на License Server (опционально)
    """
    item = FeedbackItem.query.get(fid)
    if not item:
        return jsonify({'ok': False, 'error': 'Обращение не найдено'}), 404
    if item.license_id != request.license.id:
        return jsonify({'ok': False, 'error': 'Доступ запрещён'}), 403

    f = request.files.get('attachment')
    if not f or not f.filename:
        return jsonify({'ok': False, 'error': 'Файл не выбран'}), 400

    message_id = request.form.get('message_id', type=int)
    if message_id is not None and not FeedbackMessage.query.filter_by(
            id=message_id, feedback_id=item.id).first():
        return jsonify({'ok': False, 'error': 'Сообщение не относится к этому обращению'}), 400

    from routes.client import _save_feedback_attachment
    att = _save_feedback_attachment(item.id, message_id, f, uploaded_by='client')
    if not att:
        return jsonify({'ok': False, 'error': 'Не удалось сохранить файл (формат/размер)'}), 400

    return jsonify({
        'ok': True,
        'attachment': {
            'id': att.id,
            'filename': att.filename,
            'size_human': att.size_human,
        }
    })


@bp.route('/api/v1/feedback/attachment/<int:aid>', methods=['GET'])
@require_api_key
def feedback_download_attachment_api(aid):
    """Скачивание вложения (для синхронизации с SchoolPlan)."""
    att = FeedbackAttachment.query.get_or_404(aid)
    item = FeedbackItem.query.get(att.feedback_id)
    if not item or item.license_id != request.license.id:
        return jsonify({'ok': False, 'error': 'Доступ запрещён'}), 403
    upload_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               '..', 'uploads', 'feedback')
    from flask import send_from_directory
    return send_from_directory(upload_dir, att.stored_name,
                               as_attachment=True,
                               download_name=att.filename)


@bp.route('/api/v1/feedback/<int:fid>/messages', methods=['GET'])
@require_api_key
def feedback_get_messages(fid):
    """Получение сообщений по конкретному тикету с поддержкой since_id."""
    item = FeedbackItem.query.get(fid)
    if not item:
        return jsonify({'ok': False, 'error': 'Обращение не найдено'}), 404
    if item.license_id != request.license.id:
        return jsonify({'ok': False, 'error': 'Доступ запрещён'}), 403
    since_id = request.args.get('since', 0, type=int)
    messages = FeedbackMessage.query.filter(
        FeedbackMessage.feedback_id == fid,
        FeedbackMessage.id > since_id
    ).order_by(FeedbackMessage.created_at.asc()).all()
    result = []
    for m in messages:
        d = m.to_dict()
        atts = FeedbackAttachment.query.filter_by(message_id=m.id).all()
        d['attachments'] = [
            {'id': a.id, 'filename': a.filename, 'size_human': a.size_human}
            for a in atts
        ]
        result.append(d)
    return jsonify({
        'ok': True,
        'messages': result
    })


@bp.route('/api/v1/feedback/<int:fid>/message', methods=['POST'])
@limiter.limit('30 per minute')
@require_api_key
def feedback_add_client_message(fid):
    """
    Приём сообщения от клиента в существующее обращение (продолжение переписки).

    Request:
        Authorization: Bearer <license_key>
        { "body": "текст сообщения", "sender_name": "Иванов И.И." }
    """
    item = FeedbackItem.query.get(fid)
    if not item:
        return jsonify({'ok': False, 'error': 'Обращение не найдено'}), 404
    if item.license_id != request.license.id:
        log.warning(f'feedback_add_client_message: попытка чужого доступа к #{fid} от {request.license.customer}')
        return jsonify({'ok': False, 'error': 'Обращение принадлежит другой лицензии'}), 403

    data = request.get_json(silent=True) or {}
    body = (data.get('body') or '').strip()
    sender_name = (data.get('sender_name') or '').strip() or 'Пользователь'

    if not body:
        return jsonify({'ok': False, 'error': 'Сообщение не может быть пустым'}), 400
    if len(body) > 5000:
        return jsonify({'ok': False, 'error': f'Сообщение слишком длинное: {len(body)} символов, максимум 5000'}), 400

    msg = FeedbackMessage(
        feedback_id=item.id,
        sender_type='client',
        sender_name=sender_name,
        body=body,
    )
    db.session.add(msg)
    item.status = 'in_progress' if item.status == 'resolved' else item.status
    item.updated_at = utcnow()
    db.session.commit()

    # Уведомление отправляем асинхронно — SMTP/Telegram не должны
    # задерживать ответ клиенту (могут занимать 10+ секунд)
    item_id, msg_id = item.id, msg.id
    def _notify_async():
        import threading as _th
        from flask import current_app as _ca
        app_obj = _ca._get_current_object()
        def _run():
            with app_obj.app_context():
                try:
                    from routes.admin import notify_client_message
                    from models import FeedbackItem as _FI, FeedbackMessage as _FM
                    _item = _FI.query.get(item_id)
                    _msg = _FM.query.get(msg_id)
                    if _item and _msg:
                        notify_client_message(_item, _msg)
                except Exception as _e:
                    log.warning(f'notify_client_message async failed for #{item_id}: {_e}')
        _th.Thread(target=_run, daemon=True).start()
    _notify_async()

    return jsonify({'ok': True, 'message': msg.to_dict()})


# ══════════════════════════════════════════════════════════════════════════════
# WEBHOOK — отправка ответа обратно клиенту
# ══════════════════════════════════════════════════════════════════════════════

def _send_webhook(item: FeedbackItem):
    """Отправляет webhook на клиентский сервер при ответе оператора"""
    if not item.webhook_url:
        return False

    import urllib.request
    import urllib.error

    payload = json.dumps({
        'id':                 item.id,
        'remote_id':          item.external_id,   # наш external_id = их локальный ID
        'status':             item.status,
        'developer_response': item.developer_response,
        'responded_at':       item.responded_at.isoformat() if item.responded_at else None,
    }).encode('utf-8')

    headers = {
        'Content-Type':  'application/json',
        'User-Agent':    'SchoolPlan-LicenseServer/1.0',
    }

    secret = current_app.config.get('WEBHOOK_SECRET', '')
    if secret:
        sig = hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()
        headers['X-Webhook-Secret'] = sig

    if not _webhook_url_allowed(item):
        webhook_log.warning('webhook_blocked', feedback_id=item.id, url=(item.webhook_url or '')[:120])
        return False
    try:
        req = urllib.request.Request(
            item.webhook_url, data=payload, headers=headers, method='POST'
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            ok = resp.status in (200, 201, 204)
            if ok:
                item.webhook_sent    = True
                item.webhook_sent_at = datetime.now(timezone.utc)
                db.session.commit()
                webhook_log.info('webhook_sent', feedback_id=item.id, url=item.webhook_url)
            return ok
    except Exception as e:
        webhook_log.warning('webhook_failed', feedback_id=item.id, url=item.webhook_url, error=str(e))
        return False



# ══════════════════════════════════════════════════════════════════════════════
# API: ОБНОВЛЕНИЯ
# ══════════════════════════════════════════════════════════════════════════════

# ── Пути ─────────────────────────────────────────────────────────────────────
_BASE_DIR = os.path.abspath(os.environ.get(
    'LS_BASE_DIR', os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
RELEASES_DIR  = os.path.join(_BASE_DIR, 'releases')
RELEASE_FILE  = os.path.join(_BASE_DIR, 'release.json')
os.makedirs(RELEASES_DIR, exist_ok=True)

# ── Значения по умолчанию ─────────────────────────────────────────────────────
_DEFAULT_RELEASE = {
    'version':       '3.1.0',
    'release_date':  '2026-05-29',
    'required':      False,
    'release_notes': '',
    'migrations':    [],
}


def _load_release() -> dict:
    """Загружает release.json, возвращает default если файла нет."""
    try:
        with open(RELEASE_FILE, encoding='utf-8') as f:
            data = json.load(f)
            # download_url генерируем динамически из имени файла
            return data
    except FileNotFoundError:
        return dict(_DEFAULT_RELEASE)
    except Exception as e:
        log.error(f'release.json read error: {e}')
        return dict(_DEFAULT_RELEASE)


def _save_release(data: dict):
    """Сохраняет release.json."""
    # download_url не сохраняем — генерируется динамически
    save = {k: v for k, v in data.items() if k != 'download_url'}
    with open(RELEASE_FILE, 'w', encoding='utf-8') as f:
        json.dump(save, f, ensure_ascii=False, indent=2)


def _get_release_file(version: str) -> str:
    """
    Ищет файл релиза в releases/.
    Поддерживает: school_app_v3.2.0.tar.gz, v3.2.0.tar.gz, 3.2.0.tar.gz
    Возвращает имя файла или ''.
    """
    candidates = [
        f'school_app_v{version}.tar.gz',
        f'school_app_{version}.tar.gz',
        f'v{version}.tar.gz',
        f'{version}.tar.gz',
    ]
    for name in candidates:
        if os.path.exists(os.path.join(RELEASES_DIR, name)):
            return name
    return ''


def _get_release() -> dict:
    """Загружает релиз и добавляет актуальный download_url."""
    data = _load_release()
    # Генерируем download_url если файл существует в releases/
    fname = _get_release_file(data.get('version', ''))
    if fname:
        # Используем request.host_url если доступен, иначе относительный путь
        try:
            from flask import request as _req
            data['download_url'] = f'{_req.host_url.rstrip("/")}/releases/{fname}'
        except RuntimeError:
            data['download_url'] = f'/releases/{fname}'
    else:
        data['download_url'] = ''
    return data



@bp.route('/api/v1/updates/check', methods=['GET'])
@require_api_key
def updates_check():
    """
    Проверка наличия обновлений.

    Query:
        version=3.1.0     — текущая версия клиента
        instance_id=uuid  — ID инсталляции

    Response:
        {
            "has_update": false,
            "current_version": "3.1.0",
            "latest_version": "3.1.0",
            "required": false,
            "download_url": "",
            "release_notes": "",
            "migrations": [],
            "release_date": "2026-05-29"
        }
    """
    client_version  = request.args.get('version', '0.0.0')
    instance_id     = request.args.get('instance_id', '')
    release         = _get_release()
    latest          = release.get('version', '0.0.0')

    # Сравниваем версии (простое лексикографическое — достаточно для semver x.y.z)
    def ver_tuple(v):
        try:
            return tuple(int(x) for x in str(v).split('.')[:3])
        except Exception:
            return (0, 0, 0)

    has_update = ver_tuple(latest) > ver_tuple(client_version)

    # Обновляем last_seen у инсталляции
    if instance_id:
        install = LicenseInstall.query.filter_by(
            license_id=request.license.id,
            instance_id=instance_id
        ).first()
        if install:
            install.last_seen = utcnow()
            db.session.commit()

    log.info(
        f'Update check: {request.license.customer} '
        f'v{client_version} → latest v{latest} '
        f'(has_update={has_update})'
    )

    # SHA256 и подпись
    sha256 = None
    signature_valid = None
    signature_ed25519 = ''
    try:
        from security import compute_sha256, verify_release, get_release_secret
        fname = release.get('file', '')
        if fname:
            fpath = os.path.join(RELEASES_DIR, fname)
            if os.path.exists(fpath):
                sha256 = compute_sha256(fpath)
                try:
                    from release_sign import read_signature
                    signature_ed25519 = read_signature(fpath)
                except Exception:
                    log.warning('Ed25519: подпись релиза не прочитана', exc_info=True)
                secret = get_release_secret()
                if secret:
                    ok, _ = verify_release(fpath, secret)
                    signature_valid = ok
    except Exception:
        pass
    return jsonify({
        'has_update':       has_update,
        'current_version':  client_version,
        'latest_version':   latest,
        'required':         release.get('required', False) if has_update else False,
        'download_url':     release.get('download_url', '') if has_update else '',
        'release_notes':    release.get('release_notes', '') if has_update else '',
        'migrations':       release.get('migrations', []) if has_update else [],
        'release_date':     release.get('release_date', ''),
        'sha256':           sha256,
        'signature_valid':  signature_valid,
        'signature_ed25519': signature_ed25519,
    })



@bp.route('/api/v1/license/deactivate', methods=['POST'])
@require_api_key
def license_deactivate():
    """
    Деактивация инсталляции — освобождает слот для переноса на другой сервер.

    Request:
        Authorization: Bearer <license_key>
        { "instance_id": "uuid" }

    Response 200:
        { "deactivated": true, "message": "..." }
    """
    data        = request.get_json(silent=True) or {}
    instance_id = data.get('instance_id', '').strip()
    lic         = request.license

    if instance_id:
        install = LicenseInstall.query.filter_by(
            license_id=lic.id, instance_id=instance_id
        ).first()
        if install:
            install.is_active = False
            db.session.commit()
            log.info(f'License deactivated: {lic.customer} / instance {instance_id[:16]}')
            return jsonify({
                'deactivated': True,
                'message': f'Инсталляция деактивирована. Осталось активных: '
                           f'{LicenseInstall.query.filter_by(license_id=lic.id, is_active=True).count()}'
                           f'/{lic.max_installs}'
            })
        else:
            return jsonify({'deactivated': False, 'message': 'Инсталляция не найдена'}), 404
    else:
        # Деактивируем все инсталляции этой лицензии
        LicenseInstall.query.filter_by(license_id=lic.id).update({'is_active': False})
        db.session.commit()
        log.info(f'All installs deactivated: {lic.customer}')
        return jsonify({'deactivated': True, 'message': 'Все инсталляции деактивированы'})

# ══════════════════════════════════════════════════════════════════════════════
# ВЕБ-ПАНЕЛЬ АДМИНИСТРАТОРА

@bp.route('/api/v1/feedback/<int:fid>/messages/<int:mid>/read', methods=['POST'])
@require_api_key
def feedback_message_read_api(fid, mid):
    """Отметить сообщение как прочитанное (от SchoolPlan)."""
    from models import FeedbackMessage
    from datetime import datetime, timezone
    item = FeedbackItem.query.get(fid)
    if not item or item.license_id != request.license.id:
        return jsonify({'ok': False, 'error': 'Message not found'}), 404
    msg = FeedbackMessage.query.filter_by(id=mid, feedback_id=fid).first()
    if not msg:
        return jsonify({'ok': False, 'error': 'Message not found'}), 404
    db.session.refresh(msg)
    if not msg.is_read:
        msg.is_read = True
        msg.read_at = datetime.now(timezone.utc)
        db.session.add(msg)
        db.session.commit()
        db.session.refresh(msg)
    return jsonify({'ok': True, 'is_read': bool(msg.is_read)})


# ══════════════════════════════════════════════════════════════════════════════

