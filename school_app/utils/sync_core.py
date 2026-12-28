"""Синхронизация головной системы и серверов филиалов (3.7.23) — ядро на чистом sqlite3, без Flask.

Узлы: головная — 'h', сервер филиала с Branch.id = N — 'bN'.

Кто владеет записью («правит владелец»):
  • данные филиала (SCOPED): отделения, группы, студенты, оценки, ведомости, журнал, расписание, аудитории, звонки,
    приказы, сотрудники с branch_id — владелец определяется цепочкой до branch_id (как фильтр филиалов 3.7.16);
    branch_id пусто → это собственные данные головной организации, в филиалы они не уходят;
  • общие данные (SHARED): планы, РПД, дисциплины, кафедры, преподаватели, роли, праздники, филиалы, пользователи без
    филиала — владелец тот узел, где запись создана (префикс глобального идентификатора);
  • служебные таблицы (журнал действий, уведомления, настройки, обращения …) и любые неизвестные — не синхронизируются.

Журнал изменений ведут триггеры SQLite (ловят и ORM, и прямой SQL, и скрипты переноса). Глобальный идентификатор
каждой строки — в sync_map; внешние ключи в пакете передаются глобальными идентификаторами.
"""
import base64
import json
import sqlite3
from datetime import datetime

SHARED = ['branches', 'roles', 'permissions', 'role_permissions', 'class_types', 'departments', 'teachers', 'subjects',
          'academic_plans', 'academic_plan_rows', 'plan_subjects', 'rpd', 'rpd_files', 'rpd_log', 'holidays', 'users',
          'user_permissions']
# таблица → цепочка до филиала: [(колонка, таблица-родитель), …]; последний шаг — колонка branch_id
SCOPED = {
    'faculties': [('branch_id', None)],
    'auditoriums': [('branch_id', None)],
    'lesson_times': [('branch_id', None)],
    'orders': [('branch_id', None)],
    'teacher_branches': [('branch_id', None)],
    'student_groups': [('faculty_id', 'faculties')],
    'students': [('group_id', 'student_groups')],
    'student_movements': [('student_id', 'students')],
    'grade_attempts': [('grade_id', 'grades')],
    'thematic_plan_items': [('plan_id', 'thematic_plans')],
    'order_student': [('order_id', 'orders')],
}
for _t in ('grade_sheets', 'timetable_entries', 'load_rows', 'workloads', 'schedule_slots', 'substitutions',
           'attendances', 'journal_marks', 'lesson_records', 'thematic_plans', 'mark_history', 'grades'):
    SCOPED[_t] = [('group_id', 'student_groups')]
SCOPED_FALLBACK = {'grades': [('student_id', 'students')], 'mark_history': [('student_id', 'students')]}
# пользователь с филиалом — данные филиала, без филиала — общий
USER_SCOPED = {'users': 'branch_id', 'user_permissions': None}
SYNCED = set(SHARED) | set(SCOPED)

# внешние ключи, не объявленные в схеме (колонки добавлены ALTER TABLE или без ForeignKey)
EXTRA_FK = {
    ('faculties', 'branch_id'): 'branches', ('auditoriums', 'branch_id'): 'branches',
    ('lesson_times', 'branch_id'): 'branches', ('orders', 'branch_id'): 'branches', ('users', 'branch_id'): 'branches',
    ('mark_history', 'student_id'): 'students', ('mark_history', 'group_id'): 'student_groups',
    ('mark_history', 'subject_id'): 'subjects', ('mark_history', 'grade_sheet_id'): 'grade_sheets',
    ('mark_history', 'user_id'): 'users',
    ('students', 'user_id'): 'users',
}
# колонки, изменение которых не синхронизируется и не считается правкой (вход в систему и т. п.)
VOLATILE = {'users': {'last_login'}}

HEAD = 'h'


def node_of_branch(bid):
    return f'b{int(bid)}'


def branch_of_node(node):
    return int(node[1:]) if node and node.startswith('b') and node[1:].isdigit() else None


def now_iso():
    return datetime.utcnow().strftime('%Y-%m-%dT%H:%M:%S')


# ── Схема синхронизации ───────────────────────────────────────────────────────

