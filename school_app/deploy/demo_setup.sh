#!/bin/bash
# Превращает облачный инстанс в демо-витрину (нужна версия 3.2.96+). Запуск от root:
#   bash deploy/demo_setup.sh /opt/schoolplan/demo           — проверка: построить демо-базу и проверить, ничего не меняя
#   bash deploy/demo_setup.sh /opt/schoolplan/demo --apply   — включить демо-режим, заменить данные, сброс каждый час
# Что делает --apply: копия текущей базы → DEMO_MODE=true в .env → демо-данные → перезапуск →
# таймер up360-demo-reset-<имя>.timer (каждый час в :00 данные возвращаются к исходным).
set -euo pipefail
BASE=${1:?укажите папку инстанса, например /opt/schoolplan/demo}; BASE=${BASE%/}; MODE=${2:-check}
[ "$(id -u)" = 0 ] || { echo "запустите от root"; exit 1; }
[ -f "$BASE/deploy/demo_reset.py" ] && [ -f "$BASE/utils/demo.py" ] || { echo "СТОП: в $BASE нет демо-режима — сначала обновите инстанс до 3.2.96"; exit 1; }
PY=""; for c in "$BASE/venv/bin/python" "$BASE/.venv/bin/python"; do [ -x "$c" ] && PY=$c && break; done
UNIT=$(grep -lE "^WorkingDirectory=$BASE/?\s*$" /etc/systemd/system/*.service 2>/dev/null | grep -v demo-reset | head -1 | xargs -r basename)
[ -n "$PY" ] && [ -n "$UNIT" ] || { echo "СТОП: не найден venv или systemd-юнит инстанса $BASE"; exit 1; }
SVC_USER=$(systemctl show -p User --value "$UNIT"); SVC_USER=${SVC_USER:-root}
NAME=$(basename "$BASE"); TIMER="up360-demo-reset-$NAME"
DB=$(grep -oP '^DATABASE_URL=sqlite:///\K.*' "$BASE/.env" 2>/dev/null || echo "$BASE/instance/school.db")
DB="/${DB#"${DB%%[!/]*}"}"     # //opt/... → /opt/...
echo "Инстанс: $BASE | юнит: $UNIT | пользователь: $SVC_USER | база: $DB"
# Запуск от пользователя сервиса с переменными из .env (сам .env этому пользователю может быть не виден)
run_as() { systemd-run --quiet --wait --pipe --collect --uid="$SVC_USER" -p WorkingDirectory="$BASE" \
             -p EnvironmentFile="$BASE/.env" "$@"; }

echo "── 1. Пробная сборка демо-базы (рабочая не меняется)"
run_as -E DEMO_MODE=true "$PY" -I "$BASE/deploy/demo_reset.py" --check

[ "$MODE" = "--apply" ] || { echo; echo "Проверка пройдена. Включить демо: bash $0 $BASE --apply"; exit 0; }

echo "── 2. Копия текущей базы"
mkdir -p "$BASE/instance/backups"; chown "$SVC_USER": "$BASE/instance/backups" 2>/dev/null || true
BK="$BASE/instance/backups/school_pre_demo_$(date +%Y%m%d_%H%M%S).db"
"$PY" -I -c "import sqlite3,sys; s,t=sqlite3.connect(sys.argv[1]),sqlite3.connect(sys.argv[2]); s.backup(t); t.close(); s.close()" "$DB" "$BK"
chmod 600 "$BK"; echo "$BK"

echo "── 3. Демо-режим в .env"
if grep -q '^DEMO_MODE=' "$BASE/.env"; then sed -i 's/^DEMO_MODE=.*/DEMO_MODE=true/' "$BASE/.env"; else echo 'DEMO_MODE=true' >> "$BASE/.env"; fi
grep '^DEMO_MODE=' "$BASE/.env"

echo "── 4. Демо-данные"
run_as "$PY" -I "$BASE/deploy/demo_reset.py"

echo "── 5. Перезапуск"
systemctl restart "$UNIT"; sleep 4; systemctl is-active "$UNIT"

echo "── 6. Сброс каждый час"
cat > "/etc/systemd/system/$TIMER.service" <<UNITEOF
[Unit]
Description=Учебный План 360°: сброс демо-данных ($NAME)

[Service]
Type=oneshot
User=$SVC_USER
WorkingDirectory=$BASE
EnvironmentFile=$BASE/.env
ExecStart=$PY -I $BASE/deploy/demo_reset.py
Nice=10
TimeoutStartSec=600
UNITEOF
cat > "/etc/systemd/system/$TIMER.timer" <<UNITEOF
[Unit]
Description=Сброс демо-данных каждый час ($NAME)

[Timer]
OnCalendar=hourly
Persistent=true

[Install]
WantedBy=timers.target
UNITEOF
systemctl daemon-reload
systemctl enable --now "$TIMER.timer"
systemctl list-timers "$TIMER.timer" --no-pager | head -3
echo
echo "Готово. Демо: страница входа показывает учебные входы; данные сбрасываются каждый час."
echo "Журнал сброса: journalctl -u $TIMER.service --since today"
echo "Копия прежней базы: $BK"
