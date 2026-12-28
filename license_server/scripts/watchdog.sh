#!/bin/bash
# Watchdog для License Server и SchoolPlan инстансов
# Запускается каждые 5 минут через systemd timer

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
LS_DIR=${LS_BASE_DIR:-$(dirname "$SCRIPT_DIR")}
LOG=${LS_WATCHDOG_LOG:-$LS_DIR/logs/watchdog.log}
MAX_LOG_SIZE=1048576  # 1MB
DB=$LS_DIR/instance/license_server.db
mkdir -p "$(dirname "$LOG")"

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1" >> $LOG
}

# Ротация лога
if [ -f $LOG ] && [ $(stat -c%s $LOG) -gt $MAX_LOG_SIZE ]; then
    mv $LOG ${LOG}.bak
fi

send_email() {
    local subject="$1"
    local body="$2"
    # Берём SMTP настройки из БД
    SMTP_HOST=$(sqlite3 $DB "SELECT value FROM server_settings WHERE key='smtp_server';" 2>/dev/null)
    SMTP_PORT=$(sqlite3 $DB "SELECT value FROM server_settings WHERE key='smtp_port';" 2>/dev/null)
    SMTP_USER=$(sqlite3 $DB "SELECT value FROM server_settings WHERE key='smtp_user';" 2>/dev/null)
    SMTP_PASS=$(sqlite3 $DB "SELECT value FROM server_settings WHERE key='smtp_pass';" 2>/dev/null)
    SMTP_FROM=$(sqlite3 $DB "SELECT value FROM server_settings WHERE key='smtp_from';" 2>/dev/null)
    TO_EMAIL=$(sqlite3 $DB "SELECT value FROM server_settings WHERE key='operator_email';" 2>/dev/null)

    if [ -z "$SMTP_HOST" ] || [ -z "$TO_EMAIL" ]; then
        log "⚠️ SMTP не настроен, email не отправлен"
        return
    fi

    python3 -c "
import smtplib, ssl
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

msg = MIMEMultipart()
msg['From'] = '${SMTP_FROM}'
msg['To'] = '${TO_EMAIL}'
msg['Subject'] = '${subject}'
msg.attach(MIMEText('${body}', 'plain', 'utf-8'))

try:
    ctx = ssl.create_default_context()
    with smtplib.SMTP_SSL('${SMTP_HOST}', int('${SMTP_PORT}'), context=ctx) as s:
        s.login('${SMTP_USER}', '${SMTP_PASS}')
        s.send_message(msg)
    print('email sent')
except Exception as e:
    print(f'email error: {e}')
" 2>/dev/null && log "📧 Email отправлен: $subject" || log "⚠️ Ошибка отправки email"
}

check_service() {
    local name=$1
    local url=$2

    # 1. Если сервис не активен — сразу рестартим (без HTTP-проверки)
    if ! systemctl is-active --quiet "$name"; then
        log "⚠️ $name не активен, перезапускаем..."
        systemctl restart "$name"
        sleep 10
        if systemctl is-active --quiet "$name"; then
            log "✅ $name запущен"
            send_email "[ВОССТАНОВЛЕН] $name" "Сервис $name был перезапущен и успешно запущен.\n\nВремя: $(date)\nСервер: $(hostname)"
        else
            log "❌ $name не запустился"
            send_email "[КРИТИЧНО] $name не запускается" "Сервис $name не запустился.\n\nВремя: $(date)\nСервер: $(hostname)"
        fi
        return
    fi

    # 2. Сервис активен — проверяем HTTP, но не рестартим, если он просто медленный
    HTTP_CODE=$(curl -s -o /dev/null -w "%{http_code}" --max-time 30 "$url" 2>/dev/null)
    if [ "$HTTP_CODE" = "200" ] || [ "$HTTP_CODE" = "302" ]; then
        return 0
    fi

    # 3. HTTP не 200, но сервис активен — НЕ рестартим, а только логируем
    log "⚠️ $name активен, но $url вернул HTTP $HTTP_CODE (рестарт не требуется)"
}

# License Server
check_service "license-server" "http://127.0.0.1:5001/health"

# SchoolPlan инстансы
for inst_dir in /opt/schoolplan/*/; do
    name=$(basename $inst_dir)
    svc="schoolplan-$name"
    if systemctl is-enabled --quiet $svc 2>/dev/null; then
        PORT=$(grep -o 'bind 0.0.0.0:[0-9]*' /etc/systemd/system/$svc.service 2>/dev/null | grep -o '[0-9]*$')
        if [ -n "$PORT" ]; then
            check_service "$svc" "http://127.0.0.1:$PORT/login"
        fi
    fi
done
