"""Время пар (3.7.20): разбор звонков, проверка (пересечения, перемены, пропуски), сохранение всей сетки разом,
звонки филиалов. Используется страницами администратора и заведующего отделением."""
from collections import Counter
from datetime import date

MAX_PAIRS = 12


def to_min(s):
    """'09:05' / '9:05' / '09:05:00' → 545; иначе None."""
    try:
        parts = str(s or '').strip().split(':')
        h, m = int(parts[0]), int(parts[1])
    except (ValueError, IndexError):
        return None
    return h * 60 + m if 0 <= h < 24 and 0 <= m < 60 else None


def fmt(n):
    return f'{n // 60:02d}:{n % 60:02d}'


def plural(n, one, few, many):
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def dur_label(m):
    if m is None:
        return '—'
    h, mm = divmod(int(m), 60)
    if not h:
        return f'{mm} мин'
    return f'{h} ч {mm} мин' if mm else f'{h} ч'


def analyse(items):
    """items: [{'num','start','end','active'}] → (rows, problems, summary).
    Перемена считается по времени: от конца пары до начала следующей включённой."""
    rows = []
    for it in sorted(items, key=lambda x: (x['num'], to_min(x['start']) or 0)):
        s, e = to_min(it['start']), to_min(it['end'])
        rows.append(dict(it, s=s, e=e, dur=(e - s) if s is not None and e is not None else None,
                         gap=None, issues=[], warns=[]))
    act = [r for r in rows if r['active'] and r['s'] is not None and r['e'] is not None]
    durs = Counter(r['dur'] for r in act if r['dur'] and r['dur'] > 0)
    usual = durs.most_common(1)[0][0] if durs else None
    problems = []
    seen = Counter(r['num'] for r in rows)
    for r in rows:
        if seen[r['num']] > 1:
            r['issues'].append(f'номер {r["num"]} повторяется')
        if r['s'] is None or r['e'] is None:
            r['issues'].append('время указано неверно')
        elif r['e'] <= r['s']:
            r['issues'].append('конец должен быть позже начала')
        elif r['active'] and usual and r['dur'] != usual and durs[usual] > 1:
            r['warns'].append(f'{"длиннее" if r["dur"] > usual else "короче"} остальных: {r["dur"]} мин вместо {usual}')
    for a, b in zip(act, act[1:]):
        if a['e'] is None or b['s'] is None:
            continue
        a['gap'] = b['s'] - a['e']
        if a['gap'] < 0:
            b['issues'].append(f'начинается раньше, чем заканчивается {a["num"]} пара')
        elif a['gap'] < 5:
            a['warns'].append(f'перемена после пары всего {a["gap"]} мин')
    nums = sorted({r['num'] for r in act})
    missing = [n for n in range(1, nums[-1] + 1) if n not in nums] if nums else []
    if missing:
        problems.append(('warn', 'Номера идут с пропуском: нет ' + ', '.join(f'{n}' for n in missing)
                         + (' пары' if len(missing) == 1 else ' пар')
                         + '. В расписании номер пары определяет время — проверьте, что так и задумано.'))
    for r in rows:
        for t in r['issues']:
            problems.append(('fail', f'{r["num"]} пара: {t}'))
        for t in r['warns']:
            problems.append(('warn', f'{r["num"]} пара: {t}'))
    summary = None
    if act:
        first, last = min(r['s'] for r in act), max(r['e'] for r in act)
        summary = {'count': len(act), 'first': fmt(first), 'last': fmt(last), 'span': dur_label(last - first),
                   'class_time': dur_label(sum(max(r['dur'] or 0, 0) for r in act)), 'usual': usual,
                   'count_label': plural(len(act), 'пара', 'пары', 'пар')}
    return rows, problems, summary


def _items_from_db():
    from models import LessonTime
    return [{'id': lt.id, 'num': lt.lesson_number, 'start': (lt.start_time or '')[:5], 'end': (lt.end_time or '')[:5],
             'active': lt.is_active is not False}
            for lt in LessonTime.query.order_by(LessonTime.lesson_number).all()]


def usage():
    """Сколько занятий впереди стоит на каждом номере пары (в текущей области филиала)."""
    from extensions import db
    from models import TimetableEntry
    try:
        return dict(db.session.query(TimetableEntry.lesson_number, db.func.count(TimetableEntry.id))
                    .filter(TimetableEntry.lesson_date >= date.today(), TimetableEntry.lesson_number.isnot(None))
                    .group_by(TimetableEntry.lesson_number).all())
    except Exception:
        db.session.rollback()
        return {}


def _branch_sets():
    """{branch_id|None: ((num, start, end), …)} включённых звонков по всем филиалам — прямым SQL, без фильтра филиала."""
    from extensions import db
    from sqlalchemy import text
    out = {}
    for bid, n, s, e in db.session.execute(text(
            'SELECT branch_id, lesson_number, start_time, end_time FROM lesson_times '
            'WHERE is_active IS NULL OR is_active != 0 ORDER BY lesson_number')).all():
        out.setdefault(bid, []).append((n, (s or '')[:5], (e or '')[:5]))
    return {k: tuple(v) for k, v in out.items()}


