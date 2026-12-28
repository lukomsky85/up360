"""
📧 email.py — Отправка email с поддержкой фоновых потоков и контекста приложения
"""

import smtplib
import threading
import time
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.header import Header
from flask import current_app, has_app_context
from flask_mail import Message, Mail
import logging

logger = logging.getLogger(__name__)


def get_smtp_config():
    """Получение SMTP настроек из базы данных"""
    try:
        from utils.settings import get_setting
        
        return {
            'server': get_setting('smtp_server', 'smtp.yandex.ru'),
            'port': int(get_setting('smtp_port', 587)),
            'username': get_setting('smtp_username', ''),
            'password': get_setting('smtp_password', ''),
            'use_tls': get_setting('smtp_use_tls', True),
            'sender_name': get_setting('smtp_sender_name', 'Учебный План'),
            'reply_to': get_setting('smtp_reply_to', ''),
            'enabled': get_setting('smtp_enabled', False)
        }
    except Exception as e:
        logger.error(f'Error loading SMTP config: {e}')
        return {
            'server': 'smtp.yandex.ru',
            'port': 587,
            'username': '',
            'password': '',
            'use_tls': True,
            'sender_name': 'Учебный План',
            'reply_to': '',
            'enabled': False
        }


def _send_sync(msg, smtp_config, app=None):
    """
    Синхронная отправка email
    
    Args:
        msg: MIMEMultipart объект
        smtp_config: конфигурация SMTP
        app: объект приложения (для контекста)
    """
    try:
        if not smtp_config.get('enabled'):
            logger.warning('SMTP is disabled, skipping email send')
            return False
        
        if not smtp_config.get('username') or not smtp_config.get('password'):
            logger.warning('SMTP credentials missing')
            return False
        
        # Создаем соединение
        if smtp_config.get('port') == 465:
            server = smtplib.SMTP_SSL(smtp_config['server'], smtp_config['port'], timeout=30)
        else:
            server = smtplib.SMTP(smtp_config['server'], smtp_config['port'], timeout=30)
            if smtp_config.get('use_tls'):
                server.starttls()
        
        server.login(smtp_config['username'], smtp_config['password'])
        server.send_message(msg)
        server.quit()
        
        logger.info(f'Email sent successfully to {msg.get("To")}')
        return True
        
    except smtplib.SMTPAuthenticationError as e:
        # Безопасное логирование без контекста приложения
        error_msg = f'SMTP authentication error: {e}'
        logger.error(error_msg)
        if app and has_app_context():
            try:
                current_app.logger.error(error_msg)
            except:
                pass
        return False
        
    except smtplib.SMTPException as e:
        error_msg = f'SMTP error: {e}'
        logger.error(error_msg)
        if app and has_app_context():
            try:
                current_app.logger.error(error_msg)
            except:
                pass
        return False
        
    except Exception as e:
        error_msg = f'Email send error: {e}'
        logger.error(error_msg)
        if app and has_app_context():
            try:
                current_app.logger.error(error_msg)
            except:
                pass
        return False


def _send_async(app, msg, smtp_config):
    """Асинхронная отправка email в фоновом потоке с контекстом приложения"""
    with app.app_context():
        try:
            _send_sync(msg, smtp_config, app)
        except Exception as e:
            logger.error(f'Async email send error: {e}')
            try:
                current_app.logger.error(f'Async email send error: {e}')
            except:
                pass


def _is_cloud_plan() -> bool:
    """Тариф: cloud (письма через сервер лицензий) или self_hosted (своя почта).
    Сначала настройка license_plan в базе, если её нет — переменная LICENSE_PLAN (как на странице настроек)."""
    import os
    try:
        from models import SystemSetting
        s = SystemSetting.query.filter_by(key='license_plan').first()
        if s and s.value:
            return s.value == 'cloud'
    except Exception as e:
        logger.debug(f'_is_cloud_plan check failed: {e}')
    return os.environ.get('LICENSE_PLAN', 'self_hosted') == 'cloud'


