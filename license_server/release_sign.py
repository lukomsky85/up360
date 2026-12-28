"""Подпись релизов School App ключом Ed25519.

  python release_sign.py --init            создать пару ключей (один раз)
  python release_sign.py <архив.tar.gz>    подписать архив -> <архив>.ed25519
  python release_sign.py --pub             показать открытый ключ (hex)
"""
import hashlib, os, sys
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization

BASE = os.path.dirname(os.path.abspath(__file__))
KEY  = os.environ.get('RELEASE_ED25519_KEY', os.path.join(BASE, 'instance', 'release_ed25519.key'))
PUB  = KEY[:-4] + '.pub'


def _sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            h.update(chunk)
    return h.hexdigest()


def init():
    if os.path.exists(KEY):
        sys.exit(f'Ключ уже существует: {KEY} — не перезаписываю')
    os.makedirs(os.path.dirname(KEY), exist_ok=True)
    k = Ed25519PrivateKey.generate()
    pem = k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                          serialization.NoEncryption())
    fd = os.open(KEY, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'wb') as f:
        f.write(pem)
    pub = k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()
    with open(PUB, 'w') as f:
        f.write(pub + '\n')
    print(pub)


def pub_hex():
    return open(PUB).read().strip()


def sign(path):
    with open(KEY, 'rb') as f:
        k = serialization.load_pem_private_key(f.read(), password=None)
    sha = _sha256(path)
    sig = k.sign(sha.encode()).hex()
    with open(path + '.ed25519', 'w') as f:
        f.write(sig + '\n')
    k.public_key().verify(bytes.fromhex(sig), sha.encode())   # самопроверка
    return sha, sig


def read_signature(path):
    p = path + '.ed25519'
    return open(p).read().strip() if os.path.exists(p) else ''


if __name__ == '__main__':
    a = sys.argv[1:] or ['--help']
    if a[0] == '--init':
        init()
    elif a[0] == '--pub':
        print(pub_hex())
    elif a[0].startswith('-'):
        print(__doc__)
    else:
        sha, sig = sign(a[0])
        print(f'🔏 Ed25519: {os.path.basename(a[0])} sha256={sha[:16]}… подписан')
