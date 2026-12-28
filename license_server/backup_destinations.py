"""
Отправка бэкапов во внешние хранилища.
Поддержка: SFTP, Яндекс.Диск, Mail.ru Cloud (WebDAV).

Настройки через ServerSetting или .env:

BACKUP_SFTP_ENABLED=true
BACKUP_SFTP_HOST=backup.example.com
BACKUP_SFTP_PORT=22
BACKUP_SFTP_USER=backup
BACKUP_SFTP_PASSWORD=...
BACKUP_SFTP_KEY=/path/to/key (опционально)
BACKUP_SFTP_PATH=/backups/

BACKUP_YADISK_ENABLED=true
BACKUP_YADISK_TOKEN=...  (OAuth токен из https://oauth.yandex.ru)
BACKUP_YADISK_PATH=/backups/license-server/

BACKUP_MAILCLOUD_ENABLED=true
BACKUP_MAILCLOUD_USER=user@mail.ru
BACKUP_MAILCLOUD_PASSWORD=...  (пароль приложения)
BACKUP_MAILCLOUD_PATH=/backups/license-server/

BACKUP_TELEGRAM_ENABLED=true
"""
import os
import logging

log = logging.getLogger(__name__)


def _gs(key, env_key, default=""):
    try:
        from models import ServerSetting
        v = ServerSetting.get(key, "")
        if v:
            return v
    except Exception:
        pass
    return os.environ.get(env_key, default)


def _external_path_allowed(filepath):
    """Внешним назначениям передаётся только результат шифрования age."""
    if str(filepath).endswith('.age'):
        return True
    log.error('Внешняя отправка незашифрованного бэкапа запрещена')
    return False


# ── SFTP ─────────────────────────────────────────────────────────────────────

def upload_to_sftp(filepath):
    """Загружает файл по SFTP/SSH."""
    if _gs("backup_sftp_enabled", "BACKUP_SFTP_ENABLED", "false").lower() != "true":
        return False
    if not _external_path_allowed(filepath):
        return False
    try:
        import paramiko
    except ImportError:
        log.warning("SFTP backup: pip install paramiko")
        return False
    try:
        host     = _gs("backup_sftp_host",     "BACKUP_SFTP_HOST",     "")
        port     = int(_gs("backup_sftp_port", "BACKUP_SFTP_PORT",     "22"))
        user     = _gs("backup_sftp_user",     "BACKUP_SFTP_USER",     "")
        password = _gs("backup_sftp_password", "BACKUP_SFTP_PASSWORD", "")
        key_path = _gs("backup_sftp_key",      "BACKUP_SFTP_KEY",      "")
        dest_dir = _gs("backup_sftp_path",     "BACKUP_SFTP_PATH",     "/backups/")

        if not host or not user:
            log.warning("SFTP backup: host/user не настроены")
            return False

        ssh = paramiko.SSHClient()
        ssh.load_system_host_keys()
        # Неизвестный SSH host key отклоняем: иначе возможен MITM при первом подключении.
        ssh.set_missing_host_key_policy(paramiko.RejectPolicy())
        if key_path and os.path.exists(key_path):
            ssh.connect(host, port=port, username=user,
                        key_filename=key_path, timeout=30)
        else:
            ssh.connect(host, port=port, username=user,
                        password=password, timeout=30)

        sftp = ssh.open_sftp()
        # Создаём директорию если нет
        try:
            sftp.stat(dest_dir)
        except FileNotFoundError:
            sftp.mkdir(dest_dir)

        remote_path = dest_dir.rstrip("/") + "/" + os.path.basename(filepath)
        sftp.put(filepath, remote_path)

        def _sftp_rotate():
            old = _select_old(sftp.listdir(dest_dir), bool(_age_recipient()), _cloud_keep())
            for n in old:
                sftp.remove(dest_dir.rstrip("/") + "/" + n)
            return len(old)
        _rotate_safe("SFTP", _sftp_rotate)
        sftp.close()
        ssh.close()

        size_mb = os.path.getsize(filepath) / 1024 / 1024
        log.info(f"SFTP backup: {user}@{host}:{remote_path} ({size_mb:.1f} MB)")
        return True
    except Exception as e:
        log.error(f"SFTP backup failed: {e}")
        return False


