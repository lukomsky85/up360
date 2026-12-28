"""Сдача домашних заданий (3.7.34): студент прикладывает файл к заданию из журнала, преподаватель проверяет.

Работа — строка homework_submissions (одна на студента и занятие, повторная сдача заменяет файл, пока работа
не проверена). Файлы — в instance/uploads/homework/<id студента>/, под случайным именем; исходное имя хранится в базе.
Статусы: submitted — ждёт проверки, returned — на доработку (можно сдать заново), checked — проверена.
Проверяет преподаватель, который ведёт занятие (lesson_records.teacher_id), или администратор. Оценку можно сразу
поставить в журнал — только в пустую клетку, чужую оценку проверка не перезаписывает."""
import os
import uuid
from datetime import date, datetime, timedelta, timezone

from extensions import db

MAX_SIZE = 10 * 1024 * 1024
EXTS = {'pdf', 'doc', 'docx', 'odt', 'rtf', 'txt', 'md', 'xls', 'xlsx', 'ods', 'csv', 'ppt', 'pptx', 'odp',
        'jpg', 'jpeg', 'png', 'heic', 'webp', 'zip', '7z', 'rar',
        'py', 'java', 'c', 'cpp', 'h', 'cs', 'js', 'ts', 'html', 'css', 'sql', 'php', 'ipynb', 'dwg', 'dxf'}
LATE_DAYS = 30              # сдать можно до 30 дней после занятия
STATUS = {'submitted': 'ждёт проверки', 'returned': 'на доработку', 'checked': 'проверена'}
CHECKERS = ('teacher', 'department_head', 'admin')

_ready = False


def ensure():
    global _ready
    if _ready:
        return
    db.session.execute(db.text(
        'CREATE TABLE IF NOT EXISTS homework_submissions (id INTEGER PRIMARY KEY, lesson_record_id INTEGER NOT NULL, '
        'student_id INTEGER NOT NULL, file_name VARCHAR(255), stored_name VARCHAR(80), file_size INTEGER, comment TEXT, '
        "status VARCHAR(16) NOT NULL DEFAULT 'submitted', mark VARCHAR(4), teacher_comment TEXT, submitted_at DATETIME, "
        'checked_at DATETIME, checked_by INTEGER, UNIQUE (lesson_record_id, student_id))'))
    db.session.execute(db.text('CREATE INDEX IF NOT EXISTS ix_hw_sub_status ON homework_submissions (status)'))
    db.session.execute(db.text('CREATE INDEX IF NOT EXISTS ix_hw_sub_student ON homework_submissions (student_id)'))
    db.session.commit()
    _ready = True


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def folder():
    from flask import current_app
    return os.path.join(current_app.config['UPLOAD_FOLDER'], 'homework')


def path_of(row):
    return os.path.join(folder(), str(int(row['student_id'])), row['stored_name'])


def _fix(r):
    """Сырые строки SQLite → даты."""
    r = dict(r)
    for k in ('lesson_date',):
        if isinstance(r.get(k), str):
            try:
                r[k] = date.fromisoformat(r[k][:10])
            except ValueError:
                pass
    for k in ('submitted_at', 'checked_at'):
        if isinstance(r.get(k), str):
            try:
                r[k] = datetime.fromisoformat(r[k][:19])
            except ValueError:
                r[k] = None
    return r


def local(dt):
    """UTC из базы → местное время сервера."""
    return dt.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None) if dt else None


def _row(sql, **kw):
    ensure()
    r = db.session.execute(db.text(sql), kw).mappings().first()
    return _fix(r) if r else None


def get(sub_id):
    return _row('SELECT * FROM homework_submissions WHERE id = :i', i=sub_id)


def human_size(n):
    n = int(n or 0)
    return f'{n / 1024 / 1024:.1f} МБ'.replace('.', ',') if n >= 1024 * 1024 else f'{max(1, round(n / 1024))} КБ'


# ── Студент ──────────────────────────────────────────────────────────────────

def for_student(student_id, record_ids=None):
    """{id занятия: работа} студента (по списку занятий или все)."""
    ensure()
    rows = db.session.execute(db.text('SELECT * FROM homework_submissions WHERE student_id = :s'), {'s': student_id}).mappings().all()
    out = {r['lesson_record_id']: _fix(r) for r in rows}
    return {k: v for k, v in out.items() if record_ids is None or k in record_ids}


