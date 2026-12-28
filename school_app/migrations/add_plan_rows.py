"""Миграция 3.4.7: учебные планы как в ММИС — реквизиты плана и таблица строк плана academic_plan_rows."""
COLS = [('code', 'VARCHAR(30)'), ('title', 'VARCHAR(300)'), ('start_year', 'INTEGER'), ('study_form', 'VARCHAR(40)'),
        ('plan_type', 'VARCHAR(60)'), ('qualification', 'VARCHAR(200)'), ('faculty_id', 'INTEGER'),
        ('terms_per_course', 'INTEGER'), ('approved', 'VARCHAR(120)')]
try:
    from extensions import db
    from sqlalchemy import text, inspect
    import models  # noqa: F401
    have = {c['name'] for c in inspect(db.engine).get_columns('academic_plans')}
    added = []
    with db.engine.connect() as conn:
        for col, typ in COLS:
            if col not in have:
                conn.execute(text(f'ALTER TABLE academic_plans ADD COLUMN {col} {typ}'))
                added.append(col)
        conn.commit()
    db.create_all()
    ok = 'academic_plan_rows' in inspect(db.engine).get_table_names()
    print('add_plan_rows: academic_plan_rows —', 'есть' if ok else 'НЕТ', '| добавлено колонок:', ', '.join(added) or 'нет')
except Exception as e:
    print(f'add_plan_rows: {e}')
