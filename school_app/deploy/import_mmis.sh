#!/bin/bash
# Перенос данных из ММИС в облачный инстанс (нужна версия 3.4.0+). Запуск от root:
#   bash deploy/import_mmis.sh /opt/schoolplan/<инстанс> /root/mmis_export_<дата>.zip            — пробный прогон с отчётом
#   bash deploy/import_mmis.sh /opt/schoolplan/<инстанс> /root/mmis_export_<дата>.zip --apply    — перенос
#   добавьте --scope current, чтобы перенести только обучающихся (по умолчанию — все, с историей)
# При --apply сервис на время переноса останавливается, рабочая база копируется в instance/backups/school_pre_mmis_*.db.
set -euo pipefail
BASE=${1:?укажите папку инстанса}; BASE=${BASE%/}; ZIP=${2:?укажите архив выгрузки из ММИС}; shift 2
ARGS=("$@"); APPLY=0; for x in "${ARGS[@]}"; do [ "$x" = "--apply" ] && APPLY=1; done
[ "$(id -u)" = 0 ] || { echo "запустите от root"; exit 1; }
[ -f "$ZIP" ] || { echo "СТОП: нет файла $ZIP"; exit 1; }
[ -f "$BASE/deploy/import_mmis.py" ] && grep -q "class StudentMovement" "$BASE/models.py" \
  || { echo "СТОП: в $BASE нет переноса из ММИС — сначала обновите инстанс до 3.4.0 и поставьте пакет переноса"; exit 1; }
PY=""; for c in "$BASE/venv/bin/python" "$BASE/.venv/bin/python"; do [ -x "$c" ] && PY=$c && break; done
UNIT=$(grep -lE "^WorkingDirectory=$BASE/?\s*$" /etc/systemd/system/*.service 2>/dev/null | grep -v demo-reset | head -1 | xargs -r basename)
[ -n "$PY" ] && [ -n "$UNIT" ] || { echo "СТОП: не найден venv или systemd-юнит инстанса $BASE"; exit 1; }
SVC_USER=$(systemctl show -p User --value "$UNIT"); SVC_USER=${SVC_USER:-root}
echo "Инстанс: $BASE | юнит: $UNIT | пользователь: $SVC_USER | выгрузка: $ZIP"

TMPZ="$BASE/instance/.mmis_export.zip"
install -m 600 -o "$SVC_USER" "$ZIP" "$TMPZ"
mkdir -p "$BASE/instance/backups"; chown "$SVC_USER": "$BASE/instance/backups" 2>/dev/null || true
STOPPED=0
cleanup() { rm -f "$TMPZ"; if [ "$STOPPED" = 1 ]; then systemctl start "$UNIT"; fi; }
trap cleanup EXIT
run_as() { systemd-run --quiet --wait --pipe --collect --uid="$SVC_USER" -p WorkingDirectory="$BASE" \
             -p EnvironmentFile="$BASE/.env" -p RuntimeMaxSec=3600 "$@"; }

if [ "$APPLY" = 1 ]; then
  echo "── Останавливаю сервис на время переноса"; systemctl stop "$UNIT"; STOPPED=1
fi
run_as "$PY" -I "$BASE/deploy/import_mmis.py" "$TMPZ" "${ARGS[@]}"
if [ "$APPLY" = 1 ]; then
  systemctl start "$UNIT"; STOPPED=0; sleep 4
  PORT=$(grep -oP -- '--bind [0-9.]+:\K[0-9]+' "/etc/systemd/system/$UNIT" | head -1 || true)
  echo "── Сервис: $(systemctl is-active "$UNIT"), healthz: $(curl -s -m 10 http://127.0.0.1:$PORT/healthz)"
  echo "Откат переноса: остановить сервис и вернуть копию instance/backups/school_pre_mmis_*.db (самую свежую)."
else
  echo; echo "Это был пробный прогон. Перенос: bash $0 $BASE $ZIP --apply ${ARGS[*]}"
fi
