"""Библиотека и РПД (3.7.45): каталог из ИРБИС, подбор литературы, книгообеспеченность, актуальность.

Откуда берутся книги (можно оба способа):
  • сервер ИРБИС64 — поиск прямо по каталогу библиотеки (протокол клиента ИРБИС64, обычно порт 6666);
    найденные книги запоминаются в своей таблице, число экземпляров обновляется кнопкой;
  • файл выгрузки из ИРБИС — ISO 2709 (RUSMARC или «родной» ИРБИС) или текстовый формат ИРБИС.
Книга хранится в таблице library_books: описание по ГОСТ Р 7.0.100–2018, год, экземпляры, ссылка на ЭБС.

Литература РПД — строки текста; с каталогом они сопоставляются по описанию (точно) или по заглавию и году
(для строк, набранных вручную). Обеспеченность: экземпляров на одного студента дисциплины (норма в настройках,
по умолчанию 0,5 для основной литературы); электронное издание с доступом через ЭБС — обеспечено полностью.

3.7.48: в демо вместо сети — учебный сервер ИРБИС (DemoIrbis) с записями из таблицы library_demo_irbis."""
import random
import re
import socket
from datetime import date, datetime, timezone

from extensions import db

ANSI, UTF = 'cp1251', 'utf-8'
NORM_DEFAULT = 0.5
YEARS_DEFAULT = 5
_ready = False
# статусы экземпляра в ИРБИС (910^A), которые не считаются: ещё не поступил, утерян, списан
_GONE = ('2', '4', '6')


# ── таблица каталога ─────────────────────────────────────────────────────────

def ensure():
    global _ready
    if _ready:
        return
    from sqlalchemy import inspect
    if 'library_books' not in inspect(db.engine).get_table_names():
        with db.engine.begin() as c:                       # отдельное соединение: не задевает текущую транзакцию
            c.execute(db.text(
                'CREATE TABLE IF NOT EXISTS library_books (id INTEGER PRIMARY KEY, source VARCHAR(10) NOT NULL, '
                'ext_id VARCHAR(80) NOT NULL, title VARCHAR(500), authors VARCHAR(500), year INTEGER, publisher VARCHAR(200), '
                'city VARCHAR(100), pages VARCHAR(40), isbn VARCHAR(60), url VARCHAR(500), copies INTEGER DEFAULT 0, '
                'gost TEXT, search TEXT, updated_at DATETIME, UNIQUE (source, ext_id))'))
            c.execute(db.text('CREATE INDEX IF NOT EXISTS ix_library_books_year ON library_books (year)'))
    _ready = True


COLS = ('id', 'source', 'ext_id', 'title', 'authors', 'year', 'publisher', 'city', 'pages', 'isbn', 'url', 'copies', 'gost', 'updated_at')


def _row(r):
    d = dict(zip(COLS, r))
    d['electronic'] = bool(d.get('url'))
    return d


def get(book_id):
    ensure()
    r = db.session.execute(db.text(f'SELECT {", ".join(COLS)} FROM library_books WHERE id=:i'), {'i': book_id}).first()
    return _row(r) if r else None


def count():
    ensure()
    return db.session.execute(db.text('SELECT COUNT(*), MAX(updated_at) FROM library_books')).first()


def upsert(b, source):
    """b: dict из to_book(). → id."""
    ensure()
    p = {k: b.get(k) for k in ('ext_id', 'title', 'authors', 'year', 'publisher', 'city', 'pages', 'isbn', 'url', 'copies', 'gost')}
    p['source'] = source
    p['search'] = norm(' '.join(str(b.get(k) or '') for k in ('title', 'authors', 'isbn', 'publisher', 'year')))
    p['at'] = datetime.now(timezone.utc).replace(tzinfo=None)
    ex = db.session.execute(db.text('SELECT id FROM library_books WHERE source=:source AND ext_id=:ext_id'), p).first()
    if ex:
        p['id'] = ex[0]
        db.session.execute(db.text(
            'UPDATE library_books SET title=:title, authors=:authors, year=:year, publisher=:publisher, city=:city, pages=:pages, '
            'isbn=:isbn, url=:url, copies=:copies, gost=:gost, search=:search, updated_at=:at WHERE id=:id'), p)
        return ex[0]
    db.session.execute(db.text(
        'INSERT INTO library_books (source, ext_id, title, authors, year, publisher, city, pages, isbn, url, copies, gost, search, updated_at) '
        'VALUES (:source, :ext_id, :title, :authors, :year, :publisher, :city, :pages, :isbn, :url, :copies, :gost, :search, :at)'), p)
    return db.session.execute(db.text('SELECT id FROM library_books WHERE source=:source AND ext_id=:ext_id'), p).first()[0]


