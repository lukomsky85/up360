"""КТП из РПД (3.7.8): темы и часы раздела «Структура» РПД → строки КТП нужного семестра.

РПД пишется на дисциплину по учебному плану: разделы → темы, у темы семестр (номер по плану) и часы по видам.
КТП — план одной группы на семестр. Номер семестра группы берётся из нагрузки ММИС (LoadRow),
иначе — из курса группы. Одна тема РПД даёт строку на каждый вид аудиторных занятий; по желанию —
строку на каждую пару, чтобы каждое занятие журнала отмечало свою строку КТП.
"""
import re

KIND_TO_TYPE = [('Лек', 'Теоретическое занятие'), ('Пр', 'Практическое занятие'), ('Лаб', 'Лабораторная работа')]
SELF_KIND = ('СР', 'Самостоятельная работа')
STATUS_RANK = {'published': 0, 'approved': 1, 'checked': 2, 'review': 3, 'returned': 4, 'draft': 5}


def _norm(s):
    return re.sub(r'[\s«»"\'.,:;()\-–—]+', ' ', (s or '').lower().replace('ё', 'е')).strip()


def plan_semesters(plan):
    """Номера семестров учебного плана для этой группы в этом полугодии и названия планов (из нагрузки ММИС)."""
    from models import LoadRow, StudentGroup
    from extensions import db
    year = str(plan.academic_year or '').replace('/', '-')
    odd = plan.semester == 'autumn'
    sems, plans = set(), set()
    for s, c, pn in db.session.query(LoadRow.semester, LoadRow.course, LoadRow.plan_name).filter(
            LoadRow.group_id == plan.group_id, LoadRow.subject_id == plan.subject_id, LoadRow.academic_year == year):
        if pn:
            plans.add(_norm(pn))
        if s and s >= 3:                       # номер семестра по плану
            if (s % 2 == 1) == odd:
                sems.add(int(s))
        elif c and 1 <= c <= 6:                # семестр внутри года (1/2) — считаем по курсу
            if not s or (s % 2 == 1) == odd:
                sems.add(2 * int(c) - (1 if odd else 0))
        elif s and (s % 2 == 1) == odd:
            sems.add(int(s))
    if not sems:
        g = db.session.get(StudentGroup, plan.group_id)
        course = getattr(g, 'year', None)
        if course and 1 <= int(course) <= 6:
            sems.add(2 * int(course) - (1 if odd else 0))
    return sems, plans


def candidates(plan):
    """РПД этой дисциплины (не архивные): сначала из учебного плана группы и утверждённые."""
    from models import Rpd, PlanRow, Subject, AcademicPlan
    from extensions import db
    from utils.schedule import clean_title
    subj = db.session.get(Subject, plan.subject_id)
    key = _norm(clean_title(subj.title if subj else ''))
    ids = {i for (i,) in db.session.query(Rpd.id).join(PlanRow, Rpd.plan_row_id == PlanRow.id)
           .filter(PlanRow.subject_id == plan.subject_id, Rpd.archived.isnot(True))}
    if key:
        ids |= {i for i, t in db.session.query(Rpd.id, Rpd.title).filter(Rpd.archived.isnot(True)) if _norm(t) == key}
    if not ids:
        return []
    sems, plans = plan_semesters(plan)
    odd = plan.semester == 'autumn'
    out = []
    for r in Rpd.query.filter(Rpd.id.in_(ids)).all():
        st = r.j('structure', []) or []
        by = {}
        for p in st:
            for t in p.get('topics') or []:
                s = t.get('sem') or 0
                if s and (int(s) % 2 == 1) != odd:
                    continue
                aud = sum(float((t.get('h') or {}).get(k) or 0) for k, _ in KIND_TO_TYPE)
                b = by.setdefault(int(s), {'topics': 0, 'aud': 0.0})
                b['topics'] += 1
                b['aud'] += aud
        ap = db.session.get(AcademicPlan, r.plan_id) if r.plan_id else None
        in_plan = bool(ap and plans and _norm(ap.name) in plans)
        for s, b in by.items():
            if not b['topics']:
                continue
            out.append({'rpd_id': r.id, 'title': r.title, 'code': r.code or '', 'plan': ap.name if ap else '',
                        'year': r.academic_year or '', 'status': r.status, 'sem': s, 'topics': b['topics'],
                        'aud': round(b['aud']), 'match_sem': s in sems or (s == 0 and not sems), 'in_plan': in_plan})
    out.sort(key=lambda o: (not o['match_sem'], not o['in_plan'], STATUS_RANK.get(o['status'], 9), -(int(o['year'][:4]) if o['year'][:4].isdigit() else 0), o['rpd_id'], o['sem']))
    if out:
        out[0]['recommended'] = True
    return out


def to_items(rpd, sem, per_pair=True, with_self=False, pair_hours=2):
    """Строки КТП из РПД: [{'kind': 'section'|'topic', 'title', 'hours', 'lesson_type', 'homework', 'planned_date'}]."""
    kinds = list(KIND_TO_TYPE) + ([SELF_KIND] if with_self else [])
    items = []
    for p in rpd.j('structure', []) or []:
        rows = []
        for t in p.get('topics') or []:
            if int(t.get('sem') or 0) != int(sem or 0):
                continue
            name = re.sub(r'\s+', ' ', (t.get('name') or '').strip())[:480] or 'Тема'
            for k, lt in kinds:
                try:
                    h = int(round(float((t.get('h') or {}).get(k) or 0)))
                except (TypeError, ValueError):
                    h = 0
                if h <= 0:
                    continue
                if per_pair and lt != SELF_KIND[1] and h > pair_hours:
                    n, left = 0, h
                    while left > 0:
                        part = min(pair_hours, left)
                        rows.append({'kind': 'topic', 'title': name if n == 0 else f'{name} (продолжение)', 'hours': part,
                                     'lesson_type': lt, 'homework': '', 'planned_date': ''})
                        left -= part; n += 1
                else:
                    rows.append({'kind': 'topic', 'title': name, 'hours': min(h, 200), 'lesson_type': lt, 'homework': '',
                                 'planned_date': ''})
        if rows:
            items.append({'kind': 'section', 'title': (re.sub(r'\s+', ' ', (p.get('name') or '').strip())[:500] or 'Раздел'),
                          'hours': None, 'lesson_type': None, 'homework': '', 'planned_date': ''})
            items.extend(rows)
    return items[:400]
