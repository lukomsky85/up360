"""Филиалы (3.7.16): одна система, у каждого филиала свои отделения, группы, студенты, аудитории, звонки и реквизиты.

Принадлежность:
  отделение (Faculty.branch_id) → группы отделения → студенты, ведомости, журнал, расписание, нагрузка;
  аудитория, звонки (LessonTime), приказ — своё поле branch_id;
  NULL везде означает головную организацию.
  Учебные планы, РПД, дисциплины, кафедры и преподаватели — общие. Преподаватель «работает в филиале»,
  если отмечен в карточке (TeacherBranch), его кафедра в отделении филиала или он ведёт группы филиала.

Кто что видит («область»):
  сотрудник с User.branch_id — только свой филиал, переключиться нельзя;
  сотрудник головной организации (branch_id пусто) — переключатель: «Все филиалы» / «Головная» / филиал;
  преподаватель — без ограничений (видит своё: свои группы, нагрузку, ведомости);
  без входа, вне запроса (перенос, фоновые задачи), в разделах переноса и обновления — без ограничений.
Ограничение накладывается на каждый запрос к базе (SQLAlchemy with_loader_criteria), поэтому действует во всех разделах.
Пока филиалов нет, ничего не меняется.
"""
import re

from sqlalchemy import and_, column, event, or_, select, table
from sqlalchemy.orm import with_loader_criteria

ALL = 'all'
UNSCOPED_BP = {'mmis', 'update', 'updates', 'static', 'auth', 'demo'}
FREE_ROLES = {'teacher', 'student', 'parent'}
SCOPE_KEY = 'branch_view'

_T_FAC = table('faculties', column('id'), column('branch_id'))
_T_GRP = table('student_groups', column('id'), column('faculty_id'))
_T_STU = table('students', column('id'), column('group_id'))


# ── Область видимости текущего запроса ────────────────────────────────────────

def _raw(sql, **kw):
    from extensions import db
    with db.session.no_autoflush:
        return db.session.execute(db.text(sql), kw)


def enabled():
    """Есть ли хотя бы один филиал (кэш на запрос)."""
    from flask import g, has_request_context
    if has_request_context() and hasattr(g, '_branches_on'):
        return g._branches_on
    try:
        on = _raw('SELECT 1 FROM branches LIMIT 1').first() is not None
    except Exception:
        on = False
    if has_request_context():
        g._branches_on = on
    return on


def _user_row():
    from flask import g, session
    if hasattr(g, '_branch_user'):
        return g._branch_user
    row = None
    uid = session.get('user_id')
    if uid:
        try:
            r = _raw('SELECT u.role, u.branch_id, r.name FROM users u LEFT JOIN roles r ON r.id = u.role_id WHERE u.id = :i',
                     i=uid).first()
            if r is not None:
                row = {'role': r[2] or r[0] or 'teacher', 'branch_id': r[1]}
        except Exception:
            row = None
    g._branch_user = row
    return row


def scope():
    """None — без ограничений; ALL — все филиалы (сотрудник головной); 0 — головная; N — филиал N."""
    from flask import g, has_request_context, request, session
    if not has_request_context():
        return None
    if hasattr(g, '_branch_scope'):
        return g._branch_scope
    sc = None
    if getattr(g, '_branch_unscoped', False) or request.blueprint in UNSCOPED_BP:
        sc = None
    elif session.get('user_id') and enabled():
        u = _user_row()
        if u and u['role'] not in FREE_ROLES:
            if u['branch_id']:
                sc = int(u['branch_id'])
            else:
                v = session.get(SCOPE_KEY)
                if v in (None, '', ALL):
                    sc = ALL
                elif str(v) == '0':
                    sc = 0
                else:
                    try:
                        bid = int(v)
                        sc = bid if _raw('SELECT 1 FROM branches WHERE id = :i', i=bid).first() else ALL
                    except (TypeError, ValueError):
                        sc = ALL
    g._branch_scope = sc
    return sc


def unscoped():
    """Снять ограничение до конца запроса (служебные действия администратора головной организации)."""
    from flask import g, has_request_context
    if has_request_context():
        g._branch_unscoped = True
        g._branch_scope = None


def locked_branch_id():
    """Филиал сотрудника, если он закреплён за филиалом (иначе None)."""
    from flask import has_request_context
    if not has_request_context() or not enabled():
        return None
    u = _user_row()
    if not u or u['role'] in FREE_ROLES:
        return None
    return int(u['branch_id']) if u['branch_id'] else None


def can_switch():
    from flask import has_request_context, session
    if not has_request_context() or not session.get('user_id') or not enabled():
        return False
    u = _user_row()
    return bool(u and u['role'] not in FREE_ROLES and not u['branch_id'])


