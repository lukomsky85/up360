"""«Начните здесь» (3.7.30): первые шаги преподавателя на главной его кабинета.

Шаги отмечаются сами, по данным: почта подтверждена, в журнале записана тема, поставлена оценка, есть КТП.
Карточка исчезает, когда всё сделано, или если преподаватель нажал «Скрыть» (хранится в настройках
как onboarding_hidden_<id пользователя>)."""


def _key(user_id):
    return f'onboarding_hidden_{int(user_id)}'


def hidden(user_id):
    from models import SystemSetting
    try:
        return SystemSetting.query.filter_by(key=_key(user_id)).first() is not None
    except Exception:
        return False


def hide(user_id):
    from extensions import db
    from models import SystemSetting
    if not hidden(user_id):
        db.session.add(SystemSetting(key=_key(user_id), value='1', description='Скрыта карточка «Начните здесь»'))
        db.session.commit()


def steps(teacher, user, journals=None):
    """→ {'items': [...], 'done': n, 'total': n} или None, если показывать не нужно."""
    from flask import url_for
    from extensions import db
    from models import JournalMark, LessonRecord, ThematicPlan
    if not teacher or not user or hidden(user.id):
        return None
    j = (journals or [None])[0] if journals else None
    j_href = url_for('journal.grid', group_id=j['group_id'], subject_id=j['subject_id']) if j and j.get('group_id') \
        else url_for('journal.index')
    has_topic = db.session.query(LessonRecord.id).filter(LessonRecord.teacher_id == teacher.id,
                                                         db.func.trim(db.func.coalesce(LessonRecord.topic, '')) != '').first()
    has_mark = db.session.query(JournalMark.id).filter(JournalMark.teacher_id == teacher.id).first()
    has_ktp = db.session.query(ThematicPlan.id).filter(ThematicPlan.teacher_id == teacher.id).first()
    mail_ok = bool(user.email and getattr(user, 'email_confirmed_at', None))
    items = [
        {'done': mail_ok, 'title': 'Подтвердите почту',
         'text': 'На неё придут уведомления: КТП утверждён, ведомость вернули, назначена замена. И по ней можно восстановить пароль.',
         'href': url_for('account.index'), 'go': 'Мой профиль'},
        {'done': bool(has_topic), 'title': 'Запишите тему занятия',
         'text': 'Откройте журнал группы и нажмите на дату прошедшей пары. Если КТП утверждён, тема подставится сама.',
         'href': j_href, 'go': 'Открыть журнал'},
        {'done': bool(has_mark), 'title': 'Поставьте первую оценку',
         'text': 'Выделите клетку и нажмите цифру 2–5, «н» — пропуск, «у» — по уважительной причине. Сохраняется сразу.',
         'href': j_href, 'go': 'К журналу'},
        {'done': bool(has_ktp), 'title': 'Составьте или проверьте КТП',
         'text': 'Темы и часы на семестр. Можно вставить из Excel или Word, даты расставятся по расписанию.',
         'href': url_for('ktp.index'), 'go': 'КТП'},
    ]
    done = sum(1 for i in items if i['done'])
    if done == len(items):
        return None
    return {'items': items, 'done': done, 'total': len(items),
            'guide': 'https://up-360.ru/guide#teacher'}
