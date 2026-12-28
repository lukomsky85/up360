"""Миграция 3.4.1: нагрузка в формате ММИС (таблица load_rows)."""
try:
    from extensions import db
    from sqlalchemy import inspect
    import models  # noqa: F401
    db.create_all()
    print('add_load_rows: load_rows —', 'есть' if 'load_rows' in inspect(db.engine).get_table_names() else 'НЕТ')
except Exception as e:
    print(f'add_load_rows: {e}')
