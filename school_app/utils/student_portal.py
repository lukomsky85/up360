"""Личный кабинет студента (3.7.25): только своё — расписание группы, оценки и пропуски, домашние задания,
зачётка. Входы студентам выдают администратор, деканат/заведующий отделением и методист.

Связь «студент ↔ учётная запись» — колонка students.user_id (добавляется при запуске).
3.7.33: вход для родителя — роль «parent», тот же кабинет только для чтения; связь в таблице parent_links
(один вход родителя может видеть нескольких детей)."""
import secrets
from collections import OrderedDict, defaultdict
from datetime import date, datetime, timedelta

from extensions import db

ROLE = 'student'
PARENT = 'parent'
VIEWERS = (ROLE, PARENT)
CHILD_KEY = 'parent_child_id'          # в сессии родителя: чей кабинет открыт
ISSUERS = ('admin', 'dean', 'methodist')
ALLOWED_PREFIXES = ('student.', 'auth.', 'account.', 'notifications.')
ALLOWED = {'static', 'demo.demo_login'}
STAFF_ENDPOINTS = {'student.accounts', 'student.accounts_action', 'student.digest_toggle'}
DAYS = ['Понедельник', 'Вторник', 'Среда', 'Четверг', 'Пятница', 'Суббота', 'Воскресенье']
DAYS_SHORT = ['пн', 'вт', 'ср', 'чт', 'пт', 'сб', 'вс']
MONTHS_GEN = ['января', 'февраля', 'марта', 'апреля', 'мая', 'июня', 'июля', 'августа', 'сентября', 'октября', 'ноября', 'декабря']
NUM_MARKS = {'5', '4', '3', '2', '1'}
BAD_FINALS = {'2', 'неуд', 'неудовлетворительно', 'незачет', 'не зачтено', 'н/я', 'неявка', 'не явился'}


def human_date(d):
    return f'{d.day} {MONTHS_GEN[d.month - 1]}'


# ── Схема и роль ─────────────────────────────────────────────────────────────

def ensure_schema_now(logger=None):
    """Колонка students.user_id и роль «студент» в текущей базе (нужен контекст приложения).
    → True, если таблица студентов есть и всё на месте."""
    try:
        cols = [r[1] for r in db.session.execute(db.text('PRAGMA table_info(students)'))]
        if not cols:
            return False
        if 'user_id' not in cols:
            db.session.execute(db.text('ALTER TABLE students ADD COLUMN user_id INTEGER'))
            db.session.execute(db.text('CREATE INDEX IF NOT EXISTS ix_students_user_id ON students (user_id)'))
        db.session.execute(db.text('CREATE TABLE IF NOT EXISTS parent_links (id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, '
                                   'student_id INTEGER NOT NULL, created_at DATETIME, UNIQUE (user_id, student_id))'))
        db.session.execute(db.text('CREATE INDEX IF NOT EXISTS ix_parent_links_student ON parent_links (student_id)'))
        from models import Role
        for name, desc in ((ROLE, 'Личный кабинет: расписание, оценки, задания, зачётка'),
                           (PARENT, 'Кабинет родителя: оценки, пропуски, расписание и задания своего ребёнка')):
            if not Role.query.filter_by(name=name).first():
                r = Role(name=name)
                if hasattr(r, 'description'):
                    r.description = desc
                db.session.add(r)
        db.session.commit()
        return True
    except Exception as e:
        db.session.rollback()
        if logger is not None:
            logger.warning(f'Кабинет студента: схема не обновлена: {e}')
        return False


def ensure_schema(app):
    with app.app_context():
        return ensure_schema_now(app.logger)


def student_of(user_id):
    from models import Student
    r = db.session.execute(db.text('SELECT id FROM students WHERE user_id=:u ORDER BY id DESC LIMIT 1'), {'u': user_id}).first()
    return db.session.get(Student, r[0]) if r else None


def user_of(student_id):
    from models import User
    r = db.session.execute(db.text('SELECT user_id FROM students WHERE id=:s'), {'s': student_id}).first()
    return db.session.get(User, r[0]) if r and r[0] else None


# ── Родители ─────────────────────────────────────────────────────────────────

