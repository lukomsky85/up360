"""Серверы филиалов (3.7.23): Flask-часть синхронизации — роли узла, ключи подключения, обмен по HTTPS,
запрет правки чужих данных, фоновая синхронизация на сервере филиала. Ядро — utils/sync_core.py."""
import fcntl
import hashlib
import json
import os
import secrets
import shutil
import tempfile
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

from utils import sync_core as SC

PEERS_DDL = ('CREATE TABLE IF NOT EXISTS sync_peers (branch_id INTEGER PRIMARY KEY, key_hash TEXT NOT NULL, '
             "status TEXT NOT NULL DEFAULT 'issued', created TEXT, last_seen TEXT, pulled INTEGER DEFAULT 0, "
             'pushed_total INTEGER DEFAULT 0, version TEXT, address TEXT, last_error TEXT)')
SYNC_EVERY = timedelta(minutes=2)
CACHE_TTL = timedelta(seconds=20)
CHUNK = 2000
TIMEOUT = 60


class SyncReadOnly(Exception):
    pass


class SyncError(Exception):
    pass


# ── База ─────────────────────────────────────────────────────────────────────

def raw():
    """sqlite3-соединение из пула приложения (закрыть — .close())."""
    from extensions import db
    rc = db.engine.raw_connection()
    c = getattr(rc, 'driver_connection', None) or rc.connection
    c.execute('PRAGMA busy_timeout=15000')
    return rc, c


def app_version():
    try:
        from version import VERSION
        return VERSION
    except Exception:
        return ''


def state():
    """Роль этого сервера: {'role': None|'head'|'branch', 'node', 'branch_id', 'head_url', ...}"""
    rc, c = raw()
    try:
        if not SC.is_installed(c):
            out = {'role': None}
        else:
            out = {k: SC.get(c, k) for k in ('node', 'role', 'branch_id', 'head_url', 'pulled', 'pushed', 'last_ok',
                                             'last_try', 'last_error', 'last_stats')}
            if not out.get('role'):
                out['role'] = 'head' if out.get('node') == SC.HEAD else 'branch'
            out['log_size'] = c.execute('SELECT COUNT(*) FROM sync_log').fetchone()[0]
            out['unsent'] = c.execute('SELECT COUNT(DISTINCT tbl || ":" || local_id) FROM sync_log WHERE origin=? AND seq>?',
                                      (out.get('node'), int(out.get('pushed') or 0))).fetchone()[0]
            out['errors'] = c.execute('SELECT COUNT(*) FROM sync_errors').fetchone()[0]
        return out
    finally:
        rc.close()


def _cached(app):
    """(узел, удалённые филиалы) — для проверки при сохранении; обновляется раз в 20 секунд."""
    now = datetime.now()
    ent = getattr(app, '_sync_cache', None)
    if ent and ent[0] > now:
        return ent[1]
    val = (None, frozenset())
    try:
        rc, c = raw()
        try:
            if SC.is_installed(c):
                node = SC.get(c, 'node')
                remote = frozenset()
                if node == SC.HEAD and 'sync_peers' in SC.tables(c):
                    remote = frozenset(SC.node_of_branch(r[0]) for r in
                                       c.execute("SELECT branch_id FROM sync_peers WHERE status='active'"))
                val = (node, remote)
        finally:
            rc.close()
    except Exception:
        pass
    app._sync_cache = (now + CACHE_TTL, val)
    return val


def forget_cache(app):
    app._sync_cache = None


# ── Головная: ключи и серверы филиалов ────────────────────────────────────────

def _hash(key):
    return hashlib.sha256(key.encode()).hexdigest()


def ensure_head(c):
    if not SC.is_installed(c):
        SC.install(c, SC.HEAD)
        SC.put(c, 'role', 'head')
    elif SC.get(c, 'node') != SC.HEAD:
        raise SyncError('этот сервер подключён как филиал — выдавать ключи может только головная')
    c.execute(PEERS_DDL)
    c.commit()


