"""Идемпотентно удаляет устаревшие plaintext-пароли из существующих баз.

Хеши паролей не изменяются. Колонки остаются для совместимости со старой схемой
и могут быть удалены отдельным релизом после проверки всех установок.
"""
from sqlalchemy import inspect, text

TABLES = ('client_accounts', 'admin_users')


def run(db):
    """Очищает только существующие колонки и возвращает число затронутых строк."""
    tables = set(inspect(db.engine).get_table_names())
    cleared = 0
    try:
        for table in TABLES:
            if table not in tables:
                continue
            columns = {column['name'] for column in inspect(db.engine).get_columns(table)}
            if 'plain_password' not in columns:
                continue
            result = db.session.execute(text(
                f'UPDATE {table} SET plain_password = NULL WHERE plain_password IS NOT NULL'
            ))
            cleared += max(0, result.rowcount)
        db.session.commit()
        return cleared
    except Exception:
        db.session.rollback()
        raise
