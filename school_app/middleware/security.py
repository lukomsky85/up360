"""
middleware/security.py - Расширенная защита от вредоносных запросов
✅ Исправлено: datetime.utcnow() → datetime.now(timezone.utc)
✅ Оптимизировано: кэширование regex, декодирование payload, rate limiting
✅ Логирование: детализация с IP, User-Agent, payload snippet
"""

from flask import request, abort, current_app, g, jsonify
import re
import time
import json
import base64
import urllib.parse
from collections import defaultdict
from datetime import datetime, timedelta, timezone

# ============================================================================
# КОНФИГУРАЦИЯ (можно переопределить в config.py)
# ============================================================================

DEFAULT_CONFIG = {
    'SECURITY_ENABLED': True,
    'SECURITY_DEBUG_BYPASS': True,  # Пропускать проверки в debug-режиме для localhost
    'SECURITY_ALLOWED_LOCAL_IPS': ['127.0.0.1', '::1'],
    'SECURITY_MAX_URL_LENGTH': 8192,
    'SECURITY_MAX_BODY_SIZE': 10 * 1024 * 1024,  # 10 MB
    'SECURITY_MAX_HEADERS': 50,
    'SECURITY_MAX_PARAM_LENGTH': 500,
    'SECURITY_RATE_LIMIT_WINDOW': 300,  # 5 минут
    'SECURITY_RATE_LIMIT_MAX': 100,  # Макс. запросов за окно
    'SECURITY_BLOCK_REPEAT_OFFENDERS': True,
    'SECURITY_LOG_LEVEL': 'warning',  # 'info', 'warning', 'error'
}

# ============================================================================
# КЭШИРОВАННЫЕ КОМПИЛИРОВАННЫЕ PATTERNS
# ============================================================================

def _compile_patterns(patterns):
    """Компилировать паттерны один раз при старте"""
    return [(p, re.compile(p, re.I | re.M | re.S)) for p in patterns]

# ============================================================================
# ПАТТЕРНЫ ДЛЯ БЛОКИРОВКИ ВРЕДОНОСНЫХ ЗАПРОСОВ
# ============================================================================

