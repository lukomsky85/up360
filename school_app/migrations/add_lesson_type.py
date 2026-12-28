"""Миграция 3.7.53: вид занятия в записи об уроке (lesson_records.lesson_type)."""
try:
    from extensions import db
    from sqlalchemy import text, inspect
    import models  # noqa: F401
    db.create_all()
    cols = [c['name'] for c in inspect(db.engine).get_columns('lesson_records')]
    if 'lesson_type' not in cols:
        with db.engine.connect() as conn:
            conn.execute(text('ALTER TABLE lesson_records ADD COLUMN lesson_type VARCHAR(40)'))
            conn.commit()
        print('add_lesson_type: колонка lesson_records.lesson_type добавлена')
    else:
        print('add_lesson_type: колонка уже есть — пропуск')
except Exception as e:
    print(f'add_lesson_type: {e}')
