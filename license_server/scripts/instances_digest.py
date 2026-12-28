"""Еженедельная сводка входов по системам Учебного Плана 360° (запускается таймером up360-instances-digest).
  --dry  — только показать, ничего не отправлять."""
import fcntl, logging, os, sys
APP = os.path.abspath(os.environ.get(
    'LS_BASE_DIR', os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
try:
    _fh = open('/run/license-server-scheduler.lock', 'w')
    fcntl.flock(_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)        # планировщики сервера лицензий здесь не запускаются
except OSError:
    pass
os.chdir(APP); sys.path.insert(0, APP)
logging.disable(logging.WARNING)
from app import app
with app.app_context():
    from routes.admin import instances_login_digest, send_instances_login_digest
    if '--dry' in sys.argv:
        subject, text, _html, _tg, tot = instances_login_digest()
        print(subject); print(); print(text)
        sys.exit(0)
    to, subject = send_instances_login_digest()
    print(f'Сводка отправлена на {to}: {subject}')
