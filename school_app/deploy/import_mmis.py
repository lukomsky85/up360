"""Перенос данных из ММИС в инстанс (нужна версия 3.4.0+).

Источник — архив mmis_export_<дата>.zip, который делает mmis_export.ps1 на стороне ММИС.
Запуск от пользователя сервиса из папки инстанса (обычно через deploy/import_mmis.sh):
    venv/bin/python deploy/import_mmis.py <архив.zip> [--apply] [--scope all|current]

Без --apply — пробный прогон: берётся КОПИЯ рабочей базы, перенос идёт в неё, печатается отчёт, копия удаляется.
С --apply — перед переносом рабочая база копируется в instance/backups/school_pre_mmis_<время>.db,
затем перенос в рабочую базу (сервис в это время должен быть остановлен — это делает import_mmis.sh).
--scope all (по умолчанию) — все студенты, включая отчисленных и выпускников, вся история ведомостей;
--scope current — только обучающиеся и академический отпуск, с их собственной историей.

Повторный запуск не создаёт дублей: соответствие «код в ММИС → запись у нас» хранится в import_map,
найденные записи обновляются. Учётные записи пользователей и учебные планы этот перенос не трогает.
"""
import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import time
import zipfile
from collections import Counter, defaultdict
from datetime import date, datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = 'mmis'
NO_TEACHER = 'Преподаватель не указан'
NO_GROUP = 'Без группы (ММИС)'

STATUS = {1: 'active', -1: 'academic', 3: 'expelled', 4: 'graduated', 5: 'academic'}   # 6,7,9,10 — абитуриенты: не переносим
CURRENT_STATUSES = {1, -1}
GRADE = {5: '5', 4: '4', 3: '3', 2: '2', 7: 'зачет', -1: 'незачет', 1: 'н/я', 6: 'не изуч'}
MOVE_KIND = {1: 'transfer', 2: 'next_course', 3: 'enroll', 4: 'expel', 5: 'academic_leave', 6: 'graduate',
             7: 'restore', 8: 'restore', 9: 'restore', 11: 'transfer', 12: 'enroll', 13: 'enroll'}
CLASS_TYPE = {'лек': 'Лекция', 'пр': 'Практическое занятие', 'лаб': 'Лабораторная работа', 'сем': 'Семинар',
              'конс': 'Консультация', 'экз': 'Экзамен', 'зач': 'Зачет'}
AUDITORY = {'лек', 'пр', 'лаб', 'сем'}


# ── Окружение ────────────────────────────────────────────────────────────────

def load_env():
    try:
        lines = open(os.path.join(ROOT, '.env'), encoding='utf-8').read().splitlines()
    except OSError:
        return                                   # в облаке .env читает только root — переменные даёт systemd
    for line in lines:
        line = line.strip()
        if line and not line.startswith('#') and '=' in line:
            k, _, v = line.partition('=')
            os.environ.setdefault(k.strip(), v.strip())


def live_db_path():
    url = os.environ.get('DATABASE_URL', '')
    if url.startswith('sqlite:///'):
        return '/' + url[len('sqlite:///'):].lstrip('/')
    return os.path.join(ROOT, 'instance', 'school.db')


def sqlite_copy(src, dst):
    s, d = sqlite3.connect(src, timeout=60), sqlite3.connect(dst)
    try:
        s.backup(d)
    finally:
        d.close(); s.close()


# ── Чтение выгрузки ──────────────────────────────────────────────────────────

class Export:
    def __init__(self, path):
        self.z = zipfile.ZipFile(path)
        names = set(self.z.namelist())
        self.manifest = json.loads(self.z.read('manifest.json').decode('utf-8-sig')) if 'manifest.json' in names else {}
        self.names = names

    def rows(self, name):
        fn = name + '.jsonl'
        if fn not in self.names:
            return []
        out = []
        with self.z.open(fn) as f:
            for line in f:
                line = line.decode('utf-8-sig').strip()
                if line:
                    out.append(json.loads(line))
        return out


def norm(s):
    return ' '.join(str(s or '').lower().replace('ё', 'е').split())


def d(v):
    """'2025-09-01T00:00:00' → date"""
    if not v:
        return None
    try:
        dt = datetime.fromisoformat(str(v)[:19])
        return None if dt.year < 1950 else dt.date()
    except ValueError:
        return None


def dtv(v):
    """'2025-04-30T13:58:13' → datetime"""
    if not v:
        return None
    try:
        dt = datetime.fromisoformat(str(v)[:19])
        return None if dt.year < 1950 else dt
    except ValueError:
        return None


def fval(v):
    try:
        f = float(v)
        return f if f else None
    except (TypeError, ValueError):
        return None


def ival(v, default=None):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


def fio_key(text):
    """('иванов', 'и', 'и') — одинаково для «Иванов Иван Иванович» и «Иванов И.И.»."""
    t = re.findall(r'[а-яёa-z\-]+', str(text or '').lower().replace('ё', 'е'))
    if len(t) < 2:
        return None
    if len(t[0]) == 1 and len(t[-1]) > 1:            # «Т.Л. Иванова» → иванова т л
        t = [t[-1]] + t[:-1]
    return t[0], t[1][0], (t[2][0] if len(t) > 2 else '')


PERSON = re.compile(r'^\s*(?:[А-ЯЁ][а-яё\-]+\s+[А-ЯЁ][а-яё\-]*\.?\s*(?:[А-ЯЁ][а-яё\-]*\.?)?'
                    r'|[А-ЯЁ]\.\s*(?:[А-ЯЁ]\.)?\s*[А-ЯЁ][а-яё\-]+)\s*$')


def looks_like_person(text):
    """«Иванов И.И.», «Иванов Иван Иванович», «И.И. Иванов» — да; «руководители ВКР» — нет."""
    return bool(PERSON.match(str(text or '')))


def academic_year_now(today=None):
    today = today or date.today()
    y = today.year if today.month >= 8 else today.year - 1
    return f'{y}-{y + 1}'


# ── Перенос ──────────────────────────────────────────────────────────────────

