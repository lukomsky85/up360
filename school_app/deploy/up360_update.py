"""Обновление самостоятельной установки Учебного Плана 360°.

Работает от root отдельно от сайта. Сайт только оставляет заявку в inbox/,
а этот скрипт сам проверяет подпись, ставит новую версию рядом со старой,
делает копию базы, проверяет новую версию и при любом сбое возвращает прежнюю.

  up360-update status              что сейчас установлено и как прошло последнее обновление
  up360-update check               есть ли новая версия на сервере лицензий
  up360-update apply               скачать и установить новую версию
  up360-update apply --file A.tar.gz [--sig A.tar.gz.ed25519]   установить архив без интернета
  up360-update rollback [--with-db]   вернуть предыдущую версию (с базой на момент обновления)
  up360-update from-request        выполнить заявку, оставленную сайтом (запускает systemd)

Структура /opt/up360:
  releases/<версия>/   код версии, свой .venv, ссылки instance, .env, logs → shared
  current → releases/<версия>
  shared/instance      база и загруженные файлы (владелец — пользователь сервиса)
  shared/.env          настройки
  shared/logs          журналы сайта
  shared/update/       status.json (читает сайт), inbox/ (сюда пишет сайт), logs/
  backups/             копии базы перед обновлениями (только root)
  up360.json           параметры установки
"""
import fcntl
import hashlib
import json
import os
import pwd
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

HOME = os.environ.get('UP360_HOME', '/opt/up360')
CONF_FILE = os.path.join(HOME, 'up360.json')
REL_DIR = os.path.join(HOME, 'releases')
CURRENT = os.path.join(HOME, 'current')
SHARED = os.path.join(HOME, 'shared')
UPD_DIR = os.path.join(SHARED, 'update')
INBOX = os.path.join(UPD_DIR, 'inbox')
STATUS_FILE = os.path.join(UPD_DIR, 'status.json')
BACKUPS = os.path.join(HOME, 'backups')
LOCK_FILE = os.path.join(HOME, '.update.lock')

# в каждой версии эти пути — ссылки на shared/ (данные переживают обновление)
LINKED = {'instance': 'instance', '.env': '.env', 'logs': 'logs',
          'static/org-assets': 'org-assets', 'static/uploads': 'static-uploads'}
SKIP_TOP = {'instance', '.env', 'logs', 'venv', '.venv', '__pycache__', '.git', 'wheels.tmp'}
SKIP_PATHS = ('static/org-assets', 'static/uploads')
MAX_ARCHIVE = 300 * 1024 * 1024
MIN_FREE = 700 * 1024 * 1024
KEEP_RELEASES = 3
KEEP_BACKUPS = 5
HEALTH_TIMEOUT = 90


class Stop(Exception):
    """Ошибка, после которой обновление прекращается (с откатом, если что-то уже изменено)."""


# ── вывод и статус ──────────────────────────────────────────────────────────

class Status:
    def __init__(self):
        self.data = {'state': 'idle'}
        self.logfile = None
        try:
            with open(STATUS_FILE, encoding='utf-8') as f:
                self.data = json.load(f)
        except Exception:
            pass

    def begin(self, action, by):
        os.makedirs(os.path.join(UPD_DIR, 'logs'), exist_ok=True)
        ts = datetime.now().strftime('%Y%m%d_%H%M%S')
        self.logfile = os.path.join(UPD_DIR, 'logs', f'{ts}_{action}.log')
        self.data = {'state': 'running', 'action': action, 'by': by,
                     'from': current_version(), 'to': '', 'step': '',
                     'started': _now(), 'finished': '', 'message': '', 'log': []}
        self.save()

    def log(self, msg, step=None):
        line = f'{datetime.now().strftime("%H:%M:%S")} {msg}'
        print(line, flush=True)
        if step:
            self.data['step'] = step
        if self.logfile:
            self.data.setdefault('log', []).append(line)
            self.data['log'] = self.data['log'][-200:]
            with open(self.logfile, 'a', encoding='utf-8') as f:
                f.write(line + '\n')
            self.save()

    def finish(self, state, message):
        self.data.update(state=state, message=message, finished=_now(), step='')
        self.log(message)
        self.save()

    def save(self):
        if not self.logfile:
            return
        tmp = STATUS_FILE + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(self.data, f, ensure_ascii=False, indent=1)
        os.chmod(tmp, 0o644)
        os.replace(tmp, STATUS_FILE)