def norm(s):
    s = (s or '').lower().replace('ё', 'е')
    return ' '.join(re.findall(r'[0-9a-zа-я]+', s))


def search_local(q, limit=30):
    ensure()
    words = [w for w in norm(q).split() if len(w) >= 2][:6]
    if not words:
        return []
    sql = f'SELECT {", ".join(COLS)} FROM library_books WHERE ' + ' AND '.join(f'search LIKE :w{i}' for i in range(len(words)))
    sql += ' ORDER BY year DESC, title LIMIT :lim'
    p = {f'w{i}': f'%{w}%' for i, w in enumerate(words)}
    p['lim'] = limit
    return [_row(r) for r in db.session.execute(db.text(sql), p).fetchall()]


# ── запись ИРБИС / RUSMARC → книга ──────────────────────────────────────────

def sub(value):
    """'^AИванов^BИ. И.' → {'a': 'Иванов', 'b': 'И. И.'} (первое повторение кода; код в нижнем регистре)."""
    out = {}
    parts = (value or '').split('^')
    if parts[0].strip():
        out['_'] = parts[0].strip()
    for p in parts[1:]:
        if p:
            out.setdefault(p[0].lower(), p[1:].strip())
    return out


def _initials(given):
    """'Иван Петрович' или 'И. П.' или 'И.П.' → 'И. П.'"""
    given = (given or '').replace('.', '. ').split()
    return ' '.join(w[0].upper() + '.' for w in given if w and w[0].isalpha())


def _person(f):
    surname = (f.get('a') or '').strip(' ,')
    ini = _initials(f.get('g') or f.get('b') or '')
    return surname, ini


def to_book(fields, ext_id):
    """fields: [(метка:int, значение с подполями)] → книга. Поддерживает поля ИРБИС (IBIS) и RUSMARC."""
    by = {}
    for tag, val in fields:
        by.setdefault(tag, []).append(sub(val))
    one = lambda tag: by.get(tag, [{}])[0]
    persons = [_person(f) for f in by.get(700, []) + by.get(701, []) if f.get('a')]
    t = one(200)
    title = (t.get('a') or t.get('_') or '').strip()
    if not title:
        t461 = one(461)
        title = (t461.get('c') or '').strip()
    subtitle = (t.get('e') or '').strip()
    resp = (t.get('f') or '').strip()
    vol = (t.get('v') or '').strip()
    edition = (one(205).get('a') or '').strip()
    p210 = one(210)
    city = (p210.get('a') or '').strip()
    publisher = (p210.get('c') or '').strip()
    y = re.search(r'(1[89]\d\d|20\d\d)', p210.get('d') or '')
    year = int(y.group(1)) if y else None
    pages = (one(215).get('a') or '').strip()
    isbn = (one(10).get('a') or '').strip()
    url = ''
    for f in by.get(951, []) + by.get(856, []):
        u = f.get('i') or f.get('u') or ''
        if u.startswith('http'):
            url = u
            break
    copies = 0
    for f in by.get(910, []):
        if (f.get('a') or '0')[:1] in _GONE:
            continue
        n = f.get('1') or ''
        copies += int(n) if n.isdigit() and int(n) > 0 else 1
    for f in by.get(899, []) + by.get(852, []):          # RUSMARC: место хранения / экземпляры
        n = f.get('t') or f.get('1') or ''
        copies += int(n) if n.isdigit() else 1
    book = {'ext_id': str(ext_id)[:80], 'title': title[:500], 'authors': ', '.join(f'{s} {i}'.strip() for s, i in persons)[:500],
            'year': year, 'publisher': publisher[:200], 'city': city[:100], 'pages': pages[:40], 'isbn': isbn[:60],
            'url': url[:500], 'copies': copies}
    book['gost'] = gost(persons, title, subtitle, resp, vol, edition, city, publisher, year, pages, isbn, url)
    return book