# ── Условия отбора ───────────────────────────────────────────────────────────

def faculty_ids(b):
    q = select(_T_FAC.c.id)
    return q.where(_T_FAC.c.branch_id.is_(None)) if b == 0 else q.where(_T_FAC.c.branch_id == b)


def group_ids(b):
    cond = _T_GRP.c.faculty_id.in_(faculty_ids(b))
    if b == 0:
        cond = or_(cond, _T_GRP.c.faculty_id.is_(None))
    return select(_T_GRP.c.id).where(cond)


def student_ids(b):
    return select(_T_STU.c.id).where(_T_STU.c.group_id.in_(group_ids(b)))


def _own(col, b):
    return col.is_(None) if b == 0 else col == b


def _in_groups(col, b):
    c = col.in_(group_ids(b))
    return or_(c, col.is_(None)) if b == 0 else c


def _criteria(sc):
    import models as M
    if sc == ALL:
        return [(M.LessonTime, M.LessonTime.branch_id.is_(None))]
    b = sc
    out = [(M.Faculty, _own(M.Faculty.branch_id, b)),
           (M.Auditorium, _own(M.Auditorium.branch_id, b)),
           (M.LessonTime, _own(M.LessonTime.branch_id, b)),
           (M.Order, _own(M.Order.branch_id, b)),
           (M.StudentGroup, or_(M.StudentGroup.faculty_id.in_(faculty_ids(b)), M.StudentGroup.faculty_id.is_(None))
            if b == 0 else M.StudentGroup.faculty_id.in_(faculty_ids(b))),
           (M.Student, M.Student.group_id.in_(group_ids(b))),
           (M.StudentMovement, M.StudentMovement.student_id.in_(student_ids(b))),
           (M.Grade, or_(M.Grade.group_id.in_(group_ids(b)),
                         and_(M.Grade.group_id.is_(None), M.Grade.student_id.in_(student_ids(b)))))]
    for name in ('GradeSheet', 'TimetableEntry', 'LoadRow', 'Workload', 'ScheduleSlot', 'Substitution', 'Attendance',
                 'JournalMark', 'LessonRecord', 'ThematicPlan', 'MarkHistory'):
        Model = getattr(M, name, None)
        if Model is not None and hasattr(Model, 'group_id'):
            out.append((Model, _in_groups(Model.group_id, b)))
    return out


_busy = __import__('threading').local()


def _do_orm_execute(st):
    if getattr(_busy, 'on', False) or not getattr(st, 'is_orm_statement', True):
        return
    if not (st.is_select or st.is_update or st.is_delete):
        return
    if st.is_select and (st.is_column_load or st.is_relationship_load):
        return
    _busy.on = True
    try:
        sc = scope()
    finally:
        _busy.on = False
    if sc is None:
        return
    st.statement = st.statement.options(*[with_loader_criteria(Model, crit, include_aliases=False,
                                                               propagate_to_loaders=False)
                                          for Model, crit in _criteria(sc)])


def _before_flush(sess, ctx, instances):
    """Новые отделения, аудитории, звонки, приказы и преподаватели сотрудника филиала — в его филиал."""
    sc = scope()
    if not isinstance(sc, int) or sc == 0 or isinstance(sc, bool):
        return
    import models as M
    for o in list(sess.new):
        if isinstance(o, (M.Faculty, M.Auditorium, M.LessonTime, M.Order)) and getattr(o, 'branch_id', None) is None:
            o.branch_id = sc
        elif isinstance(o, M.Teacher):
            sess.add(M.TeacherBranch(teacher=o, branch_id=sc))
        elif isinstance(o, M.User) and o.branch_id is None and (o.role or 'teacher') not in FREE_ROLES:
            o.branch_id = sc
        elif isinstance(o, M.StudentGroup) and o.faculty_id is None and o.faculty is None:
            # группа без отделения иначе ушла бы в головную организацию — кладём в первое отделение филиала
            with sess.no_autoflush:
                fid = sess.execute(select(_T_FAC.c.id).where(_T_FAC.c.branch_id == sc).order_by(_T_FAC.c.id).limit(1)).scalar()
            if fid:
                o.faculty_id = fid


# ── Справочники для страниц ───────────────────────────────────────────────────

def all_branches(active_only=False):
    from models import Branch
    q = Branch.query
    if active_only:
        q = q.filter(Branch.is_active.isnot(False))
    return q.order_by(Branch.sort_order, Branch.name).all()