ST = Status()


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


# ── параметры установки ─────────────────────────────────────────────────────

def conf():
    with open(CONF_FILE, encoding='utf-8') as f:
        c = json.load(f)
    c.setdefault('service', 'up360')
    c.setdefault('user', 'up360')
    c.setdefault('port', 8360)
    c.setdefault('health_path', '/login')
    return c


def ver_tuple(v):
    try:
        return tuple(int(x) for x in str(v).strip().split('.')[:4])
    except ValueError:
        return (0,)


def read_version(rel):
    try:
        txt = open(os.path.join(rel, 'version.py'), encoding='utf-8').read()
    except OSError:
        return ''
    m = re.search(r'^VERSION\s*=\s*["\']([0-9][0-9.]*)["\']', txt, re.M)
    return m.group(1) if m else ''


def current_release():
    return os.path.realpath(CURRENT) if os.path.islink(CURRENT) else ''


def current_version():
    rel = current_release()
    return read_version(rel) if rel else ''


def run(cmd, user=None, check=True, timeout=900, env=None, cwd=None, quiet=False):
    if user and user != 'root':
        cmd = [shutil.which('runuser') or '/usr/sbin/runuser', '-u', user, '--'] + cmd
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env, cwd=cwd)
    out = (r.stdout + r.stderr).strip()
    if out and not quiet:
        with open(ST.logfile or os.devnull, 'a', encoding='utf-8') as f:
            f.write(out + '\n')
    if check and r.returncode != 0:
        tail = '\n'.join(out.splitlines()[-15:])
        raise Stop(f'команда завершилась с ошибкой ({r.returncode}): {" ".join(cmd[:4])}…\n{tail}')
    return r


# ── сервис ──────────────────────────────────────────────────────────────────

def svc(action, c):
    """systemctl; при UP360_TEST=1 — простой запуск процесса для проверки без systemd."""
    if os.environ.get('UP360_TEST') == '1':
        return _test_svc(action, c)
    r = run(['systemctl', action, c['service']], check=False, quiet=True, timeout=120)
    return r.returncode == 0


