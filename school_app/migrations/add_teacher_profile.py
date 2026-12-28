"""Миграция 3.4.8: кадровые сведения преподавателя — должность, степень, звание, ставка, совместительство, заметка."""
COLS = [('position', 'VARCHAR(150)'), ('degree', 'VARCHAR(100)'), ('academic_title', 'VARCHAR(100)'), ('rate', 'FLOAT'), ('employment', 'VARCHAR(60)'), ('note', 'TEXT')]
try:
    from extensions import db
    from sqlalchemy import text, inspect
    have = {c['name'] for c in inspect(db.engine).get_columns('teachers')}
    added = []
    with db.engine.connect() as conn:
        for col, typ in COLS:
            if col not in have:
                conn.execute(text(f'ALTER TABLE teachers ADD COLUMN {col} {typ}'))
                added.append(col)
        conn.commit()
    print('add_teacher_profile: ' + (('добавлено: ' + ', '.join(added)) if added else 'колонки уже есть'))
except Exception as e:
    print(f'add_teacher_profile: {e}')