# ── WebDAV (общая функция для Яндекс.Диска и Mail.ru) ───────────────────────

def _webdav_upload(filepath, webdav_url, user, password, dest_dir):
    """Загружает файл через WebDAV протокол."""
    import urllib.request
    import urllib.error
    import base64

    fname = os.path.basename(filepath)
    auth  = base64.b64encode(f"{user}:{password}".encode()).decode()
    headers = {
        "Authorization": f"Basic {auth}",
        "Content-Type": "application/octet-stream",
        "User-Agent": "SchoolPlan360/1.0",
        "Accept": "*/*",
    }

    # Создаём директорию (MKCOL)
    dir_url = webdav_url.rstrip("/") + dest_dir.rstrip("/") + "/"
    try:
        req = urllib.request.Request(dir_url, method="MKCOL", headers=headers)
        urllib.request.urlopen(req, timeout=30)
    except urllib.error.HTTPError as e:
        if e.code not in (301, 405, 409, 423):  # уже существует — OK
            log.warning(f"WebDAV MKCOL {dir_url}: {e.code}")
    except Exception:
        pass

    # Потоковый PUT без curl: пароль не попадает в командную строку и список процессов.
    file_url = dir_url + fname
    file_size = os.path.getsize(filepath)
    size_mb = file_size / 1024 / 1024
    try:
        with open(filepath, 'rb') as payload:
            req = urllib.request.Request(
                file_url, data=payload, method='PUT',
                headers={**headers, 'Content-Length': str(file_size)}
            )
            with urllib.request.urlopen(req, timeout=600) as response:
                code = response.status
        if code in (200, 201, 204):
            log.info(f"WebDAV upload: {file_url} ({size_mb:.1f} MB)")
            return True
        log.error(f"WebDAV PUT failed: {code}")
        return False
    except Exception as e:
        log.error(f"WebDAV PUT error: {e}")
        return False


# ── Яндекс.Диск ──────────────────────────────────────────────────────────────

def upload_to_yadisk(filepath):
    """
    Загружает файл на Яндекс.Диск через WebDAV.
    Логин: ваш логин на Яндексе (без @yandex.ru)
    Пароль: пароль приложения из https://id.yandex.ru/security/app-passwords
    WebDAV адрес: https://webdav.yandex.ru
    """
    if _gs("backup_yadisk_enabled", "BACKUP_YADISK_ENABLED", "false").lower() != "true":
        return False
    if not _external_path_allowed(filepath):
        return False
    try:
        user     = _gs("backup_yadisk_user",     "BACKUP_YADISK_USER",     "")
        password = _gs("backup_yadisk_password",  "BACKUP_YADISK_PASSWORD",  "")
        dest_dir = _gs("backup_yadisk_path",      "BACKUP_YADISK_PATH",      "/Backups/")

        if not user or not password:
            log.warning("Яндекс.Диск: user/password не настроены")
            return False

        result = _webdav_upload(
            filepath,
            webdav_url="https://webdav.yandex.ru",
            user=user,
            password=password,
            dest_dir=dest_dir,
        )
        if result:
            log.info(f"Яндекс.Диск: {dest_dir.rstrip('/')}/{os.path.basename(filepath)}")
            _rotate_safe("Яндекс.Диск", lambda: _webdav_rotate(
                "https://webdav.yandex.ru", user, password, dest_dir))
        return result
    except Exception as e:
        log.error(f"Яндекс.Диск upload failed: {e}")
        return False


