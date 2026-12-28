"""SQLite в режиме WAL (3.7.29).

Раньше база работала в режиме DELETE: запись ждала, пока все, кто читает, закончат, — при сотнях входов
студентов и преподавателей это давало задержки и «database is locked». В режиме WAL чтение и запись
не мешают друг другу. Режим включается при первом подключении и хранится в самой базе.

Рядом с базой появляются служебные файлы school.db-wal и school.db-shm — их нельзя удалять, пока
служба работает, и нельзя копировать базу простым копированием файла: только через резервные копии
системы (они делают консистентную копию и сохраняют её одним файлом).

Выключить: SQLITE_WAL=0 в .env и перезапуск — база вернётся в режим DELETE."""
import os
import sqlite3

from sqlalchemy import event
from sqlalchemy.engine import Engine


def enabled():
    return (os.environ.get('SQLITE_WAL') or '1').strip().lower() not in ('0', 'false', 'no', 'off')


@event.listens_for(Engine, 'connect')
def _sqlite_journal(dbapi_conn, _record):
    if not isinstance(dbapi_conn, sqlite3.Connection):
        return
    try:
        cur = dbapi_conn.cursor()
        mode = (cur.execute('PRAGMA journal_mode').fetchone() or ['?'])[0]
        if mode != 'memory':
            want = 'wal' if enabled() else 'delete'
            if mode != want:
                cur.execute(f'PRAGMA journal_mode={want.upper()}')     # если база занята — попробуем в другой раз
            cur.execute('PRAGMA synchronous=NORMAL' if want == 'wal' else 'PRAGMA synchronous=FULL')
        cur.close()
    except sqlite3.Error:
        pass


def single_file(path):
    """Копию базы — в режим DELETE, чтобы это был один самодостаточный файл (скачать, перенести, проверить)."""
    try:
        c = sqlite3.connect(str(path), timeout=30)
        try:
            c.execute('PRAGMA journal_mode=DELETE')
        finally:
            c.close()
    except sqlite3.Error:
        pass
    for suf in ('-wal', '-shm'):
        try:
            os.unlink(str(path) + suf)
        except OSError:
            pass


def mode_of(path):
    try:
        c = sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=10)
        try:
            return c.execute('PRAGMA journal_mode').fetchone()[0]
        finally:
            c.close()
    except sqlite3.Error as e:
        return f'? ({e})'
