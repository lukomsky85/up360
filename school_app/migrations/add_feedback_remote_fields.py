"""
Миграция: добавить поля remote_id, synced_at, last_synced_at в feedbacks
Запуск: cd school_app && python migrations/add_feedback_remote_fields.py
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app
from extensions import db
from sqlalchemy import text, inspect

app = create_app()

COLUMNS = {
    'remote_id':      'VARCHAR(100)',
    'synced_at':      'DATETIME',
    'last_synced_at': 'DATETIME',
}

LICENSE_SETTINGS = [
    'license_key', 'license_status', 'license_customer',
    'license_plan', 'license_expires_at', 'license_max_users',
    'license_error', 'license_instance_id',
]

with app.app_context():
    with db.engine.connect() as conn:
        dialect = db.engine.dialect.name  # sqlite / mysql / postgresql

        # ── Feedbacks table ──────────────────────────────────────────────
        insp = inspect(db.engine)
        existing_cols = [c['name'] for c in insp.get_columns('feedbacks')]
        added = []

        for col, col_type in COLUMNS.items():
            if col not in existing_cols:
                if dialect == 'postgresql':
                    # PostgreSQL не поддерживает DATETIME — используем TIMESTAMP
                    col_type_pg = 'TIMESTAMP WITH TIME ZONE' if 'DATETIME' in col_type else col_type
                    conn.execute(text(
                        f'ALTER TABLE feedbacks ADD COLUMN "{col}" {col_type_pg}'
                    ))
                else:
                    conn.execute(text(
                        f'ALTER TABLE feedbacks ADD COLUMN `{col}` {col_type}'
                        if dialect == 'mysql'
                        else f'ALTER TABLE feedbacks ADD COLUMN {col} {col_type}'
                    ))
                added.append(col)
                print(f"  ✅ feedbacks.{col} добавлена")
            else:
                print(f"  ⏭  feedbacks.{col} уже существует")

        # ── SystemSetting: license keys ──────────────────────────────────
        existing_keys_result = conn.execute(
            text("SELECT key FROM system_settings WHERE key LIKE 'license%'")
        ).fetchall()
        existing_keys = {r[0] for r in existing_keys_result}

        for k in LICENSE_SETTINGS:
            if k not in existing_keys:
                conn.execute(text(
                    "INSERT INTO system_settings (key, value, category, value_type) "
                    "VALUES (:k, '', 'license', 'string')"
                ), {'k': k})
                print(f"  ✅ system_setting: {k} добавлена")

        conn.commit()

    print(f"\n✅ Миграция завершена ({dialect})")
    if added:
        print(f"   Добавлены поля: {', '.join(added)}")
