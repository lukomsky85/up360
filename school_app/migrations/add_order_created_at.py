#!/usr/bin/env python3
"""Миграция: Добавление поля created_at в таблицу orders"""
import sys, os
from datetime import datetime, timezone
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app
from extensions import db
from sqlalchemy import text

def upgrade():
    app = create_app()
    with app.app_context():
        try:
            from sqlalchemy import inspect as sa_inspect
            existing = sa_inspect(db.engine).get_table_names()

            # Таблица может называться orders или order
            table = None
            for t in ('orders', 'order', '"order"'):
                if t.strip('"') in existing:
                    table = t.strip('"')
                    break

            if not table:
                print("Таблица orders/order не найдена — пропущено")
                return

            # Квотируем имя таблицы
            qtable = f'"{table}"'
            result = db.session.execute(text(f'PRAGMA table_info({qtable})'))
            columns = [row[1] for row in result.fetchall()]

            if 'created_at' not in columns:
                db.session.execute(text(
                    f'ALTER TABLE {qtable} ADD COLUMN created_at DATETIME'
                ))
                now = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
                db.session.execute(text(
                    f'UPDATE {qtable} SET created_at = :now WHERE created_at IS NULL'
                ), {'now': now})
                db.session.commit()
                print(f'created_at добавлена в {table}')
            else:
                print(f'created_at уже существует в {table}')
        except Exception as e:
            print(f'Ошибка: {e}')
            db.session.rollback()

if __name__ == '__main__':
    upgrade()
