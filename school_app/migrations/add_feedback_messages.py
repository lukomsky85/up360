"""
Миграция: создать таблицу feedback_messages
Запуск: cd school_app && python migrations/add_feedback_messages.py
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import create_app
from extensions import db
from sqlalchemy import text, inspect

app = create_app()

with app.app_context():
    insp = inspect(db.engine)
    dialect = db.engine.dialect.name

    if 'feedback_messages' not in insp.get_table_names():
        if dialect == 'postgresql':
            db.engine.execute(text('''
                CREATE TABLE feedback_messages (
                    id SERIAL PRIMARY KEY,
                    feedback_id INTEGER NOT NULL REFERENCES feedbacks(id) ON DELETE CASCADE,
                    sender_type VARCHAR(20) NOT NULL DEFAULT 'support',
                    sender_name VARCHAR(100),
                    body TEXT NOT NULL,
                    remote_msg_id VARCHAR(50),
                    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
                    is_read BOOLEAN DEFAULT FALSE
                )
            '''))
        else:
            with db.engine.connect() as conn:
                conn.execute(text('''
                    CREATE TABLE feedback_messages (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        feedback_id INTEGER NOT NULL
                            REFERENCES feedbacks(id) ON DELETE CASCADE,
                        sender_type VARCHAR(20) NOT NULL DEFAULT "support",
                        sender_name VARCHAR(100),
                        body TEXT NOT NULL,
                        remote_msg_id VARCHAR(50),
                        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                        is_read INTEGER DEFAULT 0
                    )
                '''))
                conn.commit()
        print("✅ Таблица feedback_messages создана")

        # Переносим существующие developer_response в messages
        with db.engine.connect() as conn:
            rows = conn.execute(text(
                "SELECT id, developer_response, updated_at "
                "FROM feedbacks WHERE developer_response IS NOT NULL AND developer_response != ''"
            )).fetchall()
            migrated = 0
            for row in rows:
                conn.execute(text(
                    "INSERT INTO feedback_messages "
                    "(feedback_id, sender_type, sender_name, body, created_at) "
                    "VALUES (:fid, 'support', 'Служба поддержки', :body, :ts)"
                ), {'fid': row[0], 'body': row[1], 'ts': row[2]})
                migrated += 1
            conn.commit()
            print(f"✅ Перенесено существующих ответов: {migrated}")
    else:
        print("✅ Таблица feedback_messages уже существует")

    print("Миграция завершена")
