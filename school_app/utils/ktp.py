"""
КТП — календарно-тематический план дисциплины для группы на семестр.

План состоит из строк двух видов: «раздел» (заголовок, часы считаются по темам ниже)
и «тема» (часы, вид занятия, домашнее задание, дата по плану). Занятие журнала
(LessonRecord) ссылается на строку КТП через ktp_item_id — так считается выполнение.

Статусы: черновик → на проверке → утверждён; методист может вернуть на доработку.
Чистые функции (clean_items, plan_progress, timetable_slots, assign_dates,
parse_xlsx_rows, guess_lesson_type) покрыты тестами.
"""
import math
import re
from datetime import date, datetime, timedelta

PAIR_HOURS = 2            # одна пара = 2 академических часа
MAX_HOURS = 200
MAX_ITEMS = 400

STATUSES = {
    'draft':    ('Черновик', 'secondary'),
    'review':   ('На проверке', 'warning'),
    'approved': ('Утверждён', 'success'),
    'returned': ('На доработке', 'danger'),
}

LESSON_TYPES = (
    'Теоретическое занятие',
    'Практическое занятие',
    'Лабораторная работа',
    'Контрольная работа',
    'Самостоятельная работа',
    'Консультация',
    'Промежуточная аттестация',
)
CONTROL_TYPES = ('Контрольная работа', 'Промежуточная аттестация')
SELF_TYPES = ('Самостоятельная работа',)        # не проводится в аудитории — не ждёт занятия в журнале

SEMESTERS = {'autumn': 'Осенний семестр', 'spring': 'Весенний семестр'}

EDIT_ALL_ROLES = ('admin', 'methodist')
VIEW_ALL_ROLES = ('admin', 'methodist', 'dean')


# ── Чистые функции ───────────────────────────────────────────────────────────

_TYPE_KEYS = (
    (('лаб',), 'Лабораторная работа'),
    (('практ', 'семинар'), 'Практическое занятие'),
    (('контрол', 'к/р', 'кр.'), 'Контрольная работа'),
    (('самост', 'срс', 'внеауд'), 'Самостоятельная работа'),
    (('консульт',), 'Консультация'),
    (('экзам', 'зачет', 'зачёт', 'аттест', 'диф'), 'Промежуточная аттестация'),
    (('теор', 'лекц', 'урок', 'комбин'), 'Теоретическое занятие'),
)


def guess_lesson_type(text):
    t = str(text or '').strip().lower()
    if t in (x.lower() for x in LESSON_TYPES):
        return next(x for x in LESSON_TYPES if x.lower() == t)
    for keys, value in _TYPE_KEYS:
        if any(k in t for k in keys):
            return value
    return LESSON_TYPES[0]


def _parse_date(value):
    if value in (None, ''):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    s = str(value).strip()
    for fmt in ('%Y-%m-%d', '%d.%m.%Y', '%d.%m.%y'):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


def clean_items(raw):
    """Проверяет строки КТП из формы. Возвращает (items, errors).
    item: {'kind': 'section'|'topic', 'title', 'hours', 'lesson_type', 'homework', 'planned_date', 'id'?}"""
    if not isinstance(raw, list):
        return [], ['Неверный формат данных']
    if len(raw) > MAX_ITEMS:
        return [], [f'Слишком много строк (больше {MAX_ITEMS})']
    items, errors = [], []
    for n, r in enumerate(raw, 1):
        if not isinstance(r, dict):
            errors.append(f'Строка {n}: неверный формат')
            continue
        kind = 'section' if r.get('kind') == 'section' else 'topic'
        title = re.sub(r'\s+', ' ', str(r.get('title') or '')).strip()[:500]
        if not title:
            if kind == 'topic' and not str(r.get('homework') or '').strip():
                continue                      # пустая строка — просто пропускаем
            errors.append(f'Строка {n}: не указано название')
            continue
        item = {'kind': kind, 'title': title}
        try:
            item['id'] = int(r['id']) if r.get('id') not in (None, '') else None
        except (TypeError, ValueError):
            item['id'] = None
        if kind == 'topic':
            try:
                hours = int(str(r.get('hours') if r.get('hours') not in (None, '') else PAIR_HOURS).strip())
            except ValueError:
                errors.append(f'Строка {n}: часы должны быть целым числом')
                continue
            if not 1 <= hours <= MAX_HOURS:
                errors.append(f'Строка {n}: часы от 1 до {MAX_HOURS}')
                continue
            lt = str(r.get('lesson_type') or '').strip()
            item.update(hours=hours,
                        lesson_type=lt if lt in LESSON_TYPES else guess_lesson_type(lt),
                        homework=str(r.get('homework') or '').strip()[:2000],
                        planned_date=_parse_date(r.get('planned_date')))
            if r.get('planned_date') not in (None, '') and item['planned_date'] is None:
                errors.append(f'Строка {n}: не удалось прочитать дату «{r.get("planned_date")}»')
                continue
        items.append(item)
    if not any(i['kind'] == 'topic' for i in items) and not errors:
        errors.append('В плане нет ни одной темы')
    return items, errors


