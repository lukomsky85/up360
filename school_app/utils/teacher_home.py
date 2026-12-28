"""Кабинет преподавателя (3.3.2): что сегодня, что требует внимания, мои журналы, кураторство.

Всё считается из уже имеющихся данных: расписание с учётом замен, записи занятий в журнале,
ведомости, КТП, нагрузка и табель часов. Каждый блок собирается отдельно и при ошибке пропускается,
чтобы кабинет открывался всегда.
"""
from datetime import date, timedelta

from utils.substitutions import WEEKDAYS

import re

# 3.4.10: в ММИС вид занятия часто стоит в начале названия — «лек Гидрография», «зач Гидрография»
KIND_PREFIX = re.compile(r'^\s*(лек|лекц\w*|пр|практ|лаб|лабор\w*|сем|зач|зачёт|экз|конс|кср)\.?\s+(?=\S)', re.I)
KIND_LABEL = {'лек': 'лекция', 'пр': 'практика', 'практ': 'практика', 'лаб': 'лабораторная', 'сем': 'семинар',
              'зач': 'зачёт', 'зачёт': 'зачёт', 'экз': 'экзамен', 'конс': 'консультация', 'кср': 'КСР'}
# не аудиторные занятия: журнал по ним не ведут
NOT_CLASS = re.compile(r'выпускн|руковод|комисси|госэкз|гэк|гак|нир\b|научно.?исслед|рецензи|практика\b|практики\b|'
                       r'плавательн|преддиплом|нормоконтрол|аспирант|магистерск', re.I)


def split_kind(title):
    """«лек Гидрография» → ('лекция', 'Гидрография')."""
    t = (title or '').strip()
    m = KIND_PREFIX.match(t)
    if not m:
        return None, t
    k = m.group(1).lower()
    k = 'лек' if k.startswith('лекц') else ('лаб' if k.startswith('лабор') else k)
    return KIND_LABEL.get(k, k), t[m.end():].strip()


LOOKBACK_DAYS = 14          # за сколько дней искать незаполненные занятия
LOOKAHEAD_DAYS = 7          # на сколько дней вперёд искать ближайшие пары
MONTHS_GEN = ['января', 'февраля', 'марта', 'апреля', 'мая', 'июня', 'июля', 'августа', 'сентября',
              'октября', 'ноября', 'декабря']


def day_label(d, today=None):
    today = today or date.today()
    rel = {0: 'сегодня', 1: 'завтра', -1: 'вчера'}.get((d - today).days)
    base = f'{WEEKDAYS[d.weekday()]}, {d.day} {MONTHS_GEN[d.month - 1]}'
    return f'{rel}, {base}' if rel else base


def _days_off(d_from, d_to):
    """Выходные дни из календаря праздников и каникул."""
    try:
        from models import Holiday
        out = set()
        for h in Holiday.query.filter(Holiday.is_day_off == True, Holiday.date_start <= d_to).all():  # noqa: E712
            end = h.date_end or h.date_start
            d = max(h.date_start, d_from)
            while d <= min(end, d_to):
                out.add(d)
                d += timedelta(days=1)
        return out
    except Exception:
        return set()


def pairs_on(d, teacher_id):
    """Пары преподавателя на дату с учётом замен.
    kind: own — по расписанию; sub — веду на замене; given — мою пару ведёт другой; cancel — пара отменена."""
    from models import Substitution
    from utils.substitutions import day_entries
    try:
        subs = Substitution.query.filter(Substitution.date == d).all()
    except Exception:
        from extensions import db
        db.session.rollback()
        subs = []
    by_slot = {(s.group_id, s.lesson_number): s for s in subs}
    out = []
    for e in day_entries(d, teacher_id=teacher_id):
        s = by_slot.get((e.group_id, e.lesson_number))
        kind = 'own'
        if s and s.kind == 'cancel':
            kind = 'cancel'
        elif s and s.new_teacher_id and s.new_teacher_id != teacher_id:
            kind = 'given'
        out.append({'date': d, 'number': e.lesson_number or 0, 'time': e.time_display,
                    'group_id': e.group_id, 'group': e.group.name if e.group else '—',
                    'subject_id': e.subject_id,
                    'subject': split_kind(e.subject.title)[1] if e.subject else '—',
                    'kind_label': (e.class_type.name.lower() if e.class_type else None) or (split_kind(e.subject.title)[0] if e.subject else None),
                    'room': (s.new_auditorium.number if s and s.new_auditorium else
                             (e.auditorium.number if e.auditorium else None)),
                    'kind': kind, 'other': s.new_teacher.name if kind == 'given' and s.new_teacher else None,
                    'reason': s.reason if s else None})
    for s in subs:
        if s.kind == 'replace' and s.new_teacher_id == teacher_id:
            subj = s.new_subject or s.subject
            e = s.timetable_id and next((x for x in day_entries(d, group_id=s.group_id)
                                         if x.lesson_number == s.lesson_number), None)
            out.append({'date': d, 'number': s.lesson_number or 0, 'time': e.time_display if e else '—',
                        'group_id': s.group_id, 'group': s.group.name if s.group else '—',
                        'subject_id': s.lesson_subject_id, 'subject': split_kind(subj.title)[1] if subj else '—',
                        'kind_label': split_kind(subj.title)[0] if subj else None,
                        'room': (s.new_auditorium.number if s.new_auditorium else
                                 (e.auditorium.number if e and e.auditorium else None)),
                        'kind': 'sub', 'other': s.teacher.name if s.teacher else None, 'reason': s.reason})
    out.sort(key=lambda p: (p['number'], p['group']))
    return out


