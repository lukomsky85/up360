"""Еженедельная сводка куратору (3.2.99).

По каждой группе за неделю (пн–вс): пропуски, оценки, двойки, средний балл, академические задолженности
и студенты, на которых стоит обратить внимание. В понедельник с 7:00 сводка за прошлую неделю уходит
куратору: уведомлением в системе и письмом на подтверждённый email. Отправка выполняется один раз
за неделю на весь инстанс (отметка в system_settings захватывается атомарно — несколько воркеров
не пришлют сводку дважды). Выключается настройкой curator_digest_enabled.
"""
import threading
from collections import defaultdict
from datetime import date, datetime, timedelta

LAST_KEY = 'curator_digest_last'
ENABLED_KEY = 'curator_digest_enabled'
SEND_FROM_HOUR = 7
BAD_FINAL = {'2', 'неуд', 'неудовлетворительно', 'н/а', 'не зачтено', 'незачет', 'незачёт', 'не явился', 'неявка'}
RISK_ABSENT = 4           # пропущенных пар без уважительной причины за неделю
RISK_TWOS = 2             # двоек за неделю
RISK_AVG = 3.0            # средний балл за неделю ниже


def week_bounds(monday=None, today=None):
    """(понедельник, воскресенье) недели; по умолчанию — прошлой."""
    if monday is None:
        today = today or date.today()
        monday = today - timedelta(days=today.weekday() + 7)
    monday = monday - timedelta(days=monday.weekday())
    return monday, monday + timedelta(days=6)


def week_code(d):
    y, w, _ = d.isocalendar()
    return f'{y}-W{w:02d}'


def week_label(d_from, d_to):
    return f'{d_from:%d.%m} – {d_to:%d.%m.%Y}'


def enabled():
    from utils.settings import get_setting
    v = get_setting(ENABLED_KEY, True)
    return str(v).strip().lower() not in ('0', 'false', 'no', 'off', '')


def groups_for(user):
    """Группы, сводку которых пользователь может смотреть."""
    from models import StudentGroup
    from utils.journal import VIEW_ALL_ROLES
    if not user:
        return []
    q = StudentGroup.active().order_by(StudentGroup.name)
    if user.role_name in VIEW_ALL_ROLES:
        return q.all()
    if user.teacher_id:
        return q.filter(StudentGroup.curator_id == user.teacher_id).all()
    return []


def _num(v):
    try:
        return float(str(v).replace(',', '.'))
    except (TypeError, ValueError):
        return None


def _debts(student_ids):
    """Задолженности: последняя итоговая оценка по дисциплине в семестре — неудовлетворительная."""
    from models import Grade
    if not student_ids:
        return {}
    latest = {}
    for g in Grade.query.filter(Grade.student_id.in_(student_ids), Grade.grade.isnot(None), Grade.grade != '').order_by(Grade.grade_date, Grade.id).all():
        latest[(g.student_id, g.subject_id, g.semester, g.academic_year)] = g
    out = defaultdict(list)
    for (sid, subj, *_), g in latest.items():
        if (g.grade or '').strip().lower() in BAD_FINAL:
            out[sid].append(subj)
    return out


def build(group, d_from, d_to):
    """Сводка группы за период."""
    from models import Attendance, JournalMark, LessonRecord, Student, Subject
    students = (Student.query.filter_by(group_id=group.id)
                .filter((Student.status == 'active') | (Student.status.is_(None)))
                .order_by(Student.full_name).all())
    ids = [s.id for s in students]
    rows = {s.id: {'id': s.id, 'name': s.full_name, 'absent': 0, 'excused': 0, 'late': 0,
                   'marks': [], 'twos': 0, 'debts': []} for s in students}
    for a in Attendance.query.filter(Attendance.group_id == group.id, Attendance.lesson_date >= d_from,
                                     Attendance.lesson_date <= d_to).all():
        r = rows.get(a.student_id)
        if r and a.status in ('absent', 'excused', 'late'):
            r[a.status] += 1
    for m in JournalMark.query.filter(JournalMark.group_id == group.id, JournalMark.lesson_date >= d_from,
                                      JournalMark.lesson_date <= d_to).all():
        r = rows.get(m.student_id)
        n = _num(m.value)
        if r and n is not None:
            r['marks'].append(n)
            if n <= 2:
                r['twos'] += 1
    subj_names = {}
    debts = _debts(ids)
    if debts:
        subj_names = {s.id: s.title for s in Subject.query.filter(
            Subject.id.in_({x for v in debts.values() for x in v})).all()}
    out = []
    for r in rows.values():
        r['avg'] = round(sum(r['marks']) / len(r['marks']), 2) if r['marks'] else None
        r['count'] = len(r['marks'])
        r['debts'] = sorted(subj_names.get(x, f'#{x}') for x in debts.get(r['id'], []))
        why = []
        if r['absent'] >= RISK_ABSENT:
            why.append(f"{r['absent']} пропусков без уважительной причины")
        if r['twos'] >= RISK_TWOS:
            why.append(f"{r['twos']} двойки")
        if r['avg'] is not None and r['avg'] < RISK_AVG:
            why.append(f"средний балл {r['avg']:.2f}".replace('.', ','))
        if r['debts']:
            why.append('задолженности: ' + ', '.join(r['debts']))
        r['risk'] = why
        del r['marks']
        out.append(r)
    all_marks = [x for x in (JournalMark.query.with_entities(JournalMark.value).filter(
        JournalMark.group_id == group.id, JournalMark.lesson_date >= d_from, JournalMark.lesson_date <= d_to).all())]
    nums = [n for n in (_num(v) for (v,) in all_marks) if n is not None]
    lessons = LessonRecord.query.filter(LessonRecord.group_id == group.id, LessonRecord.lesson_date >= d_from,
                                        LessonRecord.lesson_date <= d_to).count()
    return {
        'group': group, 'from': d_from, 'to': d_to, 'label': week_label(d_from, d_to),
        'students': out, 'risk': [r for r in out if r['risk']],
        'lessons': lessons,
        'absent': sum(r['absent'] for r in out), 'excused': sum(r['excused'] for r in out),
        'late': sum(r['late'] for r in out),
        'marks': len(nums), 'twos': sum(1 for n in nums if n <= 2),
        'avg': round(sum(nums) / len(nums), 2) if nums else None,
        'debtors': sum(1 for r in out if r['debts']),
    }


