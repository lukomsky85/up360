"""Сброс демо-инстанса к исходным данным (3.2.96). Запускается таймером раз в час.

Запуск от пользователя сервиса из папки инстанса:
    venv/bin/python deploy/demo_reset.py [--check]

1. Строит новую базу во временном файле: схема текущей версии, роли и права, демо-данные (deploy/demo_seed.py).
2. Переносит из рабочей базы настройки, которые относятся к самому инстансу (лицензия, сервер лицензий,
   тип учреждения, логотип).
3. Проверяет новую базу и копирует её поверх рабочей средствами SQLite (online backup): сервис не
   останавливается, вошедшие посетители остаются в системе — номера учебных пользователей те же.
Работает только при DEMO_MODE=true в .env: на обычном инстансе ничего не делает.
--check — только построить и проверить новую базу, рабочую не трогать.
"""
import glob
import os
import sqlite3
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEEP_PREFIXES = ('license', 'remote_feedback', 'institution_type', 'instance', 'org_logo', 'logo', 'ls_')


def load_env():
    """.env инстанса, если его можно прочитать. В облаке он доступен только root — тогда переменные
    приходят от systemd (EnvironmentFile в таймере и в demo_setup.sh)."""
    path = os.path.join(ROOT, '.env')
    try:
        lines = open(path, encoding='utf-8').read().splitlines()
    except OSError:
        return
    if lines:
        for line in lines:
            line = line.strip()
            if line and not line.startswith('#') and '=' in line:
                k, _, v = line.partition('=')
                os.environ.setdefault(k.strip(), v.strip())


def live_db_path():
    url = os.environ.get('DATABASE_URL', '')
    if url.startswith('sqlite:///'):
        return '/' + url[len('sqlite:///'):].lstrip('/')     # sqlite:////opt/... → /opt/...
    return os.path.join(ROOT, 'instance', 'school.db')


def has_key(rows):
    """Есть ли ключ, по которому инстанс ходит на сервер лицензий."""
    return any(k in ('remote_feedback_api_key', 'license_key') and v for k, v, *_ in rows)


def read_keep(path):
    """Настройки самого инстанса (лицензия, сервер лицензий, тип, логотип) из базы path."""
    c = sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=30)
    try:
        return [r for r in c.execute('select key, value, value_type, category, description from system_settings')
                if r[0] and r[0].startswith(KEEP_PREFIXES)]
    finally:
        c.close()


def read_logins(path, days=30, limit=50000):
    """3.7.19: входы в демо за последние дни — чтобы история не пропадала при ежечасном сбросе."""
    c = sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=30)
    try:
        rows = c.execute("""SELECT l.created_at, l.ip_address, l.details, u.username FROM system_logs l
                            LEFT JOIN users u ON u.id = l.user_id
                            WHERE l.action = 'login' AND datetime(l.created_at) >= datetime('now', ?)
                            ORDER BY l.id DESC LIMIT ?""", (f'-{int(days)} days', limit)).fetchall()
        last = c.execute('SELECT username, last_login FROM users WHERE last_login IS NOT NULL').fetchall()
    finally:
        c.close()
    return rows[::-1], last


def carry_logins(tmp, rows, last):
    """Переносит входы в новую базу: учебные входы сопоставляются по логину."""
    c = sqlite3.connect(tmp)
    try:
        ids = dict(c.execute('SELECT username, id FROM users').fetchall())
        c.executemany("INSERT INTO system_logs (user_id, action, details, ip_address, created_at) VALUES (?, 'login', ?, ?, ?)",
                      [(ids.get(u), d, ip, t) for t, ip, d, u in rows])
        c.executemany('UPDATE users SET last_login = ? WHERE username = ?', [(t, u) for u, t in last if u in ids])
        c.commit()
    finally:
        c.close()
    return len(rows)


