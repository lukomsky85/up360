"""License Server - вспомогательные функции.

Правило: модели импортируются ТОЛЬКО внутри функций (избегаем circular imports).
"""
import os
import re
import json
import hmac
import hashlib
import secrets
import shutil
import smtplib
import socket
import string
import subprocess
import tarfile
import threading
import time
import logging
import urllib.request
from datetime import datetime, timezone, timedelta
from email.mime.multipart import MIMEMultipart
from email.utils import formataddr
from email.header import Header
from email.mime.text import MIMEText
from pathlib import Path
from flask import current_app, session, request

log = logging.getLogger(__name__)

# ── Пути ─────────────────────────────────────────────────────────────────────
_BASE_DIR    = os.path.abspath(os.environ.get('LS_BASE_DIR', os.path.dirname(__file__)))
BACKUP_DIR   = os.path.join(_BASE_DIR, 'backups')
RELEASES_DIR = os.path.join(_BASE_DIR, 'releases')
RELEASE_FILE = os.path.join(_BASE_DIR, 'release.json')
_DEFAULT_RELEASE = {
    'version': '0.0.0', 'file': '', 'release_date': '',
    'required': False, 'release_notes': '',
}
os.makedirs(BACKUP_DIR, exist_ok=True)
os.makedirs(RELEASES_DIR, exist_ok=True)


def _safe_tar_members(tar):
    """Проверяет весь tar до извлечения и возвращает только файлы/каталоги."""
    members = tar.getmembers()
    for member in members:
        normalized = member.name.replace('\\', '/')
        parts = [p for p in normalized.split('/') if p not in ('', '.')]
        if (normalized.startswith('/') or '..' in parts
                or not (member.isfile() or member.isdir())):
            raise ValueError(f'Небезопасный элемент tar-архива: {member.name}')
    return members


def _safe_extract_tar(archive_path, destination):
    """Распаковывает архив без ссылок, устройств и выхода за destination."""
    destination = os.path.realpath(destination)
    os.makedirs(destination, exist_ok=True)
    with tarfile.open(archive_path, 'r:gz') as tar:
        members = _safe_tar_members(tar)
        for member in members:
            normalized = member.name.replace('\\', '/')
            parts = [p for p in normalized.split('/') if p not in ('', '.')]
            target = os.path.realpath(os.path.join(destination, *parts))
            if os.path.commonpath((destination, target)) != destination:
                raise ValueError(f'Элемент выходит за каталог распаковки: {member.name}')
        try:
            tar.extractall(destination, members=members, filter='data')
        except TypeError:  # Python 3.10 без extraction filters
            for member in members:
                parts = [p for p in member.name.replace('\\', '/').split('/')
                         if p not in ('', '.')]
                target = os.path.join(destination, *parts)
                if member.isdir():
                    os.makedirs(target, exist_ok=True)
                    continue
                os.makedirs(os.path.dirname(target), exist_ok=True)
                source = tar.extractfile(member)
                if source is None:
                    raise ValueError(f'Не удалось прочитать элемент: {member.name}')
                with source, open(target, 'wb') as output:
                    shutil.copyfileobj(source, output)


# Глобальные состояния (не-модели)
_instance_states: dict  = {}
_email_lock = __import__('threading').Lock()
_email_sent_cache: set = set()  # кэш отправленных за последние 60 сек
_update_jobs: dict      = {}
_notified_down: set    = set()  # subdomain'ы о которых уже уведомили



