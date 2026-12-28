"""Правка одного занятия (3.7.5): проверка занятости, возврат туда, откуда пришли, отметка «изменено в системе».

Отметка нужна переносу из ММИС: повторный перенос не перезаписывает занятия, которые диспетчер изменил,
и не возвращает удалённые.
"""
from datetime import date, datetime

NO_TEACHER = 'Преподаватель не указан'
WEEK_LABEL = {'both': 'каждую неделю', 'odd': 'числитель', 'even': 'знаменатель'}


def safe_next(v):
    """Только относительный адрес этого сайта — без перехода на чужие сайты."""
    v = (v or '').strip()
    if v.startswith('/') and not v.startswith('//') and '\\' not in v and len(v) < 800:
        return v
    return None


def parse_date(v):
    try:
        return datetime.strptime((v or '').strip(), '%Y-%m-%d').date()
    except ValueError:
        return None


def _int(v):
    try:
        return int(v) if v not in (None, '') else None
    except (TypeError, ValueError):
        return None


def from_form(f):
    """Значения формы → словарь (то, что ввёл пользователь, без проверки базы)."""
    rec = f.get('is_recurring') in ('on', '1', 'true')
    d = parse_date(f.get('lesson_date'))
    day = _int(f.get('day_of_week'))
    if not rec and d:
        day = d.isoweekday()
    return {'is_recurring': rec, 'lesson_date': None if rec else d, 'day_of_week': day,
            'week_type': (f.get('week_type') if f.get('week_type') in WEEK_LABEL else 'both') if rec else 'both',
            'lesson_number': _int(f.get('lesson_number')), 'group_id': _int(f.get('group_id')),
            'subject_id': _int(f.get('subject_id')), 'teacher_id': _int(f.get('teacher_id')),
            'auditorium_id': _int(f.get('auditorium_id')), 'class_type_id': _int(f.get('class_type_id')),
            'notes': (f.get('notes') or '').strip()}


def from_entry(e):
    return {'is_recurring': bool(e.is_recurring), 'lesson_date': e.lesson_date,
            'day_of_week': e.day_of_week or (e.lesson_date.isoweekday() if e.lesson_date else None),
            'week_type': e.week_type or 'both', 'lesson_number': e.lesson_number, 'group_id': e.group_id,
            'subject_id': e.subject_id, 'teacher_id': e.teacher_id, 'auditorium_id': e.auditorium_id,
            'class_type_id': e.class_type_id, 'notes': (e.notes or '').strip() if e.notes not in (None, 'None') else ''}


def missing(v):
    out = []
    if not v['group_id']:
        out.append('группа')
    if not v['subject_id']:
        out.append('дисциплина')
    if not v['teacher_id']:
        out.append('преподаватель')
    if not v['lesson_number']:
        out.append('пара')
    if v['is_recurring'] and not v['day_of_week']:
        out.append('день недели')
    if not v['is_recurring'] and not v['lesson_date']:
        out.append('дата')
    return out


def same_time(v, exclude=None):
    """Занятия в то же время: на дату (с учётом повторяющихся по чётности) или в тот же день недели."""
    from models import TimetableEntry
    pair = v['lesson_number']
    if not pair:
        return []
    if not v['is_recurring']:
        if not v['lesson_date']:
            return []
        from utils.substitutions import day_entries
        es = [e for e in day_entries(v['lesson_date']) if e.lesson_number == pair]
    else:
        if not v['day_of_week']:
            return []
        wk = v['week_type'] or 'both'
        es = [e for e in TimetableEntry.query.filter_by(is_recurring=True, day_of_week=v['day_of_week'], lesson_number=pair).all()
              if wk == 'both' or (e.week_type or 'both') in ('both', wk)]
    return [e for e in es if e.id != exclude]


def _title(e):
    from utils.schedule import clean_title
    return clean_title(e.subject.title if e.subject else '') or 'занятие'


