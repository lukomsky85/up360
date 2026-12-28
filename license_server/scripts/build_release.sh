#!/bin/bash
# Сборка релиза School App из тестового стенда.
# Использование: build_release.sh [инстанс]   (по умолчанию staging)
set -euo pipefail

SOURCE_INSTANCE="${1:-staging}"
DEPLOY_ROOT="${DEPLOY_ROOT:-/opt/schoolplan}"
SRC_DIR="${SRC_DIR:-/opt/school_app_src}"
LS_DIR="${LS_DIR:-$(cd "$(dirname "$0")/.." && pwd)}"
LS_PY="${LS_PY:-$LS_DIR/.venv/bin/python3}"
SOURCE_PATH="$DEPLOY_ROOT/$SOURCE_INSTANCE"
RELEASES="$LS_DIR/releases"

[ -d "$SOURCE_PATH" ] || { echo "❌ Инстанс $SOURCE_INSTANCE не найден в $DEPLOY_ROOT"; exit 1; }

VERSION=$(grep -oP '^VERSION\s*=\s*"\K[^"]+' "$SOURCE_PATH/version.py" || true)
[ -n "$VERSION" ] || { echo "❌ Не удалось определить версию из $SOURCE_PATH/version.py"; exit 1; }
RELEASE_FILE="school_app_v${VERSION}.tar.gz"
RELEASE_PATH="$RELEASES/$RELEASE_FILE"

CUR_VER=$("$LS_PY" -c "import json;print(json.load(open('$LS_DIR/release.json')).get('version',''))" 2>/dev/null || true)
echo "📦 Источник:       $SOURCE_INSTANCE"
echo "🏷️  Новая версия:   $VERSION   (текущий релиз: ${CUR_VER:-нет})"

if [ "$VERSION" = "$CUR_VER" ] || [ -f "$RELEASE_PATH" ]; then
  echo "⚠️  Версия $VERSION уже выпускалась. Поднимите VERSION в version.py. Перезаписать всё равно? (y/N)"
  read -r confirm; [ "$confirm" = "y" ] || { echo "Отменено."; exit 1; }
fi

# ── Что НЕ должно попадать в исходники и релиз ─────────────────────────────
EXCLUDES=(
  --exclude='instance/'   --exclude='venv/'      --exclude='__pycache__/' --exclude='*.pyc'
  --exclude='.env'        --exclude='*.env'      --exclude='.git/'
  --exclude='*.db'        --exclude='*.db.*'     --exclude='*.sqlite*'    --exclude='*.db-wal' --exclude='*.db-shm'
  --exclude='*.log'       --exclude='*.log.*'    --exclude='logs/*'
  --exclude='static/uploads/*'  --exclude='static/org-assets/*'
  --exclude='*.bak'       --exclude='*.bak*'     --exclude='*.orig'       --exclude='*~'
  --exclude='seed_*.py'   --exclude='.secret_key' --exclude='.encryption_key' --exclude='.instance_id'
)

# 1. Копия стенда во временную папку. Исходники для новых школ ($SRC_DIR)
#    трогаем только в самом конце, когда все проверки пройдены.
WORK="$(mktemp -d)"
STAGE="$WORK/school_app_v${VERSION}"
TMP_REL="$WORK/release.tar.gz"
trap 'rm -rf "$WORK"' EXIT
echo "🔄 Копирование $SOURCE_INSTANCE во временную папку..."
mkdir -p "$STAGE"
rsync -a --delete --delete-excluded "${EXCLUDES[@]}" "$SOURCE_PATH/" "$STAGE/"
mkdir -p "$STAGE/logs" "$STAGE/static/uploads" "$STAGE/static/org-assets"

# 2. Проверка синтаксиса
echo "🔍 Проверка синтаксиса..."
if ! "$LS_PY" - "$STAGE" << 'PY'
import ast, pathlib, sys
bad = []
for f in pathlib.Path(sys.argv[1]).rglob('*.py'):
    try: ast.parse(f.read_text(encoding='utf-8'), str(f))
    except SyntaxError as e: bad.append(f'{f}:{e.lineno}: {e.msg}')
print('\n'.join('❌ ' + b for b in bad) or '✅ Синтаксис OK')
sys.exit(1 if bad else 0)
PY
then echo "❌ Сборка отменена"; exit 1; fi

# 3. Сборка архива
tar -czf "$TMP_REL" -C "$WORK" --owner=0 --group=0 --sort=name "school_app_v${VERSION}"

