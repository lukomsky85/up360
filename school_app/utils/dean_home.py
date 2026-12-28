"""Главная зав. отделением / деканата (3.3.4): группы с итогами за 30 дней, что требует внимания.

Посещаемость считается честно: пропущенные пары без уважительной причины делятся на число
«студенто-пар» — проведённые в журнале занятия группы × активные студенты группы.
"""
from collections import defaultdict
from datetime import date, timedelta

DAYS = 30
RISK_ABSENT = 8          # пропусков без причины за 30 дней — студент в «внимании»


def groups_summary(today):
    """По каждой группе за 30 дней: студенты, проведено пар, посещаемость, пропуски, двойки, должники, куратор."""
    from models import Attendance, JournalMark, LessonRecord, Student, StudentGroup
    from utils.curator_digest import _debts
    d_from = today - timedelta(days=DAYS)
    groups = StudentGroup.active().order_by(StudentGroup.name).all()
    students = Student.query.filter((Student.status == 'active') | (Student.status.is_(None))).all()
    by_group = defaultdict(list)
    for s in students:
        by_group[s.group_id].append(s)
    lessons = defaultdict(int)
    for r in LessonRecord.query.filter(LessonRecord.lesson_date >= d_from, LessonRecord.lesson_date <= today).all():
        lessons[r.group_id] += 1
    absent, excused, per_student = defaultdict(int), defaultdict(int), defaultdict(int)
    for a in Attendance.query.filter(Attendance.lesson_date >= d_from, Attendance.lesson_date <= today,
                                     Attendance.status.in_(('absent', 'excused'))).all():
        if a.status == 'absent':
            absent[a.group_id] += 1
            per_student[a.student_id] += 1
        else:
            excused[a.group_id] += 1
    twos = defaultdict(int)
    for m in JournalMark.query.filter(JournalMark.lesson_date >= d_from, JournalMark.lesson_date <= today,
                                      JournalMark.value == '2').all():
        twos[m.group_id] += 1
    debts = _debts([s.id for s in students])
    out = []
    for g in groups:
        st = by_group.get(g.id, [])
        slots = lessons[g.id] * len(st)
        pct = round((1 - (absent[g.id] + excused[g.id]) / slots) * 100) if slots else None
        out.append({'group': g, 'students': len(st), 'lessons': lessons[g.id], 'attendance': max(0, pct) if pct is not None else None,
                    'absent': absent[g.id], 'excused': excused[g.id], 'twos': twos[g.id],
                    'debtors': sum(1 for s in st if debts.get(s.id)), 'curator': g.curator})
    names = {s.id: s for s in students}
    risky = sorted(((names[sid], n) for sid, n in per_student.items() if sid in names), key=lambda x: -x[1])
    total_slots = sum(lessons[g.id] * len(by_group.get(g.id, [])) for g in groups)
    total_missed = sum(absent.values()) + sum(excused.values())
    return {'groups': out, 'top_absent': risky[:6], 'risky': [x for x in risky if x[1] >= RISK_ABSENT],
            'attendance': max(0, round((1 - total_missed / total_slots) * 100)) if total_slots else None,
            'absent': sum(absent.values()), 'excused': sum(excused.values()),
            'debtors': sum(1 for s in students if debts.get(s.id)), 'students': len(students)}


def todo(summary):
    from flask import url_for
    from models import GradeSheet, Order
    items = []
    n = GradeSheet.query.filter(GradeSheet.status.in_(('pending', 'submitted'))).count()     # 3.7.32: раньше считались черновики
    if n:
        items.append({'tone': 'warn', 'count': n, 'text': 'ведомостей ждут подписи', 'href': url_for('dean.pending_gradesheets')})
    try:
        from datetime import date as _date
        from utils.sheet_archive import current_year
        late = GradeSheet.query.filter(GradeSheet.status == 'draft', GradeSheet.academic_year == current_year(),
                                       GradeSheet.exam_date.isnot(None), GradeSheet.exam_date < _date.today()).count()
        if late:
            items.append({'tone': 'info', 'count': late, 'text': 'ведомостей: экзамен прошёл, а ведомость не сдана',
                          'href': url_for('dean.gradesheets', status='draft', year=current_year())})
    except Exception:
        pass
    n = Order.query.filter_by(status='draft').count()
    if n:
        items.append({'tone': 'info', 'count': n, 'text': 'приказов в черновике — не подписаны', 'href': url_for('dean.orders')})
    if summary:
        free = [x['group'].name for x in summary['groups'] if not x['curator']]
        if free:
            items.append({'tone': 'info', 'count': len(free), 'text': 'групп без куратора — сводка никому не приходит',
                          'sub': ', '.join(free[:5]) + ('…' if len(free) > 5 else ''),
                          'href': url_for('dean.groups', no_curator=1)})
        if summary['risky']:
            items.append({'tone': 'bad', 'count': len(summary['risky']),
                          'text': f'студентов пропустили {RISK_ABSENT}+ пар без причины за {DAYS} дней',
                          'sub': ', '.join(s.full_name for s, _ in summary['risky'][:3]) + ('…' if len(summary['risky']) > 3 else ''),
                          'href': url_for('attendance.alerts')})
        if summary['debtors']:
            items.append({'tone': 'warn', 'count': summary['debtors'], 'text': 'студентов с академическими задолженностями',
                          'href': url_for('dean.reports')})
    return items


def build(today=None):
    import logging
    from extensions import db
    today = today or date.today()
    out = {'summary': None, 'todo': None}
    try:
        out['summary'] = groups_summary(today)
    except Exception as e:
        logging.getLogger(__name__).warning(f'главная деканата, группы: {e}')
        db.session.rollback()
    try:
        out['todo'] = todo(out['summary'])
    except Exception as e:
        logging.getLogger(__name__).warning(f'главная деканата, внимание: {e}')
        db.session.rollback()
    return out
