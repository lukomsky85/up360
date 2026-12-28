"""Панель методиста (3.3.3): что требует внимания, выполнение нагрузки семестра, КТП, ближайшие события.

Каждый блок собирается отдельно; ошибка в одном не мешает открыть панель.
"""
from datetime import date, timedelta

LOOKBACK_DAYS = 14
BEHIND_PP = 15          # отставание от графика, при котором преподаватель попадает в «внимание», п. п.


def _semester(today):
    from utils.journal import period_range
    from utils.ktp import current_semester
    code, label, d_from, d_to = period_range(None, today)
    sem, year = current_semester(today)
    total = max(1, (d_to - d_from).days + 1)
    passed = min(total, max(0, (today - d_from).days + 1))
    return {'code': code, 'label': label, 'from': d_from, 'to': d_to, 'ktp_sem': sem, 'ktp_year': year,
            'elapsed': round(passed * 100 / total)}


def load(today):
    """Выполнение нагрузки семестра по преподавателям: от самых отстающих."""
    from utils import hours as H
    s = _semester(today)
    rows = [t for t in H.load_status(s['code'], s['from'], s['to'], None, today=today) if t['plan']]
    for t in rows:
        t['behind'] = s['elapsed'] - (t['percent'] or 0)
    rows.sort(key=lambda t: (-(t['behind']), t['name']))
    plan, fact = sum(t['plan'] for t in rows), sum(t['fact'] for t in rows)
    return {'rows': rows, 'plan': plan, 'fact': fact, 'percent': round(fact * 100 / plan) if plan else None,
            'elapsed': s['elapsed'], 'label': s['label'],
            'behind': [t for t in rows if t['behind'] >= BEHIND_PP]}


def ktp(today):
    """Сколько пар (группа, дисциплина) семестра с КТП: утверждено, на проверке, на доработке, без КТП."""
    from extensions import db
    from models import ThematicPlan, TimetableEntry, Workload
    s = _semester(today)
    # те же пары, что на странице КТП: нагрузка + расписание + уже созданные КТП
    pairs = set(db.session.query(Workload.group_id, Workload.subject_id)
                .filter(Workload.group_id.isnot(None), Workload.subject_id.isnot(None)).distinct().all())
    pairs |= set(db.session.query(TimetableEntry.group_id, TimetableEntry.subject_id).distinct().all())
    pairs = {(g, x) for g, x in pairs if g and x}
    plans = ThematicPlan.query.filter_by(semester=s['ktp_sem'], academic_year=s['ktp_year']).all()
    by = {(p.group_id, p.subject_id): p.status for p in plans}
    counts = {'approved': 0, 'review': 0, 'returned': 0, 'draft': 0, 'none': 0}
    for key in pairs | set(by):
        counts[by.get(key, 'none') if by.get(key, 'none') in counts else 'draft'] += 1
    counts['total'] = sum(counts.values())
    return counts


def unfilled(today):
    """Прошедшие пары без темы в журнале, по всем преподавателям, за две недели учебного периода."""
    from models import LessonRecord, Substitution
    from utils.substitutions import day_entries
    from utils.teacher_home import _days_off
    s = _semester(today)
    d_from, d_to = max(s['from'], today - timedelta(days=LOOKBACK_DAYS)), today - timedelta(days=1)
    if d_to < d_from:
        return 0
    off = _days_off(d_from, d_to)
    done = {(r.group_id, r.subject_id, r.lesson_date, r.lesson_number or 0)
            for r in LessonRecord.query.filter(LessonRecord.lesson_date >= d_from, LessonRecord.lesson_date <= d_to).all()
            if (r.topic or '').strip()}
    try:
        cancel = {(x.group_id, x.date, x.lesson_number) for x in Substitution.query.filter(
            Substitution.date >= d_from, Substitution.date <= d_to, Substitution.kind == 'cancel').all()}
    except Exception:
        cancel = set()
    n, d = 0, d_from
    while d <= d_to:
        if d not in off:
            for e in day_entries(d):
                num = e.lesson_number or 0
                if (e.group_id, d, num) not in cancel and (e.group_id, e.subject_id, d, num) not in done:
                    n += 1
        d += timedelta(days=1)
    return n


def no_load_teachers(today):
    """Преподаватели без нагрузки в текущем семестре."""
    from models import Teacher, Workload
    from utils.ktp import semester_matches
    code = _semester(today)['code']
    with_load = {w.teacher_id for w in Workload.query.all() if w.teacher_id and semester_matches(w.semester, code)}
    return [t for t in Teacher.query.order_by(Teacher.name).all() if t.id not in with_load]


def todo(today, ld, kt):
    from flask import url_for
    items = []
    if kt and kt['review']:
        items.append({'tone': 'warn', 'count': kt['review'], 'text': 'КТП ждут проверки',
                      'href': url_for('ktp.index', status='review')})
    if kt and kt['none']:
        items.append({'tone': 'info', 'count': kt['none'], 'text': 'дисциплин без КТП на этот семестр',
                      'href': url_for('ktp.index', status='none')})
    if ld and ld['behind']:
        names = ', '.join(t['name'] for t in ld['behind'][:3]) + ('…' if len(ld['behind']) > 3 else '')
        items.append({'tone': 'bad', 'count': len(ld['behind']),
                      'text': f'отстают от графика нагрузки больше чем на {BEHIND_PP} п. п.', 'sub': names,
                      'href': url_for('hours.load')})
    try:
        n = unfilled(today)
        if n:
            items.append({'tone': 'warn', 'count': n, 'text': 'занятий без темы в журналах за две недели',
                          'href': url_for('journal.index')})
    except Exception:
        from extensions import db
        db.session.rollback()
    try:
        nl = no_load_teachers(today)
        if nl:
            items.append({'tone': 'info', 'count': len(nl), 'text': 'преподавателей без нагрузки в этом семестре',
                          'sub': ', '.join(t.name for t in nl[:3]) + ('…' if len(nl) > 3 else ''),
                          'href': url_for('methodist.workload_list')})
    except Exception:
        from extensions import db
        db.session.rollback()
    try:
        from models import Substitution
        n = Substitution.query.filter_by(date=today).count()
        if n:
            items.append({'tone': 'info', 'count': n, 'text': 'замен и отмен на сегодня',
                          'href': url_for('substitutions.index')})
    except Exception:
        from extensions import db
        db.session.rollback()
    return items


def build(today=None):
    import logging
    from extensions import db
    today = today or date.today()
    out = {'semester': None, 'load': None, 'ktp': None, 'todo': None}
    for key, fn in (('semester', lambda: _semester(today)), ('load', lambda: load(today)), ('ktp', lambda: ktp(today))):
        try:
            out[key] = fn()
        except Exception as e:
            logging.getLogger(__name__).warning(f'панель методиста, блок {key}: {e}')
            db.session.rollback()
    try:
        out['todo'] = todo(today, out['load'], out['ktp'])
    except Exception as e:
        logging.getLogger(__name__).warning(f'панель методиста, блок todo: {e}')
        db.session.rollback()
    return out