def gost(persons, title, subtitle='', resp='', vol='', edition='', city='', publisher='', year=None, pages='', isbn='', url=''):
    """Библиографическое описание по ГОСТ Р 7.0.100–2018 (упрощённо, для списка литературы РПД)."""
    out = ''
    head = persons[0] if persons and len(persons) <= 3 else None
    if head:
        out = f'{head[0]}, {head[1]} '.replace(' ,', ',') if head[1] else f'{head[0]}. '
    out += title.rstrip('. ')
    if subtitle:
        out += f' : {subtitle}'
    if vol:
        out += f'. {vol}'
    if resp:
        out += f' / {resp}'
    elif persons:
        names = [f'{i} {s}'.strip() for s, i in persons[:3]]
        out += ' / ' + (', '.join(names) if len(persons) <= 3 else names[0] + ' [и др.]')
    if edition:
        out += f'. – {edition.rstrip(".")}'
    place = ' : '.join(x for x in (city, publisher) if x)
    if place or year:
        out += '. – ' + place + (f', {year}' if year and place else (str(year) if year else ''))
    if pages:
        pg = pages if re.search(r'[а-яa-z]', pages, re.I) else f'{pages} с'
        out += f'. – {pg.rstrip(".")}'
    if isbn:
        out += f'. – ISBN {isbn}'
    if url:
        out += f'. – URL: {url}. – Текст : электронный'
    else:
        out += '. – Текст : непосредственный'
    return re.sub(r'\s+', ' ', out).strip() + '.'


# ── файлы выгрузки ───────────────────────────────────────────────────────────

def _decode(b):
    for enc in ('utf-8', 'cp1251'):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode('cp1251', errors='replace')


def parse_iso(data):
    """ISO 2709 (RUSMARC / выгрузка ИРБИС) → [(ext_id, [(метка, значение)])]."""
    out = []
    for i, rec in enumerate(data.split(b'\x1d')):
        rec = rec.lstrip(b'\r\n')
        if len(rec) < 25:
            continue
        try:
            base = int(rec[12:17])
        except ValueError:
            continue
        directory = rec[24:base - 1]
        fields, ctl = [], None
        for j in range(0, len(directory) - 11, 12):
            ent = directory[j:j + 12]
            try:
                tag, ln, st = int(ent[:3]), int(ent[3:7]), int(ent[7:12])
            except ValueError:
                continue
            raw = rec[base + st: base + st + ln].rstrip(b'\x1e')
            if tag < 10:
                val = _decode(raw)
                if tag == 1:
                    ctl = val.strip()
                fields.append((tag, val))
                continue
            parts = raw.split(b'\x1f')
            val = ''.join('^' + _decode(p[:1]) + _decode(p[1:]) for p in parts[1:] if p)
            if not val:
                val = _decode(parts[0][2:] if len(parts[0]) > 2 else parts[0])
            fields.append((tag, val))
        out.append((ctl or f'iso{i + 1}', fields))
    return out


def parse_irbis_text(text):
    """Текстовая выгрузка ИРБИС: строки «#700: ^AИванов^BИ. И.», записи разделены «*****»."""
    out, fields, n = [], [], 0
    for line in text.replace('\r', '').split('\n'):
        if line.startswith('*****'):
            if fields:
                n += 1
                out.append((f'txt{n}', fields))
            fields = []
            continue
        m = re.match(r'^#(\d{1,4}):\s?(.*)$', line)
        if m:
            fields.append((int(m.group(1)), m.group(2)))
    if fields:
        out.append((f'txt{n + 1}', fields))
    return out


