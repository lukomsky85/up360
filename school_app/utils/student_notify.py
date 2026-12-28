"""Вечерняя сводка студентам и родителям (3.7.33).

Раз в день, с 17:00 (первый запрос к системе после этого времени), каждому студенту со входом и каждому родителю —
одно уведомление в кабинете: новые оценки за день, новые домашние задания группы, замены и отмены пар
на ближайшую неделю. У кого подтверждена почта — ещё и письмо (облако: не больше MAX_MAIL_CLOUD писем в день,
чтобы осталось место для остальной почты учреждения).

Новое считается с момента прошлой сводки (system_settings.student_digest_since), но не дальше трёх суток назад;
оценки — только за занятия последних двух недель (повторный перенос из ММИС не превратится в лавину)."""
import threading
import time
from collections import OrderedDict, defaultdict
from datetime import date, datetime, timedelta, timezone

SEND_FROM_HOUR = 17
LAST_KEY = 'student_digest_last'        # день последней сводки (YYYY-MM-DD)
SINCE_KEY = 'student_digest_since'      # с какого момента собирать новое (UTC)
ON_KEY = 'student_digest_enabled'       # '0' — выключено
MARK_DAYS = 14
MAX_ITEMS = 8
MAX_MAIL_CLOUD = 100
MAX_MAIL_OWN = 1000
PAUSE = 2.5                             # облачная почта — не больше 30 писем в минуту


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _get(key):
    from extensions import db
    r = db.session.execute(db.text('SELECT value FROM system_settings WHERE key = :k'), {'k': key}).first()
    return r[0] if r else None


def _set(key, value, desc):
    from extensions import db
    res = db.session.execute(db.text('UPDATE system_settings SET value = :v WHERE key = :k'), {'k': key, 'v': value})
    if res.rowcount == 0:
        db.session.execute(db.text("INSERT INTO system_settings (key, value, value_type, category, description, is_public) "
                                   "VALUES (:k, :v, 'string', 'notifications', :d, 0)"), {'k': key, 'v': value, 'd': desc})
    db.session.commit()


def enabled():
    return (_get(ON_KEY) or '1') != '0'


def set_enabled(on):
    _set(ON_KEY, '1' if on else '0', 'Вечерняя сводка студентам и родителям')


def claim(code):
    """Атомарно отметить день. True — эта попытка первая (несколько воркеров не отправят сводку дважды)."""
    from sqlalchemy.exc import IntegrityError
    from extensions import db
    res = db.session.execute(db.text('UPDATE system_settings SET value = :w WHERE key = :k AND (value IS NULL OR value <> :w)'),
                             {'w': code, 'k': LAST_KEY})
    if res.rowcount == 1:
        db.session.commit()
        return True
    if db.session.execute(db.text('SELECT 1 FROM system_settings WHERE key = :k'), {'k': LAST_KEY}).first():
        db.session.rollback()
        return False
    try:
        db.session.execute(db.text("INSERT INTO system_settings (key, value, value_type, category, description, is_public) "
                                   "VALUES (:k, :w, 'string', 'notifications', 'День последней сводки студентам', 0)"),
                           {'k': LAST_KEY, 'w': code})
        db.session.commit()
        return True
    except IntegrityError:
        db.session.rollback()
        return False


def since_default(now=None):
    now = now or _utcnow()
    floor = now - timedelta(days=3)
    v = _get(SINCE_KEY)
    try:
        s = datetime.fromisoformat(v) if v else None
    except ValueError:
        s = None
    if s is None:
        return now - timedelta(days=1)
    return max(s.replace(tzinfo=None), floor)


# ── Что нового ───────────────────────────────────────────────────────────────

