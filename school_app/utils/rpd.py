"""3.6.0: рабочие программы дисциплин (РПД) — разделы, доступ, маршрут согласования, сверка часов с планом, Word.

Маршрут: черновик → проверена кафедрой → утверждена → опубликована; методист может вернуть на доработку с замечанием.
Править можно черновик и РПД на доработке. Заведующий кафедрой работает с РПД своих кафедр,
методист и администратор — со всеми.
"""
import io
import json
import re
import zipfile
from datetime import datetime, timezone
from xml.sax.saxutils import escape

# ── справочники ──────────────────────────────────────────────────────────────

STATUS = {
    'draft': ('Черновик', 'secondary'),
    'review': ('На проверке', 'warning'),
    'returned': ('На доработке', 'danger'),
    'checked': ('Проверена кафедрой', 'info'),
    'approved': ('Утверждена', 'success'),
    'published': ('Опубликована', 'primary'),
}
FLOW = ['draft', 'review', 'checked', 'approved', 'published']
EDITABLE = {'draft', 'returned'}
KIND = {'disc': 'Дисциплина', 'practice': 'Практика', 'gia': 'ГИА'}

# (действие, из каких состояний, в какое, кто, нужен комментарий, кнопка, стиль)
# кто: author — преподаватель-составитель, head — заведующий своей кафедры, method — методист/админ
ACTIONS = [
    ('submit', {'draft', 'returned'}, 'review', {'author'}, False, 'Отправить на проверку', 'primary'),
    ('withdraw', {'review'}, 'draft', {'author'}, False, 'Отозвать с проверки', 'outline-secondary'),
    ('check', {'draft', 'returned', 'review'}, 'checked', {'head', 'method'}, False, 'Проверено кафедрой — на утверждение', 'primary'),
    ('return', {'review'}, 'returned', {'head', 'method'}, True, 'На доработку', 'outline-danger'),
    ('to_draft', {'checked'}, 'draft', {'head', 'method'}, False, 'Вернуть в черновик', 'outline-secondary'),
    ('approve', {'checked'}, 'approved', {'method'}, False, 'Утвердить', 'success'),
    ('publish', {'approved'}, 'published', {'method'}, False, 'Опубликовать', 'primary'),
    ('unpublish', {'published'}, 'approved', {'method'}, False, 'Снять с публикации', 'outline-secondary'),
    ('return', {'checked', 'approved', 'published'}, 'returned', {'method'}, True, 'На доработку', 'outline-danger'),
]

# виды работ в содержании РПД (часы по темам)
KINDS = ['Лек', 'Лаб', 'Пр', 'СР', 'ИКР', 'Контроль', 'КП', 'КР']
KIND_TITLE = {'Лек': 'Лекции', 'Лаб': 'Лабораторные', 'Пр': 'Практические', 'СР': 'Самостоятельная работа',
              'ИКР': 'Иная контактная работа', 'Контроль': 'Контроль', 'КП': 'Курсовой проект', 'КР': 'Курсовая работа'}
AUD = {'Лек', 'Лаб', 'Пр'}

# тексты РПД: ключ, заголовок, колонка ММИС (rpContent; title: — из rpTitle), раздел документа
TEXTS = [
    ('goals', 'Цели и задачи освоения', 'rp1', 1),
    ('place_prev', 'Дисциплины и практики, на которых базируется', 'rp21place', 2),
    ('place_next', 'Дисциплины и практики, для которых необходима', 'rp22place', 2),
    ('know', 'Знать', 'rp21', 3),
    ('can', 'Уметь', 'rp22', 3),
    ('own', 'Владеть', 'rp23', 3),
    ('techs', 'Образовательные технологии', 'studyTechs', 5),
    ('selfwork', 'Учебно-методическое обеспечение самостоятельной работы', 'rp52', 5),
    ('os_types', 'Виды оценочных средств и порядок аттестации', 'rpListOfTypesOS', 6),
    ('control', 'Вопросы и задания для контроля', 'rpCQ', 6),
    ('fos', 'Фонд оценочных средств', 'rpFund', 6),
    ('guidelines', 'Методические указания', 'rpGuidelines', 7),
    ('lit_text', 'Литература (текстом)', 'title:addStrField', 8),
    ('software_text', 'Программное обеспечение', 'rpSoftware', 9),
    ('infosys_text', 'Информационные справочные системы', 'rpHelpSystem', 9),
    ('extra_res', 'Дополнительные ресурсы', 'rpAdditionalRes', 9),
    ('gia_program', 'Программа государственной итоговой аттестации', 'addStrField1', 10),
    ('gia_vkr_req', 'Требования к выпускной квалификационной работе', 'addStrField2', 10),
    ('gia_control', 'Порядок выполнения и контроля', 'addStrField3', 10),
    ('gia_defense', 'Порядок защиты', 'addStrField4', 10),
]
TEXT_LABEL = {k: t for k, t, _, _ in TEXTS}
TEXT_LABEL['protocol'] = 'Рассмотрена на заседании кафедры'
TEXT_LABEL['m_protocol'] = 'Одобрена методической комиссией'
CHAPTERS = {1: 'Цели и задачи', 2: 'Место в структуре образовательной программы', 3: 'Планируемые результаты обучения',
            5: 'Образовательные технологии и самостоятельная работа', 6: 'Оценочные материалы', 7: 'Методические указания',
            8: 'Литература', 9: 'Ресурсы и программное обеспечение', 10: 'Государственная итоговая аттестация'}
