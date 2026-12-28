"""Список учебных групп (3.4.6): поиск, фильтры, разделы по факультетам, пустые группы отдельно.

Студенты считаются только обучающиеся (без отчисленных и выпускников). Группы без обучающихся —
это обычно записи будущих учебных лет из ММИС и служебные группы — по умолчанию свёрнуты.
"""
import re
from collections import OrderedDict

FORMS = (('заоч', 'заочная'), ('о-з', 'очно-заочная'), ('очно-заоч', 'очно-заочная'))


def norm(s):
    return (s or '').casefold().replace('ё', 'е')


def clean_specialty(s):
    """«09.03.02 09.03.02 ИТ» → «09.03.02 ИТ»: убираем повтор кода, как он пришёл из ММИС."""
    words, out = (s or '').split(), []
    for w in words:
        if w not in out:
            out.append(w)
    return ' '.join(out)


def year_label(g):
    m = re.search(r'·\s*(\d{2}/\d{2})$', g.name or '')
    return m.group(1) if m else ''


def build(args):
    from extensions import db
    from models import Student, StudentGroup
    from sqlalchemy import func
    f = {'q': (args.get('q') or '').strip(), 'faculty_id': args.get('faculty_id', type=int),
         'course': args.get('course', type=int), 'no_curator': args.get('no_curator') == '1',
         'empty': args.get('empty') == '1'}
    archive = args.get('archive') == '1'
    base = StudentGroup.query.filter(StudentGroup.is_archived == True) if archive else StudentGroup.active()  # noqa: E712
    groups = base.all()
    counts = dict(db.session.query(Student.group_id, func.count(Student.id))
                  .filter(db.or_(Student.status == 'active', Student.status.is_(None)))
                  .group_by(Student.group_id).all())
    archived_count = StudentGroup.query.filter(StudentGroup.is_archived == True).count()  # noqa: E712
    all_active = StudentGroup.active().all() if archive else groups
    no_curator_count = sum(1 for g in all_active if not g.curator_id and counts.get(g.id))

    words = [norm(w) for w in f['q'].split()]
    rows = []
    for g in groups:
        if f['faculty_id'] and g.faculty_id != f['faculty_id']:
            continue
        if f['course'] and g.year != f['course']:
            continue
        if f['no_curator'] and g.curator_id:
            continue
        text = norm(' '.join(x for x in (g.name, g.specialty, g.curator.name if g.curator else '',
                                         g.faculty.name if g.faculty else '') if x))
        if words and not all(w in text for w in words):
            continue
        rows.append({'g': g, 'students': counts.get(g.id, 0), 'specialty': clean_specialty(g.specialty),
                     'year_label': year_label(g)})
    if not archive and not f['empty'] and not words:
        empty = [r for r in rows if not r['students']]
        rows = [r for r in rows if r['students']]
    else:
        empty = []
    rows.sort(key=lambda r: (r['g'].faculty.name if r['g'].faculty else 'яяя', r['g'].year or 0, r['g'].name or ''))
    sections = OrderedDict()
    for r in rows:
        key = r['g'].faculty.name if r['g'].faculty else 'Без факультета'
        sections.setdefault(key, []).append(r)
    courses = sorted({g.year for g in groups if g.year})
    fac_ids = {g.faculty_id for g in groups if g.faculty_id}
    return {'sections': sections, 'shown': len(rows), 'empty_count': len(empty), 'total': len(groups),
            'students': sum(r['students'] for r in rows), 'no_curator_count': no_curator_count,
            'archived_count': archived_count, 'archive': archive, 'f': f, 'courses': courses, 'fac_ids': fac_ids,
            'active': bool(words or f['faculty_id'] or f['course'] or f['no_curator'])}