def _load_dotenv(path='.env'):
    """Простая загрузка .env без зависимости от python-dotenv"""
    env_file = Path(path)
    if not env_file.exists():
        return
    with open(env_file, encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            key, _, value = line.partition('=')
            key   = key.strip()
            value = value.strip().strip('"\' ').strip('"\' ')
            if key and key not in os.environ:  # не перезаписываем уже заданные
                os.environ[key] = value


def _get_connect_args(url: str) -> dict:
    """
    Возвращает connect_args под конкретный движок.
    MySQL/MariaDB - charset utf8mb4 + таймауты.
    PostgreSQL     - connect_timeout.
    SQLite         - check_same_thread=False (нужно для Flask dev-сервера).
    """
    url = url.lower()
    if 'mysql' in url or 'mariadb' in url:
        return {
            'charset':          'utf8mb4',
            'connect_timeout':  10,
            'read_timeout':     30,
            'write_timeout':    30,
        }
    if 'postgresql' in url or 'postgres' in url:
        return {'connect_timeout': 10}
    # SQLite
    return {'check_same_thread': False}



def _patch_database_url(url: str) -> str:
    """
    Исправляет DATABASE_URL для совместимости с SQLAlchemy 2.x:
    - mysql:// → mysql+pymysql://  (pymysql - чистый Python, не требует C-драйвера)
    - postgres:// → postgresql+psycopg2://
    - mariadb:// → mysql+pymysql://
    """
    if url.startswith('mysql://'):
        return 'mysql+pymysql://' + url[len('mysql://'):]
    if url.startswith('mariadb://'):
        return 'mysql+pymysql://' + url[len('mariadb://'):]
    if url.startswith('postgres://'):          # Heroku-style
        return 'postgresql+psycopg2://' + url[len('postgres://'):]
    return url



_NY_CACHE = {'t': 0.0, 'mode': 'auto'}


def newyear_state():
    """Новогоднее оформление публичного сайта.
    Режим: переменная окружения NEWYEAR_MODE или настройка сервера newyear_mode — auto (по умолчанию) | on | off.
    auto: с 15 декабря по 14 января по московскому времени. Предпросмотр вне сезона: адрес с ?ny=1, выключить: ?ny=0."""
    from datetime import datetime, timezone, timedelta
    now = datetime.now(timezone(timedelta(hours=3)))
    mode = (os.environ.get('NEWYEAR_MODE') or '').strip().lower()
    if not mode:
        if time.time() - _NY_CACHE['t'] > 60:                       # настройку читаем не чаще раза в минуту
            try:
                from models import ServerSetting
                _NY_CACHE['mode'] = (ServerSetting.get('newyear_mode', 'auto') or 'auto').strip().lower()
            except Exception:
                _NY_CACHE['mode'] = 'auto'
            _NY_CACHE['t'] = time.time()
        mode = _NY_CACHE['mode']
    try:
        from flask import request, has_request_context
        q = request.args.get('ny') if has_request_context() else None
    except Exception:
        q = None
    if q in ('1', '0'):
        mode = 'on' if q == '1' else 'off'
    in_season = (now.month == 12 and now.day >= 15) or (now.month == 1 and now.day <= 14)
    active = (mode == 'on') or (mode == 'auto' and in_season)
    year = now.year + 1 if now.month == 12 or not in_season else now.year      # какой год «наступает/наступил»
    before = now.month != 1 or not in_season                                     # до 1 января (или предпросмотр вне сезона)
    return {'active': bool(active) and mode != 'off', 'year': year,
            'phase': 'before' if before else 'after',
            'target': f'{year}-01-01T00:00:00+03:00'}


def _csrf_token():
    if 'csrf_token' not in session:
        session['csrf_token'] = secrets.token_hex(24)
    return session['csrf_token']


def _csrf_check():
    if request.method == 'POST':
        token = (request.form.get('_csrf_token')
                 or request.form.get('csrf_token')
                 or request.headers.get('X-CSRF-Token', ''))
        sess_token = session.get('csrf_token')
        log.debug(f'CSRF check: form={token[:10] if token else None}, sess={sess_token[:10] if sess_token else None}')
        if not token or token != sess_token:
            log.warning(f'CSRF FAIL: form_token={bool(token)}, sess_token={bool(sess_token)}, match={token==sess_token}')
            return False
        return True
    return True


def _make_aware(dt):
    """
    Делает datetime timezone-aware.
    SQLite хранит без tzinfo - добавляем UTC.
    MySQL/PostgreSQL возвращают aware - оставляем как есть.
    """
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt



def _school_webhook_url(license_id):
    """Единственный допустимый адрес вебхука для лицензии: https://<поддомен>.<домен>/feedback/webhook."""
    from models import Registration, ServerSetting
    reg = Registration.query.filter_by(license_id=license_id).first()
    if not reg or not reg.subdomain or not re.fullmatch(r'[a-z0-9][a-z0-9-]{1,61}[a-z0-9]', reg.subdomain):
        return ''
    base = (ServerSetting.get('base_domain', '') or os.environ.get('BASE_DOMAIN', '')).strip().lower()
    return f'https://{reg.subdomain}.{base}/feedback/webhook' if base else ''


def _webhook_url_allowed(item):
    url = (item.webhook_url or '').strip()
    return bool(url) and url == _school_webhook_url(item.license_id)


def _send_webhook(item):
    """Отправляет webhook на клиентский сервер при ответе оператора"""
    from models import (License, Registration, ClientAccount,
                         AdminUser, ServerSetting, FeedbackItem,
                         FeedbackMessage, LicenseInstall)
    from extensions import db

    if not item.webhook_url:
        return False
    if not _webhook_url_allowed(item):
        log.warning(f'Webhook #{item.id}: адрес {item.webhook_url[:120]!r} не совпадает с поддоменем школы — не отправлен')
        return False

    import urllib.request
    import urllib.error

    payload = json.dumps({
        'id':                 item.id,
        'remote_id':          item.external_id,   # наш external_id = их локальный ID
        'status':             item.status,
        'developer_response': item.developer_response,
        'responded_at':       item.responded_at.isoformat() if item.responded_at else None,
    }).encode('utf-8')

    headers = {
        'Content-Type':  'application/json',
        'User-Agent':    'SchoolPlan-LicenseServer/1.0',
    }

    secret = current_app.config.get('WEBHOOK_SECRET', '')
    if secret:
        sig = hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()
        headers['X-Webhook-Secret'] = sig

    try:
        req = urllib.request.Request(
            item.webhook_url, data=payload, headers=headers, method='POST'
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            ok = resp.status in (200, 201, 204)
            if ok:
                item.webhook_sent    = True
                item.webhook_sent_at = datetime.now(timezone.utc)
                db.session.commit()
                log.info(f'Webhook sent for feedback #{item.id} → {item.webhook_url}')
            return ok
    except Exception as e:
        log.warning(f'Webhook failed for feedback #{item.id}: {e}')
        return False



# ══════════════════════════════════════════════════════════════════════════════
# API: ОБНОВЛЕНИЯ
# ══════════════════════════════════════════════════════════════════════════════

# ── Пути ─────────────────────────────────────────────────────────────────────

def _load_release() -> dict:
    """Загружает release.json, возвращает default если файла нет."""
    try:
        with open(RELEASE_FILE, encoding='utf-8') as f:
            data = json.load(f)
            # download_url генерируем динамически из имени файла
            return data
    except FileNotFoundError:
        return dict(_DEFAULT_RELEASE)
    except Exception as e:
        log.error(f'release.json read error: {e}')
        return dict(_DEFAULT_RELEASE)



def _save_release(data: dict):
    """Сохраняет release.json."""
    # download_url не сохраняем - генерируется динамически
    save = {k: v for k, v in data.items() if k != 'download_url'}
    with open(RELEASE_FILE, 'w', encoding='utf-8') as f:
        json.dump(save, f, ensure_ascii=False, indent=2)



def _get_release_file(version: str) -> str:
    """
    Ищет файл релиза в releases/.
    Поддерживает: school_app_v3.2.0.tar.gz, v3.2.0.tar.gz, 3.2.0.tar.gz
    Возвращает имя файла или ''.
    """
    candidates = [
        f'school_app_v{version}.tar.gz',
        f'school_app_{version}.tar.gz',
        f'v{version}.tar.gz',
        f'{version}.tar.gz',
    ]
    for name in candidates:
        if os.path.exists(os.path.join(RELEASES_DIR, name)):
            return name
    return ''



def _get_release() -> dict:
    """Загружает релиз и добавляет актуальный download_url."""
    data = _load_release()
    # Генерируем download_url если файл существует в releases/
    fname = _get_release_file(data.get('version', ''))
    if fname:
        # Используем request.host_url если доступен, иначе относительный путь
        try:
            from flask import request as _req
            data['download_url'] = f'{_req.host_url.rstrip("/")}/releases/{fname}'
        except RuntimeError:
            data['download_url'] = f'/releases/{fname}'
    else:
        data['download_url'] = ''
    return data



def _write_private_file(path, content):
    """Записывает файл с правами 0600 с самого создания (секреты не должны быть доступны другим даже на секунды)."""
    import os
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as f:
        f.write(content)
    os.chmod(path, 0o600)


_PORT_LOCK = __import__('threading').Lock()


def _deploy_instance(reg_id: int, flask_app=None, wipe: bool = False):
    """
    Автоматически разворачивает копию SchoolPlan для клиента.

    Алгоритм:
    1. Найти свободный порт (5100+)
    2. Скопировать приложение в /opt/schoolplan/<subdomain>/
    3. Создать .env с уникальными параметрами
    4. Создать и запустить systemd-сервис
    5. Добавить nginx vhost для поддомена
    6. Создать лицензию
    7. Отправить email клиенту
    8. Обновить статус
    """
    import os, shutil, secrets, string, socket, subprocess, time

    with (flask_app or current_app._get_current_object()).app_context():
        from models import Registration, License, LicenseInstall, ServerSetting
        from extensions import db
        reg = Registration.query.get(reg_id)
        if not reg:
            return
        import re as _re_guard
        if (reg.plan not in ('cloud', 'self_hosted', 'license_only')
                or not _re_guard.fullmatch(r'[a-z0-9][a-z0-9-]{2,30}[a-z0-9]', reg.subdomain or '')):
            log.error(f'[deploy] отклонено: подозрительные данные регистрации id={reg.id}')
            reg.status = 'failed'
            db.session.commit()
            return

        def _log(msg: str):
            log.info(f'[deploy:{reg.subdomain}] {msg}')
            reg.deploy_log = (reg.deploy_log or '') + f'\n{msg}'
            try:
                db.session.commit()
            except Exception:
                db.session.rollback()

        try:
            reg.status = 'deploying'
            db.session.commit()
            ServerSetting.set(f'deploy_started_{reg.id}', str(int(time.time())))   # для поиска зависших развёртываний

            _log('🚀 Начало деплоя...')

            # ── Конфиг из env ────────────────────────────────────────────────
            def _gs(k, env_key, default=''):
                try:
                    from server import ServerSetting as SS
                    v = SS.get(k)
                    if v: return v
                except Exception:
                    log.debug("suppressed exception", exc_info=True)
                return os.environ.get(env_key, default)

            base_domain    = _gs('base_domain',       'BASE_DOMAIN',       'example.ru')
            app_source_dir = _gs('app_source_dir',    'APP_SOURCE_DIR',    '/opt/school_app_src')
            deploy_root    = _gs('deploy_root',       'DEPLOY_ROOT',       '/opt/schoolplan')
            server_ip      = _gs('server_ip',         'SERVER_IP',         _get_server_ip())
            license_server = _gs('license_server_url','LICENSE_SERVER_URL',
                                 f'http://{server_ip}:5001')
            workers        = _gs('deploy_workers',    'DEPLOY_WORKERS',    '2')

            os.makedirs(deploy_root, exist_ok=True)
            instance_dir = os.path.join(deploy_root, reg.subdomain)

            # ── Порт ─────────────────────────────────────────────────────────
            with _PORT_LOCK:                  # выбор и закрепление порта — одним действием
                port = _find_free_port()
                reg.deploy_port = port
                db.session.commit()
            _log(f'📌 Порт: {port}')

            # ── Копируем приложение ──────────────────────────────────────────
            if os.path.exists(instance_dir):
                if reg.deployed_at:
                    # Система уже работала. Без явного подтверждения её каталог (база, загрузки) не трогаем;
                    # с подтверждением — переименовываем, а не удаляем, чтобы данные можно было вернуть.
                    if not wipe:
                        raise RuntimeError('Каталог работавшей системы уже существует: повторный деплой уничтожил бы '
                                           'её данные. Подтвердите замену в админке, если это сделано намеренно.')
                    _keep = f'{instance_dir}.replaced-{time.strftime("%Y%m%d_%H%M%S")}'
                    os.rename(instance_dir, _keep)
                    _log(f'♻️ Прежний каталог сохранён: {_keep}')
                else:
                    shutil.rmtree(instance_dir)     # прежняя попытка не дошла до конца — там только заготовка
            shutil.copytree(app_source_dir, instance_dir,
                            ignore=shutil.ignore_patterns(
                                'instance', 'venv', '__pycache__', '*.pyc'))
            _log(f'📂 Скопировано в {instance_dir}')

            # ── Создаём venv и устанавливаем зависимости ────────────────────
            _log('🐍 Создание venv...')
            subprocess.run(['python3', '-m', 'venv',
                            os.path.join(instance_dir, 'venv')],
                           check=True, capture_output=True, timeout=60)
            pip = os.path.join(instance_dir, 'venv', 'bin', 'pip')
            subprocess.run([pip, 'install', '-r',
                            os.path.join(instance_dir, 'requirements.txt'),
                            '-q', '--no-cache-dir'],
                           check=True, capture_output=True, timeout=600)
            # gunicorn устанавливаем отдельно — он может не быть в requirements.txt
            subprocess.run([pip, 'install', 'gunicorn', '-q', '--no-cache-dir'],
                           check=True, capture_output=True, timeout=300)
            _log('✅ Зависимости установлены')

            # ── .env ─────────────────────────────────────────────────────────
            secret_key  = secrets.token_hex(32)
            admin_pass  = ''.join(secrets.choice(
                string.ascii_letters + string.digits) for _ in range(14))
            inst_path   = os.path.join(instance_dir, 'instance')
            os.makedirs(inst_path, exist_ok=True)

            # Создаём лицензию заранее (ключ нужен в .env)
            lic_key = _make_license_key()
            lic = License(
                key         = lic_key,
                customer    = reg.org_name,
                email       = reg.admin_email,
                plan        = reg.plan,
                max_users   = reg.max_users,
                max_installs= 1,
                is_active   = True,
            )
            db.session.add(lic)
            db.session.flush()
            reg.license_id = lic.id

            # Для cloud-инстансов сразу регистрируем установку — мы сами
            # развёртываем и контролируем этот инстанс, отдельная
            # самоактивация через /api/activate не требуется
            install = LicenseInstall(
                license_id  = lic.id,
                instance_id = reg.subdomain,
                hostname    = f'{reg.subdomain}.{base_domain}',
                ip_address  = '127.0.0.1',
                app_version = None,
                is_active   = True,
            )
            db.session.add(install)

            db.session.commit()
            _log(f'🔑 Лицензия создана: {lic_key[:20]}...')

            _safe_org = ' '.join(''.join(c for c in (reg.org_name or '') if c.isprintable()).split())[:200]
            env_content = f"""# {_safe_org} — {reg.subdomain}.{base_domain}
SECRET_KEY={secret_key}
FLASK_ENV=production
DEBUG=False
TRUSTED_PROXY=1
SESSION_COOKIE_SECURE=true

DATABASE_URL=sqlite:////{inst_path}/school.db
PORT={port}
APP_HOST={reg.subdomain}.{base_domain}
INSTANCE_DIR={inst_path}

ADMIN_USERNAME=admin
ADMIN_PASSWORD={admin_pass}
ADMIN_EMAIL={''.join((reg.admin_email or '').split())}

REMOTE_FEEDBACK_ENABLED=true
REMOTE_FEEDBACK_API_URL={license_server}/api/v1
REMOTE_FEEDBACK_API_KEY={lic_key}
"""
            _write_private_file(os.path.join(instance_dir, '.env'), env_content)
            _log('⚙️ .env создан')

            # ── Инициализируем БД ─────────────────────────────────────────────
            py = os.path.join(instance_dir, 'venv', 'bin', 'python')
            _params = {'plan': str(reg.plan or 'spo'),
                       'institution_type': str(reg.institution_type or 'spo'),
                       'max_users': int(reg.max_users or 50)}
            init_script = f"""
import sys, os, json
P = json.loads({json.dumps(json.dumps(_params))})
sys.path.insert(0, '{instance_dir}')
# Читаем .env с принудительной заменой
for line in open('{instance_dir}/.env'):
    line=line.strip()
    if line and not line.startswith('#') and '=' in line:
        k,_,v=line.partition('=')
        os.environ[k.strip()] = v.strip()
from app import create_app
from extensions import db
from seeds import seed_database
app = create_app()
with app.app_context():
    db.create_all()
    seed_database()

    # Правильный пароль admin из .env
    from models import User, SystemSetting
    admin = User.query.filter_by(username='admin').first()
    if admin:
        admin_pwd = os.environ.get('ADMIN_PASSWORD', '')
        if admin_pwd:
            admin.set_password(admin_pwd)
            db.session.commit()

    # Прописываем URL и ключ License Server в настройки приложения
    def _set(key, val, cat='license'):
        s = SystemSetting.query.filter_by(key=key).first()
        if s:
            s.value = val
        else:
            db.session.add(SystemSetting(key=key, value=val, category=cat))

    license_url = os.environ.get('REMOTE_FEEDBACK_API_URL', '')
    license_key = os.environ.get('REMOTE_FEEDBACK_API_KEY', '')

    _set('remote_feedback_api_url',   license_url, 'feedback')
    _set('remote_feedback_api_key',   license_key, 'feedback')
    _set('remote_feedback_enabled',   'true',      'feedback')
    _set('institution_type', P['institution_type'], 'general')
    _set('license_status',    'valid',                    'license')
    _set('license_plan',      P['plan'],   'license')
    _set('license_max_users', str(P['max_users']),    'license')
    db.session.commit()
    print('Settings saved')
    print('DB OK')
"""
            r = subprocess.run([py, '-c', init_script],
                               cwd=instance_dir,
                               capture_output=True, text=True, timeout=60)
            if 'DB OK' in r.stdout:
                _log('🗄️ База данных инициализирована')
            else:
                raise RuntimeError(f'DB init failed: {r.stderr[:200]}')

            # ── Systemd unit ──────────────────────────────────────────────────
            svc_name = f'schoolplan-{reg.subdomain}'
            gunicorn = os.path.join(instance_dir, 'venv', 'bin', 'gunicorn')
            unit = f"""[Unit]
Description=SchoolPlan — {_safe_org} ({reg.subdomain})
After=network.target

[Service]
Type=simple
WorkingDirectory={instance_dir}
EnvironmentFile={instance_dir}/.env
ExecStart={gunicorn} --workers {workers} --bind 127.0.0.1:{port} \\
    --timeout 120 \\
    --access-logfile {inst_path}/access.log \\
    --error-logfile  {inst_path}/error.log \\
    "app:create_app()"
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
"""
            unit_path = f'/etc/systemd/system/{svc_name}.service'
            with open(unit_path, 'w') as f:
                f.write(unit)

            subprocess.run(['systemctl', 'daemon-reload'], check=True, timeout=30)
            subprocess.run(['systemctl', 'enable', '--now', svc_name],
                           check=True, timeout=30)
            time.sleep(3)
            _log(f'🔧 Сервис {svc_name} запущен')
            try:
                _unroot = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'scripts', 'school_unroot.sh')
                _ur = subprocess.run([_unroot, reg.subdomain, str(port)],
                                     capture_output=True, text=True, timeout=120)
                if _ur.returncode == 0:
                    _log('🔒 ' + next((l for l in _ur.stdout.splitlines() if l.startswith('✅')), 'запущен не от root'))
                else:
                    _log(f'⚠️ Перевод на отдельного пользователя не удался (код {_ur.returncode}) — школа работает от root')
                    log.warning(f'school_unroot {reg.subdomain}: {_ur.stdout[-500:]} {_ur.stderr[-300:]}')
            except Exception as _ue:
                _log(f'⚠️ school_unroot: {_ue}')

            # ── Nginx vhost ───────────────────────────────────────────────────
            # Путь к сертификату — сначала пробуем subdomain-специфичный,
            # если нет — используем базовый домен (будет заменён certbot ниже)
            _cert_path = f'/etc/letsencrypt/live/{reg.subdomain}.{base_domain}/fullchain.pem'
            _key_path  = f'/etc/letsencrypt/live/{reg.subdomain}.{base_domain}/privkey.pem'
            import os as _os
            if not _os.path.exists(_cert_path):
                _cert_path = f'/etc/letsencrypt/live/{base_domain}/fullchain.pem'
                _key_path  = f'/etc/letsencrypt/live/{base_domain}/privkey.pem'
            nginx_conf = f"""server {{
    listen 80;
    server_name {reg.subdomain}.{base_domain};
    return 301 https://$host$request_uri;
}}
server {{
    listen 443 ssl;
    server_name {reg.subdomain}.{base_domain};
    ssl_certificate     {_cert_path};
    ssl_certificate_key {_key_path};
    ssl_protocols TLSv1.2 TLSv1.3;
    client_max_body_size 50m;
    add_header X-Robots-Tag "noindex, nofollow, noarchive" always;
    location = /robots.txt {{
        alias {_BASE_DIR}/static/robots-disallow.txt;
    }}

    location /static/ {{
        alias {instance_dir}/static/;
        expires 7d;
    }}
    location = /favicon.ico {{
        alias {instance_dir}/static/favicon.ico;
        expires 30d;
        access_log off;
    }}

    location = /register {{ return 404; }}
    location = /feedback/webhook {{
        allow 127.0.0.1; deny all;
        proxy_pass http://127.0.0.1:{port};
        proxy_set_header Host $host;
    }}

    location / {{
        proxy_pass         http://127.0.0.1:{port};
        proxy_set_header   Host $host;
        proxy_set_header   X-Real-IP $remote_addr;
        proxy_set_header   X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header   X-Forwarded-Proto $scheme;
        proxy_read_timeout 120;
    }}
}}
"""
            nginx_path = f'/etc/nginx/sites-available/{reg.subdomain}'
            with open(nginx_path, 'w') as f:
                f.write(nginx_conf)
            link = f'/etc/nginx/sites-enabled/{reg.subdomain}'
            try:
                if os.path.islink(link):
                    os.unlink(link)
                os.symlink(nginx_path, link)
            except Exception as e:
                _log(f'   ⚠️ symlink: {e}')
            subprocess.run(['nginx', '-t'], check=True, capture_output=True, timeout=30)
            subprocess.run(['systemctl', 'reload', 'nginx'], check=True, timeout=30)
            _log(f'🌐 Nginx vhost: {reg.subdomain}.{base_domain}')
            # Получаем SSL сертификат для нового поддомена
            _fqdn = f'{reg.subdomain}.{base_domain}'
            _cert_live = f'/etc/letsencrypt/live/{_fqdn}/fullchain.pem'
            if not _os.path.exists(_cert_live):
                _email = ServerSetting.get('operator_email', 'admin@' + base_domain)
                _ssl_ok = False
                _attempts = int(os.environ.get('DEPLOY_CERTBOT_ATTEMPTS', '3'))
                _delay = int(os.environ.get('DEPLOY_CERTBOT_RETRY_DELAY', '30'))   # DNS нового поддомена доходит не сразу
                for _try in range(1, _attempts + 1):
                    try:
                        _cb = subprocess.run(
                            ['certbot', '--nginx', '-d', _fqdn,
                             '--non-interactive', '--agree-tos', '-m', _email],
                            capture_output=True, text=True, timeout=120
                        )
                        if _cb.returncode == 0:
                            _ssl_ok = True
                            _log(f'🔒 SSL сертификат получен для {_fqdn}')
                            break
                        _log(f'⚠️ certbot (попытка {_try}/{_attempts}): {_cb.stderr[:200]}')
                    except Exception as _ce:
                        _log(f'⚠️ SSL не получен (попытка {_try}/{_attempts}): {_ce}')
                    if _try < _attempts:
                        time.sleep(_delay)
                if not _ssl_ok:
                    _log(f'❗ Сертификат для {_fqdn} не получен: сайт открывается с сертификатом базового домена '
                         f'(браузер покажет предупреждение). Выпустить вручную: certbot --nginx -d {_fqdn}')
                    try:
                        _notify(f'⚠️ Нет SSL у {_fqdn}',
                                f'Школа {reg.org_name} развёрнута, но сертификат не выпущен. '
                                f'Выполните на сервере: certbot --nginx -d {_fqdn}',
                                telegram_text=f'⚠️ Нет SSL у {_fqdn}: certbot --nginx -d {_fqdn}',
                                category='deploy')
                    except Exception:
                        log.debug('notify ssl failed', exc_info=True)

            # ── Обновляем статус ──────────────────────────────────────────────
            from datetime import datetime, timezone
            reg.status      = 'active'
            reg.deployed_at = datetime.now(timezone.utc)
            db.session.commit()
            _log(f'✅ Деплой завершён!')

            # ── Отправляем email ──────────────────────────────────────────────
            _send_welcome_email(reg, admin_pass, base_domain)

            # Уведомляем админа License Server (Telegram/email)
            try:
                from routes.admin import notify_deploy_done
                notify_deploy_done(reg, admin_pass)
            except Exception:
                log.debug('notify_deploy_done failed', exc_info=True)

        except Exception as e:
            _log(f'❌ Ошибка деплоя: {e}')
            try:
                from routes.admin import notify_deploy_failed
                notify_deploy_failed(reg, str(e))
            except Exception:
                log.debug("suppressed exception", exc_info=True)
            reg.status = 'failed'
            try:
                db.session.commit()
            except Exception:
                db.session.rollback()
            log.error(f'Deploy failed for {reg.subdomain}: {e}', exc_info=True)
        finally:
            try:
                ServerSetting.set(f'deploy_started_{reg.id}', '')
            except Exception:
                db.session.rollback()




def _find_free_port(start: int = 5100, end: int = None) -> int:
    """Находит свободный порт в диапазоне."""
    from models import (License, Registration, ClientAccount,
                         AdminUser, ServerSetting, FeedbackItem,
                         FeedbackMessage, LicenseInstall)
    from extensions import db

    import os
    import socket
    if end is None:
        end = int(os.environ.get('DEPLOY_PORT_END', '5300'))     # было 5200: не более ~100 систем
    used = {r.deploy_port for r in Registration.query.filter(
        Registration.deploy_port.isnot(None)).all()}
    for port in range(start, end):
        if port in used:
            continue
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(('', port))
                return port
            except OSError:
                continue
    raise RuntimeError(f'Нет свободных портов в диапазоне {start}-{end}')



def _get_server_ip() -> str:
    """Возвращает основной IP сервера."""
    import socket
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(('8.8.8.8', 80))
            return s.getsockname()[0]
    except Exception:
        return '127.0.0.1'



def _make_license_key() -> str:
    """Генерирует лицензионный ключ."""
    import secrets, string
    chars = string.ascii_letters + string.digits + '-_'
    parts = [
        ''.join(secrets.choice(string.ascii_letters + string.digits)
                for _ in range(8))
        for _ in range(4)
    ]
    return '-'.join(parts)





_EMAIL_TEMPLATE_FIELD_KEYS = {
    'base.html':             ['brand_name', 'accent_color', 'footer_text'],
    'welcome_self.html':     ['title', 'intro', 'section_label', 'label_login',
                               'label_password', 'label_org', 'label_plan',
                               'label_lic_key', 'warning', 'button'],
    'welcome_saas.html':     ['title', 'intro', 'section_label', 'label_login',
                               'label_password', 'label_org', 'label_plan',
                               'label_lic_key', 'warning', 'button'],
    'deploy_error.html':     ['title', 'intro', 'section_label', 'label_org',
                               'label_subdomain', 'button'],
    'restore_password.html': ['title', 'intro', 'section_label', 'label_login_url',
                               'label_email', 'label_new_pass', 'warning', 'button'],
}
def _render_email(template_name: str, **ctx) -> str:
    """Рендерит Jinja шаблон письма из templates/emails/.
    Если в БД (ServerSetting) есть переопределённый шаблон (старый формат) — используем его.
    Поблочные переопределения полей (f_*) подгружаются для всех шаблонов в цепочке extends."""
    from jinja2 import Environment, FileSystemLoader, DictLoader, ChoiceLoader, select_autoescape
    from models import ServerSetting
    tmpl_dir = os.path.join(_BASE_DIR, 'templates')
    overrides = {}
    for name in ('base.html', 'welcome_self.html', 'welcome_saas.html', 'deploy_error.html', 'restore_password.html'):
        ov = ServerSetting.get(f'email_tmpl_{name.replace(".html","")}', '')
        if ov:
            overrides[f'emails/{name}'] = ov
    env = Environment(
        loader=ChoiceLoader([DictLoader(overrides), FileSystemLoader(tmpl_dir)]),
        autoescape=select_autoescape(['html'])
    )
    tmpl = env.get_template(f'emails/{template_name}')
    field_ctx = {}
    tmpl_key = template_name.replace('.html', '')
    for fname in _EMAIL_TEMPLATE_FIELD_KEYS.get(template_name, []):
        val = ServerSetting.get(f'email_field_{tmpl_key}_{fname}', '')
        if val:
            field_ctx[f'f_{fname}'] = val
    for fname in _EMAIL_TEMPLATE_FIELD_KEYS.get('base.html', []):
        val = ServerSetting.get(f'email_field_base_{fname}', '')
        if val and f'f_{fname}' not in field_ctx:
            field_ctx[f'f_{fname}'] = val
    logo_url = ServerSetting.get('email_logo_url', '')
    if logo_url:
        field_ctx['f_logo_url'] = logo_url
    field_ctx.update(ctx)
    return tmpl.render(**field_ctx)


def _send_welcome_email(reg, admin_pass: str, base_domain: str):
    """Отправляет приветственное письмо клиенту."""
    from models import (License, Registration, ClientAccount,
                         AdminUser, ServerSetting, FeedbackItem,
                         FeedbackMessage, LicenseInstall)
    from extensions import db

    import os
    def _gs(k, env_k, d=''):
        try:
            v = ServerSetting.get(k)
            if v: return v
        except Exception:
            log.debug("suppressed exception", exc_info=True)
        return os.environ.get(env_k, d)

    smtp_server = _gs('smtp_server', 'SMTP_SERVER', '')
    if not smtp_server:
        log.info(f'SMTP не настроен, пропускаем письмо для {reg.admin_email}')
        return
    try:
        import smtplib
        from email.mime.multipart import MIMEMultipart
        from email.mime.text import MIMEText

        smtp_port    = int(_gs('smtp_port',      'SMTP_PORT',      '587'))
        smtp_user    = _gs('smtp_user',          'SMTP_USER',      '')
        smtp_pass    = _gs('smtp_pass',          'SMTP_PASS',      '')
        smtp_from    = _gs('smtp_from',          'SMTP_FROM',      f'noreply@{base_domain}')
        from_name    = _gs('smtp_from_name',     'SMTP_FROM_NAME', 'Учебный План 360°')

        is_self = getattr(reg, 'plan', '') == 'self_hosted'
        if is_self:
            url        = f'https://{base_domain}/login'
            url_label  = 'Личный кабинет'
            action_url = url
            note       = 'Дистрибутив для установки доступен в личном кабинете.'
            plan_label = 'Self-hosted (установка на вашем сервере)'
        else:
            url        = f'https://{reg.subdomain}.{base_domain}'
            url_label  = 'Адрес вашей системы'
            action_url = url + '/login'
            note       = 'Смените пароль при первом входе в систему.'
            plan_label = 'Облачный (SaaS)'

        cab_url = cab_note = None
        if not is_self:                                    # вход в личный кабинет — тот же email
            try:
                _cab_new = _ensure_client_account(reg, admin_pass)[1]
                cab_url = f'https://{base_domain}/login'
                cab_note = 'тот же email и пароль' if _cab_new else 'ваш email и прежний пароль от кабинета'
            except Exception:
                log.debug('client account on deploy', exc_info=True)
        body = ('Здравствуйте, ' + reg.admin_name + '!\n\n'
                'Ваш доступ к системе готов.\n\n'
                + url_label + ': ' + url + '\n'
                'Логин: ' + reg.admin_email + '\n'
                'Пароль: ' + admin_pass + '\n\n'
                + note + '\n\n'
                'Организация: ' + reg.org_name + '\n'
                'Тариф: ' + plan_label + '\n'
                + (('Личный кабинет: ' + cab_url + ' (' + cab_note + ')\n') if cab_url else '') + '\n'
                'С уважением,\n' + from_name + '\nhttps://' + base_domain)
        try:
            html_body = _render_email('welcome_self.html' if is_self else 'welcome_saas.html',
                base_domain=base_domain, admin_name=reg.admin_name,
                org_name=reg.org_name, url=url, url_label=url_label,
                action_url=action_url, admin_pass=admin_pass,
                login_value='admin' if is_self else reg.admin_email,
                plan_label=plan_label, note=note, lic_key=None, cabinet_url=cab_url, cabinet_note=cab_note)
        except Exception:
            html_body = None

        msg = MIMEMultipart('alternative')
        msg['From']    = formataddr((str(Header(from_name, 'utf-8')), smtp_from))
        msg['Reply-To'] = formataddr((str(Header(from_name, 'utf-8')), smtp_from))
        msg['To']      = reg.admin_email
        msg['Subject'] = f'Ваш доступ готов - {reg.org_name}'
        msg.attach(MIMEText(body, 'plain', 'utf-8'))
        if html_body:
            msg.attach(MIMEText(html_body, 'html', 'utf-8'))

        # Порт 465 - SSL, порт 587/25 - STARTTLS
        if smtp_port == 465:
            import ssl as _ssl
            ctx = _ssl.create_default_context()
            with smtplib.SMTP_SSL(smtp_server, smtp_port,
                                  timeout=15, context=ctx) as server:
                server.login(smtp_user, smtp_pass)
                server.send_message(msg)
        else:
            with smtplib.SMTP(smtp_server, smtp_port, timeout=15) as server:
                server.ehlo()
                server.starttls()
                server.ehlo()
                server.login(smtp_user, smtp_pass)
                server.send_message(msg)
        log.info(f'Welcome email sent to {reg.admin_email}')
    except Exception as e:
        log.warning(f'Email send failed: {e}')


# ══════════════════════════════════════════════════════════════════════════════
# УПРАВЛЕНИЕ ИНСТАНСАМИ
# ══════════════════════════════════════════════════════════════════════════════


def _create_client_account(email: str, name: str, password: str):
    """Создаёт или обновляет аккаунт клиента."""
    from models import (License, Registration, ClientAccount,
                         AdminUser, ServerSetting, FeedbackItem,
                         FeedbackMessage, LicenseInstall)
    from extensions import db

    try:
        acc = ClientAccount.query.filter_by(email=email.lower()).first()
        if not acc:
            acc = ClientAccount(email=email.lower(), name=name)
            db.session.add(acc)
        acc.set_password(password)
        acc.plain_password = None  # пароль в открытом виде больше не храним
        db.session.commit()
        log.info(f'Client account created/updated: {email}')
        return acc
    except Exception as e:
        db.session.rollback()
        log.error(f'_create_client_account error: {e}')
        return None


# ══════════════════════════════════════════════════════════════════════════════
# СИСТЕМА БЭКАПОВ
# ══════════════════════════════════════════════════════════════════════════════


def _backup_license_server(ts: str) -> str:
    """Бэкап License Server: БД + .env + templates + releases."""
    from models import (License, Registration, ClientAccount,
                         AdminUser, ServerSetting, FeedbackItem,
                         FeedbackMessage, LicenseInstall)
    from extensions import db

    import tarfile, shutil

    # Сбрасываем WAL в основной .db файл перед архивированием,
    # чтобы бэкап содержал все данные в одном консистентном файле
    try:
        db.session.execute(db.text('PRAGMA wal_checkpoint(TRUNCATE)'))
        db.session.commit()
    except Exception:
        log.debug('wal_checkpoint failed', exc_info=True)

    name     = f'license_server_{ts}.tar.gz'
    out_path = os.path.join(BACKUP_DIR, name)
    base_dir = os.path.dirname(os.path.abspath(__file__))

    EXCLUDE = {'backups', 'venv', '__pycache__', '.git'}
    try:
        with open(os.path.join(base_dir, 'release.json'), encoding='utf-8') as _rf:
            _cur_rel = json.load(_rf).get('file', '')
    except Exception:
        _cur_rel = ''

    def _bk_filter(ti):
        n = ti.name
        base = n.rsplit('/', 1)[-1]
        if base == 'release_ed25519.key':
            return None                      # закрытый ключ подписи релизов — только офлайн-копия
        if base.endswith('.log') or '.log.' in base or base == '__pycache__' or base.endswith('.pyc'):
            return None                      # логи и кеш не нужны в бэкапе
        if '/releases/' in n and ti.isfile() and _cur_rel and not base.startswith(_cur_rel):
            return None                      # из релизов — только текущий (+ его .sig)
        if n.startswith('license_server/instance/') and base.endswith(('.db', '-wal', '-shm', '-journal')):
            return None                      # базы добавляются ниже снимком
        return ti

    with _private_tar(out_path, 0o600) as tar:
        # Код LS
        for item in os.listdir(base_dir):
            if item in EXCLUDE:
                continue
            full = os.path.join(base_dir, item)
            tar.add(full, arcname=os.path.join('license_server', item), filter=_bk_filter)
        _ls_inst = os.path.join(base_dir, 'instance')
        if os.path.isdir(_ls_inst):
            for _f in sorted(os.listdir(_ls_inst)):
                if _f.endswith('.db'):
                    _tar_add_sqlite(tar, os.path.join(_ls_inst, _f), f'license_server/instance/{_f}')
        # nginx конфиги
        nginx_dir = '/etc/nginx/sites-enabled'
        if os.path.exists(nginx_dir):
            for f in os.listdir(nginx_dir):
                tar.add(os.path.join(nginx_dir, f),
                        arcname=os.path.join('nginx_configs', f))
        # systemd сервисы
        for f in os.listdir('/etc/systemd/system'):
            if f.startswith('schoolplan-') or f == 'license-server.service':
                tar.add(os.path.join('/etc/systemd/system', f),
                        arcname=os.path.join('systemd', f))
        # app_source_dir
        src_dir = os.environ.get('APP_SOURCE_DIR', '/opt/school_app_src')
        if os.path.exists(src_dir):
            for item in os.listdir(src_dir):
                if item in {'venv', 'instance', '__pycache__'}:
                    continue
                tar.add(os.path.join(src_dir, item),
                        arcname=os.path.join('school_app_src', item), filter=_bk_filter)
        # БД инстансов
        deploy_root = os.environ.get('DEPLOY_ROOT', '/opt/schoolplan')
        if os.path.exists(deploy_root):
            for sub in os.listdir(deploy_root):
                db_path = os.path.join(deploy_root, sub, 'instance', 'school.db')
                env_path = os.path.join(deploy_root, sub, '.env')
                if os.path.exists(db_path):
                    _tar_add_sqlite(tar, db_path, os.path.join('instances', sub, 'school.db'))
                if os.path.exists(env_path):
                    tar.add(env_path, arcname=os.path.join('instances', sub, '.env'))
                # Ключи шифрования и секреты
                enc_key = os.path.join(deploy_root, sub, 'instance', '.encryption_key')
                sec_key = os.path.join(deploy_root, sub, 'instance', '.secret_key')
                if os.path.exists(enc_key):
                    tar.add(enc_key, arcname=os.path.join('instances', sub, '.encryption_key'))
                if os.path.exists(sec_key):
                    tar.add(sec_key, arcname=os.path.join('instances', sub, '.secret_key'))
                # Файлы вложений переписки
                uploads_dir = os.path.join(deploy_root, sub, 'instance', 'uploads')
                if os.path.exists(uploads_dir):
                    tar.add(uploads_dir, arcname=os.path.join('instances', sub, 'uploads'))

        # БД Grafana (дашборды, datasource, пользователи)
        grafana_db = '/var/lib/grafana/grafana.db'
        if os.path.exists(grafana_db):
            tar.add(grafana_db, arcname='grafana/grafana.db')
        # Конфиги Prometheus и Alertmanager
        for pfile, aname in [
            ('/etc/prometheus/prometheus.yml', 'prometheus/prometheus.yml'),
            ('/etc/prometheus/alerts.yml', 'prometheus/alerts.yml'),
            ('/etc/alertmanager/alertmanager.yml', 'alertmanager/alertmanager.yml'),
        ]:
            if os.path.exists(pfile):
                tar.add(pfile, arcname=aname)
        # Ключ шифрования License Server
        ls_enc_key = os.path.join(base_dir, 'instance', '.encryption_key')
        if os.path.exists(ls_enc_key):
            tar.add(ls_enc_key, arcname='license_server/instance/.encryption_key')
        # crypto_utils.py если есть в app_source_dir
        cu_path = os.path.join(src_dir, 'crypto_utils.py')
        if os.path.exists(cu_path):
            tar.add(cu_path, arcname='school_app_src/crypto_utils.py')
        # Python requirements
        import subprocess, io, sys
        r = subprocess.run([sys.executable, '-m', 'pip', 'freeze'],
                           capture_output=True, text=True)
        req_data = r.stdout.encode()
        info = tarfile.TarInfo(name='ls_requirements.txt')
        info.size = len(req_data)
        tar.addfile(info, io.BytesIO(req_data))

    size = os.path.getsize(out_path) / 1024 / 1024
    log.info(f'License Server backup: {name} ({size:.1f} MB)')
    try:
        from backup_destinations import upload_backup
        log.info(f'Starting external upload for {out_path}')
        result = upload_backup(out_path)
        log.info(f'External upload done: {result}')
    except Exception as _e:
        log.warning(f'External backup upload skipped: {_e}')
    return out_path



def _backup_instance(subdomain: str, ts: str) -> str:
    """Бэкап инстанса SchoolPlan: instance/ + .env."""
    from models import (License, Registration, ClientAccount,
                         AdminUser, ServerSetting, FeedbackItem,
                         FeedbackMessage, LicenseInstall)
    from extensions import db

    import tarfile

    deploy_root = ServerSetting.get('deploy_root',
                  os.environ.get('DEPLOY_ROOT', '/opt/schoolplan'))
    inst_dir = os.path.join(deploy_root, subdomain)

    if not os.path.exists(inst_dir):
        raise FileNotFoundError(f'Instance dir not found: {inst_dir}')

    name     = f'instance_{subdomain}_{ts}.tar.gz'
    out_path = os.path.join(BACKUP_DIR, name)

    EXCLUDE = {'venv', '__pycache__', '.git',
               'backups'}  # homework_bk_3734: uploads — ниже, только работы студентов  # uploads могут быть большими

    # Сбрасываем WAL школьной БД в основной .db файл перед архивированием
    school_db = os.path.join(inst_dir, "instance", "school.db")
    if os.path.exists(school_db):
        try:
            import sqlite3 as _sqlite3
            _conn = _sqlite3.connect(school_db)
            _conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            _conn.close()
        except Exception:
            log.debug(f"wal_checkpoint failed for {subdomain}", exc_info=True)

    with _private_tar(out_path, 0o640) as tar:
        # .env
        env_file = os.path.join(inst_dir, '.env')
        if os.path.exists(env_file):
            tar.add(env_file, arcname=f'{subdomain}/.env')
        # instance/ (БД, логи)
        inst_data = os.path.join(inst_dir, 'instance')
        if os.path.exists(inst_data):
            for root_dir, dirs, files in os.walk(inst_data):
                # homework_bk_3734: из uploads в копию идут только работы студентов (instance/uploads/homework)
                _hw_rd = os.path.relpath(root_dir, inst_data).replace(os.sep, '/')
                if 'uploads' in dirs and _hw_rd != 'instance':
                    dirs.remove('uploads')
                if _hw_rd == 'instance/uploads':
                    files[:] = []
                    dirs[:] = [d for d in dirs if d == 'homework']
                    if dirs:
                        _hw_sz = sum(os.path.getsize(os.path.join(_r, _f)) for _r, _d, _fs in os.walk(os.path.join(root_dir, 'homework')) for _f in _fs)
                        if _hw_sz > 3 * 1024 ** 3:
                            dirs[:] = []
                            log.warning(f'Копия {inst_data}: работы студентов {_hw_sz // 1024 ** 2} МБ — больше 3 ГБ, не включены')
                dirs[:] = [d for d in dirs if d not in EXCLUDE]
                for f in files:
                    fp = os.path.join(root_dir, f)
                    rel = os.path.relpath(fp, inst_dir)
                    if rel in ('instance/school.db-wal', 'instance/school.db-shm', 'instance/school.db-journal'):
                        continue                                        # wal_fix_3729: они уже в снимке
                    if rel == 'instance/school.db':
                        _tar_add_sqlite(tar, fp, f'{subdomain}/{rel}')  # консистентный снимок, и в режиме WAL
                        continue
                    _tar_add_file(tar, fp, f'{subdomain}/{rel}')

    size = os.path.getsize(out_path) / 1024 / 1024
    log.info(f'Instance backup: {name} ({size:.1f} MB)')
    try:
        from backup_destinations import upload_backup
        upload_backup(out_path)
    except Exception as _e:
        log.warning(f'External backup upload skipped: {_e}')
    return out_path




def _update_instance(subdomain: str, force: bool = False, flask_app=None):
    import tarfile, time as _t, json as _j, urllib.request as _ul, subprocess
    # Не запускать если уже идёт обновление
    existing = _update_jobs.get(subdomain, {})
    if existing.get('status') == 'running':
        log.info(f'Update already running for {subdomain} - skip')
        return

    job = {'status': 'running', 'log': [], 'started_at': datetime.now().isoformat()}
    _update_jobs[subdomain] = job
    def lg(m):
        job['log'].append(m)
        log.info(f'[upd:{subdomain}] {m}')
    try:
        with (flask_app or current_app._get_current_object()).app_context():
            from models import Registration, ServerSetting, License
            from extensions import db
            deploy_root = ServerSetting.get('deploy_root',
                          os.environ.get('DEPLOY_ROOT', '/opt/schoolplan'))
            inst_dir = os.path.join(deploy_root, subdomain)
            if not os.path.exists(inst_dir):
                reg_obj = Registration.query.filter_by(subdomain=subdomain).first()
                if reg_obj and reg_obj.plan != 'cloud':
                    lg(f'Пропуск: план {reg_obj.plan} не требует обновления')
                    job['status'] = 'skipped'
                    return
                raise FileNotFoundError(f'Dir not found: {inst_dir}')
            rel = _j.load(open(os.path.join(
                os.path.dirname(os.path.abspath(__file__)), 'release.json')))
            latest  = rel.get('version', '')
            dl_file = rel.get('file', f'school_app_v{latest}.tar.gz')
            lg(f'Latest: {latest}')
            current = '0.0.0'
            try:
                for line in open(os.path.join(inst_dir, 'version.py')):
                    if line.startswith('VERSION'):
                        current = line.split('=')[1].strip().strip("\"' ")
                        break
            except Exception:
                log.debug("suppressed exception", exc_info=True)
            lg(f'Current: {current}')
            if current == latest and not force:
                lg(f'Already up to date: {latest}')
                job['status'] = 'skipped'
                return
            if force and current == latest:
                lg(f'Force reinstall: {latest}')
            ts = datetime.now().strftime('%Y%m%d_%H%M%S')
            _backup_instance(subdomain, ts)
            lg('Backup done')
            port   = int(os.environ.get('PORT', 5001))
            dl_url = f'http://127.0.0.1:{port}/releases/{dl_file}'
            tmp    = f'/tmp/upd_{subdomain}_{ts}.tar.gz'
            _ul.urlretrieve(dl_url, tmp)
            lg(f'Downloaded: {os.path.getsize(tmp)//1024} KB')
            with tarfile.open(tmp, 'r:gz') as tar:
                names = [m.name for m in tar.getmembers() if m.isfile()]
            app_py = next((n for n in names if n.endswith('/app.py')), '')
            prefix = app_py[:-len('app.py')] if app_py else ''
            SKIP = {'.env', 'instance', 'venv', '__pycache__'}
            cnt = 0
            with tarfile.open(tmp, 'r:gz') as tar:
                for member in _safe_tar_members(tar):
                    n = member.name
                    if prefix and n.startswith(prefix):
                        n = n[len(prefix):]
                    n = n.lstrip('./')
                    if not n or n.split('/')[0] in SKIP:
                        continue
                    member.name = n
                    try:
                        try:
                            tar.extract(member, inst_dir, filter='data')
                        except TypeError:  # элемент уже прошёл _safe_tar_members
                            tar.extract(member, inst_dir)
                        cnt += 1
                    except Exception:
                        log.debug("suppressed exception", exc_info=True)
            os.unlink(tmp)
            lg(f'Extracted: {cnt} files')
            pip = os.path.join(inst_dir, 'venv', 'bin', 'pip')
            req = os.path.join(inst_dir, 'requirements.txt')
            if os.path.exists(pip) and os.path.exists(req):
                subprocess.run([pip, 'install', '-r', req, '-q', '--no-cache-dir'],
                               capture_output=True, timeout=300)
                lg('Dependencies updated')
            # Обновляем version.py с новой версией
            try:
                vpy = os.path.join(inst_dir, 'version.py')
                if os.path.exists(vpy):
                    with open(vpy) as _vf:
                        vlines = _vf.readlines()
                    new_vlines = []
                    for _vl in vlines:
                        if _vl.startswith('VERSION ') or _vl.startswith('VERSION='):
                            new_vlines.append(f'VERSION       = "{latest}"\n')
                        elif _vl.startswith('VERSION_DATE'):
                            from datetime import date as _d
                            new_vlines.append(f'VERSION_DATE  = "{_d.today().isoformat()}"\n')
                        else:
                            new_vlines.append(_vl)
                    with open(vpy, 'w') as _vf:
                        _vf.writelines(new_vlines)
            except Exception as _ve:
                log.warning(f'version.py update failed: {_ve}')
            py  = os.path.join(inst_dir, 'venv', 'bin', 'python')
            env = os.path.join(inst_dir, '.env')
            mig = (
                "import sys,os,glob\n"
                f"sys.path.insert(0,{repr(inst_dir)})\n"
                f"[os.environ.__setitem__(k.strip(),v.strip()) for line in open({repr(env)}) "
                "if line.strip() and not line.startswith('#') and '=' in line "
                "for k,_,v in [line.strip().partition('=')]]\n"
                "from app import create_app;from extensions import db\n"
                "a=create_app();ctx=a.app_context();ctx.push();db.create_all()\n"
                # Запускаем файлы из migrations/ по порядку
                f"mig_dir=os.path.join({repr(inst_dir)},'migrations')\n"
                "for f in sorted(glob.glob(os.path.join(mig_dir,'*.py'))):\n"
                "    try:\n"
                "        exec(open(f).read())\n"
                "    except Exception as e:\n"
                "        print(f'skip {f}: {e}')\n"
                "print('OK')\n"
            )
            # upd_fix_3726: служба инстанса держит базу — останавливаем её на время миграций
            _svc0 = f'schoolplan-{subdomain}'
            try:
                subprocess.run(['systemctl', 'stop', _svc0], timeout=60)
            except Exception:
                log.debug("suppressed exception", exc_info=True)
            _idir = os.path.join(inst_dir, 'instance')
            try:
                _own = os.stat(_idir)
            except Exception:
                _own = None
            try:
                r = subprocess.run([py,'-c',mig], capture_output=True, text=True, timeout=300)
            except subprocess.TimeoutExpired:
                r = subprocess.CompletedProcess([py], 1, '', 'timeout 300 s')
            if _own is not None:
                try:
                    subprocess.run(['chown', '-R', f'{_own.st_uid}:{_own.st_gid}', _idir], timeout=60)
                except Exception:
                    log.debug("suppressed exception", exc_info=True)
            lg('Migrations: ' + ('OK' if 'OK' in r.stdout else r.stderr[:80]))
            svc = f'schoolplan-{subdomain}'
            try:
                subprocess.run(['systemctl','restart',svc], check=True, timeout=60)
                _t.sleep(2)
                r2 = subprocess.run(['systemctl','is-active',svc],
                                    capture_output=True, text=True, timeout=30)
                lg(f'Service {svc}: {r2.stdout.strip()}')
            except Exception as e:
                lg(f'Restart warning: {e}')
            lg(f'Done: {current} -> {latest}')
            job['status'] = 'done'
            try:
                with current_app._get_current_object().app_context():
                    reg2 = Registration.query.filter_by(subdomain=subdomain).first()
                    changelog = rel.get('changelog') or rel.get('release_notes') or ''
                    notify_update_done(subdomain, reg2.org_name if reg2 else subdomain,
                                       current, latest, changelog=changelog)
            except Exception:
                log.debug("suppressed exception", exc_info=True)
    except Exception as e:
        lg(f'ERROR: {e}')
        job['status'] = 'error'
        log.error(f'_update_instance {subdomain}: {e}', exc_info=True)
        try:
            with current_app._get_current_object().app_context():
                reg2 = Registration.query.filter_by(subdomain=subdomain).first()
                notify_update_failed(subdomain,
                                     reg2.org_name if reg2 else subdomain, str(e))
        except Exception:
            log.debug("suppressed exception", exc_info=True)



def _start_backup_scheduler(flask_app=None):
    """Планировщик автоматических бэкапов по расписанию из ServerSetting."""
    import threading, time as _t
    def _loop():
        _t.sleep(60)
        last_run_date = None
        while True:
            try:
                _ctx = (flask_app or current_app._get_current_object()).app_context()
                _ctx.push()
                try:
                    from models import ServerSetting
                    if ServerSetting.get('auto_backup_enabled', 'false') != 'true':
                        _ctx.pop()
                        _t.sleep(300)
                        continue
                    backup_time = ServerSetting.get('auto_backup_time', '02:00')
                    h, m = map(int, backup_time.split(':'))
                    now   = datetime.now()
                    today = now.date()
                    # Проверяем день недели (1=Пн, 7=Вс)
                    backup_days = ServerSetting.get('auto_backup_days', '1,2,3,4,5,6,7').split(',')
                    today_weekday = str(now.isoweekday())  # 1=Пн, 7=Вс
                    if now.hour == h and now.minute == m and last_run_date != today and today_weekday in backup_days:
                        last_run_date = today
                        log.info('[AutoBackup] Запуск автоматического бэкапа...')
                        try:
                            ts = datetime.now().strftime('%Y%m%d_%H%M%S')
                            backup_path = _backup_license_server(ts)
                            log.info(f'[AutoBackup] ✅ Бэкап создан: {backup_path}')
                            # Удаляем старые бэкапы по retention
                            retention = int(ServerSetting.get('auto_backup_retention', '14') or '14')
                            if retention > 0:
                                import glob
                                backup_files = sorted(glob.glob(os.path.join(BACKUP_DIR, 'license_server_*.tar.gz')))
                                while len(backup_files) > retention:
                                    old_file = backup_files.pop(0)
                                    os.remove(old_file)
                                    log.info(f'[AutoBackup] Удалён старый бэкап: {old_file}')
                        except Exception as e:
                            log.error(f'[AutoBackup] ❌ Ошибка: {e}', exc_info=True)
                finally:
                    try:
                        _ctx.pop()
                    except Exception:
                        pass
            except Exception as e:
                log.error(f'[BackupScheduler] {e}', exc_info=True)
            _t.sleep(55)
    t = threading.Thread(target=_loop, daemon=True, name='backup-scheduler')
    t.start()
    log.info('Backup scheduler started')


def _send_telegram(message: str):
    """Отправляет уведомление в Telegram если настроен бот."""
    try:
        from models import ServerSetting
        token = ServerSetting.get('telegram_bot_token', '')
        chat_id = ServerSetting.get('telegram_chat_id', '')
        if not token or not chat_id:
            return
        import urllib.request, json as _json
        url = f'https://api.telegram.org/bot{token}/sendMessage'
        data = _json.dumps({'chat_id': chat_id, 'text': message, 'parse_mode': 'HTML'}).encode()
        req = urllib.request.Request(url, data=data, headers={'Content-Type': 'application/json'})
        urllib.request.urlopen(req, timeout=10)
    except Exception as e:
        log.debug(f'[Telegram] {e}')


def _start_auto_update_scheduler(flask_app=None):
    log.info(f"_start_auto_update_scheduler flask_app={flask_app}")
    import threading, time as _t
    def _loop():
        _t.sleep(30)
        last_run_date = None
        while True:
            try:
                _ctx = (flask_app or current_app._get_current_object()).app_context()
                _ctx.push()
                try:
                    from models import ServerSetting, Registration
                    if ServerSetting.get('auto_update_enabled') != 'true':
                        _ctx.pop()
                        _t.sleep(300)
                        continue
                    h, m = map(int, ServerSetting.get('auto_update_time','03:00').split(':'))
                    now   = datetime.now()
                    today = now.date()
                    if now.hour == h and now.minute == m and last_run_date != today:
                        last_run_date = today
                        plans = ServerSetting.get('auto_update_plans','cloud').split(',')
                        regs  = Registration.query.filter(
                            Registration.status == 'active',
                            Registration.plan.in_(plans)
                        ).all()
                        log.info(f'Auto-update: {len(regs)} instances')
                        for reg in regs:
                            threading.Thread(target=_update_instance,
                                             args=(reg.subdomain, False, flask_app), daemon=True).start()
                            _t.sleep(10)
                    _t.sleep(55)
                finally:
                    try: _ctx.pop()
                    except: pass
            except Exception as e:
                log.error(f'_start_auto_update_scheduler (line 969): {e}', exc_info=True)
                _t.sleep(60)
    threading.Thread(target=_loop, daemon=True).start()
    log.info('Auto-update scheduler started')



def _send_email(to: str, subject: str, body: str, html: str = None):
    """Универсальная отправка email."""
    import time as _time
    _cache_key = f'{to}:{subject}'
    with _email_lock:
        _now = _time.time()
        # Чистим кэш старше 60 сек
        expired = {k for k in list(_email_sent_cache) if ':' in k and False}
        # Проверяем дубль
        if _cache_key in _email_sent_cache:
            log.debug(f'Email deduplicated: {subject} → {to}')
            return False
        _email_sent_cache.add(_cache_key)
    import threading
    def _cleanup():
        _time.sleep(60)
        _email_sent_cache.discard(_cache_key)
    threading.Thread(target=_cleanup, daemon=True).start()
    from models import (License, Registration, ClientAccount,
                         AdminUser, ServerSetting, FeedbackItem,
                         FeedbackMessage, LicenseInstall)
    from extensions import db

    import smtplib
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText

    smtp_server = ServerSetting.get('smtp_server', os.environ.get('SMTP_SERVER', ''))
    if not smtp_server:
        log.warning(f'SMTP не настроен, письмо не отправлено: {subject}')
        return False
    try:
        smtp_port = int(ServerSetting.get('smtp_port', os.environ.get('SMTP_PORT', '587')))
        smtp_user = ServerSetting.get('smtp_user', os.environ.get('SMTP_USER', ''))
        smtp_pass = ServerSetting.get('smtp_pass', os.environ.get('SMTP_PASS', ''))
        smtp_from = ServerSetting.get('smtp_from', smtp_user)

        msg = MIMEMultipart('alternative')
        _fn = ServerSetting.get('smtp_from_name', '') or 'Учебный План 360°'
        msg['From']    = formataddr((str(Header(_fn, 'utf-8')), smtp_from))
        _rt = ServerSetting.get('smtp_from_support', '')
        if _rt:
            msg['Reply-To'] = _rt                     # ответ клиента уходит в поддержку, а не на noreply
        msg['To']      = to
        msg['Subject'] = subject
        msg.attach(MIMEText(body, 'plain', 'utf-8'))
        if html:
            msg.attach(MIMEText(html, 'html', 'utf-8'))

        if smtp_port == 465:
            import ssl as _ssl
            with smtplib.SMTP_SSL(smtp_server, smtp_port,
                                  timeout=15, context=_ssl.create_default_context()) as srv:
                srv.login(smtp_user, smtp_pass)
                srv.send_message(msg)
        else:
            with smtplib.SMTP(smtp_server, smtp_port, timeout=15) as srv:
                srv.ehlo(); srv.starttls(); srv.ehlo()
                srv.login(smtp_user, smtp_pass)
                srv.send_message(msg)
        log.info(f'Email sent: {subject} → {to}')
        return True
    except Exception as e:
        log.error(f'Email error ({subject}): {e}')
        return False



def _send_telegram(text: str):
    """Telegram отключён — функция оставлена как заглушка для совместимости вызовов."""
    return False


def _send_telegram_disabled(text: str):
    """Прежняя реализация отправки в Telegram (не используется)."""
    from models import (License, Registration, ClientAccount,
                         AdminUser, ServerSetting, FeedbackItem,
                         FeedbackMessage, LicenseInstall)
    from extensions import db

    import urllib.request as _ul, json as _j
    token   = ServerSetting.get('telegram_bot_token', os.environ.get('TELEGRAM_BOT_TOKEN', ''))
    chat_id = ServerSetting.get('telegram_chat_id',   os.environ.get('TELEGRAM_CHAT_ID', ''))
    if not token or not chat_id:
        return False
    try:
        payload = _j.dumps({'chat_id': chat_id, 'text': text,
                            'parse_mode': 'Markdown'}).encode('utf-8')
        req = _ul.Request(
            f'https://api.telegram.org/bot{token}/sendMessage',
            data=payload,
            headers={'Content-Type': 'application/json'}
        )
        with _ul.urlopen(req, timeout=10) as r:
            result = _j.loads(r.read())
        if result.get('ok'):
            log.info(f'Telegram sent: {text[:50]}...')
            return True
    except Exception as e:
        log.error(f'Telegram error: {e}')
    return False



def _notify(subject: str, email_body: str, telegram_text: str = None,
            to_email: str = None, html: str = None, category: str = None):
    """
    Отправляет оповещение через email и/или Telegram.
    to_email - клиентский адрес. Если None - шлём только оператору.
    """
    from models import (License, Registration, ClientAccount,
                         AdminUser, ServerSetting, FeedbackItem,
                         FeedbackMessage, LicenseInstall)
    from extensions import db

    operator_email = ServerSetting.get('operator_email',
                     os.environ.get('OPERATOR_EMAIL', ''))


    # Клиенту
    if to_email:
        _send_email(to_email, subject, email_body, html)
    # Проверяем, включён ли этот тип уведомлений для оператора/Telegram
    if category and ServerSetting.get(f"notify_{category}", "true") == "false":
        return

    # Оператору
    if operator_email and operator_email != to_email:
        op_body = '[Оператору]\n\n' + email_body
        op_html = html if html else None
        _send_email(operator_email, f'[ADMIN] {subject}', op_body, op_html)

    # Telegram
    tg = telegram_text or ('*' + subject + '*\n\n' + email_body[:300])
    _send_telegram(tg)


# ── Конкретные типы уведомлений ────────────────────────────────────────────────


def _start_license_expiry_scheduler(flask_app=None):
    """Проверяет истечение лицензий каждый день в 9:00."""
    from models import (License, Registration, ClientAccount,
                         AdminUser, ServerSetting, FeedbackItem,
                         FeedbackMessage, LicenseInstall)
    from extensions import db

    import threading, time as _t
    from datetime import date

    def _loop():
        _t.sleep(60)
        last_run = None
        while True:
            try:
                now = datetime.now()
                today = now.date()
                if now.hour == 9 and now.minute == 0 and last_run != today:
                    last_run = today
                    with (flask_app or current_app._get_current_object()).app_context():
                        regs = Registration.query.filter_by(status='active').all()
                        for reg in regs:
                            lic = License.query.get(reg.license_id) if reg.license_id else None
                            if not lic or not lic.expires_at:
                                continue
                            expires = lic.expires_at.date() if hasattr(lic.expires_at, 'date') else lic.expires_at
                            days_left = (expires - today).days
                            if days_left in (30, 14, 7, 3, 1):
                                notify_license_expiring(reg, days_left)
                                log.info(f'License expiry notice: {reg.subdomain} ({days_left}d)')
                _t.sleep(55)
            except Exception as e:
                log.error(f'license_expiry_scheduler: {e}')
                _t.sleep(60)

    threading.Thread(target=_loop, daemon=True).start()
    log.info('License expiry scheduler started')


# ── Мониторинг инстансов ──────────────────────────────────────────────────────




def notify_instance_down(subdomain, org_name):
    """Уведомление о недоступности инстанса."""
    try:
        _notify(
            f'Инстанс {subdomain} недоступен',
            f'Инстанс {subdomain} ({org_name}) не отвечает.',
            telegram_text=f'🔴 Инстанс *{subdomain}* недоступен\n{org_name}',
            category='monitor'
        )
    except Exception as e:
        log.warning(f'notify_instance_down: {e}')


def notify_instance_restored(subdomain, org_name):
    """Уведомление о восстановлении инстанса."""
    try:
        _notify(
            f'Инстанс {subdomain} восстановлен',
            f'Инстанс {subdomain} ({org_name}) снова доступен.',
            telegram_text=f'🟢 Инстанс *{subdomain}* восстановлен\n{org_name}',
            category='monitor'
        )
    except Exception as e:
        log.warning(f'notify_instance_restored: {e}')


def notify_license_expiring(reg, days_left):
    """Клиенту — письмо от поддержки; оператору — короткая заметка."""
    try:
        bd = _mail_base_domain()
        if reg.admin_email:
            text, html = _brand_email(
                f'Лицензия заканчивается через {days_left} дн.',
                intro=f'Здравствуйте, {reg.admin_name}! Срок лицензии {_q(reg.org_name)} на Учебный План 360° подходит к концу.',
                rows=[('Осталось', f'{days_left} дн.'), ('Организация', reg.org_name)],
                note='Чтобы продлить, просто ответьте на это письмо или напишите нам из личного кабинета.',
                button=('Личный кабинет', f'https://{bd}/login'), tone='warning')
            _send_support_email(reg.admin_email, f'Лицензия заканчивается через {days_left} дн. — {reg.org_name}', text, html)
        _notify(f'Лицензия истекает через {days_left} дн. — {reg.org_name}',
                f'Лицензия {_q(reg.org_name)} ({reg.subdomain}) истекает через {days_left} дн.\n'
                f'Клиенту отправлено письмо: {reg.admin_email or "— нет email"}',
                telegram_text=f'⚠️ Лицензия *{reg.org_name}* истекает через {days_left} дн.',
                category='license')
    except Exception as e:
        log.warning(f'notify_license_expiring: {e}')

def notify_update_done(subdomain, org_name, old_ver, new_ver, changelog=''):
    """Клиенту — только если у версии заполнен список «Что нового». Об успешных обновлениях оператору не пишем."""
    try:
        items = _changelog_items(changelog)
        if not items:
            log.info(f'Обновление {subdomain} {old_ver} → {new_ver}: без описания — письмо клиенту не отправлено')
            return
        from models import Registration
        reg = Registration.query.filter_by(subdomain=subdomain).first()
        if not reg or not reg.admin_email:
            return
        bd = _mail_base_domain()
        text, html = _brand_email(
            f'Что нового в версии {new_ver}',
            intro=f'Система {_q(org_name)} обновлена до версии {new_ver}. Данные и настройки на месте.',
            items=items, button=('Открыть систему', f'https://{subdomain}.{bd}'), tone='success')
        _send_email(reg.admin_email, f'Что нового в Учебном Плане 360° — версия {new_ver}', text, html)
    except Exception as e:
        log.warning(f'notify_update_done: {e}')

def notify_update_failed(subdomain, org_name, error):
    """Уведомление об ошибке обновления."""
    try:
        _notify(
            f'Ошибка обновления {subdomain}',
            f'{subdomain} ({org_name}) не удалось обновить: {error}',
            telegram_text=f'❌ Ошибка обновления *{subdomain}*\n{error[:100]}',
            category='update'
        )
    except Exception as e:
        log.warning(f'notify_update_failed: {e}')


def notify_new_registration(reg):
    """Оператору — новая регистрация."""
    try:
        bd = _mail_base_domain()
        plan = {'cloud': 'облако', 'self_hosted': 'на своём сервере'}.get(reg.plan, reg.plan)
        kind = {'spo': 'СПО', 'vuz': 'вуз'}.get(reg.institution_type, reg.institution_type or '—')
        body = (f'Организация: {reg.org_name}\nТип: {kind}\nТариф: {plan}\n'
                f'Контакт: {reg.admin_name}, {reg.admin_email}\n'
                + (f'Адрес: https://{reg.subdomain}.{bd}\n' if reg.plan == 'cloud' else '')
                + f'\nАдминка: https://{bd}/admin/instances')
        _notify(f'Новая регистрация: {reg.org_name}', body,
                telegram_text=f'📝 Новая регистрация\n*{reg.org_name}*\n{reg.admin_email}')
    except Exception as e:
        log.warning(f'notify_new_registration: {e}')

def _start_instance_monitor(flask_app=None):
    """Проверяет доступность инстансов каждые 5 минут."""
    from models import (License, Registration, ClientAccount,
                         AdminUser, ServerSetting, FeedbackItem,
                         FeedbackMessage, LicenseInstall)
    from extensions import db

    import threading, time as _t

    def _check():
        _t.sleep(120)  # ждём старта
        while True:
            try:
                import subprocess as _sp
                with (flask_app or current_app._get_current_object()).app_context():
                    regs = Registration.query.filter_by(status='active').all()
                    for reg in regs:
                        # Мониторим только облачные инстансы — self_hosted на серверах клиентов
                        if reg.plan in ('self_hosted', 'license_only'):
                            continue
                        svc = f'schoolplan-{reg.subdomain}'
                        r = _sp.run(['systemctl', 'is-active', svc],
                                           capture_output=True, text=True, timeout=3)
                        is_active = r.stdout.strip() == 'active'
                        prev = _instance_states.get(reg.subdomain)

                        if not is_active and prev != 'down':
                            _instance_states[reg.subdomain] = 'down'
                            # Проверяем БД чтобы не дублировать между воркерами
                            flag_key = f'monitor_down_{reg.subdomain}'
                            already = ServerSetting.get(flag_key, '')
                            if already != 'notified':
                                s_flag = ServerSetting.query.filter_by(key=flag_key).first()
                                if not s_flag:
                                    from extensions import db as _db
                                    _db.session.add(ServerSetting(key=flag_key, value='notified'))
                                    _db.session.commit()
                                    notify_instance_down(reg.subdomain, reg.org_name)
                        elif is_active and prev == 'down':
                            _instance_states[reg.subdomain] = 'up'
                            # Сбрасываем флаг
                            flag_key = f'monitor_down_{reg.subdomain}'
                            s_flag = ServerSetting.query.filter_by(key=flag_key).first()
                            if s_flag:
                                from extensions import db as _db
                                _db.session.delete(s_flag)
                                _db.session.commit()
                            notify_instance_restored(reg.subdomain, reg.org_name)
                        elif is_active:
                            _instance_states[reg.subdomain] = 'up'
                _t.sleep(300)  # каждые 5 мин
            except Exception as e:
                log.error(f'instance_monitor: {e}')
                _t.sleep(60)

    threading.Thread(target=_check, daemon=True).start()
    log.info('Instance monitor started')


_SUBDOMAIN_SAFE = re.compile(r'^[a-z0-9]([a-z0-9-]{0,40}[a-z0-9])?$')


def _teardown_instance_artifacts(subdomain, base_domain=None):
    """Убирает всё, что создаёт развёртывание, кроме записей в базе: службу systemd, nginx-конфиг,
    сертификат Let's Encrypt, каталог системы, пользователя ОС. Для системы, которой никогда не было,
    просто ничего не найдёт. Возвращает (что удалено: list, ошибки: list)."""
    import subprocess, shutil
    if not subdomain or not _SUBDOMAIN_SAFE.match(subdomain):
        raise ValueError(f'недопустимое имя поддомена: {subdomain!r}')
    removed, errors = [], []

    def run(cmd, timeout=15):
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)

    # 1. служба: остановить, отключить, удалить unit (и каталог drop-in)
    svc = f'schoolplan-{subdomain}'
    try:
        if run(['systemctl', 'is-active', svc], 5).stdout.strip() in ('active', 'activating', 'deactivating'):
            run(['systemctl', 'stop', svc], 60)
            removed.append('служба остановлена')
        if run(['systemctl', 'is-enabled', svc], 5).stdout.strip() in ('enabled', 'enabled-runtime', 'static'):
            run(['systemctl', 'disable', svc], 15)
        reload_units = False
        unit = f'/etc/systemd/system/{svc}.service'
        if os.path.exists(unit):
            os.unlink(unit); removed.append('unit systemd'); reload_units = True
        if os.path.isdir(unit + '.d'):
            shutil.rmtree(unit + '.d'); reload_units = True
        if reload_units:
            run(['systemctl', 'daemon-reload'], 15)
    except Exception as e:
        errors.append(f'служба: {e}')

    # 2. nginx (до удаления сертификата: конфиг ссылается на него)
    try:
        had = False
        for p in (f'/etc/nginx/sites-enabled/{subdomain}', f'/etc/nginx/sites-available/{subdomain}'):
            if os.path.lexists(p):
                os.unlink(p); had = True
        if had:
            removed.append('конфиг nginx')
            run(['systemctl', 'reload', 'nginx'], 15)
    except Exception as e:
        errors.append(f'nginx: {e}')

    # 3. сертификат Let's Encrypt (имя сертификата = полное имя поддомена)
    try:
        bd = base_domain or os.environ.get('BASE_DOMAIN', 'example.ru')
        fqdn = f'{subdomain}.{bd}'
        le = os.environ.get('LETSENCRYPT_DIR', '/etc/letsencrypt')
        if os.path.isdir(os.path.join(le, 'live', fqdn)) or os.path.exists(os.path.join(le, 'renewal', fqdn + '.conf')):
            r = run(['certbot', 'delete', '--cert-name', fqdn, '--non-interactive'], 120)
            if r.returncode == 0:
                removed.append(f'сертификат {fqdn}')
            else:
                errors.append('certbot delete: ' + ((r.stderr or r.stdout or '').strip()[:200] or f'код {r.returncode}'))
    except Exception as e:
        errors.append(f'сертификат: {e}')

    # 4. каталог системы (база, загрузки, виртуальное окружение)
    try:
        inst_dir = os.path.join(os.environ.get('DEPLOY_ROOT', '/opt/schoolplan'), subdomain)
        if os.path.isdir(inst_dir):
            shutil.rmtree(inst_dir)
            removed.append('каталог системы')
        elif os.path.lexists(inst_dir):
            os.unlink(inst_dir)
    except Exception as e:
        errors.append(f'каталог: {e}')

    # 5. пользователь ОС (создаётся при переводе системы на отдельного пользователя; имя усечено до 28 знаков)
    try:
        user = 'sp-' + subdomain[:28]
        if run(['id', '-u', user], 5).returncode == 0:
            r = run(['userdel', user], 20)
            if r.returncode == 0:
                removed.append(f'пользователь {user}')
            else:
                errors.append('userdel: ' + ((r.stderr or r.stdout or '').strip()[:200] or f'код {r.returncode}'))
    except Exception as e:
        errors.append(f'пользователь: {e}')
    return removed, errors


