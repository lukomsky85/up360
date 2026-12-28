"""
🏫 Учебный План - Расширения Flask
✅ Все расширения инициализируются здесь
✅ Импортируются в app.py и других модулях
"""

from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager
from flask_wtf import CSRFProtect
from flask_socketio import SocketIO

# ============================================================================
# ИНИЦИАЛИЗАЦИЯ РАСШИРЕНИЙ
# ============================================================================

# ✅ База данных
db = SQLAlchemy()

# ✅ Аутентификация
login_manager = LoginManager()
login_manager.login_view = 'auth.login'
login_manager.login_message = 'Пожалуйста, войдите для доступа к этой странице'
login_manager.login_message_category = 'warning'

# ✅ CSRF защита
csrf = CSRFProtect()

# ✅ WebSocket (опционально, для real-time функций)
socketio = SocketIO()

# ============================================================================
# ФУНКЦИИ ИНИЦИАЛИЗАЦИИ
# ============================================================================

def init_extensions(app):
    """
    Инициализация всех расширений Flask
    
    :param app: Flask приложение
    """
    db.init_app(app)
    login_manager.init_app(app)
    csrf.init_app(app)
    # socketio.init_app(app)  # Раскомментировать если нужен WebSocket
    
    # Настройка login_manager
    login_manager.session_protection = 'strong'
    login_manager.remember_cookie_options = {
        'secure': True,
        'httponly': True,
        'max_age': 30 * 24 * 60 * 60  # 30 дней
    }