def import_file(data, filename=''):
    """Загрузить выгрузку каталога. → (добавлено/обновлено, пропущено)."""
    head = data[:2000]
    text_like = b'\x1e' not in head and (head.lstrip()[:1] == b'#' or b'\n#' in head)
    recs = parse_irbis_text(_decode(data)) if text_like else parse_iso(data)
    source = 'file'
    ok = bad = 0
    for ext, fields in recs:
        b = to_book(fields, ext if not str(ext).startswith(('iso', 'txt')) else _fp(fields))
        if not b['title']:
            bad += 1
            continue
        upsert(b, source)
        ok += 1
    db.session.commit()
    return ok, bad


def _fp(fields):
    """Ключ записи без контрольного номера: заглавие + год + ISBN."""
    b = to_book(fields, '')
    return norm(f'{b["title"]} {b["year"] or ""} {b["isbn"]}')[:80] or 'x'


# ── сервер ИРБИС64 ───────────────────────────────────────────────────────────

class IrbisError(Exception):
    pass


ERR = {-3337: 'клиент уже зарегистрирован', -3333: 'нет такого пользователя ИРБИС', -3332: 'неверный пароль ИРБИС',
       -4444: 'неверный пароль ИРБИС', -140: 'MFN вне пределов базы', -400: 'ошибка открытия файла базы',
       -1111: 'ошибка сервера при выполнении', -2222: 'неверный протокол', -3334: 'клиент не зарегистрирован',
       -3335: 'клиент не зарегистрирован', -3336: 'неверный идентификатор клиента'}


class Irbis:
    """Клиент ИРБИС64: регистрация, поиск, чтение записи, отключение. Каждая команда — отдельное соединение."""

    def __init__(self, host, port=6666, user='', password='', database='IBIS', timeout=10):
        self.host, self.port, self.user, self.password = host, int(port or 6666), user or '', password or ''
        self.db, self.timeout = database or 'IBIS', timeout
        self.client_id = random.randint(100000, 999999)
        self.qid = 1

    def _send(self, cmd, params):
        body = bytearray()
        for line, enc in [(cmd, ANSI), ('C', ANSI), (cmd, ANSI), (str(self.client_id), ANSI), (str(self.qid), ANSI),
                          (self.password, ANSI), (self.user, ANSI), ('', ANSI), ('', ANSI), ('', ANSI)] + params:
            body += (line or '').encode(enc, errors='replace') + b'\n'
        self.qid += 1
        packet = str(len(body)).encode(ANSI) + b'\n' + bytes(body)
        try:
            with socket.create_connection((self.host, self.port), timeout=self.timeout) as s:
                s.sendall(packet)
                buf = bytearray()
                while True:
                    chunk = s.recv(65536)
                    if not chunk:
                        break
                    buf += chunk
                    if len(buf) > 20_000_000:
                        break
        except socket.timeout:
            raise IrbisError(f'сервер {self.host}:{self.port} не ответил за {self.timeout} с')
        except OSError as e:
            raise IrbisError(f'нет связи с {self.host}:{self.port} ({e.strerror or e})')
        lines = bytes(buf).split(b'\r\n')
        if len(lines) < 11:
            raise IrbisError('сервер ответил не по протоколу ИРБИС64 — проверьте адрес и порт')
        rest = lines[10:]
        try:
            code = int(rest[0].decode(ANSI).strip() or 0)
        except ValueError:
            raise IrbisError('непонятный ответ сервера ИРБИС')
        return code, rest[1:]

    def connect(self):
        for _ in range(2):
            code, _rest = self._send('A', [(self.user, ANSI), (self.password, ANSI)])
            if code == -3337:
                self.client_id = random.randint(100000, 999999)
                continue
            if code < 0:
                raise IrbisError(ERR.get(code, f'сервер отказал во входе (код {code})'))
            return True
        raise IrbisError('сервер не принял подключение')

    def disconnect(self):
        try:
            self._send('B', [(self.user, ANSI)])
        except IrbisError:
            pass

    def search(self, expression, limit=30):
        code, rest = self._send('K', [(self.db, ANSI), (expression, UTF), (str(limit), ANSI), ('1', ANSI), ('', ANSI),
                                      ('0', ANSI), ('0', ANSI), ('', ANSI)])
        if code < 0:
            raise IrbisError(ERR.get(code, f'ошибка поиска (код {code})'))
        found = int(rest[0] or 0) if rest and rest[0].strip().isdigit() else 0
        mfns = []
        for ln in rest[1:]:
            s = ln.decode(ANSI, errors='replace').strip()
            if not s:
                break
            n = s.split('#', 1)[0]
            if n.isdigit():
                mfns.append(int(n))
        return found, mfns[:limit]

    def read(self, mfn):
        code, rest = self._send('C', [(self.db, ANSI), (str(mfn), ANSI), ('0', ANSI)])
        if code < 0:
            return None
        text = [ln.decode(UTF, errors='replace') for ln in rest]
        if len(text) < 2:
            return None
        first = text[0].split('#')
        status = int(first[1]) if len(first) > 1 and first[1].strip().lstrip('-').isdigit() else 0
        if status & 1:                                     # логически удалённая запись
            return None
        fields = []
        for ln in text[2:]:
            if '#' in ln:
                t, v = ln.split('#', 1)
                if t.strip().isdigit():
                    fields.append((int(t), v))
        return fields