LIT = [('main', 'Основная литература'), ('extra', 'Дополнительная литература'), ('method', 'Методическая литература')]
RES = [('internet', 'Ресурсы сети Интернет'), ('software', 'Программное обеспечение'), ('infosys', 'Информационные системы и базы данных')]


def label(status):
    return STATUS.get(status, (status or '—', 'secondary'))


def now():
    return datetime.now(timezone.utc)


# ── доступ ───────────────────────────────────────────────────────────────────

def _fio(text):
    from utils.teacher_profile import fio_key
    return fio_key(text)


def same_person(a, b):
    if not a or not b:
        return False
    return a[:2] == b[:2] and (not a[2] or not b[2] or a[2] == b[2])


def authors_keys(authors):
    """Ключи ФИО из поля «Составители»: «Иванов Иван Иванович, доцент, к.т.н.; Петров П.П.»."""
    out = []
    for part in re.split(r'[;\n]', authors or ''):
        for chunk in part.split(','):
            k = _fio(chunk)
            if k and len(k[0]) > 2:
                out.append(k)
    return out


class Access:
    """Что может текущий пользователь.
    method — методист/админ (все РПД); head_deps — кафедры, где он заведующий (РПД кафедры);
    преподаватель — РПД, где он среди составителей (правит черновик и отправляет на проверку),
    и РПД дисциплин из его нагрузки (только просмотр и Word)."""

    def __init__(self, user):
        from models import Department, Teacher
        self.user = user
        role = getattr(user, 'role_name', None) if user else None
        self.method = role in ('admin', 'methodist')
        self.head_deps = set()
        self.teacher = None
        if user and user.teacher_id:
            self.head_deps = {d.id for d in Department.query.filter_by(head_id=user.teacher_id).all()}
            self.teacher = Teacher.query.get(user.teacher_id)
        self.head = bool(self.head_deps) or role == 'department_head'
        self._mine = None

    @property
    def any(self):
        return self.method or self.head or self.teacher is not None

    @property
    def can_create(self):
        return self.method or bool(self.head_deps)

    def mine(self):
        """(id РПД, где составитель; id РПД дисциплин из нагрузки)."""
        if self._mine is not None:
            return self._mine
        from extensions import db
        from models import Rpd
        author, teach = set(), set()
        t = self.teacher
        k = _fio(t.name) if t else None
        rows = db.session.query(Rpd.id, Rpd.authors, Rpd.title, Rpd.academic_year).all() if t else []
        if k:
            for rid, authors, _, _ in rows:
                if authors and any(same_person(k, x) for x in authors_keys(authors)):
                    author.add(rid)
        if t:
            try:
                from models import LoadRow
                years = {}
                for r in LoadRow.query.filter_by(teacher_id=t.id).all():
                    title = ((r.subject.title if r.subject else r.subject_name) or '').strip().lower()
                    if title:
                        years.setdefault(title, set()).add(r.academic_year)
                for rid, _, title, year in rows:
                    ys = years.get((title or '').strip().lower())
                    if ys is not None and (not year or year in ys):
                        teach.add(rid)
            except Exception:
                db.session.rollback()
        self._mine = (author, teach - author)
        return self._mine

    def query(self):
        from extensions import db
        from models import Rpd
        q = Rpd.query
        if not self.method:
            author, teach = self.mine() if self.teacher else (set(), set())
            q = q.filter(db.or_(Rpd.department_id.in_(self.head_deps or {-1}), Rpd.id.in_((author | teach) or {-1})))
        return q

    def who(self, rpd):
        out = set()
        if self.method:
            out |= {'method', 'head'}
        if rpd.department_id in self.head_deps:
            out.add('head')
        if self.teacher is not None and rpd.id is not None:
            author, teach = self.mine()
            if rpd.id in author:
                out.add('author')
            elif rpd.id in teach:
                out.add('reader')
        return out

    def can_view(self, rpd):
        return bool(self.who(rpd))

    def can_edit(self, rpd):
        return rpd.status in EDITABLE and not rpd.archived and bool(self.who(rpd) & {'method', 'head', 'author'})

    def can_files(self, rpd):
        return bool(self.who(rpd) & {'method', 'head', 'author'})

    def can_manage(self, rpd):
        """Новая версия, архив."""
        return bool(self.who(rpd) & {'method', 'head'})

    def role_in(self, rpd):
        w = self.who(rpd)
        return 'method' if 'method' in w else 'head' if 'head' in w else 'author' if 'author' in w else 'reader'

    def actions(self, rpd):
        w = self.who(rpd)
        if rpd.archived:
            return []
        out, seen = [], set()
        for a in ACTIONS:
            if rpd.status in a[1] and (a[3] & w) and a[0] not in seen:
                out.append(a); seen.add(a[0])
        return out


