"""Резервные копии базы (3.7.22): список с типами, автокопия по расписанию из настроек, безопасное восстановление
(через SQLite backup API, с подтягиванием схемы копии до текущей версии), загрузка копии из файла."""
import fcntl
import os
import re
import shutil
import sqlite3
import tempfile
import threading
from datetime import datetime, timedelta
from pathlib import Path

NAME_RE = re.compile(r'^school_[a-z_]+?_?\d{8}_\d{6}\.db$')
KINDS = [  # префикс → (код, подпись)
    ('school_backup_', 'manual', 'Вручную'),
    ('school_auto_', 'auto', 'Автокопия'),
    ('school_emergency_backup_', 'emergency', 'Перед восстановлением'),
    ('school_upload_', 'upload', 'Загружена из файла'),
    ('school_pre_mmis_', 'service', 'Перед переносом из ММИС'),
    ('school_pre_merge_subjects_', 'service', 'Перед объединением дисциплин'),
    ('school_pre_demo_', 'service', 'Перед включением демо'),
    ('school_pre_sync_', 'service', 'Перед подключением к головной'),
]
CHECK_EVERY = timedelta(minutes=5)
UPLOAD_MAX = 2 * 1024 ** 3


def upload_limit():
    """Сколько можно загрузить на странице копий: 2 ГБ, если Flask умеет лимит на один запрос (3.1+), иначе общий."""
    from flask import current_app
    try:
        from importlib.metadata import version
        major, minor = (int(x) for x in version('flask').split('.')[:2])
    except Exception:
        major, minor = 0, 0
    if (major, minor) >= (3, 1):
        return UPLOAD_MAX
    return current_app.config.get('MAX_CONTENT_LENGTH') or UPLOAD_MAX
FREQ_LABEL = {'daily': 'каждый день', 'weekly': 'каждый понедельник', 'monthly': 'первого числа каждого месяца'}


# ── пути ──────────────────────────────────────────────────────────────────────
def backup_dir(app=None):
    from flask import current_app
    app = app or current_app
    d = Path(app.config.get('BACKUP_FOLDER') or os.path.join(app.instance_path, 'backups'))
    d.mkdir(parents=True, exist_ok=True)
    return d


def db_path(app=None):
    from flask import current_app
    app = app or current_app
    uri = app.config.get('SQLALCHEMY_DATABASE_URI', '')
    if uri.startswith('sqlite:///'):
        rel = uri.replace('sqlite:///', '', 1).split('?')[0]
        return Path(rel) if os.path.isabs(rel) else Path(app.instance_path) / rel
    return None


def is_backup_name(name):
    return bool(name) and name == Path(name).name and bool(NAME_RE.match(name))


def kind_of(name):
    for pref, code, label in KINDS:
        if name.startswith(pref):
            return code, label
    return 'other', 'Копия'


def stamp():
    return datetime.now().strftime('%Y%m%d_%H%M%S')


def free_name(d, prefix):
    """Имя новой копии; если такое уже есть (две копии в одну секунду) — ждём следующую секунду."""
    import time
    for _ in range(5):
        p = Path(d) / f'{prefix}{stamp()}.db'
        if not p.exists():
            return p
        time.sleep(1)
    raise RuntimeError('не удалось подобрать имя файла')


# ── копирование и проверка ────────────────────────────────────────────────────
def sqlite_copy(src, dst):
    s, t = sqlite3.connect(str(src)), sqlite3.connect(str(dst))
    try:
        s.backup(t)
    finally:
        t.close()
        s.close()
    try:
        os.chmod(dst, 0o600)
    except OSError:
        pass


def check_file(path):
    """(ok, текст) — целая ли это база Учебного Плана."""
    try:
        with open(path, 'rb') as f:
            if f.read(16) != b'SQLite format 3\x00':
                return False, 'это не файл базы SQLite'
        con = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
        try:
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if 'users' not in tables or 'system_settings' not in tables:
                return False, 'в файле нет таблиц Учебного Плана'
            res = con.execute('PRAGMA quick_check').fetchone()[0]
            if res != 'ok':
                return False, 'файл повреждён'
            n = con.execute('SELECT COUNT(*) FROM users').fetchone()[0]
        finally:
            con.close()
        return True, f'пользователей: {n}'
    except Exception as e:
        return False, f'файл не читается ({e.__class__.__name__})'


