"""License Server — модели базы данных."""
from datetime import datetime, timezone
from extensions import db


def utcnow():
    """Возвращает текущее время UTC."""
    return datetime.now(timezone.utc)



def _hash_password(pwd):
    from werkzeug.security import generate_password_hash
    return generate_password_hash(pwd)


def _verify_password(obj, pwd):
    """Проверка пароля. Старые хеши вида sha256(salt+pwd) при успешном входе
    прозрачно перехешируются (новый хеш сохранится при ближайшем commit)."""
    import hashlib, hmac
    from werkzeug.security import check_password_hash
    stored = obj.password_hash or ''
    if stored.startswith(('scrypt:', 'pbkdf2:')):
        return check_password_hash(stored, pwd)
    try:
        salt, h = stored.split(':', 1)
    except ValueError:
        return False
    ok = hmac.compare_digest(hashlib.sha256((salt + pwd).encode()).hexdigest(), h)
    if ok:
        obj.password_hash = _hash_password(pwd)
    return ok


def _make_aware(dt):
    """
    Делает datetime timezone-aware.
    SQLite хранит без tzinfo — добавляем UTC.
    MySQL/PostgreSQL возвращают aware — оставляем как есть.
    """
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


class License(db.Model):
    """Лицензионный ключ"""
    __tablename__ = 'licenses'

    id          = db.Column(db.Integer, primary_key=True)
    key         = db.Column(db.String(64), unique=True, nullable=False, index=True)
    customer    = db.Column(db.String(200), nullable=False)       # название организации
    email       = db.Column(db.String(200), nullable=True)
    plan        = db.Column(db.String(50), default='basic')       # basic / pro / enterprise
    max_users   = db.Column(db.Integer, default=50)
    max_installs= db.Column(db.Integer, default=1)

    is_active   = db.Column(db.Boolean, default=True)
    issued_at   = db.Column(db.DateTime(timezone=True), default=utcnow)
    expires_at  = db.Column(db.DateTime(timezone=True), nullable=True)  # None = бессрочная

    note        = db.Column(db.Text, nullable=True)

    # Связи
    installs    = db.relationship('LicenseInstall', back_populates='license',
                                  cascade='all, delete-orphan')
    feedback    = db.relationship('FeedbackItem',   back_populates='license')

    @property
    def is_expired(self):
        if self.expires_at is None:
            return False
        return utcnow() > _make_aware(self.expires_at)

    @property
    def is_valid(self):
        return self.is_active and not self.is_expired

    @property
    def installs_count(self):
        return len(self.installs)

    def to_dict(self):
        return {
            'key':          self.key,
            'customer':     self.customer,
            'plan':         self.plan,
            'max_users':    self.max_users,
            'max_installs': self.max_installs,
            'is_active':    self.is_active,
            'is_valid':     self.is_valid,
            'is_expired':   self.is_expired,
            'issued_at':    _make_aware(self.issued_at).isoformat() if self.issued_at else None,
            'expires_at':   _make_aware(self.expires_at).isoformat() if self.expires_at else None,
            'installs_count': self.installs_count,
            'features':     self._plan_features(),
        }

    def _plan_features(self):
        features = {
            'basic':      ['feedback', 'reports', 'up_to_50_users'],
            'pro':        ['feedback', 'reports', 'up_to_500_users', 'api_access', 'priority_support'],
            'enterprise': ['feedback', 'reports', 'unlimited_users', 'api_access',
                           'priority_support', 'custom_domain', 'sla'],
        }
        return features.get(self.plan, features['basic'])


class LicenseInstall(db.Model):
    """Отдельная установка приложения по лицензии"""
    __tablename__ = 'license_installs'

    id          = db.Column(db.Integer, primary_key=True)
    license_id  = db.Column(db.Integer, db.ForeignKey('licenses.id'), nullable=False)
    instance_id = db.Column(db.String(64), nullable=False)   # UUID инсталляции
    hostname    = db.Column(db.String(200), nullable=True)
    ip_address  = db.Column(db.String(45), nullable=True)
    app_version = db.Column(db.String(30), nullable=True)
    activated_at= db.Column(db.DateTime(timezone=True), default=utcnow)
    last_seen   = db.Column(db.DateTime(timezone=True), default=utcnow)
    is_active   = db.Column(db.Boolean, default=True)

    license     = db.relationship('License', back_populates='installs')

    __table_args__ = (
        db.UniqueConstraint('license_id', 'instance_id', name='uq_license_instance'),
    )