def _purge_registration(reg, delete_client=True, strict=False):
    """
    Полное удаление регистрации и всех связанных артефактов: служба, nginx, сертификат Let's Encrypt,
    каталог системы, пользователь ОС, License/LicenseInstall и (по умолчанию) ClientAccount.
    Используется из админки, планировщика автоудаления по запросу 152-ФЗ и автоудаления неподтверждённых заявок.
    strict=True: если какой-то артефакт убрать не удалось, запись в базе остаётся (повторим при следующем запуске).
    Возвращает (ok: bool, message: str).
    """
    from models import License, LicenseInstall, ClientAccount, Registration, ServerSetting
    from extensions import db

    subdomain = reg.subdomain
    try:
        removed, errors = _teardown_instance_artifacts(subdomain)
    except ValueError as e:
        removed, errors = [], [str(e)]
    if errors and strict:
        db.session.rollback()
        return False, f'Не удалось полностью убрать {subdomain}: ' + '; '.join(errors)

    # Удалить License/LicenseInstall
    if reg.license_id:
        lic = License.query.get(reg.license_id)
        if lic:
            LicenseInstall.query.filter_by(license_id=lic.id).delete()
            db.session.delete(lic)

    # Удалить ClientAccount — только если за этим адресом не осталось других систем
    if delete_client and reg.admin_email:
        others = Registration.query.filter(Registration.admin_email == reg.admin_email, Registration.id != reg.id).count()
        client = ClientAccount.query.filter_by(email=reg.admin_email).first()
        if client and others == 0:
            db.session.delete(client)

    # служебные записи этой системы
    for key in (f'monitor_down_{subdomain}', f'deploy_started_{reg.id}'):
        ServerSetting.query.filter_by(key=key).delete()

    org_name = reg.org_name
    db.session.delete(reg)
    db.session.commit()

    msg = f'Удалена регистрация {subdomain} ({org_name})'
    if removed:
        msg += ': ' + ', '.join(removed)
    if errors:
        msg += ' — предупреждения: ' + '; '.join(errors)
        log.warning(f'Удаление {subdomain}: {"; ".join(errors)}')
    return True, msg


