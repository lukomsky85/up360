#!/bin/bash
# Полное восстановление License Server + инстансов SchoolPlan на новом сервере
# Использование: bash restore.sh /path/to/backup.tar.gz
# Время выполнения: ~10-15 минут
set -e
LS_DIR=${LS_BASE_DIR:-/opt/up360/license-server}
BACKUP=$1
if [ -z "$BACKUP" ]; then
    echo "Использование: bash restore.sh /path/to/backup.tar.gz"
    exit 1
fi

echo "=== Восстановление License Server ==="
echo "Бэкап: $BACKUP"

# ── 1. Зависимости ────────────────────────────────────────────────────────────
echo "📦 Установка пакетов..."
apt-get update -q
apt-get install -y python3 python3-venv nginx sqlite3 rsync certbot python3-certbot-nginx wget -q
echo "✅ Пакеты установлены"

# ── 1б. Node Exporter ─────────────────────────────────────────────────────────
if ! systemctl is-active --quiet node_exporter 2>/dev/null; then
    echo "📊 Установка Node Exporter..."
    wget -q https://github.com/prometheus/node_exporter/releases/download/v1.8.1/node_exporter-1.8.1.linux-amd64.tar.gz -O /tmp/node_exporter.tar.gz
    tar -xzf /tmp/node_exporter.tar.gz -C /tmp/
    cp /tmp/node_exporter-1.8.1.linux-amd64/node_exporter /usr/local/bin/
    useradd -r -s /bin/false node_exporter 2>/dev/null || true
    cat > /etc/systemd/system/node_exporter.service << 'EOF'
[Unit]
Description=Node Exporter
After=network.target
[Service]
User=node_exporter
ExecStart=/usr/local/bin/node_exporter
Restart=always
[Install]
WantedBy=multi-user.target
EOF
    systemctl daemon-reload
    systemctl enable node_exporter
    systemctl start node_exporter
    echo "✅ Node Exporter установлен"
fi

# ── 1в. Prometheus ────────────────────────────────────────────────────────────
if ! systemctl is-active --quiet prometheus 2>/dev/null; then
    echo "📊 Установка Prometheus..."
    wget -q https://github.com/prometheus/prometheus/releases/download/v2.53.0/prometheus-2.53.0.linux-amd64.tar.gz -O /tmp/prometheus.tar.gz
    tar -xzf /tmp/prometheus.tar.gz -C /tmp/
    cp /tmp/prometheus-2.53.0.linux-amd64/prometheus /usr/local/bin/
    cp /tmp/prometheus-2.53.0.linux-amd64/promtool /usr/local/bin/
    mkdir -p /etc/prometheus /var/lib/prometheus
    useradd -r -s /bin/false prometheus 2>/dev/null || true
    cat > /etc/prometheus/prometheus.yml << 'EOF'
global:
  scrape_interval: 15s
  evaluation_interval: 15s
scrape_configs:
  - job_name: 'node'
    static_configs:
      - targets: ['localhost:9100']
  - job_name: 'license_server'
    static_configs:
      - targets: ['localhost:5001']
    metrics_path: /metrics
EOF
    chown -R prometheus:prometheus /etc/prometheus /var/lib/prometheus
    cat > /etc/systemd/system/prometheus.service << 'EOF'
[Unit]
Description=Prometheus
After=network.target
[Service]
User=prometheus
ExecStart=/usr/local/bin/prometheus \
  --config.file=/etc/prometheus/prometheus.yml \
  --storage.tsdb.path=/var/lib/prometheus \
  --storage.tsdb.retention.time=30d \
  --web.listen-address=0.0.0.0:9090
Restart=always
[Install]
WantedBy=multi-user.target
EOF
    systemctl daemon-reload
    systemctl enable prometheus
    systemctl start prometheus
    echo "✅ Prometheus установлен"
fi

# ── 1г. Alertmanager ─────────────────────────────────────────────────────────
if ! systemctl is-active --quiet alertmanager 2>/dev/null; then
    echo "📊 Установка Alertmanager..."
    wget -q https://github.com/prometheus/alertmanager/releases/download/v0.27.0/alertmanager-0.27.0.linux-amd64.tar.gz -O /tmp/alertmanager.tar.gz
    tar -xzf /tmp/alertmanager.tar.gz -C /tmp/
    cp /tmp/alertmanager-0.27.0.linux-amd64/alertmanager /usr/local/bin/
    cp /tmp/alertmanager-0.27.0.linux-amd64/amtool /usr/local/bin/
    mkdir -p /etc/alertmanager /var/lib/alertmanager
    useradd -r -s /bin/false alertmanager 2>/dev/null || true
    chown -R alertmanager:alertmanager /etc/alertmanager /var/lib/alertmanager
    cat > /etc/systemd/system/alertmanager.service << 'EOF'
