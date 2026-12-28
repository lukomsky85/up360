#!/usr/bin/env python3
"""Миграция: Добавление поля head_id в таблицу departments"""
import sys, os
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

            # Таблица может называться departments или department
            table = None
            for t in ('departments', 'department'):
                if t in existing:
                    table = t
                    break

            if not table:
                print("Таблица departments не найдена — пропущено")
                return

            result = db.session.execute(text(f'PRAGMA table_info({table})'))
            columns = [row[1] for row in result.fetchall()]

            if 'head_id' not in columns:
                db.session.execute(text(
                    f'ALTER TABLE {table} ADD COLUMN head_id INTEGER REFERENCES teacher(id)'
                ))
                db.session.commit()
                print(f'head_id добавлена в {table}')
            else:
                print(f'head_id уже существует в {table}')
        except Exception as e:
            print(f'Ошибка: {e}')
            db.session.rollback()

if __name__ == '__main__':
    upgrade()
