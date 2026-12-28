"""License Server — расширения Flask."""
import os

from flask_sqlalchemy import SQLAlchemy
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address

db      = SQLAlchemy()
limiter = Limiter(
    key_func=get_remote_address,
    storage_uri=os.environ.get("REDIS_URL", "redis://127.0.0.1:6379/0"),
    # Короткие таймауты: недоступный Redis не должен подвешивать запросы на десятки секунд
    storage_options={"socket_connect_timeout": 2, "socket_timeout": 2},
    strategy="fixed-window",
    # Redis упал — сервис продолжает работать, лимиты считаются в памяти воркера
    # (грубее, чем общий счётчик, но без ошибок 500), и сам возвращается на Redis, когда тот поднимется
    in_memory_fallback_enabled=True,
    swallow_errors=True,
)