def _audience():
    """Студенты, которым есть кому писать: {student_id: {'group': id, 'name': ФИО, 'users': [(User, 'student'|'parent')]}}."""
    from extensions import db
    from models import User
    rows = db.session.execute(db.text('SELECT id, group_id, full_name, user_id FROM students WHERE user_id IS NOT NULL')).all()
    try:
        links = db.session.execute(db.text('SELECT student_id, user_id FROM parent_links')).all()
    except Exception:
        db.session.rollback()
        links = []
    uids = {r[3] for r in rows} | {u for _, u in links}
    users = {u.id: u for u in User.query.filter(User.id.in_(list(uids) or [0]), User.is_active == True).all()}  # noqa: E712
    out = {}
    for sid, gid, name, uid in rows:
        if uid in users and (users[uid].role_name or '') == 'student':
            out.setdefault(sid, {'group': gid, 'name': name, 'users': []})['users'].append((users[uid], 'student'))
    missing = {sid for sid, _ in links if sid not in out}
    if missing:
        for sid, gid, name in db.session.execute(db.text(
                f'SELECT id, group_id, full_name FROM students WHERE id IN ({",".join(str(int(i)) for i in missing)})')).all():
            out[sid] = {'group': gid, 'name': name, 'users': []}
    for sid, uid in links:
        if sid in out and uid in users and (users[uid].role_name or '') == 'parent':
            out[sid]['users'].append((users[uid], 'parent'))
    return {k: v for k, v in out.items() if v['users']}


def collect(since, today=None):
    """{student_id: {'marks': OrderedDict(предмет → [оценки]), 'homework': [...], 'subs': [...]}} — только у кого есть новое."""
    from extensions import db
    from models import JournalMark, LessonRecord, Subject
    today = today or date.today()
    aud = _audience()
    if not aud:
        return {}, aud
    groups = defaultdict(list)
    for sid, a in aud.items():
        groups[a['group']].append(sid)
    data = defaultdict(lambda: {'marks': OrderedDict(), 'homework': [], 'subs': []})
    q = (db.session.query(JournalMark.student_id, JournalMark.value, JournalMark.lesson_date, Subject.title)
         .outerjoin(Subject, Subject.id == JournalMark.subject_id)
         .filter(JournalMark.updated_at >= since, JournalMark.lesson_date >= today - timedelta(days=MARK_DAYS))
         .order_by(JournalMark.lesson_date, JournalMark.lesson_number))
    for sid, value, d, title in q.all():
        v = (value or '').strip()
        if sid in aud and v:
            data[sid]['marks'].setdefault(title or '—', []).append(v)
    q = (db.session.query(LessonRecord.group_id, LessonRecord.lesson_date, LessonRecord.homework, Subject.title)
         .outerjoin(Subject, Subject.id == LessonRecord.subject_id)
         .filter(LessonRecord.updated_at >= since, LessonRecord.homework.isnot(None), LessonRecord.homework != '',
                 LessonRecord.lesson_date >= today - timedelta(days=3), LessonRecord.lesson_date <= today + timedelta(days=14))
         .order_by(LessonRecord.lesson_date))
    for gid, d, hw, title in q.all():
        for sid in groups.get(gid, ()):
            data[sid]['homework'].append({'date': d, 'subject': title or '—', 'text': ' '.join(hw.split())[:160]})
    try:
        from models import Substitution
        from utils.substitutions import describe
        for sub in (Substitution.query.filter(Substitution.created_at >= since, Substitution.date >= today,
                                              Substitution.date <= today + timedelta(days=7))
                    .order_by(Substitution.date, Substitution.lesson_number).all()):
            for sid in groups.get(sub.group_id, ()):
                data[sid]['subs'].append(describe(sub))
    except Exception:
        db.session.rollback()
    return {k: v for k, v in data.items() if v['marks'] or v['homework'] or v['subs']}, aud


def _first_name(full_name):
    p = (full_name or '').split()
    return p[1] if len(p) > 1 else (p[0] if p else '')


