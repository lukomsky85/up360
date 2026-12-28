"""Миграция: электронный журнал — таблица journal_marks и флаг контрольного урока."""
try:
    from extensions import db
    from sqlalchemy import text, inspect
    import models  # noqa: F401 — регистрирует модели перед create_all
    db.create_all()                                   # создаёт journal_marks, если её нет
    cols = [c['name'] for c in inspect(db.engine).get_columns('lesson_records')]
    if 'is_control' not in cols:
        with db.engine.connect() as conn:
            conn.execute(text('ALTER TABLE lesson_records ADD COLUMN is_control BOOLEAN NOT NULL DEFAULT 0'))
            conn.commit()
        print('add_journal: lesson_records.is_control добавлена')
    else:
        print('add_journal: lesson_records.is_control уже есть')
    print('add_journal: journal_marks —', 'есть' if 'journal_marks' in inspect(db.engine).get_table_names() else 'НЕТ')
except Exception as e:
    print(f'add_journal: {e}')
