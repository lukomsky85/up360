"""Замены и отмены пар (3.2.99).

Замена привязана к паре группы на конкретную дату. Заменяющий получает доступ к журналу этой группы,
проведённая пара засчитывается ему в табеле часов, замена видна в публичном расписании.
Все функции, которые вызываются из журнала и табеля, безопасны до миграции: таблицы нет — замен нет.
"""
from datetime import date, timedelta

WEEKDAYS = ['понедельник', 'вторник', 'среда', 'четверг', 'пятница', 'суббота', 'воскресенье']


def _safe(default):
    def deco(fn):
        def wrap(*a, **k):
            try:
                return fn(*a, **k)
            except Exception:
                from extensions import db
                try:
                    db.session.rollback()
                except Exception:
                    pass
                return default() if callable(default) else default
        wrap.__name__ = fn.__name__
        return wrap
    return deco


def _odd_week(d):
    """Нечётная ли неделя: первая неделя учебного периода — нечётная (как при расстановке дат КТП)."""
    from utils.journal import period_range
    d_from = period_range(None, d)[2]
    first_monday = d_from - timedelta(days=d_from.weekday())
    return ((d - first_monday).days // 7) % 2 == 0


def day_entries(d, group_id=None, teacher_id=None):
    """Пары расписания на дату: повторяющиеся (с учётом чётности недели) и разовые."""
    from models import TimetableEntry
    q = TimetableEntry.query
    if group_id:
        q = q.filter_by(group_id=group_id)
    if teacher_id:
        q = q.filter_by(teacher_id=teacher_id)
    odd = _odd_week(d)
    out = []
    for e in q.all():
        if e.is_recurring:
            if e.day_of_week != d.isoweekday():
                continue
            wt = e.week_type or 'both'
            if wt != 'both' and (wt == 'odd') != odd:
                continue
        elif e.lesson_date != d:
            continue
        out.append(e)
    return sorted(out, key=lambda e: (e.lesson_number or 0, e.group.name if e.group else ''))


@_safe(None)
def find(group_id, d, number):
    from models import Substitution
    return Substitution.query.filter_by(group_id=group_id, date=d, lesson_number=number).first()


@_safe(set)
def busy_teachers(d, number):
    """Кто из преподавателей занят в эту дату и пару (с учётом уже назначенных замен)."""
    from models import Substitution
    subs = Substitution.query.filter_by(date=d, lesson_number=number).all()
    freed = {(s.group_id, s.teacher_id) for s in subs}
    busy = {e.teacher_id for e in day_entries(d) if e.lesson_number == number and (e.group_id, e.teacher_id) not in freed}
    busy |= {s.new_teacher_id for s in subs if s.kind == 'replace' and s.new_teacher_id}
    return {t for t in busy if t}


@_safe(None)
def teacher_for_lesson(group_id, subject_id, d, number):
    """Заменяющий преподаватель для занятия журнала или None."""
    s = find(group_id, d, number)
    if s and s.kind == 'replace' and s.new_teacher_id and s.lesson_subject_id == subject_id:
        return s.new_teacher_id
    return None


@_safe(set)
def recent_pairs(teacher_id, days=45):
    """(группа, дисциплина), которые преподаватель недавно вёл или скоро ведёт на замене — для доступа к журналу."""
    from models import Substitution
    if not teacher_id:
        return set()
    since = date.today() - timedelta(days=days)
    return {(s.group_id, s.lesson_subject_id) for s in Substitution.query.filter(
        Substitution.new_teacher_id == teacher_id, Substitution.kind == 'replace', Substitution.date >= since).all()}


@_safe(list)
def upcoming(group_id=None, teacher_id=None, days=7, today=None):
    """Замены на ближайшие дни для публичного расписания."""
    from models import Substitution
    today = today or date.today()
    q = Substitution.query.filter(Substitution.date >= today, Substitution.date <= today + timedelta(days=days))
    if group_id:
        q = q.filter(Substitution.group_id == group_id)
    if teacher_id:
        q = q.filter((Substitution.teacher_id == teacher_id) | (Substitution.new_teacher_id == teacher_id))
    return q.order_by(Substitution.date, Substitution.lesson_number).all()


def apply_to_lessons(sub, previous_teacher_id=None):
    """Уже проведённое занятие в журнале переписывается на заменяющего (или обратно при удалении замены)."""
    from models import LessonRecord
    lr = LessonRecord.query.filter_by(group_id=sub.group_id, subject_id=sub.lesson_subject_id,
                                      lesson_date=sub.date, lesson_number=sub.lesson_number).first()
    if not lr:
        return
    if sub.kind == 'replace' and sub.new_teacher_id:
        lr.teacher_id = sub.new_teacher_id
    elif previous_teacher_id and lr.teacher_id == previous_teacher_id:
        lr.teacher_id = sub.teacher_id


def describe(sub):
    subj = (sub.new_subject or sub.subject)
    subj_name = getattr(subj, 'title', None) or getattr(subj, 'name', '') if subj else ''
    when = f'{sub.date:%d.%m.%Y} ({WEEKDAYS[sub.date.weekday()]}), {sub.lesson_number} пара'
    group = sub.group.name if sub.group else ''
    if sub.kind == 'cancel':
        return f'{when}: у группы {group} пара «{subj_name}» отменена'
    who = sub.new_teacher.name if sub.new_teacher else '—'
    return f'{when}: группа {group}, «{subj_name}» — ведёт {who}'


def notify(sub, action='created'):
    """Уведомления: заменяющему, заменяемому, куратору группы. В системе и письмом (на подтверждённый email)."""
    from extensions import db
    from models import Notification, User, StudentGroup
    teacher_ids = {sub.new_teacher_id, sub.teacher_id}
    g = db.session.get(StudentGroup, sub.group_id)
    if g and g.curator_id:
        teacher_ids.add(g.curator_id)
    users = User.query.filter(User.teacher_id.in_([t for t in teacher_ids if t]), User.is_active == True).all()  # noqa: E712
    title = {'created': 'Замена в расписании', 'deleted': 'Замена отменена'}.get(action, 'Замена в расписании')
    if sub.kind == 'cancel' and action == 'created':
        title = 'Пара отменена'
    text = describe(sub)
    if action == 'deleted':
        text = 'Замена снята, пара идёт по расписанию: ' + text
    if sub.reason:
        text += f'. Причина: {sub.reason}'
    for u in users:
        db.session.add(Notification(user_id=u.id, title=title[:100], message=text, type='warning', link='/substitutions/'))
    db.session.commit()
    try:
        from flask import url_for
        from utils.email import send_template_email
        from utils.email_confirm import confirmed
        to = [u.email for u in confirmed(users)]
        if to:
            send_template_email('admin_notification', f'{title} — {sub.date:%d.%m}', to, title=title, message=text,
                                notif_type='warning', link=url_for('substitutions.index', _external=True))
    except Exception:
        pass