DDL = [
    'CREATE TABLE IF NOT EXISTS sync_node (k TEXT PRIMARY KEY, v TEXT)',
    'CREATE TABLE IF NOT EXISTS sync_map (tbl TEXT NOT NULL, local_id INTEGER NOT NULL, uid TEXT NOT NULL, '
    'PRIMARY KEY (tbl, local_id))',
    'CREATE UNIQUE INDEX IF NOT EXISTS ix_sync_map_uid ON sync_map (tbl, uid)',
    'CREATE TABLE IF NOT EXISTS sync_log (seq INTEGER PRIMARY KEY AUTOINCREMENT, tbl TEXT NOT NULL, local_id INTEGER NOT NULL, '
    'op TEXT NOT NULL, uid TEXT, origin TEXT NOT NULL, ts TEXT NOT NULL)',
    'CREATE INDEX IF NOT EXISTS ix_sync_log_origin ON sync_log (origin, seq)',
    'CREATE TABLE IF NOT EXISTS sync_flags (k TEXT PRIMARY KEY, v TEXT)',
    'CREATE TABLE IF NOT EXISTS sync_errors (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, peer TEXT, tbl TEXT, uid TEXT, '
    'message TEXT)',
]


def tables(conn):
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


_COLS = {}


def columns(conn, t):
    """[(имя, notnull, pk)] — с кэшем на соединение (схема в ходе обмена не меняется)."""
    key = (id(conn), t)
    if key not in _COLS:
        _COLS[key] = [(r[1], r[3], r[5]) for r in conn.execute(f'PRAGMA table_info("{t}")')]
    return _COLS[key]


def colnames(conn, t):
    return [c for c, _nn, _pk in columns(conn, t)]


def forget_schema(conn=None):
    """Сбросить кэш схемы (после ALTER TABLE)."""
    if conn is None:
        _COLS.clear()
    else:
        for k in [k for k in _COLS if k[0] == id(conn)]:
            del _COLS[k]


def synced_tables(conn):
    """Синхронизируемые таблицы, которые есть в базе и имеют целочисленный ключ id."""
    have = tables(conn)
    out = []
    for t in sorted(SYNCED & have):
        cols = columns(conn, t)
        if any(c == 'id' and pk == 1 for c, _nn, pk in cols):
            out.append(t)
    return out


def fk_map(conn, t):
    out = {}
    for r in conn.execute(f'PRAGMA foreign_key_list("{t}")'):
        out[r[3]] = r[2]
    for (tt, col), ref in EXTRA_FK.items():
        if tt == t:
            out.setdefault(col, ref)
    return out


def get(conn, k, default=None):
    r = conn.execute('SELECT v FROM sync_node WHERE k=?', (k,)).fetchone()
    return r[0] if r else default


def put(conn, k, v):
    conn.execute('INSERT INTO sync_node(k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v', (k, str(v)))


def _trigger_sql(conn, t):
    cols = [c for c, _nn, _pk in columns(conn, t) if c != 'id' and c not in VOLATILE.get(t, ())]
    origin = "COALESCE((SELECT v FROM sync_flags WHERE k='origin'), (SELECT v FROM sync_node WHERE k='node'))"
    ts = "strftime('%Y-%m-%dT%H:%M:%S','now')"
    newuid = "(SELECT v FROM sync_node WHERE k='node') || ':' || lower(hex(randomblob(8)))"
    upd_of = ('UPDATE OF ' + ', '.join(f'"{c}"' for c in cols)) if cols else 'UPDATE'
    return [
        f'CREATE TRIGGER IF NOT EXISTS sync_{t}_i AFTER INSERT ON "{t}" BEGIN '
        f"INSERT OR IGNORE INTO sync_map(tbl, local_id, uid) VALUES ('{t}', NEW.id, {newuid}); "
        f"INSERT INTO sync_log(tbl, local_id, op, uid, origin, ts) VALUES ('{t}', NEW.id, 'i', NULL, {origin}, {ts}); END",
        f'CREATE TRIGGER IF NOT EXISTS sync_{t}_u AFTER {upd_of} ON "{t}" BEGIN '
        f"INSERT INTO sync_log(tbl, local_id, op, uid, origin, ts) VALUES ('{t}', NEW.id, 'u', NULL, {origin}, {ts}); END",
        f'CREATE TRIGGER IF NOT EXISTS sync_{t}_d AFTER DELETE ON "{t}" BEGIN '
        f"INSERT INTO sync_log(tbl, local_id, op, uid, origin, ts) VALUES ('{t}', OLD.id, 'd', "
        f"(SELECT uid FROM sync_map WHERE tbl='{t}' AND local_id=OLD.id), {origin}, {ts}); "
        f"DELETE FROM sync_map WHERE tbl='{t}' AND local_id=OLD.id; END",
    ]


