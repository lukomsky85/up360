"""
🏫 Учебный План - Конфигурация приложения
✅ Настройки БД, сессий, почты, файлов, логирования
✅ Поддержка окружений: development, production, testing
✅ Безопасные значения по умолчанию
✅ ПЕРСИСТЕНТНЫЙ SECRET_KEY (сохраняется в файл)
✅ 🌍 Поддержка часовых поясов для распределённых инстансов
✅ 🌐 Настройки удалённого сервера обращений
"""

import os
import sys
import secrets
from datetime import timedelta

# ============================================================================
# 🎯 АБСОЛЮТНЫЕ ПУТИ — максимальная надёжность
# ============================================================================
_CONFIG_FILE = os.path.abspath(__file__)
_CONFIG_DIR = os.path.dirname(_CONFIG_FILE)
PROJECT_ROOT = os.path.abspath(_CONFIG_DIR)
INSTANCE_DIR = os.path.abspath(os.environ.get('INSTANCE_DIR', os.path.join(PROJECT_ROOT, 'instance')))

# Создаём необходимые папки
os.makedirs(INSTANCE_DIR, exist_ok=True)

# ✅ Абсолютный путь к БД (SQLite)
DB_FILE = os.path.join(INSTANCE_DIR, 'school.db')
DB_PATH = DB_FILE.replace('\\', '/')  # Нормализация для Windows
SQLALCHEMY_DATABASE_URI = f'sqlite:///{DB_PATH}'

# 🔍 Диагностика (включается через APP_DEBUG_PATHS=1)
if os.environ.get('APP_DEBUG_PATHS', 'false').lower() in ('true', '1', 'yes'):
    print(f"[CONFIG] PROJECT_ROOT: {PROJECT_ROOT}", file=sys.stderr)
    print(f"[CONFIG] INSTANCE_DIR: {INSTANCE_DIR}", file=sys.stderr)
    print(f"[CONFIG] DB_URI: {SQLALCHEMY_DATABASE_URI}", file=sys.stderr)
    print(f"[CONFIG] DB_FILE exists: {os.path.exists(DB_FILE)}", file=sys.stderr)


# ============================================================================
# 🔐 ФУНКЦИЯ ДЛЯ ПОСТОЯННОГО SECRET_KEY
# ============================================================================
def _get_or_create_secret_key():
    """
    Получает или создаёт постоянный SECRET_KEY.
    
    Приоритет:
    1. Переменная окружения SECRET_KEY (если задана)
    2. Файл instance/.secret_key (если существует)
    3. Генерация нового ключа + сохранение в файл
    
    ✅ Ключ постоянный между перезапусками приложения
    ✅ Работает сессии и CSRF
    """
    # 1. Проверка переменной окружения (наивысший приоритет)
    env_key = os.environ.get('SECRET_KEY')
    if env_key and len(env_key) >= 32:
        return env_key
    
    # 2. Путь к файлу с ключом
    key_file = os.path.join(INSTANCE_DIR, '.secret_key')
    
    # 3. Если файл существует — читаем ключ
    if os.path.exists(key_file):
        try:
            with open(key_file, 'r', encoding='utf-8') as f:
                key = f.read().strip()
                if key and len(key) >= 32:
                    if sys.platform != 'win32':
                        os.chmod(key_file, 0o600)
                    return key
        except Exception as e:
            print(f"[CONFIG] Warning: Could not read secret key file: {e}", file=sys.stderr)
    
    # 4. Генерация нового криптографически стойкого ключа
    new_key = secrets.token_hex(32)  # 64 hex-символа = 256 бит
    
    # 5. Сохранение в файл с обработкой ошибок
    try:
        os.makedirs(INSTANCE_DIR, exist_ok=True)
        with open(key_file, 'w', encoding='utf-8') as f:
            f.write(new_key)
        # Ограничиваем права доступа (Windows)
        if sys.platform == 'win32':
            os.chmod(key_file, 0o444)  # Только чтение
        else:
            os.chmod(key_file, 0o600)  # Только владелец сервиса
        print(f"[CONFIG] Secret key saved to {key_file}", file=sys.stderr)
    except Exception as e:
        print(f"[CONFIG] ⚠️ Warning: Could not save secret key: {e}", file=sys.stderr)
        # Не ломаем приложение, но предупреждаем
    
    return new_key