# ── Своя почта (самостоятельная установка), 3.2.95 ─────────────────────────────
_TRUE = ('true', '1', 'yes', 'on', 'да')


def smtp_settings():
    """Настройки почты прямо из базы (без кэша: после «Сохранить» проверка сразу видит новые значения)."""
    from models import SystemSetting
    keys = ('smtp_enabled', 'smtp_server', 'smtp_port', 'smtp_use_tls', 'smtp_username',
            'smtp_password', 'smtp_sender', 'smtp_sender_name', 'smtp_reply_to')
    v = {r.key: (r.value or '') for r in SystemSetting.query.filter(SystemSetting.key.in_(keys)).all()}
    try:
        port = int(v.get('smtp_port') or 465)
    except ValueError:
        port = 465
    return {
        'enabled': str(v.get('smtp_enabled', '')).strip().lower() in _TRUE,
        'server': v.get('smtp_server', '').strip(),
        'port': port,
        'use_tls': str(v.get('smtp_use_tls', 'true')).strip().lower() in _TRUE,
        'username': v.get('smtp_username', '').strip(),
        'password': v.get('smtp_password', ''),
        'sender': (v.get('smtp_sender') or v.get('smtp_username') or '').strip(),
        'sender_name': v.get('smtp_sender_name', '').strip() or 'Учебный План 360°',
        'reply_to': v.get('smtp_reply_to', '').strip(),
    }


def mail_ready():
    """Уходят ли письма: облако — через сервер лицензий; своя установка — если почта включена и заполнена."""
    try:
        if _is_cloud_plan():
            return True
        c = smtp_settings()
        return bool(c['enabled'] and c['server'] and c['username'] and c['password'])
    except Exception:
        return False


def _smtp_error_text(e, c):
    """Понятное объяснение ошибки SMTP для администратора."""
    import socket, ssl
    host = f"{c['server']}:{c['port']}"
    if isinstance(e, smtplib.SMTPAuthenticationError):
        return ('Сервер не принял логин или пароль. Для Яндекса и Mail.ru нужен не обычный пароль, '
                'а «пароль приложения» из настроек безопасности почты.')
    if isinstance(e, smtplib.SMTPSenderRefused):
        return f"Сервер не разрешил отправку от адреса {c['sender']}. Адрес отправителя должен совпадать с логином."
    if isinstance(e, smtplib.SMTPRecipientsRefused):
        return 'Сервер не принял адрес получателя. Проверьте адрес.'
    if isinstance(e, (ssl.SSLError, smtplib.SMTPServerDisconnected)) or 'WRONG_VERSION_NUMBER' in str(e):
        return (f'Не совпадают порт и шифрование ({host}). Обычно: порт 465 — защищённое соединение сразу, '
                'порт 587 — с включённым TLS.')
    if isinstance(e, smtplib.SMTPNotSupportedError):
        return f'Сервер {host} не поддерживает TLS на этом порту. Попробуйте порт 465.'
    if isinstance(e, socket.gaierror):
        return f"Адрес сервера «{c['server']}» не найден. Проверьте написание (например, smtp.yandex.ru)."
    if isinstance(e, (socket.timeout, TimeoutError)):
        return (f'Сервер {host} не ответил за 20 секунд. Проверьте адрес и порт; часто хостинг закрывает '
                'исходящие порты 25/465/587 — спросите у хостинга.')
    if isinstance(e, ConnectionRefusedError):
        return f'Сервер {host} отказал в соединении: на этом порту почта не принимается. Проверьте порт.'
    if isinstance(e, OSError):
        return f'Не удалось соединиться с {host}: {e}'
    return f'{type(e).__name__}: {e}'


