"""Адрес сервера лицензий: внутренний (для запросов приложения) и публичный (для людей).

Облачные школы ходят на сервер лицензий напрямую внутри сервера (http://127.0.0.1:5001),
а людям показывается публичный адрес (по умолчанию https://up-360.ru). Школы на своём
сервере (самостоятельная установка) настраивают публичный адрес сами.
"""
import ipaddress
import os
from urllib.parse import urlparse

DEFAULT_PUBLIC = 'https://up-360.ru'


def base_url(url):
    """'https://host/api/v1/' → 'https://host'."""
    u = (url or '').strip().rstrip('/')
    return u[:-7] if u.endswith('/api/v1') else u


def is_internal(url):
    """Адрес на этом же сервере (127.0.0.1, localhost) — так подключены облачные школы.
    Адреса локальной сети (192.168.* и т. п.) внутренними не считаются: их настраивает клиент."""
    host = (urlparse(base_url(url)).hostname or '').lower()
    if not host:
        return False
    if host == 'localhost':
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def public_url(url):
    """Адрес сервера лицензий, который можно показать пользователю или открыть в браузере."""
    if url and not is_internal(url):
        return base_url(url)
    return (os.environ.get('LICENSE_SERVER_PUBLIC_URL') or DEFAULT_PUBLIC).rstrip('/')