def _test_svc(action, c):
    pidf = os.path.join(HOME, 'test_service.pid')
    def alive():
        try:
            pid = int(open(pidf).read())
            os.kill(pid, 0)
            return pid
        except Exception:
            return 0
    if action in ('stop', 'restart'):
        pid = alive()
        if pid:
            os.kill(pid, 15)
            for _ in range(50):
                try:
                    os.kill(pid, 0)
                    time.sleep(0.1)
                except OSError:
                    break
    if action in ('start', 'restart'):
        rel = os.path.realpath(CURRENT)
        p = subprocess.Popen([os.path.join(rel, '.venv', 'bin', 'python'), c['test_exec'], str(c['port'])],
                             cwd=rel, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        open(pidf, 'w').write(str(p.pid))
    return True


def healthy(c, timeout=HEALTH_TIMEOUT, expect=None):
    """Сайт отвечает. Если у версии есть /healthz — ещё и сообщает ожидаемый номер версии
    (так видно, что запущен именно новый код, а не старый процесс)."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    base = f'http://127.0.0.1:{c["port"]}'
    end = time.time() + timeout
    last = ''
    while time.time() < end:
        try:
            req = urllib.request.Request(base + '/healthz', headers={'User-Agent': 'up360-update'})
            with opener.open(req, timeout=5) as r:
                d = json.loads(r.read().decode() or '{}')
                if d.get('status') == 'ok' and (not expect or d.get('version') == expect):
                    return True, ''
                last = f'отвечает версия {d.get("version")}, ожидалась {expect}'
        except urllib.error.HTTPError as e:
            if e.code == 404:                       # версия без /healthz — проверяем вход
                try:
                    req = urllib.request.Request(base + c['health_path'], headers={'User-Agent': 'up360-update'})
                    with opener.open(req, timeout=5) as r:
                        if r.status < 400:
                            return True, ''
                        last = f'ответ {r.status}'
                except urllib.error.HTTPError as e2:
                    last = f'ответ {e2.code}'
                except Exception as e2:
                    last = str(e2)[:120]
            else:
                last = f'ответ {e.code}'
        except Exception as e:
            last = str(e)[:120]
        time.sleep(2)
    return False, last


# ── сервер лицензий ─────────────────────────────────────────────────────────

def _setting(key):
    db = os.path.join(SHARED, 'instance', 'school.db')
    con = sqlite3.connect(f'file:{db}?mode=ro', uri=True, timeout=10)
    try:
        row = con.execute('select value from system_settings where key=?', (key,)).fetchone()
        return (row[0] or '').strip() if row else ''
    finally:
        con.close()


def ls_base():
    url = _setting('remote_feedback_api_url') or conf().get('ls_url', 'https://up-360.ru')
    url = url.rstrip('/')
    if url.endswith('/api/v1'):
        url = url[:-7]
    p = urllib.parse.urlparse(url)
    if p.scheme != 'https' and p.hostname not in ('127.0.0.1', 'localhost'):
        raise Stop(f'адрес сервера лицензий должен начинаться с https:// (сейчас {url})')
    return url


def ls_check():
    key = _setting('remote_feedback_api_key')
    if not key:
        raise Stop('не указан ключ лицензии: Настройки → Сервер обращений')
    base = ls_base()
    q = urllib.parse.urlencode({'version': current_version(), 'instance_id': _instance_id()})
    req = urllib.request.Request(f'{base}/api/v1/updates/check?{q}', headers={
        'Authorization': f'Bearer {key}', 'User-Agent': f'up360-update/{current_version()}'})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        raise Stop('сервер лицензий не принял ключ (401) — проверьте ключ в настройках'
                   if e.code == 401 else f'сервер лицензий ответил {e.code}')
    except Exception as e:
        raise Stop(f'сервер лицензий недоступен: {e}')
    return base, data


def _instance_id():
    try:
        return open(os.path.join(SHARED, 'instance', '.instance_id')).read().strip()
    except OSError:
        return ''


def download(base, url, dest):
    full = urllib.parse.urljoin(base + '/', url)
    if urllib.parse.urlparse(full).netloc != urllib.parse.urlparse(base).netloc:
        raise Stop(f'адрес архива ведёт на другой сервер: {full}')
    req = urllib.request.Request(full, headers={'User-Agent': 'up360-update'})
    size = 0
    with urllib.request.urlopen(req, timeout=60) as r, open(dest, 'wb') as f:
        while True:
            chunk = r.read(1 << 16)
            if not chunk:
                break
            size += len(chunk)
            if size > MAX_ARCHIVE:
                raise Stop('архив слишком большой')
            f.write(chunk)
    return size


# ── проверка архива ─────────────────────────────────────────────────────────

def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 16), b''):
            h.update(chunk)
    return h.hexdigest()


def pubkey():
    rel = current_release()
    txt = open(os.path.join(rel, 'utils', 'release_pubkey.py'), encoding='utf-8').read()
    m = re.search(r"PUBKEY_HEX\s*=\s*['\"]([0-9a-f]{64})['\"]", txt)
    if not m:
        raise Stop('в установленной версии нет ключа проверки обновлений')
    return m.group(1)


def verify(path, sig_hex, expected_sha=''):
    sig_hex = (sig_hex or '').strip().lower()
    if not re.fullmatch(r'[0-9a-f]{128}', sig_hex):
        raise Stop('у архива нет подписи (.ed25519) — установка отменена')
    sha = sha256(path)
    if expected_sha and sha != expected_sha.strip().lower():
        raise Stop('контрольная сумма архива не совпадает с данными сервера')
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from cryptography.exceptions import InvalidSignature
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(pubkey())).verify(
            bytes.fromhex(sig_hex), sha.encode())
    except InvalidSignature:
        raise Stop('подпись архива недействительна — архив не от разработчика или повреждён')
    return sha


def extract(archive, dest):
    """Распаковывает архив в dest: только обычные файлы и папки, без выхода за пределы,
    префикс до app.py срезается, instance/.env/venv пропускаются."""
    with tarfile.open(archive, 'r:gz') as tar:
        members = tar.getmembers()
        app_py = sorted((m.name for m in members if m.isfile() and
                         (m.name == 'app.py' or m.name.endswith('/app.py'))), key=len)
        if not app_py:
            raise Stop('в архиве нет app.py — это не архив Учебного Плана 360°')
        prefix = app_py[0][:-len('app.py')]
        n = 0
        for m in members:
            name = m.name
            if not name.startswith(prefix):
                continue
            name = name[len(prefix):].lstrip('/')
            while name.startswith('./'):
                name = name[2:]
            if not name:
                continue
            parts = name.split('/')
            if parts[0] in SKIP_TOP or '..' in parts or '__pycache__' in parts \
                    or any(name == sp or name.startswith(sp + '/') for sp in SKIP_PATHS):
                continue
            if not (m.isfile() or m.isdir()):
                raise Stop(f'в архиве недопустимый элемент: {m.name}')
            target = os.path.join(dest, name)
            if m.isdir():
                os.makedirs(target, mode=0o755, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(target), mode=0o755, exist_ok=True)
            src = tar.extractfile(m)
            with open(target, 'wb') as f:
                shutil.copyfileobj(src, f)
            os.chmod(target, 0o755 if name.endswith('.sh') else 0o644)
            n += 1
    for need in ('app.py', 'version.py', 'requirements.txt'):
        if not os.path.isfile(os.path.join(dest, need)):
            raise Stop(f'в архиве нет {need}')
    return n


# ── сборка версии ───────────────────────────────────────────────────────────

def link_shared(rel):
    for name, target in LINKED.items():
        p = os.path.join(rel, name)
        if os.path.islink(p) or os.path.isfile(p):
            os.unlink(p)
        elif os.path.isdir(p):
            shutil.rmtree(p)
        os.makedirs(os.path.dirname(p), mode=0o755, exist_ok=True)
        os.symlink(os.path.join(SHARED, target), p)


def build_venv(rel, cur):
    req_new = open(os.path.join(rel, 'requirements.txt'), 'rb').read()
    cur_venv = os.path.join(cur, '.venv') if cur else ''
    try:
        req_old = open(os.path.join(cur, 'requirements.txt'), 'rb').read() if cur else None
    except OSError:
        req_old = None
    venv = os.path.join(rel, '.venv')
    if req_old == req_new and cur_venv and os.path.isdir(cur_venv):
        ST.log('Зависимости не изменились — копирую окружение текущей версии')
        shutil.copytree(cur_venv, venv, symlinks=True)
    else:
        ST.log('Зависимости изменились — создаю новое окружение Python')
        run([sys.executable if not cur else os.path.realpath(os.path.join(cur_venv, 'bin', 'python')),
             '-m', 'venv', venv])
        pip = [os.path.join(venv, 'bin', 'python'), '-m', 'pip', 'install', '-q',
               '--disable-pip-version-check', '-r', os.path.join(rel, 'requirements.txt'), 'gunicorn']
        wheels = os.path.join(rel, 'wheels')
        if os.path.isdir(wheels):
            pip[4:4] = ['--no-index', '--find-links', wheels]
        try:
            run(pip, timeout=1200)
        except Stop as e:
            raise Stop('не удалось установить зависимости новой версии. Нужен доступ к pypi.org '
                       f'или архив со встроенными пакетами.\n{e}')
    mods = 'cryptography' if os.environ.get('UP360_TEST') == '1' else 'gunicorn, flask, cryptography'
    run([os.path.join(venv, 'bin', 'python'), '-c', f'import {mods}'])


def migrate(rel, c, db_url=None, instance=None):
    """Миграции и проверка схемы (deploy/migrate_check.py из новой версии) от имени сервиса."""
    env = {'PATH': '/usr/local/bin:/usr/bin:/bin', 'LANG': 'C.UTF-8', 'HOME': HOME,
           'UP360_ENV_FILE': os.path.join(SHARED, '.env')}
    if db_url:
        env['UP360_DATABASE_URL'] = db_url
        env['UP360_INSTANCE_DIR'] = instance
    py = os.path.join(rel, '.venv', 'bin', 'python')
    r = run([py, os.path.join(rel, 'deploy', 'migrate_check.py')], user=c['user'],
            check=False, env=env, cwd=rel, timeout=600)
    out = (r.stdout + r.stderr)
    if r.returncode != 0 or 'UP360_OK' not in out:
        tail = '\n'.join(l for l in out.splitlines()[-12:])
        raise Stop(f'новая версия не прошла проверку базы и запуска:\n{tail}')


def rehearse(rel, c):
    """Пробный запуск новой версии на копии базы — пока сайт работает на старой."""
    work = tempfile.mkdtemp(prefix='rehearsal_', dir=UPD_DIR)
    uid = pwd.getpwnam(c['user'])
    try:
        tree = os.path.join(work, 'app')
        os.mkdir(tree)
        for name in os.listdir(rel):
            if name in ('instance', '.env', 'logs'):
                continue
            os.symlink(os.path.join(rel, name), os.path.join(tree, name))
        inst = os.path.join(tree, 'instance')
        os.mkdir(inst)
        src = os.path.join(SHARED, 'instance')
        for name in os.listdir(src):
            p = os.path.join(src, name)
            if name == 'school.db':
                _sqlite_copy(p, os.path.join(inst, name))
            elif os.path.isfile(p) and os.path.getsize(p) < 5 * 1024 * 1024 and not name.endswith(('-wal', '-shm', '-journal')):
                shutil.copy2(p, os.path.join(inst, name))
        os.mkdir(os.path.join(tree, 'logs'))
        for root, dirs, files in os.walk(work):
            for n in dirs + files:
                os.lchown(os.path.join(root, n), uid.pw_uid, uid.pw_gid)
        os.chown(work, uid.pw_uid, uid.pw_gid)
        migrate(tree, c, db_url=f'sqlite:///{inst}/school.db', instance=inst)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _sqlite_copy(src, dst):
    s = sqlite3.connect(f'file:{src}?mode=ro', uri=True, timeout=30)
    d = sqlite3.connect(dst)
    with d:
        s.backup(d)
    s.close()
    try:
        d.execute('PRAGMA journal_mode=DELETE')      # 3.7.29: копия — один файл, без -wal/-shm
    except sqlite3.Error:
        pass
    d.close()


def switch(rel):
    tmp = CURRENT + '.new'
    if os.path.lexists(tmp):
        os.unlink(tmp)
    os.symlink(rel, tmp)
    os.replace(tmp, CURRENT)


def backup_db(tag):
    os.makedirs(BACKUPS, mode=0o700, exist_ok=True)
    db = os.path.join(SHARED, 'instance', 'school.db')
    dst = os.path.join(BACKUPS, f'school_{datetime.now().strftime("%Y%m%d_%H%M%S")}_{tag}.db')
    _sqlite_copy(db, dst)
    os.chmod(dst, 0o600)
    chk = sqlite3.connect(dst).execute('pragma integrity_check').fetchone()[0]
    if chk != 'ok':
        raise Stop(f'копия базы повреждена ({chk}) — обновление не начато')
    return dst


def restore_db(path, c):
    db = os.path.join(SHARED, 'instance', 'school.db')
    for suf in ('-wal', '-shm'):
        if os.path.exists(db + suf):
            os.unlink(db + suf)
    tmp = db + '.restore'
    shutil.copy2(path, tmp)
    u = pwd.getpwnam(c['user'])
    os.chown(tmp, u.pw_uid, u.pw_gid)
    os.chmod(tmp, 0o600)
    os.replace(tmp, db)


def cleanup(keep):
    keep = {os.path.realpath(k) for k in keep if k}
    for d in os.listdir(REL_DIR):
        if d.endswith('.failed'):
            shutil.rmtree(os.path.join(REL_DIR, d), ignore_errors=True)
    rels = sorted((os.path.join(REL_DIR, d) for d in os.listdir(REL_DIR)
                   if not d.startswith('.')), key=os.path.getmtime, reverse=True)
    extra = [r for r in rels if os.path.realpath(r) not in keep]
    for r in extra[max(0, KEEP_RELEASES - len(keep)):]:
        shutil.rmtree(r, ignore_errors=True)
    for d in os.listdir(REL_DIR):
        if d.startswith('.tmp-'):
            shutil.rmtree(os.path.join(REL_DIR, d), ignore_errors=True)
    if os.path.isdir(BACKUPS):
        bks = sorted((os.path.join(BACKUPS, f) for f in os.listdir(BACKUPS) if f.endswith('.db')),
                     key=os.path.getmtime, reverse=True)
        for b in bks[KEEP_BACKUPS:]:
            os.unlink(b)
    logs = os.path.join(UPD_DIR, 'logs')
    if os.path.isdir(logs):
        for f in sorted(os.listdir(logs))[:-30]:
            os.unlink(os.path.join(logs, f))


def free_space():
    st = os.statvfs(HOME)
    return st.f_bavail * st.f_frsize


# ── установка версии ────────────────────────────────────────────────────────

def install_archive(archive, sig, expected_sha='', allow_same=False):
    c = conf()
    cur = current_release()
    cur_ver = current_version()

    ST.log('Проверяю подпись архива', step='verify')
    sha = verify(archive, sig, expected_sha)
    ST.log(f'Подпись верна (sha256 {sha[:16]}…)')

    if free_space() < MIN_FREE:
        raise Stop(f'мало места на диске: свободно {free_space() // 2**20} МБ, нужно не меньше {MIN_FREE // 2**20} МБ')

    ST.log('Распаковываю новую версию', step='extract')
    tmp = tempfile.mkdtemp(prefix='.tmp-', dir=REL_DIR)
    os.chmod(tmp, 0o755)
    try:
        n = extract(archive, tmp)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    new_ver = read_version(tmp)
    ST.data['to'] = new_ver
    ST.log(f'Файлов: {n}, версия в архиве: {new_ver}')
    if not new_ver:
        shutil.rmtree(tmp, ignore_errors=True)
        raise Stop('в архиве не указана версия')
    if ver_tuple(new_ver) < ver_tuple(cur_ver) or (ver_tuple(new_ver) == ver_tuple(cur_ver) and not allow_same):
        shutil.rmtree(tmp, ignore_errors=True)
        raise Stop(f'версия в архиве ({new_ver}) не новее установленной ({cur_ver}) — установка отменена')

    rel = os.path.join(REL_DIR, new_ver)
    if os.path.realpath(rel) == cur:
        rel = os.path.join(REL_DIR, f'{new_ver}-{datetime.now().strftime("%H%M%S")}')
    if os.path.exists(rel):
        shutil.rmtree(rel)
    os.rename(tmp, rel)
    try:
        link_shared(rel)
        ST.log('Готовлю окружение Python', step='venv')
        build_venv(rel, cur)
        os.utime(rel)
        ST.log('Пробный запуск на копии базы (сайт пока работает)', step='rehearsal')
        rehearse(rel, c)
        ST.log('Пробный запуск прошёл')
    except BaseException:
        shutil.rmtree(rel, ignore_errors=True)      # сайт не останавливали — просто убираем заготовку
        raise

    # ── с этого места сайт останавливается; любой сбой → откат ──
    ST.log('Останавливаю сайт', step='stop')
    svc('stop', c)
    bk = None
    switched = False
    try:
        ST.log('Копия базы', step='backup')
        bk = backup_db(f'{cur_ver}_to_{new_ver}')
        ST.log(f'Копия базы: {bk}')
        ST.log('Обновляю базу', step='migrate')
        migrate(rel, c)
        ST.log('Переключаюсь на новую версию', step='switch')
        switch(rel)
        switched = True
        svc('start', c)
        ST.log('Проверяю, что сайт отвечает', step='health')
        ok, why = healthy(c, expect=new_ver)
        if not ok:
            raise Stop(f'новая версия не ответила за {HEALTH_TIMEOUT} с ({why})')
    except Exception as e:
        ST.log(f'Сбой: {e}')
        ST.log('Возвращаю прежнюю версию', step='rollback')
        svc('stop', c)
        if switched or os.path.realpath(CURRENT) != cur:
            switch(cur)
        if bk:
            restore_db(bk, c)
            ST.log('База восстановлена из копии')
        svc('start', c)
        ok, why = healthy(c, expect=cur_ver)
        ST.log('Прежняя версия работает' if ok else f'ВНИМАНИЕ: прежняя версия не отвечает ({why})')
        _mark_failed(rel)
        raise Stop(f'{e}\nУстановлена прежняя версия {cur_ver}.') from None

    ensure_tools(c)
    meta = {'previous': cur, 'backup': bk, 'installed': _now()}
    with open(os.path.join(UPD_DIR, 'last_update.json'), 'w') as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)
    cleanup([rel, cur])
    return cur_ver, new_ver


def ensure_tools(c):
    """Служебные команды: up360-password (новый пароль из консоли). Создаёт, если их нет (3.2.98)."""
    try:
        path = os.path.join(HOME, 'bin', 'up360-password')
        body = ('#!/bin/sh\n'
                f'cd {CURRENT} && exec runuser -u {c["user"]} -- env UP360_ENV_FILE={SHARED}/.env \\\n'
                f'  {CURRENT}/.venv/bin/python -I {CURRENT}/deploy/reset_password.py "$@"\n')
        if not os.path.exists(os.path.join(CURRENT, 'deploy', 'reset_password.py')):
            return
        old = open(path, encoding='utf-8').read() if os.path.exists(path) else ''
        if old != body:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'w', encoding='utf-8') as f:
                f.write(body)
            os.chmod(path, 0o755)
            ST.log('Команда up360-password обновлена')
        link = '/usr/local/bin/up360-password'
        if c.get('service') == 'up360' and not os.path.lexists(link):
            os.symlink(path, link)
    except OSError as e:
        ST.log(f'up360-password не создана: {e}')


def _mark_failed(rel):
    shutil.rmtree(rel + '.failed', ignore_errors=True)
    try:
        os.rename(rel, rel + '.failed')            # оставляем для разбора до следующего обновления
    except OSError:
        shutil.rmtree(rel, ignore_errors=True)
    for d in os.listdir(REL_DIR):
        if d.endswith('.failed') and os.path.join(REL_DIR, d) != rel + '.failed':
            shutil.rmtree(os.path.join(REL_DIR, d), ignore_errors=True)


# ── команды ─────────────────────────────────────────────────────────────────

def cmd_status():
    c = conf()
    print(f'Установлена версия: {current_version() or "—"}  ({current_release()})')
    print(f'Сервис: {c["service"]}, порт {c["port"]}')
    s = ST.data
    if s.get('state') and s['state'] != 'idle':
        print(f'Последнее действие: {s.get("action")} {s.get("from")} → {s.get("to")}: '
              f'{s.get("state")} {s.get("finished") or s.get("started")}')
        if s.get('message'):
            print('  ' + s['message'].replace('\n', '\n  '))
    rels = sorted(d for d in os.listdir(REL_DIR) if not d.startswith('.'))
    print('Версии на диске: ' + ', '.join(rels))
    if os.path.isdir(BACKUPS):
        print('Копии базы: ' + str(len([f for f in os.listdir(BACKUPS) if f.endswith('.db')])))


def cmd_check():
    _, d = ls_check()
    if d.get('has_update'):
        print(f'Доступна версия {d.get("latest_version")} (установлена {current_version()})')
        if d.get('release_notes'):
            print(d['release_notes'])
    else:
        print(f'Установлена актуальная версия {current_version()}')
    return d


def cmd_apply(file=None, sigfile=None, sig=None, by='консоль', auto=False):
    if auto:
        # ночной запуск по таймеру: только если администратор включил автообновление на сайте
        if not _auto_enabled():
            return 0
        try:
            _, d = ls_check()
        except Stop as e:
            print(f'Проверка обновлений: {e}')
            return 1
        if not d.get('has_update'):
            return 0
        by = 'автообновление'
    ST.begin('apply', by)
    try:
        if file:
            ST.log(f'Установка из файла {os.path.basename(file)}', step='prepare')
            if sig is None:
                sigfile = sigfile or file + '.ed25519'
                if not os.path.exists(sigfile):
                    raise Stop(f'не найден файл подписи {sigfile}')
                sig = open(sigfile).read().strip()
            work = tempfile.mkdtemp(prefix='dl_', dir=UPD_DIR)
            try:
                arch = os.path.join(work, 'release.tar.gz')
                if os.path.getsize(file) > MAX_ARCHIVE:
                    raise Stop('архив слишком большой')
                shutil.copyfile(file, arch)        # копия: файл в inbox может поменяться
                old, new = install_archive(arch, sig)
            finally:
                shutil.rmtree(work, ignore_errors=True)
        else:
            ST.log('Запрашиваю сервер лицензий', step='check')
            base, d = ls_check()
            if not d.get('has_update'):
                ST.finish('success', f'Установлена актуальная версия {current_version()}')
                return 0
            ST.data['to'] = d.get('latest_version', '')
            ST.log(f'Скачиваю версию {d.get("latest_version")}', step='download')
            work = tempfile.mkdtemp(prefix='dl_', dir=UPD_DIR)
            try:
                arch = os.path.join(work, 'release.tar.gz')
                size = download(base, d.get('download_url') or '', arch)
                ST.log(f'Скачано {size // 1024} КБ')
                old, new = install_archive(arch, d.get('signature_ed25519'), d.get('sha256') or '')
            finally:
                shutil.rmtree(work, ignore_errors=True)
        ST.finish('success', f'Обновлено: {old} → {new}')
        return 0
    except Stop as e:
        ST.finish('failed', f'Обновление не выполнено: {e}')
        return 1
    except Exception as e:
        ST.finish('failed', f'Непредвиденная ошибка: {type(e).__name__}: {e}')
        return 2


def cmd_rollback(with_db=False, by='консоль'):
    ST.begin('rollback', by)
    c = conf()
    try:
        meta = json.load(open(os.path.join(UPD_DIR, 'last_update.json')))
        prev = meta.get('previous')
        if not prev or not os.path.isdir(prev) or os.path.realpath(prev) == current_release():
            raise Stop('предыдущей версии нет на диске')
        cur = current_release()
        prev_ver = read_version(prev)
        ST.data['to'] = prev_ver
        ST.log(f'Возврат к версии {prev_ver}', step='stop')
        svc('stop', c)
        backup_db(f'{current_version()}_before_rollback')
        if with_db:
            if not meta.get('backup') or not os.path.exists(meta['backup']):
                raise Stop('копии базы на момент обновления нет')
            restore_db(meta['backup'], c)
            ST.log('База возвращена на момент перед обновлением')
        switch(prev)
        svc('start', c)
        ok, why = healthy(c, expect=prev_ver)
        if not ok:
            ST.log(f'Предыдущая версия не отвечает ({why}) — возвращаю {read_version(cur)}')
            svc('stop', c)
            switch(cur)
            svc('start', c)
            raise Stop('откат не удался, работает прежняя версия')
        meta['previous'] = cur
        meta['backup'] = None
        json.dump(meta, open(os.path.join(UPD_DIR, 'last_update.json'), 'w'), ensure_ascii=False)
        ST.finish('success', f'Возвращена версия {prev_ver}')
        return 0
    except Stop as e:
        ST.finish('failed', f'Откат не выполнен: {e}')
        return 1
    except Exception as e:
        ST.finish('failed', f'Непредвиденная ошибка: {type(e).__name__}: {e}')
        return 2


def _auto_enabled():
    return os.path.exists(os.path.join(INBOX, 'auto_update'))


def cmd_from_request():
    req_path = os.path.join(INBOX, 'request.json')
    if not os.path.exists(req_path):
        return 0
    try:
        st = os.lstat(req_path)
        if not os.path.isfile(req_path) or os.path.islink(req_path) or st.st_size > 4096:
            raise ValueError('заявка повреждена')
        req = json.load(open(req_path, encoding='utf-8'))
    except Exception as e:
        os.unlink(req_path)
        ST.begin('apply', 'сайт')
        ST.finish('failed', f'Заявка не принята: {e}')
        return 1
    os.unlink(req_path)
    by = str(req.get('by', 'сайт'))[:60]
    action = req.get('action')
    if action == 'apply':
        return cmd_apply(by=by)
    if action == 'apply_file':
        name = os.path.basename(str(req.get('file', '')))
        path = os.path.join(INBOX, name)
        if not re.fullmatch(r'upload_[0-9A-Za-z_]+\.tar\.gz', name) or not os.path.isfile(path) \
                or os.path.islink(path):
            ST.begin('apply', by)
            ST.finish('failed', 'Заявка не принята: файл архива не найден')
            return 1
        try:
            return cmd_apply(file=path, sig=str(req.get('sig', '')), by=by)
        finally:
            for p in (path, path + '.ed25519'):
                if os.path.exists(p):
                    os.unlink(p)
    if action == 'rollback':
        return cmd_rollback(with_db=bool(req.get('with_db')), by=by)
    ST.begin('apply', by)
    ST.finish('failed', f'Неизвестная заявка: {action}')
    return 1


def main(argv):
    os.umask(0o022)
    if os.geteuid() != 0 and os.environ.get('UP360_TEST') != '1':
        print('Запускайте от root: sudo up360-update ' + ' '.join(argv))
        return 1
    if not argv or argv[0] in ('-h', '--help', 'help'):
        print(__doc__)
        return 0
    cmd, args = argv[0], argv[1:]

    def opt(name):
        if name in args:
            i = args.index(name)
            return args[i + 1] if i + 1 < len(args) else ''
        return None

    if cmd == 'status':
        cmd_status()
        return 0
    lock = open(LOCK_FILE, 'w')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print('Обновление уже выполняется — дождитесь окончания (up360-update status)')
        return 1
    if cmd == 'check':
        try:
            cmd_check()
            return 0
        except Stop as e:
            print(f'Ошибка: {e}')
            return 1
    if cmd == 'apply':
        f = opt('--file')
        if f is not None:
            f = os.path.abspath(f)
        return cmd_apply(file=f, sigfile=opt('--sig'), auto='--auto' in args)
    if cmd == 'rollback':
        return cmd_rollback(with_db='--with-db' in args)
    if cmd == 'from-request':
        return cmd_from_request()
    print(f'Неизвестная команда: {cmd}\n{__doc__}')
    return 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