def smtp_send(subject, recipients, html_body=None, text_body=None, reply_to=None, cfg=None):
    """Отправка через свою почту. → (успех, причина отказа по-русски)."""
    from email.utils import formataddr
    c = cfg or smtp_settings()
    if not c['enabled']:
        return False, 'Отправка писем выключена (Настройки → Email / SMTP).'
    if not (c['server'] and c['username'] and c['password']):
        return False, 'Не заполнены сервер, логин или пароль почты.'
    msg = MIMEMultipart('alternative')
    msg['Subject'] = Header(subject, 'utf-8')
    msg['From'] = formataddr((c['sender_name'], c['sender']), charset='utf-8')
    msg['To'] = ', '.join(recipients)
    if reply_to or c['reply_to']:
        msg['Reply-To'] = reply_to or c['reply_to']
    if text_body:
        msg.attach(MIMEText(text_body, 'plain', 'utf-8'))
    if html_body:
        msg.attach(MIMEText(html_body, 'html', 'utf-8'))
    server = None
    try:
        if c['port'] == 465:
            server = smtplib.SMTP_SSL(c['server'], c['port'], timeout=20)
        else:
            server = smtplib.SMTP(c['server'], c['port'], timeout=20)
            if c['use_tls']:
                server.starttls()
        server.login(c['username'], c['password'])
        server.send_message(msg, from_addr=c['sender'], to_addrs=list(recipients))
        logger.info(f'Письмо «{subject}» отправлено: {", ".join(recipients)}')
        return True, ''
    except Exception as e:
        return False, _smtp_error_text(e, c)
    finally:
        if server is not None:
            try:
                server.quit()
            except Exception:
                pass


def send_email(subject, recipients, html_body=None, text_body=None, sender=None, reply_to=None):
    # --- Демо-версия: писем не отправляем никому (адреса в демо вымышленные, посетители — чужие люди) ---
    try:
        from utils.demo import is_demo
        if is_demo():
            logger.info(f'Демо-режим: письмо «{subject}» не отправлено ({", ".join(recipients)})')
            return True
    except Exception:
        pass
    # --- Cloud-план: письма идут через прокси License Server,
    #     локальный SMTP не используется и не настраивается на этом инстансе ---
    if _is_cloud_plan():
        try:
            from utils.license_client import get_license_client
            client = get_license_client()
            if client is None:
                logger.error('Cloud email: License client не настроен (нет API key)')
                return False
            ok_all = True
            for to in recipients:
                ok = client.send_email(to=to, subject=subject,
                                        html=html_body or '', text=text_body or '')
                if ok:
                    logger.info(f'Cloud email sent via License Server to {to}')
                else:
                    logger.error(f'Cloud email FAILED via License Server to {to}')
                    ok_all = False
            return ok_all
        except Exception as e:
            logger.error(f'Cloud email proxy error: {e}')
            return False

    try:
        ok, err = smtp_send(subject, recipients, html_body, text_body, reply_to=reply_to)
    except Exception as e:                       # например, вызов вне контекста приложения
        ok, err = False, f'{type(e).__name__}: {e}'
    if not ok:
        logger.warning(f'Письмо «{subject}» не отправлено: {err}')
    return ok


def html_to_text(html):
    """Текстовая версия письма: без <head>/<style>, абзацы и строки таблиц — с новой строки."""
    import re, html as _h
    t = re.sub(r'(?is)<(head|style|script|title)\b.*?</\1>', '', html or '')
    t = re.sub(r'(?is)<!--.*?-->', '', t)
    t = re.sub(r'\s+', ' ', t)                    # переводы строк в исходнике HTML ничего не значат
    t = re.sub(r'(?i)<br\s*/?>', '\n', t)
    t = re.sub(r'(?i)</(p|div|h[1-6]|tr|li|table)>', '\n', t)
    t = re.sub(r'(?i)</td>', ' ', t)
    t = re.sub(r'(?is)<a\b[^>]*href="([^"]+)"[^>]*>(.*?)</a>', lambda m: m.group(2) + (' (' + m.group(1) + ')' if m.group(1) not in m.group(2) else ''), t)
    t = _h.unescape(re.sub(r'<[^>]+>', '', t))
    lines = [re.sub(r'[ \t\xa0]+', ' ', l).strip() for l in t.splitlines()]
    out, blank = [], False
    for l in lines:
        if l:
            out.append(l); blank = False
        elif not blank and out:
            out.append(''); blank = True
    return '\n'.join(out).strip()