def is_auditory(item):
    return item.get('kind') == 'topic' and item.get('lesson_type') not in SELF_TYPES


def pairs_needed(item):
    return math.ceil(item['hours'] / PAIR_HOURS) if is_auditory(item) else 0


def plan_progress(items, done_by_item, today=None):
    """items: строки плана (dict с 'id', 'kind', 'hours', 'lesson_type', 'planned_date');
    done_by_item: {item_id: число проведённых занятий (пар)}.
    Возвращает итоги, следующую тему и отставание от плана на сегодня."""
    today = today or date.today()
    total = auditory = self_h = done = expected = 0
    has_dates = False
    next_item = None
    rows = []
    for it in items:
        if it.get('kind') != 'topic':
            continue
        total += it['hours']
        if not is_auditory(it):
            self_h += it['hours']
            continue
        auditory += it['hours']
        pairs = done_by_item.get(it.get('id'), 0)
        covered = min(it['hours'], pairs * PAIR_HOURS)
        done += covered
        if it.get('planned_date'):
            has_dates = True
            if it['planned_date'] <= today:
                expected += it['hours']
        if next_item is None and covered < it['hours']:
            next_item = it
        rows.append((it.get('id'), covered))
    return {
        'total_hours': total, 'auditory_hours': auditory, 'self_hours': self_h,
        'done_hours': done,
        'percent': round(done * 100 / auditory) if auditory else 0,
        'expected_hours': expected if has_dates else None,
        'lag_hours': max(0, expected - done) if has_dates else None,
        'next_item': next_item,
        'covered': dict(rows),
    }


def section_hours(items):
    """{индекс раздела: сумма часов тем до следующего раздела}"""
    out, current = {}, None
    for i, it in enumerate(items):
        if it.get('kind') == 'section':
            current = i
            out[i] = 0
        elif current is not None:
            out[current] += it.get('hours') or 0
    return out