def _start_deletion_scheduler(flask_app=None):
    """
    Проверяет раз в час регистрации с deletion_requested_at старше 30 дней
    (152-ФЗ, право на удаление по запросу клиента) и выполняет полное удаление.
    """
    import threading, time as _t
    from datetime import timedelta

    def _loop():
        _t.sleep(60)  # ждём старта приложения
        while True:
            try:
                _ctx = (flask_app or current_app._get_current_object()).app_context()
                _ctx.push()
                try:
                    from models import Registration
                    cutoff = datetime.now(timezone.utc) - timedelta(days=30)
                    pending = Registration.query.filter(
                        Registration.deletion_requested_at.isnot(None),
                        Registration.deletion_requested_at <= cutoff,
                    ).all()
                    for reg in pending:
                        try:
                            subdomain = reg.subdomain
                            org_name  = reg.org_name
                            ok, msg = _purge_registration(reg)
                            log.info(f'Автоудаление (152-ФЗ, 30 дней): {msg}')
                            try:
                                _notify(
                                    subject=f'Данные удалены по запросу (152-ФЗ): {subdomain}',
                                    email_body=f'Автоматическое удаление по истечении 30 дней '
                                               f'с момента запроса клиента.\n{msg}',
                                    telegram_text=f'🗑️ Автоудаление по 152-ФЗ: *{subdomain}* '
                                                   f'({org_name})',
                                    category='backup',
                                )
                            except Exception:
                                log.debug("suppressed exception", exc_info=True)
                        except Exception as e:
                            log.error(f'_start_deletion_scheduler purge {reg.subdomain}: {e}',
                                      exc_info=True)
                    try:
                        _purge_unconfirmed_registrations()
                        _fail_stuck_deployments()
                    except Exception as _pe:
                        log.warning(f'Очистка неподтверждённых регистраций: {_pe}')
                    _t.sleep(3600)  # раз в час
                finally:
                    try: _ctx.pop()
                    except: pass
            except Exception as e:
                log.error(f'_start_deletion_scheduler: {e}', exc_info=True)
                _t.sleep(300)

    threading.Thread(target=_loop, daemon=True).start()
    log.info('Deletion scheduler started (152-FZ, 30-day retention)')