def issue_key(branch_id):
    """Новый ключ подключения филиала (старый перестаёт действовать). Возвращает ключ — показать один раз."""
    rc, c = raw()
    try:
        ensure_head(c)
        key = f'{int(branch_id)}.{secrets.token_urlsafe(24)}'
        prev = c.execute('SELECT status FROM sync_peers WHERE branch_id=?', (branch_id,)).fetchone()
        status = prev[0] if prev and prev[0] == 'active' else 'issued'
        c.execute('INSERT INTO sync_peers(branch_id, key_hash, status, created) VALUES (?, ?, ?, ?) '
                  'ON CONFLICT(branch_id) DO UPDATE SET key_hash=excluded.key_hash, created=excluded.created, '
                  'status=?, last_error=NULL', (branch_id, _hash(key), status, SC.now_iso(), status))
        c.commit()
        return key
    finally:
        rc.close()


def revoke(branch_id):
    """Отключить сервер филиала: ключ недействителен, данные филиала снова правятся в головной."""
    rc, c = raw()
    try:
        if 'sync_peers' in SC.tables(c):
            c.execute("UPDATE sync_peers SET status='revoked', key_hash='-' WHERE branch_id=?", (branch_id,))
            c.commit()
    finally:
        rc.close()


def peers():
    rc, c = raw()
    try:
        if 'sync_peers' not in SC.tables(c):
            return {}
        top = SC.last_seq(c) if SC.is_installed(c) else 0
        out = {}
        for r in c.execute('SELECT branch_id, status, created, last_seen, pulled, pushed_total, version, address, last_error '
                           'FROM sync_peers'):
            d = dict(zip(('branch_id', 'status', 'created', 'last_seen', 'pulled', 'pushed_total', 'version', 'address',
                          'last_error'), r))
            d['behind'] = max(top - (d['pulled'] or 0), 0)
            out[d['branch_id']] = d
        return out
    finally:
        rc.close()


def auth_peer(c, header_key):
    """Проверка ключа из запроса филиала → branch_id или исключение."""
    if not header_key or '.' not in header_key:
        raise SyncError('нет ключа')
    bid = header_key.split('.', 1)[0]
    if not bid.isdigit() or 'sync_peers' not in SC.tables(c):
        raise SyncError('ключ не подходит')
    r = c.execute('SELECT key_hash, status FROM sync_peers WHERE branch_id=?', (int(bid),)).fetchone()
    if not r or r[1] == 'revoked' or not secrets.compare_digest(r[0], _hash(header_key)):
        raise SyncError('ключ не подходит или отозван')
    return int(bid)


def head_snapshot(bid, address):
    """Готовит файл базы для сервера филиала. → (путь, seq)."""
    from utils import backups as BK
    live = BK.db_path()
    rc, c = raw()
    try:
        seq = SC.last_seq(c)
    finally:
        rc.close()
    d = Path(tempfile.mkdtemp(prefix='sync_snap_', dir=str(BK.backup_dir())))
    out = d / f'branch_{bid}.db'
    removed = SC.make_snapshot(str(live), str(out), bid, seq)
    rc, c = raw()
    try:
        c.execute("UPDATE sync_peers SET status='active', last_seen=?, pulled=?, address=?, version=? WHERE branch_id=?",
                  (SC.now_iso(), seq, address, app_version(), bid))
        c.commit()
    finally:
        rc.close()
    return out, seq, removed


def head_pull(bid, after, address):
    rc, c = raw()
    try:
        changes, top, _ = SC.export(c, after, SC.node_of_branch(bid), SC.HEAD, limit=CHUNK)
        c.execute('UPDATE sync_peers SET last_seen=?, pulled=MAX(COALESCE(pulled,0), ?), address=? WHERE branch_id=?',
                  (SC.now_iso(), after, address, bid))
        mins = c.execute("SELECT MIN(COALESCE(pulled,0)) FROM sync_peers WHERE status='active'").fetchone()[0]
        if mins:
            SC.prune_log(c, mins)
        c.commit()
        return {'changes': changes, 'top': top, 'more': top > after and len(changes) > 0 or top > after}
    finally:
        rc.close()