def log(rpd, user, action, comment=None, frm=None, to=None):
    from extensions import db
    from models import RpdLog
    db.session.add(RpdLog(rpd_id=rpd.id, user_id=getattr(user, 'id', None),
                          user_name=(getattr(user, 'full_name', None) or getattr(user, 'username', None)),
                          action=action, status_from=frm, status_to=to, comment=(comment or None)))


def transition(rpd, user, acc, name, comment=''):
    a = next((x for x in acc.actions(rpd) if x[0] == name), None)
    if not a:
        raise ValueError('это действие сейчас недоступно')
    comment = (comment or '').strip()
    if a[4] and not comment:
        raise ValueError('напишите, что нужно доработать')
    frm, rpd.status = rpd.status, a[2]
    t = now()
    if a[2] == 'checked':
        rpd.checked_at, rpd.checked_by_id = t, user.id
    elif a[2] == 'approved' and name == 'approve':
        rpd.approved_at, rpd.approved_by_id = t, user.id
    elif a[2] == 'published':
        rpd.published_at = t
    if name == 'return':
        rpd.review_comment = comment
    elif name in ('check', 'approve', 'submit'):
        rpd.review_comment = None
    if name == 'unpublish':
        rpd.published_at = None
    log(rpd, user, 'status', comment, frm, a[2])
    return a


# ── содержание и сверка с планом ─────────────────────────────────────────────

def num(v):
    try:
        f = float(str(v).replace(',', '.'))
    except (TypeError, ValueError):
        return 0.0
    return round(f, 2) if f > 0 else 0.0


def fmt(v):
    if not v:
        return ''
    return str(int(v)) if float(v).is_integer() else f'{v:.1f}'.replace('.', ',')


def clean_structure(parts):
    out = []
    for p in parts or []:
        topics = []
        for t in p.get('topics') or []:
            name = (t.get('name') or '').strip()
            h = {k: num((t.get('h') or {}).get(k)) for k in KINDS}
            h = {k: v for k, v in h.items() if v}
            if not name and not h:
                continue
            try:
                sem = int(t.get('sem') or 0) or None
            except (TypeError, ValueError):
                sem = None
            topics.append({'name': name[:2000] or 'Тема', 'sem': sem, 'h': h, 'note': (t.get('note') or '').strip()[:2000]})
        name = (p.get('name') or '').strip()
        if name or topics:
            out.append({'name': name[:1000] or f'Раздел {len(out) + 1}', 'topics': topics})
    return out


def totals(structure):
    """{семестр: {вид: часы}} и итог по видам."""
    by, all_ = {}, {}
    for p in structure:
        for t in p['topics']:
            s = t.get('sem') or 0
            for k, v in (t.get('h') or {}).items():
                by.setdefault(s, {}).setdefault(k, 0.0)
                by[s][k] += v
                all_[k] = all_.get(k, 0.0) + v
    return by, all_