def make_backup(prefix='school_backup_', app=None):
    src = db_path(app)
    if not src or not src.exists():
        raise RuntimeError('рабочая база не найдена')
    d = backup_dir(app)
    free = shutil.disk_usage(d).free
    if free < src.stat().st_size * 2 + 50 * 1024 * 1024:
        raise RuntimeError('мало места на диске')
    dst = free_name(d, prefix)
    sqlite_copy(src, dst)
    from utils.sqlite_wal import single_file
    single_file(dst)                                   # копия — один файл, без -wal/-shm
    return dst


def list_backups(app=None):
    d = backup_dir(app)
    out = []
    for f in d.glob('*.db'):
        if not f.is_file() or not is_backup_name(f.name):
            continue
        st = f.stat()
        code, label = kind_of(f.name)
        out.append({'name': f.name, 'kind': code, 'label': label, 'mtime': datetime.fromtimestamp(st.st_mtime), 'size': st.st_size})
    out.sort(key=lambda x: x['mtime'], reverse=True)
    return out


def human_size(n):
    if n >= 1024 ** 3:
        return f'{n / 1024 ** 3:.1f} ГБ'.replace('.', ',')
    if n >= 1024 ** 2:
        return f'{n / 1024 ** 2:.1f} МБ'.replace('.', ',')
    return f'{max(n, 0) / 1024:.0f} КБ'


