"""
utils/license_client.py — клиент License Server
"""
import hashlib, logging, os, socket, uuid
from typing import Optional, Tuple, Dict, Any
import requests

log = logging.getLogger(__name__)
APP_VERSION = '3.1'


def _get_instance_id() -> str:
    """Стабильный UUID установки, хранится в instance/.instance_id"""
    # Пытаемся взять INSTANCE_DIR из config
    try:
        from config import INSTANCE_DIR as _idir
    except Exception:
        _idir = os.environ.get('INSTANCE_DIR', 'instance')

    id_file = os.path.join(_idir, '.instance_id')
    try:
        os.makedirs(os.path.dirname(id_file), exist_ok=True)
    except Exception:
        pass

    if os.path.exists(id_file):
        try:
            val = open(id_file).read().strip()
            if val:
                return val
        except Exception:
            pass

    # Генерируем детерминированный UUID из hostname + MAC
    seed = f"{socket.gethostname()}-{uuid.getnode()}"
    iid  = str(uuid.uuid5(uuid.NAMESPACE_DNS, seed))

    try:
        with open(id_file, 'w') as f:
            f.write(iid)
    except Exception:
        pass  # если нет прав — возвращаем без сохранения

    return iid


class LicenseClient:
    def __init__(self, api_url: str, license_key: str, timeout: int = 10):
        self.api_url     = api_url.rstrip('/')
        self.license_key = license_key.strip()
        self.timeout     = timeout
        self.instance_id = _get_instance_id()
        self._s          = requests.Session()
        self._s.headers.update({
            'Authorization': f'Bearer {self.license_key}',
            'Content-Type':  'application/json',
            'User-Agent':    f'SchoolPlan/{APP_VERSION}',
        })

    def _post(self, path: str, body: dict):
        return self._s.post(
            f'{self.api_url}{path}',
            json=body, timeout=self.timeout
        )

    def ping(self) -> bool:
        try:
            r = self._s.get(f'{self.api_url}/api/v1/ping', timeout=self.timeout)
            return r.status_code == 200
        except Exception as e:
            log.warning(f'License ping failed: {e}')
            return False

    def validate(self) -> Tuple[Optional[bool], Dict[str, Any]]:
        """
        True, data   — валидна
        False, data  — отклонена сервером
        None, data   — сервер недоступен (работаем в grace-режиме)
        """
        if not self.license_key:
            return False, {'error': 'Ключ не задан'}
        try:
            r = self._post('/api/v1/license/validate', {
                'instance_id': self.instance_id,
                'hostname':    socket.gethostname(),
                'app_version': APP_VERSION,
            })
            if r.status_code == 200:
                lic = r.json().get('license', {})
                log.info(f"✅ License OK: {lic.get('customer')} / {lic.get('plan')}")
                return True, lic
            if r.status_code == 404:
                return False, {'error': 'Ключ не найден'}
            return False, {'error': r.json().get('error', f'HTTP {r.status_code}')}
        except requests.exceptions.ConnectionError:
            log.warning('⚠️ License server unavailable')
            return None, {'error': 'Сервер недоступен'}
        except requests.exceptions.Timeout:
            log.warning('⚠️ License server timeout')
            return None, {'error': 'Таймаут'}
        except Exception as e:
            log.error(f'License validate error: {e}')
            return None, {'error': str(e)}

    def activate(self) -> Tuple[Optional[bool], Dict[str, Any]]:
        if not self.license_key:
            return False, {'error': 'Ключ не задан'}
        try:
            r = self._post('/api/v1/license/activate', {
                'instance_id': self.instance_id,
                'hostname':    socket.gethostname(),
                'app_version': APP_VERSION,
            })
            if r.status_code in (200, 201):
                lic = r.json().get('license', {})
                log.info(f"✅ Activated: {lic.get('customer')}")
                return True, lic
            if r.status_code == 409:
                d = r.json()
                return False, {'error': 'Превышен лимит активаций',
                               'limit': d.get('limit'), 'current': d.get('current')}
            return False, {'error': f'HTTP {r.status_code}'}
        except requests.exceptions.ConnectionError:
            return None, {'error': 'Сервер недоступен'}
        except Exception as e:
            return None, {'error': str(e)}


    def send_email(self, to: str, subject: str, html: str = '', text: str = '') -> bool:
        """
        Отправка email через прокси License Server (только для cloud-плана).
        Возвращает True при успехе, False при любой неудаче — не бросает исключений,
        чтобы не ломать вызывающий код, если License Server временно недоступен.
        """
        try:
            r = self._post('/api/v1/notify/send-email', {
                'to': to,
                'subject': subject,
                'html': html,
                'text': text,
            })
            if r.status_code == 200:
                return r.json().get('sent', False)
            log.warning(f'send_email отклонён License Server: HTTP {r.status_code} — {r.text[:200]}')
            return False
        except requests.exceptions.ConnectionError:
            log.warning('send_email: License server недоступен')
            return False
        except requests.exceptions.Timeout:
            log.warning('send_email: таймаут License Server')
            return False
        except Exception as e:
            log.error(f'send_email error: {e}')
            return False


