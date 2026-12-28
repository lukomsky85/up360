#!/bin/bash
# Smoke-проверки отдельного тестового контура.
# Пример: LS_BASE_URL=http://127.0.0.1:5001 bash tests/smoke.sh
set -u
PASS=0
FAIL=0
LS_BASE_URL="${LS_BASE_URL:-http://127.0.0.1:5001}"

check_status() {
    local name="$1" url="$2" expected="$3" method="${4:-GET}"
    local result
    result=$(curl -sS --max-time 10 -X "$method" -o /dev/null -w '%{http_code}' "$url" 2>/dev/null || true)
    if [ "$result" = "$expected" ]; then
        echo "OK: $name"
        PASS=$((PASS + 1))
    else
        echo "FAIL: $name (ожидался $expected, получен ${result:-нет ответа})"
        FAIL=$((FAIL + 1))
    fi
}

check_status 'Landing' "$LS_BASE_URL/" '200'
check_status 'Admin login' "$LS_BASE_URL/admin/login" '200'
check_status 'robots.txt' "$LS_BASE_URL/robots.txt" '200'
check_status 'API без авторизации' "$LS_BASE_URL/api/v1/license/validate" '401' 'POST'

echo "Результат: $PASS прошло, $FAIL упало"
[ "$FAIL" -eq 0 ]