def ago(dt, now=None):
    now = now or datetime.now()
    s = (now - dt).total_seconds()
    if s < 90:
        return 'только что'
    m = int(s // 60)
    if m < 60:
        return f'{m} мин назад'
    h = m // 60
    if h < 24:
        return f'{h} ч назад'
    d = h // 24
    if d == 1:
        return 'вчера'
    w = 'день' if d % 10 == 1 and d % 100 != 11 else 'дня' if 2 <= d % 10 <= 4 and not 12 <= d % 100 <= 14 else 'дней'
    return f'{d} {w} назад'


# ── восстановление ────────────────────────────────────────────────────────────
def _align_schema(path, live):
    """Добавляет в копию таблицы, столбцы и индексы, которые есть в текущей базе (копия из старой версии)."""
    added = 0
    lc = sqlite3.connect(f'file:{live}?mode=ro', uri=True)
    bc = sqlite3.connect(str(path))
    try:
        btab = {r[0] for r in bc.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for name, sql in lc.execute("SELECT name, sql FROM sqlite_master WHERE type='table' AND sql IS NOT NULL "
                                     "AND name NOT LIKE 'sqlite_%'").fetchall():
            if name not in btab:
                bc.execute(sql); added += 1
                continue
            have = {r[1] for r in bc.execute(f'PRAGMA table_info("{name}")')}
            for _cid, col, typ, notnull, dflt, _pk in lc.execute(f'PRAGMA table_info("{name}")').fetchall():
                if col in have:
                    continue
                ddl = f'ALTER TABLE "{name}" ADD COLUMN "{col}" {typ or ""}'
                if dflt is not None:
                    ddl += f' DEFAULT {dflt}'
                    if notnull:
                        ddl += ' NOT NULL'
                bc.execute(ddl); added += 1
        bidx = {r[0] for r in bc.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        for name, sql in lc.execute("SELECT name, sql FROM sqlite_master WHERE type='index' AND sql IS NOT NULL").fetchall():
            if name not in bidx:
                try:
                    bc.execute(sql); added += 1
                except sqlite3.Error:
                    pass
        bc.commit()
    finally:
        bc.close()
        lc.close()
    return added


def restore(name, app=None):
    """Возвращает базу к копии. Перед этим текущая база сохраняется («Перед восстановлением»).
    → (имя копии текущей базы, сколько элементов схемы добавлено)."""
    from extensions import db
    d, live = backup_dir(app), db_path(app)
    src = d / name
    if not is_backup_name(name) or not src.exists():
        raise RuntimeError('копия не найдена')
    ok, why = check_file(src)
    if not ok:
        raise RuntimeError(why)
    tmp = Path(tempfile.mkdtemp(prefix='restore_', dir=str(d)))
    try:
        work = tmp / 'r.db'
        sqlite_copy(src, work)
        from utils.sqlite_wal import single_file
        single_file(work)
        added = _align_schema(work, live)
        ok, why = check_file(work)
        if not ok:
            raise RuntimeError(why)
        safety = make_backup('school_emergency_backup_', app)
        db.session.remove()
        db.engine.dispose()
        sqlite_copy(work, live)
        db.engine.dispose()
        return safety.name, added
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def accept_upload(fs, app=None):
    """Сохраняет загруженный файл как копию «Загружена из файла» после проверки."""
    d = backup_dir(app)
    tmp = d / f'.upload_{stamp()}.part'
    fs.save(str(tmp))
    try:
        ok, why = check_file(tmp)
        if not ok:
            raise RuntimeError(why)
        dst = free_name(d, 'school_upload_')
        os.replace(tmp, dst)
        try:
            os.chmod(dst, 0o600)
        except OSError:
            pass
        return dst.name, why
    finally:
        if tmp.exists():
            tmp.unlink()


# ── автокопия ─────────────────────────────────────────────────────────────────
def _setting(key, default):
    from models import SystemSetting
    s = SystemSetting.query.filter_by(key=key).first()
    return (s.value if s and s.value not in (None, '') else default)


def auto_settings():
    en = str(_setting('auto_backup_enabled', 'true')).lower() in ('true', '1', 'on', 'yes')
    freq = _setting('backup_frequency', 'daily')
    freq = freq if freq in FREQ_LABEL else 'daily'
    tm = str(_setting('backup_time', '02:00'))
    if not re.fullmatch(r'\d{1,2}:\d{2}', tm) or int(tm.split(':')[0]) > 23 or int(tm.split(':')[1]) > 59:
        tm = '02:00'
    try:
        keep = max(1, min(int(_setting('backup_retention', '30')), 365))
    except (TypeError, ValueError):
        keep = 30
    return {'enabled': en, 'freq': freq, 'time': f'{int(tm.split(":")[0]):02d}:{tm.split(":")[1]}', 'keep': keep,
            'label': f'{FREQ_LABEL[freq]} в {int(tm.split(":")[0]):02d}:{tm.split(":")[1]}'}


def last_slot(cfg, now=None):
    """Последний момент по расписанию, не позже now."""
    now = now or datetime.now()
    h, m = map(int, cfg['time'].split(':'))
    t = now.replace(hour=h, minute=m, second=0, microsecond=0)
    if cfg['freq'] == 'weekly':
        t -= timedelta(days=now.weekday())
        if t > now:
            t -= timedelta(days=7)
    elif cfg['freq'] == 'monthly':
        t = t.replace(day=1)
        if t > now:
            t = (t - timedelta(days=1)).replace(day=1)
    elif t > now:
        t -= timedelta(days=1)
    return t


def next_slot(cfg, now=None):
    now = now or datetime.now()
    t = last_slot(cfg, now)
    if cfg['freq'] == 'weekly':
        return t + timedelta(days=7)
    if cfg['freq'] == 'monthly':
        return (t + timedelta(days=32)).replace(day=1)
    return t + timedelta(days=1)


def _autos(d):
    return sorted((f for f in d.glob('school_auto_*.db') if is_backup_name(f.name)), key=lambda f: f.stat().st_mtime, reverse=True)


def is_due(cfg, d, now=None):
    if not cfg['enabled']:
        return False
    a = _autos(d)
    return not a or datetime.fromtimestamp(a[0].stat().st_mtime) < last_slot(cfg, now)


def prune(d, keep):
    gone = 0
    for f in _autos(d)[keep:]:
        try:
            f.unlink(); gone += 1
        except OSError:
            pass
    return gone


def run_auto(app):
    """Автокопия: под файловой блокировкой, чтобы два процесса не сделали её дважды."""
    with app.app_context():
        d = backup_dir(app)
        lock = open(d / '.auto.lock', 'w')
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            lock.close()
            return None
        try:
            cfg = auto_settings()
            if not is_due(cfg, d):
                return None
            f = make_backup('school_auto_', app)
            prune(d, cfg['keep'])
            try:
                from extensions import db
                from models import SystemLog
                db.session.add(SystemLog(user_id=None, action='create_backup', details=f'Автокопия {f.name}'))
                db.session.commit()
            except Exception:
                from extensions import db
                db.session.rollback()
            return f.name
        except Exception as e:
            app.logger.warning(f'Автокопия базы: {e}')
            return None
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
            lock.close()


def maybe_auto(app, now=None):
    """Вызывается перед запросами: раз в 5 минут смотрит, не пора ли сделать автокопию; делает её в фоне."""
    now = now or datetime.now()
    nxt = getattr(app, '_autobk_next_check', None)
    if nxt and now < nxt:
        return False
    app._autobk_next_check = now + CHECK_EVERY
    from utils.demo import is_demo
    if is_demo():
        return False
    try:
        cfg = auto_settings()
        if not is_due(cfg, backup_dir(app), now):
            return False
    except Exception:
        from extensions import db
        db.session.rollback()
        return False
    threading.Thread(target=run_auto, args=(app,), name='auto-backup', daemon=True).start()
    return True