[Unit]
Description=Alertmanager
After=network.target
[Service]
User=alertmanager
ExecStart=/usr/local/bin/alertmanager   --config.file=/etc/alertmanager/alertmanager.yml   --storage.path=/var/lib/alertmanager   --web.listen-address=127.0.0.1:9093   --cluster.listen-address=""
Restart=always
RestartSec=5
[Install]
WantedBy=multi-user.target
EOF
    systemctl daemon-reload
    systemctl enable alertmanager
    echo "✅ Alertmanager установлен (запустится после восстановления конфига)"
fi

# ── 1г. Grafana ───────────────────────────────────────────────────────────────
if ! systemctl is-active --quiet grafana-server 2>/dev/null; then
    echo "📊 Установка Grafana..."
    apt-get install -y libfontconfig1 musl -q 2>/dev/null || apt --fix-broken install -y -q
    wget -q https://dl.grafana.com/oss/release/grafana_11.1.0_amd64.deb -O /tmp/grafana.deb
    dpkg -i /tmp/grafana.deb 2>/dev/null || (apt --fix-broken install -y -q && dpkg -i /tmp/grafana.deb)
    # Настройка Grafana
    sed -i 's/;allow_embedding = false/allow_embedding = true/' /etc/grafana/grafana.ini
    sed -i 's/;enabled = false/enabled = true/' /etc/grafana/grafana.ini
    sed -i 's/;org_name = Main Org./org_name = Main Org./' /etc/grafana/grafana.ini
    sed -i 's/;org_role = Viewer/org_role = Viewer/' /etc/grafana/grafana.ini
    sed -i 's/;data = \/var\/lib\/grafana/data = \/var\/lib\/grafana/' /etc/grafana/grafana.ini
    systemctl enable grafana-server
    systemctl start grafana-server
    echo "✅ Grafana установлена"
fi

# ── 2. Распаковка ─────────────────────────────────────────────────────────────
TMP=/tmp/ls_restore
rm -rf $TMP && mkdir -p $TMP
tar -xf "$BACKUP" -C $TMP
echo "✅ Бэкап распакован"

# ── 3. Пользователь ───────────────────────────────────────────────────────────
useradd -r -s /bin/false licserver 2>/dev/null || true

# ── 4. Код License Server ─────────────────────────────────────────────────────
mkdir -p $LS_DIR
rsync -a --delete $TMP/license_server/ $LS_DIR/
echo "✅ Код LS"

# ── 5. Python venv License Server ────────────────────────────────────────────
python3 -m venv "$LS_DIR/.venv"
"$LS_DIR/.venv/bin/pip" install -r $TMP/ls_requirements.txt -q
echo "✅ Python пакеты LS"

# ── 6. app_source_dir ────────────────────────────────────────────────────────
mkdir -p /opt/school_app_src
rsync -a $TMP/school_app_src/ /opt/school_app_src/
echo "✅ app_source_dir"

# ── 7. systemd ────────────────────────────────────────────────────────────────
cp $TMP/systemd/*.service /etc/systemd/system/ 2>/dev/null || true
systemctl daemon-reload
echo "✅ systemd"

# ── 8. Права License Server ───────────────────────────────────────────────────
[ -f $TMP/school_app_src/crypto_utils.py ] && cp $TMP/school_app_src/crypto_utils.py /opt/school_app_src/
chown -R licserver:licserver $LS_DIR/ 2>/dev/null || true
chmod 600 $LS_DIR/.env 2>/dev/null || true
chmod 600 $LS_DIR/instance/.encryption_key 2>/dev/null || true

# ── 9. Запуск License Server ──────────────────────────────────────────────────
systemctl enable license-server
systemctl start license-server
sleep 3
systemctl is-active license-server && echo "✅ License Server запущен!"

# ── 10. Восстановление инстансов SchoolPlan ───────────────────────────────────
if [ -d "$TMP/instances" ]; then
    echo ""
    echo "🔄 Восстановление инстансов SchoolPlan..."
    RELEASE_JSON=$LS_DIR/release.json
    RELEASE_VER=$(python3 -c "import json; print(json.load(open('$RELEASE_JSON'))['version'])" 2>/dev/null || echo "")
    RELEASE_FILE="$LS_DIR/releases/school_app_v${RELEASE_VER}.tar.gz"

    for sub_dir in $TMP/instances/*/; do
        name=$(basename $sub_dir)
        inst_dir="/opt/schoolplan/$name"
        echo "  📦 Разворачиваем $name..."
        mkdir -p $inst_dir/instance
        [ -f $sub_dir/school.db ] && cp $sub_dir/school.db $inst_dir/instance/
        [ -f $sub_dir/.encryption_key ] && cp $sub_dir/.encryption_key $inst_dir/instance/ && chmod 600 $inst_dir/instance/.encryption_key
        [ -f $sub_dir/.secret_key ] && cp $sub_dir/.secret_key $inst_dir/instance/
        [ -d $sub_dir/uploads ] && rsync -a $sub_dir/uploads/ $inst_dir/instance/uploads/

        python3 -c "