def settings():
    from utils.settings import get_setting
    def f(k, d=''):
        try:
            return get_setting(k) or d
        except Exception:
            return d
    try:
        norm_ = float(str(f('library_norm', NORM_DEFAULT)).replace(',', '.'))
    except ValueError:
        norm_ = NORM_DEFAULT
    try:
        years = int(f('library_years', YEARS_DEFAULT))
    except ValueError:
        years = YEARS_DEFAULT
    return {'host': f('irbis_host'), 'port': f('irbis_port', '6666'), 'user': f('irbis_user'), 'password': f('irbis_password'),
            'db': f('irbis_db', 'IBIS'), 'norm': norm_ if norm_ > 0 else NORM_DEFAULT, 'years': years if years > 0 else YEARS_DEFAULT}


class DemoIrbis:
    """3.7.48: учебный сервер ИРБИС64 для демо. Ведёт себя как настоящий (вход, поиск по словарям K/A/T с усечением,
    чтение записи по MFN), а записи берёт из таблицы library_demo_irbis — её наполняет демо-сид.
    В демо в сеть не ходим никогда: посетитель не может заставить сервер подключаться к чужим адресам."""
    demo = True

    def __init__(self, host, port=6666, user='', password='', database='IBIS', timeout=10):
        self.host, self.port, self.user, self.password = host, int(port or 6666), user or '', password or ''
        self.db, self.timeout = database or 'IBIS', timeout

    def _rows(self):
        try:
            return db.session.execute(db.text('SELECT mfn, fields FROM library_demo_irbis ORDER BY mfn')).fetchall()
        except Exception:
            db.session.rollback()
            return []

    def connect(self):
        if not self.user:
            raise IrbisError(ERR[-3333])
        if not self._rows():
            raise IrbisError(f'нет связи с {self.host}:{self.port} (учебный сервер ИРБИС пуст — демо-данные ещё не созданы)')
        return True

    def disconnect(self):
        pass

    @staticmethod
    def _words(fields):
        return norm(' '.join(re.sub(r'\^[0-9A-Za-z]', ' ', v) for _t, v in fields)).split()

    def search(self, expression, limit=30):
        import json
        groups = []
        for part in (expression or '').split(' * '):
            pre = {norm(t) for t in re.findall(r'"[A-Z]+=([^"$]*)\$?"', part)}
            pre.discard('')
            if pre:
                groups.append(pre)
        if not groups:
            raise IrbisError(ERR[-1111])
        mfns = []
        for mfn, raw in self._rows():
            words = self._words(json.loads(raw))
            if all(any(w.startswith(p) for w in words for p in g) for g in groups):
                mfns.append(mfn)
        mfns.sort(reverse=True)                            # новые поступления первыми
        return len(mfns), mfns[:limit]

    def read(self, mfn):
        import json
        r = db.session.execute(db.text('SELECT fields FROM library_demo_irbis WHERE mfn=:m'), {'m': mfn}).first()
        return [(int(t), v) for t, v in json.loads(r[0])] if r else None