class FeedbackItem(db.Model):
    """Обращение от клиентского приложения"""
    __tablename__ = 'feedback_items'

    id                  = db.Column(db.Integer, primary_key=True)
    external_id         = db.Column(db.String(50), nullable=True)   # ID в клиентском приложении
    license_id          = db.Column(db.Integer, db.ForeignKey('licenses.id'), nullable=True)

    # Тип и содержание
    type                = db.Column(db.String(20), nullable=False, default='other')  # bug/feature/question/other
    title               = db.Column(db.String(200), nullable=False)
    description         = db.Column(db.Text, nullable=False)
    priority            = db.Column(db.String(20), default='medium')  # low/medium/high/critical
    status              = db.Column(db.String(20), default='new')     # new/in_progress/resolved/rejected

    # Метаданные клиента
    username            = db.Column(db.String(100), nullable=True)
    user_id             = db.Column(db.String(50), nullable=True)
    page_url            = db.Column(db.String(500), nullable=True)
    browser_info        = db.Column(db.String(300), nullable=True)
    client_timezone     = db.Column(db.String(50), default='UTC')
    app_version         = db.Column(db.String(30), nullable=True)

    # Ответ разработчика
    developer_response  = db.Column(db.Text, nullable=True)
    responded_at        = db.Column(db.DateTime(timezone=True), nullable=True)

    # Webhook обратно клиенту
    webhook_url         = db.Column(db.String(500), nullable=True)
    webhook_sent        = db.Column(db.Boolean, default=False)
    webhook_sent_at     = db.Column(db.DateTime(timezone=True), nullable=True)

    # Временны́е метки
    created_at          = db.Column(db.DateTime(timezone=True), default=utcnow)
    updated_at          = db.Column(db.DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    resolved_at         = db.Column(db.DateTime(timezone=True), nullable=True)

    # Флаг прочитанности оператором
    is_read             = db.Column(db.Boolean, default=False)

    license             = db.relationship('License', back_populates='feedback')

    def to_dict(self):
        return {
            'id':                 self.id,
            'external_id':        self.external_id,
            'type':               self.type,
            'title':              self.title,
            'description':        self.description,
            'priority':           self.priority,
            'status':             self.status,
            'username':           self.username,
            'page_url':           self.page_url,
            'developer_response': self.developer_response,
            'created_at':         self.created_at.isoformat() if self.created_at else None,
            'updated_at':         self.updated_at.isoformat() if self.updated_at else None,
            'resolved_at':        self.resolved_at.isoformat() if self.resolved_at else None,
        }



class FeedbackMessage(db.Model):
    """История переписки по обращению на License Server."""
    __tablename__ = 'feedback_messages'

    id          = db.Column(db.Integer, primary_key=True)
    feedback_id = db.Column(db.Integer, db.ForeignKey('feedback_items.id',
                            ondelete='CASCADE'), nullable=False)
    sender_type = db.Column(db.String(20), nullable=False, default='support')
    # 'support' — ответ оператора, 'client' — уточнение от клиента, 'system' — авто
    sender_name = db.Column(db.String(100), nullable=True)
    body        = db.Column(db.Text, nullable=False)
    body_hash   = db.Column(db.String(64), nullable=True, index=True)
    is_read     = db.Column(db.Boolean, default=False, nullable=False, server_default='0')
    read_at     = db.Column(db.DateTime(timezone=True), nullable=True)
    created_at  = db.Column(db.DateTime(timezone=True), default=utcnow)

    item = db.relationship('FeedbackItem',
                           backref=db.backref('messages', lazy='dynamic',
                                              order_by='FeedbackMessage.created_at',
                                              cascade='all, delete-orphan'))

    def to_dict(self):
        from models import restore_plaintext_body
        return {
            'id':          self.id,
            'sender_type': self.sender_type,
            'sender_name': self.sender_name,
            'body':        restore_plaintext_body(self),
            'created_at':  _make_aware(self.created_at).isoformat() if self.created_at else None,
            'is_read':     bool(self.is_read),
            'read_at':     _make_aware(self.read_at).isoformat() if self.read_at else None,
        }


class Registration(db.Model):
    """Заявка на регистрацию нового клиента."""
    __tablename__ = 'registrations'

    id           = db.Column(db.Integer, primary_key=True)
    org_name     = db.Column(db.String(200), nullable=False)
    subdomain    = db.Column(db.String(100), nullable=False, unique=True)
    admin_email  = db.Column(db.String(200), nullable=False)
    admin_name   = db.Column(db.String(200), nullable=False)
    plan         = db.Column(db.String(50),  default='pro')
    institution_type = db.Column(db.String(20), default='spo')  # school / spo / vuz
    max_users    = db.Column(db.Integer,     default=50)
    status       = db.Column(db.String(30),  default='pending')
    # pending → deploying → active → failed
    deploy_log   = db.Column(db.Text,        default='')
    deploy_port  = db.Column(db.Integer,     nullable=True)
    license_id   = db.Column(db.Integer, db.ForeignKey('licenses.id'), nullable=True)
    created_at   = db.Column(db.DateTime(timezone=True), default=utcnow)
    deployed_at  = db.Column(db.DateTime(timezone=True), nullable=True)
    consent_pd_at = db.Column(db.DateTime(timezone=True), nullable=True)  # дата согласия на обработку ПД (152-ФЗ)
    deletion_requested_at = db.Column(db.DateTime(timezone=True), nullable=True)  # запрос на удаление (152-ФЗ, право на удаление)

    def __repr__(self):
        return f'<Registration {self.subdomain} [{self.status}]>'


class ClientAccount(db.Model):
    """Аккаунт клиента для личного кабинета."""
    __tablename__ = 'client_accounts'

    id           = db.Column(db.Integer, primary_key=True)
    email        = db.Column(db.String(200), unique=True, nullable=False)
    name         = db.Column(db.String(200), nullable=False)
    password_hash= db.Column(db.String(256), nullable=False)
    # Deprecated: только для безопасной миграции старых БД; приложение не читает поле.
    plain_password= db.Column(db.String(200), nullable=True)
    is_active    = db.Column(db.Boolean, default=True)
    created_at   = db.Column(db.DateTime(timezone=True), default=utcnow)
    last_login   = db.Column(db.DateTime(timezone=True), nullable=True)

    # Связь с регистрациями через email
    @property
    def registrations(self):
        return Registration.query.filter_by(admin_email=self.email).all()

    def set_password(self, pwd):
        self.password_hash = _hash_password(pwd)
        self.plain_password = None

    def check_password(self, pwd):
        return _verify_password(self, pwd)

    def __repr__(self):
        return f'<ClientAccount {self.email}>'


class AdminUser(db.Model):
    """Дополнительные администраторы License Server."""
    __tablename__ = 'admin_users'

    id           = db.Column(db.Integer, primary_key=True)
    username     = db.Column(db.String(80), unique=True, nullable=False)
    email        = db.Column(db.String(200), unique=True, nullable=False)
    password_hash= db.Column(db.String(256), nullable=False)
    # Deprecated: только для безопасной миграции старых БД; приложение не читает поле.
    plain_password= db.Column(db.String(200), nullable=True)
    full_name    = db.Column(db.String(200), nullable=True)
    is_active    = db.Column(db.Boolean, default=True)
    is_superadmin= db.Column(db.Boolean, default=False)
    created_at   = db.Column(db.DateTime(timezone=True), default=utcnow)
    last_login   = db.Column(db.DateTime(timezone=True), nullable=True)

    def set_password(self, pwd):
        self.password_hash = _hash_password(pwd)
        self.plain_password = None

    def check_password(self, pwd):
        return _verify_password(self, pwd)

    def __repr__(self):
        return f'<AdminUser {self.username}>'



class ServerSetting(db.Model):
    """Настройки License Server, хранятся в БД."""
    __tablename__ = 'server_settings'
    id    = db.Column(db.Integer, primary_key=True)
    key   = db.Column(db.String(100), unique=True, nullable=False)
    value = db.Column(db.Text, default='')
    category = db.Column(db.String(50), default='general')

    @staticmethod
    def get(key, default=''):
        try:
            s = ServerSetting.query.filter_by(key=key).first()
            return s.value if s and s.value else default
        except Exception:
            return default

    @staticmethod
    def set(key, value, category='general'):
        try:
            s = ServerSetting.query.filter_by(key=key).first()
            if s:
                s.value = value
            else:
                db.session.add(ServerSetting(key=key, value=value, category=category))
            db.session.commit()
        except Exception:
            db.session.rollback()




# ══════════════════════════════════════════════════════════════════════════════
# УПРАВЛЕНИЕ АДМИНИСТРАТОРАМИ
# ══════════════════════════════════════════════════════════════════════════════


class SeoSettings(db.Model):
    """Настройки SEO для лендинга — редактируется через /admin/seo"""
    __tablename__ = 'seo_settings'

    id = db.Column(db.Integer, primary_key=True)
    key = db.Column(db.String(64), unique=True, nullable=False)
    value = db.Column(db.Text, nullable=True)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)

    @classmethod
    def get(cls, key, default=''):
        row = cls.query.filter_by(key=key).first()
        return row.value if row and row.value is not None else default

    @classmethod
    def set(cls, key, value):
        row = cls.query.filter_by(key=key).first()
        if row:
            row.value = value
        else:
            row = cls(key=key, value=value)
            db.session.add(row)
        db.session.commit()

    @classmethod
    def get_all(cls):
        return {row.key: row.value for row in cls.query.all()}


