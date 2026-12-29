"""
License Server — точка входа приложения.
Запуск: venv/bin/gunicorn --workers 2 --bind 0.0.0.0:5001 app:app
"""
import os
import logging
from flask import Flask
from prometheus_flask_exporter import PrometheusMetrics

from utils import _load_dotenv
_load_dotenv(os.path.join(os.path.dirname(__file__), '.env'))

from log_config import setup_logging
setup_logging()
log = logging.getLogger(__name__)


_scheduler_lock_fh = None

def _acquire_scheduler_lock(path='/run/license-server-scheduler.lock'):
    """Возвращает True только в одном процессе из всех воркеров gunicorn.
    Блокировка снимается автоматически, когда процесс-владелец завершается."""
    global _scheduler_lock_fh
    import fcntl
    try:
        _scheduler_lock_fh = open(path, 'w')
        fcntl.flock(_scheduler_lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except (BlockingIOError, OSError):
        return False


def create_app(config: dict = None) -> Flask:
    """Application Factory."""
    from utils import _load_dotenv, _patch_database_url
    _load_dotenv()

    app = Flask(__name__, template_folder='templates', static_folder='static')
    # Доверять заголовкам прокси можно только за nginx. Для прямого локального
    # запуска установите TRUSTED_PROXY=0, иначе клиент сможет подменить IP.
    if os.environ.get('TRUSTED_PROXY', '0').lower() in ('1', 'true', 'yes'):
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)

    # ── Глобальная CSRF-проверка браузерных POST-маршрутов ──────────────────
    # CSRF включена по умолчанию; CSRF_ENFORCE=0 допустим только для локальной отладки.
    # Публичные формы защищены так же, как админка и личный кабинет. Технический
    # beacon просмотров не меняет пользовательские данные и остаётся исключением.
    _CSRF_EXEMPT = {'admin.admin_login', 'admin.admin_login_alias',
                    'client.client_login', 'client.restore_access', 'public.pv_ok'}

    @app.before_request
    def _global_csrf_check():
        from flask import request, session, abort
        import hmac as _hmac
        if request.method != 'POST' or request.blueprint not in ('admin', 'client', 'public'):
            return
        if request.endpoint in _CSRF_EXEMPT:
            return
        sent = (request.form.get('_csrf_token') or request.form.get('csrf_token')
                or request.headers.get('X-CSRF-Token') or request.headers.get('X-CSRFToken') or '')
        expected = session.get('csrf_token') or ''
        if expected and sent and _hmac.compare_digest(sent, expected):
            return
        enforce = os.environ.get('CSRF_ENFORCE', '1') == '1'
        log.warning(f"CSRF FAIL endpoint={request.endpoint} path={request.path} "
                    f"user={session.get('admin_username') or session.get('client_email') or '-'} "
                    f"enforce={enforce}")
        if enforce:
            abort(400, 'CSRF token missing or invalid')

    # ── Конфигурация ─────────────────────────────────────────────────────
    raw_db_url = os.environ.get('DATABASE_URL', 'sqlite:///instance/ls.db')
    app.config.update(
        SECRET_KEY                    = os.environ.get('SECRET_KEY', os.urandom(32).hex()),
        SQLALCHEMY_DATABASE_URI       = _patch_database_url(raw_db_url),
        SQLALCHEMY_TRACK_MODIFICATIONS= False,
        ADMIN_PASSWORD                = os.environ.get('ADMIN_PASSWORD', ''),
        ADMIN_USERNAME                = os.environ.get('ADMIN_USERNAME', 'admin'),
        BASE_DOMAIN                   = os.environ.get('BASE_DOMAIN', 'example.ru'),
        SESSION_COOKIE_SECURE         = os.environ.get('SESSION_COOKIE_SECURE', 'true').lower() in ('1', 'true', 'yes'),
        SESSION_COOKIE_HTTPONLY       = True,
        SESSION_COOKIE_SAMESITE       = 'Lax',
        MAX_CONTENT_LENGTH            = int(os.environ.get('MAX_CONTENT_LENGTH', 128 * 1024 * 1024)),
    )
    if config:
        app.config.update(config)

    # ── Расширения ───────────────────────────────────────────────────────
    from extensions import db, limiter
    db.init_app(app)
    limiter.init_app(app)
    # Prometheus метрики
    metrics = PrometheusMetrics(app, path='/metrics')
    metrics.info('license_server_info', 'License Server Info', version='1.0')

    # Кастомные метрики
    from prometheus_client import Gauge, Counter
    instances_active  = Gauge('ls_instances_active',  'Active instances')
    instances_total   = Gauge('ls_instances_total',   'Total instances')
    registrations     = Gauge('ls_registrations_total','Total registrations')
    feedback_new      = Gauge('ls_feedback_new',      'New feedback items')
    feedback_total    = Gauge('ls_feedback_total',    'Total feedback items')
    instance_db_size  = Gauge('ls_instance_db_size_bytes', 'Instance DB size bytes', ['subdomain'])
    instance_status   = Gauge('ls_instance_status',   'Instance status 1=active', ['subdomain'])
    instance_disk_mb  = Gauge('ls_instance_disk_mb',  'Instance uploads size MB', ['subdomain'])

    _metrics_state = {'at': 0.0}

    @app.before_request
    def _metrics_local_only():
        from flask import request as _rq, abort as _abort
        # Через nginx приходит X-Forwarded-For/X-Real-IP — это внешний запрос.
        if _rq.path == '/metrics' and (_rq.remote_addr not in ('127.0.0.1', '::1')
                                        or _rq.headers.get('X-Forwarded-For') or _rq.headers.get('X-Real-IP')):
            _abort(404)

    @app.before_request
    def update_metrics():
        from flask import request as _rq
        import time as _time
        if _rq.path != '/metrics' or _time.time() - _metrics_state['at'] < 60:
            return
        _metrics_state['at'] = _time.time()
        try:
            from models import Registration, FeedbackItem
            instances_active.set(Registration.query.filter_by(status='active').count())
            instances_total.set(Registration.query.count())
            registrations.set(Registration.query.count())
            feedback_new.set(FeedbackItem.query.filter_by(status='new').count())
            feedback_total.set(FeedbackItem.query.count())
            for reg in Registration.query.all():
                sub = reg.subdomain or 'unknown'
                instance_status.labels(subdomain=sub).set(1 if reg.status == 'active' else 0)
                db_path = f'/opt/schoolplan/{sub}/instance/school.db'
                if os.path.exists(db_path):
                    instance_db_size.labels(subdomain=sub).set(os.path.getsize(db_path))
                uploads = f'/opt/schoolplan/{sub}/instance/uploads'
                if os.path.exists(uploads):
                    total = sum(os.path.getsize(os.path.join(dp, f))
                                for dp, _, files in os.walk(uploads) for f in files)
                    instance_disk_mb.labels(subdomain=sub).set(round(total / 1024 / 1024, 2))
        except Exception:
            pass

    # ── Jinja глобалы ────────────────────────────────────────────────────
    from utils import _csrf_token, _make_aware
    app.jinja_env.globals['csrf_token'] = _csrf_token
    app.jinja_env.globals['make_aware'] = _make_aware
    from utils import newyear_state
    app.jinja_env.globals['newyear'] = newyear_state

    @app.context_processor
    def _inject_logo_url():
        try:
            from models import ServerSetting
            return {'logo_url': ServerSetting.get('email_logo_url', '')}
        except Exception:
            return {'logo_url': ''}

    # ── Blueprints ───────────────────────────────────────────────────────
    from routes.api    import bp as api_bp
    from routes.admin  import bp as admin_bp
    from routes.client import bp as client_bp
    from routes.public import bp as public_bp

    app.register_blueprint(api_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(client_bp)
    app.register_blueprint(public_bp)

    @app.errorhandler(429)
    def rate_limit_page(error):
        """Понятная страница ожидания для браузера и структурированный JSON для API."""
        from flask import jsonify, make_response, render_template, request
        retry_after = getattr(error, 'retry_after', None)
        if retry_after is None:
            try:
                retry_after = error.limit.limit.get_expiry()
            except (AttributeError, TypeError, ValueError):
                retry_after = 60
        try:
            retry_after = max(1, min(int(retry_after), 3600))
        except (TypeError, ValueError):
            retry_after = 60

        accepts_json = request.accept_mimetypes
        wants_json = (
            request.path.startswith('/api/') or request.is_json or
            accepts_json['application/json'] > accepts_json['text/html']
        )
        if wants_json:
            response = jsonify(
                error='rate_limit_exceeded',
                message='Слишком много запросов. Повторите попытку позже.',
                retry_after=retry_after,
            )
            response.status_code = 429
        else:
            retry_url = request.path if (
                request.url_rule and 'GET' in request.url_rule.methods
            ) else '/'
            response = make_response(render_template(
                'rate_limit.html', retry_after=retry_after, retry_url=retry_url
            ), 429)
        response.headers['Retry-After'] = str(retry_after)
        response.headers['Cache-Control'] = 'no-store'
        return response

    @app.after_request
    def security_headers(response):
        response.headers.setdefault('X-Content-Type-Options', 'nosniff')
        response.headers.setdefault('X-Frame-Options', 'SAMEORIGIN')
        response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
        return response

    # ── Статические релизы ───────────────────────────────────────────────
    releases_dir = os.path.join(os.path.dirname(__file__), 'releases')
    os.makedirs(releases_dir, exist_ok=True)

    from flask import send_from_directory

    @app.route('/releases/<path:filename>')
    def serve_release(filename):
        return send_from_directory(releases_dir, filename)

    # ── Инициализация БД ─────────────────────────────────────────────────
    with app.app_context():
        db.create_all()
        log.info('✅ DB tables created/verified')
        from migrations.clear_plaintext_passwords import run as clear_plaintext_passwords
        cleared_passwords = clear_plaintext_passwords(db)
        if cleared_passwords:
            log.info('Устаревшие plaintext-пароли удалены: %s записей', cleared_passwords)

        # Планировщики
        from utils import (
            _start_auto_update_scheduler,
            _start_backup_scheduler,
            _start_license_expiry_scheduler,
            _start_instance_monitor,
            _start_deletion_scheduler,
        )
        schedulers_enabled = os.environ.get('LS_ENABLE_SCHEDULERS', '1').lower() not in ('0', 'false', 'no')
        if not schedulers_enabled:
            log.info('Планировщики отключены через LS_ENABLE_SCHEDULERS')
        elif _acquire_scheduler_lock(os.environ.get('LS_SCHEDULER_LOCK', '/run/license-server-scheduler.lock')):
            log.info(f'Scheduler lock захвачен (pid={os.getpid()}) — запускаю планировщики')
            _start_auto_update_scheduler(app)
            _start_backup_scheduler(app)
            _start_license_expiry_scheduler(app)
            _start_instance_monitor(app)
            _start_deletion_scheduler(app)
        else:
            log.info(f'Scheduler lock занят (pid={os.getpid()}) — планировщики не запускаю')

    @app.template_filter('decrypt_body')
    def decrypt_body_filter(body):
        try:
            from crypto_utils import decrypt_text
            return decrypt_text(body)
        except Exception:
            return body

    return app


# WSGI entry point для gunicorn
app = create_app()

if __name__ == '__main__':
    app.run(
        debug=False,
        host=os.environ.get('APP_HOST', '127.0.0.1'),
        port=int(os.environ.get('PORT', '5001')),
    )
