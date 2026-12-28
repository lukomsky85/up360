"""Журнал писем сервера лицензий: всё, что уходит через SMTP, — кому, тема, когда, отправлено ли.

Перехватывается smtplib.SMTP.sendmail (через него идут и send_message, и SMTP_SSL), поэтому в журнал попадают письма
из любого места кода: регистрация, данные для входа, уведомления оператору — и письма инстансов через почтовый мост
(/api/v1/notify/send-email) с указанием лицензии. Текст писем не хранится — только адреса и тема.
Журнал — отдельная база instance/mail_log.db рядом с кодом, записи старше KEEP_DAYS удаляются."""
import email
import email.header
import email.policy
import os
import random
import sqlite3
import smtplib
import threading
from datetime import datetime, timedelta, timezone

KEEP_DAYS = 180
DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'instance', 'mail_log.db')
_lock = threading.Lock()
_installed = False


def _conn():
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    c = sqlite3.connect(DB, timeout=10)
    c.execute('CREATE TABLE IF NOT EXISTS mail_log (id INTEGER PRIMARY KEY, ts TEXT NOT NULL, kind TEXT, lic_id INTEGER, '
              'customer TEXT, path TEXT, sender TEXT, rcpt TEXT, subject TEXT, size INTEGER, ok INTEGER, error TEXT, source TEXT)')
    c.execute('CREATE INDEX IF NOT EXISTS ix_mail_log_ts ON mail_log (ts)')
    return c


def _subject(raw):
    try:
        if isinstance(raw, str):
            raw = raw.encode('utf-8', 'replace')
        m = email.message_from_bytes(raw[:65536], policy=email.policy.default)
        return str(m.get('Subject') or '')[:300]
    except Exception:
        try:
            m = email.message_from_bytes(raw[:65536])
            return str(email.header.make_header(email.header.decode_header(m.get('Subject') or '')))[:300]
        except Exception:
            return ''


def _context():
    """Откуда письмо: почтовый мост инстанса (лицензия) или сам сервер (адрес страницы)."""
    try:
        from flask import has_request_context, request
        if not has_request_context():
            return 'server', None, None, 'фоновая задача'
        lic = getattr(request, 'license', None)
        if lic is not None and 'send-email' in request.path:
            return 'relay', getattr(lic, 'id', None), getattr(lic, 'customer', None), request.path
        return 'server', None, None, request.path
    except Exception:
        return 'server', None, None, None


def record(rcpt, subject, ok, error=None, sender=None, size=None, ts=None, kind=None, lic_id=None, customer=None, path=None,
           source='smtp'):
    if kind is None:
        kind, lic_id, customer, path = _context()
    rcpt = ', '.join(rcpt) if isinstance(rcpt, (list, tuple, set)) else str(rcpt or '')
    ts = ts or datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
    with _lock:
        c = _conn()
        try:
            c.execute('INSERT INTO mail_log (ts, kind, lic_id, customer, path, sender, rcpt, subject, size, ok, error, source) '
                      'VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                      (ts, kind, lic_id, customer, path, sender, rcpt[:500], (subject or '')[:300], size, 1 if ok else 0,
                       (error or '')[:300] or None, source))
            if random.random() < 0.02:
                c.execute('DELETE FROM mail_log WHERE ts < ?',
                          ((datetime.now(timezone.utc) - timedelta(days=KEEP_DAYS)).strftime('%Y-%m-%d %H:%M:%S'),))
            c.commit()
        finally:
            c.close()


def install():
    """Подключить журнал к smtplib (один раз на процесс)."""
    global _installed
    if _installed:
        return
    orig = smtplib.SMTP.sendmail

    def sendmail(self, from_addr, to_addrs, msg, *a, **kw):
        subj = _subject(msg)
        size = len(msg) if isinstance(msg, (bytes, str)) else None
        try:
            res = orig(self, from_addr, to_addrs, msg, *a, **kw)
        except Exception as e:
            try:
                record(to_addrs, subj, False, f'{type(e).__name__}: {e}', from_addr, size)
            except Exception:
                pass
            raise
        try:
            bad = ', '.join(res.keys()) if isinstance(res, dict) and res else None
            record(to_addrs, subj, not bad, f'отклонены адреса: {bad}' if bad else None, from_addr, size)
        except Exception:
            pass
        return res

    smtplib.SMTP.sendmail = sendmail
    _installed = True


def query(q='', kind='', only_clients=False, client_emails=None, days=30, limit=500):
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime('%Y-%m-%d %H:%M:%S')
    where, args = ['ts >= ?'], [since]
    if kind in ('server', 'relay'):
        where.append('kind = ?'); args.append(kind)
    if kind == 'failed':
        where.append('ok = 0')
    rows = []
    c = _conn()
    try:
        c.row_factory = sqlite3.Row
        for r in c.execute(f'SELECT * FROM mail_log WHERE {" AND ".join(where)} ORDER BY ts DESC, id DESC LIMIT 5000', args):
            rows.append(dict(r))
    finally:
        c.close()
    ql = (q or '').strip().lower()
    ce = {e.lower() for e in (client_emails or {})}
    out = []
    for r in rows:
        rc = [x.strip().lower() for x in (r['rcpt'] or '').split(',') if x.strip()]
        if only_clients and not (set(rc) & ce):
            continue
        if ql and ql not in ' '.join([(r['rcpt'] or ''), (r['subject'] or ''), (r['customer'] or '')]).lower() \
                and not any(ql in (client_emails or {}).get(x, '').lower() for x in rc):
            continue
        out.append(r)
        if len(out) >= limit:
            break
    return out


def stats():
    day = (datetime.now(timezone.utc) - timedelta(days=1)).strftime('%Y-%m-%d %H:%M:%S')
    c = _conn()
    try:
        tot, bad = c.execute('SELECT COUNT(*), COALESCE(SUM(ok = 0), 0) FROM mail_log WHERE ts >= ?', (day,)).fetchone()
        relay = c.execute("SELECT COUNT(*) FROM mail_log WHERE ts >= ? AND kind = 'relay'", (day,)).fetchone()[0]
        first = c.execute('SELECT MIN(ts) FROM mail_log').fetchone()[0]
    finally:
        c.close()
    return {'day': tot, 'day_failed': bad, 'day_relay': relay, 'since': first}