class PageView(db.Model):
    """Учёт посещений лендинга для простой статистики."""
    __tablename__ = 'page_views'

    id = db.Column(db.Integer, primary_key=True)
    path = db.Column(db.String(255), nullable=False, default='/')
    ip_hash = db.Column(db.String(64), nullable=True)   # хэш IP для уникальности, без хранения самого IP
    referrer = db.Column(db.String(255), nullable=True)
    user_agent = db.Column(db.String(255), nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow, index=True)
    # ls-pv-honest: human — человек (скрипт страницы подтвердил), bot — робот, wait — ждёт подтверждения,
    # old — записано до честного учёта (не проверялось)
    kind = db.Column(db.String(8), nullable=True, index=True)
    reason = db.Column(db.String(40), nullable=True)
    token = db.Column(db.String(32), nullable=True, index=True)

    # ── ls-pv-honest: люди отдельно от роботов ──
    @classmethod
    def _cut(cls):
        import datetime as _dt
        return utcnow() - _dt.timedelta(minutes=30)

    @classmethod
    def daily_stats(cls, days=14):
        """[(день, люди: просмотры и уникальные, роботы: просмотры и уникальные, ждут, старый учёт)].
        views/unique — люди (как и раньше, их видят графики и конверсия); в днях до честного учёта — старые записи."""
        import datetime as _dt
        from sqlalchemy import case, func
        since = utcnow() - _dt.timedelta(days=days)
        cut = cls._cut()
        botlike = (cls.kind == 'bot') | ((cls.kind == 'wait') & (cls.created_at < cut))
        rows = (db.session.query(
            func.date(cls.created_at).label('day'),
            func.sum(case((cls.kind == 'human', 1), else_=0)).label('hv'),
            func.count(func.distinct(case((cls.kind == 'human', cls.ip_hash)))).label('hu'),
            func.sum(case((botlike, 1), else_=0)).label('bv'),
            func.count(func.distinct(case((botlike, cls.ip_hash)))).label('bu'),
            func.sum(case(((cls.kind == 'wait') & (cls.created_at >= cut), 1), else_=0)).label('pend'),
            func.sum(case((cls.kind == 'old', 1), else_=0)).label('ov'),
            func.count(func.distinct(case((cls.kind == 'old', cls.ip_hash)))).label('ou'),
            func.sum(case((cls.kind.in_(('human', 'wait')), 1), else_=0)).label('new'),
        ).filter(cls.created_at >= since).group_by(func.date(cls.created_at)).order_by(func.date(cls.created_at)).all())
        out = []
        for r in rows:
            legacy = not (r.new or 0)
            out.append({'day': r.day, 'views': int((r.ov if legacy else r.hv) or 0), 'unique': int((r.ou if legacy else r.hu) or 0),
                        'bot_views': int(r.bv or 0), 'bot_unique': int(r.bu or 0), 'pending': int(r.pend or 0), 'legacy': legacy})
        return out

    @classmethod
    def bot_reasons(cls, days=14):
        """Почему заходы признаны роботами: [(причина, уникальных, просмотров)]."""
        import datetime as _dt
        from sqlalchemy import func
        since = utcnow() - _dt.timedelta(days=days)
        cut = cls._cut()
        rows = (db.session.query(cls.reason, func.count(func.distinct(cls.ip_hash)), func.count(cls.id))
                .filter(cls.created_at >= since, cls.kind == 'bot').group_by(cls.reason).all())
        out = [(r[0] or 'робот', r[1], r[2]) for r in rows]
        nojs = (db.session.query(func.count(func.distinct(cls.ip_hash)), func.count(cls.id))
                .filter(cls.created_at >= since, cls.kind == 'wait', cls.created_at < cut).first())
        if nojs and nojs[1]:
            out.append(('без JavaScript — страница не ожила', nojs[0], nojs[1]))
        return sorted(out, key=lambda x: -x[1])

    @classmethod
    def today_count(cls):
        """Людей сегодня (уникальных)."""
        from sqlalchemy import func
        today = utcnow().date()
        return (db.session.query(func.count(func.distinct(cls.ip_hash)))
                .filter(func.date(cls.created_at) == today, cls.kind == 'human').scalar()) or 0

    @classmethod
    def total_count(cls):
        """Просмотров людьми за всё время (до честного учёта — по старым записям)."""
        return cls.query.filter(cls.kind.in_(('human', 'old'))).count()