def main():
    check_only = '--check' in sys.argv
    load_env()
    if os.environ.get('DEMO_MODE', '').strip().lower() not in ('1', 'true', 'yes', 'on'):
        print('DEMO_MODE не включён в .env — это не демо-инстанс, ничего не делаю.')
        return 0
    live = live_db_path()
    if not os.path.exists(live):
        print(f'нет рабочей базы {live}'); return 1
    tmp = os.path.join(os.path.dirname(live), '.demo_build.db')
    for p in (tmp, tmp + '-journal', tmp + '-wal', tmp + '-shm'):
        if os.path.exists(p):
            os.unlink(p)

    keep = []
    try:
        keep = read_keep(live)
    except sqlite3.Error as e:
        print(f'настройки инстанса не прочитаны ({e})')
    if not has_key(keep):
        # ключа лицензии в рабочей базе нет — берём настройки из копии, сделанной при включении демо
        for bk in sorted(glob.glob(os.path.join(os.path.dirname(live), 'backups', 'school_pre_demo_*.db')), reverse=True):
            try:
                cand = read_keep(bk)
            except sqlite3.Error:
                continue
            if has_key(cand):
                keep = cand
                print(f'настройки инстанса взяты из {os.path.basename(bk)}')
                break
    print(f'настройки инстанса: {len(keep)} (ключ сервера лицензий: {"есть" if has_key(keep) else "НЕТ"})')
    logins, last_logins = [], []
    try:
        logins, last_logins = read_logins(live)
    except sqlite3.Error as e:
        print(f'история входов не прочитана ({e}) — начнётся заново')

    t0 = time.time()
    os.environ['DATABASE_URL'] = 'sqlite:///' + tmp
    os.environ['DEMO_DATA'] = 'false'
    os.chdir(ROOT); sys.path.insert(0, ROOT)
    from utils.demo import DEMO_PASSWORD
    os.environ['ADMIN_PASSWORD'] = DEMO_PASSWORD
    import logging
    logging.disable(logging.WARNING)
    import app as app_module
    from extensions import db

    app = app_module.create_app()
    with app.app_context():
        assert str(db.engine.url).endswith('.demo_build.db'), db.engine.url
        db.create_all()
        from seeds import seed_database
        seed_database()
        manual = getattr(app_module, '_run_manual_migrations', None)
        if manual:
            manual(app)
        for f in sorted(glob.glob(os.path.join(ROOT, 'migrations', '*.py'))):
            exec(compile(open(f, encoding='utf-8').read(), f, 'exec'), {'__name__': '__main__', '__file__': f})
        db.session.remove()
        from models import SystemSetting
        for key, value, vtype, cat, desc in keep:
            s = SystemSetting.query.filter_by(key=key).first()
            if not s:
                s = SystemSetting(key=key, category=cat or 'general', description=desc)
                db.session.add(s)
            s.value = value
            if vtype:
                s.value_type = vtype
        db.session.commit()
        sys.path.insert(0, os.path.join(ROOT, 'deploy'))
        import demo_seed
        stats = demo_seed.fill()
        db.session.remove()
        db.engine.dispose()

    c = sqlite3.connect(tmp)
    ok = c.execute('pragma integrity_check').fetchone()[0]
    users = c.execute("select count(*) from users where username in ('admin','metodist','zavotd','prepod')").fetchone()[0]
    c.close()
    if ok != 'ok' or users != 4:
        print(f'СТОП: новая база не прошла проверку (integrity={ok}, учебных входов {users}) — рабочая не тронута')
        return 1
    try:
        stats['входов перенесено'] = carry_logins(tmp, logins, last_logins)
    except sqlite3.Error as e:
        print(f'история входов не перенесена ({e})')
    print('Демо-данные: ' + ', '.join(f'{k} {v}' for k, v in stats.items()) + f' — за {time.time() - t0:.1f} с')

    if check_only:
        os.unlink(tmp)
        print('Проверка (--check): рабочая база не изменена')
        return 0
    src, dst = sqlite3.connect(tmp), sqlite3.connect(live, timeout=60)
    try:
        src.backup(dst)
    finally:
        dst.close(); src.close()
    os.unlink(tmp)
    print(f'Сброс выполнен: {live}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
