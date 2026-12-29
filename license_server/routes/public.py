"""License Server — маршруты Public."""
import os, json, logging, secrets, subprocess, threading, time
from functools import wraps
from datetime import datetime, timezone, timedelta
from flask import (request, session, redirect, url_for, current_app,
                   render_template, jsonify, flash, send_file, Blueprint, abort)
from extensions import db, limiter
from models import SeoSettings, PageView, BlogPost, Testimonial, utcnow
from models import (utcnow, License, LicenseInstall, FeedbackItem, FeedbackMessage,
                    Registration, ClientAccount, AdminUser, ServerSetting)
from utils import (
    _send_email, _render_email, _make_license_key, _csrf_check, _csrf_token,
    _send_webhook, _deploy_instance, _find_free_port, _make_aware, _notify,
    _send_welcome_email, _create_client_account, _backup_license_server,
    _backup_instance, _update_instance, _load_release, _save_release,
    _get_release, _get_release_file, _get_server_ip, _send_telegram,
    _instance_states, _update_jobs
)

log = logging.getLogger(__name__)
bp  = Blueprint('public', __name__)

def require_api_key(f):
    """Проверка лицензионного ключа в заголовке Authorization: Bearer <key>"""
    @wraps(f)
    def decorated(*args, **kwargs):
        auth = request.headers.get('Authorization', '')
        if not auth.startswith('Bearer '):
            return jsonify({'error': 'Missing authorization header'}), 401
        api_key = auth[7:].strip()
        lic = License.query.filter_by(key=api_key).first()
        if not lic:
            return jsonify({'error': 'Invalid license key'}), 401
        if not lic.is_valid:
            reason = 'expired' if lic.is_expired else 'inactive'
            return jsonify({'error': f'License {reason}'}), 403
        request.license = lic
        return f(*args, **kwargs)
    return decorated





def require_client(f):
    """Декоратор — только авторизованный клиент."""
    import functools
    @functools.wraps(f)
    def decorated(*args, **kwargs):
        if not session.get('client_id'):
            return redirect(url_for('client.client_login'))
        return f(*args, **kwargs)
    return decorated


def require_admin(f):
    """Проверка сессии для веб-панели"""
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get('admin_logged_in'):
            return redirect(url_for('admin.admin_login'))
        return f(*args, **kwargs)
    return decorated




@bp.route('/legal/offer')
def legal_offer():
    """Публичная оферта."""
    base_domain = ServerSetting.get('base_domain',
                  os.environ.get('BASE_DOMAIN', 'example.ru'))
    return render_template('legal_offer.html', base_domain=base_domain)



@bp.route('/legal/privacy')
def legal_privacy():
    """Политика обработки персональных данных."""
    base_domain = ServerSetting.get('base_domain',
                  os.environ.get('BASE_DOMAIN', 'example.ru'))
    return render_template('legal_privacy.html', base_domain=base_domain)


@bp.route('/legal/contract')
def legal_contract():
    """Проект договора."""
    base_domain = ServerSetting.get('base_domain',
                  os.environ.get('BASE_DOMAIN', 'example.ru'))
    return render_template('legal_contract.html', base_domain=base_domain)


@bp.route('/guide')
def guide():
    """Инструкция пользователя по ролям."""
    return render_template('guide.html', logo_url=ServerSetting.get('email_logo_url', ''))


_REGISTER_FORM_SESSION_KEY = 'registration_form_token'
_REGISTER_FORM_MIN_SECONDS = 3
_REGISTER_FORM_MAX_AGE = 2 * 60 * 60


def _issue_registration_form_token():
    """Подписанный токен связывает форму с сессией и временем её выдачи."""
    from itsdangerous import URLSafeTimedSerializer
    serializer = URLSafeTimedSerializer(
        current_app.config['SECRET_KEY'], salt='registration-form-v1'
    )
    token = serializer.dumps({
        'issued': int(time.time()), 'nonce': secrets.token_hex(8)
    })
    session[_REGISTER_FORM_SESSION_KEY] = token
    return token