# ── Самостоятельная установка: ключ лицензии и файлы релиза (пакет 19) ──────
SELF_HOSTED_PLANS = ('self_hosted', 'license_only')


def _selfhosted_release() -> dict:
    """Архив актуального релиза для страницы установки и есть ли подпись .ed25519."""
    rel = _load_release()
    fname = rel.get('file') or _get_release_file(rel.get('version', ''))
    if not fname or not os.path.exists(os.path.join(RELEASES_DIR, fname)):
        return {}
    return {'file': fname, 'version': rel.get('version', ''),
            'sig': os.path.exists(os.path.join(RELEASES_DIR, fname + '.ed25519'))}


def _selfhosted_license(reg):
    """Ключ самостоятельной установки: выдаётся при регистрации или при первом заходе в кабинет."""
    from models import License
    from extensions import db
    if reg.license_id:
        lic = License.query.get(reg.license_id)
        if lic:
            return lic
    lic = License(key=_make_license_key(), customer=reg.org_name, email=reg.admin_email,
                  plan='self_hosted', max_users=reg.max_users or 50, max_installs=1, is_active=True)
    db.session.add(lic)
    db.session.flush()
    reg.license_id = lic.id
    db.session.commit()
    log.info(f'Self-hosted license issued: {lic.key[:12]}... -> {reg.admin_email}')
    return lic