MALICIOUS_PATTERNS = [
    # === 🎯 Командная инъекция / RCE ===
    r'(?i)cmd\s*=\s*[^\s&|;]+',
    r'(?i)command\s*=\s*[^\s&|;]+',
    r'(?i)exec\s*\([^)]*\)',
    r'(?i)execute\s*\([^)]*\)',
    r'(?i)eval\s*\([^)]*\)',
    r'(?i)system\s*\([^)]*\)',
    r'(?i)passthru\s*\([^)]*\)',
    r'(?i)shell_exec\s*\([^)]*\)',
    r'(?i)proc_open\s*\([^)]*\)',
    r'(?i)popen\s*\([^)]*\)',
    r'(?i)pcntl_exec\s*\([^)]*\)',
    r'`[^`]+`',
    r'\$\([^)]+\)',
    r'(?i)base64_decode\s*\([^)]*\)',
    r'(?i)gzinflate\s*\([^)]*\)',
    r'(?i)str_rot13\s*\([^)]*\)',
    r'(?i)__import__\s*\([^)]*\)',
    r'(?i)Runtime\.getRuntime\(\)\.exec',
    r'(?i)ProcessBuilder\s*\([^)]*\)',
    
    # === 🌐 Скачивание и запуск вредоносного ПО ===
    r'(?i)wget\s+https?://[^\s]+',
    r'(?i)curl\s+-[a-zA-Z]*\s*https?://[^\s]+',
    r'(?i)curl\s+https?://\S+\s*\|',
    r'(?i)chmod\s+(777|755|\+x)',
    r'(?i)chown\s+[^\s]+:[^\s]+',
    r'\./[a-zA-Z0-9_./-]+\s*$',
    r'(?i)python\s+-c\s+["\'][^"\']+["\']',
    r'(?i)perl\s+-e\s+["\'][^"\']+["\']',
    r'(?i)ruby\s+-e\s+["\'][^"\']+["\']',
    r'(?i)php\s+-r\s+["\'][^"\']+["\']',
    
    # === 📁 Path traversal ===
    r'\.\./\.\.',
    r'\.\.\\',
    r'(?i)%2e%2e%2f',
    r'(?i)%2e%2e/',
    r'(?i)\.\.%2f',
    r'(?i)%252e%252e%252f',
    r'(?i)\.\.%5c',
    r'(?i)%c0%ae%c0%ae%c0%af',
    r'(?i)\.\.%c0%af',
    
    # === 🗄️ SQL-инъекции ===
    r'(?i)union\s+(all\s+)?select\s+',
    r'(?i);\s*drop\s+table\s+',
    r'(?i);\s*delete\s+from\s+',
    r'(?i);\s*insert\s+into\s+',
    r'(?i);\s*update\s+\w+\s+set\s+',
    r'(?i)1\s*=\s*1',
    r"(?i)'\s*or\s+'",
    r'(?i)--\s*$',
    r'/\*.*\*/',
    r'(?i)sleep\s*\(\s*\d+\s*\)',
    r'(?i)benchmark\s*\([^)]+\)',
    r'(?i)waitfor\s+delay\s+',
    r'(?i)pg_sleep\s*\(',
    r'(?i)dbms_pipe\.receive_message',
    r'(?i)\'[\s]*;[\s]*(select|insert|update|delete|drop|alter)',
    r'(?i)admin\'--',
    r'(?i)\'[\s]*or[\s]+\'1\'[\s]*=[\s]*\'1',
    r'(?i)\"[\s]*or[\s]+\"1\"[\s]*=[\s]*\"1',
    r'(?i)noSQL\s*[:\{\[]',
    r'(?i)\$where\s*:',
    r'(?i)\.where\s*\([^)]*\)\s*\.\s*(find|update|remove)',
    
    # === 🎭 XSS ===
    r'(?i)<script[^>]*>',
    r'(?i)javascript:',
    r'(?i)on\w+\s*=',
    r'(?i)<iframe[^>]*>',
    r'(?i)<object[^>]*>',
    r'(?i)<embed[^>]*>',
    r'(?i)<svg[^>]*on\w+\s*=',
    r'(?i)data:\s*text/html',
    r'(?i)vbscript:',
    r'(?i)<img[^>]+onerror\s*=',
    r'(?i)<body[^>]+onload\s*=',
    r'(?i)<input[^>]+onfocus\s*=',
    r'(?i)<details[^>]+ontoggle\s*=',
    r'(?i)<marquee[^>]+onstart\s*=',
    r'(?i)<video[^>]+onerror\s*=',
    r'(?i)<audio[^>]+onerror\s*=',
    r'(?i)<math[^>]+href\s*=\s*["\']javascript:',
    r'(?i)<style[^>]*>@import',
    r'(?i)expression\s*\(',
    r'(?i)-moz-binding\s*:',
    r'(?i)polyglot\s*[:\{\[]',
    
    # === 📦 XXE ===
    r'(?i)<!ENTITY\s+[^>]+SYSTEM',
    r'(?i)<!DOCTYPE\s+[^>]+\[',
    r'(?i)<!\[CDATA\[',
    r'(?i)<!ENTITY\s+%[^>]+>',
    r'(?i)SYSTEM\s+["\']file://',
    
    # === 🧩 SSTI ===
    r'(?i)\{\{[^}]*__[^}]*\}\}',
    r'(?i)\{%[^%]*__[^%]*%\}',
    r'(?i)\$\{[^}]*classLoader[^}]*\}',
    r'(?i)<%=.*Runtime.*exec',
    r'(?i)\{\{.*config\..*secret',
    r'(?i)\{\{.*\.__class__\.__mro__',
    r'(?i)\{\{.*\.__subclasses__\(\)\}\}',
    r'(?i)\{%.*import\s+os\s*%\}',
    r'(?i)\{%.*import\s+subprocess\s*%\}',
    r'(?i)\{\{.*\|attr\([^)]*\)\}\}',
    r'(?i)\{\{.*\|list\s*\|\s*first\s*\}\}',
    
    # === ☠️ Log4j / JNDI ===
    r'\$\{jndi:(ldap|rmi|dns|nds|corba|iiop|nmi)://[^\}]+\}',
    r'\$\{lower:l}?\$\{upper:o}?\$\{lower:g}?\$\{lower:4}?\$\{lower:j}',
    r'(?i)%24%7Bjndi:',
    r'(?i)\$\{::-j\}\$\{::-n\}\$\{::-d\}\$\{::-i\}:',
    
    # === 🌐 SSRF ===
    r'(?i)file:///(etc/passwd|etc/shadow|windows/win\.ini)',
    r'(?i)gopher://',
    r'(?i)dict://',
    r'(?i)ldap://',
    r'(?i)netdoc://',
    r'(?i)php://filter|php://input|php://stdin',
    r'(?i)expect://',
    r'(?i)169\.254\.169\.254',
    r'(?i)127\.0\.0\.1[:/]',
    r'(?i)0\.0\.0\.0[:/]',
    r'(?i)localhost[:/]',
    r'(?i)\[::1\]',
    r'(?i)10\.\d{1,3}\.\d{1,3}\.\d{1,3}',
    r'(?i)172\.(1[6-9]|2[0-9]|3[0-1])\.\d{1,3}\.\d{1,3}',
    r'(?i)192\.168\.\d{1,3}\.\d{1,3}',
    
    # === 🔍 ThinkPHP / PHP эксплойты ===
    r'(?i)index\.php.*think[\\\\/]app',
    r'(?i)invokefunction',
    r'(?i)call_user_func_array',
    r'(?i)vars\[0\]=\w+&vars\[1\]',
    r'(?i)pearcmd',
    r'(?i)config-create',
    r'(?i)/tmp/index[0-9]+\.php',
    r'(?i)lang\s*=\s*\.\./\.\./\.\./',
    r'(?i)echo\s*\(\s*md5\s*\(',
    
    # === 🔍 Сканеры и общие сигнатуры ===
    r'___S_O_S_T_R_E_A_MAX___',
    r'nice%20port%20',
    r'(?i)(\.\./){3,}',
    r'(?i)/proc/self/environ',
    r'(?i)/proc/version',
    r'(?i)/etc/hosts',
    r'(?i)WEB-INF/web\.xml',
    r'(?i)\.git/HEAD',
    r'(?i)\.env\b',
    r'(?i)wp-config\.php\.bak',
    r'(?i)backup\.sql',
    r'(?i)dump\.sql',
    r'(?i)\.htaccess',
    r'(?i)id_rsa',
    r'(?i)authorized_keys',
    
    # === 📊 DoS ===
    r'(?i)ReDoS.*\{\d+,\d+\}.*\{\d+,\d+\}',
    r'(?i)xml.*entity.*expansion',
    r'(?i)billion\s+laughs',
    
    # === Сканирование известных уязвимых сервисов ===
    r'(?i)/druid/',
    r'(?i)/actuator/',
    r'(?i)/solr/',
    r'(?i)/elastic/',
    r'(?i)/grafana/',
    r'(?i)/kibana/',
    r'(?i)/jenkins/',
    r'(?i)/phpmyadmin/',
    r'(?i)/wp-admin/',
    r'(?i)/adminer/',
]

