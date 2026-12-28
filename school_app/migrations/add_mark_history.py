"""Миграция 3.2.98: таблица mark_history — история изменений оценок и пропусков."""
try:
    from extensions import db
    from sqlalchemy import inspect
    import models  # noqa: F401 — регистрирует модели перед create_all
    db.create_all()
    print('add_mark_history: mark_history —', 'есть' if 'mark_history' in inspect(db.engine).get_table_names() else 'НЕТ')
except Exception as e:
    print(f'add_mark_history: {e}')
