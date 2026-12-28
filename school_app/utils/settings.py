"""
⚙️ utils/settings.py — Работа с настройками системы
✅ Типизация, кэширование, валидация
"""
from flask import current_app
from models import SystemSetting
from extensions import db  # или ваш путь к db
from functools import lru_cache
import time


class SettingsManager:
    """Менеджер системных настроек с кэшированием"""
    
    _cache = {}
    _cache_ttl = 60  # секунд
    
    @classmethod
    def get(cls, key, default=None, typed=True):
        """
        Получение настройки с автоматической типизацией
        
        Args:
            key: Ключ настройки
            default: Значение по умолчанию
            typed: Конвертировать в правильный тип (int/float/bool)
        """
        # Проверка кэша с учетом TTL
        cache_key = f'{key}:{typed}'
        if cache_key in cls._cache:
            value, timestamp = cls._cache[cache_key]
            if timestamp is None or time.time() - timestamp < cls._cache_ttl:
                return value
            # Если TTL истек, удаляем из кэша
            del cls._cache[cache_key]
        
        # Загрузка из БД
        try:
            setting = SystemSetting.query.filter_by(key=key).first()
            if setting:
                value = setting.value
                if typed and setting.value_type != 'string':
                    if setting.value_type == 'int':
                        value = int(value)
                    elif setting.value_type == 'float':
                        value = float(value)
                    elif setting.value_type == 'bool':
                        # Безопасная конвертация bool
                        if value is None:
                            value = False
                        else:
                            value = str(value).lower() in ('true', '1', 'yes', 'on', 'да')
            else:
                value = default
                
            # Кэширование
            cls._cache[cache_key] = (value, time.time())
            return value
            
        except Exception as e:
            # Безопасное логирование
            try:
                current_app.logger.debug(f'Failed to load setting {key}: {e}')
            except RuntimeError:
                # Вне контекста приложения
                print(f'Failed to load setting {key}: {e}')
            return default
    
    @classmethod
    def set(cls, key, value, category='general', description=None, user_id=None):
        """
        Сохранение настройки
        
        Returns:
            bool: Успех операции
        """
        try:
            # Определение типа
            if isinstance(value, bool):
                value_type = 'bool'
                value = str(value).lower()
            elif isinstance(value, int):
                value_type = 'int'
                value = str(value)
            elif isinstance(value, float):
                value_type = 'float'
                value = str(value)
            else:
                value_type = 'string'
                value = str(value) if value is not None else None
            
            setting = SystemSetting.query.filter_by(key=key).first()
            
            if setting:
                if setting.value != value:
                    setting.value = value
                    setting.value_type = value_type
                    setting.updated_by = user_id
            else:
                setting = SystemSetting(
                    key=key,
                    value=value,
                    value_type=value_type,
                    category=category,
                    description=description,
                    created_by=user_id
                )
                db.session.add(setting)
            
            db.session.commit()
            
            # Очистка кэша
            cls._cache.pop(f'{key}:True', None)
            cls._cache.pop(f'{key}:False', None)
            
            return True
            
        except Exception as e:
            db.session.rollback()
            try:
                current_app.logger.error(f'Failed to save setting {key}: {e}')
            except RuntimeError:
                print(f'Failed to save setting {key}: {e}')
            return False
    
    @classmethod
    def clear_cache(cls, key=None):
        """Очистка кэша"""
        if key:
            cls._cache.pop(f'{key}:True', None)
            cls._cache.pop(f'{key}:False', None)
        else:
            cls._cache.clear()


# Удобные функции-обёртки
def get_setting(key, default=None, typed=True):
    """Получить настройку (удобная функция)"""
    return SettingsManager.get(key, default, typed)

def set_setting(key, value, **kwargs):
    """Сохранить настройку (удобная функция)"""
    return SettingsManager.set(key, value, **kwargs)