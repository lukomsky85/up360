"""
🏫 Учебный План - Система учёта учебной нагрузки
Главный файл приложения (точка входа)

Исправления:
  ✅ Убран inject_csrf_token — Flask-WTF уже добавляет csrf_token глобально
  ✅ Убран дублирующий inject_now — inject_helpers уже содержит now
  ✅ Добавлен public_bp (публичное расписание без авторизации)
  ✅ load_system_settings_into_config вызывается только при запуске
  ✅ /debug/* маршруты защищены @admin_required
  ✅ Приведён в порядок порядок инициализации
"""

import os
import sys
from datetime import datetime, timezone, timedelta

from dotenv import load_dotenv

# Загружаем настройки до импорта Config: класс вычисляет конфигурацию при импорте.
load_dotenv(os.environ.get('UP360_ENV_FILE') or os.path.join(os.path.dirname(__file__), '.env'))

from flask import (
    Flask,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template_string,
    request,
    session,
    url_for,
)
from flask_login import LoginManager, current_user
from flask_migrate import Migrate
from flask_wtf.csrf import generate_csrf

from config import Config
from decorators import admin_required, dean_required, login_required, methodist_required
from extensions import csrf, db, login_manager
import utils.sqlite_wal  # noqa: F401  3.7.29: SQLite в режиме WAL
from models import (
    AcademicPlan,
    Auditorium,
    ClassType,
    Department,
    Faculty,
    Feedback,
    Grade,
    GradeSheet,
    LessonTime,
    Notification,
    Order,
    OrderStudent,
    Permission,
    PlanSubject,
    Role,
    RolePermission,
    Student,
    StudentGroup,
    Subject,
    SystemLog,
    SystemSetting,
    Teacher,
    TimetableEntry,
    User,
    UserPermission,
    Workload,
)
from seeds import seed_database


# ============================================================================
# Загрузка настроек из БД в config (вызывается после db.create_all)
# ============================================================================
def load_system_settings_into_config(app):
    """Загружает REMOTE_FEEDBACK_* из таблицы SystemSetting в app.config."""
    with app.app_context():
        try:
            settings = SystemSetting.query.all()
            loaded = 0
            for s in settings:
                key = s.key.upper()
                if not key.startswith('REMOTE_FEEDBACK_'):
                    continue
                v = s.value or ''
                if v.lower() in ('true', '1', 'yes', 'on'):
                    app.config[key] = True
                elif v.lower() in ('false', '0', 'no', 'off'):
                    app.config[key] = False
                elif v.isdigit():
                    app.config[key] = int(v)
                else:
                    app.config[key] = v
                loaded += 1
            app.logger.info(f'✅ Loaded {loaded} remote feedback settings')
        except Exception as e:
            app.logger.error(f'❌ load_system_settings_into_config: {e}', exc_info=True)


# ============================================================================
# Application Factory
# ============================================================================

def _compare_ver(a, b):
    """Сравнивает версии X.Y.Z. Возвращает 1, 0, -1."""
    try:
        ta = tuple(int(x) for x in a.split('.'))
        tb = tuple(int(x) for x in b.split('.'))
        return (ta > tb) - (ta < tb)
    except Exception:
        return 0



