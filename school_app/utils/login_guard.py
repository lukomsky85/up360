"""Ограничение попыток входа с общей SQLite-базой для всех workers.

Ошибки хранилища не подавляются: вызывающий маршрут обязан отклонить попытку
входа с временной ошибкой, а не продолжать работу без защиты от перебора.
"""
import logging
import os
import sqlite3
import time

WINDOW = 15 * 60
MAX_PER_USER = 5
MAX_PER_IP = 20

log = logging.getLogger(__name__)


class LoginGuardError(RuntimeError):
    """Хранилище защиты входа недоступно; безопасное решение — отклонить запрос."""


def _db():
    from config import INSTANCE_DIR
    connection = sqlite3.connect(os.path.join(INSTANCE_DIR, 'login_guard.db'), timeout=10)
    connection.execute('CREATE TABLE IF NOT EXISTS fails (ts REAL, ip TEXT, login TEXT)')
    return connection


def _storage_error(action, exc):
    log.error('Login guard: сбой хранилища при %s (%s)', action, type(exc).__name__)
    raise LoginGuardError('Хранилище защиты входа недоступно') from exc


def blocked_for(ip, login):
    """Сколько секунд осталось до разблокировки (0 — не заблокирован)."""
    try:
        now = time.time()
        with _db() as connection:
            connection.execute('DELETE FROM fails WHERE ts < ?', (now - WINDOW,))
            for column, value, limit in (
                    ('login', (login or '').lower(), MAX_PER_USER),
                    ('ip', ip or '', MAX_PER_IP)):
                rows = connection.execute(
                    f'SELECT ts FROM fails WHERE {column} = ? ORDER BY ts', (value,)
                ).fetchall()
                if len(rows) >= limit:
                    return max(1, int(rows[-limit][0] + WINDOW - now))
    except Exception as exc:
        _storage_error('проверке блокировки', exc)
    return 0


def record_failure(ip, login):
    """Записывает неудачную попытку или вызывает LoginGuardError."""
    try:
        with _db() as connection:
            connection.execute(
                'INSERT INTO fails VALUES (?, ?, ?)',
                (time.time(), ip or '', (login or '').lower())
            )
    except Exception as exc:
        _storage_error('записи неудачной попытки', exc)


def reset(login):
    """Сбрасывает попытки пользователя или вызывает LoginGuardError."""
    try:
        with _db() as connection:
            connection.execute('DELETE FROM fails WHERE login = ?', ((login or '').lower(),))
    except Exception as exc:
        _storage_error('сбросе попыток', exc)