def children_of(user_id):
    """Дети, к которым привязан вход родителя (в порядке привязки)."""
    from models import Student
    ids = [r[0] for r in db.session.execute(db.text('SELECT student_id FROM parent_links WHERE user_id=:u ORDER BY id'),
                                            {'u': user_id}).all()]
    if not ids:
        return []
    by = {s.id: s for s in Student.query.filter(Student.id.in_(ids)).all()}
    return [by[i] for i in ids if i in by]


def parents_of(student_id):
    from models import User
    ids = [r[0] for r in db.session.execute(db.text('SELECT user_id FROM parent_links WHERE student_id=:s ORDER BY id'),
                                            {'s': student_id}).all()]
    return User.query.filter(User.id.in_(ids)).all() if ids else []


def viewed_student(user_id, role, chosen=None):
    """Чей кабинет открыт: студенту — свой, родителю — выбранного ребёнка (по умолчанию первого)."""
    if role == ROLE:
        return student_of(user_id)
    if role == PARENT:
        kids = children_of(user_id)
        return next((k for k in kids if k.id == chosen), kids[0] if kids else None)
    return None


def link_parent(user_id, student_id):
    """Привязать ребёнка к входу родителя. → True, если связи ещё не было."""
    if db.session.execute(db.text('SELECT 1 FROM parent_links WHERE user_id=:u AND student_id=:s'),
                          {'u': user_id, 's': student_id}).first():
        return False
    db.session.execute(db.text('INSERT INTO parent_links (user_id, student_id, created_at) VALUES (:u, :s, :t)'),
                       {'u': user_id, 's': student_id, 't': datetime.now()})
    return True


def create_parent_account(student):
    """Вход родителя для студента: логин «<логин по ФИО>.rod», стартовый пароль. → (логин, пароль)."""
    from models import Role, User
    base = _login_base(student.full_name) + '.rod'
    login, n = base, 1
    while User.query.filter(db.func.lower(User.username) == login.lower()).first():
        n += 1
        login = f'{base}{n}'
    pwd = _password()
    role = Role.query.filter_by(name=PARENT).first()
    u = User(username=login, full_name=f'Родитель: {student.full_name}'[:100], role=PARENT,
             role_id=role.id if role else None, is_active=True)
    if hasattr(User, 'must_change_password'):
        u.must_change_password = True
    if hasattr(User, 'branch_id'):
        u.branch_id = _branch_of(student)
    u.set_password(pwd)
    db.session.add(u)
    db.session.flush()
    link_parent(u.id, student.id)
    return login, pwd


# ── Входы студентам ──────────────────────────────────────────────────────────

def _password():
    return ''.join(secrets.choice('abcdefghjkmnpqrstuvwxyzABCDEFGHJKMNPQRSTUVWXYZ23456789') for _ in range(10))


def _branch_of(student):
    try:
        g = student.group
        return g.faculty.branch_id if g and g.faculty else None
    except Exception:
        return None


def _login_base(full_name):
    try:
        from utils.teacher_profile import login_for
        return login_for(full_name)
    except Exception:
        return 'student'


def create_account(student):
    """Учётная запись студента со стартовым паролем (сменить при первом входе). → (логин, пароль)."""
    from models import Role, User
    base = _login_base(student.full_name)
    login, n = base, 1
    while User.query.filter(db.func.lower(User.username) == login.lower()).first():
        n += 1
        login = f'{base}{n}'
    pwd = _password()
    role = Role.query.filter_by(name=ROLE).first()
    branch = _branch_of(student)
    u = User(username=login, full_name=student.full_name, role=ROLE, role_id=role.id if role else None, is_active=True)
    if hasattr(User, 'must_change_password'):
        u.must_change_password = True
    if hasattr(User, 'branch_id'):
        u.branch_id = branch
    u.set_password(pwd)
    db.session.add(u)
    db.session.flush()
    db.session.execute(db.text('UPDATE students SET user_id=:u WHERE id=:s'), {'u': u.id, 's': student.id})
    return login, pwd


