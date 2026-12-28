"""Ведение журнала (3.7.31): кто из преподавателей заполняет журнал, а кто нет, и напоминания.

Занятие считается заполненным, если в журнале у него есть тема или хотя бы одна отметка (оценка, пропуск).
Учитываются прошедшие пары по расписанию с заменами: отменённые не считаются, пара на замене — у заменяющего.

Напоминания: по понедельникам с 8:00 преподавателю, у которого есть незаполненные пары за прошлые
две недели, — уведомление в системе и письмо на подтверждённую почту; деканату и администратору — сводка,
кто не ведёт журнал. Один раз в неделю на весь инстанс (отметка в system_settings захватывается атомарно).
Выключается настройкой journal_remind_enabled (переключатель на странице «Ведение журнала»)."""
import threading
import time
from collections import defaultdict
from datetime import date, datetime, timedelta

LAST_KEY = 'journal_remind_last'
ENABLED_KEY = 'journal_remind_enabled'
SEND_FROM_HOUR = 8
WINDOW_DAYS = 14
PAUSE = 2.5                       # между письмами: облачная почта — не больше 30 в минуту
MAX_LETTERS = 150                 # и 200 в сутки на учреждение
VIEW_ROLES = ('admin', 'dean', 'methodist', 'department_head')


def enabled():
    from utils.settings import get_setting
    v = get_setting(ENABLED_KEY, True)
    return str(v).strip().lower() not in ('0', 'false', 'no', 'off', '')


def set_enabled(on):
    from extensions import db
    from models import SystemSetting
    r = SystemSetting.query.filter_by(key=ENABLED_KEY).first()
    if not r:
        r = SystemSetting(key=ENABLED_KEY, category='notifications', description='Еженедельные напоминания о журнале')
        db.session.add(r)
    r.value, r.value_type = ('true' if on else 'false'), 'bool'
    db.session.commit()
    try:
        from utils.settings import SettingsManager
        SettingsManager._cache.clear()
    except Exception:
        pass


def window(days=WINDOW_DAYS, today=None):
    """(с, по) — прошедшие дни текущего учебного периода, не больше days дней назад."""
    from utils.journal import period_range
    today = today or date.today()
    p_from = period_range(None, today)[2]
    return max(p_from, today - timedelta(days=days)), today - timedelta(days=1)


def scan(d_from, d_to):
    """{teacher_id: {'due': пар, 'filled': заполнено, 'missing': [пары без записей]}} за период."""
    from extensions import db
    from models import JournalMark, LessonRecord, Substitution
    from utils.substitutions import day_entries
    from utils.teacher_home import _days_off, WEEKDAYS
    out = defaultdict(lambda: {'due': 0, 'filled': 0, 'missing': []})
    if d_to < d_from:
        return out
    done = set()
    for g, s, d, n in db.session.query(LessonRecord.group_id, LessonRecord.subject_id, LessonRecord.lesson_date,
                                       LessonRecord.lesson_number).filter(
            LessonRecord.lesson_date >= d_from, LessonRecord.lesson_date <= d_to,
            db.func.trim(db.func.coalesce(LessonRecord.topic, '')) != ''):
        done.add((g, s, d, n or 0))
    for g, s, d, n in db.session.query(JournalMark.group_id, JournalMark.subject_id, JournalMark.lesson_date,
                                       JournalMark.lesson_number).filter(
            JournalMark.lesson_date >= d_from, JournalMark.lesson_date <= d_to).distinct():
        done.add((g, s, d, n or 0))
    off = _days_off(d_from, d_to)
    d = d_from
    while d <= d_to:
        if d not in off:
            subs = {(x.group_id, x.lesson_number): x for x in Substitution.query.filter(Substitution.date == d).all()}
            for e in day_entries(d):
                sub = subs.get((e.group_id, e.lesson_number))
                if sub is not None and sub.kind == 'cancel':
                    continue
                tid, sid = e.teacher_id, e.subject_id
                if sub is not None and sub.new_teacher_id and sub.new_teacher_id != e.teacher_id:
                    tid, sid = sub.new_teacher_id, sub.lesson_subject_id
                key = (e.group_id, sid, d, e.lesson_number or 0)
                st = out[tid]
                st['due'] += 1
                if key in done:
                    st['filled'] += 1
                else:
                    st['missing'].append({'date': d, 'label': f'{d:%d.%m}, {WEEKDAYS[d.weekday()][:2]}',
                                          'number': e.lesson_number or 0, 'group_id': e.group_id, 'subject_id': sid,
                                          'group': e.group.name if e.group else '—'})
        d += timedelta(days=1)
    for st in out.values():
        st['missing'].sort(key=lambda p: (p['date'], p['number']), reverse=True)
    return out