class Importer:
    def __init__(self, ex, scope, log=print, branch=None):
        from extensions import db
        from models import ImportMap
        self.db, self.ex, self.scope, self.log = db, ex, scope, log
        # 3.7.16: выгрузка из отдельной базы ММИС филиала — всё в этот филиал, соответствия кодов хранятся отдельно
        self.target = branch
        self.src = SRC if not branch else f'{SRC}@{branch}'
        self.fac_branch = {}                             # код факультета ММИС → наш филиал (одна база с филиалами)
        self.stats = defaultdict(Counter)
        self.warn = defaultdict(Counter)
        self.map = defaultdict(dict)                     # kind → {src_id: obj_id}
        for m in ImportMap.query.filter_by(source=self.src).all():
            self.map[m.kind][m.src_id] = m.obj_id
        self.pending = []                                # (kind, src_id, obj) — новые записи, id после flush
        self.year_now = academic_year_now()
        from models import Student, GradeSheet
        self.has_record_book = hasattr(Student, 'record_book')         # 3.4.3
        self.has_sheet_details = hasattr(GradeSheet, 'exam_date')
        self.skip = set()
        self.only = set()

    # общие помощники
    def existing(self, kind, Model):
        ids = list(self.map[kind].values())
        objs = {}
        for i in range(0, len(ids), 900):
            for o in Model.query.filter(Model.id.in_(ids[i:i + 900])).all():
                objs[o.id] = o
        return {src: objs[oid] for src, oid in self.map[kind].items() if oid in objs}

    def upsert(self, map_kind, src, Model, have, /, **fields):
        # map_kind и прочие — только позиционные: у записей бывают поля с такими же именами (StudentMovement.kind)
        src = str(src)
        obj = have.get(src)
        if obj is None:
            obj = Model(**fields)
            self.db.session.add(obj)
            self.pending.append((map_kind, src, obj))
            have[src] = obj
            self.stats[map_kind]['создано'] += 1
        else:
            for k, v in fields.items():
                setattr(obj, k, v)
            self.stats[map_kind]['обновлено'] += 1
        return obj

    def flush(self):
        from models import ImportMap
        self.db.session.flush()
        for kind, src, obj in self.pending:
            self.db.session.add(ImportMap(source=self.src, kind=kind, src_id=src, obj_id=obj.id))
            self.map[kind][src] = obj.id
        self.pending = []
        self.db.session.flush()

    def oid(self, kind, src):
        return self.map[kind].get(str(src)) if src is not None else None

    # справочники
    def branches(self):
        """3.7.16: филиалы из той же базы ММИС (таблица «Филиалы», Факультеты.Код_филиала).
        Головное учреждение — наша головная организация. При переносе выгрузки филиала (--branch) не нужен."""
        from models import Branch
        if self.target:
            return
        rows = [r for r in self.ex.rows('branches') if not r.get('Удален')]
        heads = {r.get('Код_филиала') for r in rows if r.get('Головное_учреждение')}
        filials = [r for r in rows if not r.get('Головное_учреждение')]
        if not filials:
            return
        have = self.existing('branch', Branch)
        taken = {norm(b.name): b for b in Branch.query.all()}
        bmap = {}
        for r in filials:
            code = r.get('Код_филиала')
            name = ((r.get('Краткое_Название') or r.get('Полное_название') or '').strip() or f'Филиал {code}')[:120]
            fields = dict(name=name, full_name=((r.get('Полное_название') or '').strip() or None),
                          head_name=((r.get('Директор') or '').strip() or None),
                          head_position=((r.get('Должность') or '').strip() or None),
                          address=((r.get('Адрес') or '').strip() or None))
            if str(code) not in have and norm(name) in taken:
                b = taken[norm(name)]
                for k, v in fields.items():
                    if v and not getattr(b, k):
                        setattr(b, k, v)
                self.pending.append(('branch', str(code), b)); have[str(code)] = b
                self.stats['branch']['найдено'] += 1
            else:
                existed = str(code) in have
                b = self.upsert('branch', code, Branch, have, **({k: v for k, v in fields.items() if v} if existed else fields))
            bmap[code] = b
            if (r.get('ДеканатБД') or '').strip():
                self.warn['филиал со своей базой ММИС — перенесите её выгрузку отдельно, выбрав этот филиал'][name[:60]] += 1
        self.flush()
        for r in self.ex.rows('faculty_branches'):
            c = r.get('Код_филиала')
            if c in bmap:
                self.fac_branch[str(r.get('Код'))] = bmap[c].id
            elif c in heads or c is None:
                self.fac_branch[str(r.get('Код'))] = None

    def faculties(self):
        from models import Faculty
        have = self.existing('faculty', Faculty)
        taken = {(f.branch_id, norm(f.name)): f for f in Faculty.query.all()}
        for r in self.ex.rows('faculties'):
            name = (r['Факультет'] or f"Факультет {r['Код']}").strip()
            bid = self.target or self.fac_branch.get(str(r['Код']))
            if str(r['Код']) not in have and (bid, norm(name)) in taken:   # такой факультет уже есть — привязываем
                f = taken[(bid, norm(name))]
                self.pending.append(('faculty', str(r['Код']), f)); have[str(r['Код'])] = f
                self.stats['faculty']['найдено'] += 1
                continue
            new = str(r['Код']) not in have
            f = self.upsert('faculty', r['Код'], Faculty, have, name=name, short_name=(r['Сокращение'] or None),
                            **({'branch_id': bid} if new else {}))
            if not new and bid and f.branch_id is None:          # в ММИС факультет филиала, у нас ещё в головной
                f.branch_id = bid
                self.stats['faculty']['перенесено в филиал'] += 1
        self.flush()

    def departments(self):
        from models import Department
        have = self.existing('department', Department)
        taken = {norm(x.name): x for x in Department.query.all()}
        for r in self.ex.rows('departments'):
            name = (r['Название'] or f"Кафедра {r['Код']}").strip()
            if str(r['Код']) not in have and norm(name) in taken:
                x = taken[norm(name)]
                self.pending.append(('department', str(r['Код']), x)); have[str(r['Код'])] = x
                self.stats['department']['найдено'] += 1
                continue
            self.upsert('department', r['Код'], Department, have, name=name, short_name=(r['Сокращение'] or None),
                        faculty_id=self.oid('faculty', r['Код_Факультета']))
        self.flush()

    def teachers(self):
        from models import Teacher, Faculty
        have = self.existing('teacher', Teacher)
        taken = {norm(t.name): t for t in Teacher.query.all()}
        dept = {}
        best = {}
        staff_row = {}
        pos_name = {}
        for r in self.ex.rows('positions'):                     # 3.4.8: должности
            pos_name[r.get('Код')] = (r.get('НазваниеДолжности') or r.get('СокращённоеНазвание') or '').strip()
        staff = {r.get('Код'): r for r in self.ex.rows('staff')}
        profile = hasattr(Teacher, 'position')
        for r in self.ex.rows('teacher_departments'):
            if r.get('isDelete'):
                continue
            key = (str(r.get('УчебныйГод') or ''), float(r.get('Ставок') or 0))
            if r['КодПреподавателя'] not in best or key > best[r['КодПреподавателя']]:
                best[r['КодПреподавателя']] = key
                dept[r['КодПреподавателя']] = r['КодКафедры']
                staff_row[r['КодПреподавателя']] = r
        self.td = {r['Код']: r['КодПреподавателя'] for r in self.ex.rows('teacher_departments')}
        for r in self.ex.rows('teachers'):
            name = (r['ФИО'] or ' '.join(x for x in (r['Фамилия'], r['Имя'], r['Отчество']) if x)).strip()
            if not name:
                self.stats['teacher']['пропущено: без ФИО'] += 1
                continue
            fields = dict(name=name, email=(r['EMail'] or None), phone=(r['РабочийТелефон'] or None),
                          department_id=self.oid('department', dept.get(r['Код'])))
            if profile:
                sr = staff_row.get(r['Код']) or {}
                st = staff.get(sr.get('Код')) or {}
                fields.update(position=((r.get('Должность') or '').strip() or pos_name.get(st.get('КодДолжности')) or None),
                              degree=(r.get('Степень') or '').strip() or None,
                              academic_title=(r.get('Звание') or '').strip() or None,
                              rate=fval(sr.get('Ставок')), employment=(str(sr.get('Совместительство') or '').strip() or None))
            if str(r['Код']) not in have and norm(name) in taken:
                t = taken[norm(name)]
                for k, v in fields.items():
                    if v and not getattr(t, k):
                        setattr(t, k, v)
                self.pending.append(('teacher', str(r['Код']), t)); have[str(r['Код'])] = t
                self.stats['teacher']['найдено'] += 1
                continue
            t = self.upsert('teacher', r['Код'], Teacher, have, **fields)
            taken[norm(name)] = t                       # дубль того же ФИО в ММИС — тот же преподаватель у нас
        self.flush()
        # индекс для поиска по тексту «Иванов И.И.»
        self.by_key = defaultdict(set)
        for t in Teacher.query.all():
            k = fio_key(t.name)
            if k:
                self.by_key[k].add(t.id)
                self.by_key[k[:2] + ('',)].add(t.id)
        # деканы
        for r in self.ex.rows('faculties'):
            f = self.db.session.get(Faculty, self.oid('faculty', r['Код']) or 0)
            tid = self.oid('teacher', r.get('КодПреподавателяДекана'))
            if f and tid:
                f.dean_id = tid
        self.flush()
        if self.target:                                  # 3.7.16: преподаватели базы филиала работают в филиале
            from models import TeacherBranch
            linked = {t for (t,) in self.db.session.query(TeacherBranch.teacher_id).filter_by(branch_id=self.target)}
            for tid in set(self.map['teacher'].values()) - linked:
                self.db.session.add(TeacherBranch(teacher_id=tid, branch_id=self.target))
                self.stats['teacher']['отмечено: работает в филиале'] += 1
            self.flush()

    def teacher_by_text(self, text, dept_src=None):
        if not text:
            return None
        first = re.split(r'[,;/]', str(text))[0]
        k = fio_key(first)
        if not k:
            return None
        ids = self.by_key.get(k) or self.by_key.get(k[:2] + ('',)) or set()
        if len(ids) == 1:
            return next(iter(ids))
        if ids:
            from models import Teacher
            names = {norm(t.name) for t in Teacher.query.filter(Teacher.id.in_(ids)).all()}
            if len(names) == 1:                          # один и тот же человек заведён дважды
                return min(ids)
            dep = self.oid('department', dept_src)      # однофамильцы с одинаковыми инициалами — решает кафедра
            if dep:
                same = [t.id for t in Teacher.query.filter(Teacher.id.in_(ids), Teacher.department_id == dep).all()]
                if len(same) == 1:
                    self.stats['teacher']['однофамилец выбран по кафедре'] += 1
                    return same[0]
            self.warn['преподаватель неоднозначен (оставлен «не указан»)'][first.strip()[:60]] += 1
            return None
        if looks_like_person(first):                     # нет в справочнике ММИС — заводим по тексту
            from models import Teacher
            t = Teacher(name=' '.join(first.split()))
            self.db.session.add(t); self.db.session.flush()
            self.by_key[k].add(t.id); self.by_key[k[:2] + ('',)].add(t.id)
            self.stats['teacher']['создано по тексту ведомостей и расписания'] += 1
            return t.id
        self.warn['не похоже на ФИО (оставлен «не указан»)'][first.strip()[:60]] += 1
        return None

    def placeholder_teacher(self):
        from models import Teacher
        if getattr(self, '_ph', None):
            return self._ph
        t = Teacher.query.filter_by(name=NO_TEACHER).first()
        if not t:
            t = Teacher(name=NO_TEACHER)
            self.db.session.add(t); self.db.session.flush()
        self._ph = t.id
        return t.id

    def subjects(self):
        from models import Subject
        self.subj_by_norm = {norm(s.title): s.id for s in Subject.query.all()}
        self.disc = {}
        for r in self.ex.rows('disciplines'):
            self.disc[r['Код']] = (r['Название'] or '').strip(), r.get('Код_Кафедры')

    KIND_PREFIX = re.compile(r'^\s*(лек|пр|лаб|сем|зач|экз|конс|кср)\.?\s+(?=\S)', re.I)

    def subject(self, title, dept_src=None):
        title = self.KIND_PREFIX.sub('', (title or '').strip()).strip()     # 3.4.10: «лек Гидрография» → «Гидрография»
        if not title:
            return None
        k = norm(title)
        sid = self.subj_by_norm.get(k)
        if sid:
            return sid
        from models import Subject
        s = Subject(title=title, department_id=self.oid('department', dept_src))
        self.db.session.add(s); self.db.session.flush()
        self.subj_by_norm[k] = s.id
        self.stats['subject']['создано'] += 1
        return s.id

    def subject_for(self, code, text):
        if code in self.disc and self.disc[code][0]:
            return self.subject(*self.disc[code])
        return self.subject(text)

    def _rooms_here(self):
        """Аудитории, среди которых ищем: филиала (--branch) или головной и филиалов этой же базы ММИС."""
        from models import Auditorium
        q = Auditorium.query
        if self.target:
            return q.filter(Auditorium.branch_id == self.target).all()
        own = set(self.map['branch'].values())
        return [a for a in q.all() if a.branch_id is None or a.branch_id in own]

    def rooms(self):
        from models import Auditorium, Department, Faculty
        self.room_by_norm = {norm(a.number): a.id for a in self._rooms_here()}
        dep_branch = {}
        if not self.target and self.fac_branch:              # аудитория кафедры факультета филиала — в филиал
            fb = {f.id: f.branch_id for f in Faculty.query.all()}
            dep_branch = {d.id: fb.get(d.faculty_id) for d in Department.query.all()}
        for r in self.ex.rows('rooms'):
            num = (r['Аудитория'] or '').strip()
            if not num:
                continue
            if norm(num) in self.room_by_norm:
                self.stats['room']['найдено'] += 1
                continue
            a = Auditorium(number=num, building=(str(r['Номер_корпуса']) if r.get('Номер_корпуса') else None),
                           capacity=ival(r.get('Вместимость'), 0),
                           branch_id=self.target or dep_branch.get(self.oid('department', r.get('КодКафедры'))))
            self.db.session.add(a); self.db.session.flush()
            self.room_by_norm[norm(num)] = a.id
            self.stats['room']['создано'] += 1

    def room(self, text):
        num = (text or '').strip()
        if not num:
            return None
        rid = self.room_by_norm.get(norm(num))
        if rid:
            return rid
        from models import Auditorium
        a = Auditorium(number=num, branch_id=self.target)
        self.db.session.add(a); self.db.session.flush()
        self.room_by_norm[norm(num)] = a.id
        self.stats['room']['создано из расписания'] += 1
        return a.id

    def class_types(self):
        from models import ClassType
        self.ct = {norm(c.name): c.id for c in ClassType.query.all()}

    def class_type(self, text):
        k = norm(text).rstrip('.')
        name = CLASS_TYPE.get(k) or next((v for kk, v in CLASS_TYPE.items() if k.startswith(kk)), None)
        return self.ct.get(norm(name)) if name else None

    def lesson_times(self):
        from models import LessonTime
        best = {}
        for r in self.ex.rows('lesson_times'):
            n, s, e = ival(r.get('Занятие')), (r.get('Начало') or '').strip(), (r.get('Конец') or '').strip()
            if not n or not s or s == '00:00' or not e or e == '00:00':
                continue
            pri = 0 if r.get('ДеньНедели') in (1, None) else 1
            if n not in best or pri < best[n][0]:
                best[n] = (pri, s[:5], e[:5])
        bkw = {'branch_id': self.target} if hasattr(LessonTime, 'branch_id') else {}   # 3.7.16: звонки филиала
        for n, (_, s, e) in sorted(best.items()):
            lt = LessonTime.query.filter_by(lesson_number=n, **bkw).first()
            if lt:
                if (lt.start_time, lt.end_time) != (s, e):
                    lt.start_time, lt.end_time = s, e
                    self.stats['lesson_time']['обновлено'] += 1
            else:
                self.db.session.add(LessonTime(lesson_number=n, start_time=s, end_time=e, is_active=True, **bkw))
                self.stats['lesson_time']['создано'] += 1
        self.db.session.flush()

    def holidays(self):
        from models import Holiday
        have = {(h.date_start, norm(h.title)) for h in Holiday.query.all()}
        dates = {h.date_start for h in Holiday.query.filter_by(is_day_off=True).all()}
        for r in self.ex.rows('holidays'):
            day = d(r.get('ДатаНПД'))
            if not day or day.year < 2020:
                continue
            title = (r.get('Наименование') or 'Нерабочий день').strip()
            if (day, norm(title)) in have or day in dates:
                self.stats['holiday']['уже есть'] += 1
                continue
            self.db.session.add(Holiday(title=title[:200], date_start=day, event_type='federal', is_day_off=True,
                                        created_by='перенос из ММИС'))
            dates.add(day)
            self.stats['holiday']['создано'] += 1
        self.db.session.flush()

    # группы и студенты
    def groups(self):
        from models import StudentGroup
        have = self.existing('group', StudentGroup)
        spec = {r['Код']: (r.get('Специальность') or '').strip() + (' ' + r['Название'].strip() if r.get('Название') else '')
                for r in self.ex.rows('specialties')}
        from models import Faculty
        fb = {f.id: f.branch_id for f in Faculty.query.all()}           # 3.7.16: названия групп — в пределах филиала
        used = {(fb.get(g.faculty_id), norm(g.name)): g.id for g in StudentGroup.query.all()}
        for r in self.ex.rows('groups'):
            if r.get('Удалена'):
                self.stats['group']['пропущено: удалена'] += 1
                continue
            year = (r.get('УчебныйГод') or '').strip() or None
            name = (r.get('Название') or f"Группа {r['Код']}").strip()
            obj = have.get(str(r['Код']))
            fid = self.oid('faculty', r.get('Код_Факультета'))
            gb = fb.get(fid) if fid else self.target
            other = used.get((gb, norm(name)))
            if other and (obj is None or other != obj.id):
                yy = re.sub(r'^(\d\d)(\d\d)-(\d\d)(\d\d)$', r'\2/\4', year) if year else str(r['Код'])
                name = f'{name} · {yy}'
                if (gb, norm(name)) in used and (obj is None or used[(gb, norm(name))] != obj.id):
                    name = f'{name} #{r["Код"]}'
            g = self.upsert('group', r['Код'], StudentGroup, have, name=name,
                            specialty=(spec.get(r.get('Код_Специальности')) or r.get('Специальность') or None),
                            year=ival(r.get('Курс'), 1), faculty_id=self.oid('faculty', r.get('Код_Факультета')),
                            curator_id=self.oid('teacher', r.get('КодКуратора')),
                            academic_year=year, is_archived=bool(year and year < self.year_now))
            used[(gb, norm(name))] = g.id if g.id else -1           # новые получат id при flush
            if len(self.pending) > 500:
                self.flush()
        self.flush()

    def no_group(self):
        from models import Faculty, StudentGroup
        if getattr(self, '_no_group', None):
            return self._no_group
        fid = None
        if self.target:                                   # 3.7.16: у филиала своя «без группы»
            f = Faculty.query.filter_by(branch_id=self.target).order_by(Faculty.id).first()
            fid = f.id if f else None
        q = StudentGroup.query.filter_by(name=NO_GROUP)
        g = q.filter(StudentGroup.faculty_id == fid).first() if fid else q.filter(StudentGroup.faculty_id.is_(None)).first()
        if not g:
            g = StudentGroup(name=NO_GROUP, year=1, is_archived=True, faculty_id=fid)
            self.db.session.add(g); self.db.session.flush()
        self._no_group = g.id
        return g.id

    def students(self):
        from models import Student
        have = self.existing('student', Student)
        for r in self.ex.rows('students'):
            st = r.get('Статус')
            if st not in STATUS:
                self.stats['student']['пропущено: абитуриент/архив'] += 1
                continue
            if self.scope == 'current' and st not in CURRENT_STATUSES:
                self.stats['student']['пропущено: не обучается (--scope current)'] += 1
                continue
            gid = self.oid('group', r.get('Код_Группы'))
            if not gid:
                gid = self.no_group()
                self.stats['student']['без группы'] += 1
            fio = ' '.join(x.strip() for x in (r.get('Фамилия'), r.get('Имя'), r.get('Отчество')) if x and x.strip())
            if not fio:
                self.stats['student']['пропущено: без ФИО'] += 1
                continue
            self.upsert('student', r['Код'], Student, have, full_name=fio, group_id=gid, status=STATUS[st],
                        email=(r.get('E_Mail') or '').strip() or None, phone=(r.get('Мобильный') or '').strip() or None,
                        enrollment_year=str(ival(r.get('Год_Поступления'), '') or ''),
                        **({'record_book': (str(r.get('Номер_Зачетной_Книжки') or '').strip() or None)} if self.has_record_book else {}))
            if len(self.pending) > 1000:
                self.flush()
        self.flush()

    def movements(self):
        from models import StudentMovement
        have = self.existing('movement', StudentMovement)
        orders = {r['Код_приказа']: (r.get('Номер'), d(r.get('Дата'))) for r in self.ex.rows('orders')}
        statuses = {r['Код']: r['Статус'] for r in self.ex.rows('student_statuses')}
        for r in self.ex.rows('movements'):
            sid = self.oid('student', r.get('Код_Студента'))
            if not sid:
                self.stats['movement']['пропущено: студент не переносится'] += 1
                continue
            if r.get('Скрыть'):
                self.stats['movement']['пропущено: скрыто в ММИС'] += 1
                continue
            kind = MOVE_KIND.get(r.get('КодТипаПеремещения'), 'other')
            num, odate = orders.get(r.get('КодПриказа'), (None, None))
            self.upsert('movement', r['Код_Перемещения'], StudentMovement, have, student_id=sid, kind=kind,
                        title=(r.get('Тип_Перемещения') or None),
                        date=d(r.get('Дата_Перемещения')) or d(r.get('ДатаС')),
                        date_to=d(r.get('ДатаПо')) if kind == 'academic_leave' else None,
                        from_group_id=self.oid('group', r.get('КодГруппыИз')),
                        to_group_id=self.oid('group', r.get('КодГруппыВ')),
                        from_group_name=(r.get('Из_Группы') or None), to_group_name=(r.get('В_Группу') or None),
                        status_before=(statuses.get(r.get('ПрошлыйСтатус')) or None),
                        status_after=(statuses.get(r.get('НовыйСтатус')) or None),
                        order_number=(str(num or r.get('Документ') or '')[:60] or None), order_date=odate,
                        note=(str(r.get('Примечание') or '')[:300] or None))
            if len(self.pending) > 1000:
                self.flush()
        self.flush()

    # учебный процесс текущего года
    def workload(self):
        from models import Workload
        have = self.existing('workload', Workload)
        for r in self.ex.rows('workload'):
            if (r.get('УчебныйГод') or '').strip() != self.year_now:
                self.stats['workload']['пропущено: не текущий год'] += 1
                continue
            tid = self.oid('teacher', r.get('КодПреподавателя'))
            if not tid:
                self.stats['workload']['пропущено: без преподавателя'] += 1
                continue
            sid = self.subject_for(r.get('КодДисциплины'), r.get('Дисциплина'))
            if not sid:
                self.stats['workload']['пропущено: без дисциплины'] += 1
                continue
            vid = (r.get('ВидЗанятий') or '').strip()
            hours = round(float(r.get('Часов') or 0))
            self.upsert('workload', r['Код'], Workload, have, teacher_id=tid, subject_id=sid,
                        group_id=self.oid('group', r.get('КодГруппы')),
                        department_id=self.oid('department', r.get('КодКафедры')),
                        semester=str(ival(r.get('Семестр'), '') or ''), course=ival(r.get('Курс')),
                        work_type=vid or None, class_type_id=self.class_type(vid),
                        total_hours=hours, auditory_hours=hours if norm(vid) in AUDITORY else 0,
                        student_count=ival(r.get('Студентов'), 0), stream_number=ival(r.get('НомерПотока')),
                        control_types=(r.get('ВидКонтроля') or None), notes='ММИС')
            if len(self.pending) > 1000:
                self.flush()
        self.flush()

    def load_rows(self):
        """Нагрузка в формате ММИС за все учебные годы (3.4.1): строка = дисциплина × группа × вид занятий."""
        try:
            from models import LoadRow
        except ImportError:
            self.stats['load']['пропущено: нужна версия 3.4.1'] += 1
            return
        have = self.existing('load', LoadRow)

        def fnum(v):
            try:
                return float(v) if v is not None else None
            except (TypeError, ValueError):
                return None
        for r in self.ex.rows('workload'):
            year = (r.get('УчебныйГод') or '').strip()
            if not re.match(r'^\d{4}-\d{4}$', year):
                self.stats['load']['пропущено: неверный учебный год'] += 1
                continue
            name = (r.get('ФИОПреподавателя') or r.get('Преподаватель') or '').strip()
            tid = self.oid('teacher', r.get('КодПреподавателя')) or (self.teacher_by_text(name, r.get('КодКафедры')) if name else None)
            disc = (self.disc.get(r.get('КодДисциплины')) or ('', None))[0] or (r.get('Дисциплина') or '').strip()
            self.upsert('load', r['Код'], LoadRow, have, academic_year=year,
                        department_id=self.oid('department', r.get('КодКафедры')),
                        faculty_name=(r.get('Факультет') or None), plan_name=(r.get('УчебныйПлан') or None),
                        specialty=(r.get('Специальность') or None), block=(r.get('Блок') or None),
                        subject_id=self.subject(disc, r.get('КодКафедры')) if disc else None, subject_name=disc or None,
                        group_id=self.oid('group', r.get('КодГруппы')), group_name=(r.get('Группа') or None),
                        course=ival(r.get('Курс')), semester=ival(r.get('Семестр')), session=ival(r.get('Сессия')),
                        students=ival(r.get('Студентов')), budget=fnum(r.get('Бюджет')),
                        extra_budget=fnum(r.get('Внебюджет')), foreigners=fnum(r.get('Иностранцы')),
                        weeks=ival(r.get('Недель')), kind=((r.get('ВидЗанятий') or '').strip() or None),
                        hours=fnum(r.get('Часов')) or 0, hours_fact=fnum(r.get('ЧасовФакт')),
                        control=(r.get('ВидКонтроля') or None), exam=r.get('Экзамен'), credit=r.get('Зачёт'),
                        credit_graded=r.get('ЗачётСОценкой'), ksr=fnum(r.get('КСР')),
                        control_works=fnum(r.get('КонтрольныхРабот') or r.get('Контрольных')),
                        essays=ival(r.get('Эссе')), rgr=ival(r.get('РГР')), stream=ival(r.get('НомерПотока')),
                        subgroup=ival(r.get('НомерПодгруппы')), zet=fnum(r.get('ТрудоёмкостьЗЕТ')),
                        elective=r.get('Выборная'), teacher_id=tid,
                        teacher_name=(name or None) if not tid else None,
                        note=(str(r.get('Примечание') or '')[:500] or None))
            if len(self.pending) > 1000:
                self.flush()
        self.flush()

    def _tt_edited(self):
        """Занятия, которые меняли в системе (3.7.5): по журналу правок."""
        from models import SystemLog
        q = self.db.session.query
        ids = {rid for (rid,) in q(SystemLog.resource_id).filter(SystemLog.resource_type == 'timetable',
                                                                   SystemLog.resource_id.isnot(None),
                                                                   SystemLog.action.like('edit%')).distinct()}
        for (det,) in q(SystemLog.details).filter(SystemLog.action.in_(('edit_timetable_admin', 'edit_timetable_entry')),
                                                  SystemLog.resource_id.is_(None)):
            m = re.search(r'#(\d+)', det or '')
            if m:
                ids.add(int(m.group(1)))
        return ids

    def timetable(self):
        from datetime import time as dtime
        from models import ImportMap, TimetableEntry
        have = self.existing('timetable', TimetableEntry)
        keep = not getattr(self, 'tt_overwrite', False)
        edited = self._tt_edited() if keep else set()

        def tm(s):
            m = re.match(r'\s*(\d{1,2})[:.](\d{2})', str(s or ''))
            return dtime(int(m.group(1)), int(m.group(2))) if m else None
        for r in self.ex.rows('timetable'):
            day = d(r.get('Дата'))
            if (r.get('УчебныйГод') or '').strip() != self.year_now or not day:
                self.stats['timetable']['пропущено: не текущий год'] += 1
                continue
            gid = self.oid('group', r.get('Код_Группы'))
            if not gid:
                self.stats['timetable']['пропущено: группа не найдена'] += 1
                continue
            sid = self.subject_for(r.get('КодДисциплины'), r.get('Дисциплина'))
            if not sid:
                self.stats['timetable']['пропущено: без дисциплины'] += 1
                continue
            src = str(r['Код'])
            if src in self.map['timetable'] and src not in have:          # было перенесено, потом удалено в системе
                if keep:
                    self.stats['timetable']['не возвращено: удалено в системе'] += 1
                    continue
                ImportMap.query.filter_by(source=self.src, kind='timetable', src_id=src).delete()
                self.map['timetable'].pop(src, None)
                self.stats['timetable']['возвращено удалённое в системе'] += 1
            if keep and src in have and have[src].id in edited:
                self.stats['timetable']['не изменено: правилось в системе'] += 1
                continue
            code = r.get('КодПреподавателяКафедры')
            tid = self.oid('teacher', self.td.get(code)) or self.teacher_by_text(r.get('Преподаватель')) \
                or self.oid('teacher', code)
            if not tid:
                tid = self.placeholder_teacher()
                self.stats['timetable']['преподаватель не указан'] += 1
            self.upsert('timetable', r['Код'], TimetableEntry, have, group_id=gid, subject_id=sid, teacher_id=tid,
                        auditorium_id=self.room(r.get('Аудитория')), class_type_id=self.class_type(r.get('ВидЗанятия')),
                        lesson_date=day, day_of_week=day.isoweekday(), lesson_number=ival(r.get('НомерЗанятия')),
                        start_time=tm(r.get('ВремяС')), end_time=tm(r.get('ВремяПо')), week_type='both',
                        is_recurring=False, semester='Осень' if day.month >= 8 or day.month == 1 else 'Весна',
                        academic_year=self.year_now)
            if len(self.pending) > 1000:
                self.flush()
        self.flush()

    # ведомости и оценки
    def _sheets_touched(self):
        """Ведомости, которые заполнялись, отправлялись, подписывались или возвращались в системе (3.7.6)."""
        from models import GradeSheet, MarkHistory, SystemLog
        q = self.db.session.query
        ids = {i for (i,) in q(MarkHistory.grade_sheet_id).filter(MarkHistory.kind == 'grade',
                                                                  MarkHistory.grade_sheet_id.isnot(None)).distinct()}
        ids |= {i for (i,) in q(SystemLog.resource_id).filter(SystemLog.resource_type == 'gradesheet',
                                                             SystemLog.resource_id.isnot(None),
                                                             SystemLog.action != 'assign_gradesheet_teacher').distinct()}
        for (det,) in q(SystemLog.details).filter(SystemLog.action.in_(('fill_gradesheet', 'submit_gradesheet')),
                                                  SystemLog.resource_id.is_(None)):
            m = re.search(r'#(\d+)', det or '')
            if m:
                ids.add(int(m.group(1)))
        ids |= {i for (i,) in q(GradeSheet.id).filter(GradeSheet.status.in_(('pending', 'submitted')))}
        return ids

    def sheets(self):
        from models import GradeSheet
        have = self.existing('sheet', GradeSheet)
        types = {r['Код']: (r['Тип_ведомости'] or '').strip() for r in self.ex.rows('sheet_types')}
        self.sheet_info = {}
        self.sheet_keep = set()
        touched = set() if getattr(self, 'sheets_overwrite', False) else self._sheets_touched()
        from models import SystemLog
        fixed_teacher = set() if getattr(self, 'sheets_overwrite', False) else {   # 3.7.11: деканат назначил преподавателя
            i for (i,) in self.db.session.query(SystemLog.resource_id).filter(
                SystemLog.resource_type == 'gradesheet', SystemLog.action == 'assign_gradesheet_teacher').distinct()}
        has_new = hasattr(GradeSheet, 'session')
        self.sheet_plan_src = {}
        for r in self.ex.rows('sheets'):
            year = (r.get('Год') or '').strip()
            if not re.match(r'^\d{4}-\d{4}$', year):
                self.stats['sheet']['пропущено: неверный учебный год'] += 1
                continue
            gid = self.oid('group', r.get('Код_Группы'))
            if not gid:
                self.stats['sheet']['пропущено: группа не найдена'] += 1
                continue
            sid = self.subject(r.get('Дисциплина'), r.get('Код_Кафедры'))
            if not sid:
                self.stats['sheet']['пропущено: без дисциплины'] += 1
                continue
            gs0 = have.get(str(r['Код']))
            if gs0 is not None and gs0.id in touched:              # заполнялась в системе — не трогаем ни её, ни оценки
                self.sheet_info[str(r['Код'])] = gs0
                self.sheet_keep.add(gs0.id)
                self.stats['sheet']['не изменено: заполнялась в системе'] += 1
                continue
            tid = self.teacher_by_text(r.get('Преподаватель'), r.get('Код_Кафедры'))
            if gs0 is not None and gs0.id in fixed_teacher:
                tid = gs0.teacher_id
                self.stats['sheet']['преподаватель назначен в деканате — оставлен'] += 1
            elif not tid:
                tid = self.placeholder_teacher()
                self.stats['sheet']['преподаватель не указан'] += 1
                if year == self.year_now:                      # текущего года — в список для деканата
                    from models import StudentGroup
                    grp = self.db.session.get(StudentGroup, gid)
                    self.warn['ведомости без преподавателя — назначьте в деканате (Ведомости → «без преподавателя»)'][
                        f"{grp.name if grp else gid} · {(r.get('Дисциплина') or '').strip()[:50]} · в ММИС: «{(r.get('Преподаватель') or '—').strip()[:40]}»"] += 1
            ex_type = types.get(r.get('Тип_Ведомости')) or 'Экзамен'
            sem = str(ival(r.get('Семестр'), '') or '')
            name = (r.get('Название') or '').strip() or f"{r.get('Дисциплина') or ''} — {ex_type}"
            gs = self.upsert('sheet', r['Код'], GradeSheet, have, name=name[:100], group_id=gid, subject_id=sid,
                             teacher_id=tid, semester=sem or '—', academic_year=year, exam_type=ex_type[:20],
                             status='signed' if r.get('Закрыта') else 'draft',
                             **(dict(course=ival(r.get('Курс')), hours=fval(r.get('Часов')), zet=fval(r.get('ЗЕТ')),
                                     exam_date=d(r.get('Дата_Экзамена')), closed_at=dtv(r.get('Дата_Закрытия')))
                                if self.has_sheet_details else {}),
                             **(dict(session=ival(r.get('Сессия')), plan_row_id=self.oid('plan_row', r.get('КодПланыСтроки')))
                                if has_new else {}))
            if has_new and r.get('КодПланыСтроки') is not None:
                self.sheet_plan_src[gs] = r.get('КодПланыСтроки')
            dt = d(r.get('Дата_Экзамена')) or d(r.get('Дата_Закрытия'))
            if dt and gs.created_at is None:
                gs.created_at = datetime(dt.year, dt.month, dt.day)
            self.sheet_info[str(r['Код'])] = gs
            if len(self.pending) > 1000:
                self.flush()
        self.flush()

    SCALE_WORDS = (('не зач', 'незачет'), ('незач', 'незачет'), ('зач', 'зачет'), ('неяв', 'н/я'), ('н/я', 'н/я'),
                   ('не изуч', 'не изуч'), ('недоп', 'недоп'), ('не доп', 'недоп'), ('неуд', '2'), ('отл', '5'),
                   ('хор', '4'), ('удов', '3'))

    def grade_scale(self):
        """Шкала оценок ММИС (3.7.11): известные коды — как раньше, остальные — по названию из справочника."""
        scale = dict(GRADE)
        for r in self.ex.rows('grade_scale'):
            code = ival(r.get('Код'))
            if code is None or code in scale:
                continue
            text = ' '.join(str(r.get(k) or '') for k in ('Описание', 'Сокращение', 'Оценка')).lower().replace('ё', 'е')
            val = next((v for w, v in self.SCALE_WORDS if w in text), None)
            if val is None:
                num = ival(r.get('Оценка'))
                val = str(num) if num in (2, 3, 4, 5) else ((r.get('Сокращение') or r.get('Описание') or '').strip()[:10] or None)
            if val:
                scale[code] = val
        return scale

    def grades(self):
        from models import Grade
        have = self.existing('grade', Grade)
        scale = self.grade_scale()
        has_topic = hasattr(Grade, 'course_topic')
        for r in self.ex.rows('grades'):
            if r.get('Скрыта'):
                self.stats['grade']['пропущено: скрыта в ММИС'] += 1
                continue
            sid = self.oid('student', r.get('Код_Студента'))
            gs = self.sheet_info.get(str(r.get('Код_Ведомости')))
            if not sid or gs is None:
                self.stats['grade']['пропущено: студент или ведомость не переносятся'] += 1
                continue
            if gs.id in self.sheet_keep:
                self.stats['grade']['не изменено: ведомость заполнялась в системе'] += 1
                continue
            tries = []
            for n, (vk, dk) in enumerate((('ОценкаНаЭкзамене', 'Дата_Сдачи'), ('Пересдача1', 'Дата_Пересдачи1'),
                                          ('Пересдача2', 'Дата_Пересдачи2'), ('Пересдача3', 'Дата_Пересдачи3')), 1):
                v = ival(r.get(vk), 0)
                if v and v in scale:
                    tries.append((n, scale[v], d(r.get(dk))))
                    if v not in GRADE:
                        self.stats['grade'][f'по шкале ММИС «{scale[v]}»'] += 1
                elif v:
                    self.stats['grade'][f'неизвестный код оценки {v} — не перенесён'] += 1
            final = scale.get(ival(r.get('Итоговая_Оценка'), 0)) or (tries[-1][1] if tries else None)
            if not final:                    # 3.4.3: студент есть в ведомости, оценки нет — как в ММИС, строка остаётся
                self.stats['grade']['в ведомости без оценки'] += 1
            when = ((tries[-1][2] if tries else None) or d(r.get('Дата_Сдачи'))) if final else None
            code = r.get('КодПреподавателя')
            gtid = (self.oid('teacher', code) or self.oid('teacher', getattr(self, 'td', {}).get(code))) if code is not None else None
            if gtid and gtid != gs.teacher_id:
                self.stats['grade']['принял другой преподаватель'] += 1
            extra = {}
            if has_topic:
                topic = (r.get('ТемаКурсовой') or '').strip()
                extra['course_topic'] = topic[:2000] or None
                if topic:
                    self.stats['grade']['с темой курсовой'] += 1
            g = self.upsert('grade', r['Код'], Grade, have, student_id=sid, subject_id=gs.subject_id, **extra,
                            teacher_id=gtid or gs.teacher_id, group_id=gs.group_id, grade_sheet_id=gs.id, grade=final,
                            semester=gs.semester, academic_year=gs.academic_year, exam_type=gs.exam_type,
                            grade_date=datetime(when.year, when.month, when.day) if when else None)
            g._mmis_tries = tries                      # 3.4.3: сдача и пересдачи — все попытки, как в ММИС
            if len(self.pending) > 2000:
                self._attempts(have)
        self._attempts(have)

    def _attempts(self, have):
        from models import GradeAttempt
        self.flush()
        for g in have.values():
            tries = getattr(g, '_mmis_tries', None)
            if tries is None:
                continue
            if g.attempts:
                for a in list(g.attempts):
                    self.db.session.delete(a)
            for n, v, dt in tries:
                self.db.session.add(GradeAttempt(grade_id=g.id, attempt=n, value=v, date=dt))
                self.stats['grade_attempt']['создано'] += 1
            g._mmis_tries = None
        self.db.session.flush()

    # учебные планы (3.4.7)
    WORK = {101: 'Лек', 102: 'Лаб', 103: 'Пр', 104: 'Сем', 105: 'ИЗ', 106: 'КСР', 107: 'СР', 108: 'Контроль',
            113: 'КонтрРаб', 114: 'КурсПр', 115: 'СРпр', 120: 'ИКР', 142: 'Ауд', 1000: 'Итого', 50: 'ЗЕТ', 51: 'Нед'}
    CONTROL = {1: 'Эк', 2: 'За', 3: 'ЗаО', 4: 'КП', 5: 'КР', 6: 'К', 7: 'ДомК', 8: 'Оц', 9: 'Эссе', 10: 'Реф', 11: 'РГР', 49: 'Др'}

    def plans(self):
        import json
        from models import AcademicPlan, PlanRow
        if not hasattr(AcademicPlan, 'code') or not self.ex.rows('plans'):
            self.stats['plan']['пропущено: нет таблиц планов в выгрузке или нужна 3.4.7'] += 1
            return
        have = self.existing('plan', AcademicPlan)
        have_rows = self.existing('plan_row', PlanRow)
        forms = {r['Код']: (r.get('ФормаОбучения') or '').strip().lower() for r in self.ex.rows('study_forms')}
        types = {r['Код']: (r.get('ВидПлана') or '').strip() for r in self.ex.rows('plan_types')}
        spec = {r['Код']: (r.get('Название') or '').strip() for r in self.ex.rows('specialties')}
        cycles = {r['Код']: (r.get('Цикл') or '').strip() for r in self.ex.rows('plan_cycles')}
        plan_obj, tpc = {}, {}
        for r in self.ex.rows('plans'):
            year = (r.get('УчебныйГод') or '').strip()
            title = (r.get('Титул') or r.get('Специальность') or f"План {r['Код']}").strip()
            code = (r.get('Специальность') or '').strip()
            sp = spec.get(r.get('КодСпециальности')) or ''
            if sp and code and sp.startswith(code):
                sp = sp[len(code):].strip()
            appr = None
            if r.get('НомПротокСовета') or r.get('ДатаУтверСоветом'):
                dt = d(r.get('ДатаУтверСоветом'))
                appr = ' '.join(x for x in (f"протокол № {r['НомПротокСовета']}" if r.get('НомПротокСовета') else '',
                                            f"от {dt:%d.%m.%Y}" if dt else '') if x)
            n_tpc = ival(r.get('СеместровНаКурсе'), 2) or 2
            p = self.upsert('plan', r['Код'], AcademicPlan, have, name=title[:100], title=title[:300],
                            specialty=((code + ' ' + sp).strip() or None) and (code + ' ' + sp).strip()[:100],
                            code=code[:30] or None, year=year[:10] or '—', start_year=ival(r.get('ГодНачалаПодготовки')),
                            study_form=forms.get(r.get('КодФормыОбучения')) or None, plan_type=types.get(r.get('КодТипаПлана')) or None,
                            qualification=(r.get('Квалификация') or '').strip()[:200] or None,
                            faculty_id=self.oid('faculty', r.get('КодФакультета')), terms_per_course=n_tpc,
                            approved=(appr or None) and appr[:120])
            plan_obj[r['Код']] = p
            tpc[r['Код']] = n_tpc
        self.flush()
        terms = defaultdict(lambda: defaultdict(dict))         # строка → семестр → {вид: часы}
        for h in self.ex.rows('plan_hours'):
            if ival(h.get('КодТипаЧасов'), 1) != 1:
                continue
            k = ival(h.get('КодВидаРаботы'))
            q = h.get('Количество')
            if k is None or q in (None, 0):
                continue
            terms[h['КодОбъекта']][(ival(h.get('Курс'), 1), ival(h.get('Семестр'), 1))][k] = q
        n = 0
        for r in self.ex.rows('plan_rows'):
            if r.get('Удалена') or r.get('КодПлана') not in plan_obj:
                continue
            title = (r.get('Дисциплина') or '').strip()
            if not title:
                continue
            per = tpc.get(r['КодПлана'], 2)
            t_out, total, zet_sum = {}, 0.0, 0.0
            for (course, term), vals in terms.get(r['Код'], {}).items():
                sem = (course - 1) * per + term
                cell = {}
                for k, q in vals.items():
                    if k in self.CONTROL:
                        cell.setdefault('ctl', []).append(self.CONTROL[k])
                    elif k in self.WORK:
                        cell[self.WORK[k]] = round(float(q), 2)
                if cell:
                    t_out[str(sem)] = cell
                    total += cell.get('Итого', 0) or 0
                    zet_sum += cell.get('ЗЕТ', 0) or 0
            p = plan_obj[r['КодПлана']]
            self.upsert('plan_row', r['Код'], PlanRow, have_rows, plan_id=p.id, code=(r.get('ДисциплинаКод') or '').strip()[:40] or None,
                        title=title[:300], cycle_code=(r.get('ЦиклКод') or '').strip()[:40] or None,
                        cycle_title=(cycles.get(r.get('КодБлока')) or r.get('Цикл') or '').strip()[:300] or None,
                        department_id=self.oid('department', r.get('КодКафедры')),
                        subject_id=self.subject(title, r.get('КодКафедры')),
                        zet=fval(r.get('ЗЕТфакт')) or (zet_sum or None), hours=fval(r.get('ЧасовПоПлану')) or (total or None),
                        elective=bool(r.get('Выборная')), optional=bool(r.get('Факультатив')), kind=ival(r.get('ТипОбъекта')),
                        sort=ival(r.get('Порядок')) or ival(r.get('НомерСтроки')) or 0,
                        terms=json.dumps(t_out, ensure_ascii=False, sort_keys=True))
            n += 1
            if len(self.pending) > 2000:
                self.flush()
        self.flush()
        for p in plan_obj.values():
            p.total_hours = int(sum(x.hours or 0 for x in p.rows if not x.optional))
        n = 0                                            # 3.7.11: ведомости → строки плана (план переносится после ведомостей)
        for gs, code in (getattr(self, 'sheet_plan_src', None) or {}).items():
            pr = self.oid('plan_row', code)
            if pr and getattr(gs, 'plan_row_id', None) != pr:
                gs.plan_row_id = pr
                n += 1
        if n:
            self.stats['sheet']['связано со строкой учебного плана'] += n

    # РПД (3.6.0)
    RPD_STATE = {None: 'draft', 0: 'draft', 1: 'draft', 2: 'checked', 3: 'returned', 4: 'returned', 5: 'checked', 7: 'approved'}
    RPD_KIND = {101: 'Лек', 102: 'Лаб', 103: 'Пр', 107: 'СР', 120: 'ИКР', 1: 'Контроль', 2: 'Контроль', 3: 'Контроль',
                108: 'Контроль', 4: 'КП', 5: 'КР'}
    RPD_KIND_OWN = {1: 'Лек', 2: 'Лаб', 3: 'Пр', 5: 'СР', -26: 'ИКР', 8: 'Контроль', 12: 'Контроль', 16: 'Контроль',
                    -2: 'КП', -3: 'КР'}
    RPD_META = {'rpdId', 'modifiedOn', 'lang', 'EO', 'IsLocked', 'normEx', 'normZach', 'normKROrKP', 'protocolNum',
                'protocolDate', 'metodProtocolDate', 'metodProtocolNum'}

    @staticmethod
    def _txt(v):
        s = str(v or '').replace('\r\n', '\n').replace('\r', '\n').strip()
        return s or None

    @staticmethod
    def _book(b):
        name = (b.get('litName') or '').strip()
        if not name:
            return None
        a = (b.get('authors') or '').strip()
        s = (a + ' ' if a and not name.lower().startswith(a.lower()[:12]) else '') + name
        for k, pre in (('nameProlong', ' : '), ('editors', ' / '), ('publishing', '. — '), ('imprintDate', ', '), ('volume', '. — ')):
            v = str(b.get(k) or '').strip()
            if v:
                s += pre + v
        if b.get('isbn'):
            s += f". — ISBN {str(b['isbn']).strip()}"
        return {'text': s.strip(), 'url': (b.get('adress') or '').strip()}

    def rpd(self):
        import json as _j
        from models import Rpd, RpdLog, PlanRow, RpdFile
        from utils import rpd as R
        T = self.ex.rows('rpd_titles')
        if not T:
            self.stats['rpd']['пропущено: в выгрузке нет РПД (нужна утилита выгрузки v2)'] += 1
            return
        have = self.existing('rpd', Rpd)
        edited = {rid for (rid,) in self.db.session.query(RpdLog.rpd_id).filter(RpdLog.action != 'import').distinct()}
        content = {r['rpdId']: r for r in self.ex.rows('rpd_content')}
        parts = defaultdict(list)
        for p in self.ex.rows('rpd_parts'):
            parts[p['rpdId']].append(p)
        works = defaultdict(list)
        for w in self.ex.rows('rpd_works'):
            works[w['partId']].append(w)
        books = {b['litId']: b for b in self.ex.rows('rpd_lit') if not b.get('deleted')}
        lit_by_work = defaultdict(list)
        for r in self.ex.rows('rpd_lit_refs'):
            lit_by_work[r['workId']].append((r['litType'], r['litId']))
        resources = {r['resId']: r for r in self.ex.rows('rpd_resources')}
        res_by_rpd = defaultdict(list)
        for r in resources.values():
            res_by_rpd[r['rpdId']].append(r['resId'])
        res_by_work = defaultdict(list)
        for r in self.ex.rows('rpd_res_refs'):
            res_by_work[r['workId']].append(r['resId'])
        it = {r['id']: r for r in self.ex.rows('rpd_it')}
        it_by = defaultdict(list)
        for r in self.ex.rows('rpd_it_refs'):
            it_by[r['rpdId']].append(r['itId'])
        is_ = {r['id']: r for r in self.ex.rows('rpd_is')}
        is_by = defaultdict(list)
        for r in self.ex.rows('rpd_is_refs'):
            is_by[r['rpdId']].append(r['isId'])
        mtod = defaultdict(list)
        for r in self.ex.rows('rpd_mtod'):
            mtod[r['titleId']].append(r)
        off = defaultdict(list)
        for r in self.ex.rows('rpd_officials'):
            off[r['rpdId']].append(r)
        rel = defaultdict(lambda: {'prev': [], 'next': []})
        for r in self.ex.rows('rpd_title_disc'):
            n = (r.get('discName') or '').strip()
            if n:
                k = 'prev' if r.get('type') == 0 else 'next'
                if n not in rel[r['titleId']][k]:
                    rel[r['titleId']][k].append(n)
        ents = {r['id']: (r.get('name') or '').strip() for r in self.ex.rows('rpd_lists')}
        techs = defaultdict(list)
        for r in self.ex.rows('rpd_list_refs'):
            n = (r.get('name') or ents.get(r.get('entityId')) or '').strip()
            if n and r.get('rpdId') and n not in techs[r['rpdId']]:
                techs[r['rpdId']].append(n)
        pc = {r['Код']: r for r in self.ex.rows('plan_competences') if not r.get('Удалена')}
        row_comp = defaultdict(set)
        for r in self.ex.rows('plan_row_comp'):
            if r.get('КодКомпетенции') in pc:
                row_comp[r['КодСтроки']].add(r['КодКомпетенции'])
        pr_have = self.existing('plan_row', PlanRow)

        def comps_for(row_src):
            ids = row_comp.get(row_src) or set()
            top, ind = {}, defaultdict(list)
            for i in ids:
                c = pc[i]
                par = c.get('КодРодителя')
                if par and par in pc:
                    top.setdefault(par, pc[par])
                    ind[par].append(c)
                else:
                    top.setdefault(i, c)
            key = lambda c: (str(c.get('ШифрКомпетенции') or ''), c.get('Номер') or 0)
            out = []
            for i, c in sorted(top.items(), key=lambda x: key(x[1])):
                out.append({'code': (c.get('ШифрКомпетенции') or '').strip(), 'name': (c.get('Наименование') or '').strip(),
                            'ind': [{'code': (x.get('ШифрКомпетенции') or '').strip(), 'name': (x.get('Наименование') or '').strip()}
                                    for x in sorted(ind.get(i, []), key=key)]})
            return out

        created = []
        for t in T:
            src = str(t['titleId'])
            obj = have.get(src)
            if obj is not None and obj.id in edited:
                self.stats['rpd']['не изменено: правились в системе'] += 1
                continue
            rid = t['rpdId']
            c = content.get(rid, {})
            texts = {}
            for key, _, col, _ in R.TEXTS:
                v = self._txt(t.get(col[6:]) if col.startswith('title:') else c.get(col))
                if v:
                    texts[key] = v
            known = {col for _, _, col, _ in R.TEXTS}
            for col, v in c.items():
                if col not in known and col not in self.RPD_META and isinstance(v, str) and self._txt(v):
                    texts['mmis_' + col] = self._txt(v)
            if techs.get(rid):
                texts['techs'] = ((texts.get('techs') or '') + '\n' + '; '.join(techs[rid])).strip()
            if c.get('protocolNum') or c.get('protocolDate'):
                dt = d(c.get('protocolDate'))
                texts['protocol'] = ' '.join(x for x in (f"протокол № {c['protocolNum']}" if c.get('protocolNum') else '',
                                                         f'от {dt:%d.%m.%Y}' if dt else '') if x)
            if c.get('metodProtocolNum') or c.get('metodProtocolDate'):
                dt = d(c.get('metodProtocolDate'))
                texts['m_protocol'] = ' '.join(x for x in (f"протокол № {c['metodProtocolNum']}" if c.get('metodProtocolNum') else '',
                                                           f'от {dt:%d.%m.%Y}' if dt else '') if x)
            structure, work_ids = [], []
            for p in sorted(parts.get(rid, []), key=lambda p: (p.get('rowNum') or 0, p['partId'])):
                topics, index = [], {}
                for w in sorted(works.get(p['partId'], []), key=lambda w: (w.get('rowNum') or 0, w['workId'])):
                    work_ids.append(w['workId'])
                    kind = self.RPD_KIND.get(w.get('rupWorkTypeId')) or self.RPD_KIND_OWN.get(w.get('workTypeId'))
                    name = self._txt(w.get('name')) or 'Тема'
                    sem = ival(w.get('semester')) or None
                    k = (' '.join(name.lower().split()), sem)
                    tp = index.get(k)
                    if tp is None:
                        tp = index[k] = {'name': name, 'sem': sem, 'h': {}, 'note': ''}
                        topics.append(tp)
                    h = fval(w.get('hours')) or 0
                    if kind and h:
                        tp['h'][kind] = round(tp['h'].get(kind, 0) + h, 2)
                    note = self._txt(w.get('comment'))
                    if note and note not in tp['note']:
                        tp['note'] = (tp['note'] + '\n' + note).strip()
                structure.append({'name': self._txt(p.get('name')) or f'Раздел {len(structure) + 1}', 'topics': topics})
            lit, seen = {'main': [], 'extra': [], 'method': []}, set()
            for wid in work_ids:
                for lt, lid in lit_by_work.get(wid, []):
                    if (lt, lid) in seen or lid not in books:
                        continue
                    seen.add((lt, lid))
                    b = self._book(books[lid])
                    if b:
                        lit[{1: 'main', 2: 'extra', 3: 'method'}.get(lt, 'extra')].append(b)
            rids = list(dict.fromkeys(res_by_rpd.get(rid, []) + [x for wid in work_ids for x in res_by_work.get(wid, [])]))
            res = {'internet': [{'text': self._txt(resources[x].get('description')) or '', 'url': (resources[x].get('link') or '').strip()}
                                for x in rids if x in resources],
                   'software': [{'text': (it[x].get('name') or '').strip(), 'url': ''} for x in dict.fromkeys(it_by.get(rid, [])) if x in it],
                   'infosys': [{'text': (is_[x].get('name') or '').strip(), 'url': (is_[x].get('link') or '').strip()}
                               for x in dict.fromkeys(is_by.get(rid, [])) if x in is_],
                   'rooms': [{'room': (m.get('audNum') or '').strip(), 'text': self._txt(m.get('equipment') or m.get('description')) or ''}
                             for m in mtod.get(t['titleId'], [])]}
            authors = '; '.join(', '.join(x for x in ((o.get('FIO') or '').strip(), (o.get('position') or '').strip(),
                                                      (o.get('rank') or '').strip()) if x)
                                for o in off.get(rid, []) if (o.get('FIO') or '').strip()) or self._txt(t.get('authors'))
            row = pr_have.get(str(t.get('rupRowID')))
            if row is None:
                self.warn['РПД без строки учебного плана (перенесите планы)'][(t.get('rupDiscName') or '')[:50]] += 1
            if any(texts.get(k) for k in ('gia_program', 'gia_vkr_req', 'gia_control', 'gia_defense')):
                kind = 'gia'
            elif t.get('practiceTypeId') or t.get('practiceReportForms') or t.get('practiceMethod') or ival(t.get('practiceKind')) in (1, 2):
                kind = 'practice'
            else:
                kind = 'disc'
            practice = {'type': ents.get(t.get('practiceTypeId')) or (t.get('practiceType') or '').strip(),
                        'report': (t.get('practiceReportForms') or '').strip(),
                        'method': {1: 'стационарная', 2: 'выездная', 3: 'стационарная и выездная'}.get(ival(t.get('practiceMethod')), '')}
            st = ival(t.get('state'))
            o = self.upsert('rpd', t['titleId'], Rpd, have,
                            plan_row_id=row.id if row else None, plan_id=row.plan_id if row else None,
                            department_id=row.department_id if row else None,
                            title=((t.get('showDiscName') or t.get('rupDiscName') or (row.title if row else '') or 'РПД').strip())[:300],
                            code=(row.code if row else None), kind=kind, academic_year=(t.get('rupAccYear') or '').strip()[:10] or None,
                            year_title=ival(t.get('yearTitle')), status=self.RPD_STATE.get(st, 'draft'), archived=bool(t.get('hide')),
                            mmis_state=st, authors=authors, head_of_dep=(self._txt(t.get('headOfDep')) or '')[:200] or None,
                            gos_name=self._txt(t.get('gosName')),
                            texts=_j.dumps(texts, ensure_ascii=False), structure=_j.dumps(structure, ensure_ascii=False),
                            lit=_j.dumps(lit, ensure_ascii=False), res=_j.dumps(res, ensure_ascii=False),
                            comps=_j.dumps(comps_for(t.get('rupRowID')), ensure_ascii=False),
                            related=_j.dumps(rel.get(t['titleId'], {'prev': [], 'next': []}), ensure_ascii=False),
                            practice=_j.dumps(practice, ensure_ascii=False),
                            updated_at=dtv(t.get('modifiedOn')) or datetime.now())
            if obj is None:
                created.append((o, st))
        self.flush()
        for o, st in created:
            self.db.session.add(RpdLog(rpd_id=o.id, action='import', status_to=o.status,
                                       comment=f'Перенесено из ММИС (состояние {st if st is not None else "не задано"})'))
        # файлы
        files = {r['fileId']: r for r in self.ex.rows('rpd_files') if not r.get('IsFolder')}
        rpd_of = {t['rpdId']: str(t['titleId']) for t in T}
        have_f = self.existing('rpd_file', RpdFile)
        for r in self.ex.rows('rpd_file_data'):
            f = files.get(r.get('fileId'))
            data = r.get('fileContent') or ''
            if not f or not str(data).startswith('base64:'):
                continue
            o = have.get(rpd_of.get(f.get('rpdId')))
            if o is None or str(r['fileId']) in have_f:
                continue
            import base64, secrets
            raw = base64.b64decode(data[7:])
            stored = secrets.token_hex(16)
            if getattr(self, 'apply', False):
                path = os.path.join(R.files_dir(), stored)
                with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'wb') as fh:
                    fh.write(raw)
            self.upsert('rpd_file', r['fileId'], RpdFile, have_f, rpd_id=o.id, stored=stored, size=len(raw),
                        name=((f.get('fileName') or f.get('name') or 'файл').strip())[:255])
        self.flush()

    # учётные записи (3.4.2)
    TRANSLIT = dict(zip('абвгдеёжзийклмнопрстуфхцчшщъыьэюя',
                        ['a', 'b', 'v', 'g', 'd', 'e', 'e', 'zh', 'z', 'i', 'y', 'k', 'l', 'm', 'n', 'o', 'p', 'r', 's',
                         't', 'u', 'f', 'h', 'ts', 'ch', 'sh', 'sch', '', 'y', '', 'e', 'yu', 'ya']))

    def _login_from_name(self, name):
        t = re.findall(r'[а-яёa-z\-]+', name.lower())
        if not t:
            return 'user'
        base = ''.join(self.TRANSLIT.get(ch, ch) for ch in t[0])
        ini = ''.join(''.join(self.TRANSLIT.get(ch, ch) for ch in w[0]) for w in t[1:3])
        return re.sub(r'[^a-z0-9_.-]', '', f'{base}.{ini}' if ini else base) or 'user'

    @staticmethod
    def _password():
        import secrets
        alphabet = 'abcdefghjkmnpqrstuvwxyzABCDEFGHJKMNPQRSTUVWXYZ23456789'
        return ''.join(secrets.choice(alphabet) for _ in range(10))

    # 3.5.0: роли — по правам ММИС, как сверяли на реальном вузе. Права выдаются учётным записям, у человека их
    # бывает несколько (личная, общая, «компьютерная») — смотрим только записи, под которыми входили за 1,5 года.
    DEAN_RIGHTS = {'деканат-квоты', 'деканат-оплата', 'приказы-управление', 'приказы-согласование'}
    METHOD_RIGHTS = {'администратор-нагрузка', 'администратор-планы', 'администратор-безопасность',
                     'нагрузка-просмотрвсехкафедр'}
    MACHINE_LOGIN = re.compile(r'^(\d|acer|accord|asus|lenovo|hp-|dell|pc-|comp|noutb|notebook|uchebn|priem|test|add|'
                               r'admin\d*$|administrator|администратор|гость|guest|пользователь$|user\d*$|std\d*$|oivt\d*$|diplom)', re.I)
    MACHINE_FIO = re.compile(r'рабочее место|преподаватель\s*(№|кафедры)|программист|^админ|dr web|\\|^\W*$|^[a-z0-9 _\-.]+$', re.I)
    RECENT_DAYS = 548

    def accounts(self):
        """Учётные записи: одна на человека — каждому преподавателю и сотрудникам ММИС с понятной ролью.
        Логин — тот, под которым человек входил в ММИС последним (без домена), иначе из ФИО латиницей.
        Компьютерные и служебные записи ММИС пропускаются. Пароль — стартовый, со сменой при первом входе.
        Уже созданным учётным записям логин, роль и пароль не меняются. Администраторов не создаём."""
        from datetime import timedelta
        from models import User, Role
        try:
            User.must_change_password
        except AttributeError:
            self.stats['user']['пропущено: нужна версия 3.4.2'] += 1
            return
        roles = {r.name: r for r in Role.query.all()}
        have = self.existing('user', User)
        taken = {u.username.lower() for u in User.query.all()}
        emails = {(u.email or '').lower() for u in User.query.all() if u.email}
        right_name = {r['Код']: (r.get('Имя') or '').strip().lower() for r in self.ex.rows('roles')}
        rights = defaultdict(lambda: defaultdict(set))           # пользователь → право → объекты
        for r in self.ex.rows('user_roles'):
            rights[r.get('КодПользователя')][right_name.get(r.get('КодРоли'), '')].add(r.get('КодОбъекта'))
        recent_from = date.today() - timedelta(days=self.RECENT_DAYS)
        self.new_accounts = []

        def machine(mu):
            login = (mu.get('Логин') or '').split('\\')[-1].strip()
            fio = (mu.get('ФИО') or '').strip()
            return not fio or bool(self.MACHINE_FIO.search(fio)) or (bool(self.MACHINE_LOGIN.match(login)) and not fio_key(fio))

        people = {}                                               # ключ ФИО → человек
        def person(key, fio):
            pr = people.get(key)
            if pr is None:
                pr = people[key] = {'fio': fio, 'teachers': [], 'accounts': []}
            if len(fio or '') > len(pr['fio'] or ''):
                pr['fio'] = fio
            return pr
        for r in self.ex.rows('teachers'):
            tid = self.oid('teacher', r['Код'])
            if not tid:
                continue
            name = (r.get('ФИО') or ' '.join(x for x in (r.get('Фамилия'), r.get('Имя'), r.get('Отчество')) if x)).strip()
            k = fio_key(name) or ('t', r['Код'])
            pr = person(k, name)
            pr['teachers'].append((r['Код'], tid, r.get('КодПользователя'), r.get('EMail')))
        mmis_users = {}
        for mu in self.ex.rows('users'):
            if mu.get('Удален') or mu.get('Заблокирован') or not mu.get('Логин'):
                continue
            mmis_users[mu['ID']] = mu
            if machine(mu):
                self.stats['user']['пропущено: служебная или компьютерная запись ММИС'] += 1
                continue
            k = fio_key(mu.get('ФИО'))
            if not k:
                continue
            person(k, (mu.get('ФИО') or '').strip())['accounts'].append(mu)
        for pr in people.values():                                # учётная запись, указанная в карточке преподавателя
            for _, _, uid, _ in pr['teachers']:
                mu = mmis_users.get(uid)
                if mu and mu not in pr['accounts'] and not machine(mu):
                    pr['accounts'].append(mu)

        def role_for(pr):
            own = [mu for mu in pr['accounts'] if not self.MACHINE_LOGIN.match((mu.get('Логин') or '').split('\\')[-1])]
            accs = own or pr['accounts']                      # права «компьютерных» записей не в счёт, если есть личные
            recent = [mu for mu in accs if (d(mu.get('ДатаПослВхода')) or date.min) >= recent_from]
            got = defaultdict(set)
            for mu in recent:
                for k, objs in rights.get(mu['ID'], {}).items():
                    got[k] |= objs
            if 'диспетчер' in got:
                return 'dispatcher'
            if self.DEAN_RIGHTS & set(got):
                return 'dean'
            if self.METHOD_RIGHTS & set(got):
                return 'methodist'
            heads = {o for o in got.get('заведующий кафедрой', ()) if o}
            if heads and len(heads) <= 2:
                return 'department_head'
            if pr['teachers'] or 'преподаватели' in got:
                return 'teacher'
            return None

        def staff_branch(pr):
            """Филиал сотрудника базы с филиалами: если все его факультеты в одном филиале."""
            if not self.fac_branch:
                return None
            objs = set()
            for mu in pr['accounts']:
                for k, o in rights.get(mu['ID'], {}).items():
                    if k in self.DEAN_RIGHTS or k in self.METHOD_RIGHTS or k == 'диспетчер':
                        objs |= {x for x in o if x}
            bs = {self.fac_branch.get(str(x), 'нет') for x in objs}
            return next(iter(bs)) if len(bs) == 1 and next(iter(bs)) not in ('нет', None) else None

        def pick_login(pr):
            accs = sorted(pr['accounts'], key=lambda mu: (not self.MACHINE_LOGIN.match((mu.get('Логин') or '').split('\\')[-1]),
                                                          str(mu.get('ДатаПослВхода') or '')), reverse=True)
            return (accs[0].get('Логин') if accs else None), accs

        for pr in people.values():
            srcs = [f"t{c}" for c, *_ in pr['teachers']] + [f"u{mu['ID']}" for mu in pr['accounts']]
            obj = next((have[x] for x in srcs if x in have), None)
            tid = pr['teachers'][0][1] if pr['teachers'] else None
            if obj is not None:                                   # уже есть — роль, логин и пароль не трогаем
                obj.full_name = pr['fio'] if len(pr['fio'] or '') > len(obj.full_name or '') else obj.full_name
                if tid and not obj.teacher_id:
                    obj.teacher_id = tid
                self.stats['user']['обновлено'] += 1
                continue
            role = role_for(pr)
            if not role:
                if pr['accounts']:
                    self.stats['user']['пропущено: роль в ММИС не распознана'] += 1
                    self.warn['сотрудник ММИС без понятной роли — создайте вручную'][pr['fio'][:60]] += 1
                continue
            login, accs = pick_login(pr)
            base = (login or self._login_from_name(pr['fio'])).split('\\')[-1].strip().lower()[:40] or 'user'
            username, n = base, 1
            while username in taken:
                n += 1
                username = f'{base}{n}'
            taken.add(username)
            email = next((x for x in [mu.get('Email') for mu in accs] + [t[3] for t in pr['teachers']] if x), None)
            email = (email or '').strip().lower() or None
            if email and email in emails:
                email = None
            if email:
                emails.add(email)
            pwd = self._password()
            u = User(username=username, full_name=pr['fio'], email=email, role=role,
                     role_id=roles[role].id if role in roles else None, teacher_id=tid, is_active=True,
                     must_change_password=True)
            if role != 'teacher' and hasattr(User, 'branch_id'):     # 3.7.16: сотрудник филиала
                u.branch_id = self.target or staff_branch(pr)
            u.set_password(pwd)
            self.db.session.add(u)
            src = srcs[0]
            self.pending.append(('user', src, u))
            have[src] = u
            self.new_accounts.append((pr['fio'], username, pwd, role))
            self.stats['user'][f'создано: {role}'] += 1
            if len(pr['accounts']) > 1:
                self.stats['user']['несколько записей ММИС сведены в одну'] += 1
        self.flush()

    def institution(self):
        from models import SystemSetting
        s = SystemSetting.query.filter_by(key='institution_type').first()
        if not s:
            s = SystemSetting(key='institution_type', value='vuz', category='general')
            self.db.session.add(s)
        if s.value != 'vuz':
            s.value = 'vuz'
            self.stats['setting']['тип учреждения → вуз'] += 1

    def run(self):
        steps = [('Тип учреждения', self.institution), ('Филиалы', self.branches), ('Факультеты', self.faculties),
                 ('Кафедры', self.departments),
                 ('Преподаватели', self.teachers), ('Дисциплины', self.subjects), ('Аудитории', self.rooms),
                 ('Виды занятий', self.class_types), ('Время пар', self.lesson_times), ('Праздники', self.holidays),
                 ('Группы', self.groups), ('Студенты', self.students), ('Движение студентов', self.movements),
                 ('Нагрузка (текущий год)', self.workload), ('Нагрузка ММИС (все годы)', self.load_rows),
                 ('Расписание (текущий год)', self.timetable),
                 ('Ведомости', self.sheets), ('Оценки', self.grades), ('Учебные планы', self.plans), ('РПД', self.rpd),
                 ('Учётные записи', self.accounts)]
        if self.target:                                  # учебные планы и РПД общие — из выгрузки головной организации
            self.skip |= {'plans', 'rpd'}
        for title, fn in steps:
            if fn.__name__ in self.skip or (self.only and fn.__name__ not in self.only | {'subjects', 'institution', 'branches'}):
                self.log(f'  {title:<26} пропущено (--skip)')
                continue
            t0 = time.time()
            fn()
            self.log(f'  {title:<26} {time.time() - t0:5.1f} с')


