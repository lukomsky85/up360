"""Расширяет users.password_hash до VARCHAR(256) для Werkzeug scrypt.

SQLite не применяет ограничение VARCHAR физически, поэтому перестройка таблицы
не нужна. MySQL/MariaDB и PostgreSQL изменяют колонку без потери данных.
Повторный запуск безопасен.
"""
from sqlalchemy import inspect, text

from extensions import db


def main():
    inspector = inspect(db.engine)
    column = next(
        (c for c in inspector.get_columns('users') if c['name'] == 'password_hash'),
        None,
    )
    if column is None:
        raise RuntimeError('users.password_hash не найдена')
    if (getattr(column['type'], 'length', None) or 0) >= 256:
        print('expand_password_hash: длина уже достаточна')
        return

    dialect = db.engine.dialect.name
    if dialect == 'sqlite':
        print('expand_password_hash: SQLite не ограничивает VARCHAR, изменение не требуется')
        return
    if dialect in ('mysql', 'mariadb'):
        statement = 'ALTER TABLE users MODIFY COLUMN password_hash VARCHAR(256) NOT NULL'
    elif dialect == 'postgresql':
        statement = 'ALTER TABLE users ALTER COLUMN password_hash TYPE VARCHAR(256)'
    else:
        raise RuntimeError(f'Неподдерживаемая СУБД: {dialect}')

    with db.engine.begin() as conn:
        conn.execute(text(statement))
    print('expand_password_hash: password_hash расширен до VARCHAR(256)')


if __name__ == '__main__':
    main()
else:
    main()