def table(viewer, days=WINDOW_DAYS, today=None):
    """Строки страницы «Ведение журнала» для того, кто смотрит. Заведующий — только своя кафедра."""
    from models import Teacher, User
    from utils import people as P
    d_from, d_to = window(days, today)
    data = scan(d_from, d_to)
    q = Teacher.query
    if viewer.role_name == 'department_head' and viewer.teacher_id:
        me = Teacher.query.get(viewer.teacher_id)
        if me and me.department_id:
            q = q.filter(Teacher.department_id == me.department_id)
    teachers = {t.id: t for t in q.all()}
    accounts = {u.teacher_id: u for u in User.query.filter(User.teacher_id.in_(list(teachers) or [0])).all()}
    rows = []
    for tid, st in data.items():
        t = teachers.get(tid)
        if t is None or st['due'] == 0:
            continue
        u = accounts.get(tid)
        pct = round(st['filled'] * 100 / st['due'])
        by_day = []                                       # 3.7.51: незаполненное по дням — «17.11, вт: ИСП-21, ИСП-22 ×2»
        for m in st['missing']:
            if not by_day or by_day[-1]['date'] != m['date']:
                by_day.append({'date': m['date'], 'label': m['label'], 'groups': {}})
            g = by_day[-1]['groups']
            g[m['group']] = g.get(m['group'], 0) + 1
        for x in by_day:
            x['groups'] = sorted(x['groups'].items())
            x['n'] = sum(c for _g, c in x['groups'])
        rows.append({'t': t, 'u': u, 'due': st['due'], 'filled': st['filled'], 'miss': st['due'] - st['filled'],
                     'pct': pct, 'missing': st['missing'][:5], 'by_day': by_day, 'state': P.state(u),
                     'dept': t.department.name if t.department else '',
                     'email_ok': bool(u and u.email and getattr(u, 'email_confirmed_at', None))})
    rows.sort(key=lambda r: (-r['miss'], r['pct'], r['t'].name))
    total_due = sum(r['due'] for r in rows)
    total_filled = sum(r['filled'] for r in rows)
    return {'rows': rows, 'from': d_from, 'to': d_to, 'days': days,
            'due': total_due, 'filled': total_filled, 'pct': round(total_filled * 100 / total_due) if total_due else None,
            'lagging': sum(1 for r in rows if r['miss']), 'never': sum(1 for r in rows if r['state'] in ('none', 'new'))}


# ── письма ──────────────────────────────────────────────────────────────────

def _teacher_letter(u, st, d_from, d_to, base_url):
    from flask import render_template
    from utils.email import html_to_text
    link = base_url.rstrip('/') + '/journal/'
    parts = (u.full_name or '').split()
    call = ' '.join(parts[1:3]) if len(parts) >= 3 else (u.full_name or u.username)
    html = render_template('emails/journal_remind.html', name=call, miss=len(st['missing']), due=st['due'],
                           pairs=st['missing'][:10], more=max(0, len(st['missing']) - 10),
                           period=f'{d_from:%d.%m} – {d_to:%d.%m}', link=link,
                           guide='https://up-360.ru/guide#teacher-journal')
    return f'Журнал: не заполнено занятий — {len(st["missing"])}', html, html_to_text(html)


def remind_teachers(teacher_ids=None, base_url='', today=None, pause=None):
    """Уведомление в системе всем, у кого есть пробелы; письмо — тем, у кого подтверждена почта.
    teacher_ids — только эти (кнопка «Напомнить»). → (уведомлений, писем)."""
    from extensions import db
    from models import Notification, User
    from utils.email import send_email
    from utils.email_confirm import is_confirmed
    d_from, d_to = window(today=today)
    data = scan(d_from, d_to)
    ids = [tid for tid, st in data.items() if st['missing'] and (teacher_ids is None or tid in teacher_ids)]
    users = User.query.filter(User.teacher_id.in_(ids or [0]), User.is_active == True).all()  # noqa: E712
    notes, letters = 0, []
    for u in users:
        st = data[u.teacher_id]
        db.session.add(Notification(user_id=u.id, title='Журнал: есть незаполненные занятия'[:100],
                                    message=f'За {d_from:%d.%m} – {d_to:%d.%m} без темы и отметок: {len(st["missing"])} '
                                            f'из {st["due"]}. Последнее — {st["missing"][0]["label"]}, {st["missing"][0]["group"]}.',
                                    type='warning', link='/journal/'))
        notes += 1
        if is_confirmed(u):
            letters.append((u.email,) + _teacher_letter(u, st, d_from, d_to, base_url))
    db.session.commit()
    sent = 0
    for i, (addr, subj, html, text) in enumerate(letters[:MAX_LETTERS]):
        try:
            if send_email(subj, [addr], html_body=html, text_body=text):
                sent += 1
        except Exception:
            pass
        if i < len(letters) - 1:
            time.sleep(PAUSE if pause is None else pause)
    return notes, sent


