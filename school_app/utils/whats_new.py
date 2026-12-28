"""«Новая версия» (3.7.37): каждому — только то, что касается его работы, и только то, чего он ещё не видел.

Раньше баннер показывал всем одинаковый список всех изменений с момента, когда его последний раз закрыл кто угодно
(общая настройка last_seen_version), — у методиста набиралось «и ещё 110 изменений» про чужие разделы.
Теперь: «прочитано» у каждого своё (last_seen_version_u<id>); строки выбираются по роли — по теме строки
(«Журнал: …», «Приказы: …») и словам в ней; одна тема из нескольких выпусков — один раз, самая новая.
Администратор видит всё.
3.7.39: у кого своего «прочитано» ещё нет — только последние FIRST_VERSIONS выпусков, а не всё с давнего общего."""
import re

from extensions import db

KEY_GLOBAL = 'last_seen_version'
SHOW_MAX = 6
FIRST_VERSIONS = 3          # без своего «прочитано» — не больше стольких последних выпусков

# слова (в нижнем регистре), по которым строка изменений относится к роли
_TEACHING = ('журнал', 'ктп', 'рпд', 'ведомост', 'оценк', 'пропуск', 'расписан', 'замен', 'работы студентов', 'проверка работ',
             'сдача работ', 'задани', 'мой кабинет', 'кабинет преподавателя', 'нагрузк', 'печать нагрузки', 'карточк')
ROLE_WORDS = {
    'teacher': _TEACHING + ('куратор',),
    'curator': _TEACHING + ('куратор', 'групп'),
    'department_head': _TEACHING + ('кафедр', 'отделени', 'ведение журнала', 'учебные планы', 'преподавател'),
    'methodist': ('нагрузк', 'учебн', 'план', 'ктп', 'рпд', 'журнал', 'ведение журнала', 'расписан', 'замен', 'ведомост',
                  'дисциплин', 'печать', 'преподавател'),
    'dean': ('приказ', 'ведомост', 'студент', 'групп', 'деканат', 'входы студентов', 'родител', 'журнал', 'ведение журнала',
             'расписан', 'замен', 'пропуск', 'зачётк', 'отчислен', 'зачислен', 'архив'),
    'dispatcher': ('расписан', 'замен', 'аудитор', 'звонк', 'пары'),
    'student': ('кабинет студента', 'студенту', 'сдача работ', 'задани', 'расписан', 'оценк', 'зачётк', 'сводк', 'родител'),
    'parent': ('кабинет родителя', 'родител', 'сводк', 'оценк', 'пропуск'),
}
# Темы выпусков (то, что до двоеточия) → кому они нужны. Тема не из списка — решают слова строки (ROLE_WORDS).
ALL = ('teacher', 'curator', 'department_head', 'methodist', 'dean', 'dispatcher', 'student', 'parent')
TOPIC_ROLES = {
    'меню': ALL,
    'журнал': ('teacher', 'curator', 'department_head', 'methodist'),
    'ведение журнала': ('methodist', 'dean', 'department_head'),
    'нагрузка спо и вуз': ('methodist', 'department_head'),
    'нагрузка преподавателей': ('methodist', 'department_head'),
    'печать нагрузки': ('methodist', 'department_head', 'teacher'),
    'приказы': ('dean',),
    'архив ведомостей': ('dean', 'department_head'),
    'деканат': ('dean',),
    'сдача работ': ('student',),
    'проверка работ': ('teacher', 'curator', 'department_head'),
    'кабинет студента': ('student', 'dean'),
    'кабинет родителя': ('parent', 'dean'),
    'вечерняя сводка': ('student', 'parent'),
    'входы студентов': ('dean',),
    'приглашения': (),
    'начните здесь': (),
}

# такие строки — только администратору, даже если в них есть слова роли
_ADMIN_ONLY = ('демо', 'резервн', 'wal', 'сервер филиала', 'синхрониз', 'лицензи', 'обновлени', 'почт', 'smtp', 'up-360.ru', 'безопасност')


def _topic(line):
    m = re.match(r'^\s*-\s*([^:]{2,60}):', line)
    return m.group(1).strip().lower() if m else None


def relevant(line, role):
    if role == 'admin':
        return True
    low = line.lower()
    topic = _topic(line) or ''
    if any(w in topic for w in _ADMIN_ONLY):
        return False
    if topic in TOPIC_ROLES:
        return role in TOPIC_ROLES[topic]
    words = ROLE_WORDS.get(role, ())
    return any(w in low for w in words)


def _cmp(a, b):
    try:
        ta, tb = tuple(int(x) for x in a.split('.')), tuple(int(x) for x in b.split('.'))
        return (ta > tb) - (ta < tb)
    except Exception:
        return 0


def notes_since(changelog, since, role, max_versions=None):
    """Строки изменений новее since, нужные этой роли; одна тема — один раз (самая новая).
    max_versions — не дальше стольких последних выпусков."""
    out, seen_topics, seen_text, in_new, nver = [], set(), set(), False, 0
    for line in (changelog or '').strip().split('\n'):
        s = line.strip()
        m = re.match(r'^v?(\d+\.\d+\.\d+)', s)
        if m:
            nver += 1
            if _cmp(m.group(1), since) <= 0 or (max_versions and nver > max_versions):
                break
            in_new = True
            continue
        if not (in_new and s.startswith('-')):
            continue
        t = _topic(s)
        if (t and t in seen_topics) or s in seen_text or not relevant(s, role):
            continue
        if t:
            seen_topics.add(t)
        seen_text.add(s)
        out.append(s)
    return out


def _get(key):
    from models import SystemSetting
    r = SystemSetting.query.filter_by(key=key).first()
    return r.value if r else None


def last_seen(user_id):
    """Что пользователь уже видел: своё «прочитано», а если его ещё нет — общее (как было до 3.7.37)."""
    return _get(f'{KEY_GLOBAL}_u{user_id}') or _get(KEY_GLOBAL)


def _own_seen(user_id):
    return _get(f'{KEY_GLOBAL}_u{user_id}')


def mark_seen(user_id, version, role=None):
    from models import SystemSetting
    for key in [f'{KEY_GLOBAL}_u{user_id}'] + ([KEY_GLOBAL] if role == 'admin' or not _get(KEY_GLOBAL) else []):
        s = SystemSetting.query.filter_by(key=key).first()
        if s:
            s.value = version
        else:
            db.session.add(SystemSetting(key=key, value=version, category='system'))
    db.session.commit()


def for_user(user_id, role, version, changelog):
    """→ список строк для баннера (пустой — баннер не показывать)."""
    own = _own_seen(user_id)
    since = own or _get(KEY_GLOBAL)
    if not since or since == version:
        return []
    return notes_since(changelog, since, role or '', None if own else FIRST_VERSIONS)
