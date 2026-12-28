"""
License Server — защита от брутфорса и верификация обновлений.
"""
import time
import hashlib
import hmac
import json
import os
import logging
from functools import wraps
from flask import request, jsonify, session, redirect, url_for, flash

log = logging.getLogger(__name__)

# ── Брутфорс защита ──────────────────────────────────────────────────────────

BRUTE_MAX_ATTEMPTS = 3    # попыток до блокировки
BRUTE_WINDOW       = 600  # секунд — окно подсчёта попыток
BRUTE_BLOCK_TIME   = 3600 # секунд блокировки (1 час)
REDIS_PREFIX = 'up360:brute:v1'
_redis_client = None
_redis_url = None


def _get_redis():
    """Общее подключение для всех вызовов процесса; состояние хранится только в Redis."""
    global _redis_client, _redis_url
    url = os.environ.get('REDIS_URL', 'redis://127.0.0.1:6379/0')
    if _redis_client is None or _redis_url != url:
        import redis
        _redis_client = redis.Redis.from_url(
            url, decode_responses=True, socket_connect_timeout=2, socket_timeout=2
        )
        _redis_url = url
    return _redis_client


def _keys(ip):
    digest = hashlib.sha256((ip or '0.0.0.0').encode()).hexdigest()
    return tuple(f'{REDIS_PREFIX}:{kind}:{digest}' for kind in ('attempts', 'block', 'meta'))


def get_client_ip() -> str:
    """Возвращает реальный IP клиента (учитывает X-Forwarded-For)."""
    # После ProxyFix remote_addr уже содержит реальный IP, переданный nginx.
    # Первый элемент X-Forwarded-For задаёт сам клиент — ему доверять нельзя.
    return request.remote_addr or '0.0.0.0'


def blocked_remaining(ip: str) -> int:
    """Секунды блокировки. При сбое Redis вход отклоняется (fail-closed)."""
    _, block_key, _ = _keys(ip)
    try:
        ttl = int(_get_redis().ttl(block_key))
    except Exception as exc:
        log.error('Brute-force Redis недоступен при проверке (%s); вход отклонён', type(exc).__name__)
        return BRUTE_BLOCK_TIME
    if ttl == -1:
        log.error('Brute-force Redis: блокировка без TTL; вход отклонён')
        return BRUTE_BLOCK_TIME
    return ttl if ttl > 0 else 0


def is_ip_blocked(ip: str) -> bool:
    """Проверяет, заблокирован ли IP в общем Redis-хранилище."""
    return blocked_remaining(ip) > 0


def record_failed_attempt(ip: str) -> bool:
    """Атомарно записывает попытку; True — IP заблокирован или хранилище недоступно."""
    attempts_key, block_key, meta_key = _keys(ip)
    now = int(time.time())
    try:
        pipe = _get_redis().pipeline(transaction=True)
        pipe.incr(attempts_key)
        pipe.expire(attempts_key, BRUTE_WINDOW)
        pipe.set(meta_key, json.dumps({'ip': ip, 'last_seen': now}), ex=BRUTE_WINDOW)
        count = int(pipe.execute()[0])
        if count >= BRUTE_MAX_ATTEMPTS:
            pipe = _get_redis().pipeline(transaction=True)
            pipe.set(block_key, ip, ex=BRUTE_BLOCK_TIME)
            pipe.expire(attempts_key, BRUTE_BLOCK_TIME)
            pipe.expire(meta_key, BRUTE_BLOCK_TIME)
            pipe.execute()
            log.warning('IP %s заблокирован за брутфорс (%s попыток)', ip, count)
            return True
        return False
    except Exception as exc:
        log.error('Brute-force Redis недоступен при записи (%s); попытка отклонена', type(exc).__name__)
        return True


def record_success(ip: str) -> bool:
    """Сбрасывает счётчики после успешного входа."""
    try:
        _get_redis().delete(*_keys(ip))
        return True
    except Exception as exc:
        log.error('Brute-force Redis: не удалось сбросить счётчики (%s)', type(exc).__name__)
        return False


def unblock_ip(ip: str) -> bool:
    """Ручная разблокировка из админки."""
    return record_success(ip)


def get_blocked_ips() -> list:
    """Возвращает общий для workers список заблокированных IP."""
    result = []
    try:
        client = _get_redis()
        for block_key in client.scan_iter(match=f'{REDIS_PREFIX}:block:*', count=100):
            ttl = int(client.ttl(block_key))
            if ttl <= 0:
                continue
            digest = block_key.rsplit(':', 1)[-1]
            attempts = int(client.get(f'{REDIS_PREFIX}:attempts:{digest}') or 0)
            result.append({'ip': client.get(block_key) or 'unknown',
                           'unblock_in': ttl, 'attempts': attempts})
    except Exception as exc:
        log.error('Brute-force Redis: не удалось прочитать блокировки (%s)', type(exc).__name__)
    return sorted(result, key=lambda item: item['ip'])


def get_suspicious_ips() -> list:
    """IP с неудачными попытками, которые ещё не заблокированы."""
    result = []
    now = int(time.time())
    try:
        client = _get_redis()
        for meta_key in client.scan_iter(match=f'{REDIS_PREFIX}:meta:*', count=100):
            digest = meta_key.rsplit(':', 1)[-1]
            if int(client.ttl(f'{REDIS_PREFIX}:block:{digest}')) > 0:
                continue
            raw = client.get(meta_key)
            attempts = int(client.get(f'{REDIS_PREFIX}:attempts:{digest}') or 0)
            if not raw or attempts <= 0:
                continue
            metadata = json.loads(raw)
            result.append({
                'ip': metadata.get('ip') or 'unknown',
                'attempts': attempts,
                'last_seen': max(0, now - int(metadata.get('last_seen') or now)),
            })
    except Exception as exc:
        log.error('Brute-force Redis: не удалось прочитать попытки (%s)', type(exc).__name__)
    return sorted(result, key=lambda item: item['attempts'], reverse=True)


def brute_protect(f):
    """Проверяет общую Redis-блокировку перед обработкой login-маршрута."""
    @wraps(f)
    def decorated(*args, **kwargs):
        ip = get_client_ip()
        remaining = blocked_remaining(ip)
        if remaining:
            log.warning('Заблокированный IP %s пытается войти', ip)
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
