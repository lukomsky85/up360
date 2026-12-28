"""Учебный год (3.7.24): одно место, откуда вся система берёт текущий учебный год и границы семестров.

Раньше: в настройках хранился «учебный год 2024-2025» и «семестр», которые нигде не использовались, а журнал,
нагрузка и КТП считали год сами — с разными границами (июль и август). Теперь границы задаются один раз
в «Настройки → Учебный процесс» днём и месяцем (без года), поэтому каждый год переходит сам.

Ключи настроек (ММ-ДД): sy_autumn_start, sy_autumn_end, sy_spring_start, sy_spring_end, sy_switch —
с какого дня система считает текущим следующий учебный год (подготовка расписания и групп)."""
import re
from datetime import date, timedelta

DEFAULTS = {'sy_autumn_start': '09-01', 'sy_autumn_end': '01-31', 'sy_spring_start': '02-01', 'sy_spring_end': '07-15',
            'sy_switch': '07-01'}
LABELS = {'sy_autumn_start': 'Начало учебного года', 'sy_autumn_end': 'Конец осеннего семестра',
          'sy_spring_start': 'Начало весеннего семестра', 'sy_spring_end': 'Конец учебного года',
          'sy_switch': 'Переход на следующий год'}
_MD = re.compile(r'^(\d{2})-(\d{2})$')


def _valid_md(v):
    m = _MD.match(str(v or ''))
    if not m:
        return False
    try:
        date(2024, int(m.group(1)), int(m.group(2)))      # 2024 — високосный: 29 февраля допустимо
        return True
    except ValueError:
        return False


def settings():
    """{ключ: 'ММ-ДД'} — из базы, с умолчаниями. Без контекста приложения — умолчания."""
    out = dict(DEFAULTS)
    try:
        from flask import g, has_app_context
        if not has_app_context():
            return out
        if getattr(g, '_sy_cfg', None) is not None:
            return dict(g._sy_cfg)
    except Exception:
        return out
    try:
        from models import SystemSetting
        for r in SystemSetting.query.filter(SystemSetting.key.in_(list(DEFAULTS))).all():
            if _valid_md(r.value):
                out[r.key] = r.value
        g._sy_cfg = dict(out)
    except Exception:
        try:
            from extensions import db
            db.session.rollback()
        except Exception:
            pass
    return out


def _on(year, md):
    m, d = int(md[:2]), int(md[3:])
    try:
        return date(year, m, d)
    except ValueError:                                   # 29 февраля в невисокосный год
        return date(year, m, 28)


def _after(start, md):
    """Ближайшая дата ММ-ДД не раньше start."""
    d = _on(start.year, md)
    return d if d >= start else _on(start.year + 1, md)


def bounds(start_year, cfg=None):
    """Границы учебного года, начинающегося в start_year:
    {'autumn': (с, по), 'spring': (с, по), 'year': (с, по), 'switch': дата перехода на следующий год}."""
    cfg = cfg or settings()
    a0 = _on(start_year, cfg['sy_autumn_start'])
    a1 = _after(a0 + timedelta(days=1), cfg['sy_autumn_end'])
    s0 = _after(a1 + timedelta(days=1), cfg['sy_spring_start'])
    s1 = _after(s0 + timedelta(days=1), cfg['sy_spring_end'])
    sw = _after(s1 - timedelta(days=200), cfg['sy_switch'])
    if sw <= s0:
        sw = _after(s1, cfg['sy_switch'])
    return {'autumn': (a0, a1), 'spring': (s0, s1), 'year': (a0, s1), 'switch': sw}


def start_year(today=None, cfg=None):
    """Год начала текущего учебного года: с даты перехода (sy_switch) текущим считается следующий год."""
    today = today or date.today()
    cfg = cfg or settings()
    for y in (today.year + 1, today.year, today.year - 1):
        if today >= bounds(y - 1, cfg)['switch']:
            return y
    return today.year - 1


def year_label(y, sep='-'):
    return f'{y}{sep}{y + 1}'


def current(today=None, cfg=None):
    """Текущий учебный год и семестр:
    {'start_year', 'year': '2026-2027', 'year_slash': '2026/2027', 'semester': 'autumn'|'spring'|None,
     'phase': 'autumn'|'winter'|'spring'|'summer'|'before', 'bounds': …}"""
    today = today or date.today()
    cfg = cfg or settings()
    y = start_year(today, cfg)
    b = bounds(y, cfg)
    if today < b['autumn'][0]:
        phase, sem = 'before', 'autumn'
    elif today <= b['autumn'][1]:
        phase, sem = 'autumn', 'autumn'
    elif today < b['spring'][0]:
        phase, sem = 'winter', 'spring'
    elif today <= b['spring'][1]:
        phase, sem = 'spring', 'spring'
    else:
        phase, sem = 'summer', 'spring'
    return {'start_year': y, 'year': year_label(y), 'year_slash': year_label(y, '/'), 'semester': sem, 'phase': phase,
            'bounds': b}


