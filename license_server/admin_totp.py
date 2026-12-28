"""Второй фактор для входа в админку сервера лицензий: одноразовые коды из приложения (TOTP, RFC 6238).

Подходят Яндекс Ключ, Google Authenticator, Microsoft Authenticator, 1Password, Bitwarden и любое приложение с TOTP.
Секрет хранится в server_settings, зашифрованный ключом приложения (SECRET_KEY): копия базы без ключа его не выдаст.
Резервные коды — 8 одноразовых, хранятся только хеши. Только стандартная библиотека Python."""
import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
import time

STEP = 30
DIGITS = 6
WINDOW = 1            # ±30 секунд на расхождение часов
ISSUER = 'up-360 License Server'
CAT = 'security_totp'


def _k(kind, user):
    return f'totp_{kind}:{user}'[:100]


def _mask(user, secret_key, n):
    out, i = b'', 0
    while len(out) < n:
        out += hmac.new(secret_key.encode() if isinstance(secret_key, str) else secret_key,
                        f'totp:{user}:{i}'.encode(), hashlib.sha256).digest()
        i += 1
    return out[:n]


def _enc(raw, user, secret_key):
    return bytes(a ^ b for a, b in zip(raw, _mask(user, secret_key, len(raw)))).hex()


def _dec(hexed, user, secret_key):
    raw = bytes.fromhex(hexed)
    return bytes(a ^ b for a, b in zip(raw, _mask(user, secret_key, len(raw))))


def new_secret():
    return secrets.token_bytes(20)


def b32(raw):
    return base64.b32encode(raw).decode().rstrip('=')


def code_at(raw, step):
    h = hmac.new(raw, struct.pack('>Q', step), hashlib.sha1).digest()
    o = h[-1] & 0x0F
    return str((struct.unpack('>I', h[o:o + 4])[0] & 0x7FFFFFFF) % 10 ** DIGITS).zfill(DIGITS)


def match(raw, code, now=None):
    """→ шаг времени, на котором код верен, или None."""
    code = ''.join(ch for ch in (code or '') if ch.isdigit())
    if len(code) != DIGITS:
        return None
    t = int((now or time.time()) // STEP)
    for d in range(-WINDOW, WINDOW + 1):
        if hmac.compare_digest(code_at(raw, t + d), code):
            return t + d
    return None


def uri(raw, user):
    from urllib.parse import quote
    return (f'otpauth://totp/{quote(ISSUER)}:{quote(user)}?secret={b32(raw)}&issuer={quote(ISSUER)}'
            f'&algorithm=SHA1&digits={DIGITS}&period={STEP}')


def qr_svg(text):
    """QR в SVG, если установлен пакет qrcode; иначе None (тогда ключ вводится вручную)."""
    try:
        import io
        import qrcode
        import qrcode.image.svg
        img = qrcode.make(text, image_factory=qrcode.image.svg.SvgPathImage, box_size=9, border=2)
        buf = io.BytesIO()
        img.save(buf)
        return buf.getvalue().decode()
    except Exception:
        return None


# ── хранение (ServerSetting передаётся снаружи, чтобы модуль не зависел от приложения) ──

def enabled(S, user):
    return bool(S.get(_k('secret', user), ''))


def get_raw(S, user, secret_key):
    v = S.get(_k('secret', user), '')
    return _dec(v, user, secret_key) if v else None


def enable(S, user, raw, secret_key, used_step=0):
    """Включить и выдать 8 резервных кодов (показываются один раз). used_step — шаг кода, которым подтвердили настройку."""
    codes = ['-'.join([secrets.token_hex(3), secrets.token_hex(3)]) for _ in range(8)]
    S.set(_k('secret', user), _enc(raw, user, secret_key), CAT)
    S.set(_k('backup', user), json.dumps([hashlib.sha256(c.encode()).hexdigest() for c in codes]), CAT)
    S.set(_k('last', user), str(int(used_step or 0)), CAT)
    return codes


def disable(S, user):
    for kind in ('secret', 'backup', 'last'):
        S.set(_k(kind, user), '', CAT)


def backup_left(S, user):
    try:
        return len(json.loads(S.get(_k('backup', user), '[]') or '[]'))
    except ValueError:
        return 0


def verify(S, user, code, secret_key):
    """Код из приложения (каждый — один раз) или резервный код. → 'totp' | 'backup' | None."""
    raw = get_raw(S, user, secret_key)
    if not raw:
        return None
    step = match(raw, code)
    if step is not None:
        try:
            last = int(S.get(_k('last', user), '0') or 0)
        except ValueError:
            last = 0
        if step <= last:
            return None                    # этот код уже использован
        S.set(_k('last', user), str(step), CAT)
        return 'totp'
    c = (code or '').strip().lower()
    if len(c) == 13 and c[6] == '-':
        try:
            hashes = json.loads(S.get(_k('backup', user), '[]') or '[]')
        except ValueError:
            hashes = []
        h = hashlib.sha256(c.encode()).hexdigest()
        if h in hashes:
            hashes.remove(h)
            S.set(_k('backup', user), json.dumps(hashes), CAT)
            return 'backup'
    return None


def required(S):
    return S.get('totp_required_all', '') == '1'
