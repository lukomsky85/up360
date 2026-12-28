#!/bin/bash
# Установка Учебного Плана 360° на свой сервер (Ubuntu 22.04 / 24.04, Debian 12).
#
#   sudo bash install.sh --key КЛЮЧ_ЛИЦЕНЗИИ [--type spo|vuz] [--domain college.ru]
#
# Параметры:
#   --key KEY        ключ лицензии из личного кабинета up-360.ru (нужен для обновлений)
#   --type spo|vuz   тип учебного заведения: spo — колледж/техникум, vuz — вуз
#   --domain NAME    домен сайта (без него сайт открывается по IP сервера)
#   --port N         внутренний порт приложения (по умолчанию 8360)
#   --no-nginx       не настраивать nginx (если веб-сервер уже есть)
#   --ls-url URL     сервер лицензий (по умолчанию https://up-360.ru)
#   --prefix DIR     папка установки (по умолчанию /opt/up360)
#   --service NAME   имя сервиса (по умолчанию up360)
#   --smtp-server H  почта для писем системы: SMTP-сервер (например smtp.yandex.ru)
#   --smtp-port N    порт SMTP (по умолчанию 465)
#   --smtp-user ADDR логин почты (адрес целиком); пароль — в переменной UP360_SMTP_PASSWORD
#   --no-smtp        не спрашивать про почту (настроить позже в админке)
#
# После установки обновления ставятся из админки сайта или командой: sudo up360-update apply
set -euo pipefail
umask 022

KEY=""; TYPE=""; DOMAIN=""; PORT=8360; NGINX=1; LS_URL="https://up-360.ru"
PREFIX=/opt/up360; SERVICE=up360
SMTP_SERVER=""; SMTP_PORT=465; SMTP_USER=""; SMTP_PASS="${UP360_SMTP_PASSWORD:-}"; SMTP_ASK=1
while [ $# -gt 0 ]; do
  case "$1" in
    --key) KEY="$2"; shift 2;;
    --type) TYPE="$2"; shift 2;;
    --domain) DOMAIN="$2"; shift 2;;
    --port) PORT="$2"; shift 2;;
    --no-nginx) NGINX=0; shift;;
    --ls-url) LS_URL="${2%/}"; shift 2;;
    --prefix) PREFIX="${2%/}"; shift 2;;
    --service) SERVICE="$2"; shift 2;;
    --smtp-server) SMTP_SERVER="$2"; shift 2;;
    --smtp-port) SMTP_PORT="$2"; shift 2;;
    --smtp-user) SMTP_USER="$2"; shift 2;;
    --no-smtp) SMTP_ASK=0; shift;;
    -h|--help) sed -n 2,21p "$0"; exit 0;;
    *) echo "Неизвестный параметр: $1 (справка: bash install.sh --help)"; exit 1;;
  esac
done
USER_NAME="$SERVICE"
SRC="$(cd "$(dirname "$0")" && pwd)"
say(){ echo; echo "── $*"; }
die(){ echo; echo "ОШИБКА: $*"; exit 1; }

# ── 1. Проверки ─────────────────────────────────────────────────────────────
[ "$(id -u)" = 0 ] || die "запустите от root: sudo bash install.sh ..."
[ -f "$SRC/app.py" ] && [ -f "$SRC/version.py" ] && [ -f "$SRC/deploy/up360_update.py" ] \
  || die "запускайте install.sh из распакованного архива (рядом должны быть app.py и папка deploy)"
VERSION=$(grep -oP '^VERSION\s*=\s*["\x27]\K[0-9.]+' "$SRC/version.py")
[ -n "$VERSION" ] || die "не удалось прочитать версию из version.py"
[ -e "$PREFIX/current" ] && die "система уже установлена в $PREFIX. Для обновления: sudo up360-update apply"
[[ "$PORT" =~ ^[0-9]+$ ]] || die "--port должен быть числом"
[[ "$SERVICE" =~ ^[a-z][a-z0-9-]{1,30}$ ]] || die "--service: латинские буквы, цифры и дефис"
if [ -n "$DOMAIN" ] && ! [[ "$DOMAIN" =~ ^[A-Za-z0-9.-]+$ ]]; then die "--domain: только домен, без http:// и пути"; fi
if [ -z "$TYPE" ]; then
  if [ -t 0 ]; then
    echo "Тип учебного заведения: 1 — колледж/техникум (СПО), 2 — вуз"
    read -r -p "Введите 1 или 2: " a; case "$a" in 1) TYPE=spo;; 2) TYPE=vuz;; *) die "нужно 1 или 2";; esac
  else die "укажите --type spo или --type vuz"; fi