def drop_triggers(conn):
    for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND name LIKE 'sync\\_%' ESCAPE '\\'").fetchall():
        conn.execute(f'DROP TRIGGER IF EXISTS "{name}"')


def install(conn, node):
    """Включает журнал изменений: таблицы синхронизации, триггеры, глобальные id существующих строк."""
    forget_schema(conn)
    for s in DDL:
        conn.execute(s)
    cur = get(conn, 'node')
    if cur and cur != node:
        raise RuntimeError(f'база уже работает как узел {cur}')
    put(conn, 'node', node)
    for t in synced_tables(conn):
        conn.execute(f"INSERT OR IGNORE INTO sync_map(tbl, local_id, uid) SELECT '{t}', id, ? || ':' || lower(hex(randomblob(8))) "
                     f'FROM "{t}"', (node,))
        for s in _trigger_sql(conn, t):
            conn.execute(s)
    conn.commit()


def refresh_triggers(conn):
    """После изменения схемы (новые колонки, пересборка таблицы) — пересоздать триггеры."""
    forget_schema(conn)
    node = get(conn, 'node') if 'sync_node' in tables(conn) else None
    if not node:
        return False
    drop_triggers(conn)
    for t in synced_tables(conn):
        conn.execute(f"INSERT OR IGNORE INTO sync_map(tbl, local_id, uid) SELECT '{t}', id, ? || ':' || lower(hex(randomblob(8))) "
                     f'FROM "{t}"', (node,))
        for s in _trigger_sql(conn, t):
            conn.execute(s)
    conn.commit()
    return True


def is_installed(conn):
    return 'sync_node' in tables(conn) and bool(get(conn, 'node'))


# ── Владелец записи ──────────────────────────────────────────────────────────

def _val(conn, t, col, rid):
    if rid is None:
        return None
    r = conn.execute(f'SELECT "{col}" FROM "{t}" WHERE id=?', (rid,)).fetchone()
    return r[0] if r else None


def _branch_by_chain(conn, chain, row):
    col, parent = chain[0]
    v = row.get(col)
    if parent is None:
        return v or 0
    if v is None:
        return None
    prow = conn.execute(f'SELECT * FROM "{parent}" WHERE id=?', (v,)).fetchone()
    if prow is None:
        return None
    return branch_of_row(conn, parent, dict(zip(colnames(conn, parent), prow)))


def branch_of_row(conn, t, row):
    """Для данных филиала: id филиала (0 — головная организация); None — не определить."""
    b = _branch_by_chain(conn, SCOPED[t], row)
    if b is None and t in SCOPED_FALLBACK:
        b = _branch_by_chain(conn, SCOPED_FALLBACK[t], row)
    return 0 if b is None else b


def owner(conn, t, row, uid=None):
    """('branch', N) — данные филиала N (0 — головная); ('node', 'h'|'bN') — общая запись, правит создатель."""
    if t == 'users' and row.get('branch_id'):
        return ('branch', int(row['branch_id']))
    if t == 'user_permissions':
        u = conn.execute('SELECT branch_id FROM users WHERE id=?', (row.get('user_id'),)).fetchone()
        if u and u[0]:
            return ('branch', int(u[0]))
    if t in SCOPED:
        return ('branch', int(branch_of_row(conn, t, row) or 0))
    if uid is None:
        r = conn.execute('SELECT uid FROM sync_map WHERE tbl=? AND local_id=?', (t, row.get('id'))).fetchone()
        uid = r[0] if r else None
    return ('node', (uid or HEAD).split(':')[0])


def owner_node(own):
    kind, v = own
    if kind == 'branch':
        return HEAD if not v else node_of_branch(v)
    return v


def visible_to(own, node):
    """Видна ли запись узлу node: общие — всем; данные филиала N — головной и филиалу N."""
    kind, v = own
    if kind == 'node' or node == HEAD:
        return True
    return v and node_of_branch(v) == node


# ── Пакет изменений ──────────────────────────────────────────────────────────

def _enc(v):
    if isinstance(v, bytes):
        return {'b64': base64.b64encode(v).decode()}
    return v


def _dec(v):
    if isinstance(v, dict) and 'b64' in v:
        return base64.b64decode(v['b64'])
    return v


def _uid(conn, t, rid):
    if rid is None:
        return None
    r = conn.execute('SELECT uid FROM sync_map WHERE tbl=? AND local_id=?', (t, rid)).fetchone()
    return r[0] if r else None


