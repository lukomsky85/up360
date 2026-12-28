"""Миграция: добавить is_read в таблицу feedbacks"""
try:
    from extensions import db
    with db.engine.connect() as conn:
        # Проверяем есть ли уже колонка
        from sqlalchemy import text, inspect
        inspector = inspect(db.engine)
        cols = [c['name'] for c in inspector.get_columns('feedbacks')]
        if 'is_read' not in cols:
            conn.execute(text(
                'ALTER TABLE feedbacks ADD COLUMN is_read BOOLEAN NOT NULL DEFAULT 0'
            ))
            conn.commit()
            print('add_feedback_is_read: колонка добавлена')
        else:
            print('add_feedback_is_read: уже существует')
except Exception as e:
    print(f'add_feedback_is_read: {e}')
