"""Новый пароль пользователю из консоли сервера — когда администратор сам не может войти (3.2.97).

    sudo up360-password admin        задать новый случайный пароль (показывается один раз)
    sudo up360-password --list       администраторы системы

Запускается от пользователя сервиса (обёртка up360-password делает это сама).
"""
import os
import secrets
import string
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'deploy'))


def main():
    args = sys.argv[1:]
    if not args or args[0] in ('-h', '--help', 'help'):
        print(__doc__.strip()); return 0
    from migrate_check import load_env
    load_env()
    os.chdir(ROOT); sys.path.insert(0, ROOT)
    import logging
    logging.disable(logging.WARNING)
    from app import create_app
    from extensions import db
    from models import User, SystemLog
    app = create_app()
    with app.app_context():
        if args[0] == '--list':
            for u in User.query.filter_by(role='admin').order_by(User.username).all():
                print(f'{u.username:<20} {"активен" if u.is_active else "отключён":<9} {u.email or "—"}')
            return 0
        user = User.query.filter_by(username=args[0]).first()
        if not user:
            print(f'Пользователь «{args[0]}» не найден. Список администраторов: up360-password --list'); return 1
        abc = string.ascii_letters + string.digits
        pwd = ''.join(secrets.choice(abc) for _ in range(14))
        user.set_password(pwd)
        user.is_active = True
        db.session.add(SystemLog(user_id=user.id, action='password_reset', resource_type='user', resource_id=user.id,
                                 details='Пароль задан из консоли сервера (up360-password)', ip_address='console'))
        db.session.commit()
        try:
            from utils.login_guard import reset
            reset(user.username)
        except Exception:
            pass
        print(f'Логин:  {user.username}\nПароль: {pwd}    ← запишите, больше он не показывается.'
              f'\nПосле входа смените его в профиле.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