def _records(teacher_id, d_from, d_to):
    from models import LessonRecord
    return {(r.group_id, r.subject_id, r.lesson_date, r.lesson_number or 0): r
            for r in LessonRecord.query.filter(LessonRecord.lesson_date >= d_from, LessonRecord.lesson_date <= d_to).all()}


def schedule(teacher_id, today=None):
    """Сегодняшние пары, а если их нет — ближайший день с парами."""
    today = today or date.today()
    off = _days_off(today, today + timedelta(days=LOOKAHEAD_DAYS))
    rec = _records(teacher_id, today, today)
    pairs = [] if today in off else pairs_on(today, teacher_id)
    for p in pairs:
        r = rec.get((p['group_id'], p['subject_id'], today, p['number']))
        p['filled'] = bool(r and (r.topic or '').strip())
    nxt = None
    if not [p for p in pairs if p['kind'] in ('own', 'sub')]:
        for k in range(1, LOOKAHEAD_DAYS + 1):
            d = today + timedelta(days=k)
            if d in off:
                continue
            ps = [p for p in pairs_on(d, teacher_id) if p['kind'] in ('own', 'sub')]
            if ps:
                nxt = {'date': d, 'label': day_label(d, today), 'pairs': ps}
                break
    return {'label': day_label(today, today), 'pairs': pairs, 'next': nxt, 'day_off': today in off}


def unfilled(teacher_id, today=None):
    """Прошедшие пары без темы в журнале (за LOOKBACK_DAYS дней, в пределах учебного периода)."""
    from utils.journal import period_range
    today = today or date.today()
    p_from = period_range(None, today)[2]
    d_from = max(p_from, today - timedelta(days=LOOKBACK_DAYS))
    d_to = today - timedelta(days=1)
    if d_to < d_from:
        return []
    off = _days_off(d_from, d_to)
    rec = _records(teacher_id, d_from, d_to)
    out = []
    d = d_from
    while d <= d_to:
        if d not in off:
            for p in pairs_on(d, teacher_id):
                if p['kind'] not in ('own', 'sub'):
                    continue
                r = rec.get((p['group_id'], p['subject_id'], d, p['number']))
                if not (r and (r.topic or '').strip()):
                    p['label'] = f'{d:%d.%m}, {WEEKDAYS[d.weekday()][:2]}'
                    out.append(p)
        d += timedelta(days=1)
    out.sort(key=lambda p: (p['date'], p['number']), reverse=True)
    return out


def todo(teacher_id, user, today=None):
    """Список «требует внимания»: каждая строка — текст, число, ссылка, тон."""
    from flask import url_for
    from models import GradeSheet, ThematicPlan
    items = []
    miss = unfilled(teacher_id, today)
    if miss:
        items.append({'tone': 'warn', 'icon': 'bi-journal-x', 'count': len(miss),
                      'text': 'занятий без темы в журнале за две недели',
                      'href': url_for('journal.grid', group_id=miss[0]['group_id'], subject_id=miss[0]['subject_id']),
                      'list': miss[:5]})
    try:
        ret = ThematicPlan.query.filter_by(teacher_id=teacher_id, status='returned').all()
        if ret:
            items.append({'tone': 'bad', 'icon': 'bi-arrow-counterclockwise', 'count': len(ret),
                          'text': 'КТП возвращено на доработку', 'href': url_for('ktp.edit', plan_id=ret[0].id)})
        drafts = ThematicPlan.query.filter_by(teacher_id=teacher_id, status='draft').count()
        if drafts:
            items.append({'tone': 'info', 'icon': 'bi-calendar2-week', 'count': drafts,
                          'text': 'КТП в черновике — не отправлено на проверку', 'href': url_for('ktp.index')})
    except Exception:
        pass
    year = current_year(today)
    gs = GradeSheet.query.filter(GradeSheet.teacher_id == teacher_id, GradeSheet.status != 'signed',
                                 GradeSheet.academic_year == year).count()
    if gs:
        items.append({'tone': 'info', 'icon': 'bi-file-earmark-text', 'count': gs,
                      'text': f'ведомостей {year} не закрыто', 'href': url_for('teacher.gradesheets', year=year)})
    try:
        from utils.substitutions import upcoming
        up = [s for s in upcoming(teacher_id=teacher_id, days=LOOKAHEAD_DAYS, today=today)
              if s.kind == 'replace' and s.new_teacher_id == teacher_id]
        if up:
            items.append({'tone': 'info', 'icon': 'bi-arrow-left-right', 'count': len(up),
                          'text': 'замен на ближайшую неделю', 'href': url_for('substitutions.index')})
    except Exception:
        pass
    return items