import sqlite3, os
db = '$inst_dir/instance/school.db'
if os.path.exists(db):
    conn = sqlite3.connect(db)
    conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    conn.execute('PRAGMA journal_mode=DELETE')
    conn.commit()
    conn.close()
" 2>/dev/null || true

        if [ -f "$RELEASE_FILE" ]; then
            tar -xzf "$RELEASE_FILE" --exclude='instance' --exclude='*.pyc' \
                --strip-components=1 -C "$inst_dir/" 2>/dev/null || true
            rm -rf $inst_dir/school_app_v3.2.*/ 2>/dev/null || true
        fi

        cp $LS_DIR/crypto_utils.py $inst_dir/ 2>/dev/null || true
        python3 -m venv $inst_dir/venv
        $inst_dir/venv/bin/pip install -r $inst_dir/requirements.txt -q
        $inst_dir/venv/bin/pip install gunicorn cryptography -q

        if [ ! -f $inst_dir/.env ]; then
            SK=$(python3 -c "import secrets; print(secrets.token_hex(32))")
            cat > $inst_dir/.env << EOF
SECRET_KEY=${SK}
FLASK_ENV=production
DEBUG=False
DATABASE_URL=sqlite:////opt/schoolplan/${name}/instance/school.db
EOF
        else
            cp $sub_dir/.env $inst_dir/.env 2>/dev/null || true
            sed -i "s|DATABASE_URL=sqlite:///instance|DATABASE_URL=sqlite:////opt/schoolplan/${name}/instance|g" $inst_dir/.env
        fi

        sqlite3 $inst_dir/instance/school.db \
            "UPDATE system_settings SET value='http://127.0.0.1:5001/api/v1' WHERE key='remote_feedback_api_url';" \
            2>/dev/null || true

        systemctl enable schoolplan-$name 2>/dev/null || true
        systemctl restart schoolplan-$name 2>/dev/null || true
        sleep 2
        if systemctl is-active --quiet schoolplan-$name; then
            echo "  ✅ $name запущен"
        else
            echo "  ⚠️ $name не запустился, проверь логи"
        fi
    done
fi