def send_dean_summary(base_url='', today=None):
    """Сводка деканату и администратору: уведомление + письмо на подтверждённую почту. → получателей."""
    from flask import render_template
    from extensions import db
    from models import Notification, User
    from utils.email import html_to_text, send_email
    from utils.email_confirm import confirmed
    users = [u for u in User.query.filter(User.is_active == True).all() if (u.role_name or '') in ('dean', 'admin')]  # noqa: E712
    if not users:
        return 0
    data = table(users[0], today=today)
    if not data['rows']:
        return 0
    lag = [r for r in data['rows'] if r['miss']][:15]
    msg = (f'Заполнено {data["filled"]} из {data["due"]} занятий ({data["pct"]}%). '
           f'С пробелами — {data["lagging"]} преподавателей, ни разу не входили — {data["never"]}.')
    for u in users:
        db.session.add(Notification(user_id=u.id, title='Ведение журнала за две недели', message=msg,
                                    type='warning' if data['lagging'] else 'info', link='/journal-watch/'))
    db.session.commit()
    html = render_template('emails/journal_summary.html', d=data, lag=lag, msg=msg,
                           link=base_url.rstrip('/') + '/journal-watch/')
    for u in confirmed(users):
        try:
            send_email(f'Ведение журнала: заполнено {data["pct"]}%', [u.email], html_body=html, text_body=html_to_text(html))
        except Exception:
            pass
        time.sleep(PAUSE)
    return len(users)


# ── раз в неделю ───────────────────────────────────────────────────────────

def week_code(d):
    y, w, _ = d.isocalendar()
    return f'{y}-W{w:02d}'


def claim(code):
    """Атомарно отметить неделю. True — эта попытка первая (как в сводке кураторам)."""
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError
    from extensions import db
    res = db.session.execute(text('UPDATE system_settings SET value = :w WHERE key = :k AND (value IS NULL OR value <> :w)'),
                             {'w': code, 'k': LAST_KEY})
    if res.rowcount == 1:
        db.session.commit()
        return True
    if db.session.execute(text('SELECT 1 FROM system_settings WHERE key = :k'), {'k': LAST_KEY}).first():
        db.session.rollback()
        return False
    try:
        db.session.execute(text("INSERT INTO system_settings (key, value, value_type, category, description, is_public) "
                                "VALUES (:k, :w, 'string', 'notifications', 'Неделя последних напоминаний о журнале', 0)"),
                           {'k': LAST_KEY, 'w': code})
        db.session.commit()
        return True
    except IntegrityError:
        db.session.rollback()
        return False


def maybe_weekly(app, base_url='', now=None):
    """Из before_request: в понедельник с 8:00 (или позже на неделе, если в понедельник никто не заходил)."""
    now = now or datetime.now()
    if now.weekday() == 0 and now.hour < SEND_FROM_HOUR:
        return False
    code = week_code(now.date())
    if getattr(app, '_journal_remind_week', None) == code:
        return False
    app._journal_remind_week = code
    try:
        from utils.demo import is_demo
        if is_demo():
            return False
    except Exception:
        pass
    try:
        if not enabled() or not claim(code):
            return False
    except Exception:
        from extensions import db
        db.session.rollback()
        return False
    threading.Thread(target=run_weekly, args=(app, base_url), name='journal-remind', daemon=True).start()
    return True


def run_weekly(app, base_url=''):
    with app.test_request_context('/', base_url=base_url or 'http://localhost'):
        try:
            n, s = remind_teachers(base_url=base_url)
            k = send_dean_summary(base_url=base_url)
            app.logger.info(f'Напоминания о журнале: уведомлений {n}, писем {s}; сводка деканату: {k}')
        except Exception as e:
            from extensions import db
            db.session.rollback()
            app.logger.warning(f'Напоминания о журнале не отправлены: {e}')