def _new(S, timeout=10):
    try:
        from utils.demo import is_demo
        demo = is_demo()
    except Exception:
        demo = False
    return (DemoIrbis if demo else Irbis)(S['host'], S['port'], S['user'], S['password'], S['db'], timeout=timeout)


def client(S=None):
    S = S or settings()
    if not S['host']:
        return None
    return _new(S)


def expression(q):
    """Строка поиска → запрос ИРБИС: каждое слово — по ключевым словам, авторам и заглавию (с усечением)."""
    words = [w for w in re.findall(r'[0-9A-Za-zА-Яа-яЁё\-]+', q or '') if len(w) >= 2][:5]
    if not words:
        return ''
    part = lambda w: f'("K={w.upper()}$" + "A={w.upper()}$" + "T={w.upper()}$")'
    return ' * '.join(part(w) for w in words)


def search_irbis(q, limit=20):
    """Поиск на сервере ИРБИС с запоминанием найденного. → (книги, всего найдено)."""
    cl = client()
    if cl is None:
        return [], 0
    expr = expression(q)
    if not expr:
        return [], 0
    cl.connect()
    try:
        found, mfns = cl.search(expr, limit)
        ids = []
        for mfn in mfns:
            f = cl.read(mfn)
            if f:
                b = to_book(f, f'{cl.db}:{mfn}')
                if b['title']:
                    ids.append(upsert(b, 'irbis'))
        db.session.commit()
    finally:
        cl.disconnect()
    return [get(i) for i in ids], found


def refresh_irbis(book_ids):
    """Обновить из ИРБИС описание и экземпляры уже известных книг. → обновлено."""
    cl = client()
    if cl is None:
        return 0
    cl.connect()
    n = 0
    try:
        for bid in book_ids:
            b = get(bid)
            if not b or b['source'] != 'irbis' or ':' not in b['ext_id']:
                continue
            dbn, mfn = b['ext_id'].rsplit(':', 1)
            cl.db = dbn
            f = cl.read(int(mfn)) if mfn.isdigit() else None
            if f:
                upsert(to_book(f, b['ext_id']), 'irbis')
                n += 1
        db.session.commit()
    finally:
        cl.disconnect()
    return n


def test_connection(S):
    cl = _new(S, timeout=8)
    cl.connect()
    try:
        found, _ = cl.search('"K=А$"', 1)
    finally:
        cl.disconnect()
    return found


# ── литература РПД ↔ каталог ────────────────────────────────────────────────

_YEAR = re.compile(r'\b(19[5-9]\d|20[0-4]\d)\b')


def _title_words(title):
    return [w for w in norm(title).split() if len(w) >= 4][:8]


def match(text):
    """Строка литературы → книга каталога или None. Сначала точное описание, потом заглавие + год."""
    ensure()
    t = (text or '').split(' | ')[0].strip()
    if not t:
        return None
    r = db.session.execute(db.text(f'SELECT {", ".join(COLS)} FROM library_books WHERE gost=:g LIMIT 1'), {'g': t}).first()
    if r:
        return _row(r)
    nt = norm(t)
    years = set(int(y) for y in _YEAR.findall(t))
    longest = max((w for w in nt.split() if len(w) >= 5), key=len, default='')
    if not longest:
        return None
    cands = db.session.execute(db.text(f'SELECT {", ".join(COLS)} FROM library_books WHERE search LIKE :w LIMIT 200'),
                               {'w': f'%{longest}%'}).fetchall()
    best, score = None, 0
    for c in cands:
        b = _row(c)
        tw = _title_words(b['title'])
        if not tw:
            continue
        hit = sum(1 for w in tw if w in nt) / len(tw)
        if b['year'] and years and b['year'] not in years:
            continue
        sc = hit + (0.2 if b['year'] and b['year'] in years else 0)
        if hit >= 0.8 and sc > score:
            best, score = b, sc
    return best