def plan_hours(rpd):
    """Часы плана по семестрам для видов РПД: {семестр: {вид: часы}}."""
    row = rpd.plan_row
    if not row:
        return {}
    out = {}
    for s, cell in row.terms_dict().items():
        v = {k: num(cell.get(k)) for k in KINDS if num(cell.get(k))}
        if v:
            out[s] = v
    return out


def check_hours(rpd, structure=None):
    """Сверка с учебным планом: [(семестр, вид, по плану, в РПД)] и есть ли расхождения."""
    st = structure if structure is not None else rpd.j('structure', [])
    by, _ = totals(st)
    ph = plan_hours(rpd)
    rows = []
    for s in sorted(set(ph) | {k for k in by if k}):
        for k in KINDS:
            p, r = ph.get(s, {}).get(k, 0.0), by.get(s, {}).get(k, 0.0)
            if p or r:
                rows.append((s, k, p, r))
    nosem = by.get(0, {})
    return rows, any(abs(p - r) >= 0.5 for _, _, p, r in rows), nosem


def text_lines(s):
    return [x.strip() for x in (s or '').replace('\r', '').split('\n') if x.strip()]


URL = re.compile(r'(https?://\S+|www\.\S+)', re.I)


def parse_items(s):
    out = []
    for line in text_lines(s):
        if ' | ' in line:
            a, b = line.split(' | ', 1)
            out.append({'text': a.strip(), 'url': b.strip()})
            continue
        m = URL.search(line)
        out.append({'text': line, 'url': m.group(1) if m else ''})
    return out


def items_text(items):
    return '\n'.join((i.get('text') or '') + (f" | {i['url']}" if i.get('url') and i['url'] not in (i.get('text') or '') else '')
                     for i in items or [])


COMP = re.compile(r'^\s*([А-ЯЁA-Z]{1,6}[КK]?-?\s?\d+(?:\.\d+)*)\s*[.:)\-–—]?\s*(.*)$')


def parse_comps(s):
    out = []
    for line in text_lines(s):
        m = COMP.match(line)
        code, name = (m.group(1).replace(' ', ''), m.group(2).strip()) if m else ('', line)
        if code and '.' in code.split('-')[-1] and out:
            out[-1].setdefault('ind', []).append({'code': code, 'name': name})
        else:
            out.append({'code': code, 'name': name, 'ind': []})
    return out


def comps_text(comps):
    lines = []
    for c in comps or []:
        lines.append(f"{c.get('code', '')} {c.get('name', '')}".strip())
        for i in c.get('ind') or []:
            lines.append(f"    {i.get('code', '')} {i.get('name', '')}".rstrip())
    return '\n'.join(lines)


def rooms_text(rooms):
    return '\n'.join(f"{r.get('room', '')} | {r.get('text', '')}" for r in rooms or [])


def parse_rooms(s):
    out = []
    for line in text_lines(s):
        a, _, b = line.partition('|')
        out.append({'room': a.strip()[:60], 'text': b.strip()})
    return out


def seed_from_plan(row):
    """Содержание по умолчанию для новой РПД: один раздел, по теме на семестр с часами плана."""
    topics = []
    for s, cell in sorted(row.terms_dict().items()):
        h = {k: num(cell.get(k)) for k in KINDS if num(cell.get(k))}
        if h:
            topics.append({'name': f'Темы {s} семестра', 'sem': s, 'h': h, 'note': ''})
    return [{'name': 'Раздел 1', 'topics': topics}] if topics else []


def copy_into(dst, src):
    for f in ('texts', 'structure', 'lit', 'res', 'comps', 'related', 'practice', 'authors', 'head_of_dep', 'gos_name'):
        setattr(dst, f, getattr(src, f))


def summary(acc, year=None):
    """Счётчики по состояниям для списка."""
    from extensions import db
    from models import Rpd
    q = acc.query().filter(Rpd.archived.is_(False))
    if year:
        q = q.filter(Rpd.academic_year == year)
    out = {k: 0 for k in STATUS}
    for st, n in q.with_entities(Rpd.status, db.func.count(Rpd.id)).group_by(Rpd.status).all():
        out[st or 'draft'] = out.get(st or 'draft', 0) + n
    return out


# ── Word (.docx) ─────────────────────────────────────────────────────────────