# ── 11. nginx ─────────────────────────────────────────────────────────────────
rm -f /etc/nginx/sites-enabled/default 2>/dev/null || true
BASE_DOMAIN=$(python3 -c "
import sqlite3
try:
    conn = sqlite3.connect('$LS_DIR/instance/license_server.db')
    row = conn.execute(\"SELECT value FROM server_settings WHERE key='base_domain'\").fetchone()
    print(row[0] if row else 'up-360.ru')
except: print('up-360.ru')
" 2>/dev/null || echo "up-360.ru")

cat > /etc/nginx/sites-enabled/default_catch << EOF
server {
    listen 80 default_server;
    server_name ${BASE_DOMAIN} www.${BASE_DOMAIN};
    client_max_body_size 50m;
    location / {
        proxy_pass http://127.0.0.1:5001;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_read_timeout 120s;
    }
}
EOF

# nginx конфиг для Grafana
cat > /etc/nginx/sites-available/grafana << EOF
server {
    listen 80;
    server_name grafana.${BASE_DOMAIN};
    location / {
        proxy_pass http://127.0.0.1:3000;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
    }
}
EOF
ln -sf /etc/nginx/sites-available/grafana /etc/nginx/sites-enabled/grafana 2>/dev/null || true

nginx -t && systemctl reload nginx
echo "✅ nginx запущен (HTTP)"

# ── 12. Восстановление конфигов Prometheus/Alertmanager ─────────────────────
if [ -f "$TMP/prometheus/prometheus.yml" ]; then
    cp $TMP/prometheus/prometheus.yml /etc/prometheus/prometheus.yml
    chown prometheus:prometheus /etc/prometheus/prometheus.yml
    [ -f "$TMP/prometheus/alerts.yml" ] && cp $TMP/prometheus/alerts.yml /etc/prometheus/alerts.yml
    systemctl restart prometheus 2>/dev/null || true
    echo "✅ Prometheus конфиг восстановлен"
fi
if [ -f "$TMP/alertmanager/alertmanager.yml" ]; then
    cp $TMP/alertmanager/alertmanager.yml /etc/alertmanager/alertmanager.yml
    chown alertmanager:alertmanager /etc/alertmanager/alertmanager.yml
    systemctl start alertmanager 2>/dev/null || true
    echo "✅ Alertmanager конфиг восстановлен"
fi

# ── 12б. Watchdog ─────────────────────────────────────────────────────────────
if [ ! -f /etc/systemd/system/ls-watchdog.timer ]; then
    echo "🔍 Установка watchdog..."
    cat > /etc/systemd/system/ls-watchdog.service << EOF
[Unit]
Description=License Server Watchdog
After=network.target
[Service]
Type=oneshot
ExecStart=$LS_DIR/scripts/watchdog.sh
EOF
    cat > /etc/systemd/system/ls-watchdog.timer << 'EOF'
[Unit]
Description=License Server Watchdog Timer
After=network.target
[Timer]
OnBootSec=2min
OnUnitActiveSec=5min
Persistent=true
[Install]
WantedBy=timers.target
EOF
    systemctl daemon-reload
    systemctl enable ls-watchdog.timer
    systemctl start ls-watchdog.timer
    echo "✅ Watchdog установлен"
fi

# ── 12в. Восстановление БД Grafana ───────────────────────────────────────────
if [ -f "$TMP/grafana/grafana.db" ]; then
    echo "📊 Восстановление Grafana БД..."
    systemctl stop grafana-server 2>/dev/null || true
    cp $TMP/grafana/grafana.db /var/lib/grafana/grafana.db
    chown grafana:grafana /var/lib/grafana/grafana.db 2>/dev/null || true
    systemctl start grafana-server
    sleep 3
    systemctl is-active --quiet grafana-server && echo "✅ Grafana БД восстановлена" || echo "⚠️ Grafana не запустилась"
else
    # Новая установка — настраиваем datasource и дашборды
    echo "📊 Настройка Grafana datasource и дашбордов..."
    sleep 5  # ждём запуска Grafana
    
    # Добавляем Prometheus datasource
    DS_RESULT=$(curl -s -X POST 'http://127.0.0.1:3000/api/datasources' \
      -u 'admin:admin' \
      -H 'Content-Type: application/json' \
      -d '{"name":"Prometheus","type":"prometheus","url":"http://localhost:9090","access":"proxy","isDefault":true}' 2>/dev/null)
    DS_UID=$(echo $DS_RESULT | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('datasource',{}).get('uid',''))" 2>/dev/null || echo "")
    echo "✅ Prometheus datasource добавлен (uid: $DS_UID)"

    # Импортируем Node Exporter Full дашборд
    curl -s 'https://grafana.com/api/dashboards/1860/revisions/37/download' -o /tmp/node_exporter_db.json 2>/dev/null
    if [ -f /tmp/node_exporter_db.json ]; then
        python3 << PYEOF
import json, subprocess
with open('/tmp/node_exporter_db.json') as f:
    db = json.load(f)
db['id'] = None
payload = {"dashboard": db, "overwrite": True,
           "inputs": [{"name": "DS_PROMETHEUS", "type": "datasource", "pluginId": "prometheus", "value": "$DS_UID"}],
           "folderId": 0}
with open('/tmp/ne_payload.json', 'w') as f:
    json.dump(payload, f)
print("✅ Node Exporter payload готов")
PYEOF
        curl -s -X POST 'http://127.0.0.1:3000/api/dashboards/import' \
          -u 'admin:admin' \
          -H 'Content-Type: application/json' \
          --data-binary @/tmp/ne_payload.json > /dev/null 2>&1
        echo "✅ Node Exporter дашборд импортирован"
    fi
fi

# ── Финальные инструкции ──────────────────────────────────────────────────────
SERVER_IP=$(curl -s https://ifconfig.me 2>/dev/null || echo "???")
ADMIN_EMAIL="admin@${BASE_DOMAIN}"

echo ""
echo "=================================================="
echo "✅ Восстановление завершено!"
echo ""
echo "Сервер: $SERVER_IP"
echo ""
echo "После переключения DNS выполни:"
echo ""
echo "  1. SSL для основного домена:"
echo "     certbot --nginx -d ${BASE_DOMAIN} -d www.${BASE_DOMAIN} --non-interactive --agree-tos -m ${ADMIN_EMAIL}"
echo ""
echo "  2. SSL для Grafana:"
echo "     certbot --nginx -d grafana.${BASE_DOMAIN} --non-interactive --agree-tos -m ${ADMIN_EMAIL}"
echo ""
echo "  3. SSL для инстансов:"
if [ -d "$TMP/instances" ]; then
    for sub_dir in $TMP/instances/*/; do
        name=$(basename $sub_dir)
        echo "     certbot --nginx -d ${name}.${BASE_DOMAIN} --non-interactive --agree-tos -m ${ADMIN_EMAIL}"
    done
fi
echo ""
echo "  4. Войди в Grafana: https://grafana.${BASE_DOMAIN}"
echo "     Логин: admin / admin (смени пароль!)"
echo "=================================================="

rm -rf $TMP
