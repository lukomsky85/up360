import logging
import sys
import json
import os
from datetime import datetime, timezone


class JsonFormatter(logging.Formatter):
    def __init__(self, app="license-server"):
        super().__init__()
        self.app = app

    def format(self, record):
        log = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname.lower(),
            "logger": record.name,
            "app": self.app,
            "message": record.getMessage(),
        }
        skip = {"name","msg","args","levelname","levelno","pathname","filename",
                "module","exc_info","exc_text","stack_info","lineno","funcName",
                "created","msecs","relativeCreated","thread","threadName",
                "processName","process","message","taskName"}
        for key, val in record.__dict__.items():
            if key not in skip and not key.startswith("_"):
                try:
                    json.dumps(val)
                    log[key] = val
                except (TypeError, ValueError):
                    log[key] = str(val)
        if record.exc_info:
            log["exception"] = self.formatException(record.exc_info)
        return json.dumps(log, ensure_ascii=False)


LOG_FILE = os.environ.get('LOG_FILE', '/var/log/license-server.json.log')


def setup_logging(level=logging.INFO):
    formatter = JsonFormatter()
    root = logging.getLogger()
    root.setLevel(level)

    # Добавляем file handler только если его ещё нет
    has_file = any(
        isinstance(h, logging.FileHandler) and getattr(h, 'baseFilename', '') == LOG_FILE
        for h in root.handlers
    )
    if not has_file:
        try:
            file_handler = logging.FileHandler(LOG_FILE)
        except OSError:
            # Локальный запуск без root: не падаем из-за недоступного /var/log.
            fallback = os.path.join(os.path.dirname(__file__), 'logs', 'license-server.json.log')
            os.makedirs(os.path.dirname(fallback), exist_ok=True)
            file_handler = logging.FileHandler(fallback)
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)

    # stdout handler — обновляем форматтер у существующих или добавляем новый
    has_stdout = any(
        isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler)
        for h in root.handlers
    )
    if not has_stdout:
        stdout_handler = logging.StreamHandler(sys.stdout)
        stdout_handler.setFormatter(formatter)
        root.addHandler(stdout_handler)
    else:
        for h in root.handlers:
            if isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler):
                h.setFormatter(formatter)


class CategoryLogger:
    def __init__(self, category: str):
        self._category = category

    def _get_logger(self):
        return logging.getLogger(f"ls.{self._category}")

    def _extra(self, **kwargs):
        kwargs["category"] = self._category
        return {"extra": kwargs}

    def info(self, event: str, **kwargs):
        self._get_logger().info(event, **self._extra(**kwargs))

    def warning(self, event: str, **kwargs):
        self._get_logger().warning(event, **self._extra(**kwargs))

    def error(self, event: str, **kwargs):
        self._get_logger().error(event, **self._extra(**kwargs))

    def debug(self, event: str, **kwargs):
        self._get_logger().debug(event, **self._extra(**kwargs))


auth_log     = CategoryLogger("auth")
feedback_log = CategoryLogger("feedback")
license_log  = CategoryLogger("license")
webhook_log  = CategoryLogger("webhook")
api_log      = CategoryLogger("api")
security_log = CategoryLogger("security")
mailing_log  = CategoryLogger("mailing")