def _check_registration_form_token(token):
    """Возвращает ok, fast или invalid; успешный токен нельзя использовать повторно."""
    import hmac
    from itsdangerous import BadSignature, URLSafeTimedSerializer
    expected = session.get(_REGISTER_FORM_SESSION_KEY, '')
    if not token or not expected or not hmac.compare_digest(token, expected):
        return 'invalid'
    try:
        serializer = URLSafeTimedSerializer(
            current_app.config['SECRET_KEY'], salt='registration-form-v1'
        )
        payload = serializer.loads(token, max_age=_REGISTER_FORM_MAX_AGE)
        issued = int(payload['issued'])
    except (BadSignature, KeyError, TypeError, ValueError):
        return 'invalid'
    elapsed = time.time() - issued
    if elapsed < 0:
        return 'invalid'
    if elapsed < _REGISTER_FORM_MIN_SECONDS:
        return 'fast'
    session.pop(_REGISTER_FORM_SESSION_KEY, None)
    return 'ok'


@bp.route('/register', methods=['GET', 'POST'])
@limiter.limit('5 per minute')
@limiter.limit('20 per hour', methods=['POST'])
def register():
    """Публичная страница регистрации нового клиента."""
    if request.method == 'GET':
        return render_template(
            'register.html', error=None,
            registration_token=_issue_registration_form_token()
        )

    # Ловушка невидима для человека. Любое её значение означает автозаполнение ботом.
    if request.form.get('website', '').strip():
        log.info('Регистрация отклонена: сработало скрытое поле')
        abort(400, 'Registration form validation failed')

    token_state = _check_registration_form_token(
        request.form.get('registration_token', '')
    )
    if token_state == 'fast':
        return render_template(
            'register.html',
            error='Форма отправлена слишком быстро. Подождите несколько секунд и повторите.',
            form=request.form,
            registration_token=request.form.get('registration_token', '')
        ), 400
    if token_state != 'ok':
        log.info('Регистрация отклонена: недействительный токен формы')
        return render_template(
            'register.html',
            error='Проверка формы не пройдена. Повторите отправку с этой страницы.',
            form=request.form,
            registration_token=_issue_registration_form_token()
        ), 400

    org_name    = request.form.get('org_name', '').strip()
    subdomain   = request.form.get('subdomain', '').strip().lower()
    admin_email = request.form.get('admin_email', '').strip()
    admin_name  = request.form.get('admin_name', '').strip()
    def _clean(s, n):
        # убираем управляющие символы (\r \n \t \0 ...) и схлопываем пробелы
        return ' '.join(''.join(c for c in s if c.isprintable()).split())[:n]
    org_name    = _clean(org_name, 200)
    admin_name  = _clean(admin_name, 200)
    admin_email = _clean(admin_email, 200)
    plan             = request.form.get('plan', 'pro')
    institution_type = request.form.get('institution_type', 'spo')

    # Валидация
    import re
    errors = []
    if not org_name:    errors.append('Укажите название организации')
    if not admin_email:
        errors.append('Укажите email')
    elif not re.match(r'^[^@\s]{1,64}@[^@\s.]+(\.[^@\s.]+)*\.[^@\s.]{2,}$', admin_email) or len(admin_email) > 254:
        errors.append('Укажите настоящий email, например name@school.ru: на него придёт письмо для подтверждения')
    if not admin_name:  errors.append('Укажите имя администратора')
    if not request.form.get('consent_pd'):
        errors.append('Необходимо согласие на обработку персональных данных')
    if institution_type not in ('spo','vuz'): errors.append('Укажите тип учебного заведения')
    if plan not in ('cloud', 'self_hosted'): errors.append('Неизвестный тариф')

    # Поддомен нужен только для cloud-деплоя
    RESERVED_SUBDOMAINS = {
        'admin', 'system', 'sys', 'root', 'api', 'www', 'mail', 'ftp',
        'support', 'help', 'static', 'assets', 'cdn', 'app', 'apps',
        'test', 'demo', 'dev', 'staging', 'localhost', 'manage-sys',
        'license-server', 'license', 'billing', 'payment', 'pay',
        'security', 'login', 'auth', 'oauth', 'sso', 'portal',
        'dashboard', 'panel', 'cpanel', 'webmail', 'smtp', 'pop',
        'imap', 'ns', 'ns1', 'ns2', 'dns', 'vpn', 'proxy', 'blog',
        'news', 'shop', 'store', 'docs', 'wiki', 'status', 'monitor',
        'metrics', 'grafana', 'prometheus', 'backend', 'frontend',
        'null', 'undefined', 'none', 'default', 'config', 'settings',
    }
    if admin_email:                                   # прежняя неподтверждённая заявка с этим email — убираем
        for _old in Registration.query.filter_by(admin_email=admin_email, status='unconfirmed').all():
            db.session.delete(_old)
        db.session.commit()
    if plan == 'cloud':
        if not subdomain:
            errors.append('Укажите поддомен')
        elif not re.match(r'^[a-z0-9][a-z0-9-]{2,30}[a-z0-9]$', subdomain):
            errors.append('Поддомен: только латиница, цифры и дефис, 4–31 символ')
        elif subdomain in RESERVED_SUBDOMAINS:
            errors.append(f'Поддомен «{subdomain}» зарезервирован системой — выберите другой')
        elif Registration.query.filter_by(subdomain=subdomain).first():
            errors.append(f'Поддомен «{subdomain}» уже занят — выберите другой')

    if errors:
        return render_template(
            'register.html', error=' | '.join(errors), form=request.form,
            registration_token=_issue_registration_form_token()
        )

    # Проверяем — есть ли уже аккаунт с таким email (неподтверждённая заявка с этим email заменяется новой)
    existing_account = ClientAccount.query.filter_by(email=admin_email.lower()).first()
    existing_reg     = Registration.query.filter(Registration.admin_email == admin_email,
                                                 Registration.status != 'unconfirmed').first()
    if existing_account or existing_reg:
        # Предлагаем восстановить доступ
        return render_template(
            'register.html', email_exists=True, existing_email=admin_email,
            form=request.form,
            registration_token=_issue_registration_form_token()
        )

    # Для self_hosted и license_only поддомен генерируем автоматически
    if plan != 'cloud':
        import secrets, string
        subdomain = 'client-' + ''.join(
            secrets.choice(string.ascii_lowercase + string.digits)
            for _ in range(8)
        )

    reg = Registration(
        org_name         = org_name,
        subdomain        = subdomain,
        admin_email      = admin_email,
        admin_name       = admin_name,
        plan             = plan,
        institution_type = institution_type,
        status           = 'unconfirmed',          # до подтверждения email
        consent_pd_at    = utcnow(),
    )
    db.session.add(reg)
    db.session.commit()
    log.info(f'New registration: {subdomain} / {org_name} / {admin_email} / {plan}')
    try:
        from utils import _send_registration_confirm
        _send_registration_confirm(reg)
    except Exception:
        log.warning('Письмо подтверждения не отправлено', exc_info=True)
    return render_template('register_confirm_sent.html', email=admin_email)


