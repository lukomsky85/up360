#!/bin/bash
# Перевод школы с root на отдельного пользователя. Использование: school_unroot.sh <поддомен> <порт>
# При неудаче автоматически возвращает прежний unit-файл.
set -euo pipefail
S="$1"; PORT="$2"
ROOT="${DEPLOY_ROOT:-/opt/schoolplan}"; D="$ROOT/$S"
UNIT="${UNIT_DIR:-/etc/systemd/system}/schoolplan-$S.service"
U="sp-${S:0:28}"                                   # имя пользователя ≤ 32 символов
BAK="${BAK_DIR:-/root/unit_bak}"; TS=$(date +%Y%m%d_%H%M%S)

[ -d "$D/instance" ] || { echo "❌ нет $D/instance"; exit 1; }
[ -f "$UNIT" ]       || { echo "❌ нет $UNIT"; exit 1; }

if ! id "$U" >/dev/null 2>&1; then
  useradd --system --no-create-home --home-dir "$D/instance" --shell /usr/sbin/nologin "$U"
  echo "👤 создан пользователь $U"
else
  echo "👤 пользователь $U уже есть"
fi

mkdir -p "$BAK"; cp -a "$UNIT" "$BAK/schoolplan-$S.service.$TS"
python3 - "$UNIT" "$U" "$D" << 'PY'
import sys, re
unit, u, d = sys.argv[1:4]
s = open(unit, encoding='utf-8').read()
s = re.sub(r'\n# --- sp-hardening ---.*?# --- /sp-hardening ---\n', '\n', s, flags=re.S)
s = re.sub(r'(?m)^(User|Group)=.*\n', '', s)
rw = f'{d}/instance {d}/logs {d}/static/org-assets {d}/static/uploads'
block = f"""
# --- sp-hardening ---
User={u}
Group={u}
UMask=0027
Environment=HOME={d}/instance
Environment=PYTHONDONTWRITEBYTECODE=1
ExecStartPre=-+/bin/mkdir -p {d}/logs {d}/static/org-assets
ExecStartPre=-+/bin/chown -R {u}:{u} {rw}
ExecStartPre=-+/bin/chmod 0750 {d}/instance {d}/logs
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
ReadWritePaths=-{d}/instance -{d}/logs -{d}/static/org-assets -{d}/static/uploads
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
TimeoutStopSec=30
# --- /sp-hardening ---
"""
assert s.count('[Service]\n') == 1, 'в unit нет [Service]'
s = s.replace('[Service]\n', '[Service]' + block, 1)
open(unit, 'w', encoding='utf-8').write(s)
PY
echo "📝 unit обновлён (бэкап: $BAK/schoolplan-$S.service.$TS)"

chown root:root "$D/.env"; chmod 600 "$D/.env"

systemctl daemon-reload
systemctl restart "schoolplan-$S" || true
OK=""
for i in $(seq 1 12); do
  sleep 5
  if [ "$(systemctl is-active "schoolplan-$S")" = active ] && \
     [ "$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/login")" = 200 ]; then OK=1; break; fi
done

if [ -z "$OK" ]; then
  echo "❌ школа не поднялась — ОТКАТ"
  journalctl -u "schoolplan-$S" -n 25 --no-pager | tail -25
  cp -a "$BAK/schoolplan-$S.service.$TS" "$UNIT"; systemctl daemon-reload; systemctl restart "schoolplan-$S"
  sleep 5; echo "после отката: $(systemctl is-active "schoolplan-$S")"
  exit 1
fi

PID=$(systemctl show -p MainPID --value "schoolplan-$S")
echo "✅ $S работает от пользователя: $(ps -o user= -p "$PID")"
echo "   права: $(stat -c '%U:%G %a' "$D/instance") instance | $(stat -c '%U:%G %a' "$D/.env") .env"