fi
case "$TYPE" in spo|vuz) ;; *) die "--type: spo или vuz";; esac
if [ -n "$KEY" ] && ! [[ "$KEY" =~ ^[A-Za-z0-9_-]{16,128}$ ]]; then die "ключ лицензии выглядит неправильно"; fi
# Почта: письма со входом, подтверждение email, уведомления. Без неё система работает, но писем не шлёт.
if [ -z "$SMTP_SERVER" ] && [ $SMTP_ASK = 1 ] && [ -t 0 ]; then
  echo
  echo "Почта для писем системы (вход для новых пользователей, подтверждение email, уведомления)."
  echo "Нужны SMTP-сервер, адрес почты и пароль приложения. Можно пропустить и настроить позже в админке."
  read -r -p "Настроить почту сейчас? [y/N]: " a
  if [[ "$a" =~ ^[YyДд] ]]; then
    read -r -p "SMTP-сервер [smtp.yandex.ru]: " SMTP_SERVER; SMTP_SERVER=${SMTP_SERVER:-smtp.yandex.ru}
    read -r -p "Порт [465]: " a; SMTP_PORT=${a:-465}
    read -r -p "Логин (адрес почты целиком): " SMTP_USER
    read -r -s -p "Пароль приложения (не показывается): " SMTP_PASS; echo
  fi
fi
if [ -n "$SMTP_SERVER" ]; then
  [[ "$SMTP_SERVER" =~ ^[A-Za-z0-9.-]+$ ]] || die "SMTP-сервер: только имя, например smtp.yandex.ru"
  [[ "$SMTP_PORT" =~ ^[0-9]+$ ]] || die "порт SMTP должен быть числом"
  [[ "$SMTP_USER" == *@* ]] || die "логин почты — адрес целиком, например college@yandex.ru"
  [ -n "$SMTP_PASS" ] || die "не указан пароль почты (для --smtp-server задайте переменную UP360_SMTP_PASSWORD)"
fi
ss -ltn 2>/dev/null | grep -q "127.0.0.1:$PORT \|0.0.0.0:$PORT \|\*:$PORT " && die "порт $PORT занят — укажите другой: --port 8361"

say "Учебный План 360° версии $VERSION → $PREFIX (сервис $SERVICE, порт $PORT)"

# ── 2. Пакеты системы ───────────────────────────────────────────────────────
need=""
command -v python3 >/dev/null || need="$need python3"
python3 -c 'import ensurepip, venv' 2>/dev/null || need="$need python3-venv"
command -v sqlite3 >/dev/null || need="$need sqlite3"
[ $NGINX = 1 ] && ! command -v nginx >/dev/null && need="$need nginx"
if [ -n "$need" ]; then
  say "Устанавливаю пакеты:$need"
  command -v apt-get >/dev/null || die "нужны пакеты:$need — установите их и запустите снова"
  apt-get update -q && DEBIAN_FRONTEND=noninteractive apt-get install -y -q $need
  # python3-venv в Ubuntu привязан к версии: python3.12-venv и т.п.
  python3 -c 'import ensurepip' 2>/dev/null || \
    DEBIAN_FRONTEND=noninteractive apt-get install -y -q "python3.$(python3 -c 'import sys;print(sys.version_info[1])')-venv"
fi
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' \
  || die "нужен Python 3.10 или новее, сейчас $(python3 --version). Ubuntu 22.04+ подходит."

# ── 3. Пользователь и папки ─────────────────────────────────────────────────
say "Пользователь $USER_NAME и папки"
id "$USER_NAME" >/dev/null 2>&1 || useradd --system --home-dir "$PREFIX" --no-create-home --shell /usr/sbin/nologin "$USER_NAME"
REL="$PREFIX/releases/$VERSION"
SH="$PREFIX/shared"
install -d -m 755 -o root -g root "$PREFIX" "$PREFIX/releases" "$PREFIX/bin" "$SH" "$SH/update" "$SH/www"
install -d -m 700 -o root -g root "$PREFIX/backups"
install -d -m 750 -o "$USER_NAME" -g "$USER_NAME" "$SH/instance" "$SH/logs"
install -d -m 755 -o "$USER_NAME" -g "$USER_NAME" "$SH/org-assets" "$SH/static-uploads"
install -d -m 770 -o "$USER_NAME" -g root "$SH/update/inbox"
install -d -m 755 -o root -g root "$SH/update/logs"

