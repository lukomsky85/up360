"""Миграция: users.email_confirmed_at — подтверждение email.
Адреса, которые уже были в системе до этой версии, считаются подтверждёнными (ими пользовались),
кроме служебных @school.local. Новые и изменённые адреса подтверждаются по ссылке из письма."""
try:
    from extensions import db
    from sqlalchemy import text, inspect
    cols = [c['name'] for c in inspect(db.engine).get_columns('users')]
    if 'email_confirmed_at' not in cols:
        with db.engine.connect() as conn:
            conn.execute(text('ALTER TABLE users ADD COLUMN email_confirmed_at DATETIME'))
            n = conn.execute(text("UPDATE users SET email_confirmed_at = CURRENT_TIMESTAMP "
                                  "WHERE email IS NOT NULL AND email != '' AND lower(email) NOT LIKE '%@school.local'")).rowcount
            conn.commit()
        print(f'add_email_confirm: колонка добавлена, прежние адреса считаются подтверждёнными: {n}')
    else:
        print('add_email_confirm: колонка уже есть')
except Exception as e:
    print(f'add_email_confirm: {e}')