def hours(teacher_id, today=None):
    """Вычитано за месяц и выполнение нагрузки за семестр."""
    from utils import hours as H
    from utils.journal import period_range
    today = today or date.today()
    sheet = H.month_sheet(f'{today:%Y-%m}', {teacher_id})
    month_total = sheet['teachers'][0]['total'] if sheet['teachers'] else 0
    code, label, pf, pt = period_range(None, today)
    load = H.load_status(code, pf, pt, {teacher_id}, today=today)
    t = load[0] if load else {'plan': 0, 'fact': 0, 'percent': None, 'rows': []}
    return {'month': month_total, 'month_label': sheet['label'], 'period': label,
            'plan': t['plan'], 'fact': t['fact'], 'percent': t['percent']}


def current_year(today=None):
    from utils.study_year import current
    return current(today)['year']


def journals(teacher_id, today=None):
    """Мои журналы (3.4.10): только аудиторные занятия, без повторов «лек/пр/зач …» одной дисциплины.
    Сначала те, по которым есть пары в расписании на ±2 недели. Каждая строка — журнал группы по дисциплине."""
    from extensions import db
    from models import StudentGroup, Subject, TimetableEntry
    from utils.journal import journal_pairs
    today = today or date.today()
    pairs = journal_pairs(teacher_id)
    if not pairs:
        return []
    G = {g.id: g for g in StudentGroup.query.filter(StudentGroup.id.in_({g for g, _ in pairs})).all()}
    S = {s.id: s.title for s in Subject.query.filter(Subject.id.in_({s for _, s in pairs})).all()}
    near = set(db.session.query(TimetableEntry.group_id, TimetableEntry.subject_id).filter(
        TimetableEntry.teacher_id == teacher_id,
        db.or_(TimetableEntry.is_recurring == True,  # noqa: E712
               TimetableEntry.lesson_date.between(today - timedelta(days=14), today + timedelta(days=14)))).distinct())
    best = {}
    for g, s in pairs:
        if g not in G or s not in S or getattr(G[g], 'is_archived', False):
            continue
        kind, title = split_kind(S[s])
        if NOT_CLASS.search(title):
            continue
        key = (g, title.casefold())
        j = best.get(key)
        cand = {'group_id': g, 'subject_id': s, 'group': G[g].name, 'subject': title, 'now': (g, s) in near,
                'kinds': set([kind] if kind else []), 'plain': kind is None}
        if j is None:
            best[key] = cand
        else:                                            # одна дисциплина под разными «лек/пр»: ведём один журнал
            j['kinds'] |= cand['kinds']
            j['now'] = j['now'] or cand['now']
            if cand['plain'] or (cand['now'] and not j['plain']):
                j['subject_id'] = s
                j['plain'] = cand['plain']
    out = list(best.values())
    for j in out:
        j['kinds'] = sorted(j['kinds'])
    return sorted(out, key=lambda j: (not j['now'], j['group'], j['subject'].lower()))


def curated(teacher_id, today=None):
    """Группы, где преподаватель куратор, с итогами текущей недели."""
    from models import StudentGroup
    from utils import curator_digest as CD
    today = today or date.today()
    d_from, d_to = CD.week_bounds(today - timedelta(days=today.weekday()))
    out = []
    for g in StudentGroup.active().filter_by(curator_id=teacher_id).order_by(StudentGroup.name).all():
        d = CD.build(g, d_from, d_to)
        out.append({'group': g, 'students': len(d['students']), 'absent': d['absent'], 'twos': d['twos'],
                    'risk': len(d['risk']), 'debtors': d['debtors'], 'week': d_from.isoformat()})
    return out


def build(teacher, user, today=None):
    """Все блоки кабинета. Ошибка в одном блоке не ломает остальные."""
    import logging
    today = today or date.today()
    out = {}
    for key, fn in (('schedule', lambda: schedule(teacher.id, today)), ('todo', lambda: todo(teacher.id, user, today)),
                    ('hours', lambda: hours(teacher.id, today)), ('journals', lambda: journals(teacher.id, today)),
                    ('curated', lambda: curated(teacher.id, today))):
        try:
            out[key] = fn()
        except Exception as e:
            logging.getLogger(__name__).warning(f'кабинет преподавателя, блок {key}: {e}')
            from extensions import db
            db.session.rollback()
            out[key] = None
    return out
