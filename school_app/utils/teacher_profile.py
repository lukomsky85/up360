"""Карточка преподавателя (3.4.8): сводка, похожие записи, объединение дублей, учётная запись.

Объединение переносит на выбранного преподавателя всё, что ссылается на дубль: нагрузку, расписание,
ведомости, оценки, журналы, КТП, кураторство, заведование, учётные записи — по всем таблицам, где есть
ссылка на преподавателя. Связь с ММИС тоже переносится, поэтому повторный перенос дубль не вернёт.
"""
import re
import secrets

from sqlalchemy import inspect as sa_inspect

TRANSLIT = dict(zip('абвгдеёжзийклмнопрстуфхцчшщъыьэюя',
                    ['a', 'b', 'v', 'g', 'd', 'e', 'e', 'zh', 'z', 'i', 'y', 'k', 'l', 'm', 'n', 'o', 'p', 'r', 's',
                     't', 'u', 'f', 'h', 'ts', 'ch', 'sh', 'sch', '', 'y', '', 'e', 'yu', 'ya']))
EMPLOYMENT = ['основное место работы', 'внутренний совместитель', 'внешний совместитель', 'почасовая оплата']


def fio_key(text):
    t = re.findall(r'[а-яёa-z\-]+', str(text or '').lower().replace('ё', 'е'))
    if len(t) < 2:
        return None
    if len(t[0]) == 1 and len(t[-1]) > 1:
        t = [t[-1]] + t[:-1]
    return t[0], t[1][0], (t[2][0] if len(t) > 2 else '')


def references():
    """[(таблица, колонка)] — все ссылки на teachers.id из моделей."""
    from extensions import db
    out = []
    for table in db.metadata.sorted_tables:
        if table.name == 'teachers':
            continue
        for col in table.columns:
            for fk in col.foreign_keys:
                if fk.column.table.name == 'teachers' and fk.column.name == 'id':
                    out.append((table.name, col.name))
    return out


def usage(tid):
    """{таблица.колонка: число строк} — где используется преподаватель."""
    from extensions import db
    from sqlalchemy import text
    out = {}
    tables = set(sa_inspect(db.engine).get_table_names())
    for t, c in references():
        if t not in tables:
            continue
        n = db.session.execute(text(f'SELECT COUNT(*) FROM "{t}" WHERE "{c}" = :i'), {'i': tid}).scalar()
        if n:
            out[f'{t}.{c}'] = n
    return out


LABELS = {'load_rows.teacher_id': 'строк нагрузки', 'workloads.teacher_id': 'строк нагрузки (журнал/КТП)',
          'timetable.teacher_id': 'занятий в расписании', 'timetable_entries.teacher_id': 'занятий в расписании',
          'grade_sheets.teacher_id': 'ведомостей', 'grades.teacher_id': 'оценок', 'users.teacher_id': 'учётных записей',
          'student_groups.curator_id': 'кураторство групп', 'departments.head_id': 'заведует кафедрой',
          'faculties.dean_id': 'декан факультета', 'thematic_plans.teacher_id': 'КТП', 'lesson_records.teacher_id': 'записей журнала',
          'substitutions.teacher_id': 'замен', 'substitutions.new_teacher_id': 'замен (заменяет)',
          'plan_subjects.teacher_id': 'строк учебных планов', 'schedule_slots.teacher_id': 'пар в шаблоне расписания',
          'attendances.teacher_id': 'отметок пропусков', 'journal_marks.teacher_id': 'оценок в журнале'}


def usage_text(u):
    return [(LABELS.get(k, k), n) for k, n in sorted(u.items(), key=lambda x: -x[1])]


def similar(teacher, limit=8):
    """Похожие записи: та же фамилия и первая буква имени (и отчества, если известна)."""
    from models import Teacher
    k = fio_key(teacher.name)
    if not k:
        return []
    out = []
    for t in Teacher.query.filter(Teacher.id != teacher.id).all():
        k2 = fio_key(t.name)
        if k2 and k2[:2] == k[:2] and (not k[2] or not k2[2] or k2[2] == k[2]):
            out.append(t)
    return out[:limit]


def merge(src, dst, user_id=None, ip=None):
    """Перенести всё с src на dst и удалить src. Возвращает {что: сколько}."""
    from extensions import db
    from sqlalchemy import text
    from models import ImportMap, SystemLog
    if src.id == dst.id:
        raise ValueError('нельзя объединить преподавателя с самим собой')
    from models import User
    moved = usage(src.id)
    if User.query.filter_by(teacher_id=dst.id).first():          # у основной записи уже есть вход — лишние отключаем
        for u in User.query.filter_by(teacher_id=src.id).all():
            if u.is_active:
                u.is_active = False
                moved['учётные записи дубля отключены'] = moved.get('учётные записи дубля отключены', 0) + 1
    tables = set(sa_inspect(db.engine).get_table_names())
    for t, c in references():
        if t in tables:
            db.session.execute(text(f'UPDATE "{t}" SET "{c}" = :d WHERE "{c}" = :s'), {'d': dst.id, 's': src.id})
    for m in ImportMap.query.filter_by(kind='teacher', obj_id=src.id).all():
        m.obj_id = dst.id
    for f in ('email', 'phone', 'department_id', 'position', 'degree', 'academic_title', 'rate', 'employment'):
        if hasattr(dst, f) and not getattr(dst, f) and getattr(src, f, None):
            setattr(dst, f, getattr(src, f))
    if getattr(src, 'note', None):
        dst.note = ((dst.note or '') + '\n' + src.note).strip()
    if len(src.name or '') > len(dst.name or '') and fio_key(src.name) and fio_key(src.name)[:2] == (fio_key(dst.name) or ())[:2]:
        dst.name = src.name                                   # «Иванов Иван Иванович» лучше, чем «Иванов И.И.»
    db.session.add(SystemLog(user_id=user_id, action='merge_teacher', resource_type='teacher', resource_id=dst.id,
                             details=f'Объединены преподаватели: «{src.name}» (id {src.id}) → «{dst.name}» (id {dst.id}); '
                                     + ', '.join(f'{k}: {n}' for k, n in moved.items())[:400], ip_address=ip))
    db.session.flush()
    db.session.execute(text('DELETE FROM teachers WHERE id = :s'), {'s': src.id})
    db.session.expunge(src)
    return moved