def summary_text(d):
    avg = f"{d['avg']:.2f}".replace('.', ',') if d['avg'] is not None else '—'
    parts = [f"Группа {d['group'].name}, неделя {d['label']}: проведено пар {d['lessons']}, "
             f"пропусков {d['absent']} (по уважительной {d['excused']}, опозданий {d['late']}), "
             f"оценок {d['marks']}, двоек {d['twos']}, средний балл {avg}."]
    if d['risk']:
        parts.append('Обратить внимание: ' + '; '.join(f"{r['name']} — {', '.join(r['risk'])}" for r in d['risk'][:8])
                     + ('…' if len(d['risk']) > 8 else '') + '.')
    else:
        parts.append('Тревожных сигналов нет.')
    return ' '.join(parts)


def send_for_group(group, d_from, d_to, base_url=''):
    """Уведомление и письмо кураторам группы. Возвращает число получателей."""
    from extensions import db
    from models import Notification, User
    if not group.curator_id:
        return 0
    users = User.query.filter(User.teacher_id == group.curator_id, User.is_active == True).all()  # noqa: E712
    if not users:
        return 0
    d = build(group, d_from, d_to)
    text = summary_text(d)
    link = f'/curator/?group_id={group.id}&week={d_from.isoformat()}'
    title = f'Сводка куратора: {group.name}'
    for u in users:
        db.session.add(Notification(user_id=u.id, title=title[:100], message=text,
                                    type='warning' if d['risk'] else 'info', link=link))
    db.session.commit()
    try:
        from utils.email import send_template_email
        from utils.email_confirm import confirmed
        for u in confirmed(users):
            send_template_email('curator_digest', f"{title}, {d['label']}", [u.email], d=d,
                                link=(base_url.rstrip('/') + link) if base_url else '')
    except Exception:
        pass
    return len(users)


def send_all(d_from=None, d_to=None, base_url=''):
    """Сводки по всем группам с куратором. Возвращает (групп, получателей)."""
    from models import StudentGroup
    if d_from is None:
        d_from, d_to = week_bounds()
    groups = StudentGroup.active().filter(StudentGroup.curator_id.isnot(None)).order_by(StudentGroup.name).all()
    sent_groups = recipients = 0
    for g in groups:
        try:
            n = send_for_group(g, d_from, d_to, base_url)
        except Exception:
            from extensions import db
            db.session.rollback()
            n = 0
        if n:
            sent_groups += 1
            recipients += n
    return sent_groups, recipients


def claim(code):
    """Атомарно отметить неделю как отправленную. True — эта попытка первая."""
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError
    from extensions import db
    res = db.session.execute(text('UPDATE system_settings SET value = :w WHERE key = :k AND (value IS NULL OR value <> :w)'),
                             {'w': code, 'k': LAST_KEY})
    if res.rowcount == 1:
        db.session.commit()
        return True
    exists = db.session.execute(text('SELECT 1 FROM system_settings WHERE key = :k'), {'k': LAST_KEY}).first()
    if exists:
        db.session.rollback()
        return False
    try:
        db.session.execute(text("INSERT INTO system_settings (key, value, value_type, category, description, is_public) "
                                "VALUES (:k, :w, 'string', 'notifications', 'Неделя последней сводки кураторам', 0)"),
                           {'k': LAST_KEY, 'w': code})
        db.session.commit()
        return True
    except IntegrityError:
        db.session.rollback()
        return False


def maybe_send_weekly(app, base_url='', now=None):
    """Вызывается из before_request. Отправка — в фоне, чтобы не задерживать запрос."""
    now = now or datetime.now()
    if now.weekday() == 0 and now.hour < SEND_FROM_HOUR:
        return False
    code = week_code(now.date())
    if getattr(app, '_curator_digest_week', None) == code:
        return False
    app._curator_digest_week = code
    try:
        if not enabled() or not claim(code):
            return False
    except Exception:
        from extensions import db
        db.session.rollback()
        return False

    threading.Thread(target=run_send, args=(app, base_url), name='curator-digest', daemon=True).start()
    return True


def run_send(app, base_url=''):
    """Отправка в фоне. 3.7.17: письма собираются шаблонами, которым нужен контекст запроса (меню, пользователь) —
    без него каждое письмо падало с «Working outside of request context», а неделя считалась отправленной."""
    with app.test_request_context('/', base_url=base_url or 'http://localhost'):
        try:
            g, n = send_all(base_url=base_url)
            app.logger.info(f'Сводка кураторам за прошлую неделю: групп {g}, получателей {n}')
            return g, n
        except Exception as e:
            app.logger.warning(f'Сводка кураторам не отправлена: {e}')
            return 0, 0
