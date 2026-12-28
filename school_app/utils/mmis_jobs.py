"""Перенос из ММИС через веб (3.5.0): загрузка выгрузки частями, пробный и настоящий перенос в фоне.

Всё хранится в instance/mmis/: export.zip — загруженная выгрузка, upload.part — загрузка в процессе,
job.json — последний запуск, job.log — его вывод, job.rc — код завершения. Одновременно — один перенос.
Сам перенос делает deploy/import_mmis.py — тот же, что запускается командой на сервере.
"""
import json
import os
import shlex
import subprocess
import sys
import time
import zipfile

CHUNK_MAX = 8 * 1024 * 1024          # одна часть загрузки
UPLOAD_MAX = 1024 * 1024 * 1024      # выгрузка целиком — до 1 ГБ


def root():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def base_dir():
    from config import INSTANCE_DIR
    d = os.path.join(INSTANCE_DIR, 'mmis')
    os.makedirs(d, mode=0o700, exist_ok=True)
    return d


def p(name):
    return os.path.join(base_dir(), name)


def instance_dir():
    """Папка рабочей базы — туда перенос кладёт файл со стартовыми паролями."""
    url = os.environ.get('DATABASE_URL', '')
    if url.startswith('sqlite:///'):
        return os.path.dirname('/' + url[len('sqlite:///'):].lstrip('/'))
    from config import INSTANCE_DIR
    return INSTANCE_DIR


# ── загрузка ─────────────────────────────────────────────────────────────────

def save_chunk(stream, index, total, name):
    """Дописывает часть; последняя часть проверяется и становится export.zip. Возвращает (готово?, описание)."""
    part = p('upload.part')
    if index == 0 and os.path.exists(part):
        os.remove(part)
    if index > 0 and not os.path.exists(part):
        raise ValueError('загрузка прервалась — начните заново')
    data = stream.read(CHUNK_MAX + 1)
    if len(data) > CHUNK_MAX:
        raise ValueError('слишком большая часть')
    with open(part, 'ab') as f:
        f.write(data)
    if os.path.getsize(part) > UPLOAD_MAX:
        os.remove(part)
        raise ValueError('файл больше 1 ГБ')
    if index + 1 < total:
        return False, None
    info = inspect_zip(part)
    if running():
        os.remove(part)
        raise ValueError('сейчас идёт перенос — дождитесь окончания')
    os.replace(part, p('export.zip'))
    info['name'] = os.path.basename(name or 'mmis_export.zip')[:120]
    info['uploaded'] = time.strftime('%d.%m.%Y %H:%M')
    json.dump(info, open(p('export.json'), 'w', encoding='utf-8'), ensure_ascii=False)
    os.chmod(p('export.zip'), 0o600)
    if os.path.exists(p('job.json')):                       # новая выгрузка — прошлый пробный прогон не считается
        _write_job(dict(_read_job(), stale=True))
    return True, info


def inspect_zip(path):
    if not zipfile.is_zipfile(path):
        os.remove(path)
        raise ValueError('это не zip-архив — загрузите файл mmis_export_….zip, который сделала утилита')
    z = zipfile.ZipFile(path)
    names = set(z.namelist())
    if 'manifest.json' not in names or 'students.jsonl' not in names:
        z.close(); os.remove(path)
        raise ValueError('в архиве нет выгрузки ММИС (manifest.json, students.jsonl) — загрузите файл, который сделала утилита')
    m = json.loads(z.read('manifest.json').decode('utf-8-sig'))
    z.close()
    counts = m.get('counts') or {}
    return {'size': os.path.getsize(path), 'created': m.get('created'), 'database': m.get('database'),
            'tables': len(counts), 'errors': list((m.get('errors') or {}).keys()),
            'students': counts.get('students'), 'grades': counts.get('grades'), 'plans': counts.get('plans'),
            'has_plans': 'plans.jsonl' in names, 'rpd': counts.get('rpd_titles'), 'has_rpd': 'rpd_titles.jsonl' in names}


def export_info():
    if not os.path.exists(p('export.zip')):
        return None
    try:
        return json.load(open(p('export.json'), encoding='utf-8'))
    except Exception:
        return {'name': 'mmis_export.zip', 'size': os.path.getsize(p('export.zip'))}


def delete_export():
    for n in ('export.zip', 'export.json', 'upload.part'):
        if os.path.exists(p(n)):
            os.remove(p(n))


# ── запуск ───────────────────────────────────────────────────────────────────

def _read_job():
    try:
        return json.load(open(p('job.json'), encoding='utf-8'))
    except Exception:
        return {}


def _write_job(j):
    json.dump(j, open(p('job.json'), 'w', encoding='utf-8'), ensure_ascii=False)


def _alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, TypeError, ValueError):
        return False


def running():
    j = _read_job()
    return bool(j) and not os.path.exists(p('job.rc')) and _alive(j.get('pid'))