def _local(conn, t, uid):
    if uid is None:
        return None
    r = conn.execute('SELECT local_id FROM sync_map WHERE tbl=? AND uid=?', (t, uid)).fetchone()
    return r[0] if r else None


def last_seq(conn):
    r = conn.execute('SELECT MAX(seq) FROM sync_log').fetchone()
    return r[0] or 0


def export(conn, after, audience, me, limit=2000):
    """Изменения журнала после seq=after для узла audience.
    me — этот узел. Отдаём только то, что audience должен знать и что не пришло от него самого:
      головная → филиалу N: общее + данные филиала N (кроме пришедших от N);
      филиал → головной: только записи, которыми владеет сам филиал.
    → (changes, last_seq, skipped)."""
    forget_schema(conn)
    rows = conn.execute('SELECT seq, tbl, local_id, op, uid, origin FROM sync_log WHERE seq > ? ORDER BY seq LIMIT ?',
                        (after, limit)).fetchall()
    if not rows:
        return [], after, 0
    top = rows[-1][0]
    last, dels = {}, {}
    for seq, t, lid, op, uid, origin in rows:
        if origin == audience:
            continue
        if op == 'd':
            if uid:
                dels[(t, uid)] = seq                # удаление — по глобальному id: id строки могли занять заново
            continue
        last[(t, lid)] = (seq, op, uid, origin)
    out, skipped = [], 0
    have = set(synced_tables(conn))
    for (t, uid), seq in sorted(dels.items(), key=lambda x: x[1]):
        if t not in have or _local(conn, t, uid) is not None:
            continue                                 # запись снова есть (восстановили) — не удаляем
        if me != HEAD and uid.split(':')[0] != me and t not in SCOPED:
            skipped += 1
            continue
        out.append({'t': t, 'op': 'd', 'uid': uid, 'seq': seq})
    for (t, lid), (seq, op, uid, origin) in sorted(last.items(), key=lambda x: x[1][0]):
        if t not in have:
            continue
        cols = colnames(conn, t)
        r = conn.execute(f'SELECT * FROM "{t}" WHERE id=?', (lid,)).fetchone()
        if r is None:
            continue
        row = dict(zip(cols, r))
        uid = _uid(conn, t, lid)
        if uid is None:
            continue
        own = owner(conn, t, row, uid)
        if me == HEAD:
            if not visible_to(own, audience):
                continue
        elif owner_node(own) != me:
            skipped += 1                      # правка чужой записи на филиале — не отправляем
            continue
        fks = fk_map(conn, t)
        data = {}
        for c, v in row.items():
            if c == 'id' or c in VOLATILE.get(t, ()):
                continue
            if c in fks and v is not None:
                ref = fks[c]
                data[c] = {'ref': _uid(conn, ref, v)} if ref in SYNCED else None
            else:
                data[c] = _enc(v)
        out.append({'t': t, 'op': 'u', 'uid': uid, 'row': data, 'seq': seq})
    return out, top, skipped


def _order(conn, ts):
    """Порядок таблиц: сначала те, на которые ссылаются."""
    deps = {t: {r for r in fk_map(conn, t).values() if r in ts and r != t} for t in ts}
    out, seen = [], set()

    def visit(t, path=()):
        if t in seen or t in path:
            return
        for d in deps.get(t, ()):
            visit(d, path + (t,))
        seen.add(t)
        out.append(t)
    for t in sorted(ts):
        visit(t)
    return out


def _err(conn, peer, t, uid, msg):
    conn.execute('INSERT INTO sync_errors(ts, peer, tbl, uid, message) VALUES (?, ?, ?, ?, ?)', (now_iso(), peer, t, uid, msg[:500]))