# ── 4. Код версии ───────────────────────────────────────────────────────────
say "Копирую код версии $VERSION"
rm -rf "$REL"; mkdir -p "$REL"
tar -C "$SRC" --exclude=./instance --exclude=./.env --exclude=./logs --exclude=./venv --exclude=./.venv \
    --exclude='__pycache__' --exclude='*.pyc' --exclude='./*.log' --exclude=./wheels \
    --exclude=./static/org-assets --exclude=./static/uploads -cf - . | tar -C "$REL" -xf -
[ -d "$SRC/wheels" ] && cp -a "$SRC/wheels" "$REL/wheels"
chown -R root:root "$REL"
find "$REL" -type d -exec chmod 755 {} +
find "$REL" -type f -exec chmod 644 {} +
find "$REL" -type f -name '*.sh' -exec chmod 755 {} +
for n in instance .env logs; do rm -rf "$REL/$n"; ln -s "$SH/$n" "$REL/$n"; done
rm -rf "$REL/static/org-assets" "$REL/static/uploads"
ln -s "$SH/org-assets" "$REL/static/org-assets"; ln -s "$SH/static-uploads" "$REL/static/uploads"

# ── 5. Окружение Python ─────────────────────────────────────────────────────
say "Окружение Python и зависимости (1–3 минуты)"
python3 -m venv "$REL/.venv"
PIP=("$REL/.venv/bin/python" -m pip install -q --disable-pip-version-check)
if [ -d "$REL/wheels" ]; then PIP+=(--no-index --find-links "$REL/wheels"); fi
"${PIP[@]}" -r "$REL/requirements.txt" gunicorn \
  || die "не удалось установить зависимости. Нужен доступ к pypi.org (или архив со встроенными пакетами)"
"$REL/.venv/bin/python" -c 'import flask, gunicorn, cryptography' || die "зависимости установились не полностью"

# ── 6. Настройки ────────────────────────────────────────────────────────────
say "Настройки (.env)"
SECRET=$(python3 -c 'import secrets;print(secrets.token_hex(32))')
ADMIN_PASS=$(python3 -c 'import secrets,string;a=string.ascii_letters+string.digits;print("".join(secrets.choice(a) for _ in range(14)))')
COOKIE_SECURE=false
cat > "$SH/.env" <<ENV
# Учебный План 360° — настройки установки. Создано install.sh $(date '+%Y-%m-%d %H:%M')
SECRET_KEY=$SECRET
FLASK_ENV=production
DEBUG=False
TRUSTED_PROXY=1
SESSION_COOKIE_SECURE=$COOKIE_SECURE
DATABASE_URL=sqlite:///$SH/instance/school.db
INSTANCE_DIR=$SH/instance
PORT=$PORT
UP360_HOME=$PREFIX
REMOTE_FEEDBACK_ENABLED=true
REMOTE_FEEDBACK_API_URL=$LS_URL/api/v1
REMOTE_FEEDBACK_API_KEY=$KEY
ENV
chown root:"$USER_NAME" "$SH/.env"; chmod 640 "$SH/.env"

cat > "$PREFIX/up360.json" <<CONF
{"service": "$SERVICE", "user": "$USER_NAME", "port": $PORT, "health_path": "/login", "ls_url": "$LS_URL", "version_installed": "$VERSION"}
CONF
chmod 644 "$PREFIX/up360.json"

# ── 7. База данных ──────────────────────────────────────────────────────────
say "Создаю базу данных"
SETTINGS=$(SMTP_PASS="$SMTP_PASS" python3 - "$TYPE" "$LS_URL" "$KEY" "$SMTP_SERVER" "$SMTP_PORT" "$SMTP_USER" <<'PY'
import json, os, sys
t, ls, key, srv, port, user = sys.argv[1:7]
d = {'institution_type': t, 'remote_feedback_api_url': ls + '/api/v1',
     'remote_feedback_api_key': key, 'remote_feedback_enabled': 'true'}
if srv:
    d.update(smtp_enabled='true', smtp_server=srv, smtp_port=port, smtp_use_tls='true',
             smtp_username=user, smtp_password=os.environ['SMTP_PASS'], smtp_sender_name='Учебный План 360°')
print(json.dumps(d))
PY
)
( cd "$REL" && runuser -u "$USER_NAME" -- env -i PATH=/usr/bin:/bin LANG=C.UTF-8 HOME="$PREFIX" \
    UP360_ENV_FILE="$SH/.env" UP360_INIT=1 UP360_ADMIN_PASSWORD="$ADMIN_PASS" UP360_SETTINGS="$SETTINGS" \
    "$REL/.venv/bin/python" deploy/migrate_check.py ) > "$SH/update/logs/install.log" 2>&1 \
  || { tail -20 "$SH/update/logs/install.log"; die "база не создана, подробности: $SH/update/logs/install.log"; }