def upload_to_mailcloud(filepath):
    """
    Загружает файл в Mail.ru Облако через WebDAV.
    Пароль: создать пароль приложения на https://account.mail.ru/user/2-step-auth/app-passwords
    WebDAV адрес: https://webdav.cloud.mail.ru
    """
    if _gs("backup_mailcloud_enabled", "BACKUP_MAILCLOUD_ENABLED", "false").lower() != "true":
        return False
    if not _external_path_allowed(filepath):
        return False
    try:
        user     = _gs("backup_mailcloud_user",    "BACKUP_MAILCLOUD_USER",    "")
        password = _gs("backup_mailcloud_password","BACKUP_MAILCLOUD_PASSWORD","")
        dest_dir = _gs("backup_mailcloud_path",    "BACKUP_MAILCLOUD_PATH",    "/backups/")

        if not user or not password:
            log.warning("Mail.ru Облако: user/password не настроены")
            return False

        result = _webdav_upload(
            filepath,
            webdav_url="https://webdav.cloud.mail.ru",
            user=user,
            password=password,
            dest_dir=dest_dir,
        )
        if result:
            log.info(f"Mail.ru Облако: {dest_dir.rstrip('/')}/{os.path.basename(filepath)}")
            _rotate_safe("Mail.ru Облако", lambda: _webdav_rotate(
                "https://webdav.cloud.mail.ru", user, password, dest_dir))
        return result
    except Exception as e:
        log.error(f"Mail.ru Облако upload failed: {e}")
        return False


# ── Telegram уведомление ──────────────────────────────────────────────────────

def notify_backup_telegram(filepath, destinations):
    if _gs("backup_telegram_enabled", "BACKUP_TELEGRAM_ENABLED", "false").lower() != "true":
        return False
    try:
        from utils import _send_telegram
        fname    = os.path.basename(filepath)
        size_mb  = os.path.getsize(filepath) / 1024 / 1024
        dest_str = ", ".join(destinations) if destinations else "только локально"
        return _send_telegram(
            f"Бэкап создан\n{fname}\n{size_mb:.1f} МБ\n{dest_str}"
        )
    except Exception as e:
        log.error(f"Telegram backup notify: {e}")
        return False


# ── Шифрование и ротация ─────────────────────────────────────────────────────

PREFIX = 'license_server_'


def _cloud_keep():
    try:
        return max(2, int(_gs('backup_cloud_keep', 'BACKUP_CLOUD_KEEP', '7')))
    except ValueError:
        return 7


def _age_recipient():
    import re
    r = _gs('backup_age_recipient', 'BACKUP_AGE_RECIPIENT', '').strip()
    if r and not re.fullmatch(r'age1[0-9a-z]{58}', r):
        raise RuntimeError('BACKUP_AGE_RECIPIENT: некорректный открытый ключ age')
    return r


def _encrypt_for_upload(filepath):
    """Шифрует архив age; None означает запрет внешней отправки без ключа."""
    import subprocess
    rcpt = _age_recipient()
    if not rcpt:
        return None
    out = filepath + '.age'
    subprocess.run(['age', '-r', rcpt, '-o', out, filepath],
                   check=True, capture_output=True, timeout=900)
    return out


def _select_old(names, encrypted_mode, keep):
    """Какие файлы удалить: старше последних keep, а при включённом
    шифровании — все незашифрованные копии (в них ПД в открытом виде)."""
    ours = sorted(n for n in set(names) if n.startswith(PREFIX) and '.tar.gz' in n)
    drop = set(n for n in ours if encrypted_mode and not n.endswith('.age'))
    rest = [n for n in ours if n not in drop]
    drop.update(rest[:-keep])
    return sorted(drop)


