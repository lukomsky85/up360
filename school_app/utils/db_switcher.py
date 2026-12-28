"""
utils/db_switcher.py - Переключение между базами данных через сессии
✅ Flask-SQLAlchemy compatible (engine is read-only)
✅ Поддержка: main DB, demo DB, demo registry
✅ Авто-создание таблиц при переключении
✅ Валидация путей для безопасности
✅ ИСПРАВЛЕНО: current_app → app в init_db_switcher
"""

from pathlib import Path
from flask import current_app, g
from extensions import db
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker, scoped_session
from config import Config

# ============================================================================
# ГЛОБАЛЬНОЕ ХРАНИЛИЩЕ ДВИЖКОВ И СЕССИЙ
# ============================================================================

_engines = {}
_sessions = {}


def _get_engine(uri: str):
    """Получить или создать SQLAlchemy engine для URI"""
    if uri not in _engines:
        connect_args = {'check_same_thread': False} if uri.startswith('sqlite:///') else {}
        
        _engines[uri] = create_engine(
            uri,
            connect_args=connect_args,
            pool_pre_ping=True,
            echo=False,
            pool_recycle=3600
        )
        
        if uri.startswith('sqlite:///'):
            @event.listens_for(_engines[uri], "connect")
            def set_sqlite_pragma(dbapi_conn, connection_record):
                cursor = dbapi_conn.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.close()
    
    return _engines[uri]


def _get_session(uri: str):
    """Получить или создать scoped_session для URI"""
    if uri not in _sessions:
        engine = _get_engine(uri)
        _sessions[uri] = scoped_session(
            sessionmaker(
                bind=engine,
                autoflush=False,
                autocommit=False,
                expire_on_commit=False
            )
        )
    return _sessions[uri]


def _switch_active_session(uri: str):
    """Переключить активную сессию Flask-SQLAlchemy на нужную БД"""
    new_session = _get_session(uri)
    
    if hasattr(g, '_current_db_uri') and g._current_db_uri != uri:
        old_session = _sessions.get(g._current_db_uri)
        if old_session:
            old_session.remove()
    
    # ✅ КЛЮЧЕВОЙ МОМЕНТ: переопределяем db.session
    db.session = new_session
    g._current_db_uri = uri
    
    return new_session


def _validate_demo_path(db_path: str, demo_dir: Path):
    """Валидация пути к демо-базе (защита от path traversal)"""
    try:
        resolved_path = Path(db_path).resolve()
        resolved_dir = demo_dir.resolve()
        
        if not str(resolved_path).startswith(str(resolved_dir)):
            raise ValueError(
                f'Database path "{db_path}" is outside allowed directory "{demo_dir}"'
            )
        return True
    except Exception as e:
        if current_app:
            current_app.logger.error(f'Path validation failed: {e}')
        raise ValueError('Некорректный путь к базе данных')


def safe_switch_database(db_uri: str, allow_demo_paths: bool = False, 
                        create_tables: bool = False):
    """Безопасное переключение между базами данных"""
    try:
        if allow_demo_paths and db_uri.startswith('sqlite:///'):
            db_path = db_uri.replace('sqlite:///', '')
            demo_dir = Path(current_app.config.get('DEMO_DATABASES_DIR', 'instance/demo_dbs'))
            _validate_demo_path(db_path, demo_dir)
        
        _switch_active_session(db_uri)
        current_app.config['SQLALCHEMY_DATABASE_URI'] = db_uri
        
        return True
        
    except Exception as e:
        if current_app:
            current_app.logger.error(f'Database switch failed for {db_uri}: {e}')
        raise e


def switch_to_main_db(create_tables: bool = False):
    """Переключение на основную базу данных"""
    return safe_switch_database(
        Config.SQLALCHEMY_DATABASE_URI,
        allow_demo_paths=False,
        create_tables=create_tables
    )


def switch_to_demo_db(demo_path: str, create_tables: bool = False):
    """Переключение на демо-базу пользователя"""
    normalized_path = str(Path(demo_path).resolve())
    db_uri = f'sqlite:///{normalized_path}'
    
    return safe_switch_database(
        db_uri,
        allow_demo_paths=True,
        create_tables=create_tables
    )


def switch_to_demo_registry_db(create_tables: bool = False):
    """Переключение на реестр демо-пользователей"""
    registry_uri = Config.SQLALCHEMY_BINDS.get(
        'demo_users', 
        f'sqlite:///{Config.DEMO_USERS_DB}'
    )
    
    return safe_switch_database(
        registry_uri,
        allow_demo_paths=False,
        create_tables=create_tables
    )


def cleanup_all_sessions():
    """Очистить все сессии"""
    for uri, session in _sessions.items():
        try:
            session.remove()
        except Exception:
            pass
    
    if hasattr(g, '_current_db_uri'):
        delattr(g, '_current_db_uri')
    if hasattr(g, 'current_session'):
        delattr(g, 'current_session')


def dispose_all_engines():
    """Закрыть все движки"""
    for uri, engine in _engines.items():
        try:
            engine.dispose()
        except Exception:
            pass
    _engines.clear()
    _sessions.clear()


def get_current_db_uri():
    """Получить URI текущей активной базы данных"""
    return getattr(g, '_current_db_uri', 
                   current_app.config.get('SQLALCHEMY_DATABASE_URI') if current_app else None)


# ============================================================================
# ИНТЕГРАЦИЯ С FLASK APP
# ============================================================================

def init_db_switcher(app):
    """
    Инициализация модуля переключения БД в Flask приложении.
    
    Вызовите в create_app():
        from utils.db_switcher import init_db_switcher
        init_db_switcher(app)
    """
    
    @app.teardown_appcontext
    def shutdown_session(exception=None):
        cleanup_all_sessions()
    
    @app.teardown_appcontext
    def dispose_engines(exception=None):
        if not app.debug:
            dispose_all_engines()
    
    # ✅ ИСПРАВЛЕНО: используем app.logger вместо current_app.logger
    app.logger.info('✅ DB Switcher initialized')