def get_conversion_alert(threshold_pct=2.0, min_visits=5):
    """
    Проверяет конверсию визитов→регистраций за вчера.
    Возвращает dict с алертом если конверсия ниже threshold_pct
    (и при этом был достаточный трафик), либо None.
    """
    import datetime as _dt
    from sqlalchemy import func

    yesterday = (utcnow() - _dt.timedelta(days=1)).date()

    visits = (
        db.session.query(func.count(func.distinct(PageView.ip_hash)))
        .filter(func.date(PageView.created_at) == yesterday)
        .filter(PageView.kind.in_(('human', 'old')))  # ls-pv-honest: роботы не считаются
        .scalar()
    ) or 0

    regs = (
        db.session.query(func.count(Registration.id))
        .filter(func.date(Registration.created_at) == yesterday)
        .scalar()
    ) or 0

    if visits < min_visits:
        return None  # недостаточно данных для оценки

    rate = round(regs / visits * 100, 1) if visits else 0

    if rate < threshold_pct:
        return {
            'date': yesterday.strftime('%d.%m.%Y'),
            'visits': visits,
            'regs': regs,
            'rate': rate,
            'threshold': threshold_pct,
        }
    return None


class BlogPost(db.Model):
    """Статья блога для контент-маркетинга и SEO."""
    __tablename__ = 'blog_posts'

    id = db.Column(db.Integer, primary_key=True)
    slug = db.Column(db.String(200), unique=True, nullable=False, index=True)
    title = db.Column(db.String(255), nullable=False)
    excerpt = db.Column(db.Text, nullable=True)          # короткое описание для карточки и meta description
    content = db.Column(db.Text, nullable=False)          # markdown или html
    cover_emoji = db.Column(db.String(10), default='📘')   # fallback если нет картинки
    cover_image = db.Column(db.String(255), nullable=True)  # путь к загруженному изображению
    meta_title = db.Column(db.String(255), nullable=True)
    meta_description = db.Column(db.String(300), nullable=True)
    keywords = db.Column(db.String(500), nullable=True)
    is_published = db.Column(db.Boolean, default=False)
    views = db.Column(db.Integer, default=0)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow)
    updated_at = db.Column(db.DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    @property
    def reading_time(self):
        words = len((self.content or '').split())
        return max(1, round(words / 180))


class FeedbackAttachment(db.Model):
    """Файловое вложение к обращению или сообщению переписки."""
    __tablename__ = 'feedback_attachments'

    id          = db.Column(db.Integer, primary_key=True)
    feedback_id = db.Column(db.Integer, db.ForeignKey('feedback_items.id',
                            ondelete='CASCADE'), nullable=False)
    message_id  = db.Column(db.Integer, db.ForeignKey('feedback_messages.id',
                            ondelete='CASCADE'), nullable=True)
    filename    = db.Column(db.String(255), nullable=False)       # отображаемое имя
    stored_name = db.Column(db.String(255), nullable=False)       # имя на диске
    size_bytes  = db.Column(db.Integer, nullable=True)
    uploaded_by = db.Column(db.String(20), nullable=False, default='client')  # client/support
    created_at  = db.Column(db.DateTime(timezone=True), default=utcnow)
    message     = db.relationship('FeedbackMessage',
                                  backref=db.backref('attachments', lazy='dynamic'))

    @property
    def size_human(self):
        if not self.size_bytes:
            return ''
        if self.size_bytes < 1024:
            return f'{self.size_bytes} B'
        if self.size_bytes < 1024 * 1024:
            return f'{self.size_bytes / 1024:.1f} KB'
        return f'{self.size_bytes / (1024*1024):.1f} MB'


class Testimonial(db.Model):
    """Отзыв клиента для отображения на лендинге."""
    __tablename__ = 'testimonials'

    id           = db.Column(db.Integer, primary_key=True)
    org_name     = db.Column(db.String(200), nullable=False)   # "Школа №46"
    person_name  = db.Column(db.String(200), nullable=True)    # "Иван Петров, завуч"
    institution_type = db.Column(db.String(20), nullable=True) # school/spo/vuz - для иконки/бейджа
    text         = db.Column(db.Text, nullable=False)
    rating       = db.Column(db.Integer, default=5)            # 1-5
    avatar_emoji = db.Column(db.String(10), default='🏫')
    logo_filename = db.Column(db.String(255), nullable=True)  # имя файла логотипа в static/testimonials/
    is_published = db.Column(db.Boolean, default=False)
    sort_order   = db.Column(db.Integer, default=0)
    created_at   = db.Column(db.DateTime(timezone=True), default=utcnow)


# ============================================================================
# 🔐 Прозрачное шифрование FeedbackMessage.body (at-rest encryption)
# ============================================================================
import hashlib as _hashlib
from sqlalchemy import event as _sa_event


def _compute_body_hash(plaintext):
    if not plaintext:
        return None
    return _hashlib.sha256(plaintext.encode('utf-8')).hexdigest()


@_sa_event.listens_for(FeedbackMessage, 'before_insert')
@_sa_event.listens_for(FeedbackMessage, 'before_update')
def _encrypt_feedback_message_body(mapper, connection, target):
    from crypto_utils import encrypt_text, ENC_PREFIX
    if target.body and not target.body.startswith(ENC_PREFIX):
        plaintext = target.body
        target.body_hash = _compute_body_hash(plaintext)
        target.body = encrypt_text(plaintext)
        # Сохраняем оригинал в приватном атрибуте — после commit() код в том
        # же запросе (например to_dict()) сможет получить читаемый текст
        # через restore_plaintext_body(), не дожидаясь перезагрузки из БД.
        target.__dict__['_plaintext_body'] = plaintext


@_sa_event.listens_for(FeedbackMessage, 'load')
def _decrypt_feedback_message_body(target, context):
    from crypto_utils import decrypt_text
    if target.body:
        target.body = decrypt_text(target.body)


def restore_plaintext_body(msg):
    """Возвращает читаемый текст сообщения сразу после commit() в том же
    запросе, когда msg.body в памяти уже зашифрован событием before_insert,
    но объект ещё не был перезагружен из БД (где сработал бы 'load')."""
    cached = msg.__dict__.get('_plaintext_body')
    if cached is not None:
        return cached
    from crypto_utils import decrypt_text
    return decrypt_text(msg.body)


class MailUnsubscribe(db.Model):
    """Список отписавшихся от рассылки."""
    __tablename__ = 'mail_unsubscribes'
    id         = db.Column(db.Integer, primary_key=True)
    email      = db.Column(db.String(255), unique=True, nullable=False, index=True)
    token      = db.Column(db.String(64), unique=True, nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=lambda: __import__('datetime').datetime.utcnow())
    reason     = db.Column(db.String(255), nullable=True)

    @staticmethod
    def is_unsubscribed(email: str) -> bool:
        return MailUnsubscribe.query.filter_by(email=email.lower()).first() is not None

    @staticmethod
    def get_or_create_token(email: str) -> str:
        """Возвращает токен отписки для email (создаёт если нет)."""
        import hashlib, secrets
        existing = MailUnsubscribe.query.filter_by(email=email.lower()).first()
        if existing:
            return existing.token
        # Создаём запись с токеном но без реальной отписки — просто токен
        token = hashlib.sha256(f"{email}{secrets.token_hex(16)}".encode()).hexdigest()[:32]
        return token

    @staticmethod
    def unsubscribe(email: str, token: str, reason: str = '') -> bool:
        """Отписывает email. Возвращает True если успешно."""
        from extensions import db as _db
        existing = MailUnsubscribe.query.filter_by(email=email.lower()).first()
        if existing:
            return True
        record = MailUnsubscribe(email=email.lower(), token=token, reason=reason)
        _db.session.add(record)
        _db.session.commit()
        return True


class MailingTemplate(db.Model):
    """Шаблоны маркетинговых писем."""
    __tablename__ = 'mailing_templates'
    id         = db.Column(db.Integer, primary_key=True)
    name       = db.Column(db.String(255), nullable=False)
    subject    = db.Column(db.String(500), nullable=False)
    body_html  = db.Column(db.Text, nullable=False)
    body_text  = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=lambda: __import__('datetime').datetime.utcnow())
    updated_at = db.Column(db.DateTime, default=lambda: __import__('datetime').datetime.utcnow(),
                           onupdate=lambda: __import__('datetime').datetime.utcnow())