# Минимальная длина применяется только к новым и изменяемым паролям.
PASSWORD_MIN_LENGTH = 12


# ============================================================================
# 📦 БАЗОВЫЙ КЛАСС КОНФИГУРАЦИИ
# ============================================================================
class Config:
    """Базовая конфигурация для всех окружений"""
    
    # 🔐 Безопасность
    SECRET_KEY = _get_or_create_secret_key()  # ✅ Постоянный ключ!
    SECURITY_PASSWORD_SALT = os.environ.get('SECURITY_PASSWORD_SALT') or secrets.token_hex(16)
    
    # CSRF защита
    WTF_CSRF_ENABLED = True
    WTF_CSRF_TIME_LIMIT = None  # Токены не истекают
    WTF_CSRF_SSL_STRICT = False  # Разрешить в dev без HTTPS
    
    # 🗄️ База данных
    SQLALCHEMY_DATABASE_URI = os.environ.get('DATABASE_URL') or SQLALCHEMY_DATABASE_URI
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ECHO = False
    
    # Опции движка БД (для стабильности SQLite)
    SQLALCHEMY_ENGINE_OPTIONS = {
        'connect_args': {'timeout': 30, 'check_same_thread': False},
        'pool_pre_ping': True,
        'pool_recycle': 3600,
        'pool_timeout': 30,
    }
    
    # 🔑 Сессии — КРИТИЧНО ДЛЯ CSRF!
    PERMANENT_SESSION_LIFETIME = timedelta(hours=24)
    # Только для HTTPS: SESSION_COOKIE_SECURE=true в .env (в облачной версии включено)
    SESSION_COOKIE_SECURE = os.environ.get('SESSION_COOKIE_SECURE', 'false').lower() in ('1', 'true', 'yes')
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'  # ✅ 'Lax' работает с локальными формами
    SESSION_REFRESH_EACH_REQUEST = True
    
    # 📁 Загрузка файлов
    MAX_CONTENT_LENGTH = 16 * 1024 * 1024  # 16 MB
    UPLOAD_FOLDER = os.path.join(INSTANCE_DIR, 'uploads')
    BACKUP_FOLDER = os.path.join(INSTANCE_DIR, 'backups')
    LOGS_FOLDER = os.path.join(PROJECT_ROOT, 'logs')
    
    os.makedirs(UPLOAD_FOLDER, exist_ok=True)
    os.makedirs(BACKUP_FOLDER, exist_ok=True)
    os.makedirs(LOGS_FOLDER, exist_ok=True)
    
    # Разрешённые расширения файлов
    ALLOWED_EXTENSIONS = {
        'pdf', 'doc', 'docx', 'xls', 'xlsx', 'ppt', 'pptx',
        'png', 'jpg', 'jpeg', 'gif', 'webp', 'txt', 'csv', 'rtf', 'odt', 'ods', 'zip'
    }
    
    # 📧 SMTP / Email
    MAIL_SERVER = os.environ.get('MAIL_SERVER', 'smtp.yandex.ru')
    MAIL_PORT = int(os.environ.get('MAIL_PORT', 465))
    MAIL_USE_TLS = os.environ.get('MAIL_USE_TLS', 'true').lower() in ('true', '1', 'yes')
    MAIL_USE_SSL = os.environ.get('MAIL_USE_SSL', 'false').lower() in ('true', '1', 'yes')
    MAIL_USERNAME = os.environ.get('MAIL_USERNAME', '')
    MAIL_PASSWORD = os.environ.get('MAIL_PASSWORD', '')
    MAIL_DEFAULT_SENDER = os.environ.get('MAIL_DEFAULT_SENDER', 'Учебный План <noreply@school.local>')
    SUPPORT_EMAIL = os.environ.get('SUPPORT_EMAIL', 'support@school.local')
    
    # 📊 Пагинация
    ITEMS_PER_PAGE = 25
    MAX_PAGE_LIMIT = 100
    
    # 🔍 Логирование
    LOG_LEVEL = os.environ.get('LOG_LEVEL', 'INFO').upper()
    LOG_FILE = os.path.join(LOGS_FOLDER, 'app.log')
    LOG_TO_CONSOLE = os.environ.get('LOG_TO_CONSOLE', 'true').lower() in ('true', '1', 'yes')
    LOG_TO_FILE = os.environ.get('LOG_TO_FILE', 'true').lower() in ('true', '1', 'yes')
    LOG_MAX_BYTES = int(os.environ.get('LOG_MAX_BYTES', 10 * 1024 * 1024))  # 10 MB
    LOG_BACKUP_COUNT = int(os.environ.get('LOG_BACKUP_COUNT', 5))
    
    # 🌐 Базовый URL для генерации ссылок
    BASE_URL = os.environ.get('BASE_URL', 'http://localhost:5000')
    
    # 🔧 Режимы работы
    DEBUG = False
    TESTING = False
    
    # 🗂️ Редиректы по ролям после входа
    DEFAULT_REDIRECTS = {
        'admin': 'admin.dashboard',
        'methodist': 'methodist.dashboard',
        'teacher': 'teacher.dashboard',
        'dean': 'dean.dashboard',
        'dispatcher': 'dispatcher.dashboard',
        'department_head': 'dept_head.dashboard',
        'student': 'student.dashboard',
    }
    
    # ⚙️ Настройки учебного процесса (значения по умолчанию, переопределяются из БД)
    ACADEMIC_YEAR_DEFAULT = '2023-2024'
    SEMESTER_DEFAULT = 'Осень'
    MAX_HOURS_PER_WEEK = 30
    MIN_STUDENTS_GROUP = 15
    MAX_STUDENTS_GROUP = 30
    GRADING_SCALE_DEFAULT = '5'  # '5', '100', 'zachet'
    
    # 🔐 Безопасность паролей
    PASSWORD_MIN_LENGTH = PASSWORD_MIN_LENGTH
    PASSWORD_REQUIRE_SPECIAL = False
    PASSWORD_EXPIRY_DAYS = 0  # 0 = бессрочно
    MAX_LOGIN_ATTEMPTS = 5
    LOCKOUT_DURATION_MINUTES = 15
    
    # 🔄 Резервное копирование
    AUTO_BACKUP_ENABLED = True
    BACKUP_FREQUENCY = 'daily'  # 'daily', 'weekly', 'monthly'
    BACKUP_TIME = '02:00'
    BACKUP_RETENTION_DAYS = 30
    
    # 🔔 Уведомления
    NOTIFY_ON_NEW_USER = True
    NOTIFY_ON_GRADESHEET_SIGNED = True
    NOTIFY_ON_SCHEDULE_CHANGED = True
    NOTIFY_ON_CRITICAL_ERRORS = True
    
    # ========================================================================
    # 🕐 ЧАСОВЫЕ ПОЯСА (для распределённых инстансов)
    # ========================================================================
    # Часовой пояс приложения (для отображения дат пользователю)
    # Формат: IANA timezone name, например 'Asia/Omsk', 'Europe/Moscow'
    # Список: https://en.wikipedia.org/wiki/List_of_tz_database_time_zones
    APP_TIMEZONE = os.environ.get('APP_TIMEZONE', 'Asia/Omsk')
    
    # Формат отображения дат в интерфейсе
    DATETIME_FORMAT = os.environ.get('DATETIME_FORMAT', '%d.%m.%Y %H:%M')
    DATE_FORMAT = os.environ.get('DATE_FORMAT', '%d.%m.%Y')
    
    # Использовать ли локальное время в логах (для отладки)
    LOG_LOCAL_TIME = os.environ.get('LOG_LOCAL_TIME', 'true').lower() in ('true', '1', 'yes')
    
    # Язык интерфейса
    LANGUAGE = os.environ.get('LANGUAGE', 'ru')
    
    # ========================================================================
    # 🌐 НАСТРОЙКИ УДАЛЁННОГО СЕРВЕРА ОБРАЩЕНИЙ
    # ========================================================================
    # Базовый URL API удалённого сервера (пример: http://192.168.7.154:5001/api/v1)
    # Важно: без завершающего слэша!
    REMOTE_FEEDBACK_API_URL = os.environ.get('REMOTE_FEEDBACK_API_URL', '')
    
    # API-ключ для аутентификации (получите через `flask create-api-key` на сервере)
    REMOTE_FEEDBACK_API_KEY = os.environ.get('REMOTE_FEEDBACK_API_KEY', '')
    
    # Таймаут запросов в секундах
    REMOTE_FEEDBACK_TIMEOUT = int(os.environ.get('REMOTE_FEEDBACK_TIMEOUT', '30'))
    
    # Включить синхронизацию с удалённым сервером
    REMOTE_FEEDBACK_ENABLED = os.environ.get('REMOTE_FEEDBACK_ENABLED', 'false').lower() in ('true', '1', 'yes')
    
    # Режим: 'sync' (немедленно) или 'queue' (отложенная очередь)
    REMOTE_FEEDBACK_MODE = os.environ.get('REMOTE_FEEDBACK_MODE', 'sync')
    
    # Путь к локальной очереди (если режим 'queue')
    REMOTE_FEEDBACK_QUEUE_PATH = os.path.join(INSTANCE_DIR, 'feedback_queue')
    os.makedirs(REMOTE_FEEDBACK_QUEUE_PATH, exist_ok=True)
    
    # Отправлять ли часовой пояс клиента в заголовке (для корректного отображения дат на сервере)
    REMOTE_FEEDBACK_SEND_TIMEZONE = os.environ.get('REMOTE_FEEDBACK_SEND_TIMEZONE', 'true').lower() in ('true', '1', 'yes')


