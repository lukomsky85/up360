"""Миграция: КТП — таблицы thematic_plans, thematic_plan_items и привязка занятия журнала к теме КТП."""
try:
    from extensions import db
    from sqlalchemy import text, inspect
    import models  # noqa: F401 — регистрирует модели перед create_all
    db.create_all()                                   # создаёт таблицы КТП, если их нет
    cols = [c['name'] for c in inspect(db.engine).get_columns('lesson_records')]
    with db.engine.connect() as conn:
        if 'ktp_item_id' not in cols:
            conn.execute(text('ALTER TABLE lesson_records ADD COLUMN ktp_item_id INTEGER'))
            print('add_ktp: lesson_records.ktp_item_id добавлена')
        conn.execute(text('CREATE INDEX IF NOT EXISTS ix_lesson_records_ktp_item_id ON lesson_records (ktp_item_id)'))
        conn.commit()
    names = inspect(db.engine).get_table_names()
    print('add_ktp: thematic_plans —', 'есть' if 'thematic_plans' in names else 'НЕТ',
          '| thematic_plan_items —', 'есть' if 'thematic_plan_items' in names else 'НЕТ')
except Exception as e:
    print(f'add_ktp: {e}')