def summary(teacher):
    from extensions import db
    from models import GradeSheet, StudentGroup, Department
    out = {'user': teacher.user_account, 'groups': StudentGroup.active().filter_by(curator_id=teacher.id).all(),
           'heads': Department.query.filter_by(head_id=teacher.id).all(),
           'sheets': GradeSheet.query.filter_by(teacher_id=teacher.id).count(),
           'sheets_open': GradeSheet.query.filter(GradeSheet.teacher_id == teacher.id,
                                                  GradeSheet.status.notin_(('signed', 'archived'))).count(),
           'load': None}
    try:
        from models import LoadRow
        from utils.load import year_now
        from sqlalchemy import func
        y = year_now()
        h, n = db.session.query(func.sum(LoadRow.hours), func.count(LoadRow.id)).filter(
            LoadRow.teacher_id == teacher.id, LoadRow.academic_year == y).one()
        out['load'] = {'year': y, 'hours': h or 0, 'rows': n or 0}
    except Exception:
        db.session.rollback()
    return out


def login_for(name):
    t = re.findall(r'[а-яёa-z\-]+', (name or '').lower())
    if not t:
        return 'user'
    base = ''.join(TRANSLIT.get(ch, ch) for ch in t[0])
    ini = ''.join(''.join(TRANSLIT.get(ch, ch) for ch in w[0]) for w in t[1:3])
    return re.sub(r'[^a-z0-9_.-]', '', f'{base}.{ini}' if ini else base) or 'user'


def create_account(teacher):
    """Учётная запись преподавателя со стартовым паролем (сменить при первом входе). Возвращает (логин, пароль)."""
    from extensions import db
    from models import User, Role
    base = login_for(teacher.name)
    login, n = base, 1
    while User.query.filter(db.func.lower(User.username) == login.lower()).first():
        n += 1
        login = f'{base}{n}'
    pwd = ''.join(secrets.choice('abcdefghjkmnpqrstuvwxyzABCDEFGHJKMNPQRSTUVWXYZ23456789') for _ in range(10))
    role = Role.query.filter_by(name='teacher').first()
    email = (teacher.email or '').strip().lower() or None
    if email and User.query.filter(db.func.lower(User.email) == email).first():
        email = None
    u = User(username=login, full_name=teacher.name, email=email, role='teacher', role_id=role.id if role else None,
             teacher_id=teacher.id, is_active=True)
    if hasattr(User, 'must_change_password'):
        u.must_change_password = True
    u.set_password(pwd)
    db.session.add(u)
    return login, pwd


def profile(teacher, year=None):
    """3.4.9: страница преподавателя — нагрузка учебного года по видам и семестрам, дисциплины, ведомости."""
    from collections import OrderedDict, defaultdict
    from models import GradeSheet
    out = summary(teacher)
    out['years'], out['year'], out['card'], out['by_sem'], out['subjects'] = [], None, None, [], []
    try:
        from extensions import db
        from models import LoadRow
        from utils import load as L
        ys = sorted({y for (y,) in db.session.query(LoadRow.academic_year).filter(LoadRow.teacher_id == teacher.id).distinct() if y},
                    reverse=True)
        out['years'] = ys
        y = year if year in ys else (L.year_now() if L.year_now() in ys else (ys[0] if ys else None))
        out['year'] = y
        if y:
            rows = LoadRow.query.filter_by(teacher_id=teacher.id, academic_year=y).all()
            out['card'] = L.teacher_card(rows)
            sem = defaultdict(lambda: {'hours': 0.0, 'aud': 0.0, 'subjects': set()})
            subj = OrderedDict()
            for r in sorted(rows, key=lambda r: (r.title.lower(), r.semester or 0)):
                s = sem[r.semester or 0]
                s['hours'] += r.hours or 0
                if r.kind in L.AUDITORY:
                    s['aud'] += r.hours or 0
                s['subjects'].add(r.title)
                d = subj.setdefault(r.title, {'title': r.title, 'groups': [], 'kinds': defaultdict(float), 'hours': 0.0,
                                              'sems': set()})
                if r.gname and r.gname not in d['groups']:
                    d['groups'].append(r.gname)
                d['kinds'][r.kind or '—'] += r.hours or 0
                d['hours'] += r.hours or 0
                if r.semester:
                    d['sems'].add(r.semester)
            out['by_sem'] = [{'sem': k, 'hours': v['hours'], 'aud': v['aud'], 'subjects': len(v['subjects']),
                              'term': L.term_of(k)} for k, v in sorted(sem.items())]
            for d in subj.values():
                d['kinds'] = [(k, d['kinds'][k]) for k in L.kinds_sorted(set(d['kinds']))]
                d['sems'] = sorted(d['sems'])
            out['subjects'] = sorted(subj.values(), key=lambda d: -d['hours'])
    except Exception:
        from extensions import db
        db.session.rollback()
    out['recent_sheets'] = (GradeSheet.query.filter_by(teacher_id=teacher.id)
                            .order_by(GradeSheet.academic_year.desc(), GradeSheet.id.desc()).limit(8).all())
    return out