grep -q UP360_OK "$SH/update/logs/install.log" || die "проверка базы не прошла: $SH/update/logs/install.log"
chmod 600 "$SH/instance/school.db" 2>/dev/null || true

ln -sfn "$REL" "$PREFIX/current"

MAIL_STATE="не настроена — письма не отправляются. Настройки → Email / SMTP"
if [ -n "$SMTP_SERVER" ]; then
  say "Проверяю вход в почту $SMTP_USER на $SMTP_SERVER:$SMTP_PORT"
  if MAIL_ERR=$(SMTP_PASS="$SMTP_PASS" timeout 40 python3 - "$SMTP_SERVER" "$SMTP_PORT" "$SMTP_USER" <<'PY' 2>&1
import os, smtplib, sys
h, p, u = sys.argv[1], int(sys.argv[2]), sys.argv[3]
try:
    s = smtplib.SMTP_SSL(h, p, timeout=20) if p == 465 else smtplib.SMTP(h, p, timeout=20)
    if p != 465:
        s.starttls()
    s.login(u, os.environ['SMTP_PASS']); s.quit()
except smtplib.SMTPAuthenticationError:
    sys.exit('логин или пароль не подходят (для Яндекса и Mail.ru нужен пароль приложения)')
except Exception as e:
    sys.exit(f'{type(e).__name__}: {e}')
PY
  ); then
    echo "Вход в почту: OK"; MAIL_STATE="настроена ($SMTP_USER). Проверка письмом: Настройки → Email / SMTP"
  else
    echo "Вход в почту не удался: $MAIL_ERR"
    MAIL_STATE="настройки сохранены, но вход не удался ($MAIL_ERR). Исправьте: Настройки → Email / SMTP"
  fi
fi
unset SMTP_PASS

# ── 8. Сервисы ──────────────────────────────────────────────────────────────
say "Сервисы systemd"
cat > "/etc/systemd/system/$SERVICE.service" <<UNIT
[Unit]
Description=Учебный План 360°
After=network.target

[Service]
Type=simple
User=$USER_NAME
Group=$USER_NAME
WorkingDirectory=$PREFIX/current
EnvironmentFile=$SH/.env
ExecStart=$PREFIX/current/.venv/bin/python -m gunicorn --workers 2 --bind 127.0.0.1:$PORT --timeout 120 \\
    --access-logfile $SH/logs/access.log --error-logfile $SH/logs/error.log "app:create_app()"
Restart=always
RestartSec=5
UMask=0027
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
ReadWritePaths=$SH/instance $SH/logs $SH/update/inbox $SH/org-assets $SH/static-uploads
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
LockPersonality=yes

[Install]
WantedBy=multi-user.target
UNIT

cat > "$PREFIX/bin/up360-update" <<'WRAP'
#!/bin/sh
# Обновление Учебного Плана 360°: sudo up360-update help
WRAP
cat >> "$PREFIX/bin/up360-update" <<WRAP
export UP360_HOME=$PREFIX
exec $PREFIX/current/.venv/bin/python -I $PREFIX/current/deploy/up360_update.py "\$@"
WRAP
chmod 755 "$PREFIX/bin/up360-update"
[ "$SERVICE" = up360 ] && ln -sfn "$PREFIX/bin/up360-update" /usr/local/bin/up360-update

# Новый пароль из консоли, если администратор не может войти: sudo up360-password admin
cat > "$PREFIX/bin/up360-password" <<WRAP
#!/bin/sh
cd $PREFIX/current && exec runuser -u $USER_NAME -- env UP360_ENV_FILE=$SH/.env \
  $PREFIX/current/.venv/bin/python -I $PREFIX/current/deploy/reset_password.py "\$@"
WRAP
chmod 755 "$PREFIX/bin/up360-password"
[ "$SERVICE" = up360 ] && ln -sfn "$PREFIX/bin/up360-password" /usr/local/bin/up360-password

cat > "/etc/systemd/system/$SERVICE-update.service" <<UNIT
[Unit]
Description=Учебный План 360° — установка обновления по заявке из админки

[Service]
Type=oneshot
ExecStart=$PREFIX/bin/up360-update from-request
TimeoutStartSec=1800
UNIT
cat > "/etc/systemd/system/$SERVICE-update.path" <<UNIT
[Unit]
Description=Учебный План 360° — заявки на обновление

[Path]
PathExists=$SH/update/inbox/request.json
Unit=$SERVICE-update.service