COMPILED_PATTERNS = _compile_patterns(MALICIOUS_PATTERNS)

# === User-Agent'ы сканеров ===
BLOCKED_USER_AGENTS = [
    'masscan', 'nmap', 'nikto', 'sqlmap', 'gobuster', 'dirb', 'wfuzz',
    'burpsuite', 'zap', 'nessus', 'openvas', 'acunetix', 'w3af', 'havij',
    'appscan', 'webinspect', 'arachni', 'skipfish', 'whatweb', 'wpscan',
    'joomscan', 'droopescan', 'cmsmap', 'nuclei', 'httpx', 'ffuf',
    'gospider', 'katana', 'dalfox', 'xsstrike', 'xsser',
    'scanner', 'bot', 'crawler', 'spider', 'curl/7', 'wget/1',
    'python-requests', 'python-httpx', 'go-http-client',
]

# === Подозрительные заголовки ===
SUSPICIOUS_HEADERS = [
    r'x-forwarded-for:.*[\'";<>(){}]',
    r'x-real-ip:.*[\'";<>(){}]',
    r'user-agent:.*<script',
    r'referer:.*javascript:',
    r'x-waf-event-info',
    r'x-scanner',
]

# ============================================================================
# ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ
# ============================================================================

def _get_config(key, default=None):
    """Получить значение из конфигурации безопасности"""
    config = current_app.config.get('SECURITY', DEFAULT_CONFIG)
    return config.get(key, DEFAULT_CONFIG.get(key, default))