# ══════════════════════════════════════════════════════════════════════════════
# ПИСЬМА КЛИЕНТАМ В ЕДИНОМ ОФОРМЛЕНИИ (пакет 20)
# ══════════════════════════════════════════════════════════════════════════════

def _q(name):
    """Название в кавычках, если своих кавычек в нём нет: «Колледж» / Колледж «Пример»."""
    name = (name or '').strip()
    return name if any(c in name for c in '«»"') else f'«{name}»'


def _mail_base_domain():
    from models import ServerSetting
    return ServerSetting.get('base_domain', os.environ.get('BASE_DOMAIN', 'up-360.ru'))


def _brand_email(title, intro='', rows=None, items=None, items_title='', quote='', note='',
                 button=None, tone='info', paragraphs=None):
    """Письмо в оформлении base.html (логотип и подвал из настроек писем). Возвращает (текст, html).
    rows — [(подпись, значение, 'text'|'code'|'link')], button — (надпись, адрес)."""
    bd = _mail_base_domain()
    rows = [(a, b, (c[0] if c else 'text')) for a, b, *c in (rows or []) if b not in (None, '')]
    ctx = dict(title=title, intro=intro, rows=rows, items=items or [], items_title=items_title,
               quote=quote, note=note, tone=tone, paragraphs=paragraphs or [],
               button_label=button[0] if button else '', button_url=button[1] if button else '')
    try:
        html = _render_email('notice.html', base_domain=bd, **ctx)
    except Exception as e:
        log.warning(f'_brand_email: шаблон notice.html не отрисован: {e}')
        html = None
    t = [title, '']
    if intro:
        t += [intro, '']
    for p in paragraphs or []:
        t += [p, '']
    if rows:
        t += [f'{a}: {b}' for a, b, _ in rows] + ['']
    if items:
        t += ([items_title] if items_title else []) + [f'— {i}' for i in items] + ['']
    if quote:
        t += [quote, '']
    if note:
        t += [note, '']
    if button:
        t += [f'{button[0]}: {button[1]}', '']
    t += ['—', 'Учебный План 360°', f'https://{bd}']
    return '\n'.join(t), html