def branches_panel(ctx):
    """Для головной организации: краткая сводка звонков филиалов. Для филиала: совпадают ли с головной."""
    if not ctx or not ctx.get('on'):
        return None
    try:
        sets = _branch_sets()
    except Exception:
        return None
    head = sets.get(None, ())
    sc = ctx.get('scope')
    if isinstance(sc, int) and sc > 0:
        own = sets.get(sc, ())
        return {'mode': 'branch', 'same': own == head, 'head_count': len(head),
                'head_label': f'{len(head)} {plural(len(head), "пара", "пары", "пар")}',
                'head_range': f'{head[0][1]}–{head[-1][2]}' if head else ''}
    if not ctx.get('can_switch'):
        return None
    from utils import branches as B
    items = []
    for b in B.all_branches():
        own = sets.get(b.id, ())
        items.append({'id': b.id, 'name': b.name, 'count': len(own), 'same': own == head,
                      'label': f'{len(own)} {plural(len(own), "пара", "пары", "пар")}',
                      'range': f'{own[0][1]}–{own[-1][2]}' if own else ''})
    return {'mode': 'head', 'items': items} if items else None


def page_context(ctx=None):
    items = _items_from_db()
    rows, problems, summary = analyse(items)
    use = usage()
    defined = {r['num'] for r in rows if r['active']}
    orphan = sorted(n for n, c in use.items() if c and n not in defined)
    if orphan:
        problems.insert(0, ('fail', 'В расписании впереди есть занятия на ' + ', '.join(map(str, orphan))
                            + (' пару' if len(orphan) == 1 else ' пары') + ', а времени для '
                            + ('неё' if len(orphan) == 1 else 'них') + ' нет — добавьте или включите.'))
    for r in rows:
        r['used'] = use.get(r['num'], 0)
    return {'rows': rows, 'problems': problems, 'summary': summary, 'items': items,
            'branches_panel': branches_panel(ctx), 'max_pairs': MAX_PAIRS}


def parse_form(form):
    """Сетка из формы «Изменить»: списки num[], start[], end[], active[]. → (items, ошибки)."""
    nums, starts, ends, acts = (form.getlist(k) for k in ('num', 'start', 'end', 'active'))
    items, errs = [], []
    for i, (n, s, e) in enumerate(zip(nums, starts, ends)):
        n, s, e = (n or '').strip(), (s or '').strip(), (e or '').strip()
        if not (n or s or e):
            continue
        try:
            num = int(n)
        except ValueError:
            errs.append(f'строка {i + 1}: номер пары — число'); continue
        if not 1 <= num <= MAX_PAIRS:
            errs.append(f'строка {i + 1}: номер пары от 1 до {MAX_PAIRS}'); continue
        if to_min(s) is None or to_min(e) is None:
            errs.append(f'{num} пара: укажите начало и конец'); continue
        items.append({'num': num, 'start': fmt(to_min(s)), 'end': fmt(to_min(e)),
                      'active': (acts[i] if i < len(acts) else '1') != '0'})
    if not items and not errs:
        errs.append('нужна хотя бы одна пара')
    if items:
        _rows, problems, _s = analyse(items)
        errs += [t for st, t in problems if st == 'fail']
    return items, errs


def save_items(items):
    """Заменяет звонки текущей области (головная или филиал) на items. Перемена — по времени до следующей пары."""
    from extensions import db
    from models import LessonTime
    rows, _p, _s = analyse(items)
    old = {(lt.lesson_number, (lt.start_time or '')[:5], (lt.end_time or '')[:5], lt.is_active is not False)
           for lt in LessonTime.query.all()}
    LessonTime.query.delete(synchronize_session=False)
    db.session.flush()
    for r in rows:
        db.session.add(LessonTime(lesson_number=r['num'], start_time=r['start'], end_time=r['end'],
                                  is_active=r['active'], break_duration=max(r['gap'], 0) if r['gap'] is not None else 10))
    new = {(r['num'], r['start'], r['end'], r['active']) for r in rows}
    return len(new - old), len(old - new)


def copy_head(branch_id):
    """Филиалу — звонки головной организации (свои удаляются)."""
    from extensions import db
    from models import LessonTime
    head = [r for r in _branch_sets().get(None, ())]
    if not head:
        return 0
    LessonTime.query.delete(synchronize_session=False)
    db.session.flush()
    items = [{'num': n, 'start': s, 'end': e, 'active': True} for n, s, e in head]
    rows, _p, _s = analyse(items)
    for r in rows:
        db.session.add(LessonTime(lesson_number=r['num'], start_time=r['start'], end_time=r['end'], is_active=True,
                                  break_duration=max(r['gap'], 0) if r['gap'] is not None else 10, branch_id=branch_id))
    return len(rows)