def _complete_registration(reg):
    """После подтверждения email: уведомление оператору, затем ключ (свой сервер) или развёртывание (облако)."""
    org_name, admin_email, subdomain, plan = reg.org_name, reg.admin_email, reg.subdomain, reg.plan
    reg.status = 'pending'
    db.session.commit()
    try:
        from utils import notify_new_registration
        notify_new_registration(reg)
    except Exception:
        log.debug("suppressed exception", exc_info=True)

    import os as _os
    base_domain = ServerSetting.get('base_domain',
                  _os.environ.get('BASE_DOMAIN', 'example.ru'))

    if plan == 'self_hosted':
        # Скачивание + ключ лицензии (без ключа установка не получает обновлений)
        from utils import _selfhosted_license, _selfhosted_release
        reg.status = 'active'
        db.session.commit()
        lic = _selfhosted_license(reg)
        try:
            from utils import _send_selfhosted_welcome
            _send_selfhosted_welcome(reg, lic)
        except Exception:
            log.warning('Письмо после регистрации (свой сервер) не отправлено', exc_info=True)
        return render_template('register_download.html', reg=reg, base_domain=base_domain,
                               lic_key=lic.key, rel=_selfhosted_release())

    elif plan == 'license_only':
        # Выдаём лицензионный ключ — деплой не нужен
        lic_key = _make_license_key()
        lic = License(
            key          = lic_key,
            customer     = org_name,
            email        = admin_email,
            plan         = 'pro',
            max_users    = 50,
            max_installs = 1,
            is_active    = True,
        )
        db.session.add(lic)
        db.session.flush()
        reg.license_id = lic.id
        reg.status = 'active'
        db.session.commit()
        log.info(f'License key issued: {lic_key[:16]}... -> {admin_email}')
        return render_template('register_license.html',
                               reg=reg,
                               lic_key=lic_key,
                               license_server_url=f'http://{base_domain}',
                               base_domain=base_domain)

    else:
        # cloud — деплой на нашем сервере
        import threading
        threading.Thread(
            target=_deploy_instance, args=(reg.id, current_app._get_current_object()), daemon=True
        ).start()
        return render_template('register_pending.html',
                               subdomain=subdomain,
                               email=admin_email,
                               base_domain=base_domain,
                               reg_id=reg.id)


