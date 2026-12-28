"""
Миграция: добавить таблицу посещаемости (v3.2.5)
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    from app import create_app
    from extensions import db
    app = create_app()
    with app.app_context():
        from sqlalchemy import inspect, text
        insp = inspect(db.engine)
        if 'attendances' not in insp.get_table_names():
            db.create_all()
            print('add_attendance: таблица attendances создана')
        else:
            print('add_attendance: таблица уже существует — пропуск')
except Exception as e:
    print(f'add_attendance: {e}')
