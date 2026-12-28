"""
utils/updater.py — система обновлений Учебный План 360°

Проверяет наличие обновлений на License Server:
  GET /api/v1/updates/check?version=3.1.0&instance_id=<uuid>

Ответ сервера:
  {
    "latest_version": "3.2.0",
    "has_update": true,
    "download_url": "https://...",
    "release_notes": "...",
    "required": false,
    "migrations": ["add_xxx.py"]
  }
"""

import hashlib
import json
import re
import logging
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional, Dict, Tuple

log = logging.getLogger(__name__)

# Верхняя граница защищает диск и память даже при отсутствии Content-Length.
MAX_UPDATE_SIZE = 200 * 1024 * 1024

try:
    from version import VERSION
except ImportError:
    VERSION = "0.0.0"


# ── Конфигурация ──────────────────────────────────────────────────────────────

def _get_update_url() -> str:
    """URL сервера обновлений (License Server)."""
    try:
        from models import SystemSetting
        s = SystemSetting.query.filter_by(key='remote_feedback_api_url').first()
        url = (s.value or '').strip().rstrip('/') if s else ''
        if url.endswith('/api/v1'):
            url = url[:-7]
        return url
    except Exception:
        return ''


def _get_license_key() -> str:
    try:
        from models import SystemSetting
        s = SystemSetting.query.filter_by(key='remote_feedback_api_key').first()
        return (s.value or '').strip() if s else ''
    except Exception:
        return ''


def _get_instance_id() -> str:
    try:
        from utils.license_client import _get_instance_id
        return _get_instance_id()
    except Exception:
        return ''


def _app_dir() -> Path:
    return Path(__file__).parent.parent


# ── Проверка обновлений ───────────────────────────────────────────────────────

def check_update() -> Dict:
    """
    Проверяет наличие обновления на сервере.

    Returns:
        {
          'has_update': bool,
          'current':    '3.1.0',
          'latest':     '3.2.0',   # если есть
          'notes':      '...',
          'required':   False,
          'download_url': '...',
          'error':      '...'      # если ошибка
        }
    """
    base_url = _get_update_url()
    key      = _get_license_key()
    result   = {'has_update': False, 'current': VERSION}

    if not base_url or not key:
        # Не кешируем — просто возвращаем без ошибки
        result['status'] = 'not_configured'
        return result

    try:
        url = (f'{base_url}/api/v1/updates/check'
               f'?version={VERSION}&instance_id={_get_instance_id()}')
        req = urllib.request.Request(url, headers={
            'Authorization': f'Bearer {key}',
            'User-Agent':    f'SchoolPlan/{VERSION}',
        })
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode())

        result.update({
            'has_update':    data.get('has_update', False),
            'latest':        data.get('latest_version', VERSION),
            'notes':         data.get('release_notes', ''),
            'required':      data.get('required', False),
            'download_url':  data.get('download_url', ''),
            'migrations':    data.get('migrations', []),
            'sha256':        data.get('sha256') or '',
            'signature':     data.get('signature_ed25519') or '',
        })

        if result['has_update']:
            log.info(f"🔔 Доступно обновление: {VERSION} → {result['latest']}")

        # Кешируем результат
        _cache_update_result(result)
        return result

    except urllib.error.URLError as e:
        result['error'] = f'Сервер недоступен: {e}'
    except Exception as e:
        result['error'] = str(e)
    return result


def _cache_update_result(data: dict):
    """Кешируем результат проверки в SystemSetting (только если реально проверили)."""
    # Не кешируем если сервер не настроен или ошибка без реального ответа
    if data.get('status') == 'not_configured':
        return
    if data.get('error') and not data.get('has_update') and not data.get('latest'):
        return
    try:
        from models import SystemSetting
        from extensions import db
        mapping = {
            'update_has_update':   str(data.get('has_update', False)),
            'update_latest':       data.get('latest', ''),
            'update_notes':        data.get('notes', ''),
            'update_required':     str(data.get('required', False)),
            'update_download_url': data.get('download_url', ''),
            'update_sha256':       data.get('sha256', ''),
            'update_signature':    data.get('signature', ''),
            'update_checked_at':   datetime.now(timezone.utc).isoformat(),
        }
        for k, v in mapping.items():
            s = SystemSetting.query.filter_by(key=k).first()
            if s:
                s.value = v
            else:
                db.session.add(SystemSetting(key=k, value=v, category='system'))
        db.session.commit()
    except Exception as e:
        log.debug(f'Cache update result failed: {e}')