def _decode_payload(value: str) -> str:
    """Декодировать payload для более точной проверки (URL, base64, double-encoding)"""
    if not value:
        return value
    
    decoded = value
    max_iterations = 3
    
    for _ in range(max_iterations):
        original = decoded
        # URL decode
        try:
            decoded = urllib.parse.unquote(decoded)
        except:
            pass
        # Base64 decode (если похоже на base64)
        if re.match(r'^[A-Za-z0-9+/=]{20,}$', decoded.strip()):
            try:
                decoded = base64.b64decode(decoded.strip()).decode('utf-8', errors='ignore')
            except:
                pass
        # Если ничего не изменилось — выходим
        if decoded == original:
            break
    
    return decoded.lower()

def _is_safe_param_value(value: str) -> bool:
    """Быстрая предварительная проверка значения параметра"""
    if not value:
        return True
    if len(value) > _get_config('SECURITY_MAX_PARAM_LENGTH', 500):
        return False
    dangerous_chars = ['<', '>', '"', "'", ';', '`', '$', '{', '}', '\\', '|', '&']
    if any(c in value for c in dangerous_chars):
        return False
    return True

def _check_rate_limit(ip: str) -> bool:
    """Простая проверка rate limiting через Flask g object"""
    if not _get_config('SECURITY_BLOCK_REPEAT_OFFENDERS', True):
        return True
    
    now = time.time()
    window = _get_config('SECURITY_RATE_LIMIT_WINDOW', 300)
    max_requests = _get_config('SECURITY_RATE_LIMIT_MAX', 100)
    
    # Инициализируем хранилище в g если нет
    if not hasattr(g, '_security_requests'):
        g._security_requests = defaultdict(list)
    
    # Очищаем старые записи
    g._security_requests[ip] = [
        t for t in g._security_requests[ip] if now - t < window
    ]
    
    # Добавляем текущий запрос
    g._security_requests[ip].append(now)
    
    # Проверяем лимит
    return len(g._security_requests[ip]) <= max_requests

def _log_security_event(level: str, message: str, extra_data: dict = None):
    """Единая функция логирования событий безопасности"""
    # Проверяем уровень логирования
    log_level = _get_config('SECURITY_LOG_LEVEL', 'warning')
    levels = {'info': 0, 'warning': 1, 'error': 2}
    if levels.get(level, 1) < levels.get(log_level, 1):
        return
    
    # ✅ ИСПРАВЛЕНО: timezone-aware datetime
    log_data = {
        'timestamp': datetime.now(timezone.utc).isoformat(),
        'ip': request.remote_addr,
        'method': request.method,
        'path': request.path,
        'user_agent': request.headers.get('User-Agent', '')[:100],
        'message': message,
    }
    if extra_data:
        log_data.update(extra_data)
    
    # Добавляем snippet payload если есть
    if request.args or request.form:
        params = {**dict(request.args), **dict(request.form)}
        suspicious = {k: v[:100] for k, v in params.items() if v and len(v) > 10}
        if suspicious:
            log_data['params_snippet'] = suspicious
    
    logger = current_app.logger
    log_method = getattr(logger, level, logger.warning)
    log_method(f'{message} [IP: {request.remote_addr}]', extra=log_data)

# ============================================================================
# ОСНОВНАЯ ФУНКЦИЯ MIDDLEWARE
# ============================================================================