@bp.route('/register/confirm/<token>', methods=['GET', 'POST'])
@limiter.limit('20 per hour')
def register_confirm(token):
    """Подтверждение email. GET — только страница с кнопкой (почтовые сканеры открывают ссылки сами),
    действие — по нажатию (POST)."""
    from utils import _registration_by_confirm_token, _drop_confirm_token
    reg, state = _registration_by_confirm_token(token)
    if reg and reg.status != 'unconfirmed':
        _drop_confirm_token(token)
        return render_template('register_confirm.html', state='done', reg=reg)
    if state != 'ok':
        return render_template('register_confirm.html', state=state, reg=reg), (410 if state == 'expired' else 404)
    if request.method == 'GET':
        return render_template('register_confirm.html', state='ask', reg=reg, token=token)
    _drop_confirm_token(token)
    log.info(f'Email подтверждён: {reg.admin_email} ({reg.org_name})')
    return _complete_registration(reg)


@bp.route('/register/resend', methods=['POST'])
@limiter.limit('3 per hour')
def register_resend():
    """Повторная отправка ссылки подтверждения (ответ одинаковый — не раскрываем, есть ли такая заявка)."""
    email = ''.join((request.form.get('email') or '').split())[:200]
    reg = Registration.query.filter_by(admin_email=email, status='unconfirmed').order_by(Registration.id.desc()).first()
    if reg:
        try:
            from utils import _send_registration_confirm
            _send_registration_confirm(reg)
        except Exception:
            log.warning('Повторная ссылка подтверждения не отправлена', exc_info=True)
    return render_template('register_confirm_sent.html', email=email, resent=True)


@bp.route('/')
def landing():
    """Публичный лендинг — Учебный План 360."""
    if session.get('client_id'):
        return redirect(url_for('client.client_dashboard'))

    # Учёт посещений (ls-pv-honest): роботы записываются отдельно, человек — когда страница подтвердит
    try:
        import hashlib, secrets as _sec
        from flask import g as _g
        import pv_classify as _PV
        ua = (request.headers.get('User-Agent') or '')
        kind, why = _PV.classify(ua, request.referrer or '', request.headers.get('Accept-Language', ''), request.host or '')
        ip = request.headers.get('X-Forwarded-For', request.remote_addr or '').split(',')[0].strip()
        ip_hash = hashlib.sha256(ip.encode()).hexdigest()[:32]
        tok = _sec.token_hex(16) if kind == 'wait' else None
        pv = PageView(path='/', ip_hash=ip_hash, referrer=(request.referrer or '')[:255], user_agent=ua[:255],
                      kind=kind, reason=(why or None), token=tok)
        db.session.add(pv)
        db.session.commit()
        _g.pv_token = tok
    except Exception:
        db.session.rollback()
    _seo_defaults = {
        'title':       'Учебный План 360° — система управления учебным заведением для колледжей, техникумов и вузов',
        'description': 'Учебный План 360° — облачная система управления учебным процессом для колледжей, техникумов и вузов: учебные планы, расписание, успеваемость, посещаемость, отчётность. Бесплатный старт.',
        'keywords':    'учебный план, система управления колледжем, СПО, вуз, электронный журнал, расписание занятий, успеваемость студентов, учебный процесс',
        'og_title':       'Учебный План 360° — система управления учебным заведением',
        'og_description': 'Облачная платформа для колледжей, техникумов и вузов: учебные планы, расписание, успеваемость, посещаемость и отчётность в одном месте.',
        'canonical':   'https://up-360.ru/',
        'ym_id':       '',
        'ga_id':       '',
        'vk_url':      '',
        'max_url':     '',
    }
    _saved_seo = SeoSettings.get_all()
    seo = {k: _saved_seo.get(k) or v for k, v in _seo_defaults.items()}

    testimonials = Testimonial.query.filter_by(is_published=True)\
                   .order_by(Testimonial.sort_order.asc(), Testimonial.created_at.desc()).all()

    return render_template('landing.html',
                           base_domain=ServerSetting.get('base_domain',
                                       os.environ.get('BASE_DOMAIN','example.ru')),
                           seo=seo,
                           testimonials=testimonials,
                           logo_url=ServerSetting.get('email_logo_url', ''))


