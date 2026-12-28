#!/usr/bin/env python3
"""Проверяет срок SSL сертификата и отправляет уведомление."""
import ssl, socket, datetime, smtplib, os, sys
from email.mime.text import MIMEText

DOMAIN = os.environ.get('SSL_CHECK_DOMAIN', os.environ.get('BASE_DOMAIN', 'example.com'))
WARN_DAYS = int(os.environ.get('SSL_WARN_DAYS', '30'))
CERT_FILE = os.environ.get(
    'SSL_CERT_FILE', f'/etc/letsencrypt/live/{DOMAIN}/fullchain.pem')

def get_cert_expiry():
    try:
        import subprocess
        r = subprocess.run(
            ['openssl', 'x509', '-enddate', '-noout', '-in', CERT_FILE],
            capture_output=True, text=True
        )
        # notAfter=Sep  3 05:28:42 2026 GMT
        date_str = r.stdout.strip().replace('notAfter=', '')
        return datetime.datetime.strptime(date_str, '%b %d %H:%M:%S %Y %Z')
    except Exception as e:
        print(f'Ошибка чтения сертификата: {e}')
        return None

def send_email(subject, body, to_email, smtp_server, smtp_port, smtp_user, smtp_pass):
    msg = MIMEText(body, 'plain', 'utf-8')
    msg['From'] = smtp_user
    msg['To'] = to_email
    msg['Subject'] = subject
    try:
        import ssl as _ssl
        with smtplib.SMTP_SSL(smtp_server, smtp_port,
                              context=_ssl.create_default_context()) as srv:
            srv.login(smtp_user, smtp_pass)
            srv.send_message(msg)
        print(f'✅ Письмо отправлено на {to_email}')
        return True
    except Exception as e:
        print(f'❌ Ошибка отправки: {e}')
        return False

def main():
    # Читаем настройки из .env
    env = {}
    env_file = os.path.join(os.path.dirname(__file__), '.env')
    if os.path.exists(env_file):
        for line in open(env_file):
            line = line.strip()
            if line and not line.startswith('#') and '=' in line:
                k, _, v = line.partition('=')
                env[k.strip()] = v.strip()

    smtp_server = env.get('SMTP_SERVER', 'smtp.yandex.ru')
    smtp_port   = int(env.get('SMTP_PORT', '465'))
    smtp_user   = env.get('SMTP_USER', '')
    smtp_pass   = env.get('SMTP_PASS', '')
    to_email    = env.get('OPERATOR_EMAIL', smtp_user)

    expiry = get_cert_expiry()
    if not expiry:
        sys.exit(1)

    now = datetime.datetime.utcnow()
    days_left = (expiry - now).days

    print(f'SSL сертификат {DOMAIN}: истекает {expiry.strftime("%d.%m.%Y")} ({days_left} дней)')

    if days_left <= WARN_DAYS:
        subject = f'⚠️ SSL сертификат {DOMAIN} истекает через {days_left} дней!'
        body = (
            f'SSL сертификат для {DOMAIN} истекает через {days_left} дней.\n\n'
            f'Дата истечения: {expiry.strftime("%d.%m.%Y %H:%M")} UTC\n\n'
            f'Для обновления выполните на сервере:\n\n'
            f'1. Зайдите в панель Timeweb и создайте TXT запись:\n'
            f'   _acme-challenge.{DOMAIN}\n\n'
            f'2. Затем выполните:\n'
            f'   certbot certonly --manual --preferred-challenges dns \\\n'
            f'     -d {DOMAIN} -d *.{DOMAIN}\n\n'
            f'3. После обновления перезапустите nginx:\n'
            f'   systemctl reload nginx\n\n'
            f'Сервер: {DOMAIN}\n'
        )
        send_email(subject, body, to_email, smtp_server, smtp_port, smtp_user, smtp_pass)
    else:
        print(f'✅ Сертификат в порядке, осталось {days_left} дней')

if __name__ == '__main__':
    main()
