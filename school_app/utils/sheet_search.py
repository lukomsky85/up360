"""Поиск по ведомостям (3.4.5): строка поиска и фильтры, постранично.

Строка поиска ищет каждое слово в названии ведомости, группе, дисциплине, преподавателе и ФИО студентов
ведомости — без учёта регистра, буква «ё» равна «е». Например: «ЭС-322 сварщ», «Руди 2024», «Иванов экзамен».
Сравнение делается в Python: SQLite не умеет без учёта регистра сравнивать кириллицу.
"""
from math import ceil

PER_PAGE = 50
STATUS = {'draft': 'Черновик', 'pending': 'На подписи', 'submitted': 'На подписи', 'signed': 'Подписана', 'archived': 'В архиве'}


def norm(s):
    return (s or '').casefold().replace('ё', 'е')


def _opts(base):
    from extensions import db
    from models import GradeSheet
    ids = base.with_entities(GradeSheet.id).subquery()
    def col(c):
        return [v for (v,) in db.session.query(c).filter(GradeSheet.id.in_(db.session.query(ids))).distinct() if v]
    years = sorted(col(GradeSheet.academic_year), reverse=True)
    sems = sorted(col(GradeSheet.semester), key=lambda s: (0, int(s)) if str(s).isdigit() else (1, str(s)))
    return {'years': years, 'semesters': sems, 'types': sorted(col(GradeSheet.exam_type)),
            'statuses': [(k, v) for k, v in STATUS.items() if k != 'submitted']}


def search(base, args, per_page=PER_PAGE):
    """base — запрос GradeSheet с ограничением прав (все / кафедра / свои). args — request.args."""
    from extensions import db
    from models import Grade, GradeSheet, Student, StudentGroup, Subject, Teacher
    f = {k: (args.get(k) or '').strip() for k in ('q', 'year', 'semester', 'type', 'status')}
    f['group_id'] = args.get('group_id', type=int)
    f['teacher_id'] = args.get('teacher_id', type=int)
    page = max(1, args.get('page', 1, type=int) or 1)
    total_all = base.count()
    qy = base
    if f['year']:
        qy = qy.filter(GradeSheet.academic_year == f['year'])
    if f['semester']:
        qy = qy.filter(GradeSheet.semester == f['semester'])
    if f['type']:
        qy = qy.filter(GradeSheet.exam_type == f['type'])
    if f['status']:
        qy = qy.filter(GradeSheet.status.in_(['pending', 'submitted'] if f['status'] == 'pending' else [f['status']]))
    if f['group_id']:
        qy = qy.filter(GradeSheet.group_id == f['group_id'])
    if f['teacher_id']:
        qy = qy.filter(GradeSheet.teacher_id == f['teacher_id'])
    rows = (qy.outerjoin(StudentGroup, StudentGroup.id == GradeSheet.group_id)
              .outerjoin(Subject, Subject.id == GradeSheet.subject_id)
              .outerjoin(Teacher, Teacher.id == GradeSheet.teacher_id)
              .with_entities(GradeSheet.id, GradeSheet.name, StudentGroup.name, Subject.title, Teacher.name,
                             GradeSheet.academic_year, GradeSheet.semester, GradeSheet.created_at).all())
    words = [norm(w) for w in f['q'].split() if w.strip()]
    hits = {}                                            # id ведомости → найденный студент
    if words:
        studs = {}
        for sid, name in db.session.query(Student.id, Student.full_name).all():
            n = norm(name)
            if any(w in n for w in words):
                studs[sid] = (n, name)
        by_sheet = {}
        if studs:
            ids = list(studs)
            for i in range(0, len(ids), 900):
                for gs_id, st_id in (db.session.query(Grade.grade_sheet_id, Grade.student_id)
                                     .filter(Grade.student_id.in_(ids[i:i + 900]), Grade.grade_sheet_id.isnot(None))):
                    by_sheet.setdefault(gs_id, []).append(studs[st_id])
        out = []
        for r in rows:
            text = norm(' '.join(str(x) for x in r[1:7] if x))
            st = by_sheet.get(r[0], [])
            ok = True
            found = None
            for w in words:
                if w in text:
                    continue
                m = next((s for s in st if w in s[0]), None)
                if m is None:
                    ok = False
                    break
                found = m[1]
            if ok:
                out.append(r)
                if found:
                    hits[r[0]] = found
        rows = out
    rows.sort(key=lambda r: (r[5] or '', str(r[7] or ''), r[0]), reverse=True)
    total = len(rows)
    pages = max(1, ceil(total / per_page))
    page = min(page, pages)
    ids = [r[0] for r in rows[(page - 1) * per_page: page * per_page]]
    objs = {g.id: g for g in GradeSheet.query.filter(GradeSheet.id.in_(ids or [-1])).all()}
    items = [objs[i] for i in ids if i in objs]
    for g in items:
        g.found_student = hits.get(g.id)
    active = any(f[k] for k in ('q', 'year', 'semester', 'type', 'status', 'group_id', 'teacher_id'))
    return {'items': items, 'total': total, 'total_all': total_all, 'page': page, 'pages': pages, 'f': f,
            'active': active, 'opts': _opts(base), 'status_label': STATUS}


def page_url(endpoint, f, page, **extra):
    from flask import url_for
    params = {k: v for k, v in f.items() if v}
    params.update(extra)
    params['page'] = page
    return url_for(endpoint, **params)
