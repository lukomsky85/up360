"""
Миграция: last_seen_version в SystemSetting (v3.2.14)
При обновлении сразу записывает текущую версию — баннер не показывается
пока пользователь не выйдет и не войдёт снова после следующего обновления.
"""
try:
    from version import VERSION
    from models import SystemSetting
    from extensions import db

    setting = SystemSetting.query.filter_by(key='last_seen_version').first()
    if setting:
        # Если версия старая — оставляем (баннер покажется)
        # Если записи нет — создаём с текущей (первый деплой, баннер не нужен)
        pass
    else:
        setting = SystemSetting(
            key='last_seen_version',
            value=VERSION,
            category='system'
        )
        db.session.add(setting)
        db.session.commit()
        print(f'add_last_seen_version: создана запись = {VERSION}')
except Exception as e:
    print(f'add_last_seen_version: {e}')