def head_push(bid, changes, address):
    rc, c = raw()
    try:
        st = SC.apply(c, changes, SC.node_of_branch(bid), SC.HEAD)
        c.execute('UPDATE sync_peers SET last_seen=?, pushed_total=COALESCE(pushed_total,0)+?, address=? WHERE branch_id=?',
                  (SC.now_iso(), st['applied'] + st['deleted'], address, bid))
        c.commit()
        return {'applied': st['applied'], 'deleted': st['deleted'], 'rejected': st['rejected'], 'deferred': len(st['deferred'])}
    except Exception:
        c.rollback()
        raise
    finally:
        rc.close()


# ── Сервер филиала: подключение и обмен ───────────────────────────────────────

def _req(url, key, method='GET', payload=None, raw_out=None):
    data = json.dumps(payload, ensure_ascii=False).encode() if payload is not None else None
    rq = urllib.request.Request(url, data=data, method=method, headers={
        'X-Sync-Key': key, 'X-Sync-Version': app_version(), 'Content-Type': 'application/json',
        'User-Agent': 'up360-branch-sync'})
    try:
        with urllib.request.urlopen(rq, timeout=TIMEOUT) as r:
            if raw_out:
                with open(raw_out, 'wb') as f:
                    shutil.copyfileobj(r, f)
                return dict(r.headers)
            return json.loads(r.read().decode() or '{}')
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode()).get('error') or str(e)
        except Exception:
            msg = f'ошибка {e.code}'
        raise SyncError(msg)
    except urllib.error.URLError as e:
        raise SyncError(f'головная недоступна ({getattr(e, "reason", e)})')


def norm_url(u):
    u = (u or '').strip().rstrip('/')
    if u and not u.startswith(('http://', 'https://')):
        u = 'https://' + u
    return u


def connect(head_url, key, http=None):
    """Подключение сервера филиала: проверка, загрузка базы филиала из головной, замена своей базы.
    http — для проверок: функция (url, key, method, payload, raw_out) вместо сети."""
    from utils import backups as BK
    http = http or _req
    head_url = norm_url(head_url)
    hello = http(head_url + '/sync/api/hello', key, 'POST', {'version': app_version()})
    if hello.get('version') != app_version():
        raise SyncError(f'версии различаются: головная {hello.get("version")}, этот сервер {app_version()} — обновите до одной версии')
    d = BK.backup_dir()
    tmp = Path(tempfile.mkdtemp(prefix='sync_in_', dir=str(d)))
    try:
        f = tmp / 'branch.db'
        http(head_url + '/sync/api/snapshot', key, 'POST', {}, f)
        ok, why = BK.check_file(f)
        if not ok:
            raise SyncError(f'головная прислала неверный файл: {why}')
        import sqlite3
        cc = sqlite3.connect(str(f))
        try:
            node = SC.get(cc, 'node')
            SC.put(cc, 'head_url', head_url)
            SC.put(cc, 'key', key)
            SC.put(cc, 'branch_name', hello.get('branch_name') or '')
            SC.put(cc, 'last_ok', SC.now_iso())
            cc.commit()
        finally:
            cc.close()
        name = BK.make_backup('school_pre_sync_')
        from extensions import db
        db.session.remove()
        db.engine.dispose()
        BK.sqlite_copy(f, BK.db_path())
        db.engine.dispose()
        return {'node': node, 'branch_name': hello.get('branch_name') or '', 'backup': name.name}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def sync_once(http=None):
    """Один обмен с головной: отдать свои изменения, забрать новые. → статистика."""
    http = http or _req
    rc, c = raw()
    try:
        if not SC.is_installed(c) or SC.get(c, 'role') != 'branch':
            raise SyncError('этот сервер не подключён к головной')
        me, url, key = SC.get(c, 'node'), SC.get(c, 'head_url'), SC.get(c, 'key')
        if not url or not key:
            raise SyncError('не указан адрес головной или ключ')
        SC.put(c, 'last_try', SC.now_iso()); c.commit()
        st = {'sent': 0, 'got': 0, 'deleted': 0, 'rejected_there': 0, 'rejected_here': 0, 'skipped': 0}
        # 1. свои изменения → головная
        for _ in range(500):
            after = int(SC.get(c, 'pushed') or 0)
            changes, top, skipped = SC.export(c, after, SC.HEAD, me, limit=CHUNK)
            st['skipped'] += skipped
            if top == after:
                break
            if changes:
                res = http(url + '/sync/api/push', key, 'POST', {'changes': changes, 'version': app_version()})
                st['sent'] += res.get('applied', 0) + res.get('deleted', 0)
                st['rejected_there'] += res.get('rejected', 0) + res.get('deferred', 0)
            SC.put(c, 'pushed', top)
            SC.prune_log(c, top)
            c.commit()
        # 2. изменения головной → сюда
        for _ in range(500):
            after = int(SC.get(c, 'pulled') or 0)
            res = http(url + f'/sync/api/pull?after={after}', key, 'GET', None)
            top = int(res.get('top') or after)
            if res.get('changes'):
                a = SC.apply(c, res['changes'], SC.HEAD, me)
                st['got'] += a['applied']
                st['deleted'] += a['deleted']
                st['rejected_here'] += a['rejected'] + len(a['deferred'])
            SC.put(c, 'pulled', top)
            c.commit()
            if top <= after:
                break
        pushed = int(SC.get(c, 'pushed') or 0)
        SC.prune_log(c, min(pushed, SC.last_seq(c)))
        SC.put(c, 'last_ok', SC.now_iso())
        SC.put(c, 'last_error', '')
        SC.put(c, 'last_stats', json.dumps(st, ensure_ascii=False))
        c.commit()
        return st
    except Exception as e:
        try:
            c.rollback()
            if SC.is_installed(c):
                SC.put(c, 'last_error', str(e)[:300]); c.commit()
        except Exception:
            pass
        raise
    finally:
        rc.close()