@bp.route('/blog')
def blog_index():
    """Список статей блога."""
    posts = BlogPost.query.filter_by(is_published=True).order_by(BlogPost.created_at.desc()).all()
    return render_template('blog_index.html', posts=posts)


@bp.route('/blog/<slug>')
def blog_post(slug):
    """Страница отдельной статьи."""
    post = BlogPost.query.filter_by(slug=slug, is_published=True).first_or_404()
    post.views = (post.views or 0) + 1
    db.session.commit()

    related = (
        BlogPost.query
        .filter(BlogPost.is_published == True, BlogPost.id != post.id)
        .order_by(BlogPost.created_at.desc())
        .limit(3)
        .all()
    )
    return render_template('blog_post.html', post=post, related=related)


@bp.route('/register/check-subdomain')
def check_subdomain():
    """AJAX live-проверка доступности поддомена."""
    import re as _re
    sub = (request.args.get('subdomain') or '').strip().lower()
    if not sub:
        return jsonify({'available': False, 'error': 'empty'})
    if not _re.match(r'^[a-z0-9][a-z0-9-]{2,29}[a-z0-9]$', sub):
        return jsonify({'available': False, 'error': 'format'})
    RESERVED = {
        'admin', 'system', 'sys', 'root', 'api', 'www', 'mail', 'ftp',
        'support', 'help', 'static', 'assets', 'cdn', 'app', 'apps',
        'test', 'demo', 'dev', 'staging', 'localhost', 'manage-sys',
        'license-server', 'license', 'billing', 'payment', 'pay',
        'security', 'login', 'auth', 'oauth', 'sso', 'portal',
        'dashboard', 'panel', 'cpanel', 'webmail', 'smtp', 'pop',
        'imap', 'ns', 'ns1', 'ns2', 'dns', 'vpn', 'proxy', 'blog',
        'news', 'shop', 'store', 'docs', 'wiki', 'status', 'monitor',
        'metrics', 'grafana', 'prometheus', 'backend', 'frontend',
        'null', 'undefined', 'none', 'default', 'config', 'settings',
    }
    if sub in RESERVED:
        return jsonify({'available': False, 'error': 'reserved'})
    exists = Registration.query.filter_by(subdomain=sub).first()
    if exists:
        return jsonify({'available': False, 'error': 'taken'})
    return jsonify({'available': True})


@bp.route('/register/status/<int:reg_id>')
def register_status(reg_id):
    """Возвращает статус деплоя инстанса в формате JSON (для AJAX-опроса)."""
    reg = Registration.query.get(reg_id)
    if not reg:
        return {'status': 'not_found'}, 404

    return {
        'status': reg.status,                    # pending / active / failed
        'deployed': reg.deployed_at is not None,
        'subdomain': reg.subdomain,
        'url': f'https://{reg.subdomain}.up-360.ru' if reg.deployed_at else None,
    }