def report(imp, label):
    names = {'branch': 'Филиалы', 'faculty': 'Факультеты', 'department': 'Кафедры', 'teacher': 'Преподаватели', 'subject': 'Дисциплины',
             'room': 'Аудитории', 'lesson_time': 'Время пар', 'holiday': 'Праздники', 'group': 'Группы',
             'student': 'Студенты', 'movement': 'Движение студентов', 'workload': 'Нагрузка (для журнала и КТП)',
             'load': 'Нагрузка (все годы)', 'timetable': 'Расписание',
             'sheet': 'Ведомости', 'grade': 'Оценки', 'grade_attempt': 'Попытки сдачи (пересдачи)', 'user': 'Учётные записи',
             'plan': 'Учебные планы', 'plan_row': 'Строки учебных планов', 'rpd': 'РПД', 'rpd_file': 'Файлы РПД',
             'setting': 'Настройки'}
    print(f'\n══ {label}')
    for k, title in names.items():
        c = imp.stats.get(k)
        if c:
            print(f'  {title:<28} ' + ', '.join(f'{n}: {v}' for n, v in c.items()))
    for w, c in imp.warn.items():
        print(f'  ⚠ {w}: {sum(c.values())} раз, чаще всего: ' + '; '.join(f'«{t}» ×{n}' for t, n in c.most_common(8)))
    print('  Не переносится: пароли ММИС (их нельзя прочитать — выдаются стартовые), расписание прошлых лет.')
    if not getattr(imp, 'tt_overwrite', False):
        print('  Расписание: занятия, изменённые или удалённые в системе, не перезаписываются и не возвращаются.')
    if not getattr(imp, 'sheets_overwrite', False):
        print('  Ведомости: заполненные, отправленные или подписанные в системе не перезаписываются — ни оценки, ни статус.')


