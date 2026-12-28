#!/usr/bin/env python3
"""Быстрая проверка дерева перед коммитом: приватные файлы и типичные секреты."""
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
errors = []
checked = 0

for path in ROOT.rglob('*'):
    if '.git' in path.parts or path.is_dir():
        continue
    rel = path.relative_to(ROOT)
    name = path.name
    if name == '.env' or name in {'.encryption_key', '.secret_key', '.instance_id'}:
        errors.append(f'{rel}: приватный файл не должен попадать в Git')
    if path.suffix.lower() in {'.db', '.sqlite', '.sqlite3', '.pem', '.key', '.p12', '.pfx'}:
        errors.append(f'{rel}: база или ключ не должен попадать в Git')
    if name.endswith(('.tar.gz', '.tgz', '.sig', '.ed25519')):
        errors.append(f'{rel}: релизы и подписи храните вне рабочего дерева')
    if any(part == '__pycache__' for part in rel.parts) or path.suffix == '.pyc':
        errors.append(f'{rel}: временный Python-файл')

    if path.stat().st_size > 2_000_000 or path.suffix.lower() in {
        '.png', '.jpg', '.jpeg', '.gif', '.ico', '.woff', '.woff2', '.zip'
    }:
        continue
    try:
        text = path.read_text(encoding='utf-8')
    except (UnicodeDecodeError, OSError):
        continue
    checked += 1
    patterns = {
        'закрытый ключ': r'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----',
        'AWS access key': r'\b(?:AKIA|ASIA)[A-Z0-9]{16}\b',
        'GitHub token': r'\b(?:ghp|github_pat)_[A-Za-z0-9_]{20,}\b',
        'Telegram token': r'\b\d{6,12}:[A-Za-z0-9_-]{30,}\b',
    }
    for label, pattern in patterns.items():
        for match in re.finditer(pattern, text):
            line = text.count('\n', 0, match.start()) + 1
            errors.append(f'{rel}:{line}: похоже на {label}')
    if rel.as_posix() == 'deploy/alertmanager/alertmanager.yml':
        match = re.search(r"^\s*smtp_auth_password:\s*['\"]([^'\"]+)", text, re.M)
        if match and match.group(1) != 'CHANGE_ME':
            errors.append(f'{rel}: SMTP-пароль должен быть заглушкой CHANGE_ME')

if errors:
    print('Проверка не пройдена:', file=sys.stderr)
    for error in errors:
        print(f'- {error}', file=sys.stderr)
    sys.exit(1)

print(f'Проверка репозитория пройдена: проверено текстовых файлов: {checked}')