def _run(text, bold=False, size=None, italic=False):
    props = ''.join(['<w:b/>' if bold else '', '<w:i/>' if italic else '',
                     f'<w:sz w:val="{size}"/><w:szCs w:val="{size}"/>' if size else ''])
    parts = str(text or '').split('\n')
    body = '<w:br/>'.join(f'<w:t xml:space="preserve">{escape(p)}</w:t>' for p in parts)
    return f'<w:r>{"<w:rPr>" + props + "</w:rPr>" if props else ""}{body}</w:r>'


def _p(text='', bold=False, size=None, align=None, style=None, italic=False, space_after=None, keep=False):
    ppr = ''
    if style:
        ppr += f'<w:pStyle w:val="{style}"/>'
    if keep:
        ppr += '<w:keepNext/>'
    if space_after is not None:
        ppr += f'<w:spacing w:after="{space_after}"/>'
    if align:
        ppr += f'<w:jc w:val="{align}"/>'
    return f'<w:p>{"<w:pPr>" + ppr + "</w:pPr>" if ppr else ""}{_run(text, bold, size, italic) if text else ""}</w:p>'


def _table(rows, widths, header=True, bold_rows=()):
    grid = ''.join(f'<w:gridCol w:w="{w}"/>' for w in widths)
    out = [f'<w:tbl><w:tblPr><w:tblW w:w="{sum(widths)}" w:type="dxa"/><w:tblBorders>'
           + ''.join(f'<w:{b} w:val="single" w:sz="4" w:space="0" w:color="808080"/>' for b in
                     ('top', 'left', 'bottom', 'right', 'insideH', 'insideV'))
           + '</w:tblBorders><w:tblCellMar><w:left w:w="70" w:type="dxa"/><w:right w:w="70" w:type="dxa"/></w:tblCellMar>'
           f'</w:tblPr><w:tblGrid>{grid}</w:tblGrid>']
    for i, r in enumerate(rows):
        b = (header and i == 0) or i in bold_rows
        tr = '<w:trPr><w:tblHeader/></w:trPr>' if header and i == 0 else ''
        cells = ''.join(f'<w:tc><w:tcPr><w:tcW w:w="{w}" w:type="dxa"/></w:tcPr>'
                        f'{_p(c, bold=b, size=20, align=("center" if j and header and i == 0 else None))}</w:tc>'
                        for j, (c, w) in enumerate(zip(r, widths)))
        out.append(f'<w:tr>{tr}{cells}</w:tr>')
    out.append('</w:tbl>')
    return ''.join(out)


STYLES = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
          '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
          '<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman" '
          'w:cs="Times New Roman" w:eastAsia="Times New Roman"/><w:sz w:val="24"/><w:szCs w:val="24"/><w:lang w:val="ru-RU"/>'
          '</w:rPr></w:rPrDefault><w:pPrDefault><w:pPr><w:spacing w:after="80" w:line="264" w:lineRule="auto"/></w:pPr>'
          '</w:pPrDefault></w:docDefaults>'
          '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>'
          '<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/>'
          '<w:next w:val="Normal"/><w:pPr><w:keepNext/><w:spacing w:before="240" w:after="120"/><w:outlineLvl w:val="0"/></w:pPr>'
          '<w:rPr><w:b/><w:sz w:val="26"/></w:rPr></w:style>'
          '<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:basedOn w:val="Normal"/>'
          '<w:next w:val="Normal"/><w:pPr><w:keepNext/><w:spacing w:before="160" w:after="60"/><w:outlineLvl w:val="1"/></w:pPr>'
          '<w:rPr><w:b/><w:i/></w:rPr></w:style></w:styles>')