def _run_manual_migrations(app):
    """Запускает SQL-миграции для добавления новых полей в существующие таблицы."""
    migrations = [
        ('feedbacks',    'is_read',      'ALTER TABLE feedbacks ADD COLUMN is_read BOOLEAN NOT NULL DEFAULT 0'),
        ('attendances',  'updated_at',   'ALTER TABLE attendances ADD COLUMN updated_at DATE'),
        ('student_groups', 'academic_year', 'ALTER TABLE student_groups ADD COLUMN academic_year VARCHAR(9)'),
        ('student_groups', 'is_archived',   'ALTER TABLE student_groups ADD COLUMN is_archived BOOLEAN NOT NULL DEFAULT 0'),
        ('users', 'must_change_password', 'ALTER TABLE users ADD COLUMN must_change_password BOOLEAN NOT NULL DEFAULT 0'),
        ('students', 'record_book', 'ALTER TABLE students ADD COLUMN record_book VARCHAR(30)'),
        ('grade_sheets', 'course', 'ALTER TABLE grade_sheets ADD COLUMN course INTEGER'),
        ('grade_sheets', 'hours', 'ALTER TABLE grade_sheets ADD COLUMN hours FLOAT'),
        ('grade_sheets', 'zet', 'ALTER TABLE grade_sheets ADD COLUMN zet FLOAT'),
        ('grade_sheets', 'exam_date', 'ALTER TABLE grade_sheets ADD COLUMN exam_date DATE'),
        ('grade_sheets', 'closed_at', 'ALTER TABLE grade_sheets ADD COLUMN closed_at DATETIME'),
        ('academic_plans', 'code', 'ALTER TABLE academic_plans ADD COLUMN code VARCHAR(30)'),
        ('academic_plans', 'title', 'ALTER TABLE academic_plans ADD COLUMN title VARCHAR(300)'),
        ('academic_plans', 'start_year', 'ALTER TABLE academic_plans ADD COLUMN start_year INTEGER'),
        ('academic_plans', 'study_form', 'ALTER TABLE academic_plans ADD COLUMN study_form VARCHAR(40)'),
        ('academic_plans', 'plan_type', 'ALTER TABLE academic_plans ADD COLUMN plan_type VARCHAR(60)'),
        ('academic_plans', 'qualification', 'ALTER TABLE academic_plans ADD COLUMN qualification VARCHAR(200)'),
        ('academic_plans', 'faculty_id', 'ALTER TABLE academic_plans ADD COLUMN faculty_id INTEGER'),
        ('academic_plans', 'terms_per_course', 'ALTER TABLE academic_plans ADD COLUMN terms_per_course INTEGER'),
        ('academic_plans', 'approved', 'ALTER TABLE academic_plans ADD COLUMN approved VARCHAR(120)'),
        ('teachers', 'position', 'ALTER TABLE teachers ADD COLUMN position VARCHAR(150)'),
        ('teachers', 'degree', 'ALTER TABLE teachers ADD COLUMN degree VARCHAR(100)'),
        ('teachers', 'academic_title', 'ALTER TABLE teachers ADD COLUMN academic_title VARCHAR(100)'),
        ('teachers', 'rate', 'ALTER TABLE teachers ADD COLUMN rate FLOAT'),
        ('teachers', 'employment', 'ALTER TABLE teachers ADD COLUMN employment VARCHAR(60)'),
        ('teachers', 'note', 'ALTER TABLE teachers ADD COLUMN note TEXT'),
    ]
    from sqlalchemy import text, inspect
    try:
        inspector = inspect(db.engine)
        with db.engine.connect() as conn:
            for table, col, sql in migrations:
                try:
                    tables = inspector.get_table_names()
                    if table not in tables:
                        continue
                    cols = [c['name'] for c in inspector.get_columns(table)]
                    if col not in cols:
                        conn.execute(text(sql))
                        conn.commit()
                        print(f'✅ Migration: {table}.{col} добавлен')
                except Exception as e:
                    if 'duplicate' not in str(e).lower() and 'already exists' not in str(e).lower():
                        print(f'⚠️ Migration {table}.{col}: {e}')
    except Exception as e:
        print(f'⚠️ Migrations error: {e}')