def start(mode, scope='all', skip_accounts=False, only_plans=False, user=None, only_rpd=False, only_tt=False, tt_overwrite=False, sheets_overwrite=False, branch=None):
    if running():
        raise ValueError('перенос уже идёт')
    if not os.path.exists(p('export.zip')):
        raise ValueError('сначала загрузите выгрузку')
    if mode == 'apply':
        j = _read_job()
        if not (j.get('mode') == 'dry' and j.get('rc') == 0 and not j.get('stale')):
            raise ValueError('сначала сделайте пробный перенос этой выгрузки — он должен пройти без ошибок')
        if (j.get('branch') or None) != (branch or None):
            raise ValueError('пробный перенос был в другую часть организации — повторите его для выбранного филиала')
    args = [sys.executable, '-I', os.path.join(root(), 'deploy', 'import_mmis.py'), p('export.zip'), '--scope', scope]
    if mode == 'apply':
        args.append('--apply')
    if tt_overwrite:
        args.append('--timetable-overwrite')
    if sheets_overwrite:
        args.append('--sheets-overwrite')
    if branch:
        args += ['--branch', str(int(branch))]
    if only_tt:
        args += ['--only', 'timetable']
    elif only_rpd:
        args += ['--only', 'rpd']
    elif only_plans:
        args += ['--only', 'plans']
    elif skip_accounts:
        args += ['--skip', 'accounts']
    for n in ('job.log', 'job.rc'):
        if os.path.exists(p(n)):
            os.remove(p(n))
    cmd = f"{' '.join(shlex.quote(a) for a in args)} > {shlex.quote(p('job.log'))} 2>&1; echo $? > {shlex.quote(p('job.rc'))}"
    env = dict(os.environ, PYTHONUNBUFFERED='1')
    proc = subprocess.Popen(['/bin/sh', '-c', cmd], cwd=root(), env=env, start_new_session=True,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    _write_job({'mode': mode, 'scope': scope, 'skip_accounts': bool(skip_accounts), 'only_plans': bool(only_plans), 'only_rpd': bool(only_rpd),
                'only_tt': bool(only_tt), 'tt_overwrite': bool(tt_overwrite), 'sheets_overwrite': bool(sheets_overwrite), 'branch': int(branch) if branch else None, 'pid': proc.pid, 'started': time.time(), 'user': user, 'rc': None, 'export': (export_info() or {}).get('name')})
    return proc.pid


def status():
    j = _read_job()
    if not j:
        return {'state': 'idle'}
    log = ''
    if os.path.exists(p('job.log')):
        with open(p('job.log'), encoding='utf-8', errors='replace') as f:
            log = f.read()[-60000:]
    rc = None
    if os.path.exists(p('job.rc')):
        try:
            rc = int(open(p('job.rc')).read().strip() or 1)
        except ValueError:
            rc = 1
        if j.get('rc') != rc:
            j['rc'] = rc
            j['finished'] = j.get('finished') or time.time()
            _write_job(j)
    state = 'running' if rc is None and _alive(j.get('pid')) else ('done' if rc == 0 else 'failed')
    if rc is None and state != 'running':
        rc = j['rc'] = 1
    steps = [l.strip() for l in log.splitlines() if l.startswith('  ') and ' с' in l and '══' not in l][-20:]
    report = log[log.index('══'):] if '══' in log else ''
    return {'state': state, 'mode': j.get('mode'), 'scope': j.get('scope'), 'only_plans': j.get('only_plans'),
            'only_rpd': j.get('only_rpd'), 'only_tt': j.get('only_tt'), 'tt_overwrite': j.get('tt_overwrite'), 'sheets_overwrite': j.get('sheets_overwrite'), 'branch': j.get('branch'),
            'skip_accounts': j.get('skip_accounts'), 'started': j.get('started'), 'finished': j.get('finished'),
            'elapsed': round((j.get('finished') or time.time()) - (j.get('started') or time.time())),
            'rc': rc, 'steps': steps, 'report': report[-20000:], 'tail': '\n'.join(log.splitlines()[-25:]),
            'stale': bool(j.get('stale')), 'export': j.get('export')}


# ── файлы с паролями ─────────────────────────────────────────────────────────

def account_files():
    d = instance_dir()
    out = []
    for n in sorted(os.listdir(d), reverse=True):
        if n.startswith('mmis_accounts_') and n.endswith('.csv'):
            f = os.path.join(d, n)
            out.append({'name': n, 'size': os.path.getsize(f), 'time': time.strftime('%d.%m.%Y %H:%M', time.localtime(os.path.getmtime(f)))})
    return out


def account_path(name):
    if not (name.startswith('mmis_accounts_') and name.endswith('.csv')) or '/' in name or '\\' in name:
        return None
    f = os.path.join(instance_dir(), name)
    return f if os.path.exists(f) else None
