"""Миграции базы и проверка запуска версии. Вызывается установщиком и up360-update
от имени пользователя сервиса, из папки версии.

Переменные окружения:
  UP360_ENV_FILE        путь к .env
  UP360_DATABASE_URL    другая база (пробный запуск на копии)
  UP360_INSTANCE_DIR    другая папка instance (пробный запуск на копии)
  UP360_INIT=1          первая установка: начальные данные
  UP360_ADMIN_PASSWORD  пароль admin при первой установке
  UP360_SETTINGS        JSON {ключ: значение} для system_settings при первой установке

В конце печатает UP360_OK. Любая ошибка — код возврата не 0.
"""
import glob
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_env():
    path = os.environ.get('UP360_ENV_FILE') or os.path.join(ROOT, '.env')
    if os.path.exists(path):
        for line in open(path, encoding='utf-8'):
            line = line.strip()
            if line and not line.startswith('#') and '=' in line:
                k, _, v = line.partition('=')
                os.environ[k.strip()] = v.strip()
    if os.environ.get('UP360_DATABASE_URL'):
        os.environ['DATABASE_URL'] = os.environ['UP360_DATABASE_URL']
        os.environ['INSTANCE_DIR'] = os.environ['UP360_INSTANCE_DIR']


def schema_problems(db):
    """Каждая колонка каждой модели должна быть в базе — иначе код упадёт на первом запросе."""
    from sqlalchemy import inspect
    insp = inspect(db.engine)
    tables = set(insp.get_table_names())
    missing = []
    for t in db.metadata.sorted_tables:
        if t.name not in tables:
            missing.append(t.name)
            continue
        cols = {c['name'] for c in insp.get_columns(t.name)}
        missing += [f'{t.name}.{c.name}' for c in t.columns if c.name not in cols]
    return missing


def main():
    load_env()
    os.chdir(ROOT)
    sys.path.insert(0, ROOT)
    import app as app_module
    from extensions import db

    app = app_module.create_app()
    with app.app_context():
        db.create_all()
        if os.environ.get('UP360_INIT') == '1':
            from seeds import seed_database
            seed_database()
        manual = getattr(app_module, '_run_manual_migrations', None)
        if manual:
            manual(app)
        for f in sorted(glob.glob(os.path.join(ROOT, 'migrations', '*.py'))):
            code = compile(open(f, encoding='utf-8').read(), f, 'exec')
            exec(code, {'__name__': '__main__', '__file__': f})
            print(f'migration {os.path.basename(f)}: выполнена')
        db.session.remove()

        if os.environ.get('UP360_INIT') == '1':
            from models import User, SystemSetting
            pwd = os.environ.get('UP360_ADMIN_PASSWORD', '')
            admin = User.query.filter_by(username='admin').first()
            if not admin:
                raise SystemExit('нет пользователя admin после начального заполнения')
            if pwd:
                admin.set_password(pwd)
            for k, v in json.loads(os.environ.get('UP360_SETTINGS') or '{}').items():
                s = SystemSetting.query.filter_by(key=k).first()
                if s:
                    s.value = str(v)
                else:
                    db.session.add(SystemSetting(key=k, value=str(v), category='general'))
            db.session.commit()
            print('начальные данные и настройки записаны')

        missing = schema_problems(db)
        if missing:
            raise SystemExit('в базе не хватает: ' + ', '.join(missing[:20]))
        print('схема базы совпадает с моделями')

    client = app.test_client()
    r = client.get(os.environ.get('UP360_HEALTH_PATH', '/login'))
    if r.status_code >= 400:
        raise SystemExit(f'страница входа ответила {r.status_code}')
    print(f'страница входа: {r.status_code}')
    print('UP360_OK')


if __name__ == '__main__':
    main()