def check(v, exclude=None):
    """Конфликты (список строк) и занятость аудиторий {id: 'группа · дисциплина'} в выбранное время."""
    es = same_time(v, exclude)
    conf, rooms = [], {}
    vt = _subject_title(v['subject_id']).lower() if v['subject_id'] else ''
    for e in es:
        gname = e.group.name if e.group else '?'
        same_subject = e.subject_id == v['subject_id'] or bool(vt and e.subject and _title(e).lower() == vt)
        if v['group_id'] and e.group_id == v['group_id'] and not same_subject:
            conf.append(f'У группы {gname} в это время уже {_title(e)}')
        if v['teacher_id'] and e.teacher_id == v['teacher_id'] and e.group_id != v['group_id'] and not same_subject \
                and e.teacher and e.teacher.name != NO_TEACHER:
            conf.append(f'{e.teacher.name} в это время ведёт у {gname}: {_title(e)}')
        if v['auditorium_id'] and e.auditorium_id == v['auditorium_id'] and e.group_id != v['group_id'] \
                and not (same_subject and e.teacher_id == v['teacher_id']):
            conf.append(f'Ауд. {e.auditorium.number} занята: {gname}, {_title(e)}')
        if e.auditorium_id:
            rooms.setdefault(e.auditorium_id, []).append(f'{gname} · {_title(e)}')
    return list(dict.fromkeys(conf)), {k: ', '.join(x) for k, x in rooms.items()}


def _subject_title(sid):
    from extensions import db
    from models import Subject
    from utils.schedule import clean_title
    s = db.session.get(Subject, sid)
    return clean_title(s.title) if s and s.title else ''


def apply(e, v):
    """Перенести значения в занятие. Разовое занятие остаётся разовым — с датой и днём недели."""
    from utils.schedule import lesson_times
    for k in ('group_id', 'subject_id', 'teacher_id', 'auditorium_id', 'class_type_id', 'lesson_number', 'is_recurring'):
        setattr(e, k, v[k])
    e.notes = v['notes'] or None
    if v['is_recurring']:
        e.day_of_week, e.week_type, e.lesson_date = v['day_of_week'], v['week_type'] or 'both', None
    else:
        e.lesson_date, e.day_of_week, e.week_type = v['lesson_date'], v['lesson_date'].isoweekday(), 'both'
    lt = lesson_times().get(v['lesson_number'])
    if lt:
        try:
            e.start_time = datetime.strptime(lt.start_time, '%H:%M').time()
            e.end_time = datetime.strptime(lt.end_time, '%H:%M').time()
        except (TypeError, ValueError):
            pass
    d = e.lesson_date or date.today()
    if not e.semester:
        from utils.study_year import current as _cur
        e.semester = 'Осень' if _cur(d)['semester'] == 'autumn' else 'Весна'
    if not e.academic_year or e.academic_year == '2023-2024':
        from utils.schedule import year_now
        e.academic_year = year_now(d)


def describe(e):
    from utils.schedule import DAYS_LOWER, human_date
    if e.is_recurring:
        return f"{DAYS_LOWER[e.day_of_week] if e.day_of_week else '?'}, {e.lesson_number or '?'} пара, {WEEK_LABEL.get(e.week_type or 'both')}"
    return f"{human_date(e.lesson_date) if e.lesson_date else '?'}, {e.lesson_number or '?'} пара"


def from_mmis(entry_id):
    from models import ImportMap
    return ImportMap.query.filter_by(source='mmis', kind='timetable', obj_id=entry_id).first() is not None


def forget_import(entry_id):
    """Удалённое в системе занятие: связь с ММИС обнуляется, чтобы повторный перенос его не вернул
    и не перепутал с новым занятием, получившим тот же номер."""
    from models import ImportMap
    ImportMap.query.filter_by(source='mmis', kind='timetable', obj_id=entry_id).update({'obj_id': 0}, synchronize_session=False)