def run_bg(app):
    """Фоновый обмен на сервере филиала — под файловой блокировкой."""
    with app.app_context():
        from utils import backups as BK
        lock = open(BK.backup_dir() / '.sync.lock', 'w')
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            lock.close()
            return None
        try:
            return sync_once()
        except Exception as e:
            app.logger.warning(f'Синхронизация с головной: {e}')
            return None
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
            lock.close()


def maybe_sync(app, now=None):
    now = now or datetime.now()
    nxt = getattr(app, '_sync_next', None)
    if nxt and now < nxt:
        return False
    app._sync_next = now + SYNC_EVERY
    node, _r = _cached(app)
    if not node:
        return False
    if node == SC.HEAD:
        _head_prune()
        return False
    threading.Thread(target=run_bg, args=(app,), name='branch-sync', daemon=True).start()
    return True


def _head_prune():
    """Головная: журнал, уже доставленный всем подключённым филиалам (или вообще никому не нужный), — удалить."""
    try:
        rc, c = raw()
        try:
            if 'sync_peers' not in SC.tables(c):
                return
            active = c.execute("SELECT COUNT(*), MIN(COALESCE(pulled,0)) FROM sync_peers WHERE status='active'").fetchone()
            upto = active[1] if active[0] else SC.last_seq(c)
            if upto:
                SC.prune_log(c, upto)
                c.commit()
        finally:
            rc.close()
    except Exception:
        pass


# ── Запрет правки чужих данных ───────────────────────────────────────────────

def _row_of(obj):
    from sqlalchemy import inspect as sa_inspect
    m = sa_inspect(obj).mapper
    out = {}
    for a in m.column_attrs:
        col = a.columns[0]
        out[col.name] = getattr(obj, a.key, None)
    return out


def _only_volatile(obj, t):
    from sqlalchemy import inspect as sa_inspect
    st = sa_inspect(obj)
    vol = SC.VOLATILE.get(t, set())
    changed = [a.key for a in st.mapper.column_attrs if st.attrs[a.key].history.has_changes()]
    return bool(changed) and all(a in vol for a in changed)


