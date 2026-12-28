"""Объединение дисциплин-дублей «лек X», «пр X», «лаб X», «экз X»… в одну дисциплину «X» (3.7.9).

Так дисциплины приходили из ММИС до 3.4.10: у одной группы получалось несколько журналов по одной дисциплине.
Всё, что ссылается на дубль (расписание, журнал, пропуски, нагрузка, ведомости, оценки, КТП, учебные планы,
замены, шаблон расписания, история оценок), переносится на основную дисциплину. Вид занятия не теряется:
у занятий расписания без вида ставится вид из приставки (Лекция, Практическое занятие, …).

Если перенос дубля столкнулся бы с уже существующей записью (одно и то же занятие журнала, оценка или КТП
у основной дисциплины), этот дубль не трогается и попадает в отчёт — его объединяют вручную.

Запуск из папки инстанса:
    venv/bin/python deploy/merge_subjects.py            — пробный прогон на копии базы, отчёт
    venv/bin/python deploy/merge_subjects.py --apply    — объединение; перед ним копия базы в instance/backups
"""
import argparse
import os
import re
import sys
import time
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import import_mmis as IM  # noqa: E402  (load_env, live_db_path, sqlite_copy)

PREFIX = re.compile(r'^\s*(лек|лекц\w*|пр|практ|лаб|лабор\w*|сем|зач|зачёт|экз|конс|кср)\.?\s+(?=\S)', re.I)
CT_NAME = {'лек': 'Лекция', 'пр': 'Практическое занятие', 'лаб': 'Лабораторная работа', 'сем': 'Семинар',
           'конс': 'Консультация', 'экз': 'Экзамен', 'зач': 'Зачет'}
SLOT_KIND = {'лек': 'Лек', 'пр': 'Пр', 'лаб': 'Лаб', 'сем': 'Сем'}
REFS = [('workloads', 'subject_id'), ('academic_plan_rows', 'subject_id'), ('plan_subjects', 'subject_id'),
        ('grades', 'subject_id'), ('grade_sheets', 'subject_id'), ('timetable_entries', 'subject_id'),
        ('attendances', 'subject_id'), ('lesson_records', 'subject_id'), ('journal_marks', 'subject_id'),
        ('thematic_plans', 'subject_id'), ('substitutions', 'subject_id'), ('substitutions', 'new_subject_id'),
        ('load_rows', 'subject_id'), ('schedule_slots', 'subject_id'), ('mark_history', 'subject_id')]
# уникальные ключи с дисциплиной: (таблица, остальные поля ключа, что это для отчёта)
CLASH = [('lesson_records', ('group_id', 'lesson_date', 'lesson_number'), 'занятие журнала'),
         ('journal_marks', ('student_id', 'group_id', 'lesson_date', 'lesson_number'), 'оценка журнала'),
         ('thematic_plans', ('group_id', 'semester', 'academic_year'), 'КТП')]


def kind_of(title):
    m = PREFIX.match(title or '')
    if not m:
        return None, (title or '').strip()
    k = m.group(1).lower()
    k = 'лек' if k.startswith('лекц') else ('лаб' if k.startswith('лабор') else ('пр' if k.startswith('практ') else
                                                                                 ('зач' if k == 'зачёт' else k)))
    return k, (title or '')[m.end():].strip()


def plan(rows):
    """[(id, title, department_id)] → {основа: [дубли]} и переименования: дисциплины без «чистой» записи."""
    groups = defaultdict(list)
    for sid, title, dep in rows:
        k, clean = kind_of(title)
        groups[clean.casefold()].append((sid, title, dep, k, clean))
    merges, renames = {}, {}
    for key, items in groups.items():
        prefixed = [x for x in items if x[3]]
        if not prefixed:
            continue
        plain = sorted([x for x in items if not x[3]], key=lambda x: x[0])
        if plain:
            target = plain[0]
        else:                                    # чистой «X» нет — первая из дублей становится «X»
            target = sorted(prefixed, key=lambda x: x[0])[0]
            renames[target[0]] = target[4]
        merges[target[0]] = [x for x in items if x[0] != target[0] and x[3]]
    return merges, renames