def recent(student_id, limit=10):
    """Последние работы студента с названием дисциплины и датой занятия."""
    ensure()
    rows = db.session.execute(db.text(
        'SELECT h.*, r.lesson_date, s.title AS subject FROM homework_submissions h JOIN lesson_records r ON r.id = h.lesson_record_id '
        'LEFT JOIN subjects s ON s.id = r.subject_id WHERE h.student_id = :s ORDER BY h.submitted_at DESC LIMIT :n'),
        {'s': student_id, 'n': limit}).mappings().all()
    return [_fix(r) for r in rows]


def can_submit(record, student, existing=None, today=None):
    """→ None или причина, почему сдать нельзя."""
    today = today or date.today()
    if not record or record.group_id != student.group_id or not (record.homework or '').strip():
        return 'Задание не найдено'
    if record.lesson_date < today - timedelta(days=LATE_DAYS):
        return f'Срок сдачи прошёл: работы принимаются {LATE_DAYS} дней после занятия'
    if existing and existing['status'] == 'checked':
        return 'Работа уже проверена — заменить её нельзя'
    return None


def _ext(name):
    return name.rsplit('.', 1)[-1].lower() if '.' in name else ''


def submit(student, record, upload, comment=''):
    """Сохранить работу. → (True, текст) или (False, причина)."""
    ensure()
    cur = _row('SELECT * FROM homework_submissions WHERE lesson_record_id = :r AND student_id = :s', r=record.id, s=student.id)
    why = can_submit(record, student, cur)
    if why:
        return False, why
    comment = (comment or '').strip()[:1000]
    name = os.path.basename((getattr(upload, 'filename', '') or '').replace('\\', '/')).strip()[:200]
    if not name:
        if not cur or not comment:
            return False, 'Выберите файл с работой'
        db.session.execute(db.text('UPDATE homework_submissions SET comment = :c WHERE id = :i'), {'c': comment, 'i': cur['id']})
        db.session.commit()
        return True, 'Комментарий сохранён'
    ext = _ext(name)
    if ext not in EXTS:
        return False, 'Такой тип файла не принимается. Подойдут документы, таблицы, презентации, картинки, архивы и файлы с кодом'
    stream = upload.stream
    stream.seek(0, os.SEEK_END)
    size = stream.tell()
    stream.seek(0)
    if size == 0:
        return False, 'Файл пустой'
    if size > MAX_SIZE:
        return False, f'Файл больше {MAX_SIZE // 1024 // 1024} МБ — уменьшите его или сожмите в архив'
    d = os.path.join(folder(), str(int(student.id)))
    os.makedirs(d, exist_ok=True)
    stored = f'{uuid.uuid4().hex}.{ext}'
    upload.save(os.path.join(d, stored))
    if cur:
        db.session.execute(db.text(
            "UPDATE homework_submissions SET file_name = :f, stored_name = :n, file_size = :z, comment = :c, status = 'submitted', "
            'submitted_at = :t WHERE id = :i'), {'f': name, 'n': stored, 'z': size, 'c': comment, 't': _now(), 'i': cur['id']})
    else:
        db.session.execute(db.text(
            'INSERT INTO homework_submissions (lesson_record_id, student_id, file_name, stored_name, file_size, comment, status, submitted_at) '
            "VALUES (:r, :s, :f, :n, :z, :c, 'submitted', :t)"),
            {'r': record.id, 's': student.id, 'f': name, 'n': stored, 'z': size, 'c': comment, 't': _now()})
    db.session.commit()
    if cur and cur.get('stored_name') and cur['stored_name'] != stored:
        try:
            os.remove(os.path.join(d, cur['stored_name']))
        except OSError:
            pass
    return True, 'Работа заменена — преподаватель увидит новый файл' if cur else 'Работа сдана — преподаватель увидит её в разделе «Работы»'


# ── Преподаватель ────────────────────────────────────────────────────────────

def can_check(user, record):
    role = user.role_name or ''
    if role == 'admin':
        return True
    return role in CHECKERS and bool(getattr(user, 'teacher_id', None)) and record is not None and record.teacher_id == user.teacher_id


def waiting_count(user):
    if not user or not getattr(user, 'teacher_id', None):
        return 0
    ensure()
    return db.session.execute(db.text(
        "SELECT COUNT(*) FROM homework_submissions h JOIN lesson_records r ON r.id = h.lesson_record_id "
        "WHERE h.status = 'submitted' AND r.teacher_id = :t"), {'t': user.teacher_id}).scalar() or 0