def create_app(config_class=None):
    """Factory-функция создания Flask-приложения."""
    if config_class is None:
        from config import get_config
        config_class = get_config()
    app = Flask(__name__, instance_relative_config=True)
    # За обратным прокси (облачная версия): реальный IP и схема из заголовков nginx.
    # Включается TRUSTED_PROXY=1 в .env — без прокси заголовкам доверять нельзя.
    if os.environ.get('TRUSTED_PROXY', '').lower() in ('1', 'true', 'yes'):
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)
    app.config.from_object(config_class)

    # ── Расширения ────────────────────────────────────────────────────────
    db.init_app(app)
    csrf.init_app(app)
    login_manager.init_app(app)
    Migrate(app, db)

    # ── Flask-Login ───────────────────────────────────────────────────────
    @login_manager.user_loader
    def load_user(user_id):
        try:
            return db.session.get(User, int(user_id))
        except (ValueError, TypeError):
            return None
        except Exception as e:
            current_app.logger.error(f'load_user error: {e}')
            return None

    @login_manager.request_loader
    def load_user_from_request(request):
        return None

    @login_manager.unauthorized_handler
    def unauthorized():
        if request.path.startswith('/api/'):
            return jsonify({'status': 'error', 'message': 'Требуется авторизация'}), 401
        flash('Пожалуйста, войдите для доступа к этой странице', 'warning')
        return redirect(url_for('auth.login'))

    # ── Контекст-процессоры ───────────────────────────────────────────────
    @app.context_processor
    def inject_user():
        """
        Текущий пользователь + уведомления для всех шаблонов.
        Поддерживает Flask-Login и session (обратная совместимость).
        """
        user = None
        if current_user and current_user.is_authenticated:
            user = current_user
        elif 'user_id' in session:
            try:
                user = db.session.get(User, session['user_id'])
            except Exception:
                pass

        if user and user.is_active:
            try:
                notifications = (
                    Notification.query
                    .filter_by(user_id=user.id)
                    .order_by(Notification.created_at.desc())
                    .limit(10)
                    .all()
                )
                unread_count = Notification.query.filter_by(
                    user_id=user.id, is_read=False
                ).count()
                # Применяем часовой пояс из настроек к last_login
                from models import SystemSetting
                from datetime import timezone as _tz, timedelta
                tz_name = 'Europe/Moscow'
                try:
                    tz_setting = SystemSetting.query.filter_by(key='timezone').first()
                    if tz_setting and tz_setting.value:
                        tz_name = tz_setting.value
                except Exception:
                    pass
                # Смещения UTC для популярных зон (без pytz)
                _TZ_OFFSETS = {
                    'Europe/Kaliningrad': 2, 'Europe/Moscow': 3,
                    'Europe/Minsk': 3, 'Europe/Kiev': 2,
                    'Europe/Samara': 4, 'Asia/Baku': 4,
                    'Asia/Yekaterinburg': 5, 'Asia/Tashkent': 5,
                    'Asia/Omsk': 6, 'Asia/Almaty': 6,
                    'Asia/Krasnoyarsk': 7, 'Asia/Irkutsk': 8,
                    'Asia/Yakutsk': 9, 'Asia/Vladivostok': 10,
                    'Asia/Magadan': 11, 'Asia/Kamchatka': 12,
                    'UTC': 0,
                }
                try:
                    offset_h = _TZ_OFFSETS.get(tz_name, 3)
                    local_tz = _tz(timedelta(hours=offset_h))
                    if user.last_login:
                        ll = user.last_login
                        if ll.tzinfo is None:
                            ll = ll.replace(tzinfo=_tz.utc)
                        user_last_login_local = ll.astimezone(local_tz)
                    else:
                        user_last_login_local = None
                except Exception:
                    user_last_login_local = user.last_login if user else None

                return dict(
                    current_user=user,
                    notifications=notifications,
                    unread_notifications=unread_count,
                    user_last_login_local=user_last_login_local,
                    app_timezone=tz_name,
                )
            except Exception as e:
                current_app.logger.debug(f'inject_user error: {e}')

        return dict(current_user=None, notifications=[], unread_notifications=0)

    @app.context_processor
    def inject_version():
        """Версия приложения и системная информация + уведомление об обновлении."""
        try:
            from version import VERSION, CHANGELOG
        except ImportError:
            VERSION  = '?'
            CHANGELOG = ''
        has_update = False
        try:
            from utils.updater import get_cached_update
            upd = get_cached_update()
            has_update = upd.get('has_update', False)
        except Exception:
            pass

        # Показываем баннер «обновлено» если версия изменилась
        show_update_notice = False
        update_changelog   = []
        try:
            # Проверяем сессию — если уже скрыли в этой сессии, не показываем
            dismissed_ver = session.get('update_notice_dismissed')
            if dismissed_ver != VERSION and session.get('user_id'):
                # 3.7.37: у каждого своё «прочитано», и только изменения его разделов
                from utils import whats_new as _wn
                update_changelog = _wn.for_user(session['user_id'], session.get('role_name'), VERSION, CHANGELOG)
                show_update_notice = bool(update_changelog)
        except Exception:
            pass

        # Текущая пара
        current_lesson = None
        try:
            from datetime import datetime as _dt, time as _time
            from models import LessonTime
            _now = _dt.now()
            _cur_time = _now.time()
            _lesson_times = LessonTime.query.order_by(LessonTime.lesson_number).all()
            for lt in _lesson_times:
                try:
                    _st = _dt.strptime(str(lt.start_time), '%H:%M:%S').time() if ':' in str(lt.start_time) else lt.start_time
                    _et = _dt.strptime(str(lt.end_time), '%H:%M:%S').time() if ':' in str(lt.end_time) else lt.end_time
                    if _st <= _cur_time <= _et:
                        current_lesson = {
                            'number': lt.lesson_number,
                            'start': str(lt.start_time)[:5],
                            'end':   str(lt.end_time)[:5],
                        }
                        break
                except Exception:
                    continue
        except Exception:
            pass

        return dict(
            app_version=VERSION,
            has_pending_update=has_update,
            show_update_notice=show_update_notice,
            update_changelog=update_changelog,
            current_version=VERSION,
            current_lesson=current_lesson,
        )

    @app.context_processor
    def inject_helpers():
        """Вспомогательные функции и переменные для шаблонов."""
        def get_lesson_time(lesson_number):
            try:
                lt = LessonTime.query.filter_by(
                    lesson_number=lesson_number, is_active=True
                ).first()
                return lt.time_range if lt else '—'
            except Exception:
                return '—'

        def get_all_lesson_times():
            try:
                return (
                    LessonTime.query
                    .filter_by(is_active=True)
                    .order_by(LessonTime.lesson_number)
                    .all()
                )
            except Exception:
                return []

        return dict(
            now=lambda: datetime.now(timezone.utc),
            get_lesson_time=get_lesson_time,
            get_all_lesson_times=get_all_lesson_times,
        )

    @app.context_processor
    def inject_config():
        """Делает current_app доступным в шаблонах."""
        return dict(current_app=current_app)

    # ── ВНИМАНИЕ: inject_csrf_token УБРАН ────────────────────────────────
    # Flask-WTF уже регистрирует csrf_token как Jinja2-глобал через
    # CSRFProtect.init_app(). Дополнительный context_processor с тем же
    # именем создавал конфликт: в некоторых шаблонах csrf_token становился
    # строкой вместо функции → TypeError: 'str' object is not callable.
    # Решение: использовать {{ csrf_token() }} в шаблонах как обычно.


    @app.context_processor
    def inject_terminology():
        """Терминология в зависимости от типа учреждения (единый источник: utils.terminology)."""
        from utils.terminology import get_term
        t = get_term()
        try:
            from utils.terminology import role_labels
            rl = role_labels(t.get('institution_type', 'spo'))
        except Exception:
            rl = {}
        return dict(term=t, institution_type=t.get('institution_type', 'spo'), role_labels=rl)

    @app.context_processor
    def inject_structure_urls():
        """
        Хелпер url_for_structure(action, **kwargs) для шаблонов.
        Генерирует правильный URL структуры в зависимости от типа учреждения.

        Использование в шаблонах:
            {{ url_for_structure('faculties') }}
            {{ url_for_structure('faculty_edit', id=faculty.id) }}
            {{ url_for_structure('departments') }}
            {{ url_for_structure('department_delete', id=dept.id) }}
        """
        from utils.terminology import get_structure_url

        def url_for_structure(action, **kwargs):
            return get_structure_url(action, **kwargs)
        return dict(url_for_structure=url_for_structure)

    @app.context_processor
    def inject_logo():
        """URL логотипа организации (загружается в настройках администратора)."""
        try:
            from models import SystemSetting
            setting = SystemSetting.query.filter_by(key='org_logo_url').first()
            return dict(logo_url=setting.value if setting and setting.value else '')
        except Exception:
            return dict(logo_url='')

    # ── Blueprints ────────────────────────────────────────────────────────
    from routes.admin import admin_bp
    from routes.auth import auth_bp
    from routes.import_data import import_bp
    from routes.dean import dean_bp
    from routes.dept_head import dept_head_bp
    from routes.dispatcher import dispatcher_bp
    from routes.docs import docs_bp
    from routes.feedback import feedback_bp
    from routes.methodist import methodist_bp
    from routes.notifications import notifications_bp
    from routes.teacher import teacher_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(import_bp)
    app.register_blueprint(admin_bp,         url_prefix='/admin')
    app.register_blueprint(methodist_bp)
    app.register_blueprint(dean_bp,          url_prefix='/dean')
    app.register_blueprint(teacher_bp,       url_prefix='/teacher')
    app.register_blueprint(notifications_bp, url_prefix='/notifications')
    app.register_blueprint(dispatcher_bp,    url_prefix='/dispatcher')
    app.register_blueprint(docs_bp)
    app.register_blueprint(dept_head_bp,     url_prefix='/dept-head')
    app.register_blueprint(feedback_bp,      url_prefix='/feedback')
    from routes.journal import journal_bp
    app.register_blueprint(journal_bp)
    from routes.ktp import ktp_bp
    app.register_blueprint(ktp_bp)
    from routes.analytics import analytics_bp
    app.register_blueprint(analytics_bp)
    from routes.holidays import holidays_bp
    app.register_blueprint(holidays_bp)
    from routes.hours import hours_bp
    app.register_blueprint(hours_bp)
    from routes.substitutions import substitutions_bp
    app.register_blueprint(substitutions_bp)
    from routes.curator import init_app as _curator_init
    _curator_init(app)
    from routes.journal_watch import init_app as _jw_init     # 3.7.31: ведение журнала и напоминания
    _jw_init(app)
    from routes.works import init_app as _works_init          # 3.7.34: сдача и проверка работ студентов
    _works_init(app)
    from routes.mmis import mmis_bp                    # 3.5.0: перенос из ММИС через веб
    app.register_blueprint(mmis_bp)
    from routes.rpd import rpd_bp                      # 3.6.0: рабочие программы дисциплин
    app.register_blueprint(rpd_bp)
    from routes.schedule import schedule_bp            # 3.7.0: составление расписания
    app.register_blueprint(schedule_bp)
    from routes.account import account_bp              # 3.7.12: один профиль для всех учётных записей
    app.register_blueprint(account_bp)
    from routes.people import people_bp                # 3.7.13: «Люди» вместо «Пользователей» и «Преподавателей»
    app.register_blueprint(people_bp)
    from utils.branches import init_app as _branches_init  # 3.7.16: филиалы — схема, разграничение, раздел
    _branches_init(app)
    try:
        from utils.sync import init_app as _sync_init   # 3.7.23: серверы филиалов — синхронизация с головной
        _sync_init(app)
    except Exception as _se:
        app.logger.warning(f'Серверы филиалов не подключены: {_se}')
    try:
        from utils.student_portal import init_app as _stu_init   # 3.7.25: личный кабинет студента
        from routes.student import student_bp as _stu_bp
        _stu_init(app)
        app.register_blueprint(_stu_bp)
    except Exception as _ste:
        app.logger.warning(f'Кабинет студента не подключён: {_ste}')
    try:                                               # таблицы РПД создаются сами, если их ещё нет
        with app.app_context():
            from models import Rpd as _Rpd, RpdLog as _RpdLog, RpdFile as _RpdFile, ScheduleSlot as _SS, ScheduleGen as _SG
            for _m in (_Rpd, _RpdLog, _RpdFile, _SS, _SG):
                _m.__table__.create(bind=db.engine, checkfirst=True)
    except Exception as _e:
        app.logger.warning(f'РПД и шаблон расписания: таблицы не созданы: {_e}')
    try:                                               # 3.7.11: новые поля ведомостей — без пересоздания базы
        with app.app_context():
            from sqlalchemy import inspect as _insp, text as _text
            _need = [('grades', 'course_topic', 'TEXT'), ('grade_sheets', 'session', 'INTEGER'),
                     ('grade_sheets', 'plan_row_id', 'INTEGER')]
            _i = _insp(db.engine)
            _have = {t: {c['name'] for c in _i.get_columns(t)} for t in {x[0] for x in _need} if t in _i.get_table_names()}
            with db.engine.connect() as _c:
                for _t, _col, _typ in _need:
                    if _t in _have and _col not in _have[_t]:
                        try:
                            _c.execute(_text(f'ALTER TABLE {_t} ADD COLUMN {_col} {_typ}'))
                            _c.commit()
                        except Exception as _e2:              # другой процесс успел добавить
                            if 'duplicate' not in str(_e2).lower():
                                raise
    except Exception as _e:
        app.logger.warning(f'ведомости: новые поля не добавлены: {_e}')
    from routes.load import init_app as _load_init
    _load_init(app)
    from utils.first_login import init_app as _first_login_init
    _first_login_init(app)

    # ── Публичное расписание (без авторизации) ────────────────────────────
    # Доступно по /schedule/ — не требует входа в систему.
    # Для поддомена schedule.yourdomain.ru см. HOW_TO_CONNECT.md.
    try:
        from routes.public_bp import public_bp
        app.register_blueprint(public_bp)
        app.logger.info('✅ Public timetable blueprint registered at /schedule/')
    except ImportError:
        app.logger.info('ℹ️  public_bp not found — public schedule disabled')

    # ── Система обновлений ────────────────────────────────────────────────
    try:
        from routes.updates import updates_bp
        app.register_blueprint(updates_bp)
        app.logger.info('✅ Updates blueprint registered')
    except ImportError:
        app.logger.info('ℹ️  updates_bp not found')

    # ── Проверка лицензии при старте через WSGI/gunicorn ──────────────────
    @app.before_request
    def _check_license_once():
        """Проверяет лицензию один раз после первого запроса."""
        if getattr(app, '_license_checked', False):
            return
        app._license_checked = True
        try:
            from utils.license_client import check_and_save_license
            result = check_and_save_license(current_app._get_current_object())
            st = result.get('status')
            if st == 'valid':
                lic = result.get('license', {})
                app.logger.info(
                    f"✅ License: {lic.get('customer')} / {lic.get('plan')}"
                )
            elif st == 'not_configured':
                app.logger.info('ℹ️ License not configured')
            elif st == 'grace':
                app.logger.warning(f"⚠️ License server unavailable: {result.get('error')}")
            else:
                app.logger.error(f"❌ License invalid: {result.get('error')}")
        except Exception as e:
            app.logger.warning(f'License check skipped: {e}')

    # ── Базовые заголовки безопасности браузера ──────────────────────────
    @app.after_request
    def security_headers(response):
        response.headers.setdefault('X-Content-Type-Options', 'nosniff')
        response.headers.setdefault('X-Frame-Options', 'SAMEORIGIN')
        response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
        return response

    # ── Проверка работоспособности (обновлятор, мониторинг) ──────────────
    @app.route('/healthz')
    def healthz():
        """200 и номер версии, если приложение запущено и база отвечает. Без входа, без данных."""
        from flask import jsonify
        try:
            from version import VERSION as _v
        except Exception:
            _v = '?'
        try:
            db.session.execute(db.text('SELECT 1'))
            return jsonify(status='ok', version=_v), 200, {'Cache-Control': 'no-store'}
        except Exception:
            db.session.rollback()
            return jsonify(status='db_error', version=_v), 503, {'Cache-Control': 'no-store'}

    # ── Debug-маршруты (только admin) ────────────────────────────────────
    @app.route('/debug/endpoints')
    @login_required
    @admin_required
    def debug_endpoints():
        """Все зарегистрированные маршруты."""
        rows = ''
        for rule in sorted(app.url_map.iter_rules(), key=lambda r: r.endpoint):
            methods = ', '.join(sorted(rule.methods - {'OPTIONS', 'HEAD'}))
            rows += f'<tr><td><code>{rule.endpoint}</code></td><td>{rule}</td><td>{methods}</td></tr>'
        return f'''<html><body style="font-family:monospace;padding:20px">
        <h2>Endpoints ({sum(1 for _ in app.url_map.iter_rules())})</h2>
        <table border="1" cellpadding="6"><tr><th>Endpoint</th><th>URL</th><th>Methods</th></tr>
        {rows}</table><p><a href="/">← На главную</a></p></body></html>'''

    @app.route('/debug/csrf-test')
    @login_required
    @admin_required
    def debug_csrf_test():
        """Диагностика CSRF-токенов."""
        token = generate_csrf()
        return render_template_string('''
        <html><head><title>CSRF Debug</title>
        <link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.0/dist/css/bootstrap.min.css" rel="stylesheet">
        </head><body class="p-4">
        <h3>🔐 CSRF Debug</h3>
        <table class="table table-sm w-auto">
          <tr><td>SECRET_KEY</td><td class="text-{{ 'success' if ok_key else 'danger' }}">{{ '✅' if ok_key else '❌' }}</td></tr>
          <tr><td>WTF_CSRF_ENABLED</td><td class="text-{{ 'success' if ok_csrf else 'danger' }}">{{ '✅' if ok_csrf else '❌' }}</td></tr>
          <tr><td>Токен</td><td><code>{{ token[:60] }}...</code></td></tr>
          <tr><td>Длина</td><td>{{ token|length }} символов</td></tr>
        </table>
        <form method="POST" action="/admin/backup" class="mt-3">
          <input type="hidden" name="csrf_token" value="{{ token }}">
          <button class="btn btn-sm btn-success">▶ Тест формы</button>
        </form>
        <a href="/admin/dashboard" class="btn btn-sm btn-outline-secondary mt-2">← Назад</a>
        </body></html>
        ''', token=token,
             ok_key=bool(current_app.config.get('SECRET_KEY')),
             ok_csrf=current_app.config.get('WTF_CSRF_ENABLED', True))

    # 3.7.44: печатная форма ведомости — одна для преподавателя, деканата и кафедры
    try:
        from routes.sheet_print import sheet_print_bp
        app.register_blueprint(sheet_print_bp)
    except ImportError as e:
        app.logger.warning(f'Sheet print blueprint not loaded: {e}')

    # 3.7.45: библиотека и ИРБИС — литература РПД, книгообеспеченность
    try:
        from routes.library import library_bp
        app.register_blueprint(library_bp)
    except ImportError as e:
        app.logger.warning(f'Library blueprint not loaded: {e}')

    # Посещаемость
    try:
        from routes.attendance import attendance_bp
        app.register_blueprint(attendance_bp)
    except ImportError as e:
        app.logger.warning(f'Attendance blueprint not loaded: {e}')

    # Демо-режим (DEMO_MODE=true): учебные входы, ограничения, плашка
    from utils.demo import init_app as _demo_init
    _demo_init(app)

    # История изменений оценок и пропусков (кто, когда, было → стало)
    from utils.mark_history import init_app as _mh_init
    _mh_init(app)

    # Jinja2 фильтр для расшифровки сообщений
    @app.template_filter('decrypt_body')
    def decrypt_body_filter(body):
        try:
            from crypto_utils import decrypt_text
            return decrypt_text(body)
        except Exception:
            return body

    return app


