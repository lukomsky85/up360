"""Филиалы (3.7.41): удаление филиала вместе с его данными (головная) и перевод сервера филиала
в самостоятельную работу без головной.

Оба действия необратимы, поэтому перед каждым — резервная копия базы (school_pre_*), а всё остальное —
одной транзакцией: или всё, или ничего. Какие данные чьи — так же, как при синхронизации (utils/sync_core.SCOPED)."""
from utils import sync_core as SC

SYNC_TABLES = ('sync_node', 'sync_map', 'sync_log', 'sync_flags', 'sync_errors', 'sync_peers')


class BranchOpError(Exception):
    pass


def _ids(conn, sql, args=()):
    return {r[0] for r in conn.execute(sql, args)}


def _in(ids):
    ids = list(ids)
    return ','.join('?' * len(ids)), ids


def _chunks(ids, n=500):
    ids = list(ids)
    for i in range(0, len(ids), n):
        yield ids[i:i + n]


def _rows_of_branch(conn, bid):
    """{таблица: id строк филиала bid} — по тем же цепочкам, что и синхронизация."""
    have = SC.tables(conn)
    out = {}
    for t in SC._order(conn, set(SC.SCOPED) & have):                      # родители раньше детей
        col, parent = SC.SCOPED[t][0]
        if parent is None:
            ids = _ids(conn, f'SELECT id FROM "{t}" WHERE "{col}"=?', (bid,))
        else:
            pids = out.get(parent, set())
            ids = set()
            for part in _chunks(pids):
                q, a = _in(part)
                ids |= _ids(conn, f'SELECT id FROM "{t}" WHERE "{col}" IN ({q})', a)
        fb = SC.SCOPED_FALLBACK.get(t)
        if fb:
            fcol, fparent = fb[0]
            for part in _chunks(out.get(fparent, set())):
                q, a = _in(part)
                ids |= _ids(conn, f'SELECT id FROM "{t}" WHERE "{col}" IS NULL AND "{fcol}" IN ({q})', a)
        out[t] = ids
    if 'users' in have:
        users = _ids(conn, 'SELECT id FROM users WHERE branch_id=?', (bid,))
        # учётные записи студентов филиала (вход в кабинет студента)
        if 'students' in have and 'user_id' in SC.colnames(conn, 'students'):
            for part in _chunks(out.get('students', set())):
                q, a = _in(part)
                users |= _ids(conn, f'SELECT user_id FROM students WHERE user_id IS NOT NULL AND id IN ({q})', a)
        out['users'] = users
        if 'user_permissions' in have:
            up = set()
            for part in _chunks(users):
                q, a = _in(part)
                up |= _ids(conn, f'SELECT id FROM user_permissions WHERE user_id IN ({q})', a)
            out['user_permissions'] = up
    return {t: ids for t, ids in out.items() if ids}


def _delete(conn, t, ids):
    for part in _chunks(ids):
        q, a = _in(part)
        conn.execute(f'DELETE FROM "{t}" WHERE id IN ({q})', a)
        if 'sync_map' in SC.tables(conn):
            conn.execute(f'DELETE FROM sync_map WHERE tbl=? AND local_id IN ({q})', [t, *a])


def _cascade(conn, gone):
    """Ссылки на удалённое из остальных таблиц: обязательная ссылка в служебной таблице — строка удаляется
    (сдачи работ, уведомления…), необязательная — обнуляется. Общие данные (планы, РПД, преподаватели) не удаляются:
    если общая запись обязательно ссылается на удаляемое — стоп, ничего не меняется."""
    have = SC.tables(conn) - {'sqlite_sequence'}
    shared = set(SC.SHARED)
    stats = {'deleted': 0, 'cleared': 0}
    frontier = dict(gone)
    for _ in range(20):
        new = {}
        for t in sorted(have):
            if t.startswith('sync_'):
                continue
            nn = {c: n for c, n, _pk in SC.columns(conn, t)}
            for col, ref in SC.fk_map(conn, t).items():
                if ref not in frontier or col not in nn:
                    continue
                for part in _chunks(frontier[ref]):
                    q, a = _in(part)
                    if nn[col] and t not in SC.SCOPED:
                        if t in shared:
                            n = conn.execute(f'SELECT COUNT(*) FROM "{t}" WHERE "{col}" IN ({q})', a).fetchone()[0]
                            if n:
                                raise BranchOpError(f'на данные филиала ссылаются общие записи ({t}: {n}) — '
                                                    f'сначала перенесите их в головную организацию')
                            continue
                        ids = _ids(conn, f'SELECT id FROM "{t}" WHERE "{col}" IN ({q})', a) \
                            if 'id' in nn else set()
                        if ids:
                            new.setdefault(t, set()).update(ids)
                            _delete(conn, t, ids)
                            stats['deleted'] += len(ids)
                        elif 'id' not in nn:
                            stats['deleted'] += conn.execute(f'DELETE FROM "{t}" WHERE "{col}" IN ({q})', a).rowcount or 0
                    elif not nn[col]:
                        stats['cleared'] += conn.execute(f'UPDATE "{t}" SET "{col}"=NULL WHERE "{col}" IN ({q})', a).rowcount or 0
        if not new:
            break
        frontier = new
    return stats


def _fk(conn, on):
    """Включить/выключить проверку внешних ключей. → как было до вызова (чтобы вернуть соединению пула то же)."""
    was = bool(conn.execute('PRAGMA foreign_keys').fetchone()[0])
    conn.execute(f'PRAGMA foreign_keys={"ON" if on else "OFF"}')
    return was