def apply(conn, changes, sender, me, seed=False):
    """Применяет пакет от узла sender. Изменения помечаются в журнале как пришедшие от sender (обратно не уходят).
    Проверка владельца: принимаются только записи, которыми sender вправе распоряжаться.
    → {'applied': n, 'deleted': n, 'rejected': n, 'deferred': [changes]}"""
    st = {'applied': 0, 'deleted': 0, 'rejected': 0, 'deferred': []}
    forget_schema(conn)
    have = set(synced_tables(conn))
    conn.execute("INSERT OR REPLACE INTO sync_flags(k, v) VALUES ('origin', ?)", (sender,))
    try:
        ups = [c for c in changes if c.get('op') == 'u' and c.get('t') in have]
        dels = [c for c in changes if c.get('op') == 'd' and c.get('t') in have]
        order = {t: i for i, t in enumerate(_order(conn, {c['t'] for c in ups + dels}))}
        for c in sorted(dels, key=lambda c: -order.get(c['t'], 0)):     # сначала удаления, от зависимых к главным
            lid = _local(conn, c['t'], c['uid'])
            if lid is None:
                continue
            cols = colnames(conn, c['t'])
            r = conn.execute(f'SELECT * FROM "{c["t"]}" WHERE id=?', (lid,)).fetchone()
            if r is None:
                conn.execute('DELETE FROM sync_map WHERE tbl=? AND local_id=?', (c['t'], lid))
                continue
            own = owner(conn, c['t'], dict(zip(cols, r)), c['uid'])
            if not seed and not _may(own, sender, me):
                st['rejected'] += 1
                _err(conn, sender, c['t'], c['uid'], 'удаление чужой записи отклонено')
                continue
            conn.execute('SAVEPOINT sd')
            try:
                conn.execute(f'DELETE FROM "{c["t"]}" WHERE id=?', (lid,))
                conn.execute('RELEASE sd')
                st['deleted'] += 1
            except sqlite3.Error as e:
                conn.execute('ROLLBACK TO sd'); conn.execute('RELEASE sd')
                st['rejected'] += 1
                _err(conn, sender, c['t'], c['uid'], f'не удалено: {e}')
        ups.sort(key=lambda c: (order.get(c['t'], 0), c.get('seq', 0)))
        pending = ups
        for _round in range(3):
            retry = []
            for c in pending:
                res = _apply_one(conn, c, sender, me, seed)
                if res == 'ok':
                    st['applied'] += 1
                elif res == 'retry':
                    retry.append(c)
                else:
                    st['rejected'] += 1
                    _err(conn, sender, c['t'], c.get('uid'), res)
            if not retry or len(retry) == len(pending):
                pending = retry
                break
            pending = retry
        st['deferred'] = pending
        for c in pending:
            _err(conn, sender, c['t'], c.get('uid'), 'нет связанной записи (ссылка на то, чего нет на этом сервере)')
    finally:
        conn.execute("DELETE FROM sync_flags WHERE k='origin'")
    return st


def _may(own, sender, me):
    """Может ли sender менять запись с владельцем own на узле me."""
    on = owner_node(own)
    if sender == HEAD:
        return on != me                        # головная правит всё, кроме данных самого филиала
    return on == sender                        # филиал — только своё


def _apply_one(conn, c, sender, me, seed):
    t, uid, data = c['t'], c['uid'], c.get('row') or {}
    cols = {x: (nn, pk) for x, nn, pk in columns(conn, t)}
    fks = fk_map(conn, t)
    row, missing = {}, False
    for k, v in data.items():
        if k not in cols or k == 'id':
            continue
        if isinstance(v, dict) and 'ref' in v:
            ref = fks.get(k)
            lid = _local(conn, ref, v['ref']) if ref else None
            if lid is None:
                if cols[k][0]:
                    missing = True
                row[k] = None
            else:
                row[k] = lid
        else:
            row[k] = _dec(v)
    if missing:
        return 'retry'
    lid = _local(conn, t, uid)
    probe = dict(row, id=lid)
    if lid is not None:
        cur = conn.execute(f'SELECT * FROM "{t}" WHERE id=?', (lid,)).fetchone()
        if cur is not None:
            old = dict(zip(list(cols), cur))
            if not seed and not _may(owner(conn, t, old, uid), sender, me):
                return 'правка чужой записи отклонена'
    own_new = owner(conn, t, probe, uid)
    if not seed and not _may(own_new, sender, me):
        return 'запись не принадлежит отправителю'
    conn.execute('SAVEPOINT s1')
    try:
        if lid is not None and conn.execute(f'SELECT 1 FROM "{t}" WHERE id=?', (lid,)).fetchone():
            if row:
                conn.execute(f'UPDATE "{t}" SET ' + ', '.join(f'"{k}"=?' for k in row) + ' WHERE id=?', [*row.values(), lid])
        else:
            if lid is not None:
                conn.execute('DELETE FROM sync_map WHERE tbl=? AND local_id=?', (t, lid))
            ks = list(row)
            cur = conn.execute(f'INSERT INTO "{t}" (' + ', '.join(f'"{k}"' for k in ks) + ') VALUES ('
                               + ', '.join('?' for _ in ks) + ')', list(row.values()))
            new = cur.lastrowid
            conn.execute('DELETE FROM sync_map WHERE tbl=? AND local_id=?', (t, new))
            conn.execute('INSERT INTO sync_map(tbl, local_id, uid) VALUES (?, ?, ?)', (t, new, uid))
        conn.execute('RELEASE s1')
        return 'ok'
    except sqlite3.Error as e:
        conn.execute('ROLLBACK TO s1'); conn.execute('RELEASE s1')
        return f'не записано: {e}'