def current():
    """Для шаблонов: включены ли филиалы, текущая область и её название."""
    out = {'on': False, 'scope': None, 'branch': None, 'label': '', 'locked': False, 'can_switch': False, 'list': []}
    try:
        if not enabled():
            return out
        from extensions import db
        from models import Branch
        sc = scope()
        out.update(on=True, scope=sc, locked=locked_branch_id() is not None, can_switch=can_switch())
        if out['can_switch'] or out['locked']:
            out['list'] = all_branches()
        if isinstance(sc, int) and sc > 0:
            out['branch'] = db.session.get(Branch, sc)
            out['label'] = out['branch'].name if out['branch'] else ''
        elif sc == 0:
            out['label'] = 'Головная организация'
        elif sc == ALL:
            out['label'] = 'Все филиалы'
    except Exception:
        return {'on': False, 'scope': None, 'branch': None, 'label': '', 'locked': False, 'can_switch': False, 'list': []}
    return out


def org_name():
    try:
        from utils.settings import get_setting
    except Exception:
        get_setting = None
    try:
        return str((get_setting and (get_setting('org_name') or get_setting('license_customer'))) or '')
    except Exception:
        return ''


def branch_of_group(group):
    try:
        return group.faculty.branch if group is not None and group.faculty is not None else None
    except Exception:
        return None


def doc_org(group=None, branch=None):
    """Шапка документа: организация и, для групп филиала, филиал с руководителем."""
    br = branch or branch_of_group(group)
    org = org_name()
    if br is None:
        return {'org': org, 'branch': '', 'head': '', 'head_position': '', 'address': ''}
    return {'org': org, 'branch': br.full_name or br.name, 'head': br.head_name or '',
            'head_position': br.head_position or 'Директор филиала', 'address': br.address or ''}


def teacher_ids_in(b):
    """Условие «преподаватель работает в филиале b» (b > 0): отмечен в карточке, его кафедра — в отделении филиала,
    ведёт нагрузку, расписание или ведомости групп филиала, куратор группы филиала."""
    import models as M
    tb = table('teacher_branches', column('teacher_id'), column('branch_id'))
    dep = table('departments', column('id'), column('faculty_id'))
    grp = table('student_groups', column('id'), column('curator_id'))
    G = group_ids(b)
    conds = [M.Teacher.id.in_(select(tb.c.teacher_id).where(tb.c.branch_id == b)),
             M.Teacher.department_id.in_(select(dep.c.id).where(dep.c.faculty_id.in_(faculty_ids(b)))),
             M.Teacher.id.in_(select(grp.c.curator_id).where(grp.c.id.in_(G)))]
    for name in ('load_rows', 'timetable_entries', 'grade_sheets'):
        t = table(name, column('teacher_id'), column('group_id'))
        conds.append(M.Teacher.id.in_(select(t.c.teacher_id).where(t.c.group_id.in_(G))))
    return or_(*conds)


def teacher_branch_names(teacher_ids):
    """{teacher_id: [названия филиалов]} — только отмеченные в карточках."""
    if not teacher_ids:
        return {}
    from models import Branch, TeacherBranch
    from extensions import db
    out = {}
    rows = db.session.query(TeacherBranch.teacher_id, Branch.name).join(Branch, Branch.id == TeacherBranch.branch_id) \
        .filter(TeacherBranch.teacher_id.in_(list(teacher_ids))).all()
    for tid, name in rows:
        out.setdefault(tid, []).append(name)
    return out


# ── Схема базы ───────────────────────────────────────────────────────────────

NEW_COLUMNS = [('users', 'branch_id'), ('faculties', 'branch_id'), ('auditoriums', 'branch_id'),
               ('lesson_times', 'branch_id'), ('orders', 'branch_id')]
RELAX_UNIQUE = [('faculties', 'name'), ('student_groups', 'name'), ('orders', 'order_number'),
                ('auditoriums', 'number'), ('lesson_times', 'lesson_number')]


def _unique_on(c, t, col):
    """[(имя индекса, origin)] уникальных индексов ровно по одной колонке col."""
    out = []
    for row in c.execute(f'PRAGMA index_list("{t}")').fetchall():
        name, uniq, origin = row[1], row[2], row[3] if len(row) > 3 else 'u'
        if not uniq:
            continue
        cols = [r[2] for r in c.execute(f'PRAGMA index_info("{name}")').fetchall()]
        if cols == [col]:
            out.append((name, origin))
    return out


def _ddl_without_unique(sql, col):
    new = re.sub(r',\s*UNIQUE\s*\(\s*["`\[]?' + re.escape(col) + r'["`\]]?\s*\)', '', sql, flags=re.I)
    new = re.sub(r'(["`\[]?\b' + re.escape(col) + r'\b["`\]]?\s+[A-Za-z]+(?:\s*\([^)]*\))?(?:\s+NOT\s+NULL)?)\s+UNIQUE\b',
                 r'\1', new, flags=re.I)
    return new


