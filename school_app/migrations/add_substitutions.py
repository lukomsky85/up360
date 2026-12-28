"""Миграция 3.2.99: таблица substitutions — замены и отмены пар."""
try:
    from extensions import db
    from sqlalchemy import inspect
    import models  # noqa: F401
    db.create_all()
    print('add_substitutions: substitutions —', 'есть' if 'substitutions' in inspect(db.engine).get_table_names() else 'НЕТ')
except Exception as e:
    print(f'add_substitutions: {e}')