def accounts_for_group(group_id):
    from models import Student, User
    rows = []
    links = dict(db.session.execute(db.text('SELECT id, user_id FROM students WHERE group_id=:g'), {'g': group_id}).all())
    users = {u.id: u for u in User.query.filter(User.id.in_([v for v in links.values() if v] or [0])).all()}
    par = defaultdict(list)
    if links:
        for sid, login, active in db.session.execute(db.text(
                'SELECT p.student_id, u.username, u.is_active FROM parent_links p JOIN users u ON u.id = p.user_id '
                'JOIN students s ON s.id = p.student_id WHERE s.group_id = :g ORDER BY p.id'), {'g': group_id}).all():
            par[sid].append({'login': login, 'active': bool(active)})
    for s in Student.query.filter_by(group_id=group_id).order_by(Student.full_name).all():
        u = users.get(links.get(s.id))
        rows.append({'student': s, 'user': u, 'parents': par.get(s.id, []),
                     'state': 'none' if not u else ('blocked' if not u.is_active else ('new' if getattr(u, 'must_change_password', False) else 'ok')),
                     'last_login': getattr(u, 'last_login', None) if u else None})
    return rows


# ── Данные кабинета ──────────────────────────────────────────────────────────

def _times():
    from models import LessonTime
    out = {}
    for lt in LessonTime.query.filter(LessonTime.is_active.isnot(False)).all():
        out.setdefault(lt.lesson_number, ((lt.start_time or '')[:5], (lt.end_time or '')[:5]))
    return out


def _hm(t):
    if t is None:
        return ''
    return t.strftime('%H:%M') if hasattr(t, 'strftime') else str(t)[:5]


def lessons(group_id, d0, d1):
    """Занятия группы с d0 по d1 включительно: [{date, number, start, end, subject, teacher, room, kind, homework, topic}]."""
    from models import Auditorium, ClassType, LessonRecord, Subject, Teacher, TimetableEntry
    q = (db.session.query(TimetableEntry, Subject.title, Teacher.name, Auditorium.number, Auditorium.building, ClassType.name)
         .outerjoin(Subject, Subject.id == TimetableEntry.subject_id)
         .outerjoin(Teacher, Teacher.id == TimetableEntry.teacher_id)
         .outerjoin(Auditorium, Auditorium.id == TimetableEntry.auditorium_id)
         .outerjoin(ClassType, ClassType.id == TimetableEntry.class_type_id)
         .filter(TimetableEntry.group_id == group_id, TimetableEntry.lesson_date >= d0, TimetableEntry.lesson_date <= d1)
         .order_by(TimetableEntry.lesson_date, TimetableEntry.lesson_number))
    recs = {(r.lesson_date, r.lesson_number, r.subject_id): r for r in
            LessonRecord.query.filter(LessonRecord.group_id == group_id, LessonRecord.lesson_date >= d0,
                                      LessonRecord.lesson_date <= d1).all()}
    tm = _times()
    out = []
    for e, subj, teacher, room, building, kind in q.all():
        st, en = _hm(e.start_time), _hm(e.end_time)
        if not st and e.lesson_number in tm:
            st, en = tm[e.lesson_number]
        rec = recs.get((e.lesson_date, e.lesson_number, e.subject_id))
        out.append({'date': e.lesson_date, 'number': e.lesson_number, 'start': st, 'end': en, 'subject': subj or '—',
                    'teacher': teacher or '', 'room': (f'{room}' + (f', {building}' if building else '')) if room else '',
                    'kind': kind or '', 'homework': (rec.homework or '').strip() if rec else '',
                    'topic': (rec.topic or '').strip() if rec else '', 'subject_id': e.subject_id})
    return out


def _status(lesson, now):
    if lesson['date'] != now.date() or not lesson['start'] or not lesson['end']:
        return 'past' if lesson['date'] < now.date() else 'future'
    cur = now.strftime('%H:%M')
    if cur >= lesson['end']:
        return 'past'
    if cur >= lesson['start']:
        return 'now'
    return 'future'


def week(group_id, offset=0, today=None):
    today = today or date.today()
    mon = today - timedelta(days=today.weekday()) + timedelta(weeks=offset)
    sun = mon + timedelta(days=6)
    items = lessons(group_id, mon, sun)
    now = datetime.now()
    days = []
    for i in range(7):
        d = mon + timedelta(days=i)
        ls = [dict(x, status=_status(x, now)) for x in items if x['date'] == d]
        if ls or i < 6:
            days.append({'date': d, 'name': DAYS[i], 'label': human_date(d), 'today': d == today, 'lessons': ls})
    return {'mon': mon, 'sun': sun, 'days': days, 'offset': offset,
            'title': f'{human_date(mon)} — {human_date(sun)}', 'count': len(items)}