def message(d):
    """Текст уведомления: одна строка на раздел."""
    from utils.student_portal import human_date
    parts = []
    if d['marks']:
        items = [f'{s} — {", ".join(v)}' for s, v in d['marks'].items()]
        parts.append('Оценки: ' + '; '.join(items[:MAX_ITEMS]) + (f' и ещё {len(items) - MAX_ITEMS}' if len(items) > MAX_ITEMS else ''))
    if d['homework']:
        items = [f'{h["subject"]} ({human_date(h["date"])})' for h in d['homework']]
        parts.append('Задания: ' + '; '.join(items[:MAX_ITEMS]) + (f' и ещё {len(items) - MAX_ITEMS}' if len(items) > MAX_ITEMS else ''))
    if d['subs']:
        parts.append('Изменения в расписании: ' + '; '.join(d['subs'][:4]) + (f' и ещё {len(d["subs"]) - 4}' if len(d['subs']) > 4 else ''))
    return '. '.join(parts)


def deliver(since, today=None, base_url='', mail=True, pause=None):
    """Уведомления в кабинете (и письма). → (уведомлений, писем)."""
    from extensions import db
    from models import Notification
    data, aud = collect(since, today)
    letters, notes = [], 0
    for sid, d in data.items():
        a = aud[sid]
        text = message(d)
        for u, kind in a['users']:
            title = 'Новое за день' if kind == 'student' else f'{_first_name(a["name"])}: новое за день'
            db.session.add(Notification(user_id=u.id, title=title[:100], message=text, type='info', link='/my/'))
            notes += 1
            if mail:
                letters.append((u, kind, a, d, title))
    db.session.commit()
    sent = _send_letters(letters, base_url, pause) if letters else 0
    return notes, sent


def _send_letters(letters, base_url, pause=None):
    from flask import render_template
    from utils.email import _is_cloud_plan, html_to_text, mail_ready, send_email
    from utils.email_confirm import is_confirmed
    from utils.student_portal import human_date
    if not mail_ready():
        return 0
    cap = MAX_MAIL_CLOUD if _is_cloud_plan() else MAX_MAIL_OWN
    todo = [x for x in letters if getattr(x[0], 'email', None) and is_confirmed(x[0])][:cap]
    sent = 0
    for i, (u, kind, a, d, title) in enumerate(todo):
        try:
            html = render_template('emails/student_digest.html', title=title, kind=kind, name=a['name'],
                                   first=_first_name(a['name']), d=d, human_date=human_date,
                                   link=(base_url or '').rstrip('/') + '/my/')
            if send_email(title, [u.email], html_body=html, text_body=html_to_text(html)):
                sent += 1
        except Exception:
            pass
        if i < len(todo) - 1:
            time.sleep(PAUSE if pause is None else pause)
    return sent


# ── Раз в день ───────────────────────────────────────────────────────────────

def maybe_daily(app, base_url='', now=None):
    """Из before_request: первый запрос после 17:00 запускает сводку в фоне. → True, если запущена."""
    now = now or datetime.now()
    if now.hour < SEND_FROM_HOUR:
        return False
    code = now.date().isoformat()
    if getattr(app, '_student_digest_day', None) == code:
        return False
    app._student_digest_day = code
    try:
        from utils.demo import is_demo
        if is_demo():
            return False
    except Exception:
        pass
    from extensions import db
    try:
        if not enabled() or not claim(code):
            return False
    except Exception:
        db.session.rollback()
        return False
    threading.Thread(target=run_daily, args=(app, base_url), name='student-digest', daemon=True).start()
    return True


def run_daily(app, base_url=''):
    with app.test_request_context('/', base_url=base_url or 'http://localhost'):
        from extensions import db
        try:
            now = _utcnow()
            since = since_default(now)
            _set(SINCE_KEY, now.isoformat(sep=' '), 'С какого момента собирать новое для сводки студентам')
            n, s = deliver(since, base_url=base_url)
            app.logger.info(f'Сводка студентам и родителям: уведомлений {n}, писем {s}')
        except Exception as e:
            db.session.rollback()
            app.logger.warning(f'Сводка студентам не отправлена: {e}')