def _maps():
    """Кто что изучает (один раз на запрос): дисциплина → группы (нагрузка), план → группы, группа → студентов."""
    try:
        from flask import g
        if hasattr(g, '_lb_maps'):
            return g._lb_maps
    except Exception:
        g = None
    from models import Student, Workload
    by_title, by_plan = {}, {}
    for gid, pid, t in db.session.query(Workload.group_id, Workload.academic_plan_id, Workload.subject_id).filter(
            Workload.group_id.isnot(None)).all():
        if pid:
            by_plan.setdefault(pid, set()).add(gid)
    from models import Subject
    titles = {s.id: norm(s.title) for s in Subject.query.all()}
    for gid, sid in db.session.query(Workload.group_id, Workload.subject_id).filter(Workload.group_id.isnot(None)).distinct():
        if sid in titles:
            by_title.setdefault(titles[sid], set()).add(gid)
    try:
        from models import LoadRow
        for gid, t in db.session.query(LoadRow.group_id, LoadRow.title).filter(LoadRow.group_id.isnot(None)).distinct():
            by_title.setdefault(norm(t), set()).add(gid)
    except Exception:
        pass
    per_group = dict(db.session.query(Student.group_id, db.func.count(Student.id)).filter(
        db.or_(Student.status.is_(None), Student.status == 'active')).group_by(Student.group_id).all())
    from models import StudentGroup
    groups = {x.id: x for x in StudentGroup.query.all() if not getattr(x, 'is_archived', False)}
    m = {'title': by_title, 'plan': by_plan, 'n': per_group, 'groups': groups}
    if g is not None:
        g._lb_maps = m
    return m


def students_for(rpd):
    """Сколько студентов изучают дисциплину: группы, где она есть в нагрузке (по названию), иначе группы плана РПД."""
    m = _maps()
    gids = set(m['title'].get(norm(rpd.title), set()))
    if not gids and rpd.plan_id:
        gids = set(m['plan'].get(rpd.plan_id, set()))
    gids = {x for x in gids if x in m['groups']}
    return sum(m['n'].get(x, 0) for x in gids), sorted(m['groups'][x].name for x in gids)


def check_rpd(rpd, S=None, students=None):
    """Литература РПД: каждая строка — книга каталога, экземпляры, обеспеченность, актуальность."""
    S = S or settings()
    lit = rpd.j('lit', {}) or {}
    n, groups = (students, []) if students is not None else students_for(rpd)
    old_from = date.today().year - S['years']
    out = {'students': n, 'groups': groups, 'norm': S['norm'], 'years': S['years'], 'lists': {}, 'flags': {}}
    flags = {'missing': 0, 'old': 0, 'short': 0, 'main': 0, 'main_ok': 0}
    for key in ('main', 'extra', 'method'):
        rows = []
        for it in lit.get(key) or []:
            text = it.get('text') or ''
            b = match(text)
            years = [int(y) for y in _YEAR.findall(text)]
            year = b['year'] if b and b['year'] else (max(years) if years else None)
            electronic = bool((b and b['url']) or it.get('url') or 'электрон' in text.lower() or 'url:' in text.lower())
            copies = b['copies'] if b else None
            ratio = None
            if electronic:
                ratio = None
            elif b and n:
                ratio = round(copies / n, 2)
            st = []
            if not b and not electronic:
                st.append('missing')
            if year and year < old_from and key == 'main':
                st.append('old')
            if key == 'main' and not electronic and b is not None and n and copies / n < S['norm']:
                st.append('short')
            rows.append({'text': text, 'book': b, 'year': year, 'electronic': electronic, 'copies': copies, 'ratio': ratio, 'st': st})
            if key == 'main':
                for s_ in st:
                    flags[s_] += 1
                flags['main'] += 1
                if not st:
                    flags['main_ok'] += 1
        out['lists'][key] = rows
    out['flags'] = flags
    out['ok'] = flags['main'] > 0 and not flags['short'] and not flags['missing'] and not flags['old']
    return out