[Install]
WantedBy=multi-user.target
UNIT
cat > "/etc/systemd/system/$SERVICE-update-auto.service" <<UNIT
[Unit]
Description=Учебный План 360° — ночное автообновление (если включено в админке)

[Service]
Type=oneshot
ExecStart=$PREFIX/bin/up360-update apply --auto
TimeoutStartSec=1800
UNIT
cat > "/etc/systemd/system/$SERVICE-update-auto.timer" <<UNIT
[Unit]
Description=Учебный План 360° — проверка обновлений ночью

[Timer]
OnCalendar=*-*-* 03:30
RandomizedDelaySec=45min
Persistent=true

[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable --now "$SERVICE.service" "$SERVICE-update.path" "$SERVICE-update-auto.timer" >/dev/null

ok=0
for i in $(seq 1 30); do
  sleep 2
  code=$(curl -s -o /dev/null -m 5 -w '%{http_code}' "http://127.0.0.1:$PORT/login" || true)
  [ "$code" = 200 ] && { ok=1; break; }
done
[ $ok = 1 ] || { journalctl -u "$SERVICE" -n 30 --no-pager; die "приложение не запустилось — журнал выше"; }

# ── 9. nginx ────────────────────────────────────────────────────────────────
cat > "$SH/www/maintenance.html" <<'HTML'
<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="15"><title>Идёт обновление</title>
<style>body{font-family:system-ui,sans-serif;background:#fbfcfe;color:#15233f;display:grid;place-items:center;min-height:100vh;margin:0;padding:16px;text-align:center}
h1{font-size:1.4rem;margin:0 0 8px}p{color:#5b6b85;margin:0}</style></head>
<body><div><h1>Идёт обновление системы</h1><p>Это займёт пару минут. Страница обновится сама.</p></div></body></html>
HTML
chmod 644 "$SH/www/maintenance.html"
if [ $NGINX = 1 ]; then
  say "nginx"
  if [ -n "$DOMAIN" ]; then LISTEN="listen 80;"; NAME="$DOMAIN"; else LISTEN="listen 80 default_server;"; NAME="_"; fi
  cat > "/etc/nginx/sites-available/$SERVICE.conf" <<NGX
server {
    $LISTEN
    server_name $NAME;
    client_max_body_size 300m;

    location / {
        proxy_pass http://127.0.0.1:$PORT;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_read_timeout 300;
    }
    error_page 502 503 504 /up360_maintenance.html;
    location = /up360_maintenance.html { root $SH/www; try_files /maintenance.html =503; internal; }
}
NGX
  ln -sfn "/etc/nginx/sites-available/$SERVICE.conf" "/etc/nginx/sites-enabled/$SERVICE.conf"
  if [ -z "$DOMAIN" ] && [ -L /etc/nginx/sites-enabled/default ]; then
    rm /etc/nginx/sites-enabled/default
    echo "Стандартная страница nginx отключена (файл /etc/nginx/sites-available/default не тронут)"
  fi
  nginx -t 2>&1 | tail -2
  systemctl reload nginx
fi

# ── 10. Готово ──────────────────────────────────────────────────────────────
ADDR="${DOMAIN:-$(hostname -I 2>/dev/null | awk '{print $1}')}"
echo
echo "════════════════════════════════════════════════════════════"
echo " Учебный План 360° $VERSION установлен"
echo
[ $NGINX = 1 ] && echo " Адрес:   http://$ADDR/" || echo " Приложение: http://127.0.0.1:$PORT/ (настройте свой веб-сервер)"
echo " Логин:   admin"
echo " Пароль:  $ADMIN_PASS        ← запишите, больше он не показывается"
echo
[ -z "$KEY" ] && echo " Ключ лицензии не указан: обновления не будут приходить. Укажите его в"
[ -z "$KEY" ] && echo " Настройки → Сервер обращений (ключ — в личном кабинете up-360.ru)."
[ -n "$DOMAIN" ] && echo " HTTPS: sudo apt install certbot python3-certbot-nginx && sudo certbot --nginx -d $DOMAIN" \
                 && echo "        затем в $SH/.env поставьте SESSION_COOKIE_SECURE=true и: sudo systemctl restart $SERVICE"
echo " Почта:   $MAIL_STATE"
echo " Обновления: Администрирование → Обновления, или sudo up360-update apply"
echo " Забыли пароль администратора: sudo up360-password admin"
echo " Данные:  $SH/instance   Копии базы перед обновлениями: $PREFIX/backups"
echo "════════════════════════════════════════════════════════════"