def send_template_email(template_name, subject, recipients, **kwargs):
    """
    Отправка email с использованием шаблона

    Args:
        template_name: имя шаблона (без расширения)
        subject: тема письма
        recipients: список получателей
        **kwargs: параметры для шаблона
    """
    try:
        from flask import render_template, current_app

        current_app.logger.info(f'📧 Rendering email template: emails/{template_name}.html')

        # Рендерим HTML (обязательно)
        html_body = render_template(f'emails/{template_name}.html', **kwargs)
        
        # Рендерим TXT (опционально — если нет, используем HTML без тегов)
        try:
            text_body = render_template(f'emails/{template_name}.txt', **kwargs)
        except Exception:
            # .txt шаблона нет — делаем текстовую версию из HTML (без стилей и заголовка документа)
            text_body = html_to_text(html_body)

        current_app.logger.info(f'✅ Templates rendered successfully')

        return send_email(
            subject=subject,
            recipients=recipients,
            html_body=html_body,
            text_body=text_body,
            **{k: v for k, v in kwargs.items() if k in ['sender', 'reply_to']}
        )

    except Exception as e:
        logger.error(f'Failed to send template email: {template_name} - {e}')
        try:
            from flask import current_app
            current_app.logger.error(f'Failed to send template email: {template_name} - {e}', exc_info=True)
        except:
            pass
        return False


def send_test_email(test_email):
    """
    Отправка тестового email
    
    Args:
        test_email: email для теста
    
    Returns:
        tuple: (success, message)
    """
    try:
        from datetime import datetime
        from flask import url_for
        
        html_body = f"""
        <html>
        <body style="font-family: Arial, sans-serif; padding: 20px;">
            <h2 style="color: #2c3e50;">✅ Тестовое письмо</h2>
            <p>Настройки SMTP работают корректно!</p>
            <hr>
            <p><strong>Время отправки:</strong> {datetime.now().strftime('%d.%m.%Y %H:%M:%S')}</p>
            <p><strong>Получатель:</strong> {test_email}</p>
            <hr>
            <p style="color: #7f8c8d; font-size: 12px;">
                Это тестовое письмо от системы "Учебный План". Если вы получили его, значит SMTP настроен правильно.
            </p>
        </body>
        </html>
        """
        
        text_body = f"""
        Тестовое письмо
        
        Настройки SMTP работают корректно!
        
        Время отправки: {datetime.now().strftime('%d.%m.%Y %H:%M:%S')}
        Получатель: {test_email}
        
        Это тестовое письмо от системы "Учебный План".
        """
        
        success = send_email(
            subject='🧪 Тест почты — Учебный План',
            recipients=[test_email],
            html_body=html_body,
            text_body=text_body
        )
        
        if success:
            return True, 'Тестовое письмо отправлено'
        else:
            return False, 'Не удалось отправить письмо. Проверьте настройки SMTP.'
            
    except Exception as e:
        logger.error(f'Test email error: {e}')
        return False, str(e)


def notify_system_maintenance(admins, maintenance_info):
    """
    Уведомление о техническом обслуживании
    
    Args:
        admins: список администраторов
        maintenance_info: информация о техобслуживании
    """
    try:
        for admin in admins:
            if admin.email:
                send_template_email(
                    template_name='maintenance_notification',
                    subject='Плановые технические работы',
                    recipients=[admin.email],
                    **maintenance_info
                )
        return True
    except Exception as e:
        logger.error(f'Failed to send maintenance notification: {e}')
        return False