def timetable_slots(entries, holidays, d_from, d_to, start_from=None):
    """Даты пар по расписанию в периоде.
    entries: [{'lesson_date', 'is_recurring', 'day_of_week' (1=Пн..6=Сб), 'lesson_number', 'week_type'}]
    holidays: [(date_start, date_end|None)] — выходные/каникулы.
    Чётность недели: первая неделя периода — нечётная.
    Возвращает отсортированный список (дата, номер пары)."""
    start = max(d_from, start_from) if start_from else d_from
    off = set()
    for a, b in holidays:
        d = a
        while d <= (b or a):
            off.add(d)
            d += timedelta(days=1)
    first_monday = d_from - timedelta(days=d_from.weekday())
    slots = set()
    for e in entries:
        if not e.get('is_recurring') and e.get('lesson_date'):
            d = e['lesson_date']
            if start <= d <= d_to and d not in off:
                slots.add((d, e.get('lesson_number') or 0))
    recurring = [e for e in entries if e.get('is_recurring') and e.get('day_of_week')]
    d = start
    while d <= d_to:
        if d not in off:
            dow = d.isoweekday()
            odd = ((d - first_monday).days // 7) % 2 == 0
            for e in recurring:
                wt = e.get('week_type') or 'both'
                if e['day_of_week'] == dow and (wt == 'both' or (wt == 'odd') == odd):
                    slots.add((d, e.get('lesson_number') or 0))
        d += timedelta(days=1)
    return sorted(slots)


def assign_dates(items, slots):
    """Расставляет даты по порядку: тема занимает ceil(часы/2) пар, дата темы — первая из них.
    Самостоятельная работа и разделы даты не получают. Возвращает (даты по индексам, нехватка пар)."""
    dates, k, missing = [], 0, 0
    for it in items:
        need = pairs_needed(it)
        if not need:
            dates.append(None)
            continue
        dates.append(slots[k][0] if k < len(slots) else None)
        k += need
    return dates, max(0, k - len(slots))


_HEADER_KEYS = {
    'title':        ('наименован', 'тема', 'раздел', 'содержан'),
    'hours':        ('час', 'кол-во', 'объем', 'объём'),
    'lesson_type':  ('вид', 'тип', 'форма'),
    'homework':     ('домаш', 'д/з', 'дз', 'задани'),
    'planned_date': ('дата', 'срок'),
}
_SECTION_RE = re.compile(r'^\s*(раздел|модуль|мдк|пм\.?\s*\d)', re.I)


def parse_xlsx_rows(rows):
    """rows: список строк таблицы (значения ячеек). Находит заголовок по ключевым словам
    и возвращает (items, warnings). Строка без часов или начинающаяся с «Раздел/Модуль/МДК» — раздел."""
    header_idx, cols = None, {}
    for i, row in enumerate(rows[:30]):
        cells = [str(c or '').strip().lower() for c in row]
        found = {}
        for j, c in enumerate(cells):
            if not c:
                continue
            for key, words in _HEADER_KEYS.items():
                if key not in found and any(w in c for w in words):
                    # «Тема» и «Часы» могут оказаться в одной ячейке — приоритет у часов только по слову «час»
                    if key == 'title' and 'час' in c:
                        continue
                    found[key] = j
                    break
        if 'title' in found and 'hours' in found:
            header_idx, cols = i, found
            break
    if header_idx is None:
        return [], ['Не найдена строка заголовка: нужны колонки «Тема» (или «Наименование») и «Часы». '
                    'Скачайте шаблон и заполните его.']
    items, warnings = [], []
    for n, row in enumerate(rows[header_idx + 1:], header_idx + 2):
        def cell(key):
            j = cols.get(key)
            return row[j] if j is not None and j < len(row) else None
        title = re.sub(r'\s+', ' ', str(cell('title') or '')).strip()
        if not title:
            continue
        raw_h = cell('hours')
        hours = None
        if raw_h not in (None, ''):
            try:
                hours = int(float(str(raw_h).replace(',', '.').strip()))
            except ValueError:
                warnings.append(f'Строка {n}: часы «{raw_h}» не число — строка считается разделом')
        if hours is None or hours <= 0 or _SECTION_RE.match(title):
            items.append({'kind': 'section', 'title': title[:500]})
            continue
        pd = _parse_date(cell('planned_date'))
        items.append({'kind': 'topic', 'title': title[:500], 'hours': min(hours, MAX_HOURS),
                      'lesson_type': guess_lesson_type(cell('lesson_type')),
                      'homework': str(cell('homework') or '').strip()[:2000],
                      'planned_date': pd.isoformat() if pd else ''})
    if not any(i['kind'] == 'topic' for i in items):
        warnings.append('Не найдено ни одной темы с часами')
    return items, warnings


def plan_period(semester, academic_year):
    """(дата_с, дата_по) для семестра КТП: semester 'autumn'|'spring', academic_year '2026/2027'."""
    from utils.journal import period_range
    m = re.match(r'\s*(\d{4})', str(academic_year or ''))
    ref = date(int(m.group(1)), 10, 1) if m else None
    return period_range(semester if semester in SEMESTERS else 'autumn', ref)[2:]


def current_semester(today=None):
    """('autumn'|'spring', '2026/2027') для сегодняшней даты."""
    from utils.journal import period_range
    code, _, d_from, _ = period_range(None, today)
    y = d_from.year if code == 'autumn' else d_from.year - 1
    return code, f'{y}/{y + 1}'


def semester_of(d):
    """Семестр, в который попадает дата занятия."""
    return current_semester(d)


# ── Работа с БД ──────────────────────────────────────────────────────────────

def plan_items(plan):
    return [item_dict(i) for i in sorted(plan.items, key=lambda x: x.position)]


def item_dict(i):
    return {'id': i.id, 'kind': i.kind, 'title': i.title, 'hours': i.hours or 0,
            'lesson_type': i.lesson_type, 'homework': i.homework or '',
            'planned_date': i.planned_date}


def done_by_item(plan):
    from extensions import db
    from models import LessonRecord
    ids = [i.id for i in plan.items]
    if not ids:
        return {}
    rows = (db.session.query(LessonRecord.ktp_item_id, db.func.count(LessonRecord.id))
            .filter(LessonRecord.ktp_item_id.in_(ids),
                    LessonRecord.group_id == plan.group_id,
                    LessonRecord.subject_id == plan.subject_id)
            .group_by(LessonRecord.ktp_item_id).all())
    return dict(rows)


def progress_for(plan, today=None):
    return plan_progress(plan_items(plan), done_by_item(plan), today)


def find_plan(group_id, subject_id, semester, academic_year):
    from models import ThematicPlan
    return ThematicPlan.query.filter_by(group_id=group_id, subject_id=subject_id,
                                        semester=semester, academic_year=academic_year).first()


def plan_for_date(group_id, subject_id, d):
    sem, year = semester_of(d)
    return find_plan(group_id, subject_id, sem, year)


def semester_matches(value, semester):
    """Подходит ли семестр из нагрузки/расписания ('Осень', 'весенний', '3', '') к коду КТП."""
    v = str(value or '').strip().lower()
    if not v:
        return True
    if v.isdigit():
        return (int(v) % 2 == 1) == (semester == 'autumn')
    if v.startswith('осен'):
        return semester == 'autumn'
    if v.startswith('вес'):
        return semester == 'spring'
    return True


def workload_hours(group_id, subject_id, semester):
    """Часы по нагрузке для сравнения с КТП (аудиторные, иначе всего)."""
    from models import Workload
    total = 0
    for w in Workload.query.filter_by(group_id=group_id, subject_id=subject_id).all():
        if not semester_matches(w.semester, semester):
            continue
        total += (w.auditory_hours or 0) or (w.total_hours or 0)
    return total or None


def teacher_for_pair(group_id, subject_id):
    from models import TimetableEntry, Workload
    w = Workload.query.filter_by(group_id=group_id, subject_id=subject_id).first()
    if w and w.teacher_id:
        return w.teacher_id
    t = TimetableEntry.query.filter_by(group_id=group_id, subject_id=subject_id).first()
    return t.teacher_id if t else None


def can_view_plan(user, plan):
    from utils.journal import can_view
    if not user or not user.is_active:
        return False
    if user.role_name in VIEW_ALL_ROLES:
        return True
    if user.teacher_id and plan.teacher_id == user.teacher_id:
        return True
    return can_view(user, plan.group_id, plan.subject_id)


def can_edit_plan(user, plan):
    from utils.journal import teacher_pairs
    if not user or not user.is_active:
        return False
    if user.role_name in EDIT_ALL_ROLES:
        return True
    if plan.status not in ('draft', 'returned') or not user.teacher_id:
        return False
    return plan.teacher_id == user.teacher_id or \
        (plan.group_id, plan.subject_id) in teacher_pairs(user.teacher_id)


def can_create(user, group_id, subject_id):
    from utils.journal import teacher_pairs
    if not user or not user.is_active:
        return False
    if user.role_name in EDIT_ALL_ROLES:
        return True
    return bool(user.teacher_id) and (group_id, subject_id) in teacher_pairs(user.teacher_id)


def can_review(user):
    return bool(user and user.is_active and user.role_name in EDIT_ALL_ROLES)


def save_items(plan, items):
    """Заменяет строки плана. Строки с известным id обновляются (сохраняется связь с журналом),
    удалённые строки отвязываются от занятий журнала."""
    from extensions import db
    from models import ThematicPlanItem, LessonRecord
    existing = {i.id: i for i in plan.items}
    keep = set()
    for pos, it in enumerate(items):
        obj = existing.get(it.get('id')) if it.get('id') else None
        if obj is None:
            obj = ThematicPlanItem(plan_id=plan.id)
            db.session.add(obj)
        else:
            keep.add(obj.id)
        obj.position = pos
        obj.kind = it['kind']
        obj.title = it['title']
        obj.hours = it.get('hours') if it['kind'] == 'topic' else None
        obj.lesson_type = it.get('lesson_type') if it['kind'] == 'topic' else None
        obj.homework = (it.get('homework') or None) if it['kind'] == 'topic' else None
        obj.planned_date = it.get('planned_date') if it['kind'] == 'topic' else None
    gone = [i for iid, i in existing.items() if iid not in keep]
    if gone:
        LessonRecord.query.filter(LessonRecord.ktp_item_id.in_([i.id for i in gone])) \
            .update({LessonRecord.ktp_item_id: None}, synchronize_session=False)
        for i in gone:
            db.session.delete(i)


def notify(user_ids, title, message, link):
    from extensions import db
    from models import Notification
    for uid in set(user_ids):
        db.session.add(Notification(user_id=uid, title=title[:100], message=message,
                                    type='info', link=link))


def methodist_user_ids():
    from models import User
    return [u.id for u in User.query.filter_by(is_active=True).all() if u.role_name == 'methodist']


def teacher_user_ids(teacher_id):
    from models import User
    if not teacher_id:
        return []
    return [u.id for u in User.query.filter_by(teacher_id=teacher_id, is_active=True).all()]


# ── Excel ────────────────────────────────────────────────────────────────────

XLSX_HEADERS = ('№', 'Раздел / тема занятия', 'Часы', 'Вид занятия', 'Домашнее задание', 'Дата по плану')


def build_xlsx(title_lines, items):
    """Книга Excel с КТП (или пустой шаблон, если items пуст)."""
    import io
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.worksheet.datavalidation import DataValidation

    wb = Workbook()
    ws = wb.active
    ws.title = 'КТП'
    thin = Side(style='thin', color='BFC5CD')
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    if not items:
        title_lines = list(title_lines) + ['Подсказка: строка без часов (или начинающаяся с «Раздел») — заголовок раздела; '
                                           'вид занятия выбирается из списка. Примеры строк ниже замените своими.']
    r = 1
    for line in title_lines:
        ws.cell(row=r, column=1, value=line).font = Font(bold=(r == 1), size=13 if r == 1 else 11)
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=len(XLSX_HEADERS))
        r += 1
    r += 1
    head = r
    for c, h in enumerate(XLSX_HEADERS, 1):
        cell = ws.cell(row=r, column=c, value=h)
        cell.font = Font(bold=True)
        cell.fill = PatternFill('solid', fgColor='E8EEF9')
        cell.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
        cell.border = border
    sample = items or [
        {'kind': 'section', 'title': 'Раздел 1. Введение в дисциплину'},
        {'kind': 'topic', 'title': 'Тема 1.1. Цели и задачи дисциплины', 'hours': 2,
         'lesson_type': 'Теоретическое занятие', 'homework': 'Конспект, с. 5–12', 'planned_date': None},
        {'kind': 'topic', 'title': 'Практическая работа № 1', 'hours': 2,
         'lesson_type': 'Практическое занятие', 'homework': '', 'planned_date': None},
    ]
    n = 0
    for it in sample:
        r += 1
        if it['kind'] == 'section':
            ws.cell(row=r, column=2, value=it['title']).font = Font(bold=True)
            for c in range(1, len(XLSX_HEADERS) + 1):
                ws.cell(row=r, column=c).fill = PatternFill('solid', fgColor='F4F6FA')
                ws.cell(row=r, column=c).border = border
            continue
        n += 1
        pd = it.get('planned_date')
        vals = (n, it['title'], it.get('hours'), it.get('lesson_type'), it.get('homework') or '',
                pd if isinstance(pd, date) else (_parse_date(pd) if pd else None))
        for c, v in enumerate(vals, 1):
            cell = ws.cell(row=r, column=c, value=v)
            cell.border = border
            cell.alignment = Alignment(vertical='top', wrap_text=c in (2, 5))
            if c == 6 and v:
                cell.number_format = 'DD.MM.YYYY'
    dv = DataValidation(type='list', formula1='"' + ','.join(LESSON_TYPES) + '"', allow_blank=True)
    ws.add_data_validation(dv)
    dv.add(f'D{head + 1}:D{max(r, head + 1) + 200}')
    for col, w in zip('ABCDEF', (6, 60, 8, 26, 40, 14)):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = ws.cell(row=head + 1, column=1)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def read_xlsx(stream):
    from openpyxl import load_workbook
    wb = load_workbook(stream, read_only=True, data_only=True)
    ws = wb.worksheets[0]
    rows = [list(r) for r in ws.iter_rows(values_only=True)]
    wb.close()
    return parse_xlsx_rows(rows)