def queue(user, status='submitted', group_id=None, limit=300):
    """Работы для проверки: свои занятия (администратор — все)."""
    ensure()
    where, kw = [], {'n': limit}
    if (user.role_name or '') != 'admin':
        where.append('r.teacher_id = :t')
        kw['t'] = user.teacher_id or -1
    if status in STATUS:
        where.append('h.status = :st')
        kw['st'] = status
    if group_id:
        where.append('r.group_id = :g')
        kw['g'] = group_id
    sql = ('SELECT h.*, r.lesson_date, r.lesson_number, r.homework, r.topic, r.group_id, r.subject_id, s.title AS subject, '
           'g.name AS group_name, st.full_name AS student_name FROM homework_submissions h '
           'JOIN lesson_records r ON r.id = h.lesson_record_id JOIN students st ON st.id = h.student_id '
           'LEFT JOIN subjects s ON s.id = r.subject_id LEFT JOIN student_groups g ON g.id = r.group_id '
           + ('WHERE ' + ' AND '.join(where) if where else '') +
           (' ORDER BY h.submitted_at' if status == 'submitted' else ' ORDER BY COALESCE(h.checked_at, h.submitted_at) DESC') + ' LIMIT :n')
    return [_fix(r) for r in db.session.execute(db.text(sql), kw).mappings().all()]


def counts(user):
    ensure()
    kw, w = {}, ''
    if (user.role_name or '') != 'admin':
        w, kw['t'] = 'WHERE r.teacher_id = :t', user.teacher_id or -1
    rows = db.session.execute(db.text(
        f'SELECT h.status, COUNT(*) FROM homework_submissions h JOIN lesson_records r ON r.id = h.lesson_record_id {w} GROUP BY h.status'),
        kw).all()
    return {k: n for k, n in rows}


def check(sub_id, user, action, mark='', comment='', to_journal=False):
    """Проверить работу. action: checked | returned. → (True, текст) или (False, причина)."""
    from models import JournalMark, LessonRecord, Notification, Student
    from utils.journal import MARK_VALUES
    sub = get(sub_id)
    if not sub:
        return False, 'Работа не найдена'
    rec = db.session.get(LessonRecord, sub['lesson_record_id'])
    if not can_check(user, rec):
        return False, 'Эту работу проверяет преподаватель, который ведёт занятие'
    if action not in ('checked', 'returned'):
        return False, 'Неизвестное действие'
    mark = (mark or '').strip()
    if mark and mark not in MARK_VALUES:
        return False, 'Оценка: ' + ', '.join(MARK_VALUES)
    if action == 'returned':
        mark = ''
    comment = (comment or '').strip()[:2000]
    db.session.execute(db.text(
        'UPDATE homework_submissions SET status = :s, mark = :m, teacher_comment = :c, checked_at = :t, checked_by = :u WHERE id = :i'),
        {'s': action, 'm': mark or None, 'c': comment or None, 't': _now(), 'u': user.id, 'i': sub_id})
    note = ''
    if action == 'checked' and mark and to_journal:
        if not rec.lesson_number:
            note = ' В журнал не поставлена: у занятия не указан номер пары.'
        else:
            jm = JournalMark.query.filter_by(student_id=sub['student_id'], group_id=rec.group_id, subject_id=rec.subject_id,
                                             lesson_date=rec.lesson_date, lesson_number=rec.lesson_number).first()
            if jm and (jm.value or '').strip():
                note = f' В журнале у этого занятия уже стоит «{jm.value}» — оставлена.'
            elif jm:
                jm.value, jm.created_by = mark, user.id
                note = ' Оценка поставлена в журнал.'
            else:
                db.session.add(JournalMark(student_id=sub['student_id'], group_id=rec.group_id, subject_id=rec.subject_id,
                                           teacher_id=rec.teacher_id or getattr(user, 'teacher_id', None), lesson_date=rec.lesson_date,
                                           lesson_number=rec.lesson_number, value=mark, created_by=user.id))
                note = ' Оценка поставлена в журнал.'
    st = db.session.get(Student, sub['student_id'])
    from models import Subject
    sj = db.session.get(Subject, rec.subject_id)
    subj = sj.title if sj else 'задание'
    title = (f'Работа проверена: {subj}' + (f' — {mark}' if mark else '')) if action == 'checked' else f'Работа на доработку: {subj}'
    msg = comment or ('Посмотрите отметку в разделе «Задания».' if action == 'checked' else 'Исправьте и сдайте заново в разделе «Задания».')
    from utils.student_portal import parents_of, user_of
    targets = [u for u in [user_of(st.id) if st else None] + (parents_of(st.id) if st else []) if u and u.is_active]
    for u in targets:
        db.session.add(Notification(user_id=u.id, title=title[:100], message=msg[:1000], type='info', link='/my/homework'))
    db.session.commit()
    return True, ('Работа проверена.' if action == 'checked' else 'Работа возвращена на доработку.') + note
