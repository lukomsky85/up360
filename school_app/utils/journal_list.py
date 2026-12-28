"""Список журналов (3.7.10): сегодняшние пары сверху, журналы по группам, что не заполнено, когда следующая пара.

Журнал — группа × дисциплина. Дисциплины одной группы с «лек/пр/лаб» в названии считаются одним журналом
(на случай, если объединение 3.7.9 ещё не делали). Руководство ВКР, комиссии, НИР и практики — не аудиторные
занятия: журнал по ним не ведут, они показываются отдельно, свёрнутыми.
"""
import re
from collections import defaultdict
from datetime import date, timedelta

NOT_CLASS = re.compile(r'выпускн|руковод|комисси|госэкз|гэк\b|гак\b|\bнир\b|научно\W*исслед|рецензи|практика\b|практики\b|'
                       r'плавательн|преддиплом|нормоконтрол|аспирант|магистерск', re.I)
CT_SHORT = {'лекция': 'лек', 'практическое занятие': 'пр', 'лабораторная работа': 'лаб', 'семинар': 'сем',
            'консультация': 'конс', 'экзамен': 'экз', 'зачет': 'зач', 'зачёт': 'зач'}
SHORT = {'лекция': 'лек', 'практика': 'пр', 'лабораторная': 'лаб', 'семинар': 'сем', 'консультация': 'конс',
         'экзамен': 'экз', 'зачёт': 'зач', 'КСР': 'кср'}
DAYS = ['пн', 'вт', 'ср', 'чт', 'пт', 'сб', 'вс']


def _split(title):
    try:
        from utils.teacher_home import split_kind
        return split_kind(title)
    except Exception:
        return None, (title or '').strip()


def when_label(d, today):
    if d == today:
        return 'сегодня'
    if d == today + timedelta(days=1):
        return 'завтра'
    return f'{DAYS[d.weekday()]} {d.strftime("%d.%m")}'


