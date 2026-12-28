"""3.7.0: составление расписания — шаблон недели из нагрузки, проверка конфликтов, раскладка на даты.

Шаблон (ScheduleSlot) — пары группы по дням недели на семестр: каждую неделю, по числителю или по знаменателю.
Раскладка создаёт занятия по датам (TimetableEntry, разовые) — их видят журнал, замены, публичное расписание.
Числитель — нечётная неделя от начала семестра (как в заменах и журнале).
"""
import re
from collections import defaultdict
from datetime import date, timedelta

DAYS = {1: 'Понедельник', 2: 'Вторник', 3: 'Среда', 4: 'Четверг', 5: 'Пятница', 6: 'Суббота'}
DAYS_SHORT = {1: 'Пн', 2: 'Вт', 3: 'Ср', 4: 'Чт', 5: 'Пт', 6: 'Сб'}
WEEK = {'both': 'каждую неделю', 'odd': 'числитель', 'even': 'знаменатель'}
WEEK_SHORT = {'both': '', 'odd': 'чис.', 'even': 'знам.'}
KINDS = ['Лек', 'Пр', 'Лаб', 'Сем']
KIND_TITLE = {'Лек': 'лекция', 'Пр': 'практика', 'Лаб': 'лабораторная', 'Сем': 'семинар'}
CLASS_TYPE = {'Лек': 'Лекция', 'Пр': 'Практическое занятие', 'Лаб': 'Лабораторная работа', 'Сем': 'Семинар'}
TERMS = {'autumn': 'Осенний семестр', 'spring': 'Весенний семестр'}
PAIR_HOURS = 2
EDIT_ROLES = {'admin', 'dispatcher'}
VIEW_ROLES = EDIT_ROLES | {'methodist', 'dean', 'department_head'}


def year_now(today=None):
    from utils.study_year import current
    return current(today)['year']


def term_now(today=None):
    from utils.study_year import current
    return current(today)['semester']


def term_dates(year, term):
    """Даты семестра по умолчанию: осень 1 сен — 31 дек, весна 9 фев — 30 июн."""
    y = int(str(year)[:4])
    return (date(y, 9, 1), date(y, 12, 31)) if term == 'autumn' else (date(y + 1, 2, 9), date(y + 1, 6, 30))