def merge(X, tables, cols):
    """Объединение в открытой транзакции. X(sql, **параметры) → результат с .scalar() и .rowcount."""
    refs = [(t, c) for t, c in REFS if t in tables and c in cols[t]]
    ct = {n.casefold(): i for i, n in X('select id, name from class_types')}
    rows = list(X('select id, title, department_id from subjects'))
    merges, renames = plan(rows)
    title = {r[0]: r[1] for r in rows}
    st = defaultdict(int)
    skipped, examples = [], []

    def keep_kind(sid, k):
        """Вид занятия из приставки — занятиям расписания и шаблона, у которых вид не указан."""
        cname = CT_NAME.get(k)
        if cname and 'timetable_entries' in tables:
            cid = ct.get(cname.casefold())
            if cid is None:
                X('insert into class_types (name) values (:n)', n=cname)
                cid = X('select id from class_types where name = :n', n=cname).scalar()
                ct[cname.casefold()] = cid
                st['создан вид занятия'] += 1
            st['занятиям расписания поставлен вид'] += X(
                'update timetable_entries set class_type_id = :c where subject_id = :s and class_type_id is null',
                c=cid, s=sid).rowcount
        if SLOT_KIND.get(k) and 'schedule_slots' in tables:
            X("update schedule_slots set kind = :k where subject_id = :s and (kind is null or kind = '')", k=SLOT_KIND[k], s=sid)

    for tid, new in renames.items():
        keep_kind(tid, kind_of(title[tid])[0])
        X('update subjects set title = :t where id = :i', t=new, i=tid)
        st['переименовано в название без приставки'] += 1
    for tid, dups in merges.items():
        for sid, ttl, dep, k, clean in dups:
            clash = None
            for t, key, what in CLASH:
                if t not in tables:
                    continue
                on = ' and '.join(f'a.{f} is b.{f}' for f in key)
                n = X(f'select count(*) from {t} a join {t} b on {on} where a.subject_id = :s and b.subject_id = :t',
                      s=sid, t=tid).scalar()
                if n:
                    clash = f'{what}: {n}'
                    break
            if clash:
                skipped.append(f'«{ttl}» → «{renames.get(tid, title.get(tid))}» — совпадает {clash}')
                continue
            keep_kind(sid, k)
            for t, c in refs:
                n = X(f'update {t} set {c} = :t where {c} = :s', t=tid, s=sid).rowcount
                if n:
                    st[f'ссылок перенесено: {t}'] += n
            if dep:
                X('update subjects set department_id = :d where id = :t and department_id is null', d=dep, t=tid)
            X('delete from subjects where id = :s', s=sid)
            st['дублей объединено'] += 1
            if len(examples) < 12:
                examples.append(f'«{ttl}» → «{renames.get(tid, title.get(tid))}»')
    left = sum(1 for (t,) in X('select title from subjects') if PREFIX.match(t or ''))
    return {'rows': len(rows), 'targets': len(merges), 'st': dict(st), 'skipped': skipped, 'examples': examples, 'left': left}


def report(r, applied):
    print(f"\n══ {'ОБЪЕДИНЕНИЕ ВЫПОЛНЕНО' if applied else 'ПРОБНЫЙ ПРОГОН (рабочая база не изменена)'}")
    print(f"  Дисциплин было: {r['rows']}, основных для объединения: {r['targets']}")
    for k, v in r['st'].items():
        print(f'  {k}: {v}')
    print(f"  Осталось дисциплин с приставкой: {r['left']}")
    if r['examples']:
        print('  Например:')
        for e in r['examples']:
            print('   ', e)
    if r['skipped']:
        print(f"  ⚠ Не объединено (сделайте вручную): {len(r['skipped'])}")
        for x in r['skipped'][:30]:
            print('   ', x)


def main():
    ap = argparse.ArgumentParser(description='Объединение дисциплин «лек/пр/лаб X» в «X»')
    ap.add_argument('--apply', action='store_true')
    a = ap.parse_args()
    IM.load_env()
    live = IM.live_db_path()
    if not os.path.exists(live):
        print(f'СТОП: нет рабочей базы {live}'); return 1
    if a.apply:
        bdir = os.path.join(os.path.dirname(live), 'backups'); os.makedirs(bdir, exist_ok=True)
        bk = os.path.join(bdir, f'school_pre_merge_subjects_{time.strftime("%Y%m%d_%H%M%S")}.db')
        IM.sqlite_copy(live, bk); os.chmod(bk, 0o600)
        print(f'Копия рабочей базы перед объединением: {bk}')
        target_db = live
    else:
        target_db = os.path.join(os.path.dirname(live), '.merge_dry.db')
        for p in (target_db, target_db + '-journal', target_db + '-wal', target_db + '-shm'):
            if os.path.exists(p):
                os.unlink(p)
        IM.sqlite_copy(live, target_db)
        os.environ['DATABASE_URL'] = 'sqlite:///' + target_db
    os.chdir(ROOT); sys.path.insert(0, ROOT)
    import logging
    logging.disable(logging.WARNING)
    from app import create_app
    from extensions import db
    from sqlalchemy import inspect, text
    app = create_app()
    rc = 0
    with app.app_context():
        assert str(db.engine.url).endswith(os.path.basename(target_db)), db.engine.url
        X = lambda sql, **kw: db.session.execute(text(sql), kw)
        tables = set(inspect(db.engine).get_table_names())
        cols = {t: {c['name'] for c in inspect(db.engine).get_columns(t)} for t in tables}
        try:
            r = merge(X, tables, cols)
            db.session.commit()
        except Exception:
            db.session.rollback()
            import traceback
            traceback.print_exc()
            print('СТОП: объединение прервано, изменения в базе отменены')
            rc, r = 1, None
        if r:
            report(r, a.apply)
        db.session.remove(); db.engine.dispose()
    if not a.apply:
        for p in (target_db, target_db + '-journal', target_db + '-wal', target_db + '-shm'):
            if os.path.exists(p):
                os.unlink(p)
    return rc


if __name__ == '__main__':
    sys.exit(main())
