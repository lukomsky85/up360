"""Главная диспетчера (3.3.5): сегодняшний день, накладки в расписании, замены, группы без расписания.

Накладка — два повторяющихся занятия в один день и пару, которые делят преподавателя, аудиторию или группу,
и при этом идут в одну и ту же неделю (обе недели / одна и та же чётная или нечётная).
"""
from collections import defaultdict
from datetime import date, timedelta

DAYS_RU = {1: 'пн', 2: 'вт', 3: 'ср', 4: 'чт', 5: 'пт', 6: 'сб', 7: 'вс'}


def _weeks_overlap(a, b):
    a, b = a or 'both', b or 'both'
    return a == 'both' or b == 'both' or a == b


def conflicts():
    """Список накладок: вид (преподаватель/аудитория/группа), день, пара, кто/что, две записи."""
    from models import TimetableEntry
    slots = defaultdict(list)
    for e in TimetableEntry.query.filter(TimetableEntry.is_recurring == True).all():  # noqa: E712
        if e.day_of_week and e.lesson_number:
            slots[(e.day_of_week, e.lesson_number)].append(e)
    out, seen = [], set()
    for (day, num), es in sorted(slots.items()):
        for i, a in enumerate(es):
            for b in es[i + 1:]:
                if not _weeks_overlap(a.week_type, b.week_type):
                    continue
                if (a.semester, a.academic_year) != (b.semester, b.academic_year):
                    continue                                  # разные семестры — не накладка
                for kind, attr, label in (('teacher', 'teacher_id', lambda e: e.teacher.name if e.teacher else '—'),
                                          ('room', 'auditorium_id', lambda e: f'ауд. {e.auditorium.number}' if e.auditorium else '—'),
                                          ('group', 'group_id', lambda e: e.group.name if e.group else '—')):
                    v = getattr(a, attr)
                    if v and v == getattr(b, attr):
                        key = (kind, day, num, v, frozenset((a.id, b.id)))
                        if key in seen:
                            continue
                        seen.add(key)
                        out.append({'kind': kind, 'day': DAYS_RU.get(day, day), 'number': num, 'who': label(a),
                                    'a': a, 'b': b})
    return out


def today_info(today):
    from models import Substitution
    from utils.substitutions import day_entries
    entries = day_entries(today)
    try:
        subs = Substitution.query.filter(Substitution.date >= today, Substitution.date <= today + timedelta(days=6)) \
            .order_by(Substitution.date, Substitution.lesson_number).all()
    except Exception:
        from extensions import db
        db.session.rollback()
        subs = []
    today_subs = [s for s in subs if s.date == today]
    cancelled = sum(1 for s in today_subs if s.kind == 'cancel')
    return {'pairs': len(entries) - cancelled, 'groups': len({e.group_id for e in entries}),
            'rooms': len({e.auditorium_id for e in entries if e.auditorium_id}),
            'teachers': len({e.teacher_id for e in entries}), 'subs_today': len(today_subs), 'cancelled': cancelled,
            'week_subs': subs[:12], 'week_subs_total': len(subs)}


def todo(conf, info):
    from flask import url_for
    from models import StudentGroup, TimetableEntry
    items = []
    by = defaultdict(list)
    for c in conf:
        by[c['kind']].append(c)
    for kind, text in (('teacher', 'накладок: преподаватель в двух местах одновременно'),
                       ('room', 'накладок: в одной аудитории две пары'),
                       ('group', 'накладок: у группы две пары одновременно (если это подгруппы — всё в порядке)')):
        if by[kind]:
            c = by[kind][0]
            items.append({'tone': 'bad', 'count': len(by[kind]), 'text': text,
                          'sub': f"например, {c['day']}, {c['number']} пара — {c['who']}",
                          'href': url_for('dispatcher.admin_timetable_edit', id=c['b'].id)})
    with_tt = {g for (g,) in TimetableEntry.query.with_entities(TimetableEntry.group_id).distinct().all()}
    empty = [g for g in StudentGroup.active().order_by(StudentGroup.name).all() if g.id not in with_tt]
    if empty:
        items.append({'tone': 'warn', 'count': len(empty), 'text': 'групп без расписания',
                      'sub': ', '.join(g.name for g in empty[:5]) + ('…' if len(empty) > 5 else ''),
                      'href': url_for('dispatcher.admin_timetable_create')})
    no_room = TimetableEntry.query.filter(TimetableEntry.auditorium_id.is_(None)).count()
    if no_room:
        items.append({'tone': 'info', 'count': no_room, 'text': 'занятий без аудитории',
                      'href': url_for('dispatcher.admin_timetable')})
    if info and info['subs_today']:
        items.append({'tone': 'info', 'count': info['subs_today'], 'text': 'замен и отмен на сегодня',
                      'href': url_for('substitutions.index')})
    return items


def build(today=None):
    import logging
    from extensions import db
    today = today or date.today()
    out = {'conflicts': None, 'today': None, 'todo': None}
    for key, fn in (('conflicts', conflicts), ('today', lambda: today_info(today))):
        try:
            out[key] = fn()
        except Exception as e:
            logging.getLogger(__name__).warning(f'главная диспетчера, {key}: {e}')
            db.session.rollback()
    try:
        out['todo'] = todo(out['conflicts'] or [], out['today'])
    except Exception as e:
        logging.getLogger(__name__).warning(f'главная диспетчера, todo: {e}')
        db.session.rollback()
    return out