def build(pairs, d_from, d_to, today=None):
    """pairs: {(group_id, subject_id)} → {'today': [...], 'groups': [(группа, [журналы])], 'other': [...], 'total': n}."""
    from extensions import db
    from models import JournalMark, LessonRecord, StudentGroup, Subject, TimetableEntry
    from utils.substitutions import _odd_week
    today = today or date.today()
    pairs = {(g, s) for g, s in pairs if g and s}
    if not pairs:
        return {'today': [], 'groups': [], 'other': [], 'total': 0}
    G = {g.id: g for g in StudentGroup.query.filter(StudentGroup.id.in_({g for g, _ in pairs})).all()}
    S = {s.id: s.title for s in Subject.query.filter(Subject.id.in_({s for _, s in pairs})).all()}

    # журналы: группа × дисциплина без «лек/пр»
    J = {}
    for g, s in pairs:
        if g not in G or s not in S or getattr(G[g], 'is_archived', False):
            continue
        kind, title = _split(S[s])
        key = (g, title.casefold())
        j = J.get(key)
        if j is None:
            j = J[key] = {'group': G[g], 'group_id': g, 'subject_id': s, 'title': title, 'sids': set(), 'kinds': set(),
                          'plain': kind is None, 'other': bool(NOT_CLASS.search(title))}
        j['sids'].add(s)
        if kind:
            j['kinds'].add(SHORT.get(kind, kind))
        if kind is None and not j['plain']:
            j['subject_id'], j['plain'] = s, True

    gids = {j['group_id'] for j in J.values()}
    sids = set().union(*(j['sids'] for j in J.values())) if J else set()
    by_gs = {}
    for j in J.values():
        for s in j['sids']:
            by_gs[(j['group_id'], s)] = j
        j.update(done=0, topics=0, last=None, marks=[], planned_past=set(), recorded=set(), next=None, today_pairs=[])

    for r in LessonRecord.query.filter(LessonRecord.group_id.in_(gids), LessonRecord.subject_id.in_(sids),
                                       LessonRecord.lesson_date >= d_from, LessonRecord.lesson_date <= d_to).all():
        j = by_gs.get((r.group_id, r.subject_id))
        if not j:
            continue
        j['done'] += 1
        j['recorded'].add((r.lesson_date, r.lesson_number or 0))
        if r.topic:
            j['topics'] += 1
        if j['last'] is None or r.lesson_date > j['last']:
            j['last'] = r.lesson_date
    for g, s, v in db.session.query(JournalMark.group_id, JournalMark.subject_id, JournalMark.value).filter(
            JournalMark.group_id.in_(gids), JournalMark.subject_id.in_(sids),
            JournalMark.lesson_date >= d_from, JournalMark.lesson_date <= d_to):
        j = by_gs.get((g, s))
        if j and str(v) in ('5', '4', '3', '2'):
            j['marks'].append(int(v))

    # расписание: прошедшие пары периода (для «не заполнено») и ближайшая пара
    horizon = today + timedelta(days=14)
    for e in TimetableEntry.query.filter(TimetableEntry.group_id.in_(gids), TimetableEntry.subject_id.in_(sids)).all():
        j = by_gs.get((e.group_id, e.subject_id))
        if not j or not e.lesson_number:
            continue
        ct = (e.class_type.name if e.class_type else '').strip().lower()
        if CT_SHORT.get(ct):
            j['kinds'].add(CT_SHORT[ct])
        dates = []
        if not e.is_recurring:
            if e.lesson_date:
                dates = [e.lesson_date]
        elif e.day_of_week:
            d = max(d_from, today - timedelta(days=200))
            d += timedelta(days=(e.day_of_week - d.isoweekday()) % 7)
            while d <= max(min(d_to, today), horizon):
                wt = e.week_type or 'both'
                if wt == 'both' or (wt == 'odd') == _odd_week(d):
                    dates.append(d)
                d += timedelta(days=7)
        for d in dates:
            if d_from <= d < today and d <= d_to:
                j['planned_past'].add((d, e.lesson_number))
            if today <= d <= horizon and (j['next'] is None or (d, e.lesson_number) < j['next']):
                j['next'] = (d, e.lesson_number)
            if d == today:
                j['today_pairs'].append(e.lesson_number)

    try:
        from utils import schedule as SCH
        times = SCH.lesson_times()
    except Exception:
        times = {}
    out_today, by_group, other = [], defaultdict(list), []
    for j in J.values():
        j['missing'] = len(j['planned_past'] - j['recorded'])
        j['avg'] = round(sum(j['marks']) / len(j['marks']), 2) if j['marks'] else None
        j['kinds'] = [k for k in ('лек', 'пр', 'лаб', 'сем', 'кср', 'конс', 'зач', 'экз') if k in j['kinds']]
        j['next_label'] = None
        if j['next']:
            d, n = j['next']
            lt = times.get(n)
            j['next_label'] = f'{when_label(d, today)}, {n} пара' + (f' в {lt.start_time}' if lt and getattr(lt, 'start_time', None) else '')
        j['search'] = f"{j['group'].name} {j['title']}".lower().replace('ё', 'е')
        if j['other']:
            other.append(j)
            continue
        by_group[j['group_id']].append(j)
        for n in sorted(set(j['today_pairs'])):
            lt = times.get(n)
            out_today.append({'j': j, 'pair': n, 'time': f'{lt.start_time}–{lt.end_time}' if lt and getattr(lt, 'start_time', None) else ''})
    out_today.sort(key=lambda x: (x['pair'], x['j']['group'].name))

    def key_j(j):
        return (j['next'] is None, j['next'] or (date.max, 0), j['title'].lower())
    groups = []
    for gid, js in by_group.items():
        js.sort(key=key_j)
        groups.append((G[gid], js))
    groups.sort(key=lambda x: (min((key_j(j) for j in x[1]), default=(True,)), x[0].name))
    other.sort(key=lambda j: (j['group'].name, j['title'].lower()))
    return {'today': out_today, 'groups': groups, 'other': other, 'total': sum(len(js) for _, js in groups),
            'missing': sum(j['missing'] for _, js in groups for j in js)}