def period_range(period=None, today=None):
    """Как utils.journal.period_range: (код, подпись, с, по) для 'autumn' | 'spring' | 'year' | None (текущий)."""
    cur = current(today)
    b = cur['bounds']
    if period not in ('autumn', 'spring', 'year'):
        period = cur['semester']
    lbl = cur['year_slash']
    names = {'autumn': f'Осенний семестр {lbl}', 'spring': f'Весенний семестр {lbl}', 'year': f'Учебный год {lbl}'}
    return period, names[period], b[period][0], b[period][1]


def overview(today=None):
    """Для страницы настроек: текущее состояние, неделя семестра, полоса года."""
    today = today or date.today()
    cfg = settings()
    cur = current(today, cfg)
    b = cur['bounds']
    y0, y1 = b['autumn'][0], b['spring'][1]
    span = max((y1 - y0).days, 1)
    pos = lambda d: max(0.0, min(100.0, (d - y0).days / span * 100))
    week = total = None
    if cur['phase'] in ('autumn', 'spring'):
        s0, s1 = b[cur['phase']]
        week = (today - s0).days // 7 + 1
        total = ((s1 - s0).days + 6) // 7
    phase_text = {'before': 'учебный год ещё не начался', 'autumn': 'осенний семестр', 'winter': 'между семестрами',
                  'spring': 'весенний семестр', 'summer': 'лето — учебный год закончился'}[cur['phase']]
    segs = [{'kind': 'autumn', 'label': 'Осенний семестр', 'left': pos(b['autumn'][0]), 'width': pos(b['autumn'][1]) - pos(b['autumn'][0])},
            {'kind': 'spring', 'label': 'Весенний семестр', 'left': pos(b['spring'][0]), 'width': pos(b['spring'][1]) - pos(b['spring'][0])}]
    months = []
    d = date(y0.year, y0.month, 1)
    while d <= y1:
        if d >= y0:
            months.append({'left': pos(d), 'label': ['янв', 'фев', 'мар', 'апр', 'май', 'июн', 'июл', 'авг', 'сен', 'окт', 'ноя', 'дек'][d.month - 1]})
        d = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    return {'cur': cur, 'cfg': cfg, 'labels': LABELS, 'today': today, 'phase_text': phase_text, 'week': week, 'weeks': total,
            'segs': segs, 'months': months, 'today_pos': pos(today) if y0 <= today <= y1 else None,
            'next_switch': b['switch'], 'dates': {k: v for k, v in (('a0', b['autumn'][0]), ('a1', b['autumn'][1]),
                                                                   ('s0', b['spring'][0]), ('s1', b['spring'][1]))}}


def save(values, user_id=None):
    """values: {ключ: 'ГГГГ-ММ-ДД' или 'ММ-ДД'} → сохраняет ММ-ДД. → список ошибок."""
    from datetime import datetime, timezone
    from extensions import db
    from models import SystemSetting
    errs, clean = [], {}
    for k in DEFAULTS:
        v = (values.get(k) or '').strip()
        if re.match(r'^\d{4}-\d{2}-\d{2}$', v):
            v = v[5:]
        if not _valid_md(v):
            errs.append(f'{LABELS[k]}: укажите дату')
            continue
        clean[k] = v
    if errs:
        return errs
    b = bounds(2026, dict(DEFAULTS, **clean))
    if not (b['autumn'][0] < b['autumn'][1] < b['spring'][0] < b['spring'][1]):
        return ['Даты должны идти по порядку: начало года → конец осеннего → начало весеннего → конец года']
    if (b['spring'][1] - b['autumn'][0]).days > 366:
        return ['Учебный год получается длиннее года — проверьте даты']
    for k, v in clean.items():
        r = SystemSetting.query.filter_by(key=k).first()
        if r:
            r.value = v
            r.updated_at = datetime.now(timezone.utc)
        else:
            db.session.add(SystemSetting(key=k, value=v))
    db.session.commit()
    try:
        from flask import g
        g._sy_cfg = None
    except Exception:
        pass
    return []