def relax_unique(conn, t, col, log=print):
    """Убирает уникальность колонки в SQLite: индекс — удаляет, ограничение в таблице — пересобирает таблицу
    (как в документации SQLite: новая таблица, копирование, замена). Данные и прочие индексы сохраняются."""
    c = conn
    if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone():
        return False
    if not _unique_on(c, t, col):
        return False
    old_iso = c.isolation_level
    c.isolation_level = None
    fk = c.execute('PRAGMA foreign_keys').fetchone()[0]
    c.execute('PRAGMA foreign_keys=OFF')
    try:
        c.execute('BEGIN IMMEDIATE')
        try:
            found = _unique_on(c, t, col)                  # другой процесс мог успеть
            for name, origin in found:
                if origin == 'c':
                    c.execute(f'DROP INDEX "{name}"')
            if any(origin != 'c' for _, origin in found):
                sql = c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone()[0]
                new = _ddl_without_unique(sql, col)
                if new == sql:
                    raise RuntimeError(f'не удалось убрать UNIQUE из {t}.{col}')
                tmp = f'_br_tmp_{t}'
                new = re.sub(r'^\s*CREATE\s+TABLE\s+["`\[]?' + re.escape(t) + r'["`\]]?', f'CREATE TABLE "{tmp}"', new,
                             count=1, flags=re.I)
                idx = [r[0] for r in c.execute("SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? "
                                               "AND sql IS NOT NULL", (t,)).fetchall()]
                n0 = c.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
                c.execute(f'DROP TABLE IF EXISTS "{tmp}"')
                c.execute(new)
                c.execute(f'INSERT INTO "{tmp}" SELECT * FROM "{t}"')
                n1 = c.execute(f'SELECT COUNT(*) FROM "{tmp}"').fetchone()[0]
                if n0 != n1:
                    raise RuntimeError(f'{t}: скопировано {n1} из {n0} строк')
                c.execute(f'DROP TABLE "{t}"')
                c.execute(f'ALTER TABLE "{tmp}" RENAME TO "{t}"')
                for s in idx:
                    c.execute(s)
            if _unique_on(c, t, col):
                raise RuntimeError(f'{t}.{col}: уникальность осталась')
            c.execute('COMMIT')
            log(f'филиалы: {t}.{col} — уникальность снята')
            return True
        except Exception:
            c.execute('ROLLBACK')
            raise
    finally:
        c.execute(f'PRAGMA foreign_keys={"ON" if fk else "OFF"}')
        c.isolation_level = old_iso


def ensure_schema(app):
    from extensions import db
    from sqlalchemy import inspect as insp
    import models as M
    with app.app_context():
        for Model in (M.Branch, M.TeacherBranch):
            try:
                Model.__table__.create(bind=db.engine, checkfirst=True)
            except Exception as e:                      # другой процесс успел создать
                if 'already exists' not in str(e).lower():
                    raise
        i = insp(db.engine)
        tables = set(i.get_table_names())
        have = {t: {c['name'] for c in i.get_columns(t)} for t, _ in NEW_COLUMNS if t in tables}
        with db.engine.connect() as c:
            for t, col in NEW_COLUMNS:
                if t in have and col not in have[t]:
                    try:
                        c.execute(db.text(f'ALTER TABLE {t} ADD COLUMN {col} INTEGER'))
                        c.commit()
                    except Exception as e:
                        if 'duplicate' not in str(e).lower():
                            raise
        if db.engine.dialect.name != 'sqlite':
            return
        raw = db.engine.raw_connection()
        try:
            conn = getattr(raw, 'driver_connection', None) or raw.dbapi_connection
            for t, col in RELAX_UNIQUE:
                try:
                    relax_unique(conn, t, col, log=app.logger.info)
                except Exception as e:
                    app.logger.warning(f'филиалы: уникальность {t}.{col} не снята: {e}')
        finally:
            raw.close()


# ── Подключение ──────────────────────────────────────────────────────────────

def init_app(app):
    from extensions import db
    try:
        ensure_schema(app)
    except Exception as e:
        app.logger.warning(f'филиалы: схема не обновлена: {e}')
    if not event.contains(db.session, 'do_orm_execute', _do_orm_execute):
        event.listen(db.session, 'do_orm_execute', _do_orm_execute)
    if not event.contains(db.session, 'before_flush', _before_flush):
        event.listen(db.session, 'before_flush', _before_flush)

    @app.context_processor
    def _branch_ctx():
        return {'branch_ctx': current(), 'doc_org': doc_org}

    from routes.branches import branches_bp
    app.register_blueprint(branches_bp)