def _webdav_rotate(webdav_url, user, password, dest_dir):
    import urllib.request, urllib.parse, base64
    from defusedxml import ElementTree as ET
    auth = {'Authorization': 'Basic ' + base64.b64encode(f'{user}:{password}'.encode()).decode()}
    dir_url = webdav_url.rstrip('/') + '/' + dest_dir.strip('/') + '/'
    req = urllib.request.Request(dir_url, method='PROPFIND',
                                 headers={**auth, 'Depth': '1', 'Content-Type': 'application/xml'},
                                 data=b'<?xml version="1.0"?><propfind xmlns="DAV:"><prop><resourcetype/></prop></propfind>')
    with urllib.request.urlopen(req, timeout=60) as r:
        tree = ET.fromstring(r.read())
    names = [urllib.parse.unquote((h.text or '').rstrip('/').rsplit('/', 1)[-1])
             for h in tree.iter('{DAV:}href')]
    old = _select_old(names, bool(_age_recipient()), _cloud_keep())
    for n in old:
        urllib.request.urlopen(urllib.request.Request(dir_url + urllib.parse.quote(n),
                                                      method='DELETE', headers=auth), timeout=60)
        log.info(f'Ротация WebDAV: удалён {dest_dir.rstrip("/")}/{n}')
    return len(old)


def _rotate_safe(name, fn):
    try:
        n = fn()
        if n:
            log.info(f'{name}: ротация — удалено старых копий: {n}')
    except Exception as e:
        log.warning(f'{name}: ротация не удалась: {e}')


# ── Точка входа ───────────────────────────────────────────────────────────────

def upload_backup(filepath):
    """Загружает бэкап во все настроенные внешние хранилища параллельно."""
    import threading
    try:
        from flask import current_app
        flask_app = current_app._get_current_object()
    except Exception:
        flask_app = None
    results = {}

    plain_path = filepath
    external_enabled = any(
        _gs(key, env_key, 'false').lower() == 'true'
        for key, env_key in (
            ('backup_sftp_enabled', 'BACKUP_SFTP_ENABLED'),
            ('backup_yadisk_enabled', 'BACKUP_YADISK_ENABLED'),
            ('backup_mailcloud_enabled', 'BACKUP_MAILCLOUD_ENABLED'),
        )
    )
    enc_path = None
    if external_enabled:
        try:
            enc_path = _encrypt_for_upload(filepath)
        except Exception as e:
            log.error(f"Шифрование бэкапа не удалось — в облака НЕ отправляется: {e}")
            return []
        if not enc_path:
            log.error("BACKUP_AGE_RECIPIENT не настроен — внешняя отправка бэкапа запрещена")
            return []
        filepath = enc_path
        log.info(f"Бэкап зашифрован (age): {os.path.basename(enc_path)}")

    def _upload(name, func):
        try:
            if flask_app:
                with flask_app.app_context():
                    results[name] = func(filepath)
            else:
                results[name] = func(filepath)
        except Exception as e:
            log.error(f"Upload {name} error: {e}", exc_info=True)
            results[name] = False

    # Отладка настроек
    log.info(f"yadisk_enabled={_gs('backup_yadisk_enabled','BACKUP_YADISK_ENABLED','?')}")
    log.info(f"mailcloud_enabled={_gs('backup_mailcloud_enabled','BACKUP_MAILCLOUD_ENABLED','?')}")

    threads = [
        threading.Thread(target=_upload, args=("SFTP",          upload_to_sftp),      daemon=True),
        threading.Thread(target=_upload, args=("Яндекс.Диск",   upload_to_yadisk),    daemon=True),
        threading.Thread(target=_upload, args=("Mail.ru Облако", upload_to_mailcloud), daemon=True),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=700)

    destinations = [name for name, ok in results.items() if ok]
    notify_backup_telegram(filepath, destinations)
    if enc_path and plain_path != enc_path:
        try:
            os.remove(enc_path)
        except OSError:
            pass

    if destinations:
        log.info(f"Backup uploaded to: {', '.join(destinations)}")
    else:
        log.info("No external destinations or all failed")
    return destinations
