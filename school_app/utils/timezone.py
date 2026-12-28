"""
🏫 Учебный План — Утилиты для работы с часовыми поясами
✅ Конвертация между UTC и локальным временем
✅ Форматирование дат с учётом часового пояса
✅ Безопасная работа с datetime
"""

from datetime import datetime, timezone
from typing import Optional, Union
import pytz  # pip install pytz

# Кэш объектов timezone для производительности
_timezone_cache = {}


def get_timezone(tz_name: str) -> pytz.timezone:
    """Получает объект timezone с кэшированием"""
    if tz_name not in _timezone_cache:
        _timezone_cache[tz_name] = pytz.timezone(tz_name)
    return _timezone_cache[tz_name]


def utc_now() -> datetime:
    """Возвращает текущее время в UTC (рекомендуется для хранения в БД)"""
    return datetime.now(timezone.utc)


def to_utc(dt: Optional[datetime]) -> Optional[datetime]:
    """
    Конвертирует datetime в UTC.
    
    Args:
        dt: datetime (наивный или с часовым поясом)
    
    Returns:
        datetime в UTC или None
    """
    if dt is None:
        return None
    
    if dt.tzinfo is None:
        # Наивный datetime — считаем, что это уже UTC
        return dt.replace(tzinfo=timezone.utc)
    
    return dt.astimezone(timezone.utc)


def to_local(dt: Optional[datetime], tz_name: str) -> Optional[datetime]:
    """
    Конвертирует UTC datetime в локальный часовой пояс.
    
    Args:
        dt: datetime в UTC
        tz_name: IANA timezone name (например, 'Asia/Omsk')
    
    Returns:
        datetime в локальном часовом поясе или None
    """
    if dt is None:
        return None
    
    try:
        tz = get_timezone(tz_name)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(tz)
    except Exception:
        # При ошибке возвращаем как есть
        return dt


def format_datetime(dt: Optional[datetime], 
                   format_str: str = '%d.%m.%Y %H:%M',
                   tz_name: Optional[str] = None) -> str:
    """
    Форматирует datetime в строку.
    
    Args:
        dt: datetime для форматирования
        format_str: формат strftime
        tz_name: если указан — конвертирует в этот часовой пояс перед форматированием
    
    Returns:
        Отформатированная строка или '—' если dt is None
    """
    if dt is None:
        return '—'
    
    if tz_name:
        dt = to_local(dt, tz_name)
    
    try:
        return dt.strftime(format_str)
    except Exception:
        return str(dt)


def parse_datetime(date_str: str, 
                  format_str: str = '%d.%m.%Y %H:%M',
                  tz_name: Optional[str] = None) -> Optional[datetime]:
    """
    Парсит строку в datetime.
    
    Args:
        date_str: строка с датой
        format_str: формат для парсинга
        tz_name: если указан — добавляет этот часовой пояс к результату
    
    Returns:
        datetime или None при ошибке
    """
    if not date_str:
        return None
    
    try:
        dt = datetime.strptime(date_str, format_str)
        if tz_name:
            tz = get_timezone(tz_name)
            return tz.localize(dt)
        return dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def format_relative_time(dt: Optional[datetime], 
                        tz_name: Optional[str] = None) -> str:
    """
    Форматирует время в относительном формате ("5 минут назад", "вчера").
    
    Args:
        dt: datetime для форматирования
        tz_name: часовой пояс для конвертации
    
    Returns:
        Относительная строка времени
    """
    if dt is None:
        return '—'
    
    if tz_name:
        dt = to_local(dt, tz_name)
    
    now = datetime.now(dt.tzinfo) if dt.tzinfo else datetime.now()
    diff = now - dt
    
    if diff.total_seconds() < 60:
        return 'только что'
    elif diff.total_seconds() < 3600:
        minutes = int(diff.total_seconds() / 60)
        return f'{minutes} мин. назад'
    elif diff.total_seconds() < 86400:
        hours = int(diff.total_seconds() / 3600)
        return f'{hours} ч. назад'
    elif diff.days == 1:
        return 'вчера'
    elif diff.days < 7:
        return f'{diff.days} дн. назад'
    else:
        return format_datetime(dt, '%d.%m.%Y', tz_name=None)