"""Сброс входа с кодом для администратора, если телефон потерян и резервных кодов нет. Запуск от root на сервере:
    python3 totp_cli.py"""
import logging, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE); sys.path.insert(0, HERE)
logging.disable(logging.CRITICAL)
import admin_totp as T
import app as A
fa = getattr(A, 'app', None) or A.create_app()
with fa.app_context():
    from models import AdminUser, ServerSetting
    users = [fa.config.get('ADMIN_USERNAME', 'admin')] + [a.username for a in AdminUser.query.order_by(AdminUser.username).all()]
    users = list(dict.fromkeys(users))
    on = [u for u in users if T.enabled(ServerSetting, u)]
    print('Вход с кодом включён у: ' + (', '.join(on) if on else 'никого'))
    print('Обязателен для всех: ' + ('да' if T.required(ServerSetting) else 'нет'))
    if not on:
        sys.exit(0)
    for i, u in enumerate(on, 1):
        print(f'  {i}. {u}')
    ans = input('Номер учётной записи, для которой сбросить вход с кодом (Enter — выйти): ').strip()
    if not ans.isdigit() or not 1 <= int(ans) <= len(on):
        print('Ничего не изменено'); sys.exit(0)
    u = on[int(ans) - 1]
    if input(f'Сбросить для {u}? Введите «да»: ').strip().lower() != 'да':
        print('Ничего не изменено'); sys.exit(0)
    T.disable(ServerSetting, u)
    if T.required(ServerSetting) and input('Снять и требование «обязателен для всех»? (да/нет): ').strip().lower() == 'да':
        ServerSetting.set('totp_required_all', '', T.CAT)
    print(f'Сброшено: {u} войдёт по паролю и сможет настроить код заново.')