def _send_support_email(to, subject, text, html=None):
    """Письмо клиенту от имени поддержки (support@): на него можно просто ответить."""
    from models import ServerSetting
    try:
        from routes.admin import _send_email as _admin_send
    except Exception:
        return _send_email(to, subject, text, html)
    frm = ServerSetting.get('smtp_from_support', '') or None
    user = ServerSetting.get('smtp_user_support', '') or None
    pwd = ServerSetting.get('smtp_pass_support', '') or None
    if not (frm and user and pwd):
        return _send_email(to, subject, text, html)
    return _admin_send(to, subject, text, html, from_email=frm, auth_user=user, auth_pass=pwd)


def _ensure_client_account(reg, password):
    """Аккаунт личного кабинета по email регистрации. Существующий не трогаем. → (acc, создан_ли)."""
    from models import ClientAccount
    acc = ClientAccount.query.filter_by(email=(reg.admin_email or '').lower()).first()
    if acc:
        return acc, False
    return _create_client_account(reg.admin_email, reg.admin_name, password), True


def _send_selfhosted_welcome(reg, lic):
    """После регистрации с самостоятельной установкой: вход в кабинет, ключ и ссылка на инструкцию."""
    import secrets as _s
    bd = _mail_base_domain()
    pwd = _s.token_urlsafe(10)
    acc, created = _ensure_client_account(reg, pwd)
    rows = [('Личный кабинет', f'https://{bd}/login', 'link'), ('Email', reg.admin_email)]
    rows.append(('Пароль', pwd, 'code') if created else ('Пароль', 'прежний пароль от кабинета'))
    rows.append(('Ключ лицензии', lic.key, 'code'))
    text, html = _brand_email(
        'Ключ и установка на свой сервер',
        intro=f'Здравствуйте, {reg.admin_name}! Регистрация {_q(reg.org_name)} завершена.',
        rows=rows,
        paragraphs=['В личном кабинете — архив системы, подпись и готовая команда установки, '
                    'в которую уже подставлен ваш ключ. Установка занимает несколько минут.'],
        note='Ключ подходит для одного сервера и нужен для обновлений и техподдержки.',
        button=('Открыть инструкцию по установке', f'https://{bd}/dashboard/install/{reg.id}'))
    return _send_support_email(reg.admin_email, f'Ключ и установка — {reg.org_name}', text, html)