def get_cached_update() -> Dict:
    """Возвращает закешированный результат проверки."""
    try:
        from models import SystemSetting
        def gs(k):
            s = SystemSetting.query.filter_by(key=k).first()
            return (s.value or '') if s else ''

        checked_at = gs('update_checked_at')
        # Если кеш старше 6 часов — считаем устаревшим
        if checked_at:
            try:
                dt = datetime.fromisoformat(checked_at)
                if (datetime.now(timezone.utc) - dt).total_seconds() > 21600:
                    return {'has_update': False, 'current': VERSION, 'stale': True}
            except Exception:
                pass

        return {
            'has_update':    gs('update_has_update') == 'True',
            'current':       VERSION,
            'latest':        gs('update_latest') or VERSION,
            'notes':         gs('update_notes'),
            'required':      gs('update_required') == 'True',
            'download_url':  gs('update_download_url'),
            'sha256':        gs('update_sha256'),
            'signature':     gs('update_signature'),
            'checked_at':    checked_at,
        }
    except Exception:
        return {'has_update': False, 'current': VERSION}


# ── Применение обновления ─────────────────────────────────────────────────────

class Updater:
    """Загружает и применяет обновление."""

    def __init__(self, download_url: str, license_key: str,
                 expected_sha256: str = '', signature: str = ''):
        self.download_url    = download_url
        self.license_key     = license_key
        self.expected_sha256 = (expected_sha256 or '').strip().lower()
        self.signature       = (signature or '').strip().lower()
        self.app_dir      = _app_dir()
        self.backup_dir   = self.app_dir / 'instance' / 'backups' / 'pre_update'
        self.progress     = []   # лог шагов для отображения

    def log(self, msg: str):
        self.progress.append(msg)
        log.info(msg)

    def run(self) -> Tuple[bool, str]:
        """
        Выполняет полный цикл обновления.

        Returns:
            (success: bool, message: str)
        """
        try:
            self.log(f'🔄 Начало обновления с {VERSION}')

            # 1. Бэкап
            self.log('📦 Создание резервной копии...')
            self._backup()

            # 2. Загрузка
            self.log(f'⬇️  Загрузка обновления...')
            archive = self._download()

            # 2a. Проверка подлинности — ДО любых изменений файлов
            self.log('🔏 Проверка подписи обновления...')
            self._verify(archive)

            # 3. Применение файлов
            self.log('📂 Применение файлов...')
            self._apply(archive)

            # 4. Зависимости
            self.log('📌 Обновление зависимостей...')
            self._update_deps()

            # 5. Миграции
            self.log('🗄️  Запуск миграций...')
            self._run_migrations()

            # 6. Перезапуск
            self.log('🚀 Перезапуск приложения...')
            self._restart()

            self.log('✅ Обновление завершено успешно!')
            return True, 'Обновление успешно применено'

        except Exception as e:
            err = f'❌ Ошибка обновления: {e}'
            self.log(err)
            log.error(err, exc_info=True)
            # Откат
            try:
                self.log('⏪ Откат к предыдущей версии...')
                self._rollback()
                self.log('✅ Откат выполнен')
            except Exception as rb:
                self.log(f'❌ Откат провалился: {rb}')
            return False, str(e)

    def _backup(self):
        """Создаёт бэкап текущей версии."""
        ts = datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')
        self.backup_path = self.backup_dir / ts
        self.backup_path.mkdir(parents=True, exist_ok=True)

        # Копируем Python файлы и шаблоны (не instance/venv)
        for item in self.app_dir.iterdir():
            if item.name in ('instance', 'venv', '__pycache__', '.git'):
                continue
            dest = self.backup_path / item.name
            if item.is_dir():
                shutil.copytree(item, dest, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
            else:
                shutil.copy2(item, dest)

        self.log(f'   Бэкап: {self.backup_path}')

    def _download(self) -> Path:
        """Загружает архив обновления."""
        if not self.license_key:
            raise RuntimeError(
                'Лицензионный ключ не найден. '
                'Проверьте настройки в Настройки → Сервер обращений.'
            )

        key_preview = self.license_key[:12] + '...' if len(self.license_key) > 12 else self.license_key
        self.log(f'   Ключ: {key_preview} (длина: {len(self.license_key)})')
        self.log(f'   URL: {self.download_url}')

        fd, tmp_name = tempfile.mkstemp(suffix='.tar.gz')
        os.close(fd)
        tmp = Path(tmp_name)

        # Пробуем requests если доступен (надёжнее urllib)
        try:
            import requests as _requests
            headers = {
                'Authorization': f'Bearer {self.license_key}',
                'User-Agent':    f'SchoolPlan/{VERSION}',
            }
            resp = _requests.get(self.download_url, headers=headers,
                                 stream=True, timeout=120)
            if resp.status_code == 401:
                raise RuntimeError(
                    f'Ошибка авторизации (401). '
                    f'Ключ: {key_preview} — проверьте его в Настройки → Сервер обращений.'
                )
            if resp.status_code == 404:
                raise RuntimeError(
                    f'Файл не найден на сервере (404): {self.download_url}'
                )
            if not resp.ok:
                raise RuntimeError(f'HTTP {resp.status_code}: {resp.reason}')

            total = int(resp.headers.get('Content-Length', 0))
            if total > MAX_UPDATE_SIZE:
                raise RuntimeError('Размер архива обновления превышает допустимый предел')
            downloaded = 0
            with open(tmp, 'wb') as f:
                for chunk in resp.iter_content(65536):
                    if chunk:
                        downloaded += len(chunk)
                        if downloaded > MAX_UPDATE_SIZE:
                            raise RuntimeError('Размер архива обновления превышает допустимый предел')
                        f.write(chunk)
                        if total:
                            pct = downloaded * 100 // total
                            self.log(f'   Загрузка: {pct}% ({downloaded // 1024} KB)')

        except ImportError:
            # Fallback: urllib
            req = urllib.request.Request(self.download_url, headers={
                'Authorization': f'Bearer {self.license_key}',
                'User-Agent':    f'SchoolPlan/{VERSION}',
            })
            try:
                with urllib.request.urlopen(req, timeout=120) as resp:
                    total = int(resp.headers.get('Content-Length', 0))
                    if total > MAX_UPDATE_SIZE:
                        raise RuntimeError('Размер архива обновления превышает допустимый предел')
                    downloaded = 0
                    with open(tmp, 'wb') as f:
                        while True:
                            chunk = resp.read(65536)
                            if not chunk:
                                break
                            downloaded += len(chunk)
                            if downloaded > MAX_UPDATE_SIZE:
                                raise RuntimeError('Размер архива обновления превышает допустимый предел')
                            f.write(chunk)
            except urllib.error.HTTPError as e:
                if e.code == 401:
                    raise RuntimeError(
                        f'Ошибка авторизации (401). '
                        f'Ключ: {key_preview} — проверьте его в настройках.'
                    )
                raise RuntimeError(f'HTTP Error {e.code}: {e.reason}')

        size_kb = tmp.stat().st_size // 1024
        self.log(f'   ✅ Загружено: {size_kb} KB')
        return tmp

    def _verify(self, archive: Path):
        """sha256 архива должен совпасть с ответом сервера, а подпись Ed25519 —
        с открытым ключом, зашитым в приложение. Иначе обновление отклоняется."""
        h = hashlib.sha256()
        with open(archive, 'rb') as f:
            for chunk in iter(lambda: f.read(65536), b''):
                h.update(chunk)
        sha = h.hexdigest()
        try:
            if self.expected_sha256 and sha != self.expected_sha256:
                raise RuntimeError('контрольная сумма архива не совпадает с данными сервера')
            try:
                from utils.release_pubkey import PUBKEY_HEX
            except ImportError:
                PUBKEY_HEX = ''
            if not PUBKEY_HEX:
                raise RuntimeError('в приложении нет открытого ключа для проверки обновлений')
            if not re.fullmatch(r'[0-9a-f]{128}', self.signature):
                raise RuntimeError('обновление не подписано — нажмите «Проверить обновления» ещё раз')
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
            from cryptography.exceptions import InvalidSignature
            try:
                Ed25519PublicKey.from_public_bytes(bytes.fromhex(PUBKEY_HEX)).verify(
                    bytes.fromhex(self.signature), sha.encode())
            except InvalidSignature:
                raise RuntimeError('подпись обновления недействительна — архив мог быть подменён')
        except Exception:
            try:
                archive.unlink()
            except Exception:
                pass
            raise
        self.log(f'   ✅ Подпись верна (sha256 {sha[:16]}…)')

    def _apply(self, archive: Path):
        """Распаковывает обновление, не трогая instance/ и .env."""
        PROTECTED = {'.env', 'instance', 'venv', '__pycache__'}

        # ── Шаг 1: найти префикс — путь до app.py в архиве ──────────────────
        prefix = ''
        with tarfile.open(archive, 'r:gz') as tar:
            names = [m.name for m in tar.getmembers() if m.isfile()]
            # Ищем app.py
            app_py = next(
                (n for n in names if n == 'app.py' or n.endswith('/app.py')),
                ''
            )
            if app_py:
                # prefix = всё до 'app.py', например 'school_app_v3.2.0/school_app/'
                prefix = app_py[: -len('app.py')]
                self.log(f'   Префикс архива: "{prefix or "(корень)"}"')
            else:
                self.log('   ⚠️ app.py не найден в архиве — пробуем без префикса')

        # ── Шаг 2: распаковать с обрезкой префикса ───────────────────────────
        extracted = 0
        with tarfile.open(archive, 'r:gz') as tar:
            for member in tar.getmembers():
                original = member.name

                # Убираем префикс
                if prefix:
                    if not original.startswith(prefix):
                        continue       # не в нашем каталоге — пропускаем
                    name = original[len(prefix):]
                else:
                    name = original

                # Убираем пустые / корневые пути
                name = name.lstrip('./')
                if not name:
                    continue

                # Пропускаем защищённые пути
                top = name.split('/')[0]
                if top in PROTECTED:
                    continue

                if (not (member.isfile() or member.isdir())
                        or name.startswith('/') or '..' in original.split('/')):
                    self.log(f'   ⚠️ пропущен небезопасный элемент архива: {original}')
                    continue

                member.name = name
                try:
                    try:
                        tar.extract(member, self.app_dir, filter='data')
                    except TypeError:          # Python 3.10 без filter: ручная безопасная распаковка
                        target = (self.app_dir / name).resolve()
                        if self.app_dir.resolve() not in target.parents:
                            raise RuntimeError('элемент архива выходит за каталог приложения')
                        if member.isdir():
                            target.mkdir(parents=True, exist_ok=True)
                        else:
                            target.parent.mkdir(parents=True, exist_ok=True)
                            source = tar.extractfile(member)
                            if source is None:
                                raise RuntimeError('не удалось прочитать элемент архива')
                            with source, open(target, 'wb') as output:
                                shutil.copyfileobj(source, output)
                    extracted += 1
                except Exception as e:
                    self.log(f'   ⚠️ {name}: {e}')

        self.log(f'   📂 Извлечено файлов: {extracted}')
        archive.unlink()

        # Исправляем права — файлы должны принадлежать текущему пользователю
        import os, stat
        uid = os.getuid()
        gid = os.getgid()
        for root_dir, dirs, files in os.walk(self.app_dir):
            # Не трогаем instance/ и venv/
            dirs[:] = [d for d in dirs if d not in ('instance', 'venv', '__pycache__')]
            for fname in files:
                fpath = os.path.join(root_dir, fname)
                try:
                    os.chown(fpath, uid, gid)
                    # Python файлы — 644, shell — 755
                    if fname.endswith('.sh'):
                        os.chmod(fpath, 0o755)
                    else:
                        os.chmod(fpath, 0o644)
                except Exception:
                    pass

    def _update_deps(self):
        """Обновляет Python зависимости."""
        import platform
        if platform.system() == 'Windows':
            pip = self.app_dir / 'venv' / 'Scripts' / 'pip.exe'
            if not pip.exists():
                pip = self.app_dir / 'venv' / 'Scripts' / 'pip'
        else:
            pip = self.app_dir / 'venv' / 'bin' / 'pip'
        if not pip.exists():
            pip = Path(sys.executable).parent / 'pip'
        req = self.app_dir / 'requirements.txt'
        self.log(f'   pip: {pip}')
        subprocess.run([str(pip), 'install', '-r', str(req), '-q',
                        '--no-cache-dir'],   # избегаем WARNING про /home/schoolapp/.cache
                       check=True, timeout=300)

    def _run_migrations(self):
        """Запускает новые миграции через subprocess или напрямую."""
        import platform
        if platform.system() == 'Windows':
            python = self.app_dir / 'venv' / 'Scripts' / 'python.exe'
            if not python.exists():
                python = self.app_dir / 'venv' / 'Scripts' / 'python'
        else:
            python = self.app_dir / 'venv' / 'bin' / 'python'
        if not python.exists():
            python = Path(sys.executable)

        mig_dir = self.app_dir / 'migrations'
        if not mig_dir.exists():
            self.log('   ℹ️ Папка migrations не найдена — пропускаем')
            return

        for mig in sorted(mig_dir.glob('*.py')):
            try:
                result = subprocess.run(
                    [str(python), str(mig)],
                    cwd=str(self.app_dir),
                    capture_output=True, text=True, timeout=120,
                    env={**os.environ, 'PYTHONPATH': str(self.app_dir)}
                )
                out = (result.stdout + result.stderr).strip()[:80]
                if result.returncode == 0:
                    self.log(f'   ✓ {mig.name}: {out or "OK"}')
                else:
                    self.log(f'   ⊘ {mig.name}: {out}')
            except Exception as e:
                self.log(f'   ⊘ {mig.name}: {e}')

    def _restart(self):
        """Перезапускает сервис (Linux: systemd, Windows: сообщение)."""
        import platform
        if platform.system() == 'Windows':
            self.log('   ℹ️ Windows: перезапустите приложение вручную (python app.py)')
            return

        # Linux — пробуем несколько способов
        import os

        # Способ 1: systemctl напрямую (если root)
        if os.geteuid() == 0:
            try:
                subprocess.run(['systemctl', 'restart', 'schoolapp'],
                               check=True, timeout=30)
                self.log('   ✅ Сервис перезапущен (systemctl)')
                return
            except Exception as e:
                self.log(f'   ⚠️ systemctl: {e}')

        # Способ 2: sudo systemctl (пробуем разные пути)
        for systemctl_path in ['/bin/systemctl', '/usr/bin/systemctl', 'systemctl']:
            try:
                result = subprocess.run(
                    ['sudo', '-n', systemctl_path, 'restart', 'schoolapp'],
                    check=True, timeout=30, capture_output=True
                )
                self.log(f'   ✅ Сервис перезапущен (sudo {systemctl_path})')
                return
            except Exception:
                continue

        # Способ 3: kill -HUP мастер-процесс gunicorn (graceful reload)
        try:
            import signal
            pid = os.getpid()
            # Находим PID мастера gunicorn через /proc
            master_pid = None
            for proc_dir in os.listdir('/proc'):
                if not proc_dir.isdigit():
                    continue
                try:
                    cmdline = open(f'/proc/{proc_dir}/cmdline').read()
                    if 'gunicorn' in cmdline and 'master' not in cmdline:
                        ppid = int(open(f'/proc/{proc_dir}/status').read().split('PPid:')[1].split()[0])
                        status = open(f'/proc/{ppid}/status').read()
                        if 'gunicorn' in open(f'/proc/{ppid}/cmdline').read():
                            master_pid = int(ppid)
                            break
                except Exception:
                    continue

            if master_pid:
                os.kill(master_pid, signal.SIGHUP)
                self.log(f'   ✅ Gunicorn reload (HUP → PID {master_pid})')
                return
        except Exception as e:
            self.log(f'   ⚠️ HUP reload: {e}')

        # Ничего не сработало
        self.log('   ⚠️ Автоперезапуск недоступен.')
        self.log('   ▶ Выполните вручную: systemctl restart schoolapp')

    def _rollback(self):
        """Откатывает файлы из бэкапа."""
        if not hasattr(self, 'backup_path') or not self.backup_path.exists():
            raise RuntimeError('Бэкап не найден')
        PROTECTED = {'instance', 'venv'}
        for item in self.backup_path.iterdir():
            if item.name in PROTECTED:
                continue
            dest = self.app_dir / item.name
            if dest.exists():
                if dest.is_dir():
                    shutil.rmtree(dest)
                else:
                    dest.unlink()
            if item.is_dir():
                shutil.copytree(item, dest)
            else:
                shutil.copy2(item, dest)
        self._restart()


# ── Установка через install.sh: обновляет отдельная служба (deploy/up360_update.py) ──
# Сайт только оставляет заявку в shared/update/inbox и показывает status.json.

def managed_home() -> str:
    """Папка установки install.sh (/opt/up360) или '' для облачной и ручной установки."""
    h = os.environ.get('UP360_HOME', '').strip()
    if h and os.path.isfile(os.path.join(h, 'up360.json')):
        return h
    return ''


def _upd_dir() -> Path:
    return Path(managed_home()) / 'shared' / 'update'


def managed_status() -> Dict:
    try:
        with open(_upd_dir() / 'status.json', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {'state': 'idle'}


def managed_request(action: str, by: str, **extra) -> None:
    """Атомарно кладёт заявку; служба up360-update.path подхватывает её за секунды."""
    inbox = _upd_dir() / 'inbox'
    req = inbox / 'request.json'
    if req.exists():
        raise RuntimeError('предыдущая заявка ещё не обработана — подождите минуту')
    if managed_status().get('state') == 'running':
        raise RuntimeError('обновление уже выполняется')
    data = {'action': action, 'by': by[:60], 'at': datetime.now(timezone.utc).isoformat()}
    data.update(extra)
    tmp = inbox / f'.request_{os.getpid()}.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, req)


def managed_save_upload(fileobj, sig_hex: str) -> str:
    """Сохраняет загруженный архив в inbox, возвращает имя файла для заявки."""
    if not re.fullmatch(r'[0-9a-f]{128}', sig_hex or ''):
        raise RuntimeError('подпись должна быть 128 символов 0-9a-f (файл .ed25519 из архива релиза)')
    name = f'upload_{datetime.now().strftime("%Y%m%d_%H%M%S")}.tar.gz'
    dest = _upd_dir() / 'inbox' / name
    fileobj.save(str(dest))
    if dest.stat().st_size < 1024:
        dest.unlink()
        raise RuntimeError('файл слишком маленький — это не архив релиза')
    with open(dest, 'rb') as f:
        if f.read(2) != b'\x1f\x8b':
            dest.unlink()
            raise RuntimeError('это не архив .tar.gz')
    return name


def managed_auto_enabled() -> bool:
    return (_upd_dir() / 'inbox' / 'auto_update').exists()


def managed_set_auto(on: bool) -> None:
    p = _upd_dir() / 'inbox' / 'auto_update'
    if on:
        p.write_text('1')
    elif p.exists():
        p.unlink()


def managed_rollback_info() -> Dict:
    """Есть ли предыдущая версия на диске (для кнопки «Вернуть предыдущую»)."""
    try:
        with open(_upd_dir() / 'last_update.json', encoding='utf-8') as f:
            meta = json.load(f)
        prev = meta.get('previous') or ''
        if prev and os.path.isdir(prev):
            v = ''
            for line in open(os.path.join(prev, 'version.py'), encoding='utf-8'):
                if line.startswith('VERSION'):
                    v = line.split('=', 1)[1].strip().strip('"\' ')
                    break
            return {'version': v, 'has_db_backup': bool(meta.get('backup'))}
    except Exception:
        pass
    return {}