# ============================================================================
# 🧪 ОКРУЖЕНИЕ: DEVELOPMENT
# ============================================================================
class DevelopmentConfig(Config):
    """Настройки для разработки"""
    DEBUG = True
    SQLALCHEMY_ECHO = True  # Выводить SQL-запросы в консоль
    LOG_LEVEL = 'DEBUG'
    
    # 🔐 CSRF — ОТКЛЮЧЕН для разработки (исправляет ошибки 400)
    WTF_CSRF_ENABLED = False
    WTF_CSRF_SSL_STRICT = False
    
    # Сессии для HTTP (без HTTPS)
    SESSION_COOKIE_SECURE = False
    SESSION_COOKIE_SAMESITE = 'Lax'
    
    # Более подробное логирование
    LOG_TO_CONSOLE = True
    LOG_TO_FILE = True
    
    # 🔁 Remote Feedback — включён по умолчанию для тестов (можно переопределить в .env)
    REMOTE_FEEDBACK_ENABLED = os.environ.get('REMOTE_FEEDBACK_ENABLED', 'true').lower() in ('true', '1', 'yes')
    
    # Для разработки можно использовать более короткий таймаут
    REMOTE_FEEDBACK_TIMEOUT = int(os.environ.get('REMOTE_FEEDBACK_TIMEOUT', '15'))