# ── Снимок базы для сервера филиала ──────────────────────────────────────────

LOCAL_CLEAR = ['system_logs', 'notifications', 'user_activities', 'feedbacks', 'feedback_messages', 'feedback_attachments',
               'import_map', 'schedule_gen', 'sync_log', 'sync_errors', 'sync_flags']
SECRET_SETTINGS_LIKE = ['%password%', '%secret%', '%api_key%', '%token%', 'smtp_%', 'remote_feedback_%', 'sync_%',
                        'deployment_mode']


def make_snapshot(src_path, dst_path, bid, head_seq):
    """Копия базы головной для филиала bid: общее + данные филиала; без собственных данных головной, других
    филиалов, журналов и секретов. Глобальные id сохраняются — синхронизация продолжается с head_seq."""
    s, d = sqlite3.connect(src_path), sqlite3.connect(dst_path)
    try:
        s.backup(d)
    finally:
        s.close()
    try:
        d.execute('PRAGMA journal_mode=DELETE')          # 3.7.29: снимок для филиала — один файл
    except sqlite3.Error:
        pass
    forget_schema(d)
    try:
        d.execute('PRAGMA foreign_keys=OFF')
        drop_triggers(d)
        node = node_of_branch(bid)
        have = tables(d)
        removed = {}
        # данные других филиалов и головной — от листьев к корням, пока что-то удаляется
        scoped = [t for t in _order(d, set(SCOPED) & have)][::-1] + [t for t in ('users', 'user_permissions') if t in have]
        for t in scoped:
            cols = colnames(d, t)
            gone = []
            for r in d.execute(f'SELECT * FROM "{t}"').fetchall():
                row = dict(zip(cols, r))
                own = owner(d, t, row)
                if own[0] == 'branch' and own[1] != bid:
                    gone.append(row['id'])
            for i in range(0, len(gone), 500):
                part = gone[i:i + 500]
                d.execute(f'DELETE FROM "{t}" WHERE id IN ({",".join("?" * len(part))})', part)
                d.execute(f'DELETE FROM sync_map WHERE tbl=? AND local_id IN ({",".join("?" * len(part))})', [t, *part])
            removed[t] = len(gone)
        for t in LOCAL_CLEAR:
            if t in have:
                d.execute(f'DELETE FROM "{t}"')
        # ссылки на удалённое (например, кафедра головной в отделении, которого здесь нет) — обнуляем,
        # чтобы новый id на сервере филиала не совпал со старым
        nulled = 0
        for t in sorted(have - {'sqlite_sequence'}):
            if t.startswith('sync_'):
                continue
            nn = {c: n for c, n, _pk in columns(d, t)}
            for col, ref in fk_map(d, t).items():
                if ref not in have or col not in nn or nn[col]:
                    continue
                cur = d.execute(f'UPDATE "{t}" SET "{col}"=NULL WHERE "{col}" IS NOT NULL AND "{col}" NOT IN (SELECT id FROM "{ref}")')
                nulled += cur.rowcount or 0
        removed['_links_cleared'] = nulled
        if 'system_settings' in have:
            for pat in SECRET_SETTINGS_LIKE:
                d.execute('DELETE FROM system_settings WHERE key LIKE ?', (pat,))
        d.execute("DELETE FROM sync_node")
        put(d, 'node', node)
        put(d, 'role', 'branch')
        put(d, 'branch_id', bid)
        put(d, 'pulled', head_seq)
        put(d, 'pushed', 0)
        d.commit()
        for t in synced_tables(d):
            for sq in _trigger_sql(d, t):
                d.execute(sq)
        d.commit()
        d.execute('VACUUM')
        return removed
    finally:
        d.close()


def prune_log(conn, upto):
    """Удаляет из журнала то, что уже доставлено всем."""
    conn.execute('DELETE FROM sync_log WHERE seq <= ?', (upto,))