# ── глобальный кешированный экземпляр ─────────────────────────────────────
_client: Optional[LicenseClient] = None
_client_hash: Optional[str]      = None


def get_license_client() -> Optional[LicenseClient]:
    """Возвращает клиент из SystemSetting, инвалидирует кеш при смене ключа/URL."""
    global _client, _client_hash
    try:
        url = _read_setting('remote_feedback_api_url', '')
        key = _read_setting('remote_feedback_api_key', '')
    except Exception:
        return None
    if not url or not key:
        return None
    base = url.rstrip('/')
    if base.endswith('/api/v1'):
        base = base[:-7]
    h = hashlib.sha256(f'{base}:{key}'.encode()).hexdigest()
    global _client, _client_hash
    if _client is None or _client_hash != h:
        _client      = LicenseClient(base, key)
        _client_hash = h
    return _client


def _read_setting(key: str, default: str = '') -> str:
    try:
        from models import SystemSetting
        s = SystemSetting.query.filter_by(key=key).first()
        return (s.value or '').strip() if s else default
    except Exception:
        return default


def check_and_save_license(app) -> dict:
    """
    Проверяет лицензию при старте и сохраняет статус в SystemSetting.
    Возвращает словарь с результатом.
    """
    with app.app_context():
        client = get_license_client()
        if client is None:
            app.logger.info('ℹ️ License check skipped (no key configured)')
            return {'status': 'not_configured'}

        valid, data = client.validate()

        if valid is True:
            _save_license_info(data)
            app.logger.info(
                f"✅ License valid: {data.get('customer')} / "
                f"{data.get('plan')} / expires: {data.get('expires_at', 'never')}"
            )
            return {'status': 'valid', 'license': data}

        elif valid is False:
            _save_license_status('invalid', data.get('error', ''))
            app.logger.error(f"❌ License INVALID: {data.get('error')}")
            return {'status': 'invalid', 'error': data.get('error')}

        else:  # None = недоступен
            app.logger.warning(
                f"⚠️ License server unavailable — running in grace mode: {data.get('error')}"
            )
            return {'status': 'grace', 'error': data.get('error')}


def _save_license_info(lic: dict):
    """Сохраняет информацию о лицензии в SystemSetting."""
    try:
        from models import SystemSetting
        from extensions import db
        mapping = {
            'license_status':      'valid',
            'license_customer':    lic.get('customer', ''),
            'license_plan':        lic.get('plan', ''),
            'license_expires_at':  lic.get('expires_at', ''),
            'license_max_users':   str(lic.get('max_users', '')),
        }
        for key, value in mapping.items():
            s = SystemSetting.query.filter_by(key=key).first()
            if s:
                s.value = str(value)
            else:
                db.session.add(SystemSetting(key=key, value=str(value), category='license'))
        db.session.commit()
    except Exception as e:
        log.error(f'Failed to save license info: {e}')


def _save_license_status(status: str, error: str = ''):
    try:
        from models import SystemSetting
        from extensions import db
        s = SystemSetting.query.filter_by(key='license_status').first()
        if s:
            s.value = status
        else:
            db.session.add(SystemSetting(key='license_status', value=status, category='license'))
        if error:
            e = SystemSetting.query.filter_by(key='license_error').first()
            if e:
                e.value = error
            else:
                db.session.add(SystemSetting(key='license_error', value=error, category='license'))
        db.session.commit()
    except Exception as ex:
        log.error(f'Failed to save license status: {ex}')