# ============================================================================
# 🚀 ОКРУЖЕНИЕ: PRODUCTION
# ============================================================================
class ProductionConfig(Config):
    """Настройки для продакшена"""
    DEBUG = False
    TESTING = False
    SQLALCHEMY_ECHO = False
    LOG_LEVEL = 'WARNING'
    
    # Строгие настройки безопасности для HTTPS
    SESSION_COOKIE_SECURE = True  # ✅ Только через HTTPS
    SESSION_COOKIE_SAMESITE = 'Strict'  # ✅ Максимальная защита
    WTF_CSRF_SSL_STRICT = True  # ✅ Строгая проверка CSRF
    
    # Логирование только в файл
    LOG_TO_CONSOLE = False
    LOG_TO_FILE = True
    
    # Более короткая сессия для безопасности
    PERMANENT_SESSION_LIFETIME = timedelta(hours=8)
    
    # В продакшене remote feedback выключен по умолчанию (включайте явно в .env)
    REMOTE_FEEDBACK_ENABLED = os.environ.get('REMOTE_FEEDBACK_ENABLED', 'false').lower() in ('true', '1', 'yes')


# ============================================================================
# 🧪 ОКРУЖЕНИЕ: TESTING
# ============================================================================
class TestingConfig(Config):
    """Настройки для тестов"""
    TESTING = True
    DEBUG = True
    
    # Отключаем CSRF для тестов (упрощает автотесты)
    WTF_CSRF_ENABLED = False
    
    # БД в памяти для изоляции тестов. StaticPool не принимает pool_timeout.
    SQLALCHEMY_DATABASE_URI = 'sqlite:///:memory:'
    SQLALCHEMY_ENGINE_OPTIONS = {}
    SQLALCHEMY_ECHO = False
    LOG_LEVEL = 'ERROR'
    
    # Тестовые данные для почты (MailHog или аналог)
    MAIL_SERVER = 'localhost'
    MAIL_PORT = 1025
    MAIL_USERNAME = ''
    MAIL_PASSWORD = ''
    
    # Remote feedback отключён в тестах
    REMOTE_FEEDBACK_ENABLED = False


