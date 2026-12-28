#!/usr/bin/env python3
"""Скрипт отправки рассылки — запускается отдельным процессом."""
import sys, os, time, smtplib, ssl, sqlite3, hashlib, secrets
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from urllib.parse import quote
from datetime import datetime

if len(sys.argv) < 2:
    print("Использование: send_campaign.py <campaign_id>")
    sys.exit(1)

CAMPAIGN_ID = int(sys.argv[1])
BASE_DIR = os.path.abspath(os.environ.get(
    'LS_BASE_DIR', os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
DB_PATH = os.path.join(BASE_DIR, 'instance', 'license_server.db')

def get_setting(conn, key, default=''):
    r = conn.execute("SELECT value FROM server_settings WHERE key=?", (key,)).fetchone()
    return r[0] if r else default

def is_unsubscribed(conn, email):
    r = conn.execute("SELECT id FROM mail_unsubscribes WHERE email=?", (email.lower(),)).fetchone()
    return r is not None

def make_unsubscribe_url(email, base_url):
    token = hashlib.sha256(f"{email}{secrets.token_hex(8)}".encode()).hexdigest()[:32]
    return f"{base_url}/unsubscribe/{token}?email={quote(email)}"

conn = sqlite3.connect(DB_PATH)
conn.row_factory = sqlite3.Row

# Получаем кампанию
campaign = conn.execute("SELECT * FROM mailing_campaigns WHERE id=?", (CAMPAIGN_ID,)).fetchone()
if not campaign:
    print(f"Кампания {CAMPAIGN_ID} не найдена")
    sys.exit(1)

print(f"[{datetime.now()}] Кампания: {campaign['name']}, статус: {campaign['status']}")

# SMTP настройки
smtp_host = get_setting(conn, 'smtp_server', 'smtp.timeweb.ru')
smtp_port = int(get_setting(conn, 'smtp_port', '465'))
smtp_user = get_setting(conn, 'smtp_user')
smtp_pass = get_setting(conn, 'smtp_pass')
smtp_from = get_setting(conn, 'smtp_from')
smtp_name = get_setting(conn, 'smtp_from_name', 'Учебный План 360°')
base_domain = get_setting(conn, 'base_domain', 'up-360.ru')
base_url = f"https://{base_domain}"

# Тест SMTP
try:
    ctx = ssl.create_default_context()
    with smtplib.SMTP_SSL(smtp_host, smtp_port, context=ctx) as s:
        s.login(smtp_user, smtp_pass)
    print(f"✅ SMTP OK: {smtp_host}:{smtp_port}")
except Exception as e:
    print(f"❌ SMTP ошибка: {e}")
    conn.execute("UPDATE mailing_campaigns SET status='paused' WHERE id=?", (CAMPAIGN_ID,))
    conn.commit()
    sys.exit(1)

# Обновляем статус
conn.execute("UPDATE mailing_campaigns SET status='sending', started_at=? WHERE id=?",
             (datetime.utcnow().isoformat(), CAMPAIGN_ID))
conn.commit()

# Получатели
pending = conn.execute(
    "SELECT * FROM mailing_recipients WHERE campaign_id=? AND status='pending'",
    (CAMPAIGN_ID,)
).fetchall()

print(f"Получателей в очереди: {len(pending)}")
sent = failed = 0

for r in pending:
    # Проверяем пауза
    status = conn.execute(
        "SELECT status FROM mailing_campaigns WHERE id=?", (CAMPAIGN_ID,)
    ).fetchone()[0]
    if status == 'paused':
        print("⏸️ Рассылка приостановлена")
        break

    if is_unsubscribed(conn, r['email']):
        conn.execute("UPDATE mailing_recipients SET status='unsubscribed' WHERE id=?", (r['id'],))
        conn.commit()
        continue

    unsubscribe_url = make_unsubscribe_url(r['email'], base_url)
    html = campaign['body_html']
    for k, v in [
        ('{{ name }}', r['name'] or ''),
        ('{{ email }}', r['email']),
        ('{{ org }}', r['org'] or ''),
        ('{{ unsubscribe_url }}', unsubscribe_url),
        ('{{ subject }}', campaign['subject']),
    ]:
        html = html.replace(k, v)

    try:
        msg = MIMEMultipart('alternative')
        msg['Subject'] = campaign['subject']
        msg['From']    = f'{smtp_name} <{smtp_from}>'
        msg['To']      = r['email']
        msg['List-Unsubscribe'] = f'<{unsubscribe_url}>'
        msg.attach(MIMEText(html, 'html', 'utf-8'))
        ctx = ssl.create_default_context()
        with smtplib.SMTP_SSL(smtp_host, smtp_port, context=ctx) as s:
            s.login(smtp_user, smtp_pass)
            s.send_message(msg)
        conn.execute(
            "UPDATE mailing_recipients SET status='sent', sent_at=? WHERE id=?",
            (datetime.utcnow().isoformat(), r['id'])
        )
        conn.execute(
            "UPDATE mailing_campaigns SET sent=sent+1 WHERE id=?", (CAMPAIGN_ID,)
        )
        sent += 1
        print(f"✅ {r['email']}")
    except Exception as e:
        conn.execute(
            "UPDATE mailing_recipients SET status='failed', error=? WHERE id=?",
            (str(e)[:200], r['id'])
        )
        conn.execute(
            "UPDATE mailing_campaigns SET failed=failed+1 WHERE id=?", (CAMPAIGN_ID,)
        )
        failed += 1
        print(f"❌ {r['email']}: {e}")

    conn.commit()
    time.sleep(0.5)

# Финал
final_status = conn.execute(
    "SELECT status FROM mailing_campaigns WHERE id=?", (CAMPAIGN_ID,)
).fetchone()[0]
if final_status == 'sending':
    conn.execute(
        "UPDATE mailing_campaigns SET status='done', finished_at=? WHERE id=?",
        (datetime.utcnow().isoformat(), CAMPAIGN_ID)
    )
    conn.commit()

conn.close()
print(f"\n✅ Готово: отправлено {sent}, ошибок {failed}")