def marks(student, d0, d1):
    """По дисциплинам: оценки с датами, контрольные, средний балл (контрольные ×2), пропуски."""
    from models import Attendance, JournalMark, LessonRecord, Subject
    from utils.journal import weighted_average, ABSENCE_CODES
    gid = student.group_id
    ctrl = {(r.subject_id, r.lesson_date, r.lesson_number) for r in
            LessonRecord.query.filter(LessonRecord.group_id == gid, LessonRecord.is_control.is_(True),
                                      LessonRecord.lesson_date >= d0, LessonRecord.lesson_date <= d1).all()}
    subj = {}
    for m in (JournalMark.query.filter(JournalMark.student_id == student.id, JournalMark.lesson_date >= d0,
                                       JournalMark.lesson_date <= d1).order_by(JournalMark.lesson_date, JournalMark.lesson_number).all()):
        s = subj.setdefault(m.subject_id, {'marks': [], 'abs': defaultdict(int)})
        s['marks'].append({'date': m.lesson_date, 'value': (m.value or '').strip(), 'control': (m.subject_id, m.lesson_date, m.lesson_number) in ctrl,
                           'comment': (m.comment or '').strip()})
    for a in (Attendance.query.filter(Attendance.student_id == student.id, Attendance.lesson_date >= d0,
                                      Attendance.lesson_date <= d1).all()):
        if a.status in ABSENCE_CODES:
            subj.setdefault(a.subject_id, {'marks': [], 'abs': defaultdict(int)})['abs'][a.status] += 1
    titles = dict(db.session.query(Subject.id, Subject.title).filter(Subject.id.in_([k for k in subj if k] or [0])).all())
    rows = []
    for sid, s in subj.items():
        avg = weighted_average([(m['value'], 2 if m['control'] else 1) for m in s['marks'] if m['value'] in NUM_MARKS])
        rows.append({'subject_id': sid, 'title': titles.get(sid, '—'), 'marks': s['marks'], 'avg': avg,
                     'absent': s['abs'].get('absent', 0), 'excused': s['abs'].get('excused', 0), 'late': s['abs'].get('late', 0),
                     'risk': avg is not None and avg < 3})
    rows.sort(key=lambda r: r['title'].lower())
    allv = [(m['value'], 2 if m['control'] else 1) for r in rows for m in r['marks'] if m['value'] in NUM_MARKS]
    return {'rows': rows, 'avg': weighted_average(allv), 'absent': sum(r['absent'] for r in rows),
            'excused': sum(r['excused'] for r in rows), 'late': sum(r['late'] for r in rows)}


def record_book(student):
    """Зачётка: итоговые оценки из ведомостей по учебным годам и семестрам."""
    from models import Grade, GradeSheet, Subject, Teacher
    q = (db.session.query(Grade, Subject.title, Teacher.name, GradeSheet.exam_type, GradeSheet.semester, GradeSheet.academic_year,
                          GradeSheet.exam_date, GradeSheet.status)
         .outerjoin(GradeSheet, GradeSheet.id == Grade.grade_sheet_id)
         .outerjoin(Subject, Subject.id == db.func.coalesce(Grade.subject_id, GradeSheet.subject_id))
         .outerjoin(Teacher, Teacher.id == db.func.coalesce(Grade.teacher_id, GradeSheet.teacher_id))
         .filter(Grade.student_id == student.id))
    terms = OrderedDict()
    debts = []
    for g, subj, teacher, ex, sem, year, exam_date, status in q.all():
        val = (g.grade or '').strip()
        if not val:
            continue
        year = year or g.academic_year or ''
        sem = sem or g.semester or ''
        key = (year, str(sem))
        row = {'subject': subj or g.course_topic or '—', 'teacher': teacher or '', 'form': ex or g.exam_type or '', 'grade': val,
               'date': exam_date or g.grade_date, 'bad': val.lower() in BAD_FINALS}
        terms.setdefault(key, []).append(row)
        if row['bad']:
            debts.append(dict(row, year=year, semester=sem))
    out = []
    for (year, sem), rows in sorted(terms.items(), key=lambda x: (x[0][0], x[0][1]), reverse=True):
        rows.sort(key=lambda r: r['subject'].lower())
        nums = [int(r['grade']) for r in rows if r['grade'] in NUM_MARKS]
        out.append({'year': year, 'semester': sem, 'rows': rows, 'avg': round(sum(nums) / len(nums), 2) if nums else None})
    return {'terms': out, 'debts': debts}


