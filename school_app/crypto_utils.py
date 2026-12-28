"""
Шифрование чувствительных данных (текст сообщений переписки) at-rest в БД.
Использует Fernet (симметричное AES-128-CBC + HMAC) из cryptography.
Ключ хранится в instance/.encryption_key, генерируется один раз при первом
обращении и переиспользуется при последующих запусках.
"""
import os
import sys
import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

INSTANCE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'instance')


def _get_or_create_encryption_key():
    env_key = os.environ.get('MESSAGE_ENCRYPTION_KEY')
    if env_key:
        try:
            Fernet(env_key.encode())
            return env_key.encode()
        except Exception:
            derived = hashlib.sha256(env_key.encode()).digest()
            return base64.urlsafe_b64encode(derived)

    key_file = os.path.join(INSTANCE_DIR, '.encryption_key')
    if os.path.exists(key_file):
        try:
            with open(key_file, 'rb') as f:
                key = f.read().strip()
                if key:
                    return key
        except Exception as e:
            print(f"[CRYPTO] Warning: could not read encryption key file: {e}", file=sys.stderr)

    new_key = Fernet.generate_key()
    try:
        os.makedirs(INSTANCE_DIR, exist_ok=True)
        with open(key_file, 'wb') as f:
            f.write(new_key)
        try:
            os.chmod(key_file, 0o600)
        except Exception:
            pass
        print(f"[CRYPTO] Encryption key generated and saved to {key_file}", file=sys.stderr)
    except Exception as e:
        print(f"[CRYPTO] ⚠️ Warning: could not save encryption key: {e}", file=sys.stderr)
    return new_key


_fernet = None


def _get_fernet():
    global _fernet
    if _fernet is None:
        _fernet = Fernet(_get_or_create_encryption_key())
    return _fernet


ENC_PREFIX = 'enc1:'


def encrypt_text(plaintext: str) -> str:
    if plaintext is None:
        return plaintext
    token = _get_fernet().encrypt(plaintext.encode('utf-8'))
    return ENC_PREFIX + token.decode('ascii')


def decrypt_text(stored: str) -> str:
    if stored is None:
        return stored
    if not stored.startswith(ENC_PREFIX):
        return stored
    token = stored[len(ENC_PREFIX):].encode('ascii')
    try:
        return _get_fernet().decrypt(token).decode('utf-8')
    except InvalidToken:
        return '[Не удалось расшифровать сообщение]'


def _compute_body_hash(text: str) -> str:
    """SHA-256 от нормализованного открытого текста сообщения.
    Нужен для поиска дублей: зашифрованный текст каждый раз разный, поэтому сравнивать приходится хэш."""
    import hashlib
    norm = ' '.join((text or '').split())
    return hashlib.sha256(norm.encode('utf-8')).hexdigest()
