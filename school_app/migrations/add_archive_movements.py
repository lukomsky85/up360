"""Миграция 3.4.0: архив групп по учебным годам, история движения студентов, пересдачи, соответствие при переносе."""
try:
    from extensions import db
    from sqlalchemy import text, inspect
    import models  # noqa: F401
    db.create_all()                                   # student_movements, grade_attempts, import_map
    cols = [c['name'] for c in inspect(db.engine).get_columns('student_groups')]
    with db.engine.connect() as conn:
        if 'academic_year' not in cols:
            conn.execute(text('ALTER TABLE student_groups ADD COLUMN academic_year VARCHAR(9)'))
        if 'is_archived' not in cols:
            conn.execute(text('ALTER TABLE student_groups ADD COLUMN is_archived BOOLEAN NOT NULL DEFAULT 0'))
        conn.commit()
    names = set(inspect(db.engine).get_table_names())
    cols = [c['name'] for c in inspect(db.engine).get_columns('student_groups')]
    print('add_archive_movements:', ', '.join(f'{t} — {"есть" if t in names else "НЕТ"}'
                                              for t in ('student_movements', 'grade_attempts', 'import_map')),
          '| student_groups.academic_year, is_archived —', 'есть' if {'academic_year', 'is_archived'} <= set(cols) else 'НЕТ')
except Exception as e:
    print(f'add_archive_movements: {e}')