def homework(group_id, today=None):
    """Задания: занятия с ДЗ за последние 7 дней и вперёд на 14."""
    from models import LessonRecord, Subject
    today = today or date.today()
    q = (db.session.query(LessonRecord, Subject.title).outerjoin(Subject, Subject.id == LessonRecord.subject_id)
         .filter(LessonRecord.group_id == group_id, LessonRecord.lesson_date >= today - timedelta(days=7),
                 LessonRecord.lesson_date <= today + timedelta(days=14), LessonRecord.homework.isnot(None),
                 LessonRecord.homework != '')
         .order_by(LessonRecord.lesson_date.desc(), LessonRecord.lesson_number))
    return [{'id': r.id, 'date': r.lesson_date, 'subject': t or '—', 'text': r.homework.strip(), 'topic': (r.topic or '').strip(),
             'label': human_date(r.lesson_date)} for r, t in q.limit(40).all()]


def home(student, today=None):
    from utils.study_year import period_range
    today = today or date.today()
    now = datetime.now()
    todays = [dict(x, status=_status(x, now)) for x in lessons(student.group_id, today, today)]
    nxt_day = None
    if not todays or all(x['status'] == 'past' for x in todays):
        for i in range(1, 8):
            ls = lessons(student.group_id, today + timedelta(days=i), today + timedelta(days=i))
            if ls:
                nxt_day = {'date': today + timedelta(days=i), 'label': f'{DAYS[(today + timedelta(days=i)).weekday()].lower()}, '
                                                                        f'{human_date(today + timedelta(days=i))}', 'lessons': ls}
                break
    code, label, d0, d1 = period_range(None, today)
    mk = marks(student, d0, d1)
    recent = sorted(((m['date'], r['title'], m['value'], m['control']) for r in mk['rows'] for m in r['marks']
                     if m['value'] and m['date'] >= today - timedelta(days=14)), reverse=True)[:8]
    rb = record_book(student)
    return {'today': todays, 'next_day': nxt_day, 'period': label, 'avg': mk['avg'], 'absent': mk['absent'],
            'excused': mk['excused'], 'recent': [{'date': d, 'label': human_date(d), 'subject': s, 'value': v, 'control': c}
                                                for d, s, v, c in recent],
            'debts': rb['debts'], 'homework': homework(student.group_id, today)[:5], 'date_label': f'{DAYS[today.weekday()]}, {human_date(today)}'}


# ── Подключение ──────────────────────────────────────────────────────────────

def init_app(app):
    state = {'ok': ensure_schema(app)}

    @app.before_request
    def _student_schema():
        """3.7.27: если при запуске базы ещё не было (новая установка, сброс демо) — доделываем при первом запросе."""
        if not state['ok']:
            state['ok'] = ensure_schema_now(app.logger)
        return None

    @app.before_request
    def _student_digest():
        """3.7.33: вечерняя сводка студентам и родителям — первый запрос после 17:00, раз в день."""
        from flask import request
        ep = request.endpoint or ''
        if app.testing or not ep or ep == 'static' or ep.endswith('.static'):
            return None
        try:
            from utils import student_notify
            student_notify.maybe_daily(app, base_url=request.host_url)
        except Exception as e:                       # сводка не должна мешать работе
            app.logger.warning(f'Сводка студентам: {e}')
        return None

    @app.before_request
    def _student_only():
        """Студент и родитель видят только кабинет: любые другие разделы ведут на его главную."""
        from flask import redirect, request, session, url_for
        if (session.get('role_name') or '') not in VIEWERS:
            return None
        ep = request.endpoint or ''
        if ep in ALLOWED or ep.endswith('.static') or (ep.startswith(ALLOWED_PREFIXES) and ep not in STAFF_ENDPOINTS):
            return None
        if request.is_json or request.path.startswith('/api/'):
            from flask import jsonify
            return jsonify({'success': False, 'message': 'Недоступно в кабинете студента'}), 403
        return redirect(url_for('student.home'))
