"""История изменений оценок и пропусков (3.2.98).

Слушатель сессии SQLAlchemy: при каждом сохранении смотрит, какие оценки журнала (JournalMark),
отметки посещаемости (Attendance) и оценки ведомостей (Grade) создаются, меняются или удаляются,
и пишет строку в mark_history — кто, когда, с какого значения на какое. Ловит все пути изменения:
журнал, модуль посещаемости, ведомости, перенос занятия, импорт.
Массовые удаления через query.delete() слушатель не видит — в коде журнала они заменены на поштучные.
"""
from datetime import datetime, timezone

from sqlalchemy import event, inspect as sa_inspect

_registered = False
ABSENCE_RU = {'present': 'был', 'absent': 'н', 'excused': 'у', 'late': 'оп'}


def _who():
    """(user_id, имя, ip) того, кто сейчас работает с системой; вне запроса — «система»."""
    try:
        from flask import has_request_context, session, request, g
        if not has_request_context():
            return None, 'система', None
        cached = getattr(g, '_mark_history_who', None)
        if cached:
            return cached
        uid = session.get('user_id')
        name = session.get('username') or ''
        if uid:
            from extensions import db
            from models import User
            u = db.session.get(User, uid)                    # вызывается под no_autoflush
            if u is not None and getattr(u, 'full_name', None):
                name = f'{u.full_name} ({u.username})'
        g._mark_history_who = (uid, name or 'неизвестно', request.remote_addr)
        return g._mark_history_who
    except Exception:
        return None, 'система', None


def _old(obj, attr):
    """Прежнее значение изменённого поля или None, если поле не менялось."""
    h = sa_inspect(obj).attrs[attr].history
    return h.deleted[0] if h.deleted else None


def _student_name(sess, sid):
    from models import Student
    if not sid:
        return None
    s = sess.get(Student, sid)
    return s.full_name if s else None


def _rows(sess):
    from models import JournalMark, Attendance, Grade
    out = []

    def add(kind, o, old, new, **extra):
        if (old or None) == (new or None):
            return
        sid = getattr(o, 'student_id', None)
        row = dict(kind=kind, student_id=sid, student_name=_student_name(sess, sid),
                   group_id=getattr(o, 'group_id', None), subject_id=getattr(o, 'subject_id', None),
                   lesson_date=getattr(o, 'lesson_date', None), lesson_number=getattr(o, 'lesson_number', None),
                   grade_sheet_id=getattr(o, 'grade_sheet_id', None),
                   old_value=None if old is None else str(old)[:40], new_value=None if new is None else str(new)[:40])
        row.update(extra)
        out.append(row)

    for o in list(sess.new):
        if isinstance(o, JournalMark):
            add('mark', o, None, o.value)
        elif isinstance(o, Attendance):
            add('absence', o, 'present', o.status or 'present')
        elif isinstance(o, Grade):
            add('grade', o, None, o.grade)
    for o in list(sess.dirty):
        if not isinstance(o, (JournalMark, Attendance, Grade)) or not sess.is_modified(o, include_collections=False):
            continue
        if isinstance(o, (JournalMark, Attendance)):
            od, on = _old(o, 'lesson_date'), _old(o, 'lesson_number')
            if od is not None or on is not None:              # занятие перенесли на другую дату или пару
                was_d = od if od is not None else o.lesson_date
                was_n = on if on is not None else o.lesson_number
                add('move', o, f'{was_d:%d.%m.%Y} · {was_n} пара' if was_d else str(was_n),
                    f'{o.lesson_date:%d.%m.%Y} · {o.lesson_number} пара' if o.lesson_date else str(o.lesson_number))
        if isinstance(o, JournalMark):
            old = _old(o, 'value')
            if old is not None:
                add('mark', o, old, o.value)
        elif isinstance(o, Attendance):
            old = _old(o, 'status')
            if old is not None:
                add('absence', o, old, o.status)
        elif isinstance(o, Grade):
            old = _old(o, 'grade')
            if old is not None:
                add('grade', o, old, o.grade)
    for o in list(sess.deleted):
        if isinstance(o, JournalMark):
            add('mark', o, o.value, None)
        elif isinstance(o, Attendance):
            add('absence', o, o.status, 'present')
        elif isinstance(o, Grade):
            add('grade', o, o.grade, None)
    return out


_table = {'ok': False, 'checked': 0.0}


def _table_ready(sess):
    """Есть ли таблица mark_history. Если миграцию ещё не выполнили — историю не пишем, оценки сохраняются."""
    import time
    if _table['ok']:
        return True
    if time.time() - _table['checked'] < 300:
        return False
    _table['checked'] = time.time()
    try:
        _table['ok'] = sa_inspect(sess.get_bind()).has_table('mark_history')
    except Exception:
        _table['ok'] = False
    return _table['ok']


def _before_flush(sess, flush_context, instances):
    try:
        from models import MarkHistory
        if not _table_ready(sess):
            return
        with sess.no_autoflush:
            rows = _rows(sess)
            if not rows:
                return
            uid, name, ip = _who()
            now = datetime.now(timezone.utc)
            for r in rows:
                sess.add(MarkHistory(user_id=uid, user_name=name[:200], ip_address=ip, created_at=now, **r))
    except Exception as e:                                   # история не должна мешать ставить оценки
        try:
            from flask import current_app
            current_app.logger.warning(f'mark_history: {e}')
        except Exception:
            pass


def init_app(app):
    global _registered
    if _registered:
        return
    from extensions import db
    from models import JournalMark, Attendance, Grade
    # active_history: прежнее значение подгружается из БД и тогда, когда объект «устарел» после commit
    # (иначе изменение 4→5 у такого объекта не видно — история получила бы пустое «было»)
    for attr in (JournalMark.value, JournalMark.lesson_date, JournalMark.lesson_number,
                 Attendance.status, Attendance.lesson_date, Attendance.lesson_number, Grade.grade):
        event.listen(attr, 'set', _noop_set, active_history=True)
    event.listen(db.session, 'before_flush', _before_flush)
    _registered = True


def _noop_set(target, value, oldvalue, initiator):
    return value


def describe(value, kind):
    """Значение для показа: оценки как есть, отметки — н/у/оп/был."""
    if value in (None, ''):
        return '—'
    if kind == 'absence':
        return ABSENCE_RU.get(value, value)
    return value