def summary(bid):
    """Сколько чего удалится вместе с филиалом (для подтверждения)."""
    from utils.sync import raw
    rc, c = raw()
    try:
        SC.forget_schema(c)
        rows = _rows_of_branch(c, bid)
        return {t: len(v) for t, v in rows.items()}
    finally:
        rc.close()


def purge_branch(bid):
    """Головная: удалить филиал bid и все его данные. → {'backup', 'tables', 'deleted', 'cleared'}."""
    from extensions import db
    from utils import backups as BK
    from utils.sync import peers, raw
    p = peers().get(bid)
    if p and p.get('status') in ('active', 'issued'):
        raise BranchOpError('у филиала подключён свой сервер — сначала отключите его на странице «Серверы филиалов»')
    db.session.commit()
    bk = BK.make_backup('school_pre_branch_delete_')
    db.session.remove()
    rc, c = raw()
    try:
        return {'backup': bk.name, **purge_conn(c, bid)}
    finally:
        rc.close()


def purge_conn(c, bid):
    """Удаление филиала на открытом sqlite3-соединении (одной транзакцией)."""
    SC.forget_schema(c)
    if c.in_transaction:
        c.commit()
    fk_was = _fk(c, False)
    sync_on = SC.is_installed(c)
    c.execute('BEGIN IMMEDIATE')
    try:
        if sync_on:
            SC.drop_triggers(c)                    # удаление филиала не рассылается другим серверам
        rows = _rows_of_branch(c, bid)
        for t in SC._order(c, set(rows))[::-1]:
            _delete(c, t, rows[t])
        _delete(c, 'branches', {bid})
        st = _cascade(c, {**rows, 'branches': {bid}})
        if 'sync_peers' in SC.tables(c):
            c.execute('DELETE FROM sync_peers WHERE branch_id=?', (bid,))
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        if sync_on:
            SC.refresh_triggers(c)
        _fk(c, fk_was)
    return {'tables': {t: len(v) for t, v in rows.items()}, **st}


def go_standalone(org_title=''):
    """Сервер филиала → самостоятельная организация: связь с головной разорвана, все данные правятся здесь,
    данные филиала становятся данными «головной» этого сервера. → {'backup', 'branch_name'}."""
    from extensions import db
    from utils import backups as BK
    from utils.sync import raw, state
    st = state()
    if st.get('role') != 'branch':
        raise BranchOpError('этот сервер не подключён к головной как филиал')
    bid = int(st.get('branch_id') or SC.branch_of_node(st.get('node')) or 0)
    db.session.commit()
    bk = BK.make_backup('school_pre_standalone_')
    db.session.remove()
    rc, c = raw()
    try:
        return {'backup': bk.name, **standalone_conn(c, bid, org_title)}
    finally:
        rc.close()


def standalone_conn(c, bid, org_title=''):
    """Перевод в самостоятельную работу на открытом sqlite3-соединении (одной транзакцией)."""
    SC.forget_schema(c)
    if c.in_transaction:
        c.commit()
    fk_was = _fk(c, False)
    have = SC.tables(c)
    r = c.execute('SELECT name, full_name FROM branches WHERE id=?', (bid,)).fetchone() if 'branches' in have else None
    name = (r[0] if r else '') or ''
    title = (org_title or '').strip() or (((r[1] or r[0]) if r else '') or '')
    c.execute('BEGIN IMMEDIATE')
    try:
        SC.drop_triggers(c)
        if bid:
            for t in ('faculties', 'auditoriums', 'orders', 'users'):
                if t in have and 'branch_id' in SC.colnames(c, t):
                    c.execute(f'UPDATE "{t}" SET branch_id=NULL WHERE branch_id=?', (bid,))
            if 'lesson_times' in have and c.execute('SELECT 1 FROM lesson_times WHERE branch_id=? LIMIT 1', (bid,)).fetchone():
                c.execute('DELETE FROM lesson_times WHERE branch_id IS NULL')     # звонки филиала становятся основными
                c.execute('UPDATE lesson_times SET branch_id=NULL WHERE branch_id=?', (bid,))
        for t in ('lesson_times', 'faculties', 'auditoriums', 'orders', 'users'):   # чужие филиалы здесь не нужны
            if t in have and 'branch_id' in SC.colnames(c, t):
                c.execute(f'UPDATE "{t}" SET branch_id=NULL WHERE branch_id IS NOT NULL')
        for t in ('teacher_branches', 'branches'):
            if t in have:
                c.execute(f'DELETE FROM "{t}"')
        if title and 'system_settings' in have:
            c.execute("UPDATE system_settings SET value=? WHERE key='org_name'", (title[:300],))
            if not c.execute("SELECT 1 FROM system_settings WHERE key='org_name'").fetchone():
                cols = SC.colnames(c, 'system_settings')
                extra = [(k, v) for k, v in (('value_type', 'string'), ('category', 'general'), ('is_public', 0)) if k in cols]
                c.execute(f'INSERT INTO system_settings(key, value{"".join(", " + k for k, _ in extra)}) '
                          f'VALUES (\'org_name\', ?{", ?" * len(extra)})', (title[:300], *[v for _, v in extra]))
        for t in SYNC_TABLES:
            c.execute(f'DROP TABLE IF EXISTS "{t}"')
        c.commit()
    except Exception:
        c.rollback()
        SC.refresh_triggers(c)
        raise
    finally:
        _fk(c, fk_was)
        SC.forget_schema(c)
    return {'branch_name': name, 'title': title}
