"""Ведомость: заполнение преподавателем, отправка на подпись, подпись и возврат деканатом (3.7.6).

draft  — черновик: преподаватель заполняет и сохраняет сколько угодно раз;
pending — на подписи у деканата: преподаватель может отозвать, деканат — подписать или вернуть с причиной;
signed — подписана, оценки не меняются.
Каждый шаг пишется в журнал с resource_type='gradesheet' — по нему перенос из ММИС узнаёт,
что ведомость заполнялась в системе, и не перезаписывает её.
"""
import re

STATUS = {'draft': 'Черновик', 'pending': 'На подписи', 'submitted': 'На подписи', 'signed': 'Подписана', 'archived': 'В архиве'}
FLOW_ACTIONS = ('fill_gradesheet', 'submit_gradesheet', 'withdraw_gradesheet', 'sign_gradesheet', 'return_gradesheet',
                'edit_gradesheet')


def choices(sheet, institution_type=None):
    """Кнопки оценок: зачётная ведомость — зачтено/не зачтено, иначе 5–2; в вузе и колледже — ещё неявка.
    Значения — как в ММИС, чтобы сводные, статистика и повторный перенос понимали их одинаково."""
    if institution_type == 'school':
        return [('5', '5', 'g5'), ('4', '4', 'g4'), ('3', '3', 'g3'), ('2', '2', 'g2')]
    et = (sheet.exam_type or '').strip().lower()
    if et in ('зачет', 'зачёт'):
        out = [('зачет', 'зачтено', 'g5'), ('незачет', 'не зачтено', 'g2')]
    else:
        out = [('5', '5', 'g5'), ('4', '4', 'g4'), ('3', '3', 'g3'), ('2', '2', 'g2')]
    return out + [('н/я', 'неявка', 'g0')]


def canon(v):
    v = (v or '').strip()[:10]
    return {'зач': 'зачет', 'зачёт': 'зачет', 'незач': 'незачет', 'отл': '5', 'хор': '4', 'уд': '3', 'удовл': '3',
            'неуд': '2', 'Н/я': 'н/я', 'н/я': 'н/я'}.get(v.lower(), v)


def missing(sheet):
    """Студенты состава ведомости без оценки."""
    from utils import sheet_view as sv
    return [r['student'] for r in sv.build(sheet)['rows'] if not (r['final'] or '').strip() and not r['note']]


def log(action, sheet, details, user_id=None, ip=None):
    from extensions import db
    from models import SystemLog
    db.session.add(SystemLog(user_id=user_id, action=action, resource_type='gradesheet', resource_id=sheet.id,
                             details=f'{details} — ведомость #{sheet.id} «{sheet.name}»'[:500], ip_address=ip))


def last_return(sheet):
    """Причина последнего возврата на доработку, если после неё ведомость ещё не отправлялась."""
    from models import SystemLog
    x = SystemLog.query.filter(SystemLog.resource_type == 'gradesheet', SystemLog.resource_id == sheet.id,
                               SystemLog.action.in_(('submit_gradesheet', 'return_gradesheet'))) \
        .order_by(SystemLog.id.desc()).first()
    if x is None or x.action != 'return_gradesheet' or sheet.status != 'draft':
        return None
    m = re.match(r'Возвращена на доработку: (.*?) — ведомость #', x.details or '')
    return {'reason': (m.group(1) if m else '').strip(), 'when': x.created_at}


def last_submit(sheet):
    from models import SystemLog
    return SystemLog.query.filter_by(resource_type='gradesheet', resource_id=sheet.id, action='submit_gradesheet') \
        .order_by(SystemLog.id.desc()).first()