# ============================================================================
# 📦 РЕЕСТР КОНФИГУРАЦИЙ
# ============================================================================
config = {
    'development': DevelopmentConfig,
    'production': ProductionConfig,
    'testing': TestingConfig,
    'default': ProductionConfig,
}


# ============================================================================
# 🛠️ ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ
# ============================================================================
def get_config(config_name=None):
    """
    Получение класса конфигурации по имени
    
    Args:
        config_name: 'development', 'production', 'testing' или None для default
    
    Returns:
        class: Класс конфигурации
    """
    if config_name is None:
        config_name = os.environ.get('FLASK_ENV', 'production')
    return config.get(config_name, config['default'])


def init_app_config(app, config_name=None):
    """
    Инициализация конфигурации Flask-приложения
    
    Args:
        app: Flask application instance
        config_name: Имя конфигурации (опционально)
    
    Returns:
        app: Настроенное Flask-приложение
    """
    config_class = get_config(config_name)
    app.config.from_object(config_class)
    
    # Дополнительная инициализация при необходимости
    if app.config.get('LOG_TO_FILE'):
        app.config['LOG_FILE'] = os.path.abspath(app.config['LOG_FILE'])
    
    # Создаём папку очереди для remote feedback если включен режим queue
    if app.config.get('REMOTE_FEEDBACK_ENABLED') and app.config.get('REMOTE_FEEDBACK_MODE') == 'queue':
        os.makedirs(app.config.get('REMOTE_FEEDBACK_QUEUE_PATH'), exist_ok=True)
    
    return app


# ============================================================================
# 🔍 ДИАГНОСТИКА ПРИ ИМПОРТЕ (опционально)
# ============================================================================
if __name__ == '__main__':
    """Запуск как скрипт покажет текущую конфигурацию"""
    print("🔧 Конфигурация Учебный План")
    print(f"   PROJECT_ROOT: {PROJECT_ROOT}")
    print(f"   INSTANCE_DIR: {INSTANCE_DIR}")
    print(f"   DATABASE: {SQLALCHEMY_DATABASE_URI}")
    print(f"   ENV: {os.environ.get('FLASK_ENV', 'production')}")
    print(f"   DEBUG: {get_config().DEBUG}")
    
    sk = _get_or_create_secret_key()
    print(f"   SECRET_KEY: {'✅ установлен' if sk and len(sk) >= 32 else '❌ пустой'}")
    
    # Проверка файла ключа
    key_file = os.path.join(INSTANCE_DIR, '.secret_key')
    print(f"   Secret key file: {key_file}")
    print(f"   File exists: {os.path.exists(key_file)}")
    
    # 🔍 Диагностика новых настроек
    print(f"\n🌍 Timezone: {Config.APP_TIMEZONE}")
    print(f"📅 Date format: {Config.DATETIME_FORMAT}")
    print(f"\n🌐 Remote Feedback:")
    print(f"   URL: {Config.REMOTE_FEEDBACK_API_URL or '(not set)'}")
    print(f"   Enabled: {Config.REMOTE_FEEDBACK_ENABLED}")
    print(f"   Mode: {Config.REMOTE_FEEDBACK_MODE}")
    print(f"   Queue path: {Config.REMOTE_FEEDBACK_QUEUE_PATH}")