def _credentials_email(reg, new_pass, lic_key):
    """«Отправить данные для входа» из админки → (тема, текст, html)."""
    bd = _mail_base_domain()
    self_hosted = reg.plan in ('self_hosted', 'license_only')
    rows = [('Личный кабинет', f'https://{bd}/login', 'link'), ('Email', reg.admin_email),
            ('Пароль', new_pass, 'code')]
    if self_hosted:
        rows.append(('Ключ лицензии', lic_key, 'code'))
        button = ('Открыть инструкцию по установке', f'https://{bd}/dashboard/install/{reg.id}')
        para = 'В кабинете — архив, подпись и команда установки с вашим ключом.'
    else:
        rows.insert(0, ('Ваша система', f'https://{reg.subdomain}.{bd}', 'link'))
        button = ('Войти в личный кабинет', f'https://{bd}/login')
        para = 'Это вход в личный кабинет (обращения в поддержку, данные организации). ' \
               'В саму систему входите своим логином и паролем, как раньше.'
    text, html = _brand_email('Данные для входа в личный кабинет',
                              intro=f'Здравствуйте, {reg.admin_name}!', rows=rows, paragraphs=[para],
                              note='Пароль от кабинета мы задали заново. Сменить его можно в профиле кабинета.',
                              button=button)
    return f'Данные для входа — {reg.org_name}', text, html


def _changelog_items(changelog):
    return [l.strip().lstrip('-•* ').strip() for l in (changelog or '').splitlines()
            if l.strip().startswith(('-', '•', '*')) and l.strip().lstrip('-•* ').strip()]


# ══════════════════════════════════════════════════════════════════════════════
# ПОДТВЕРЖДЕНИЕ EMAIL ПРИ РЕГИСТРАЦИИ (пакет 21)
# ══════════════════════════════════════════════════════════════════════════════
REG_CONFIRM_HOURS = 48


def _send_registration_confirm(reg):
    """Письмо со ссылкой подтверждения. В базе хранится только хеш ссылки."""
    import hashlib as _hl, secrets as _s, time as _tm
    from models import ServerSetting
    tok = _s.token_urlsafe(32)
    ServerSetting.set(f'regconfirm_{_hl.sha256(tok.encode()).hexdigest()}',
                      f'{reg.id}:{int(_tm.time()) + REG_CONFIRM_HOURS * 3600}', 'regconfirm')
    bd = _mail_base_domain()
    link = f'https://{bd}/register/confirm/{tok}'
    then = ('мы создадим вашу систему, это займёт несколько минут' if reg.plan == 'cloud'
            else 'вы получите ключ лицензии и инструкцию по установке')
    text, html = _brand_email(
        'Подтвердите email',
        intro=f'Здравствуйте, {reg.admin_name}! Вы зарегистрировали {_q(reg.org_name)} в Учебном Плане 360°.',
        paragraphs=[f'Подтвердите адрес — после этого {then}.'],
        button=('Подтвердить email', link),
        note=f'Ссылка действует {REG_CONFIRM_HOURS} часов. Если вы не регистрировались, просто удалите письмо — '
             f'заявка удалится сама.')
    return _send_email(reg.admin_email, f'Подтвердите email — {reg.org_name}', text, html)


def _registration_by_confirm_token(tok):
    """→ (регистрация или None, 'ok' | 'expired' | 'unknown')."""
    import hashlib as _hl, time as _tm
    from models import ServerSetting, Registration
    if not tok or len(tok) > 100:
        return None, 'unknown'
    key = f'regconfirm_{_hl.sha256(tok.encode()).hexdigest()}'
    val = ServerSetting.get(key, '')
    if not val or ':' not in val:
        return None, 'unknown'
    rid, exp = val.split(':', 1)
    reg = Registration.query.get(int(rid)) if rid.isdigit() else None
    if not reg:
        return None, 'unknown'
    if int(exp) < _tm.time():
        return reg, 'expired'
    return reg, 'ok'


def _drop_confirm_token(tok):
    import hashlib as _hl
    from models import ServerSetting
    from extensions import db
    ServerSetting.query.filter_by(key=f'regconfirm_{_hl.sha256(tok.encode()).hexdigest()}').delete()
    db.session.commit()


def _fail_stuck_deployments(max_minutes: int = 45):
    """Развёртывание идёт в потоке процесса: если сервис перезапустили, статус «deploying» остался бы навсегда.
    Такие заявки переводятся в «failed» (их можно развернуть повторно)."""
    import time as _tm
    from models import Registration, ServerSetting
    from extensions import db
    n = 0
    for reg in Registration.query.filter_by(status='deploying').all():
        started = ServerSetting.get(f'deploy_started_{reg.id}', '')
        if not str(started).isdigit():
            continue
        if _tm.time() - int(started) > max_minutes * 60:
            reg.status = 'failed'
            reg.deploy_log = (reg.deploy_log or '') + f'\n❌ Развёртывание не завершилось за {max_minutes} мин (сервис перезапускали или процесс завис). Запустите повторно.'
            ServerSetting.set(f'deploy_started_{reg.id}', '')
            n += 1
    if n:
        db.session.commit()
        log.warning(f'Зависших развёртываний переведено в failed: {n}')
    return n


def _purge_unconfirmed_registrations():
    """Заявки, e-mail которых не подтвердили за 48 часов, удаляются ПОЛНОСТЬЮ: служба, nginx, сертификат,
    каталог, пользователь ОС, лицензия. Если что-то убрать не удалось, заявка остаётся и удаляется при следующем
    запуске (раз в час). Заявки, по которым система уже работала, автоматически не удаляются."""
    import time as _tm
    from datetime import timedelta as _td
    from models import Registration, ServerSetting
    from extensions import db
    cutoff = datetime.now(timezone.utc) - _td(hours=REG_CONFIRM_HOURS)
    n = 0
    for reg in Registration.query.filter_by(status='unconfirmed').all():
        if not (reg.created_at and _make_aware(reg.created_at) <= cutoff):
            continue
        if reg.deployed_at:
            log.warning(f'Заявка {reg.subdomain} не подтверждена, но система уже разворачивалась ({reg.deployed_at}); '
                        f'автоудаление пропущено — проверьте и удалите вручную')
            continue
        label = f'{reg.org_name} / {reg.admin_email}'
        try:
            ok, msg = _purge_registration(reg, delete_client=False, strict=True)
        except Exception as e:
            db.session.rollback()
            log.error(f'Автоудаление неподтверждённой заявки {label}: {e}', exc_info=True)
            continue
        if ok:
            log.info(f'Неподтверждённая регистрация удалена полностью: {label} ({msg})')
            n += 1
        else:
            log.warning(f'Неподтверждённая регистрация {label} пока не удалена: {msg}')
    now = _tm.time()
    for s in ServerSetting.query.filter(ServerSetting.key.like('regconfirm_%')).all():
        try:
            if int((s.value or '0:0').split(':', 1)[1]) < now:
                db.session.delete(s)
        except Exception:
            db.session.delete(s)
    db.session.commit()
    return n


# ══════════════════════════════════════════════════════════════════════════════
# ЗАКРЫТЫЕ АРХИВЫ И СНИМКИ БАЗ ДЛЯ БЭКАПОВ (пакет 22)
# ══════════════════════════════════════════════════════════════════════════════
import contextlib as _bk_ctx


@_bk_ctx.contextmanager
def _private_tar(path, mode=0o640):
    """tar.gz, который сразу создаётся с закрытыми правами (по умолчанию umask даёт 644 — читают все)."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    os.fchmod(fd, mode)
    with os.fdopen(fd, 'wb') as fh, tarfile.open(fileobj=fh, mode='w:gz') as tar:
        yield tar


def _tar_add_sqlite(tar, src, arcname):
    """База SQLite — согласованным снимком (sqlite backup), а не копией файла посреди записи.
    Базу открываем только на чтение: так не появятся файлы -shm/-wal с владельцем root."""
    import sqlite3 as _sq, tempfile as _tf
    fd, tmp = _tf.mkstemp(prefix='.snap_', suffix='.db', dir=BACKUP_DIR)
    os.close(fd)
    try:
        s = _sq.connect(f'file:{src}?mode=ro', uri=True, timeout=30)
        d = _sq.connect(tmp)
        try:
            s.backup(d)
        finally:
            d.close(); s.close()
        st = os.stat(src)
        ti = tar.gettarinfo(tmp, arcname=arcname)
        ti.mode, ti.uid, ti.gid, ti.mtime = st.st_mode & 0o7777, st.st_uid, st.st_gid, int(time.time())
        try:
            import pwd as _pwd, grp as _grp
            ti.uname, ti.gname = _pwd.getpwuid(st.st_uid).pw_name, _grp.getgrgid(st.st_gid).gr_name
        except Exception:
            ti.uname = ti.gname = ''
        with open(tmp, 'rb') as fh:
            tar.addfile(ti, fh)
    except Exception as e:
        log.warning(f'Снимок базы {src} не получился ({e}) — в архив идёт файл как есть')
        tar.add(src, arcname=arcname)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _tar_add_file(tar, path, arcname):
    """Файл в архив; базы SQLite — снимком, их служебные -wal/-shm/-journal не нужны."""
    if path.endswith(('-wal', '-shm', '-journal')):
        return
    if path.endswith('.db'):
        return _tar_add_sqlite(tar, path, arcname)
    tar.add(path, arcname=arcname)