def weeks_in(d_from, d_to):
    return max(1, ((d_to - d_from).days + 1 + 6) // 7)


def overlap(a, b):
    """Пересекаются ли недели: каждую с любой, числитель с числителем, знаменатель со знаменателем."""
    return a == 'both' or b == 'both' or a == b


def per_week(week_type):
    return 1.0 if (week_type or 'both') == 'both' else 0.5


def kind_of_text(text):
    t = (text or '').strip().lower()
    for k, pre in (('Лек', 'лек'), ('Лаб', 'лаб'), ('Сем', 'сем'), ('Пр', 'пр')):
        if t.startswith(pre):
            return k
    return None


def kind_of_entry(e):
    if e.class_type:
        k = kind_of_text(e.class_type.name)
        if k:
            return k
    return kind_of_text(e.subject.title if e.subject else '')


def clean_title(title):
    try:
        from utils.teacher_home import split_kind
        return split_kind(title)[1]
    except Exception:
        return (title or '').strip()


def lesson_times():
    from models import LessonTime
    out = {lt.lesson_number: lt for lt in LessonTime.query.filter(LessonTime.is_active.isnot(False)).order_by(LessonTime.lesson_number)}
    if not out:
        out = {n: None for n in range(1, 7)}
    return out


def class_type_id(kind):
    from models import ClassType
    name = CLASS_TYPE.get(kind)
    if not name:
        return None
    ct = ClassType.query.filter_by(name=name).first()
    return ct.id if ct else None


def subject_id_for(title):
    from extensions import db
    from models import Subject
    title = (title or '').strip()[:100] or 'Без названия'
    s = Subject.query.filter_by(title=title).first()
    if not s:
        s = Subject(title=title)
        db.session.add(s)
        db.session.flush()
    return s.id


# ── шаблон и конфликты ──────────────────────────────────────────────────────

def slots(year, term, **flt):
    from models import ScheduleSlot
    q = ScheduleSlot.query.filter_by(academic_year=year, term=term)
    for k, v in flt.items():
        if v is not None:
            q = q.filter(getattr(ScheduleSlot, k).in_(v) if isinstance(v, (list, set, tuple)) else getattr(ScheduleSlot, k) == v)
    return q.all()


def conflicts_for(year, term, day, pair, week_type, group_ids, teacher_id=None, auditorium_id=None, subgroup=None,
                  stream=None, exclude=()):
    """Что мешает поставить пару: [(вид, текст)], вид — group | teacher | room."""
    from models import ScheduleSlot
    out = []
    near = [s for s in ScheduleSlot.query.filter_by(academic_year=year, term=term, day=day, pair=pair).all()
            if s.id not in exclude and overlap(s.week_type, week_type)]
    for s in near:
        same_stream = stream and s.stream == stream
        if s.group_id in group_ids and not same_stream:
            if subgroup and s.subgroup and s.subgroup != subgroup:
                continue
            out.append(('group', f'у группы {s.group.name} уже стоит «{s.subject.title}»'))
        if teacher_id and s.teacher_id == teacher_id and not same_stream and s.group_id not in group_ids:
            out.append(('teacher', f'{s.teacher.name} в это время ведёт «{s.subject.title}» у {s.group.name}'
                                   f'{" (" + s.auditorium.number + ")" if s.auditorium else ""}'))
        if auditorium_id and s.auditorium_id == auditorium_id and not same_stream and s.group_id not in group_ids:
            out.append(('room', f'аудитория {s.auditorium.number} занята: {s.group.name}, «{s.subject.title}»'))
    if teacher_id:                                             # 3.7.42: ограничения преподавателя — предупреждение
        from utils import schedule_plus as SP
        L = SP.limits().get(teacher_id)
        if L:
            why = SP.reason(L, day, pair)
            if not why and L['max_day']:
                busy = {(s.pair) for s in ScheduleSlot.query.filter_by(academic_year=year, term=term, day=day, teacher_id=teacher_id).all()
                        if s.id not in exclude and not (stream and s.stream == stream)}
                if pair not in busy and len(busy) >= L['max_day']:
                    why = f'уже {len(busy)} пар в этот день, просил не больше {L["max_day"]}'
            if why:
                from models import Teacher
                t = Teacher.query.get(teacher_id)
                out.append(('limit', f'{t.name if t else "преподаватель"}: {why}'))
    seen, uniq = set(), []
    for c in out:
        if c not in seen:
            seen.add(c); uniq.append(c)
    return uniq


def all_conflicts(year, term):
    """{id пары: [текст]} — пары шаблона семестра, у которых есть пересечения."""
    by = defaultdict(list)
    for s in slots(year, term):
        by[(s.day, s.pair)].append(s)
    bad = defaultdict(list)
    for items in by.values():
        for i, a in enumerate(items):
            for b in items[i + 1:]:
                if not overlap(a.week_type, b.week_type) or (a.stream and a.stream == b.stream):
                    continue
                if a.group_id == b.group_id and not (a.subgroup and b.subgroup and a.subgroup != b.subgroup):
                    msg = f'у группы {a.group.name} две пары'
                    bad[a.id].append(msg); bad[b.id].append(msg)
                if a.teacher_id and a.teacher_id == b.teacher_id and a.group_id != b.group_id:
                    msg = f'{a.teacher.name}: {a.group.name} и {b.group.name}'
                    bad[a.id].append(msg); bad[b.id].append(msg)
                if a.auditorium_id and a.auditorium_id == b.auditorium_id and a.group_id != b.group_id:
                    msg = f'ауд. {a.auditorium.number}: {a.group.name} и {b.group.name}'
                    bad[a.id].append(msg); bad[b.id].append(msg)
    try:
        from utils import schedule_plus as SP
        for sid, msgs in SP.violations(year, term)[0].items():
            bad[sid].extend(msgs)
    except Exception:
        pass
    return bad


def free_rooms(year, term, day, pair, week_type, stream=None, exclude=()):
    """Аудитории: [(аудитория, занята_кем_или_None)], свободные первыми."""
    from models import Auditorium
    busy = {}
    for s in slots(year, term, day=day, pair=pair):
        if s.id in exclude or not s.auditorium_id or not overlap(s.week_type, week_type) or (stream and s.stream == stream):
            continue
        busy[s.auditorium_id] = f'{s.group.name}, {s.subject.title}'
    rooms = Auditorium.query.order_by(Auditorium.number).all()
    return sorted([(r, busy.get(r.id)) for r in rooms], key=lambda x: (x[1] is not None, _natural(x[0].number)))


def _natural(s):
    return [int(x) if x.isdigit() else x for x in re.split(r'(\d+)', str(s or ''))]


# ── что поставить: нагрузка группы ───────────────────────────────────────────

def load_items(year, term, group_id, weeks):
    """Аудиторная нагрузка группы на семестр и сколько уже стоит в шаблоне.
    [{key, title, subject_id, kind, teacher_id, teacher, subgroup, hours, need, have, stream_groups, state}]"""
    from models import LoadRow
    from utils.load import term_of
    rows = LoadRow.query.filter(LoadRow.academic_year == year, LoadRow.group_id == group_id, LoadRow.kind.in_(KINDS)).all()
    items = {}
    for r in rows:
        t = term_of(r.semester)
        if t and t != term:
            continue
        key = (r.subject_id or r.title, r.kind, r.teacher_id, r.subgroup)
        it = items.setdefault(key, {'title': clean_title(r.title), 'subject_id': r.subject_id, 'kind': r.kind,
                                    'teacher_id': r.teacher_id, 'teacher': r.teacher.name if r.teacher else (r.teacher_name or 'вакансия'),
                                    'subgroup': r.subgroup, 'hours': 0.0, 'streams': set()})
        it['hours'] += r.hours or 0
        if r.stream:
            it['streams'].add(r.stream)
    have = defaultdict(float)
    for s in slots(year, term, group_id=group_id):
        have[(s.subject_id, s.kind, s.teacher_id, s.subgroup)] += per_week(s.week_type)
    out = []
    for key, it in items.items():
        need = it['hours'] / PAIR_HOURS / max(weeks, 1)
        h = have.get((it['subject_id'], it['kind'], it['teacher_id'], it['subgroup']), 0.0)
        it['need'] = round(need, 2)
        it['have'] = h
        it['state'] = 'ok' if abs(h - need) < 0.26 else ('more' if h > need else ('none' if h == 0 else 'less'))
        it['stream_groups'] = stream_groups(year, term, it) if it['streams'] and it['kind'] == 'Лек' else []
        it['key'] = '|'.join(str(x or '') for x in (it['subject_id'], it['title'], it['kind'], it['teacher_id'], it['subgroup']))
        it.pop('streams')
        out.append(it)
    order = {'none': 0, 'less': 1, 'more': 2, 'ok': 3}
    return sorted(out, key=lambda x: (order[x['state']], x['title'].lower(), KINDS.index(x['kind']) if x['kind'] in KINDS else 9))


def stream_groups(year, term, it):
    """Группы того же потока (лекция для нескольких групп): та же дисциплина, преподаватель и номер потока."""
    from models import LoadRow
    from utils.load import term_of
    if not it.get('teacher_id'):
        return []
    q = LoadRow.query.filter(LoadRow.academic_year == year, LoadRow.kind == it['kind'], LoadRow.teacher_id == it['teacher_id'],
                             LoadRow.stream.in_(list(it['streams'])), LoadRow.group_id.isnot(None))
    out = {}
    for r in q.all():
        if (term_of(r.semester) in (None, term)) and clean_title(r.title).lower() == it['title'].lower() and r.group:
            out[r.group_id] = r.group.name
    return sorted(out.items(), key=lambda x: x[1]) if len(out) > 1 else []


# ── сетки ────────────────────────────────────────────────────────────────────

def grid(items_by_cell, days=(1, 2, 3, 4, 5, 6)):
    return {(d, p): items_by_cell.get((d, p), []) for d in days for p in lesson_times()}


def cells(slot_list):
    out = defaultdict(list)
    for s in slot_list:
        out[(s.day, s.pair)].append(s)
    for v in out.values():
        v.sort(key=lambda s: ({'both': 0, 'odd': 1, 'even': 2}.get(s.week_type, 3), s.subgroup or 0))
    return out


def group_hours(year, term, group_id):
    return sum(per_week(s.week_type) for s in slots(year, term, group_id=group_id)) * PAIR_HOURS


# ── раскладка на даты ────────────────────────────────────────────────────────

def days_off(d_from, d_to):
    """Даты без занятий: выходные праздники и каникулы."""
    from models import Holiday
    out = set()
    try:
        for h in Holiday.query.filter(Holiday.date_start <= d_to).all():
            end = h.date_end or h.date_start
            if end < d_from or not (h.is_day_off or h.event_type in ('federal', 'vacation')):
                continue
            d = max(h.date_start, d_from)
            while d <= min(end, d_to):
                out.add(d)
                d += timedelta(days=1)
    except Exception:
        pass
    return out


def is_odd(d):
    from utils.substitutions import _odd_week
    return _odd_week(d)


def plan_dates(year, term, group_ids, d_from, d_to):
    """Что создаст раскладка: [(слот, дата)] и даты, пропущенные из-за праздников."""
    off = days_off(d_from, d_to)
    by_day = defaultdict(list)
    for s in slots(year, term, group_id=list(group_ids)):
        by_day[s.day].append(s)
    out, skipped = [], set()
    d = d_from
    while d <= d_to:
        dow = d.isoweekday()
        if dow in by_day:
            if d in off:
                skipped.add(d)
            else:
                odd = is_odd(d)
                for s in by_day[dow]:
                    if s.week_type == 'both' or (s.week_type == 'odd') == odd:
                        out.append((s, d))
        d += timedelta(days=1)
    return out, sorted(skipped)


def existing_dated(group_ids, d_from, d_to):
    """Занятия по датам у групп за период: (созданные шаблоном, остальные, занятые журналом/посещаемостью)."""
    from extensions import db
    from models import TimetableEntry, ScheduleGen, Attendance, LessonRecord
    ids = list(group_ids)
    q = TimetableEntry.query.filter(TimetableEntry.group_id.in_(ids or [-1]), TimetableEntry.is_recurring.is_(False),
                                    TimetableEntry.lesson_date >= d_from, TimetableEntry.lesson_date <= d_to)
    entries = q.all()
    eids = [e.id for e in entries]
    gen, used = set(), set()
    for i in range(0, len(eids), 800):
        part = eids[i:i + 800]
        gen |= {x for (x,) in db.session.query(ScheduleGen.entry_id).filter(ScheduleGen.entry_id.in_(part))}
        used |= {x for (x,) in db.session.query(Attendance.timetable_id).filter(Attendance.timetable_id.in_(part))}
        try:
            used |= {x for (x,) in db.session.query(LessonRecord.timetable_id).filter(LessonRecord.timetable_id.in_(part))}
        except Exception:
            db.session.rollback()
    return entries, gen, used


def generate(year, term, group_ids, d_from, d_to, replace_all, user_id=None):
    """Раскладка шаблона на даты. replace_all — убрать и занятия, введённые не шаблоном (например, из ММИС).
    Занятия, по которым уже есть посещаемость или записи журнала, не трогаем. Возвращает счётчики."""
    from extensions import db
    from models import TimetableEntry, ScheduleGen, Substitution, LessonTime
    entries, gen, used = existing_dated(group_ids, d_from, d_to)
    removed = kept = 0
    keep_cells = set()
    for e in entries:
        if e.id in used or (e.id not in gen and not replace_all):
            kept += 1
            keep_cells.add((e.group_id, e.lesson_date, e.lesson_number))
            continue
        Substitution.query.filter_by(timetable_id=e.id).update({'timetable_id': None})
        ScheduleGen.query.filter_by(entry_id=e.id).delete()
        db.session.delete(e)
        removed += 1
    db.session.flush()
    times = {lt.lesson_number: lt for lt in LessonTime.query.all()}
    plan, skipped = plan_dates(year, term, group_ids, d_from, d_to)
    created = 0
    sem = 'Осень' if term == 'autumn' else 'Весна'
    pending = []
    for s, d in plan:
        if (s.group_id, d, s.pair) in keep_cells and not s.subgroup:
            continue
        lt = times.get(s.pair)
        e = TimetableEntry(group_id=s.group_id, subject_id=s.subject_id, teacher_id=s.teacher_id or _no_teacher(),
                           auditorium_id=s.auditorium_id, class_type_id=s.class_type_id, lesson_date=d, day_of_week=d.isoweekday(),
                           lesson_number=s.pair, start_time=_t(lt.start_time) if lt else None, end_time=_t(lt.end_time) if lt else None,
                           week_type='both', is_recurring=False, semester=sem, academic_year=year, created_by=user_id,
                           notes=(s.note or None))
        db.session.add(e)
        pending.append((e, s.id))
        created += 1
        if len(pending) >= 500:
            db.session.flush()
            db.session.add_all([ScheduleGen(entry_id=e.id, slot_id=sid) for e, sid in pending])
            pending = []
    db.session.flush()
    db.session.add_all([ScheduleGen(entry_id=e.id, slot_id=sid) for e, sid in pending])
    return {'created': created, 'removed': removed, 'kept': kept, 'skipped_days': len(skipped)}


def _t(s):
    from datetime import time
    m = re.match(r'(\d{1,2})[:.](\d{2})', str(s or ''))
    return time(int(m.group(1)), int(m.group(2))) if m else None


def _no_teacher():
    from extensions import db
    from models import Teacher
    t = Teacher.query.filter_by(name='Преподаватель не указан').first()
    if not t:
        t = Teacher(name='Преподаватель не указан')
        db.session.add(t)
        db.session.flush()
    return t.id


# ── шаблон из расписания по датам ────────────────────────────────────────────

def from_dates(year, term, group_ids, monday, user_id=None, replace=False):
    """Шаблон из двух недель расписания по датам, начиная с monday: пара в обе недели — «каждую неделю»,
    только в одну — числитель или знаменатель (по чётности той недели). Возвращает счётчики."""
    from extensions import db
    from models import TimetableEntry, ScheduleSlot
    monday = monday - timedelta(days=monday.weekday())
    w1, w2 = monday, monday + timedelta(days=7)
    q = TimetableEntry.query.filter(TimetableEntry.group_id.in_(list(group_ids) or [-1]), TimetableEntry.is_recurring.is_(False),
                                    TimetableEntry.lesson_date >= w1, TimetableEntry.lesson_date < w2 + timedelta(days=7))
    seen = defaultdict(dict)        # ключ пары → {номер недели: запись}
    for e in q.all():
        if not e.lesson_number or e.lesson_date.isoweekday() > 6:
            continue
        wk = 0 if e.lesson_date < w2 else 1
        title = clean_title(e.subject.title if e.subject else '')
        key = (e.group_id, e.lesson_date.isoweekday(), e.lesson_number, title.lower(), e.teacher_id)
        seen[key][wk] = e
    odd1 = is_odd(w1)
    if replace:
        ScheduleSlot.query.filter(ScheduleSlot.academic_year == year, ScheduleSlot.term == term,
                                  ScheduleSlot.group_id.in_(list(group_ids))).delete(synchronize_session=False)
        db.session.flush()
    busy = {(s.group_id, s.day, s.pair) for s in slots(year, term, group_id=list(group_ids))}
    created = skipped = 0
    streams = defaultdict(list)
    new = []
    for (gid, day, pair, title_l, tid), weeks in seen.items():
        if (gid, day, pair) in busy:
            skipped += 1
            continue
        e = weeks.get(0) or weeks.get(1)
        if len(weeks) == 2:
            wt = 'both'
        else:
            wk_odd = odd1 if 0 in weeks else not odd1
            wt = 'odd' if wk_odd else 'even'
        title = clean_title(e.subject.title if e.subject else '')
        kind = kind_of_entry(e)
        sid = subject_id_for(title) if title != (e.subject.title if e.subject else '') else e.subject_id
        s = ScheduleSlot(academic_year=year, term=term, group_id=gid, day=day, pair=pair, week_type=wt, subject_id=sid, kind=kind,
                         class_type_id=e.class_type_id or class_type_id(kind), teacher_id=tid, auditorium_id=e.auditorium_id,
                         created_by=user_id)
        db.session.add(s)
        new.append(s)
        if tid:
            streams[(day, pair, wt, title_l, tid)].append(s)
        created += 1
    for k, items in streams.items():
        if len(items) > 1:
            import zlib
            key = f'p{k[0]}{k[1]}{k[2][0]}{k[4]}-' + str(zlib.crc32(k[3].encode()))
            for s in items:
                s.stream = key[:40]
    db.session.flush()
    return {'created': created, 'skipped': skipped}


# ── неделя по датам ──────────────────────────────────────────────────────────

def week_entries(monday, group_id=None, teacher_id=None, auditorium_id=None):
    """Занятия недели по датам (с учётом повторяющихся): {(день, пара): [запись]}."""
    from utils.substitutions import day_entries
    out = defaultdict(list)
    for i in range(6):
        d = monday + timedelta(days=i)
        for e in day_entries(d, group_id=group_id, teacher_id=teacher_id):
            if auditorium_id and e.auditorium_id != auditorium_id:
                continue
            out[(d.isoweekday(), e.lesson_number or 0)].append(e)
    return out


def week_entries_room(monday, auditorium_id):
    from models import TimetableEntry
    out = defaultdict(list)
    sunday = monday + timedelta(days=6)
    for e in TimetableEntry.query.filter(TimetableEntry.auditorium_id == auditorium_id, TimetableEntry.is_recurring.is_(False),
                                         TimetableEntry.lesson_date >= monday, TimetableEntry.lesson_date <= sunday).all():
        out[(e.lesson_date.isoweekday(), e.lesson_number or 0)].append(e)
    return out


# ── 3.7.1: группа по умолчанию, подсказки, просмотр ─────────────────────────

def busiest_group(d_from, d_to, year=None, term=None):
    """Группа, с которой открыть страницу: с шаблоном, иначе с наибольшим числом занятий по датам за период."""
    from extensions import db
    from models import TimetableEntry, ScheduleSlot, StudentGroup
    active = {g.id for g in StudentGroup.active().all()}
    if year and term:
        for (gid,) in db.session.query(ScheduleSlot.group_id).filter_by(academic_year=year, term=term).distinct():
            if gid in active:
                return gid
    rows = (db.session.query(TimetableEntry.group_id, db.func.count(TimetableEntry.id))
            .filter(TimetableEntry.lesson_date >= d_from, TimetableEntry.lesson_date <= d_to)
            .group_by(TimetableEntry.group_id).order_by(db.func.count(TimetableEntry.id).desc()).all())
    for gid, _ in rows:
        if gid in active:
            return gid
    return None


def dated_info(group_id, d_from, d_to):
    """(число занятий по датам у группы в семестре, понедельник первой недели с занятиями)."""
    from extensions import db
    from models import TimetableEntry
    q = TimetableEntry.query.filter(TimetableEntry.group_id == group_id, TimetableEntry.is_recurring.is_(False),
                                    TimetableEntry.lesson_date >= d_from, TimetableEntry.lesson_date <= d_to)
    n = q.count()
    first = db.session.query(db.func.min(TimetableEntry.lesson_date)).filter(
        TimetableEntry.group_id == group_id, TimetableEntry.is_recurring.is_(False),
        TimetableEntry.lesson_date >= d_from, TimetableEntry.lesson_date <= d_to).scalar() if n else None
    if first and isinstance(first, str):
        from datetime import datetime as _dt
        first = _dt.strptime(first[:10], '%Y-%m-%d').date()
    monday = first - timedelta(days=first.weekday()) if first else None
    return n, monday


def view_item(e):
    """Занятие для показа: вид (Лек/Пр/Лаб/Сем), название без «лек …», остальное."""
    title = e.subject.title if e.subject else '—'
    return {'e': e, 'kind': kind_of_entry(e) or '', 'title': clean_title(title) or title}


def local_now():
    """Текущее время в часовом поясе учреждения (настройка timezone, по умолчанию Москва)."""
    from datetime import datetime
    try:
        import pytz
        from models import SystemSetting
        return datetime.now(pytz.timezone(SystemSetting.get('timezone', 'Europe/Moscow') or 'Europe/Moscow'))
    except Exception:
        return datetime.now()


def now_pair(times, now=None):
    """Номер идущей сейчас пары (или None)."""
    now = now or local_now()
    hm = now.strftime('%H:%M')
    for n, lt in times.items():
        if lt and lt.start_time <= hm <= lt.end_time:
            return n
    return None


# ── 3.7.2: конфликты сразу, доступность клеток, автосоставление ──────────────

WEEKS2 = ('odd', 'even')


def _weeks(wt):
    return WEEKS2 if (wt or 'both') == 'both' else (wt,)


def conflict_list(year, term):
    """Все конфликты шаблона семестра: [{'kind', 'text', 'day', 'pair', 'groups': [(id, имя)]}] без повторов."""
    out, seen = [], set()
    by = defaultdict(list)
    for s in slots(year, term):
        by[(s.day, s.pair)].append(s)
    for (day, pair), items in sorted(by.items()):
        for i, a in enumerate(items):
            for b in items[i + 1:]:
                if not overlap(a.week_type, b.week_type) or (a.stream and a.stream == b.stream):
                    continue
                found = []
                if a.group_id == b.group_id and not (a.subgroup and b.subgroup and a.subgroup != b.subgroup):
                    found.append(('group', f'у группы {a.group.name} две пары: «{a.subject.title}» и «{b.subject.title}»'))
                if a.teacher_id and a.teacher_id == b.teacher_id and a.group_id != b.group_id:
                    found.append(('teacher', f'{a.teacher.name} одновременно у {a.group.name} и {b.group.name}'))
                if a.auditorium_id and a.auditorium_id == b.auditorium_id and a.group_id != b.group_id:
                    found.append(('room', f'аудитория {a.auditorium.number}: {a.group.name} и {b.group.name}'))
                for kind, text in found:
                    key = (day, pair, text)
                    if key in seen:
                        continue
                    seen.add(key)
                    out.append({'kind': kind, 'text': text, 'day': day, 'pair': pair,
                                'groups': sorted({(a.group_id, a.group.name), (b.group_id, b.group.name)}, key=lambda x: x[1])})
    try:
        from utils import schedule_plus as SP
        out.extend(SP.violations(year, term)[1])
    except Exception:
        pass
    return out


def availability(year, term, group_ids, teacher_id=None, subgroup=None, stream=None):
    """Состояние клеток для выбранной нагрузки: {'g-день-пара': {'st': free|half|teacher|group, 'why': текст}}."""
    from models import ScheduleSlot
    q = ScheduleSlot.query.filter_by(academic_year=year, term=term)
    rows = q.all()
    gbusy, tbusy = defaultdict(list), defaultdict(list)
    for s in rows:
        if stream and s.stream == stream:
            continue
        for w in _weeks(s.week_type):
            if s.group_id in group_ids and not (subgroup and s.subgroup and s.subgroup != subgroup):
                gbusy[(s.group_id, s.day, s.pair, w)].append(s)
            if teacher_id and s.teacher_id == teacher_id and s.group_id not in group_ids:
                tbusy[(s.day, s.pair, w)].append(s)
    out = {}
    from utils import schedule_plus as SP
    L = SP.limits().get(teacher_id) if teacher_id else None
    tdays = defaultdict(set)
    if L and L['max_day']:
        for s in rows:
            if s.teacher_id == teacher_id and not (stream and s.stream == stream):
                tdays[s.day].add(s.pair)
    for g in group_ids:
        for d in DAYS:
            for p in lesson_times():
                lim = SP.reason(L, d, p) if L else None
                if L and not lim and L['max_day'] and p not in tdays[d] and len(tdays[d]) >= L['max_day']:
                    lim = f'у преподавателя уже {len(tdays[d])} пар в этот день'
                free_w = [w for w in WEEKS2 if not gbusy.get((g, d, p, w))]
                t_w = [w for w in WEEKS2 if tbusy.get((d, p, w))]
                if not free_w:
                    st, why = 'group', 'у группы уже пара'
                elif lim:
                    st, why = 'teacher', 'ограничение преподавателя: ' + lim
                elif t_w and set(t_w) >= set(free_w):
                    s = tbusy[(d, p, t_w[0])][0]
                    st, why = 'teacher', f'преподаватель занят: {s.group.name}, «{s.subject.title}»'
                elif len(free_w) == 1 or t_w:
                    ok = [w for w in free_w if w not in t_w]
                    st, why = 'half', 'свободно только: ' + ', '.join(WEEK[w] for w in ok)
                else:
                    st, why = 'free', ''
                out[f'{g}-{d}-{p}'] = {'st': st, 'why': why}
    return out


def dated_conflicts(monday):
    """Конфликты в занятиях по датам за неделю (все группы): {id занятия: [текст]} и список для показа."""
    from models import TimetableEntry
    sunday = monday + timedelta(days=6)
    rows = TimetableEntry.query.filter(TimetableEntry.is_recurring.is_(False), TimetableEntry.lesson_date >= monday,
                                       TimetableEntry.lesson_date <= sunday).all()
    by = defaultdict(list)
    for e in rows:
        by[(e.lesson_date, e.lesson_number or 0)].append(e)
    marks, items, seen = defaultdict(list), [], set()
    for (d, p), es in sorted(by.items()):
        for i, a in enumerate(es):
            for b in es[i + 1:]:
                same_subject = a.subject_id == b.subject_id or clean_title(a.subject.title if a.subject else '').lower() == \
                    clean_title(b.subject.title if b.subject else '').lower()
                found = []
                if a.group_id == b.group_id and not same_subject:
                    found.append(f'у группы {a.group.name} две пары')
                if a.teacher_id and a.teacher_id == b.teacher_id and a.group_id != b.group_id and not same_subject \
                        and a.teacher and a.teacher.name != 'Преподаватель не указан':
                    found.append(f'{a.teacher.name}: {a.group.name} и {b.group.name}')
                if a.auditorium_id and a.auditorium_id == b.auditorium_id and a.group_id != b.group_id and \
                        not (same_subject and a.teacher_id == b.teacher_id):
                    found.append(f'ауд. {a.auditorium.number}: {a.group.name} и {b.group.name}')
                for t in found:
                    marks[a.id].append(t); marks[b.id].append(t)
                    if (d, p, t) not in seen:
                        seen.add((d, p, t))
                        items.append({'date': d, 'pair': p, 'text': t, 'group_id': a.group_id})
    return marks, items


def auto_fill(year, term, group_ids, weeks, days=(1, 2, 3, 4, 5, 6), max_per_day=4, last_pair=None, rooms=True,
              rebuild=False, user_id=None):
    """Автосоставление шаблона по нагрузке. Ставит недостающие пары: без пересечений по группе, преподавателю
    и аудитории; равномерно по дням, без «окон», лекции ближе к началу дня; поток — сразу всем его группам.
    Половина пары в неделю — числитель. Возвращает (созданные id, не поставлено: [(группа, дисциплина, вид, причина)])."""
    from extensions import db
    from models import ScheduleSlot, StudentGroup, Auditorium, Student
    group_ids = list(dict.fromkeys(group_ids))
    from utils import schedule_plus as SP                       # 3.7.42: ограничения преподавателей — до любых изменений
    lims = SP.limits()
    if rebuild:
        ScheduleSlot.query.filter(ScheduleSlot.academic_year == year, ScheduleSlot.term == term,
                                  ScheduleSlot.group_id.in_(group_ids)).delete(synchronize_session=False)
        db.session.flush()
    pairs = sorted(p for p in lesson_times() if not last_pair or p <= last_pair)
    groups = {g.id: g for g in StudentGroup.query.filter(StudentGroup.id.in_(group_ids)).all()}
    size = dict(db.session.query(Student.group_id, db.func.count(Student.id)).filter(Student.group_id.in_(group_ids))
                .group_by(Student.group_id).all())
    all_rooms = sorted(Auditorium.query.all(), key=lambda r: (r.capacity or 0, _natural(r.number))) if rooms else []
    gb, tb, rb = defaultdict(set), defaultdict(set), defaultdict(set)    # (id, день, пара) → недели
    gday, tday, subj_day = defaultdict(int), defaultdict(int), defaultdict(set)
    for s in slots(year, term):
        ws = set(_weeks(s.week_type))
        gb[(s.group_id, s.day, s.pair)] |= ws
        if s.teacher_id:
            tb[(s.teacher_id, s.day, s.pair)] |= ws
        if s.auditorium_id:
            rb[(s.auditorium_id, s.day, s.pair)] |= ws
        gday[(s.group_id, s.day)] += 1
        if s.teacher_id:
            tday[(s.teacher_id, s.day)] += 1
        subj_day[(s.group_id, s.day)].add(s.subject_id)
    # задачи
    tasks, done_streams = [], set()
    for gid in group_ids:
        for it in load_items(year, term, gid, weeks):
            halves = int(round(max(it['need'] - it['have'], 0) * 2))
            if not halves:
                continue
            gs = [gid]
            if it['stream_groups']:
                key = (it['title'].lower(), it['kind'], it['teacher_id'])
                if key in done_streams:
                    continue
                done_streams.add(key)
                gs = [g for g, _ in it['stream_groups'] if g in groups] or [gid]
            for _ in range(halves // 2):
                tasks.append((it, gs, 'both'))
            if halves % 2:
                tasks.append((it, gs, 'odd'))
    tload = defaultdict(int)
    for it, gs, wt in tasks:
        tload[it['teacher_id']] += 1
    order = {'Лек': 0, 'Лаб': 1, 'Пр': 2, 'Сем': 3}
    tasks.sort(key=lambda x: (-len(x[1]), order.get(x[0]['kind'], 9), -tload[x[0]['teacher_id']], x[2] != 'both'))
    created, failed = [], []
    ct_cache = {}

    def free(keymap, key, ws):
        return not (keymap.get(key, set()) & set(ws))

    for it, gs, wt in tasks:
        ws = _weeks(wt)
        tid = it['teacher_id']
        sid = it['subject_id'] or subject_id_for(it['title'])
        best, reason = None, 'нет свободного времени у группы'
        L = lims.get(tid) if tid else None
        for d in days:
            if any(gday[(g, d)] >= max_per_day for g in gs):
                continue
            for p in pairs:
                if not all(free(gb, (g, d, p), ws) for g in gs):
                    continue
                if L and (SP.reason(L, d, p) or (L['max_day'] and tday[(tid, d)] >= L['max_day'])):
                    reason = 'не подходит по ограничениям преподавателя (' + SP.describe(L) + ')'
                    continue
                if tid and not free(tb, (tid, d, p), ws):
                    reason = 'преподаватель занят в свободное время группы'
                    continue
                score = 0.0
                score += sum(gday[(g, d)] for g in gs) * 3                       # равномерно по дням
                score += 8 if any(sid in subj_day[(g, d)] for g in gs) else 0     # одна дисциплина — раз в день
                score += (tday[(tid, d)] * 1.5) if tid else 0
                for g in gs:                                                     # без окон: рядом с уже стоящими
                    busy = [q for q in pairs if gb.get((g, d, q))]
                    if busy:
                        gap = min(abs(p - q) for q in busy)
                        score += 0 if gap == 1 else gap * 4
                    else:
                        score += (p - pairs[0]) * 2
                score += p * (0.6 if it['kind'] == 'Лек' else 0.2)
                if best is None or score < best[0]:
                    best = (score, d, p)
        if not best:
            failed.append((', '.join(groups[g].name for g in gs if g in groups), it['title'], it['kind'], reason))
            continue
        _, d, p = best
        room_id = None
        if rooms:
            need = sum(size.get(g, 0) for g in gs)
            pref = [r for r in all_rooms if free(rb, (r.id, d, p), ws) and (r.capacity or 0) >= need]
            if it['kind'] == 'Лаб':
                lab = [r for r in pref if 'лаб' in (r.type or '').lower() or r.has_computers]
                pref = lab or pref
            if not pref:
                pref = [r for r in all_rooms if free(rb, (r.id, d, p), ws)]
            room_id = pref[0].id if pref else None
        if it['kind'] not in ct_cache:
            ct_cache[it['kind']] = class_type_id(it['kind'])
        stream = f'a{sid}-{tid or 0}-{d}{p}{wt[0]}' if len(gs) > 1 else None
        for g in gs:
            s = ScheduleSlot(academic_year=year, term=term, group_id=g, day=d, pair=p, week_type=wt, subgroup=it['subgroup'],
                             subject_id=sid, kind=it['kind'], class_type_id=ct_cache[it['kind']], teacher_id=tid,
                             auditorium_id=room_id, stream=stream, note=None, created_by=user_id)
            db.session.add(s)
            created.append(s)
            gb[(g, d, p)] |= set(ws)
            gday[(g, d)] += 1
            subj_day[(g, d)].add(sid)
        if tid:
            tb[(tid, d, p)] |= set(ws)
            tday[(tid, d)] += 1
        if room_id:
            rb[(room_id, d, p)] |= set(ws)
    db.session.flush()
    return [s.id for s in created], failed


# ── 3.7.3: публичное расписание ──────────────────────────────────────────────

MONTHS_GEN = ['января', 'февраля', 'марта', 'апреля', 'мая', 'июня', 'июля', 'августа', 'сентября', 'октября', 'ноября', 'декабря']
DAYS_LOWER = {1: 'понедельник', 2: 'вторник', 3: 'среда', 4: 'четверг', 5: 'пятница', 6: 'суббота', 7: 'воскресенье'}


def human_date(d):
    return f'{d.day} {MONTHS_GEN[d.month - 1]}'


def public_directory(around=None):
    """Группы, преподаватели и аудитории, у которых есть занятия в пределах ±2 месяцев (иначе — все)."""
    from extensions import db
    from models import TimetableEntry, StudentGroup, Teacher, Auditorium
    around = around or date.today()
    lo, hi = around - timedelta(days=60), around + timedelta(days=60)
    q = db.session.query(TimetableEntry.group_id, TimetableEntry.teacher_id, TimetableEntry.auditorium_id).filter(
        db.or_(TimetableEntry.is_recurring.is_(True), db.and_(TimetableEntry.lesson_date >= lo, TimetableEntry.lesson_date <= hi)))
    gids, tids, rids = set(), set(), set()
    for g, t, r in q.all():
        gids.add(g); tids.add(t); rids.add(r)
    groups = [g for g in StudentGroup.active().order_by(StudentGroup.name).all() if not gids or g.id in gids]
    teachers = [t for t in Teacher.query.order_by(Teacher.name).all()
                if (not tids or t.id in tids) and t.name != 'Преподаватель не указан']
    rooms = sorted([r for r in Auditorium.query.all() if not rids or r.id in rids], key=lambda r: _natural(r.number))
    by_course = defaultdict(list)
    for g in groups:
        by_course[g.year or 0].append(g)
    return groups, teachers, rooms, dict(sorted(by_course.items()))


def public_week(kind, obj_id, monday):
    """Неделя для публичной страницы: [{'date', 'dow', 'items': [...]}], с заменами и отменами.
    item: {'pair', 'start', 'end', 'kind', 'title', 'teacher', 'room', 'group', 'sub': None|'replace'|'cancel', 'was': текст}"""
    from models import Substitution, TimetableEntry
    times = lesson_times()
    sunday = monday + timedelta(days=6)
    if kind == 'room':
        cells = week_entries_room(monday, obj_id)
    elif kind == 'teacher':
        cells = week_entries(monday, teacher_id=obj_id)
    else:
        cells = week_entries(monday, group_id=obj_id)
    subs = {}
    try:
        q = Substitution.query.filter(Substitution.date >= monday, Substitution.date <= sunday)
        for s in q.all():
            subs[(s.group_id, s.date, s.lesson_number)] = s
    except Exception:
        pass
    extra = defaultdict(list)       # замены, где преподаватель пришёл на чужую пару
    if kind == 'teacher':
        for s in subs.values():
            if s.kind != 'cancel' and s.new_teacher_id == obj_id and s.teacher_id != obj_id:
                extra[(s.date.isoweekday(), s.lesson_number)].append(s)
    days = []
    for i in range(6):
        d = monday + timedelta(days=i)
        dow = i + 1
        items = []
        for p in sorted({pp for (dd, pp) in cells if dd == dow} | {pp for (dd, pp) in extra if dd == dow}):
            lt = times.get(p)
            for e in cells.get((dow, p), []):
                v = view_item(e)
                it = {'pair': p, 'start': lt.start_time if lt else '', 'end': lt.end_time if lt else '', 'kind': v['kind'],
                      'title': v['title'], 'teacher': e.teacher.name if e.teacher and e.teacher.name != 'Преподаватель не указан' else '',
                      'room': e.auditorium.number if e.auditorium else '', 'group': e.group.name if e.group else '',
                      'teacher_id': e.teacher_id if e.teacher and e.teacher.name != 'Преподаватель не указан' else None,
                      'room_id': e.auditorium_id, 'group_id': e.group_id, 'sub': None, 'was': ''}
                s = subs.get((e.group_id, d, p))
                if s:
                    if s.kind == 'cancel':
                        it['sub'] = 'cancel'
                    else:
                        if kind == 'teacher' and s.new_teacher_id and s.new_teacher_id != obj_id:
                            it['sub'] = 'cancel'
                            it['was'] = f'замена: ведёт {s.new_teacher.name}' if s.new_teacher else ''
                        else:
                            it['sub'] = 'replace'
                            if s.new_teacher and s.new_teacher.name != it['teacher']:
                                it['was'] = f'вместо {it["teacher"]}' if it['teacher'] else ''
                                it['teacher'] = s.new_teacher.name
                                it['teacher_id'] = s.new_teacher_id
                            if s.new_subject:
                                it['title'] = clean_title(s.new_subject.title)
                            if s.new_auditorium:
                                it['room'] = s.new_auditorium.number
                                it['room_id'] = s.new_auditorium_id
                items.append(it)
            for s in extra.get((dow, p), []):
                items.append({'pair': p, 'start': lt.start_time if lt else '', 'end': lt.end_time if lt else '', 'kind': '',
                              'title': clean_title((s.new_subject or s.subject).title if (s.new_subject or s.subject) else ''),
                              'teacher': '', 'room': s.new_auditorium.number if s.new_auditorium else '',
                              'group': s.group.name if s.group else '', 'teacher_id': None, 'room_id': s.new_auditorium_id,
                              'group_id': s.group_id, 'sub': 'replace', 'was': 'замена'})
        days.append({'date': d, 'dow': dow, 'items': items})
    return days


def now_next(days, now):
    """Что идёт сейчас и что дальше сегодня: (item|None, item|None, минут до следующей)."""
    today = now.date()
    hm = now.strftime('%H:%M')
    day = next((x for x in days if x['date'] == today), None)
    if not day:
        return None, None, None
    cur = nxt = None
    for it in day['items']:
        if it['sub'] == 'cancel' or not it['start']:
            continue
        if it['start'] <= hm <= it['end'] and cur is None:
            cur = it
        elif it['start'] > hm and nxt is None:
            nxt = it
    mins = None
    if nxt:
        h, m = map(int, nxt['start'].split(':'))
        mins = (h * 60 + m) - (now.hour * 60 + now.minute)
    return cur, nxt, mins
