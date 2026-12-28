"""Миграция 3.4.2: users.must_change_password — обязательная смена стартового пароля."""
try:
    from extensions import db
    from sqlalchemy import text, inspect
    cols = [c['name'] for c in inspect(db.engine).get_columns('users')]
    if 'must_change_password' not in cols:
        with db.engine.connect() as conn:
            conn.execute(text('ALTER TABLE users ADD COLUMN must_change_password BOOLEAN NOT NULL DEFAULT 0'))
            conn.commit()
        print('add_must_change_password: колонка добавлена')
    else:
        print('add_must_change_password: колонка уже есть')
except Exception as e:
    print(f'add_must_change_password: {e}')
