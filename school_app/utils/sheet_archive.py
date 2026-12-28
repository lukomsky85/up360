"""Архив ведомостей (3.7.32): пустые черновики прошлых учебных лет убираются из рабочих списков.

После переноса из ММИС в базе остаются тысячи черновиков прошлых лет без единой оценки — их никто
не заполнит, а в счётчиках деканата они выглядели как «ждут подписи». Статус «В архиве» прячет их
из рабочих списков; вернуть можно одной кнопкой. Черновики с оценками и ведомости текущего года
не трогаются."""
from datetime import datetime, timezone

ARCHIVED = 'archived'


def current_year():
    try:
        from utils.study_year import current
        return current()['year']                      # '2026-2027'
    except Exception:
        d = datetime.now()
        y = d.year if d.month >= 7 else d.year - 1
        return f'{y}-{y + 1}'


def _has_grades():
    from extensions import db
    from models import Grade, GradeSheet
    return db.session.query(Grade.id).filter(Grade.grade_sheet_id == GradeSheet.id,
                                             db.func.trim(db.func.coalesce(Grade.grade, '')) != '').exists()


def candidates():
    """Черновики прошлых учебных лет без единой оценки."""
    from models import GradeSheet
    return GradeSheet.query.filter(GradeSheet.status == 'draft', GradeSheet.academic_year < current_year(), ~_has_grades())


def info():
    from models import GradeSheet
    try:
        return {'old_empty': candidates().count(), 'archived': GradeSheet.query.filter_by(status=ARCHIVED).count(),
                'year': current_year()}
    except Exception:
        from extensions import db
        db.session.rollback()
        return None


def archive(user_id=None):
    from extensions import db
    from models import GradeSheet, SystemLog
    ids = [i for (i,) in candidates().with_entities(GradeSheet.id).all()]
    if ids:
        for k in range(0, len(ids), 500):
            GradeSheet.query.filter(GradeSheet.id.in_(ids[k:k + 500])).update({'status': ARCHIVED}, synchronize_session=False)
        db.session.add(SystemLog(user_id=user_id, action='gradesheets_archive', resource_type='grade_sheet',
                                 details=f'В архив: пустые черновики прошлых лет — {len(ids)}'))
        db.session.commit()
    return len(ids)


def unarchive(user_id=None):
    from extensions import db
    from models import GradeSheet, SystemLog
    n = GradeSheet.query.filter_by(status=ARCHIVED).update({'status': 'draft'}, synchronize_session=False)
    if n:
        db.session.add(SystemLog(user_id=user_id, action='gradesheets_unarchive', resource_type='grade_sheet',
                                 details=f'Из архива в черновики: {n}'))
    db.session.commit()
    return n