# ── Опрос клиентов ───────────────────────────────────────────────────────────
SURVEY_QUESTIONS = [
    ('q1',  '1. Общая удовлетворённость сервисом'),
    ('q2',  '2. Вероятность рекомендации (1–10)'),
    ('q3',  '3. Как давно пользуетесь системой'),
    ('q4',  '4. Ваша роль в системе'),
    ('q5',  '5. Удобство работы с системой'),
    ('q6',  '6. Простота начала работы'),
    ('q7',  '7. Скорость работы системы'),
    ('q8',  '8. Удобство с мобильного устройства'),
    ('q9_raspisanie', '9. Расписание занятий'),
    ('q9_vedomosti',  '9. Ведомости и оценки'),
    ('q9_prikazy',    '9. Приказы и документы'),
    ('q9_nagruzka',   '9. Нагрузка педагогов'),
    ('q9_kontingent', '9. Контингент обучающихся'),
    ('q9_otchety',    '9. Отчёты и аналитика'),
    ('q9_prava',      '9. Разграничение прав'),
    ('q9_excel',      '9. Импорт из Excel'),
    ('q10', '10. Каких возможностей не хватает'),
    ('q11', '11. Что работает не так, как ожидалось'),
    ('q12', '12. Пользовались ли техподдержкой'),
    ('q13', '13. Хватает ли обучающих материалов'),
    ('q14', '14. Каких обучающих материалов не хватает'),
    ('q15', '15. Что доработать в первую очередь'),
    ('q16', '16. Какие функции хотели бы видеть'),
    ('q17', '17. Пожелания команде'),
    ('q18', '18. Хотите получать новости'),
]


def _survey_human_text(data: dict) -> str:
    """Превращает JSON ответов опроса в человекочитаемый текст."""
    lines = []

    submitted = data.get('submittedAt', '')
    if submitted:
        lines.append(f'Дата отправки: {submitted}')
        lines.append('')

    for key, label in SURVEY_QUESTIONS:
        val = data.get(key)
        if not val:
            continue
        if isinstance(val, list):
            val = ', '.join(str(x) for x in val)

        # Поля «Другое» — добавляем к основному ответу
        if key in ('q4', 'q10', 'q14'):
            other = data.get(f'{key}_other')
            if other:
                val = f'{val} — {other}'

        lines.append(f'{label}: {val}')

    email = data.get('email')
    if email:
        lines.append('')
        lines.append(f'Email для новостей: {email}')

    return '\n'.join(lines) if lines else '(пустой опрос)'


@bp.route('/survey', methods=['GET', 'POST'])
@limiter.limit('10 per minute')
def survey():
    """Публичная страница опроса клиентов."""
    if request.method == 'GET':
        return render_template('survey.html')

    # POST — приём ответов
    data = request.get_json(silent=True)
    if not data:
        return jsonify({'ok': False, 'error': 'invalid json'}), 400

    # Проверка: есть ли хоть один осмысленный ответ
    has_answers = any(
        v for k, v in data.items()
        if k.startswith('q') and k not in ('q4_other', 'q10_other', 'q14_other')
    )
    if not has_answers:
        return jsonify({'ok': False, 'error': 'empty survey'}), 400

    try:
        # Человекочитаемый текст для админки и писем
        human = _survey_human_text(data)

        # Краткий заголовок для списка обращений
        summary_parts = []
        for key in ('q1', 'q2', 'q3', 'q4'):
            val = data.get(key)
            if isinstance(val, list):
                val = ', '.join(str(x) for x in val)
            if val:
                summary_parts.append(f'{key}={val}')
        title = 'Опрос: ' + (', '.join(summary_parts) or 'без ответов')[:120]

        item = FeedbackItem(
            license_id   = None,
            type         = 'survey',
            priority     = 'low',
            title        = title,
            description  = human,               # ← человекочитаемый текст
            page_url     = f'survey:{request.remote_addr or ""}',
            status       = 'new',
        )
        db.session.add(item)
        db.session.commit()
        log.info(f'Survey submitted: id={item.id}, ip={request.remote_addr}')

        # Уведомление админам (только если есть ответы)
        try:
            from routes.admin import notify_new_ticket
            notify_new_ticket(item, None)
        except Exception:
            log.debug("suppressed exception", exc_info=True)

        return jsonify({'ok': True, 'id': item.id})
    except Exception as e:
        db.session.rollback()
        log.error(f'Survey save failed: {e}', exc_info=True)
        return jsonify({'ok': False, 'error': 'save failed'}), 500

@bp.route('/sitemap.xml')
@limiter.exempt
def sitemap_xml():
    """Карта сайта: своя (из настроек SEO) или собранная автоматически — с блогом и настоящими датами."""
    from flask import Response
    from models import ServerSetting
    custom = ServerSetting.get('sitemap_xml_custom', '')
    if custom and custom.strip().startswith('<?xml'):
        return Response(custom, mimetype='application/xml')
    from routes.admin import build_sitemap_xml
    return Response(build_sitemap_xml(ServerSetting.get('base_domain', 'up-360.ru')), mimetype='application/xml')