def docx(rpd, org=''):
    plan, row = rpd.plan, rpd.plan_row
    B = []
    if org:
        B.append(_p(org, bold=True, align='center'))
    if rpd.department:
        B.append(_p(f'Кафедра «{rpd.department.name}»', align='center', space_after=600))
    st = label(rpd.status)[0]
    if rpd.status in ('approved', 'published') and rpd.approved_at:
        B.append(_p(f'УТВЕРЖДЕНА {rpd.approved_at:%d.%m.%Y}', align='right', space_after=600))
    doc_kind = {'practice': 'ПРОГРАММА ПРАКТИКИ', 'gia': 'ПРОГРАММА ГОСУДАРСТВЕННОЙ ИТОГОВОЙ АТТЕСТАЦИИ'}.get(
        rpd.kind, 'РАБОЧАЯ ПРОГРАММА ДИСЦИПЛИНЫ')
    B.append(_p(doc_kind, bold=True, size=28, align='center'))
    B.append(_p(((rpd.code + ' ') if rpd.code else '') + rpd.title, bold=True, size=28, align='center', space_after=400))
    req = []
    if plan:
        if plan.specialty:
            req.append(('Направление подготовки (специальность)', plan.specialty))
        if plan.title and plan.title != plan.specialty:
            req.append(('Учебный план', plan.title))
        if plan.qualification:
            req.append(('Квалификация', plan.qualification))
        if plan.study_form:
            req.append(('Форма обучения', plan.study_form))
        if plan.start_year:
            req.append(('Год набора', str(plan.start_year)))
    if rpd.academic_year:
        req.append(('Учебный год', rpd.academic_year))
    if row and (row.zet or row.hours):
        req.append(('Трудоёмкость', ', '.join(x for x in (f'{fmt(row.zet)} з.е.' if row.zet else '',
                                                           f'{fmt(row.hours)} ч' if row.hours else '') if x)))
    for k, v in req:
        B.append(_p(f'{k}: {v}'))
    if rpd.gos_name:
        B.append(_p(f'Программа составлена в соответствии с: {rpd.gos_name}', italic=True))
    if rpd.authors:
        B.append(_p(f'Составители: {rpd.authors}'))
    if rpd.head_of_dep:
        B.append(_p(f'Заведующий кафедрой: {rpd.head_of_dep}'))
    for k in ('protocol', 'm_protocol'):
        if rpd.j('texts', {}).get(k):
            B.append(_p(f"{TEXT_LABEL[k]}: {rpd.j('texts', {})[k]}"))
    B.append(_p(f'Состояние: {st}' + (f', год {rpd.year_title}' if rpd.year_title else ''), italic=True, space_after=200))

    texts = rpd.j('texts', {})
    st_ = rpd.j('structure', [])
    comps = rpd.j('comps', [])
    lit = rpd.j('lit', {})
    res = rpd.j('res', {})
    related = rpd.j('related', {})
    n = 0

    def chapter(title):
        nonlocal n
        n += 1
        B.append(_p(f'{n}. {title}', style='Heading1'))

    def text_block(keys, sub=True):
        for k in keys:
            if texts.get(k):
                if sub:
                    B.append(_p(TEXT_LABEL[k], style='Heading2'))
                for para in texts[k].replace('\r', '').split('\n'):
                    if para.strip():
                        B.append(_p(para.strip(), align='both'))

    if texts.get('goals'):
        chapter(CHAPTERS[1]); text_block(['goals'], sub=False)
    if texts.get('place_prev') or texts.get('place_next') or related.get('prev') or related.get('next'):
        chapter(CHAPTERS[2]); text_block(['place_prev', 'place_next'])
        for key, t in (('prev', 'Предшествующие дисциплины'), ('next', 'Последующие дисциплины')):
            if related.get(key) and not texts.get('place_' + key):
                B.append(_p(t, style='Heading2')); B.append(_p('; '.join(related[key])))
    if comps or texts.get('know') or texts.get('can') or texts.get('own'):
        chapter(CHAPTERS[3])
        if comps:
            rows = [['Код', 'Компетенция / индикатор']]
            for c in comps:
                rows.append([c.get('code', ''), c.get('name', '')])
                for i in c.get('ind') or []:
                    rows.append([i.get('code', ''), '— ' + (i.get('name') or '')])
            B.append(_table(rows, [1500, 8000]))
        text_block(['know', 'can', 'own'])
    if st_:
        chapter('Структура и содержание')
        by, all_ = totals(st_)
        kinds = [k for k in KINDS if all_.get(k)]
        rows = [['№', 'Раздел, тема', 'Сем.'] + kinds]
        bold = []
        for i, p in enumerate(st_, 1):
            bold.append(len(rows))
            rows.append([str(i), p['name'], '', *['' for _ in kinds]])
            for j, t in enumerate(p['topics'], 1):
                rows.append([f'{i}.{j}', t['name'] + (f"\n{t['note']}" if t.get('note') else ''), str(t.get('sem') or ''),
                             *[fmt((t.get('h') or {}).get(k)) for k in kinds]])
        bold.append(len(rows))
        rows.append(['', 'Итого', '', *[fmt(all_.get(k)) for k in kinds]])
        w_k = 900 if "Контроль" in kinds else 700
        B.append(_table(rows, [600, 9400 - 600 - 600 - w_k * len(kinds), 600] + [w_k] * len(kinds), bold_rows=set(bold)))
        B.append(_p(', '.join(f'{k} — {KIND_TITLE[k].lower()}' for k in kinds), size=18, italic=True))
    if any(texts.get(k) for k in ('techs', 'selfwork')):
        chapter(CHAPTERS[5]); text_block(['techs', 'selfwork'])
    if any(texts.get(k) for k in ('os_types', 'control', 'fos')):
        chapter(CHAPTERS[6]); text_block(['os_types', 'control', 'fos'])
    if texts.get('guidelines'):
        chapter(CHAPTERS[7]); text_block(['guidelines'], sub=False)
    if any(lit.get(k) for k, _ in LIT) or texts.get('lit_text'):
        chapter(CHAPTERS[8])
        for k, t in LIT:
            if lit.get(k):
                B.append(_p(t, style='Heading2'))
                for i, x in enumerate(lit[k], 1):
                    B.append(_p(f"{i}. {x.get('text', '')}" + (f" — {x['url']}" if x.get('url') and x['url'] not in x.get('text', '') else '')))
        text_block(['lit_text'])
    rooms = res.get('rooms') or []
    if any(res.get(k) for k, _ in RES) or rooms or any(texts.get(k) for k in ('software_text', 'infosys_text', 'extra_res')):
        chapter(CHAPTERS[9])
        for k, t in RES:
            if res.get(k):
                B.append(_p(t, style='Heading2'))
                for i, x in enumerate(res[k], 1):
                    B.append(_p(f"{i}. {x.get('text', '')}" + (f" — {x['url']}" if x.get('url') and x['url'] not in x.get('text', '') else '')))
        text_block(['software_text', 'infosys_text', 'extra_res'])
        if rooms:
            B.append(_p('Материально-техническое обеспечение', style='Heading2'))
            B.append(_table([['Аудитория', 'Оснащение']] + [[r.get('room', ''), r.get('text', '')] for r in rooms], [1600, 7900]))
    if any(texts.get(k) for k in ('gia_program', 'gia_vkr_req', 'gia_control', 'gia_defense')):
        chapter(CHAPTERS[10]); text_block(['gia_program', 'gia_vkr_req', 'gia_control', 'gia_defense'])
    extra = [k for k in texts if k.startswith('mmis_') and texts[k]]
    if extra:
        chapter('Прочее')
        for k in extra:
            B.append(_p(k[5:], style='Heading2'))
            B.append(_p(texts[k]))
    pr = rpd.j('practice', {})
    if rpd.kind == 'practice' and any(pr.values()):
        chapter('Сведения о практике')
        for k, t in (('type', 'Тип практики'), ('method', 'Способ проведения'), ('report', 'Формы отчётности')):
            if pr.get(k):
                B.append(_p(f'{t}: {pr[k]}'))

    body = ''.join(B) + ('<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
                         '<w:pgMar w:top="1134" w:right="850" w:bottom="1134" w:left="1418" w:header="708" w:footer="708" w:gutter="0"/>'
                         '</w:sectPr>')
    document = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
                + body + '</w:body></w:document>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml',
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/>'
                   '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                   '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
                   '</Types>')
        z.writestr('_rels/.rels',
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
                   '</Relationships>')
        z.writestr('word/_rels/document.xml.rels',
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
                   '</Relationships>')
        z.writestr('word/document.xml', document)
        z.writestr('word/styles.xml', STYLES)
    return buf.getvalue()


def files_dir():
    import os
    url = os.environ.get('DATABASE_URL', '')
    if url.startswith('sqlite:///'):
        base = os.path.dirname('/' + url[len('sqlite:///'):].lstrip('/'))
    else:
        from config import INSTANCE_DIR
        base = INSTANCE_DIR
    d = os.path.join(base, 'rpd_files')
    os.makedirs(d, mode=0o700, exist_ok=True)
    return d


def safe_name(s):
    s = re.sub(r'[\\/:*?"<>|\r\n\t]+', ' ', s or 'РПД').strip()
    return re.sub(r'\s+', ' ', s)[:120] or 'РПД'