def main():
    ap = argparse.ArgumentParser(description='Перенос данных из ММИС')
    ap.add_argument('zip')
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--scope', choices=('all', 'current'), default='all')
    ap.add_argument('--skip', default='', help='шаги через запятую, например: accounts')
    ap.add_argument('--only', default='', help='только эти шаги через запятую, например: plans или rpd')
    ap.add_argument('--sheets-overwrite', action='store_true',
                    help='ведомости: перезаписать оценки и статусы, выставленные в системе, данными ММИС')
    ap.add_argument('--branch', type=int, default=0,
                    help='выгрузка из отдельной базы ММИС филиала: id филиала у нас (раздел «Филиалы»)')
    ap.add_argument('--timetable-overwrite', action='store_true',
                    help='расписание: перезаписать правки диспетчера и вернуть удалённые в системе занятия')
    a = ap.parse_args()
    load_env()
    ex = Export(a.zip)
    m = ex.manifest
    print(f"Выгрузка: {m.get('database', '?')} от {m.get('created', '?')}, таблиц {len(m.get('counts', {}))}"
          + (f", с ошибками: {', '.join(m['errors'])}" if m.get('errors') else ''))
    live = live_db_path()
    if not os.path.exists(live):
        print(f'СТОП: нет рабочей базы {live}'); return 1
    if a.apply:
        bdir = os.path.join(os.path.dirname(live), 'backups'); os.makedirs(bdir, exist_ok=True)
        bk = os.path.join(bdir, f'school_pre_mmis_{time.strftime("%Y%m%d_%H%M%S")}.db')
        sqlite_copy(live, bk); os.chmod(bk, 0o600)
        print(f'Копия рабочей базы перед переносом: {bk}')
        target = live
    else:
        target = os.path.join(os.path.dirname(live), '.mmis_dry.db')
        for p in (target, target + '-journal', target + '-wal', target + '-shm'):
            if os.path.exists(p):
                os.unlink(p)
        sqlite_copy(live, target)
        os.environ['DATABASE_URL'] = 'sqlite:///' + target
    os.chdir(ROOT); sys.path.insert(0, ROOT)
    import logging
    logging.disable(logging.WARNING)
    from app import create_app
    from extensions import db
    app = create_app()
    rc = 0
    with app.app_context():
        assert str(db.engine.url).endswith(os.path.basename(target)), db.engine.url
        exec(compile(open(os.path.join(ROOT, 'migrations', 'add_archive_movements.py'), encoding='utf-8').read(),
                     'add_archive_movements.py', 'exec'), {'__name__': '__main__'})
        _m = os.path.join(ROOT, 'migrations', 'add_sheet_details.py')        # 3.4.3
        if os.path.exists(_m):
            exec(compile(open(_m, encoding='utf-8').read(), 'add_sheet_details.py', 'exec'), {'__name__': '__main__'})
        try:                                         # история изменений оценок не нужна для переноса
            from sqlalchemy import event
            import utils.mark_history as MH
            if event.contains(db.session, 'before_flush', MH._before_flush):
                event.remove(db.session, 'before_flush', MH._before_flush)
        except Exception:
            pass
        if a.branch:
            from models import Branch
            br = db.session.get(Branch, a.branch)
            if br is None:
                print(f'СТОП: филиала #{a.branch} нет — создайте его в разделе «Филиалы»'); return 1
            print(f'Перенос в филиал: {br.name} (учебные планы и РПД общие — не переносятся из базы филиала)')
        imp = Importer(ex, a.scope, branch=a.branch or None)
        imp.skip = {x.strip() for x in a.skip.split(',') if x.strip()}
        imp.only = {x.strip() for x in a.only.split(',') if x.strip()}
        if 'timetable' in imp.only:                  # расписанию нужны справочники: преподаватели, аудитории, виды и время пар
            imp.only |= {'teachers', 'rooms', 'class_types', 'lesson_times'}
        imp.tt_overwrite = a.timetable_overwrite
        imp.sheets_overwrite = a.sheets_overwrite
        imp.apply = a.apply
        t0 = time.time()
        try:
            imp.run()
            db.session.commit()
            accs = getattr(imp, 'new_accounts', [])
            if accs and a.apply:
                path = os.path.join(os.path.dirname(live), f'mmis_accounts_{time.strftime("%Y%m%d_%H%M%S")}.csv')
                import csv
                with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w', encoding='utf-8-sig', newline='') as fh:
                    w = csv.writer(fh, delimiter=';')
                    w.writerow(['ФИО', 'Логин', 'Стартовый пароль', 'Роль'])
                    w.writerows(sorted(accs))
                print(f'Новые учётные записи ({len(accs)}) с логинами и стартовыми паролями: {path}')
        except Exception:
            db.session.rollback()
            import traceback
            traceback.print_exc()
            print('СТОП: перенос прерван, изменения в базе отменены')
            rc = 1
        report(imp, ('ПЕРЕНОС ВЫПОЛНЕН' if a.apply else 'ПРОБНЫЙ ПРОГОН (рабочая база не изменена)')
               + f' — scope={a.scope}, {time.time() - t0:.0f} с')
        db.session.remove(); db.engine.dispose()
    if not a.apply:
        for p in (target, target + '-journal', target + '-wal', target + '-shm'):
            if os.path.exists(p):
                os.unlink(p)
    return rc


if __name__ == '__main__':
    sys.exit(main())
