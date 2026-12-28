"""Учебный план как в ММИС (3.4.7): блоки и циклы, индексы, ЗЕТ, часы и формы контроля по семестрам.

Две раскладки: «по семестрам» — в каждой клетке часы семестра и формы контроля (Эк, За, ЗаО, КП, КР);
«семестр N» — подробно по видам работ выбранного семестра (Лек, Лаб, Пр, СР, Контроль, ЗЕТ).
"""
from collections import OrderedDict, defaultdict

CTL_ORDER = ['Эк', 'За', 'ЗаО', 'КП', 'КР', 'К', 'ДомК', 'Реф', 'РГР', 'Эссе', 'Оц', 'Др']
CTL_TITLE = {'Эк': 'Экзамен', 'За': 'Зачёт', 'ЗаО': 'Зачёт с оценкой', 'КП': 'Курсовой проект', 'КР': 'Курсовая работа',
             'К': 'Контрольная работа', 'ДомК': 'Домашняя контрольная', 'Реф': 'Реферат', 'РГР': 'РГР', 'Эссе': 'Эссе',
             'Оц': 'Оценка', 'Др': 'Другие формы'}
DETAIL = [('Лек', 'Лек'), ('Лаб', 'Лаб'), ('Пр', 'Пр'), ('КСР', 'КСР'), ('ИКР', 'ИКР'), ('СР', 'СР'),
          ('Контроль', 'На контр.'), ('ЗЕТ', 'ЗЕТ')]
CONTACT = ('Лек', 'Лаб', 'Пр', 'Сем', 'ИЗ', 'КСР', 'ИКР', 'КонтрРаб', 'КурсПр', 'СРпр')
BLOCK_TITLE = {'Б1': 'Блок 1. Дисциплины (модули)', 'Б2': 'Блок 2. Практика',
               'Б3': 'Блок 3. Государственная итоговая аттестация', 'ФТД': 'Факультативные дисциплины'}