# 4. Проверка готового архива — ничего лишнего наружу
echo "🛡️  Проверка содержимого архива..."
LIST="$(tar -tzf "$TMP_REL")"
BAD=$(printf '%s\n' "$LIST" | grep -E '\.(db|sqlite[0-9]*|log)$|\.db[.-]|\.log\.|/\.env$|/[^/]*\.env$|secret_key|encryption_key|instance_id|/instance/|/venv/|__pycache__|\.pyc$|\.bak|/seed_[^/]*\.py$|/static/(uploads|org-assets)/.+|/logs/.+' | grep -v '\.env\.example$' || true)
if [ -n "$BAD" ]; then
  echo "❌ В архиве найдены файлы, которых там быть не должно:"; echo "$BAD" | head -30
  exit 1
fi
for must in app.py version.py requirements.txt models.py; do
  printf '%s\n' "$LIST" | grep -qx "school_app_v${VERSION}/$must" || { echo "❌ В архиве нет $must"; exit 1; }
done
echo "✅ Лишнего нет, обязательные файлы на месте ($(printf '%s\n' "$LIST" | wc -l) записей)"

# 5. Публикация, подпись, release.json
install -m 644 "$TMP_REL" "$RELEASE_PATH"
chown --reference="$RELEASES" "$RELEASE_PATH" 2>/dev/null || true
ln -sfn "$RELEASE_FILE" "$RELEASES/school_app_latest.tar.gz"
"$LS_PY" "$LS_DIR/release_sign.py" "$RELEASE_PATH"   # Ed25519 — проверяется самими школами

"$LS_PY" - "$LS_DIR" "$SOURCE_PATH" "$RELEASE_PATH" "$VERSION" << 'PY'
import json, os, re, sqlite3, sys, datetime
ls_dir, src, rel_path, ver = sys.argv[1:5]
sys.path.insert(0, ls_dir)
from security import sign_release, verify_release

# Секрет — как в get_release_secret(): сначала БД, затем .env
secret = ''
try:
    con = sqlite3.connect(os.path.join(ls_dir, 'instance', 'license_server.db'))
    row = con.execute("SELECT value FROM server_settings WHERE key='release_secret'").fetchone()
    secret = (row[0] or '') if row else ''
except Exception:
    pass
if not secret:
    for line in open(os.path.join(ls_dir, '.env'), encoding='utf-8'):
        if line.startswith('RELEASE_SECRET='):
            secret = line.split('=', 1)[1].strip()
if secret:
    sign_release(rel_path, secret)
    ok, msg = verify_release(rel_path, secret)
    print(f'🔏 Подпись: {msg}')
    if not ok: sys.exit(1)
else:
    print('⚠️  RELEASE_SECRET не найден — релиз НЕ подписан')

# Заметки к версии из CHANGELOG (только раздел текущей версии)
notes = ''
try:
    ns = {}
    exec(open(os.path.join(src, 'version.py'), encoding='utf-8').read(), ns)
    sect, take = [], False
    for line in ns.get('CHANGELOG', '').strip().splitlines():
        m = re.match(r'^(\d+\.\d+\.\d+)', line.strip())
        if m:
            if take: break
            take = (m.group(1) == ver)
            continue
        if take and line.strip(): sect.append(line.strip())
    notes = '\n'.join(sect)
except Exception as e:
    print(f'⚠️  CHANGELOG не прочитан: {e}')

rj = os.path.join(ls_dir, 'release.json')
try: data = json.load(open(rj, encoding='utf-8'))
except Exception: data = {}
data.update({
    'version':       ver,
    'file':          os.path.basename(rel_path),
    'release_date':  datetime.date.today().isoformat(),
    'release_notes': notes,
    'changelog':     notes,
    'required':      data.get('required', False),
    'migrations':    data.get('migrations', []),
})
json.dump(data, open(rj, 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
print(f'📝 release.json → v{ver}, заметок: {len(notes.splitlines())} строк')
PY

# 6. Только теперь обновляем исходники для новых школ.
#    --delete-excluded заодно вычищает старый мусор (бэкапы БД, логи, чужие логотипы).
echo "🔄 Обновление исходников для новых школ: $SRC_DIR"
mkdir -p "$SRC_DIR"
rsync -a --delete --delete-excluded "${EXCLUDES[@]}" "$STAGE/" "$SRC_DIR/"
mkdir -p "$SRC_DIR/logs" "$SRC_DIR/static/uploads" "$SRC_DIR/static/org-assets"

echo ""
echo "✅ Готово: $RELEASE_PATH ($(du -h "$RELEASE_PATH" | cut -f1))"
echo "   Исходники для новых школ обновлены: $SRC_DIR"
echo "📋 Дальше: обновить ОДИН инстанс (не стенд) и проверить, затем остальные."