@bp.route('/health')
def health_check():
    """Health check endpoint для мониторинга извне."""
    from flask import jsonify
    from extensions import db
    import time
    start = time.time()
    status = 'ok'
    checks = {}
    # БД
    try:
        db.session.execute(db.text('SELECT 1'))
        checks['db'] = 'ok'
    except Exception:
        log.exception('Health check: database unavailable')
        checks['db'] = 'error'
        status = 'degraded'
    # Диск
    try:
        import shutil
        disk = shutil.disk_usage('/')
        checks['disk_free_gb'] = round(disk.free / 1024**3, 1)
        if disk.free < 1 * 1024**3:  # < 1GB
            status = 'degraded'
    except Exception:
        pass
    checks['response_ms'] = round((time.time() - start) * 1000, 1)
    http_status = 200 if status == 'ok' else 503
    return jsonify({'status': status, 'checks': checks}), http_status


@bp.route('/robots.txt')
@limiter.exempt
def robots_txt():
    """robots.txt для поисковых систем."""
    from flask import Response
    from models import ServerSetting

    # Кастомный robots.txt из БД
    custom = ServerSetting.get('robots_txt_custom', '')
    if custom and custom.strip():
        return Response(custom, mimetype='text/plain')

    base_domain = ServerSetting.get('base_domain', 'up-360.ru')
    txt = f"User-agent: *\nAllow: /\nAllow: /register\nAllow: /legal/\n\nDisallow: /admin/\nDisallow: /api/\nDisallow: /metrics\n\nSitemap: https://{base_domain}/sitemap.xml\n"
    return Response(txt, mimetype='text/plain')


@bp.route('/unsubscribe')
@bp.route('/unsubscribe/<token>')
def unsubscribe(token=None):
    """Страница отписки от рассылки."""
    from flask import Response, request
    from models import MailUnsubscribe
    from extensions import db

    email = request.args.get('email', '').strip().lower()
    reason = request.args.get('reason', '')
    unsubscribed = False
    error = None

    if token and email:
        # Проверяем что уже отписан
        if MailUnsubscribe.is_unsubscribed(email):
            unsubscribed = True
        else:
            MailUnsubscribe.unsubscribe(email, token, reason)
            unsubscribed = True

    return render_template('unsubscribe.html',
                           email=email, token=token,
                           unsubscribed=unsubscribed, error=error)


@bp.route('/unsubscribe/confirm', methods=['POST'])
def unsubscribe_confirm():
    """Подтверждение отписки через форму."""
    from models import MailUnsubscribe
    email = request.form.get('email', '').strip().lower()
    token = request.form.get('token', '').strip()
    reason = request.form.get('reason', '').strip()
    if email and token:
        MailUnsubscribe.unsubscribe(email, token, reason)
    return redirect(url_for('public.unsubscribe', token=token, email=email))


@bp.app_context_processor
def _ls_metrika_ctx():
    """ls_metrika_ctx: номер счётчика Метрики из настроек SEO — для публичных страниц."""
    try:
        from models import SeoSettings as _SS
        return {'ym_counter_id': (_SS.get_all() or {}).get('ym_id') or ''}
    except Exception:
        return {'ym_counter_id': ''}


@bp.route('/pv/ok', methods=['POST'])
def pv_ok():
    """ls-pv-honest: страница ожила в браузере (движение, прокрутка, касание или 8 секунд) — заход человека."""
    try:
        t = (request.form.get('t') or '').strip()
        if len(t) == 32:
            import datetime as _dt
            row = PageView.query.filter_by(token=t, kind='wait').first()
            now = utcnow()
            ca = row.created_at if row else None
            if ca is not None and (ca.tzinfo is None) != (now.tzinfo is None):     # в базе время без пояса
                now = now.replace(tzinfo=None) if ca.tzinfo is None else now.replace(tzinfo=_dt.timezone.utc)
            if row and ca and ca >= now - _dt.timedelta(hours=2):
                row.kind, row.token = 'human', None
                db.session.commit()
    except Exception:
        db.session.rollback()
    return ('', 204)