# ── 3.7.4: «пульт» диспетчера — сейчас, аудитории, неделя, проблемы ────────────

def _safe(fn, default):
    import logging
    from extensions import db
    try:
        return fn()
    except Exception as e:
        logging.getLogger(__name__).warning(f'главная диспетчера: {e}')
        db.session.rollback()
        return default


def board(now=None):
    """Данные главной диспетчера: сейчас и сегодня по парам, свободные аудитории, неделя, конфликты, проблемы."""
    from models import Auditorium, Substitution, StudentGroup, TimetableEntry, LoadRow, ScheduleSlot
    from utils import schedule as S
    from utils.substitutions import day_entries
    now = now or S.local_now()
    today = now.date()
    monday = today - timedelta(days=today.weekday())
    times = S.lesson_times()
    out = {'now': now, 'today': today, 'monday': monday, 'times': times}

    def today_block():
        cancelled = {(s.group_id, s.lesson_number) for s in Substitution.query.filter_by(date=today, kind='cancel').all()}
        es = [e for e in day_entries(today) if (e.group_id, e.lesson_number) not in cancelled] if today.isoweekday() <= 6 else []
        by_pair = defaultdict(list)
        for e in es:
            by_pair[e.lesson_number or 0].append(e)
        cur = S.now_pair(times, now) if es else None
        hm = now.strftime('%H:%M')
        nxt = next((p for p, lt in times.items() if lt and lt.start_time > hm and by_pair.get(p)), None)
        focus = cur or nxt
        rooms = sorted(Auditorium.query.all(), key=lambda r: S._natural(r.number))
        busy = defaultdict(dict)                      # аудитория → пара → группы
        for e in es:
            if e.auditorium_id:
                busy[e.auditorium_id].setdefault(e.lesson_number or 0, []).append(e.group.name if e.group else '')
        free_focus = [r for r in rooms if focus and focus not in busy.get(r.id, {})]
        used_rooms = [r for r in rooms if busy.get(r.id)]
        return {'entries': es, 'pairs': len(es), 'groups': len({e.group_id for e in es}), 'teachers': len({e.teacher_id for e in es}),
                'by_pair': {p: len(v) for p, v in by_pair.items()}, 'max_pair': max([len(v) for v in by_pair.values()] or [1]),
                'cur': cur, 'next': nxt, 'focus': focus, 'cur_groups': len({e.group_id for e in by_pair.get(cur, [])}) if cur else 0,
                'rooms': rooms, 'busy': busy, 'free_focus': free_focus, 'used_rooms': used_rooms,
                'subs_today': Substitution.query.filter_by(date=today).count(), 'cancelled': len(cancelled)}
    out['day'] = _safe(today_block, None)

    def week_block():
        days = []
        for i in range(6):
            d = monday + timedelta(days=i)
            days.append({'date': d, 'n': len(day_entries(d))})
        return {'days': days, 'max': max([x['n'] for x in days] or [1]) or 1}
    out['week'] = _safe(week_block, None)
    out['conf'] = _safe(lambda: S.dated_conflicts(monday)[1], [])

    def problems():
        items = []
        year, term = S.year_now(today), S.term_now(today)
        horizon = today + timedelta(days=14)
        with_load = {g for (g,) in LoadRow.query.with_entities(LoadRow.group_id).filter(LoadRow.academic_year == year,
                                                                                         LoadRow.group_id.isnot(None)).distinct()}
        with_lessons = {g for (g,) in TimetableEntry.query.with_entities(TimetableEntry.group_id).filter(
            TimetableEntry.lesson_date >= today, TimetableEntry.lesson_date <= horizon).distinct()}
        with_lessons |= {g for (g,) in TimetableEntry.query.with_entities(TimetableEntry.group_id).filter(
            TimetableEntry.is_recurring.is_(True)).distinct()}
        active = StudentGroup.active().order_by(StudentGroup.name).all()
        empty = [g for g in active if g.id in with_load and g.id not in with_lessons]
        with_tpl = {g for (g,) in ScheduleSlot.query.with_entities(ScheduleSlot.group_id).filter_by(academic_year=year, term=term).distinct()}
        no_room = TimetableEntry.query.filter(TimetableEntry.auditorium_id.is_(None), TimetableEntry.is_recurring.is_(False),
                                              TimetableEntry.lesson_date >= monday, TimetableEntry.lesson_date <= monday + timedelta(days=6)).all()
        return {'empty': empty, 'no_room': no_room, 'with_tpl': len(with_tpl & {g.id for g in active}),
                'with_load': len(with_load & {g.id for g in active}), 'tpl_conf': len(S.conflict_list(year, term)),
                'year': year, 'term': term}
    out['prob'] = _safe(problems, None)
    out['week_subs'] = _safe(lambda: Substitution.query.filter(Substitution.date >= today, Substitution.date <= today + timedelta(days=6))
                             .order_by(Substitution.date, Substitution.lesson_number).limit(8).all(), [])
    return out
