"""
License Server — защита от брутфорса и верификация обновлений.
"""
import time
import hashlib
import hmac
import os
import logging
from collections import defaultdict
from threading import Lock
from functools import wraps
from flask import request, jsonify, session, redirect, url_for, flash

log = logging.getLogger(__name__)

# ── Брутфорс защита ──────────────────────────────────────────────────────────

_failed_attempts: dict = defaultdict(list)   # ip -> [timestamps]
_blocked_ips: dict     = {}                   # ip -> unblock_time
_lock = Lock()

BRUTE_MAX_ATTEMPTS = 3    # попыток до блокировки
BRUTE_WINDOW       = 600  # секунд — окно подсчёта попыток
BRUTE_BLOCK_TIME   = 3600 # секунд блокировки (1 час)


def get_client_ip() -> str:
    """Возвращает реальный IP клиента (учитывает X-Forwarded-For)."""
    # После ProxyFix remote_addr уже содержит реальный IP, переданный nginx.
    # Первый элемент X-Forwarded-For задаёт сам клиент — ему доверять нельзя.
    return request.remote_addr or '0.0.0.0'


def is_ip_blocked(ip: str) -> bool:
    """Проверяет заблокирован ли IP."""
    with _lock:
        unblock_at = _blocked_ips.get(ip)
        if unblock_at:
            if time.time() < unblock_at:
                return True
            else:
                del _blocked_ips[ip]
                _failed_attempts.pop(ip, None)
    return False


def record_failed_attempt(ip: str) -> bool:
    """
    Записывает неудачную попытку входа.
    Возвращает True если IP заблокирован.
    """
    now = time.time()
    with _lock:
        # Убираем старые попытки вне окна
        _failed_attempts[ip] = [t for t in _failed_attempts[ip]
                                 if now - t < BRUTE_WINDOW]
        _failed_attempts[ip].append(now)

        if len(_failed_attempts[ip]) >= BRUTE_MAX_ATTEMPTS:
            _blocked_ips[ip] = now + BRUTE_BLOCK_TIME
            log.warning(f'IP {ip} заблокирован за брутфорс '
                        f'({len(_failed_attempts[ip])} попыток за {BRUTE_WINDOW}с)')
            return True
    return False


def record_success(ip: str):
    """Сбрасывает счётчик неудачных попыток при успешном входе."""
    with _lock:
        _failed_attempts.pop(ip, None)
        _blocked_ips.pop(ip, None)


def get_blocked_ips() -> list:
    """Возвращает список заблокированных IP с временем разблокировки."""
    now = time.time()
    result = []
    with _lock:
        for ip, unblock_at in list(_blocked_ips.items()):
            if now < unblock_at:
                result.append({
                    'ip': ip,
                    'unblock_in': int(unblock_at - now),
                    'attempts': len(_failed_attempts.get(ip, [])),
                })
            else:
                del _blocked_ips[ip]
    return result


def brute_protect(f):
    """
    Декоратор: проверяет блокировку IP перед выполнением.
    Применять к login-маршрутам.
    """
    @wraps(f)
    def decorated(*args, **kwargs):
        ip = get_client_ip()
        if is_ip_blocked(ip):
            remaining = int(_blocked_ips.get(ip, 0) - time.time())
            log.warning(f'Заблокированный IP {ip} пытается войти')
            if request.is_json:
                return jsonify({'error': f'IP заблокирован. Попробуйте через {remaining//60+1} мин.'}), 429
            flash(f'Слишком много неудачных попыток. Подождите {remaining//60+1} мин.', 'danger')
            return redirect(url_for('admin.admin_login'))
        return f(*args, **kwargs)
    return decorated


# ── Верификация архивов обновлений ────────────────────────────────────────────

def compute_sha256(filepath: str) -> str:
    """Вычисляет SHA256 хэш файла."""
    h = hashlib.sha256()
    with open(filepath, 'rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            h.update(chunk)
    return h.hexdigest()


def sign_release(filepath: str, secret: str) -> str:
    """
    Создаёт HMAC-SHA256 подпись файла релиза.
    Подпись сохраняется рядом: filepath + '.sig'
    """
    sha = compute_sha256(filepath)
    sig = hmac.new(secret.encode(), sha.encode(), hashlib.sha256).hexdigest()
    sig_path = filepath + '.sig'
    with open(sig_path, 'w') as f:
        f.write(f'{sha}:{sig}')
    log.info(f'Релиз подписан: {os.path.basename(filepath)} -> {sig[:16]}...')
    return sig


def verify_release(filepath: str, secret: str) -> tuple[bool, str]:
    """
    Проверяет подпись архива.
    Возвращает (ok, message).
    """
    sig_path = filepath + '.sig'

    if not os.path.exists(sig_path):
        return False, 'Файл подписи не найден (.sig)'

    try:
        with open(sig_path) as f:
            parts = f.read().strip().split(':')
        if len(parts) != 2:
            return False, 'Неверный формат файла подписи'
        stored_sha, stored_sig = parts
    except Exception as e:
        return False, f'Ошибка чтения подписи: {e}'

    # Проверяем SHA256 файла
    actual_sha = compute_sha256(filepath)
    if actual_sha != stored_sha:
        log.warning(f'SHA256 не совпадает для {os.path.basename(filepath)}: '
                    f'ожидалось {stored_sha[:16]}... получено {actual_sha[:16]}...')
        return False, 'Контрольная сумма не совпадает — файл повреждён или подменён'

    # Проверяем HMAC подпись
    expected_sig = hmac.new(secret.encode(), stored_sha.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected_sig, stored_sig):
        log.warning(f'HMAC подпись не совпадает для {os.path.basename(filepath)}')
        return False, 'Подпись недействительна — файл мог быть подменён'

    log.info(f'Релиз верифицирован: {os.path.basename(filepath)}')
    return True, 'OK'


def get_release_secret() -> str:
    """Возвращает секрет для подписи релизов из env или БД."""
    try:
        from models import ServerSetting
        secret = ServerSetting.get('release_secret', '')
        if secret:
            return secret
    except Exception:
        pass
    return os.environ.get('RELEASE_SECRET', '')
