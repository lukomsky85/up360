"""Проверка вложений к обращениям (школьное приложение): формат, размер и содержимое файла."""
import os

ALLOWED_EXT = {'png', 'jpg', 'jpeg', 'gif', 'webp', 'pdf', 'doc', 'docx', 'xls', 'xlsx', 'txt', 'log', 'zip'}
MAX_SIZE = 10 * 1024 * 1024          # 10 МБ
MAX_FILES = 5                         # файлов за одно сообщение
MAX_MESSAGE_LEN = 5000                # символов в сообщении

_OLE = b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1'
_SIGNATURES = {
    'png': (b'\x89PNG\r\n\x1a\n',), 'jpg': (b'\xff\xd8\xff',), 'jpeg': (b'\xff\xd8\xff',),
    'gif': (b'GIF87a', b'GIF89a'), 'pdf': (b'%PDF-',),
    'zip': (b'PK\x03\x04', b'PK\x05\x06'), 'docx': (b'PK\x03\x04',), 'xlsx': (b'PK\x03\x04',),
    'doc': (_OLE,), 'xls': (_OLE,),
}


def content_ok(ext, head):
    """Содержимое файла должно соответствовать расширению (по сигнатуре)."""
    if ext == 'webp':
        return head[:4] == b'RIFF' and head[8:12] == b'WEBP'
    if ext == 'pdf':
        return b'%PDF-' in head[:1024]
    if ext in ('txt', 'log'):
        return b'\x00' not in head
    sigs = _SIGNATURES.get(ext)
    return bool(sigs) and any(head.startswith(s) for s in sigs)


def clean_name(name):
    """Исходное имя без пути и управляющих символов (кириллица сохраняется)."""
    name = (name or '').replace('\\', '/').rsplit('/', 1)[-1]
    name = ''.join(ch for ch in name if ch.isprintable()).strip()
    stem, dot, ext = name.rpartition('.')
    if len(name) > 120:
        name = (stem[:100] + dot + ext) if dot else name[:120]
    return name


def check_upload(file_obj):
    """Возвращает (имя, расширение, размер, причина_отказа). Причина None — файл годен."""
    name = clean_name(file_obj.filename)
    ext = name.rsplit('.', 1)[-1].lower() if '.' in name else ''
    if not name:
        return name, ext, 0, 'недопустимое имя файла'
    if ext not in ALLOWED_EXT:
        return name, ext, 0, 'формат не поддерживается'
    file_obj.seek(0, 2)
    size = file_obj.tell()
    file_obj.seek(0)
    if size == 0:
        return name, ext, size, 'пустой файл'
    if size > MAX_SIZE:
        return name, ext, size, 'больше 10 МБ'
    head = file_obj.read(8192)
    file_obj.seek(0)
    if not content_ok(ext, head):
        return name, ext, size, f'содержимое не соответствует формату .{ext}'
    return name, ext, size, None