class MailingCampaign(db.Model):
    """Кампании рассылок."""
    __tablename__ = 'mailing_campaigns'
    id           = db.Column(db.Integer, primary_key=True)
    name         = db.Column(db.String(255), nullable=False)
    template_id  = db.Column(db.Integer, db.ForeignKey('mailing_templates.id'), nullable=True)
    subject      = db.Column(db.String(500), nullable=False)
    body_html    = db.Column(db.Text, nullable=False)
    status       = db.Column(db.String(32), default='draft')  # draft, sending, done, paused
    total        = db.Column(db.Integer, default=0)
    sent         = db.Column(db.Integer, default=0)
    failed       = db.Column(db.Integer, default=0)
    opened       = db.Column(db.Integer, default=0)
    created_at   = db.Column(db.DateTime, default=lambda: __import__('datetime').datetime.utcnow())
    started_at   = db.Column(db.DateTime, nullable=True)
    finished_at  = db.Column(db.DateTime, nullable=True)
    template     = db.relationship('MailingTemplate', backref='campaigns')


class MailingRecipient(db.Model):
    """Получатели рассылки."""
    __tablename__ = 'mailing_recipients'
    id           = db.Column(db.Integer, primary_key=True)
    campaign_id  = db.Column(db.Integer, db.ForeignKey('mailing_campaigns.id'), nullable=False)
    email        = db.Column(db.String(255), nullable=False)
    name         = db.Column(db.String(255), nullable=True)
    org          = db.Column(db.String(500), nullable=True)
    status       = db.Column(db.String(32), default='pending')  # pending, sent, failed, unsubscribed
    sent_at      = db.Column(db.DateTime, nullable=True)
    error        = db.Column(db.String(500), nullable=True)
    campaign     = db.relationship('MailingCampaign', backref='recipients')
