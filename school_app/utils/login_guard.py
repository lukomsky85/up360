"""Ограничение попыток входа. Хранилище — отдельная SQLite-база в instance/,
общая для всех воркеров gunicorn. Не более 5 неудачных попыток на логин и
20 на IP-адрес за 15 минут; затем вход блокируется до конца окна."""
import os, sqlite3, time

WINDOW = 15 * 60
MAX_PER_USER = 5
MAX_PER_IP = 20


def _db():
    from config import INSTANCE_DIR
    c = sqlite3.connect(os.path.join(INSTANCE_DIR, 'login_guard.db'), timeout=10)
    c.execute('CREATE TABLE IF NOT EXISTS fails (ts REAL, ip TEXT, login TEXT)')
    return c


def blocked_for(ip, login):
    """Сколько секунд осталось до разблокировки (0 — не заблокирован)."""
    try:
        now = time.time()
        with _db() as c:
            c.execute('DELETE FROM fails WHERE ts < ?', (now - WINDOW,))
            for col, val, lim in (('login', (login or '').lower(), MAX_PER_USER), ('ip', ip or '', MAX_PER_IP)):
                rows = c.execute(f'SELECT ts FROM fails WHERE {col} = ? ORDER BY ts', (val,)).fetchall()
                if len(rows) >= lim:
                    return max(1, int(rows[-lim][0] + WINDOW - now))
    except Exception:
        pass
    return 0


def record_failure(ip, login):
    try:
        with _db() as c:
            c.execute('INSERT INTO fails VALUES (?, ?, ?)', (time.time(), ip or '', (login or '').lower()))
    except Exception:
        pass


def reset(login):
    try:
        with _db() as c:
            c.execute('DELETE FROM fails WHERE login = ?', ((login or '').lower(),))
    except Exception:
        pass