def _block_msg(own, me):
    kind, v = own
    if me == SC.HEAD:
        name = ''
        try:
            from models import Branch
            from extensions import db
            with db.session.no_autoflush:
                b = db.session.get(Branch, int(v)) if kind == 'branch' else None
            name = f' «{b.name}»' if b else ''
        except Exception:
            pass
        return f'Это данные филиала{name}: они правятся на сервере филиала и сюда приходят сами.'
    return 'Эти данные правит головная организация: изменения придут сюда с синхронизацией.'


def _before_flush(sess, ctx, instances):
    from flask import current_app, has_app_context
    if not has_app_context():
        return
    app = current_app._get_current_object()
    if getattr(app, '_sync_applying', False):
        return
    node, remote = _cached(app)
    if not node:
        return
    import models as M
    conn = sess.connection().connection.driver_connection
    me = node
    # сервер филиала: новые отделения, аудитории, звонки, приказы, сотрудники — в свой филиал
    if me != SC.HEAD:
        bid = SC.branch_of_node(me)
        for o in list(sess.new):
            if isinstance(o, (M.Faculty, M.Auditorium, M.LessonTime, M.Order)) and getattr(o, 'branch_id', None) is None:
                o.branch_id = bid
            elif isinstance(o, M.StudentGroup) and o.faculty_id is None and getattr(o, 'faculty', None) is None:
                r = conn.execute('SELECT id FROM faculties WHERE branch_id=? ORDER BY id LIMIT 1', (bid,)).fetchone()
                if r:
                    o.faculty_id = r[0]
    for kind, objs in (('new', sess.new), ('dirty', sess.dirty), ('deleted', sess.deleted)):
        for o in list(objs):
            t = getattr(getattr(o, '__table__', None), 'name', None)
            if t not in SC.SYNCED:
                continue
            if kind == 'dirty' and (not sess.is_modified(o, include_collections=False) or _only_volatile(o, t)):
                continue
            rows = []
            if kind != 'new' and getattr(o, 'id', None) is not None:
                cur = conn.execute(f'SELECT * FROM "{t}" WHERE id=?', (o.id,)).fetchone()
                if cur is not None:
                    rows.append(dict(zip(SC.colnames(conn, t), cur)))
            if kind != 'deleted':
                rows.append(_row_of(o))
            for row in rows:
                if kind == 'new' and t not in SC.SCOPED and not (t == 'users' and row.get('branch_id')):
                    continue                     # новая общая запись — создатель этот сервер
                own = SC.owner(conn, t, row)
                on = SC.owner_node(own)
                bad = (on in remote) if me == SC.HEAD else (on != me)
                if bad:
                    raise SyncReadOnly(_block_msg(own, me))


# ── Подключение к приложению ─────────────────────────────────────────────────

def init_app(app):
    from extensions import db
    from sqlalchemy import event
    try:
        with app.app_context():
            rc, c = raw()
            try:
                if SC.is_installed(c):
                    SC.refresh_triggers(c)
                    if SC.get(c, 'node') == SC.HEAD:
                        c.execute(PEERS_DDL); c.commit()
            finally:
                rc.close()
    except Exception as e:
        app.logger.warning(f'Синхронизация филиалов: схема не обновлена: {e}')
    if not event.contains(db.session, 'before_flush', _before_flush):
        event.listen(db.session, 'before_flush', _before_flush)

    @app.errorhandler(SyncReadOnly)
    def _sync_ro(e):
        from flask import flash, jsonify, redirect, request
        db.session.rollback()
        if request.is_json or '/api/' in request.path:
            return jsonify({'success': False, 'message': str(e)}), 403
        flash(str(e), 'warning')
        back = request.referrer
        if not back or back.rstrip('/') == request.url.rstrip('/'):
            back = '/'
        return redirect(back)

    @app.before_request
    def _sync_tick():
        from flask import request
        if app.testing or request.endpoint in (None, 'static') or (request.endpoint or '').startswith('sync.'):
            return None
        try:
            maybe_sync(app)
        except Exception as e:
            app.logger.warning(f'Синхронизация: {e}')
        return None

    from routes.sync import sync_bp
    app.register_blueprint(sync_bp)
    from utils.setup_mode import init_app as _mode_init
    _mode_init(app)