def security_middleware():
    """
    🔐 Проверка каждого запроса на наличие вредоносных паттернов.
    
    Returns:
        None: если запрос безопасен — пропускается дальше
        abort(403): если запрос подозрительный — блокируется
    """
    
    # === 0. Проверка включена ли защита ===
    if not _get_config('SECURITY_ENABLED', True):
        return None
    
    # === 1. Пропускаем в debug-режиме для localhost ===
    if (_get_config('SECURITY_DEBUG_BYPASS', True) and 
        current_app.debug and 
        request.remote_addr in _get_config('SECURITY_ALLOWED_LOCAL_IPS', ['127.0.0.1', '::1'])):
        return None
    
    # === 2. Пропускаем статические файлы и API health checks ===
    if (request.path.startswith('/static/') or 
        request.path.startswith('/favicon') or
        request.path.startswith('/api/public/')):
        return None
    
    # === 3. Rate limiting ===
    if not _check_rate_limit(request.remote_addr):
        _log_security_event('warning', 'Превышен лимит запросов')
        abort(429)
    
    # === 4. Проверяем User-Agent ===
    user_agent = request.headers.get('User-Agent', '').lower()
    for blocked_agent in BLOCKED_USER_AGENTS:
        if blocked_agent in user_agent:
            _log_security_event('warning', 
                f'Blocked suspicious User-Agent: "{user_agent[:100]}"')
            abort(403)
    
    # === 5. Проверяем подозрительные заголовки ===
    for header_pattern in SUSPICIOUS_HEADERS:
        for header_name, header_value in request.headers.items():
            full_header = f'{header_name.lower()}:{header_value}'.lower()
            if re.search(header_pattern, full_header, re.I):
                _log_security_event('warning',
                    f'Blocked suspicious header: {header_name}',
                    extra_data={'header_value': header_value[:100]})
                abort(403)
    
    # === 6. Проверка размера запроса (DoS защита) ===
    if len(request.url) > _get_config('SECURITY_MAX_URL_LENGTH', 8192):
        _log_security_event('warning', 
            f'Blocked oversized URL ({len(request.url)} bytes)')
        abort(403)
    
    if request.content_length and request.content_length > _get_config('SECURITY_MAX_BODY_SIZE', 10*1024*1024):
        _log_security_event('warning',
            f'Blocked oversized request body ({request.content_length} bytes)')
        abort(403)
    
    if len(request.headers) > _get_config('SECURITY_MAX_HEADERS', 50):
        _log_security_event('warning',
            f'Blocked excessive headers ({len(request.headers)} count)')
        abort(403)
    
    # === 7. ✅ ПРОВЕРКА НА СКАНЕРЫ УЯЗВИМОСТЕЙ ===
    scanner_paths = [
        '/druid/', '/actuator/', '/anomaly', '/solr/',
        '/.git/', '/.env', '/wp-admin/', '/phpmyadmin/'
    ]
    
    if any(path in request.path.lower() for path in scanner_paths):
        _log_security_event('warning', 
            f'🤖 Scanner detected: {request.path}')
        # Можно не блокировать, просто логировать
        # abort(403)  # Раскомментируйте для блокировки
    
    # === 8. Проверка параметров GET/POST ===
    all_params = {}
    all_params.update(request.args)
    if request.method == 'POST' and request.form:
        all_params.update(request.form)
    
    for param_name, param_value in all_params.items():
        if not param_value:
            continue
        
        # Декодируем payload для более точной проверки
        decoded_value = _decode_payload(param_value)
        
        # Быстрая предварительная проверка
        if not _is_safe_param_value(decoded_value):
            for pattern_str, compiled_regex in COMPILED_PATTERNS:
                if compiled_regex.search(decoded_value):
                    _log_security_event('warning',
                        f'Blocked malicious param {param_name}={param_value[:50]}',
                        extra_data={
                            'pattern': pattern_str,
                            'decoded_value': decoded_value[:100]
                        })
                    abort(403)
    
    # === 9. Проверка URL path на явные атаки ===
    decoded_path = _decode_payload(request.path)
    for pattern_str, compiled_regex in COMPILED_PATTERNS:
        # Пропускаем паттерны для localhost/IP которые могут быть легитимны
        if pattern_str in [r'(?i)127\.0\.0\.1[:/]', r'(?i)0\.0\.0\.0[:/]', r'(?i)localhost[:]']:
            continue
        if compiled_regex.search(decoded_path):
            _log_security_event('warning',
                f'Blocked malicious pattern in path: {pattern_str}',
                extra_data={'path': request.path, 'decoded_path': decoded_path})
            abort(403)
    
    # === 10. Проверка JSON body если есть ===
    if request.is_json and request.json:
        try:
            json_str = _decode_payload(json.dumps(request.json))
            for pattern_str, compiled_regex in COMPILED_PATTERNS:
                if compiled_regex.search(json_str):
                    _log_security_event('warning',
                        f'Blocked malicious pattern in JSON body: {pattern_str}',
                        extra_data={'json_snippet': json_str[:200]})
                    abort(403)
        except Exception as e:
            # Логируем ошибку парсинга но не блокируем (может быть легитимный JSON)
            current_app.logger.debug(f'JSON parse warning: {e}')
    
    # === 11. Пропускаем безопасный запрос ===
    return None