def _n(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def fmt(v):
    v = _n(v)
    if not v:
        return ''
    return str(int(v)) if v.is_integer() else f'{v:g}'


def _hours(cell):
    if cell.get('Итого'):
        return _n(cell['Итого'])
    return sum(_n(cell.get(k)) for k in CONTACT + ('СР', 'Контроль'))


def _block(code):
    c = (code or '').split('.')[0]
    return c or '—'


def build(plan, sem=None):
    rows = sorted(plan.rows, key=lambda r: (r.sort or 0, r.code or '', r.id))
    data, sems = [], set()
    for r in rows:
        t = r.terms_dict()
        sems |= set(t)
        tot = defaultdict(float)
        ctl = defaultdict(list)
        for s_no in sorted(t):
            c = t[s_no]
            for k, v in c.items():
                if k == 'ctl':
                    for x in v:
                        ctl[x].append(s_no)
                else:
                    tot[k] += _n(v)
        contact = sum(tot[k] for k in CONTACT)
        data.append({'row': r, 'terms': t, 'tot': tot, 'contact': contact,
                     'hours': _n(r.hours) or sum(_hours(c) for c in t.values()),
                     'zet': _n(r.zet) or tot.get('ЗЕТ', 0),
                     'ctl': [(k, CTL_TITLE.get(k, k), ', '.join(str(x) for x in sorted(set(ctl[k]))))
                             for k in sorted(ctl, key=lambda k: CTL_ORDER.index(k) if k in CTL_ORDER else 99)],
                     'dept': (r.department.short_name or r.department.name) if r.department else ''})
    sems = sorted(sems)
    if sem is not None and sem not in sems:
        sem = None

    blocks = OrderedDict()
    for d in data:
        b = _block(d['row'].cycle_code or d['row'].code)
        cyc = d['row'].cycle_code or b
        blk = blocks.setdefault(b, {'code': b, 'title': BLOCK_TITLE.get(b, b), 'cycles': OrderedDict(), 'zet': 0, 'hours': 0})
        c = blk['cycles'].setdefault(cyc, {'code': cyc, 'title': d['row'].cycle_title or '', 'rows': [], 'zet': 0, 'hours': 0})
        c['rows'].append(d)
        if not d['row'].optional:
            c['zet'] += d['zet']; c['hours'] += d['hours']
            blk['zet'] += d['zet']; blk['hours'] += d['hours']

    by_sem = {}
    for s_no in sems:
        cells = [d['terms'].get(s_no) for d in data if not d['row'].optional]
        cells = [c for c in cells if c]
        ctl = defaultdict(int)
        for c in cells:
            for x in c.get('ctl', []):
                ctl[x] += 1
        by_sem[s_no] = {'zet': sum(_n(c.get('ЗЕТ')) for c in cells), 'hours': sum(_hours(c) for c in cells),
                        'contact': sum(_n(c.get(k)) for c in cells for k in CONTACT),
                        'exams': ctl.get('Эк', 0), 'credits': ctl.get('За', 0) + ctl.get('ЗаО', 0),
                        'projects': ctl.get('КП', 0) + ctl.get('КР', 0)}
    per = plan.terms_per_course or 2
    courses = OrderedDict()
    for s_no in sems:
        courses.setdefault((s_no - 1) // per + 1, []).append(s_no)
    main = [d for d in data if not d['row'].optional]
    return {'plan': plan, 'blocks': blocks, 'sems': sems, 'sem': sem, 'courses': courses, 'by_sem': by_sem,
            'detail': DETAIL, 'rows_count': len(data),
            'zet': sum(d['zet'] for d in main), 'hours': sum(d['hours'] for d in main),
            'exams': sum(v['exams'] for v in by_sem.values()), 'credits': sum(v['credits'] for v in by_sem.values())}


def plans_list(args, per_page=50):
    """Список планов: поиск, фильтры по учебному году, форме обучения, году набора."""
    from math import ceil
    from extensions import db
    from models import AcademicPlan, PlanRow
    from sqlalchemy import func
    f = {'q': (args.get('q') or '').strip(), 'year': (args.get('year') or '').strip(),
         'form': (args.get('form') or '').strip(), 'start': args.get('start', type=int)}
    page = max(1, args.get('page', 1, type=int) or 1)
    plans = AcademicPlan.query.all()
    years = sorted({p.year for p in plans if p.year}, reverse=True)
    forms = sorted({p.study_form for p in plans if getattr(p, 'study_form', None)})
    starts = sorted({p.start_year for p in plans if getattr(p, 'start_year', None)}, reverse=True)
    words = [w.casefold().replace('ё', 'е') for w in f['q'].split()]
    out = []
    for p in plans:
        if f['year'] and p.year != f['year']:
            continue
        if f['form'] and getattr(p, 'study_form', None) != f['form']:
            continue
        if f['start'] and getattr(p, 'start_year', None) != f['start']:
            continue
        text = ' '.join(x for x in (p.name, p.title, p.specialty, p.code, p.plan_type, p.qualification) if x)
        text = text.casefold().replace('ё', 'е')
        if words and not all(w in text for w in words):
            continue
        out.append(p)
    out.sort(key=lambda p: (p.year or '', p.code or '', p.start_year or 0, p.study_form or '', p.name or ''), reverse=True)
    total = len(out)
    pages = max(1, ceil(total / per_page)); page = min(page, pages)
    items = out[(page - 1) * per_page: page * per_page]
    ids = [p.id for p in items]
    rows = dict(db.session.query(PlanRow.plan_id, func.count(PlanRow.id)).filter(PlanRow.plan_id.in_(ids or [-1]))
                .group_by(PlanRow.plan_id).all())
    zet = dict(db.session.query(PlanRow.plan_id, func.sum(PlanRow.zet)).filter(PlanRow.plan_id.in_(ids or [-1]),
               db.or_(PlanRow.optional == False, PlanRow.optional.is_(None)))  # noqa: E712
               .group_by(PlanRow.plan_id).all())
    for p in items:
        p.n_rows = rows.get(p.id) or len(p.subjects)
        p.n_zet = zet.get(p.id)
    return {'items': items, 'total': total, 'total_all': len(plans), 'page': page, 'pages': pages, 'f': f,
            'years': years, 'forms': forms, 'starts': starts,
            'active': bool(words or f['year'] or f['form'] or f['start'])}