# ============================================================================
# Точка входа
# ============================================================================
if __name__ == '__main__':
    from config import INSTANCE_DIR, PROJECT_ROOT, Config

    os.makedirs(INSTANCE_DIR, exist_ok=True)
    os.makedirs(os.path.join(PROJECT_ROOT, 'logs'), exist_ok=True)

    print(f'📁 PROJECT_ROOT: {PROJECT_ROOT}')
    print(f'📁 INSTANCE_DIR: {INSTANCE_DIR}')
    print(f'🔗 DB_URI:        {Config.SQLALCHEMY_DATABASE_URI}')

    app = create_app()

    with app.app_context():
        try:
            db.create_all()
            seed_database()
            # Накатываем миграции для новых полей
            _run_manual_migrations(app)
            print('✅ Database initialized')
        except Exception as e:
            import traceback
            print(f'❌ DB init error: {e}', file=sys.stderr)
            traceback.print_exc()
            sys.exit(1)

    # Загружаем системные настройки ПОСЛЕ инициализации БД
    load_system_settings_into_config(app)

    # ── Проверка лицензии ──────────────────────────────────────────────────
    try:
        from utils.license_client import check_and_save_license
        lic_result = check_and_save_license(app)
        st = lic_result.get('status')
        if st == 'valid':
            lic = lic_result.get('license', {})
            print(f'✅ Лицензия: {lic.get("customer")} / {lic.get("plan")}')
        elif st == 'not_configured':
            print('ℹ️  Лицензионный ключ не настроен (Настройки → Сервер обращений)')
        elif st == 'grace':
            print(f'⚠️  Сервер лицензий недоступен — grace-режим ({lic_result.get("error")})')
        else:
            print(f'❌ Лицензия недействительна: {lic_result.get("error")}')
    except Exception as _lic_err:
        print(f'⚠️  Проверка лицензии пропущена: {_lic_err}')

    if app.config.get('REMOTE_FEEDBACK_ENABLED'):
        print(f"🌐 Remote feedback: ENABLED → {app.config.get('REMOTE_FEEDBACK_API_URL')}")

    # ── Фоновая проверка обновлений при старте ─────────────────────────────
    def _bg_update_check():
        import time
        time.sleep(8)   # ждём пока приложение полностью поднимется
        try:
            from utils.updater import check_update
            # Явно используем app context — без него db.query упадёт
            with app.app_context():
                result = check_update()
                if result.get('has_update'):
                    app.logger.warning(
                        f"🔔 Доступно обновление: {result.get('latest')} "
                        f"(текущая: {result.get('current')}) — /admin/updates"
                    )
                elif result.get('error'):
                    app.logger.debug(f'Update check: {result["error"]}')
        except Exception as _ue:
            app.logger.debug(f'Update check failed: {_ue}')

    import threading
    threading.Thread(target=_bg_update_check, daemon=True).start()

    port = int(os.environ.get('PORT', 5000))
    print(f'🚀 Сервер запущен: http://127.0.0.1:{port}')
    app.run(
        debug=False,
        host=os.environ.get('APP_HOST', '127.0.0.1'),
        port=port,
        use_reloader=False,
    )
