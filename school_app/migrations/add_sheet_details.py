"""Миграция 3.4.3: № зачётной книжки и реквизиты ведомости (курс, часы, ЗЕТ, дата экзамена, дата закрытия)."""
COLS = [('students', 'record_book', 'VARCHAR(30)'), ('grade_sheets', 'course', 'INTEGER'),
        ('grade_sheets', 'hours', 'FLOAT'), ('grade_sheets', 'zet', 'FLOAT'),
        ('grade_sheets', 'exam_date', 'DATE'), ('grade_sheets', 'closed_at', 'DATETIME')]
try:
    from extensions import db
    from sqlalchemy import text, inspect
    insp = inspect(db.engine)
    added = []
    with db.engine.connect() as conn:
        for table, col, typ in COLS:
            if col not in {c['name'] for c in insp.get_columns(table)}:
                conn.execute(text(f'ALTER TABLE {table} ADD COLUMN {col} {typ}'))
                added.append(f'{table}.{col}')
        conn.commit()
    print('add_sheet_details: ' + (('добавлено: ' + ', '.join(added)) if added else 'колонки уже есть'))
except Exception as e:
    print(f'add_sheet_details: {e}')
