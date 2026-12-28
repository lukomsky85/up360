"""License Server — маршруты Admin."""
import os, json, logging, secrets, subprocess, threading
from functools import wraps
from datetime import datetime, timezone, timedelta
from flask import (current_app, request, session, redirect, url_for,
                   render_template, jsonify, flash, send_file, Blueprint, abort)
from extensions import db, limiter
from log_config import auth_log, license_log, feedback_log, security_log, mailing_log
from models import utcnow
from models import (utcnow, SeoSettings, PageView, get_conversion_alert, BlogPost, FeedbackAttachment, Testimonial, License, LicenseInstall, FeedbackItem, FeedbackMessage,
                    Registration, ClientAccount, AdminUser, ServerSetting)
from markupsafe import escape
from security import (brute_protect, record_failed_attempt, record_success,
                      get_client_ip, get_blocked_ips,
                      verify_release, sign_release, compute_sha256,
                      get_release_secret)
from utils import (
    _send_email, _render_email, _make_license_key, _csrf_check, _csrf_token,
    _send_webhook, _deploy_instance, _find_free_port, _make_aware, _notify,
    _send_welcome_email, _create_client_account, _backup_license_server,
    _backup_instance, _update_instance, _load_release, _save_release,
    _get_release, _get_release_file, _get_server_ip, _send_telegram,
    _instance_states, _update_jobs, _safe_extract_tar, _safe_tar_members
)

log = logging.getLogger(__name__)
bp  = Blueprint('admin', __name__)

# Разделы, доступные только суперадмину (ADMIN_PASSWORD из .env или is_superadmin=1)
_SUPERADMIN_PREFIXES = (
    '/admin/users',
    '/admin/settings',
    '/admin/updates/release',
    '/admin/security/rotate-key',
)

@bp.before_request
def _superadmin_guard():
    if session.get('admin_logged_in'):
        username = session.get('admin_username', '')
        env_username = current_app.config.get('ADMIN_USERNAME', 'admin')
        admin = None if username == env_username else AdminUser.query.filter_by(
            username=username, is_active=True
        ).first()
        if username != env_username and not admin:
            session.clear()
            if request.endpoint not in ('admin.admin_login', 'admin.admin_login_alias'):
                return redirect(url_for('admin.admin_login'))
    if (request.path.startswith(_SUPERADMIN_PREFIXES)
            and session.get('admin_logged_in')
            and not session.get('admin_is_super')):
        log.warning(f"Отказ в доступе: {session.get('admin_username')} -> {request.path}")
        flash('Этот раздел доступен только суперадминистратору', 'danger')
        return redirect(url_for('admin.admin_dashboard'))

import glob

# ── Константы ────────────────────────────────────────────────────────────────
_BASE_DIR    = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKUP_DIR   = os.path.join(_BASE_DIR, 'backups')
RELEASES_DIR = os.path.join(_BASE_DIR, 'releases')
RELEASE_FILE = os.path.join(_BASE_DIR, 'release.json')
BACKUP_MAX_COUNT = 10
os.makedirs(BACKUP_DIR, exist_ok=True)
os.makedirs(RELEASES_DIR, exist_ok=True)


def _safe_release_filename(filename):
    """Возвращает простое имя релиза либо пустую строку для пути/traversal."""
    from werkzeug.utils import secure_filename
    candidate = (filename or '').replace(' ', '_')
    safe = secure_filename(candidate)
    if not safe or safe != candidate or safe in ('.', '..'):
        return ''
    return safe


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




@bp.route('/admin/updates/release', methods=['GET', 'POST'])
@require_admin
def admin_updates_release():
    """Управление данными о релизе (читает/пишет release.json)."""
    if request.method == 'POST':
        action = request.form.get('action', 'upload')

        if action == 'upload':
            # Загрузка файла релиза
            f = request.files.get('release_file')
            if not f or not f.filename:
                flash('Файл не выбран', 'warning')
                return redirect(url_for('admin.admin_updates_release'))
            fname = _safe_release_filename(f.filename)
            if not (fname.endswith('.tar.gz') or fname.endswith('.zip')):
                flash('Поддерживаются только .tar.gz и .zip', 'danger')
                return redirect(url_for('admin.admin_updates_release'))
            save_path = os.path.join(RELEASES_DIR, fname)
            f.save(save_path)
            size_mb = os.path.getsize(save_path) / 1024 / 1024

            # Создаём/обновляем симлинк school_app_latest.tar.gz
            if fname.endswith('.tar.gz'):
                latest_link = os.path.join(RELEASES_DIR, 'school_app_latest.tar.gz')
                try:
                    # Не перезаписываем если уже указывает на более новый файл
                    cur_target = os.readlink(latest_link) if os.path.islink(latest_link) else ''
                    import re as _re
                    def _ver(s):
                        m = _re.search(r'(\d+\.\d+\.\d+)', s)
                        return tuple(int(x) for x in m.group(1).split('.')) if m else (0,0,0)
                    if _ver(fname) >= _ver(cur_target):
                        if os.path.islink(latest_link) or os.path.exists(latest_link):
                            os.unlink(latest_link)
                        os.symlink(fname, latest_link)
                        log.info(f'Symlink updated: school_app_latest.tar.gz -> {fname}')
                        # Обновляем app_source_dir из нового архива
                        try:
                            import tarfile, shutil
                            app_src = ServerSetting.get('app_source_dir',
                                      os.environ.get('APP_SOURCE_DIR', '/opt/school_app_src'))
                            import tempfile
                            tmp_dir = tempfile.mkdtemp(prefix='app_src_update_')
                            try:
                                _safe_extract_tar(save_path, tmp_dir)
                                # Находим корневую папку в архиве
                                extracted = [d for d in os.listdir(tmp_dir) if os.path.isdir(os.path.join(tmp_dir, d))]
                                if extracted:
                                    src = os.path.join(tmp_dir, extracted[0])
                                    subprocess.run(['rsync', '-a', '--delete',
                                        '--exclude=instance', '--exclude=venv', '--exclude=__pycache__',
                                        src + '/', app_src + '/'], check=True, capture_output=True)
                                    log.info(f'app_source_dir updated from {fname}')
                            finally:
                                shutil.rmtree(tmp_dir, ignore_errors=True)
                        except Exception as _ue:
                            log.warning(f'app_source_dir update failed: {_ue}')
                    else:
                        log.info(f'Symlink kept: {cur_target} newer than {fname}')
                except Exception as _e:
                    log.warning(f'Symlink failed: {_e}')

            # Вычисляем SHA256 и подписываем если настроен RELEASE_SECRET
            sha256 = compute_sha256(save_path)
            secret = get_release_secret()
            sig_msg = ''
            if secret:
                try:
                    sign_release(save_path, secret)
                    from release_sign import sign as _ed_sign
                    _ed_sign(save_path)
                    sig_msg = f' | Подписан ✅ (HMAC + Ed25519)'
                except Exception as _se:
                    sig_msg = f' | Ошибка подписи: {_se}'
            else:
                sig_msg = ' | Настройте RELEASE_SECRET для подписи'

            flash(f'Файл загружен: {fname} ({size_mb:.1f} МБ){sig_msg}', 'success')
            flash(f'SHA256: {sha256[:32]}...', 'info')
            return redirect(url_for('admin.admin_updates_release'))

        # Сохранение release.json
        form   = request.form
        cur    = _load_release()
        ver = form.get('version', cur.get('version', '')).strip()
        rel_file = _safe_release_filename(form.get('file', cur.get(
            'file', f'school_app_v{ver}.tar.gz')))
        if not rel_file:
            flash('Недопустимое имя файла релиза', 'danger')
            return redirect(url_for('admin.admin_updates_release'))
        new_data = {
            'version':       ver,
            'file':          rel_file,
            'release_date':  form.get('release_date', cur.get('release_date', '')).strip(),
            'required':      form.get('required') == 'on',
            'release_notes': form.get('release_notes', '').strip(),
            'migrations':    [m.strip() for m in
                              form.get('migrations', '').splitlines() if m.strip()],
        }
        _save_release(new_data)

        # Обновляем симлинк если файл указан в release.json
        rel_file = new_data.get('file', f'school_app_v{new_data["version"]}.tar.gz')
        rel_path = os.path.join(RELEASES_DIR, rel_file)
        latest_link = os.path.join(RELEASES_DIR, 'school_app_latest.tar.gz')
        if os.path.exists(rel_path):
            try:
                import re as _re
                def _ver(s):
                    m = _re.search(r'(\d+\.\d+\.\d+)', s)
                    return tuple(int(x) for x in m.group(1).split('.')) if m else (0,0,0)
                cur_target = os.readlink(latest_link) if os.path.islink(latest_link) else ''
                if _ver(rel_file) >= _ver(cur_target):
                    if os.path.islink(latest_link) or os.path.exists(latest_link):
                        os.unlink(latest_link)
                    os.symlink(rel_file, latest_link)
                    log.info(f'Symlink updated: school_app_latest.tar.gz -> {rel_file}')
                else:
                    log.info(f'Symlink kept: {cur_target} newer than {rel_file}')
            except Exception as _e:
                log.warning(f'Symlink failed: {_e}')

        flash(f'release.json обновлён: v{new_data["version"]}', 'success')
        return redirect(url_for('admin.admin_updates_release'))

    release    = _get_release()
    # Список файлов в releases/
    rel_files  = sorted([
        {'name': f,
         'size': f'{os.path.getsize(os.path.join(RELEASES_DIR, f)) / 1024 / 1024:.1f} МБ',
         'url':  f'/releases/{f}',
         'is_signed': os.path.exists(os.path.join(RELEASES_DIR, f + '.sig'))}
        for f in os.listdir(RELEASES_DIR)
        if os.path.isfile(os.path.join(RELEASES_DIR, f))
        and (f.endswith('.tar.gz') or f.endswith('.zip'))
    ], key=lambda x: x['name'], reverse=True)

    return render_template('admin_updates_release.html',
                           release=release,
                           rel_files=rel_files,
                           release_file_path=RELEASE_FILE)




@bp.route('/admin/updates/release/activate', methods=['POST'])
@require_admin
def admin_release_activate():
    """Активировать файл релиза как текущий (откат или переключение версии)."""
    fname = request.form.get('filename', '').strip()
    if not fname:
        flash('Файл не указан', 'danger')
        return redirect(url_for('admin.admin_updates_release'))

    safe  = os.path.basename(fname)
    fpath = os.path.join(RELEASES_DIR, safe)
    if not os.path.exists(fpath):
        flash(f'Файл {safe} не найден', 'danger')
        return redirect(url_for('admin.admin_updates_release'))

    # Определяем версию из имени файла
    import re as _re
    m = _re.search(r'(\d+\.\d+\.\d+)', safe)
    version = m.group(1) if m else safe

    # Обновляем release.json
    current = _get_release()
    current['version'] = version
    current['file']    = safe
    _save_release(current)

    # Обновляем симлинк
    latest_link = os.path.join(RELEASES_DIR, 'school_app_latest.tar.gz')
    try:
        if os.path.islink(latest_link) or os.path.exists(latest_link):
            os.unlink(latest_link)
        os.symlink(safe, latest_link)
        log.info(f'Activated release: {safe} (v{version})')
    except Exception as e:
        log.warning(f'Symlink failed: {e}')

    flash(f'✅ Активирован релиз v{version} ({safe})', 'success')
    return redirect(url_for('admin.admin_updates_release'))


@bp.route('/admin/licenses/<int:lid>')
@require_admin
def admin_license_detail(lid):
    """Детальный просмотр лицензии с историей инсталляций."""
    lic = License.query.get_or_404(lid)
    installs = LicenseInstall.query.filter_by(license_id=lid)        .order_by(LicenseInstall.activated_at.desc()).all()
    feedback_count = FeedbackItem.query.filter_by(license_id=lid).count()
    return render_template('admin_license_detail.html',
                           lic=lic,
                           installs=installs,
                           feedback_count=feedback_count)



@bp.route('/admin/licenses/<int:lid>/installs/<int:iid>/deactivate', methods=['POST'])
@require_admin
def admin_install_deactivate(lid, iid):
    """Деактивация конкретной инсталляции из панели."""
    install = LicenseInstall.query.filter_by(id=iid, license_id=lid).first_or_404()
    install.is_active = False
    db.session.commit()
    flash(f'Инсталляция {install.hostname or install.instance_id[:16]} деактивирована', 'success')
    return redirect(url_for('admin.admin_license_detail', lid=lid))



@bp.route('/admin/licenses/<int:lid>/installs/<int:iid>/activate', methods=['POST'])
@require_admin
def admin_install_activate(lid, iid):
    """Повторная активация инсталляции из панели."""
    install = LicenseInstall.query.filter_by(id=iid, license_id=lid).first_or_404()
    lic = install.license
    active_count = LicenseInstall.query.filter_by(license_id=lid, is_active=True).count()
    if active_count >= lic.max_installs:
        flash(f'Лимит инсталляций ({lic.max_installs}) исчерпан', 'danger')
    else:
        install.is_active = True
        db.session.commit()
        flash('Инсталляция активирована', 'success')
    return redirect(url_for('admin.admin_license_detail', lid=lid))


@bp.route('/admin/login', methods=['GET', 'POST', 'HEAD'])
@limiter.limit('20 per minute')
@brute_protect
def admin_login():
    _csrf_check()
    if request.method == 'POST':
        pwd      = request.form.get('password', '')
        username = request.form.get('username', '')
        env_username = current_app.config.get('ADMIN_USERNAME', 'admin')
        import hmac as _hm
        _env_pwd = current_app.config.get('ADMIN_PASSWORD') or ''
        if (_env_pwd and _hm.compare_digest(pwd.encode(), _env_pwd.encode())
                and (not username or username == env_username)):
            session.clear()
            session['admin_logged_in'] = True
            session['admin_username'] = env_username
            session['admin_is_super'] = True
            record_success(get_client_ip())
            return redirect(url_for('admin.admin_dashboard'))
        else:
            # Проверяем AdminUser из БД
            admin = AdminUser.query.filter(
                (AdminUser.username == username) | (AdminUser.email == username)
            ).filter_by(is_active=True).first()
            if admin and admin.check_password(pwd):
                session.clear()
                session['admin_logged_in'] = True
                session['admin_username'] = admin.username
                session['admin_is_super'] = admin.is_superadmin
                admin.last_login = utcnow()
                auth_log.info('admin_login', username=username, ip=request.remote_addr)
                db.session.commit()
                record_success(get_client_ip())
                return redirect(url_for('admin.admin_dashboard'))
            record_failed_attempt(get_client_ip())
            flash('Неверный пароль', 'danger')
    return render_template('admin_login.html', logo_url=ServerSetting.get('email_logo_url', ''))



@bp.route('/manage-sys/auth', methods=['GET', 'POST'])
def admin_login_alias():
    """Скрытый алиас страницы входа."""
    return admin_login()
    return admin_login()


@bp.route('/admin/logout')
@require_admin
def admin_logout():
    session.clear()
    return redirect(url_for('admin.admin_login'))





@bp.route('/admin/')
@require_admin
def admin_dashboard():
    licenses        = License.query.order_by(License.issued_at.desc()).all()
    feedback_new    = FeedbackItem.query.filter_by(status='new').count()
    feedback_all    = FeedbackItem.query.count()
    total_licenses  = License.query.count()
    active_licenses = License.query.filter_by(is_active=True).count()
    recent_feedback = (
        FeedbackItem.query
        .filter_by(status='new')
        .order_by(FeedbackItem.created_at.desc())
        .limit(10)
        .all()
    )
    try:
        from models import Registration
        total_instances  = Registration.query.count()
        active_instances = Registration.query.filter_by(status='active').count()
        recent_regs      = Registration.query.order_by(Registration.created_at.desc()).limit(5).all()
        import datetime as _dt
        expired_licenses = License.query.filter(
            License.is_active == True,
            License.expires_at != None,
            License.expires_at < _dt.datetime.utcnow()
        ).count()
    except Exception as e:
        total_instances = active_instances = expired_licenses = 0
        recent_regs = []
    conv_alert = get_conversion_alert()

    return render_template(
        'admin_dashboard.html',
        licenses=licenses,
        feedback_new=feedback_new,
        feedback_all=feedback_all,
        total_licenses=total_licenses,
        active_licenses=active_licenses,
        recent_feedback=recent_feedback,
        total_instances=total_instances,
        active_instances=active_instances,
        recent_regs=recent_regs,
        expired_licenses=expired_licenses,
        conv_alert=conv_alert,
    )

@bp.route('/admin/licenses')
@require_admin
def admin_licenses():
    licenses = License.query.order_by(License.issued_at.desc()).all()
    return render_template('admin_licenses.html', licenses=licenses)



@bp.route('/admin/licenses/create', methods=['GET', 'POST'])
@require_admin
def admin_license_create():
    if request.method == 'POST':
        f = request.form
        key = f.get('key') or secrets.token_urlsafe(32)

        # Срок действия
        expires_at = None
        days = f.get('expires_days', '').strip()
        if days and days != '0':
            try:
                expires_at = utcnow() + timedelta(days=int(days))
            except ValueError:
                pass

        lic = License(
            key          = key,
            customer     = f.get('customer', '').strip(),
            email        = f.get('email', '').strip() or None,
            plan         = f.get('plan', 'basic'),
            max_users    = int(f.get('max_users', 50)),
            max_installs = int(f.get('max_installs', 1)),
            expires_at   = expires_at,
            note         = f.get('note', '').strip() or None,
            is_active    = True,
        )
        db.session.add(lic)
        db.session.commit()
        flash(f'Лицензия создана: {key}', 'success')
        return redirect(url_for('admin.admin_licenses'))

    # Генерируем ключ заранее
    suggested_key = secrets.token_urlsafe(32)
    return render_template('admin_license_create.html', suggested_key=suggested_key)



@bp.route('/admin/licenses/<int:lid>/toggle', methods=['POST'])
@require_admin
def admin_license_toggle(lid):
    lic = License.query.get_or_404(lid)
    lic.is_active = not lic.is_active
    db.session.commit()
    state = 'активирована' if lic.is_active else 'деактивирована'
    flash(f'Лицензия {lic.key[:16]}… {state}', 'success')
    return redirect(url_for('admin.admin_licenses'))



@bp.route('/admin/licenses/<int:lid>/delete', methods=['POST'])
@require_admin
def admin_license_delete(lid):
    lic = License.query.get_or_404(lid)
    db.session.delete(lic)
    db.session.commit()
    flash('Лицензия удалена', 'success')
    return redirect(url_for('admin.admin_licenses'))



@bp.route('/admin/feedback')
@require_admin
def admin_feedback():
    status_filter   = request.args.get('status', '')
    type_filter     = request.args.get('type', '')
    priority_filter = request.args.get('priority', '')
    search          = request.args.get('q', '').strip()
    sort            = request.args.get('sort', 'priority')
    order           = request.args.get('order', 'desc')
    q = FeedbackItem.query
    if status_filter:
        q = q.filter_by(status=status_filter)
    if type_filter:
        q = q.filter_by(type=type_filter)
    if priority_filter:
        q = q.filter_by(priority=priority_filter)
    if search:
        from models import FeedbackMessage
        matching_ticket_ids = [row[0] for row in db.session.execute(
            db.text(
                "SELECT DISTINCT fi.id FROM feedback_items fi "
                "LEFT JOIN feedback_messages fm ON fm.feedback_id = fi.id "
                "WHERE fi.title LIKE :s "
                "OR fi.description LIKE :s "
                "OR fi.username LIKE :s "
                "OR fi.subdomain LIKE :s "
                "OR fm.body LIKE :s"
            ), {'s': f'%{search}%'}
        ).fetchall()]
        q = q.filter(FeedbackItem.id.in_(matching_ticket_ids))
    prio_order = db.case(
        {'critical': 4, 'high': 3, 'medium': 2, 'low': 1},
        value=FeedbackItem.priority, else_=0
    )
    sort_map = {
        'priority':   prio_order,
        'created_at': FeedbackItem.created_at,
        'status':     FeedbackItem.status,
        'type':       FeedbackItem.type,
        'is_read':    FeedbackItem.is_read,
    }
    sort_col = sort_map.get(sort, prio_order)
    if order == 'asc':
        q = q.order_by(sort_col.asc(), FeedbackItem.created_at.desc())
    else:
        q = q.order_by(sort_col.desc(), FeedbackItem.created_at.desc())
    items = q.all()

    stats = {
        'new':         FeedbackItem.query.filter_by(status='new').count(),
        'in_progress': FeedbackItem.query.filter_by(status='in_progress').count(),
        'resolved':    FeedbackItem.query.filter_by(status='resolved').count(),
        'total':       FeedbackItem.query.count(),
        'bugs':        FeedbackItem.query.filter_by(type='bug').count(),
        'critical':    FeedbackItem.query.filter_by(priority='critical').count(),
    }
    reg_by_lic = {r.license_id: r
                  for r in Registration.query.filter(
                      Registration.license_id.isnot(None)).all()}

    return render_template(
        'admin_feedback.html',
        items=items, stats=stats,
        status_filter=status_filter, type_filter=type_filter,
        priority_filter=priority_filter, search=search, sort=sort, order=order,
        reg_by_lic=reg_by_lic,
        reg_users={}
    )



@bp.route('/admin/feedback/export')
@require_admin
def admin_feedback_export():
    """Экспорт тикетов в CSV или Excel."""
    from models import FeedbackItem, Registration
    from flask import Response, send_file
    import io, csv
    from datetime import datetime

    fmt = request.args.get('fmt', 'csv')  # csv или xlsx
    status_filter   = request.args.get('status', '')
    type_filter     = request.args.get('type', '')
    priority_filter = request.args.get('priority', '')
    search          = request.args.get('q', '').strip()

    q = FeedbackItem.query
    if status_filter:
        q = q.filter_by(status=status_filter)
    if type_filter:
        q = q.filter_by(type=type_filter)
    if priority_filter:
        q = q.filter_by(priority=priority_filter)
    if search:
        q = q.filter(db.or_(
            FeedbackItem.title.ilike(f'%{search}%'),
            FeedbackItem.description.ilike(f'%{search}%'),
            FeedbackItem.username.ilike(f'%{search}%'),
        ))
    items = q.order_by(FeedbackItem.created_at.desc()).all()

    headers = ['ID', 'Заголовок', 'Тип', 'Приоритет', 'Статус',
               'Инстанс', 'Пользователь', 'Email', 'Создан', 'Обновлён', 'Описание']

    rows = []
    for item in items:
        rows.append([
            item.id,
            item.title or '',
            item.type or '',
            item.priority or '',
            item.status or '',
            item.subdomain or '',
            item.username or '',
            item.email or '',
            item.created_at.strftime('%d.%m.%Y %H:%M') if item.created_at else '',
            item.updated_at.strftime('%d.%m.%Y %H:%M') if item.updated_at else '',
            (item.description or '')[:500],
        ])

    ts = datetime.now().strftime('%Y%m%d_%H%M%S')

    if fmt == 'xlsx':
        try:
            import openpyxl
            from openpyxl.styles import Font, PatternFill, Alignment
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = 'Тикеты'

            # Заголовки
            header_fill = PatternFill('solid', fgColor='1a56db')
            header_font = Font(bold=True, color='FFFFFF', size=11)
            for col, h in enumerate(headers, 1):
                cell = ws.cell(row=1, column=col, value=h)
                cell.fill = header_fill
                cell.font = header_font
                cell.alignment = Alignment(horizontal='center')

            # Данные
            status_colors = {
                'new': 'FFF3CD', 'in_progress': 'CCE5FF',
                'resolved': 'D4EDDA', 'closed': 'E2E3E5'
            }
            priority_colors = {
                'critical': 'F8D7DA', 'high': 'FFE5D0',
                'medium': 'FFF3CD', 'low': 'D4EDDA'
            }
            for row_idx, row in enumerate(rows, 2):
                for col_idx, val in enumerate(row, 1):
                    cell = ws.cell(row=row_idx, column=col_idx, value=str(val) if val else '')
                    # Цвет строки по статусу
                    status = row[4]
                    if status in status_colors:
                        cell.fill = PatternFill('solid', fgColor=status_colors[status])

            # Ширина колонок
            col_widths = [6, 40, 12, 12, 14, 18, 20, 25, 18, 18, 60]
            for col, width in enumerate(col_widths, 1):
                ws.column_dimensions[openpyxl.utils.get_column_letter(col)].width = width

            ws.freeze_panes = 'A2'

            buf = io.BytesIO()
            wb.save(buf)
            buf.seek(0)
            return send_file(
                buf,
                mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                as_attachment=True,
                download_name=f'tickets_{ts}.xlsx'
            )
        except ImportError:
            pass  # fallback to CSV

    # CSV экспорт
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=';', quoting=csv.QUOTE_ALL)
    writer.writerow(headers)
    writer.writerows(rows)
    buf.seek(0)
    return Response(
        '﻿' + buf.getvalue(),  # BOM для Excel
        mimetype='text/csv; charset=utf-8-sig',
        headers={'Content-Disposition': f'attachment; filename=tickets_{ts}.csv'}
    )


@bp.route('/admin/feedback/<int:fid>', methods=['GET', 'POST'])
@require_admin
def admin_feedback_detail(fid):
    item = FeedbackItem.query.get_or_404(fid)

    if not item.is_read:
        item.is_read = True
        db.session.commit()

    if request.method == 'POST':
        action = request.form.get('action')

        if action == 'respond':
            response   = request.form.get('response', '').strip()
            new_status = request.form.get('status', item.status)
            if new_status == 'new':
                new_status = 'in_progress'      # ответили — уже не «новое»
            if not response:
                flash('Ответ не может быть пустым', 'warning')
                return redirect(url_for('admin.admin_feedback_detail', fid=fid))
            if len(response) > 5000:
                flash(f'Ответ слишком длинный: {len(response)} символов, максимум 5000', 'warning')
                return redirect(url_for('admin.admin_feedback_detail', fid=fid))

            # Сохраняем в историю переписки
            _op_name = 'Служба поддержки'
            try:
                _uname = session.get('admin_username', '')
                if _uname:
                    _au = AdminUser.query.filter_by(username=_uname).first()
                    if _au and _au.full_name:
                        _op_name = _au.full_name
                    elif _uname:
                        _op_name = _uname
            except Exception:
                pass
            msg = FeedbackMessage(
                feedback_id = item.id,
                sender_type = 'support',
                sender_name = _op_name,
                body        = response,
            )
            db.session.add(msg)

            item.developer_response = response
            item.responded_at       = utcnow()
            item.status             = new_status
            if new_status == 'resolved':
                item.resolved_at = utcnow()
            item.updated_at = utcnow()
            db.session.commit()

            # Отправляем webhook клиенту
            # Вложение к этому ответу (опционально)
            _att_files = [f for f in request.files.getlist('attachment') if f and f.filename]
            if _att_files:
                from routes.client import _save_feedback_files
                _saved, _failed = _save_feedback_files(item.id, msg.id, _att_files, 'support')
                if _failed:
                    flash('Не все файлы загружены: ' + '; '.join(_failed), 'warning')
            _send_webhook(item)


            # Уведомляем пользователя по email — только один раз через БД
            try:
                lic = License.query.get(item.license_id) if item.license_id else None
                # Fallback — берём email из Registration если нет лицензии
                _to_email = (lic.email if lic and lic.email else None)
                if not _to_email:
                    _reg = Registration.query.filter(
                        Registration.license_id == item.license_id
                    ).first() if item.license_id else None
                    if _reg: _to_email = _reg.admin_email
                # Тикет из личного кабинета без лицензии: email хранится в page_url
                if not _to_email and (item.page_url or '').startswith('client-cabinet:'):
                    _to_email = item.page_url.split(':', 1)[1].strip() or None
                if _to_email:
                    base_domain = ServerSetting.get("base_domain",
                                  os.environ.get("BASE_DOMAIN", "example.ru"))
                    status_names = {"new":"Новое","in_progress":"В работе",
                                    "resolved":"Решено","rejected":"Отклонено"}
                    status_label = status_names.get(item.status, item.status)
                    subj = f"Ответ на ваше обращение #{item.id}: {item.title[:50]}"
                    body = (
                        f"Здравствуйте!\n\n"
                        f"Мы ответили на ваше обращение #{item.id}.\n\n"
                        f"Тема: {item.title}\n"
                        f"Статус: {status_label}\n\n"
                        f"Ответ оператора:\n{item.developer_response}\n\n"
                        f"С уважением,\nПоддержка Учебный План 360°"
                    )
                    # Антидублирование через БД
                    from datetime import datetime as _dt
                    _sent_key = f'reply_sent_{item.id}_{item.responded_at}'
                    _last = ServerSetting.get(_sent_key, '')
                    _now = utcnow()
                    _ok_to_send = True
                    if _last:
                        try:
                            _last_dt = _dt.strptime(_last, '%Y%m%d%H%M%S')
                            if (_now - _last_dt).total_seconds() < 60:
                                _ok_to_send = False
                        except Exception:
                            pass
                    if _ok_to_send:
                        _s = ServerSetting.query.filter_by(key=_sent_key).first()
                        if _s: _s.value = _now.strftime('%Y%m%d%H%M%S')
                        else: db.session.add(ServerSetting(key=_sent_key, value=_now.strftime('%Y%m%d%H%M%S')))
                        db.session.commit()
                        try:
                            from utils import _brand_email, _send_support_email
                            _cab = (item.page_url or '').startswith('client-cabinet:')
                            _t, _h = _brand_email(
                                f'Ответ на обращение #{item.id}', intro=f'Тема: {item.title}',
                                quote=item.developer_response or '', rows=[('Статус', status_label)],
                                note=('Чтобы продолжить, просто ответьте на это письмо.' if _cab else
                                      'Ответ также виден в системе, в разделе обращений. Чтобы продолжить, просто ответьте на это письмо.'),
                                button=('Мои обращения', f'https://{base_domain}/dashboard/tickets') if _cab else None)
                            _send_support_email(_to_email, subj, _t, _h)
                        except Exception:
                            log.warning('Ответ на обращение: оформленное письмо не ушло, отправляю текстом', exc_info=True)
                            _send_email(_to_email, subj, body)
                        log.info(f'Feedback reply sent to {_to_email} for #{item.id}')
                        feedback_log.info('feedback_reply_sent', feedback_id=item.id, email=_to_email, status=item.status)
            except Exception as _fe:
                log.warning(f"Feedback reply email failed: {_fe}")
                feedback_log.warning('feedback_reply_email_failed', feedback_id=item.id, error=str(_fe))

            flash('Ответ отправлен' + (' и webhook доставлен' if item.webhook_sent else ''), 'success')
            return redirect(url_for('admin.admin_feedback_detail', fid=fid))

        elif action == 'status':
            new_status = request.form.get('status')
            if new_status in ('new', 'in_progress', 'resolved', 'rejected'):
                item.status = new_status
                if new_status == 'resolved' and not item.resolved_at:
                    item.resolved_at = utcnow()
                item.updated_at = utcnow()
                db.session.commit()
                flash(f'Статус изменён: {new_status}', 'success')

        elif action == 'delete':
            from routes.client import delete_feedback_item
            delete_feedback_item(item)
            db.session.commit()
            flash('Обращение удалено', 'success')
            return redirect(url_for('admin.admin_feedback'))

        return redirect(url_for('admin.admin_feedback_detail', fid=fid))

    attachments = FeedbackAttachment.query.filter_by(feedback_id=item.id)\
                  .order_by(FeedbackAttachment.created_at.asc()).all()
    messages = FeedbackMessage.query.filter_by(feedback_id=item.id)\
               .order_by(FeedbackMessage.created_at.asc()).all()
    last_message_id = messages[-1].id if messages else 0
    return render_template('admin_feedback_detail.html', item=item,
                           feedback=item, messages=messages,
                           attachments=attachments,
                           last_message_id=last_message_id)


@bp.route('/admin/heartbeat', methods=['POST'])
@require_admin
def admin_heartbeat():
    """Обновляет время последней активности оператора."""
    from models import ServerSetting
    from datetime import datetime
    ServerSetting.set('operator_last_seen', datetime.utcnow().isoformat(), 'system')
    return jsonify({'ok': True})


@bp.route('/admin/operator-status')
def admin_operator_status():
    """Публичный endpoint — онлайн ли оператор поддержки (без авторизации)."""
    from models import ServerSetting
    from datetime import datetime
    last_seen_str = ServerSetting.get('operator_last_seen', '')
    online = False
    if last_seen_str:
        try:
            last_seen = datetime.fromisoformat(last_seen_str)
            diff = (datetime.utcnow() - last_seen).total_seconds()
            online = diff < 120  # онлайн если был активен < 2 минут назад
        except Exception:
            pass
    return jsonify({'online': online, 'last_seen': last_seen_str})


@bp.route('/admin/feedback/<int:fid>/messages')
@require_admin
def admin_feedback_messages(fid):
    """Polling новых сообщений в тикете."""
    since_id = request.args.get('since', 0, type=int)
    msgs = FeedbackMessage.query.filter(
        FeedbackMessage.feedback_id == fid,
        FeedbackMessage.id > since_id
    ).order_by(FeedbackMessage.created_at.asc()).all()
    from crypto_utils import decrypt_text
    result = []
    for m in msgs:
        atts = []
        for a in m.attachments:
            atts.append({'id': a.id, 'filename': a.filename, 'size_human': a.size_human or ''})
        result.append({
            'id': m.id,
            'sender_type': m.sender_type,
            'sender_name': m.sender_name or 'Поддержка',
            'body': decrypt_text(m.body),
            'created_at': m.created_at.strftime('%d.%m.%Y %H:%M') if m.created_at else '',
            'attachments': atts,
            'is_read': bool(m.is_read),
        })
    # Статус прочтения для всех сообщений поддержки в этом тикете
    read_updates = []
    sent_msgs = FeedbackMessage.query.filter(
        FeedbackMessage.feedback_id == fid,
        FeedbackMessage.sender_type == 'support',
        FeedbackMessage.is_read == 1
    ).all()
    for m in sent_msgs:
        read_updates.append({'id': m.id, 'is_read': True})
    return jsonify({'status': 'ok', 'messages': result, 'read_updates': read_updates})


# ══════════════════════════════════════════════════════════════════════════════
# ИНИЦИАЛИЗАЦИЯ
# ══════════════════════════════════════════════════════════════════════════════

def create_demo_data():
    """Создаёт демо-лицензию при первом запуске"""
    if License.query.count() == 0:
        demo = License(
            key          = 'DEMO-' + secrets.token_urlsafe(24),
            customer     = 'Демо — колледж №1',
            email        = 'admin@school.local',
            plan         = 'pro',
            max_users    = 100,
            max_installs = 3,
            note         = 'Демо-лицензия, создана автоматически',
        )
        db.session.add(demo)
        db.session.commit()
        log.info(f'Demo license created: {demo.key}')
        log.info(f'\n{"="*60}')
        log.info(f'  DEMO LICENSE KEY: {demo.key}')
        log.info(f'  Admin panel:      http://localhost:{current_app.config["PORT"]}/admin/')
        log.info('  Admin password:   см. ADMIN_PASSWORD в файле .env')
        log.info(f'  Database engine:  {_DB_ENGINE}')
        log.info(f'{"="*60}\n')


@bp.route('/admin/registrations')
@require_admin
def admin_registrations():
    """Список заявок на регистрацию."""
    regs = Registration.query.order_by(Registration.created_at.desc()).all()
    return render_template('admin_registrations.html', regs=regs)




@bp.route('/admin/registrations/<int:rid>')
@require_admin
def admin_registration_detail(rid):
    """Детали заявки с логом деплоя."""
    reg = Registration.query.get_or_404(rid)
    return render_template('admin_registration_detail.html', reg=reg)




@bp.route('/admin/registrations/<int:rid>/redeploy', methods=['POST'])
@require_admin
def admin_redeploy(rid):
    """Повторный деплой (если упал)."""
    reg = Registration.query.get_or_404(rid)
    if reg.status == 'deploying':
        flash('Развёртывание этой системы уже идёт', 'warning')
        return redirect(url_for('admin.admin_registration_detail', rid=rid))
    wipe = False
    if reg.deployed_at:
        # система уже работала: повторный деплой заменит каталог с её базой и загрузками
        if (request.form.get('confirm_wipe') or '').strip() != reg.subdomain:
            flash(f'{reg.subdomain} уже работала. Повторный деплой заменит её данные (старый каталог будет сохранён рядом). '
                  f'Чтобы продолжить, введите имя поддомена в поле подтверждения.', 'danger')
            return redirect(url_for('admin.admin_registration_detail', rid=rid))
        wipe = True
    reg.status = 'pending'
    reg.deploy_log = ''
    db.session.commit()
    import threading
    _flask_app = current_app._get_current_object()      # раньше имя не было определено: кнопка падала с NameError (500)
    threading.Thread(target=_deploy_instance, args=(reg.id, _flask_app, wipe), daemon=True).start()
    flash(f'Деплой перезапущен для {reg.subdomain}', 'info')
    return redirect(url_for('admin.admin_registration_detail', rid=rid))


# ══════════════════════════════════════════════════════════════════════════════
# ДЕПЛОЙ ИНСТАНСА
# ══════════════════════════════════════════════════════════════════════════════

def _deploy_instance(reg_id: int, flask_app=None):
    """
    Автоматически разворачивает копию SchoolPlan для клиента.

    Алгоритм:
    1. Найти свободный порт (5100+)
    2. Скопировать приложение в /opt/schoolplan/<subdomain>/
    3. Создать .env с уникальными параметрами
    4. Создать и запустить systemd-сервис
    5. Добавить nginx vhost для поддомена
    6. Создать лицензию
    7. Отправить email клиенту
    8. Обновить статус
    """
    import os, shutil, secrets, string, socket, subprocess, time

    with (flask_app or current_app._get_current_object()).app_context():
        reg = Registration.query.get(reg_id)
        if not reg:
            return

        def _log(msg: str):
            log.info(f'[deploy:{reg.subdomain}] {msg}')
            reg.deploy_log = (reg.deploy_log or '') + f'\n{msg}'
            try:
                db.session.commit()
            except Exception:
                db.session.rollback()

        try:
            reg.status = 'deploying'
            db.session.commit()

            _log('🚀 Начало деплоя...')

            # ── Конфиг из env ────────────────────────────────────────────────
            def _gs(k, env_key, default=''):
                try:
                    from models import ServerSetting as SS
                    v = SS.get(k)
                    if v: return v
                except Exception:
                    log.debug("suppressed exception", exc_info=True)
                return os.environ.get(env_key, default)

            base_domain    = _gs('base_domain',       'BASE_DOMAIN',       'example.ru')
            app_source_dir = _gs('app_source_dir',    'APP_SOURCE_DIR',    '/opt/school_app_src')
            deploy_root    = _gs('deploy_root',       'DEPLOY_ROOT',       '/opt/schoolplan')
            server_ip      = _gs('server_ip',         'SERVER_IP',         _get_server_ip())
            license_server = _gs('license_server_url','LICENSE_SERVER_URL',
                                 f'http://{server_ip}:5001')
            workers        = _gs('deploy_workers',    'DEPLOY_WORKERS',    '2')

            os.makedirs(deploy_root, exist_ok=True)
            instance_dir = os.path.join(deploy_root, reg.subdomain)

            # ── Порт ─────────────────────────────────────────────────────────
            port = _find_free_port(5100, 5200)
            reg.deploy_port = port
            db.session.commit()
            _log(f'📌 Порт: {port}')

            # ── Копируем приложение ──────────────────────────────────────────
            if os.path.exists(instance_dir):
                shutil.rmtree(instance_dir)
            shutil.copytree(app_source_dir, instance_dir,
                            ignore=shutil.ignore_patterns(
                                'instance', 'venv', '__pycache__', '*.pyc'))
            _log(f'📂 Скопировано в {instance_dir}')

            # ── Создаём venv и устанавливаем зависимости ────────────────────
            _log('🐍 Создание venv...')
            subprocess.run(['python3', '-m', 'venv',
                            os.path.join(instance_dir, 'venv')],
                           check=True, capture_output=True, timeout=60)
            pip = os.path.join(instance_dir, 'venv', 'bin', 'pip')
            subprocess.run([pip, 'install', '-r',
                            os.path.join(instance_dir, 'requirements.txt'),
                            '-q', '--no-cache-dir'],
                           check=True, capture_output=True, timeout=300)
            # gunicorn устанавливаем отдельно — он может не быть в requirements.txt
            subprocess.run([pip, 'install', 'gunicorn', '-q', '--no-cache-dir'],
                           check=True, capture_output=True, timeout=60)
            _log('✅ Зависимости установлены')

            # ── .env ─────────────────────────────────────────────────────────
            secret_key  = secrets.token_hex(32)
            admin_pass  = ''.join(secrets.choice(
                string.ascii_letters + string.digits) for _ in range(14))
            inst_path   = os.path.join(instance_dir, 'instance')
            os.makedirs(inst_path, exist_ok=True)

            # Создаём лицензию заранее (ключ нужен в .env)
            lic_key = _make_license_key()
            lic = License(
                key         = lic_key,
                customer    = reg.org_name,
                email       = reg.admin_email,
                plan        = reg.plan,
                max_users   = reg.max_users,
                max_installs= 1,
                is_active   = True,
            )
            db.session.add(lic)
            db.session.flush()
            reg.license_id = lic.id
            db.session.commit()
            _log(f'🔑 Лицензия создана: {lic_key[:20]}...')

            env_content = f"""# {reg.org_name} — {reg.subdomain}.{base_domain}
SECRET_KEY={secret_key}
FLASK_ENV=production
DEBUG=False

DATABASE_URL=sqlite:////{inst_path}/school.db
PORT={port}
APP_HOST={reg.subdomain}.{base_domain}
INSTANCE_DIR={inst_path}

ADMIN_USERNAME=admin
ADMIN_PASSWORD={admin_pass}

REMOTE_FEEDBACK_ENABLED=true
REMOTE_FEEDBACK_API_URL={license_server}/api/v1
REMOTE_FEEDBACK_API_KEY={lic_key}
"""
            with open(os.path.join(instance_dir, '.env'), 'w') as f:
                f.write(env_content)
            _log('⚙️ .env создан')

            # ── Инициализируем БД ─────────────────────────────────────────────
            py = os.path.join(instance_dir, 'venv', 'bin', 'python')
            init_script = f"""
import sys, os
sys.path.insert(0, '{instance_dir}')
# Читаем .env с принудительной заменой
for line in open('{instance_dir}/.env'):
    line=line.strip()
    if line and not line.startswith('#') and '=' in line:
        k,_,v=line.partition('=')
        os.environ[k.strip()] = v.strip()
from app import create_app
from extensions import db
from seeds import seed_database
app = create_app()
with current_app._get_current_object().app_context():
    db.create_all()
    seed_database()

    # Правильный пароль admin из .env
    from models import User, SystemSetting
    admin = User.query.filter_by(username='admin').first()
    if admin:
        admin_pwd = os.environ.get('ADMIN_PASSWORD', '')
        if admin_pwd:
            admin.set_password(admin_pwd)
            db.session.commit()

    # Прописываем URL и ключ License Server в настройки приложения
    def _set(key, val, cat='license'):
        s = SystemSetting.query.filter_by(key=key).first()
        if s:
            s.value = val
        else:
            db.session.add(SystemSetting(key=key, value=val, category=cat))

    license_url = os.environ.get('REMOTE_FEEDBACK_API_URL', '')
    license_key = os.environ.get('REMOTE_FEEDBACK_API_KEY', '')

    _set('remote_feedback_api_url',   license_url, 'feedback')
    _set('remote_feedback_api_key',   license_key, 'feedback')
    _set('remote_feedback_enabled',   'true',      'feedback')
    _set('license_status',            'valid',      'license')
    _set('license_plan',              '{reg.plan}', 'license')
    _set('license_max_users',         str({reg.max_users}), 'license')
    db.session.commit()
    log.info('Settings saved')
    log.info('DB OK')
"""
            r = subprocess.run([py, '-c', init_script],
                               cwd=instance_dir,
                               capture_output=True, text=True, timeout=60)
            if 'DB OK' in r.stdout:
                _log('🗄️ База данных инициализирована')
            else:
                raise RuntimeError(f'DB init failed: {r.stderr[:200]}')

            # ── Systemd unit ──────────────────────────────────────────────────
            svc_name = f'schoolplan-{reg.subdomain}'
            gunicorn = os.path.join(instance_dir, 'venv', 'bin', 'gunicorn')
            unit = f"""[Unit]
Description=SchoolPlan — {reg.org_name} ({reg.subdomain})
After=network.target

[Service]
Type=simple
WorkingDirectory={instance_dir}
EnvironmentFile={instance_dir}/.env
ExecStart={gunicorn} --workers {workers} --bind 0.0.0.0:{port} \\
    --timeout 120 \\
    --access-logfile {inst_path}/access.log \\
    --error-logfile  {inst_path}/error.log \\
    "app:create_app()"
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
"""
            unit_path = f'/etc/systemd/system/{svc_name}.service'
            with open(unit_path, 'w') as f:
                f.write(unit)

            subprocess.run(['systemctl', 'daemon-reload'], check=True, timeout=30)
            subprocess.run(['systemctl', 'enable', '--now', svc_name],
                           check=True, timeout=30)
            time.sleep(3)
            _log(f'🔧 Сервис {svc_name} запущен')

            # ── Nginx vhost ───────────────────────────────────────────────────
            nginx_conf = f"""server {{
    listen 80;
    server_name {reg.subdomain}.{base_domain};
    client_max_body_size 50m;

    location /static/ {{
        alias {instance_dir}/static/;
        expires 7d;
    }}

    location / {{
        proxy_pass         http://127.0.0.1:{port};
        proxy_set_header   Host $host;
        proxy_set_header   X-Real-IP $remote_addr;
        proxy_set_header   X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header   X-Forwarded-Proto $scheme;
        proxy_read_timeout 120;
    }}
}}
"""
            nginx_path = f'/etc/nginx/sites-available/{reg.subdomain}'
            with open(nginx_path, 'w') as f:
                f.write(nginx_conf)
            link = f'/etc/nginx/sites-enabled/{reg.subdomain}'
            try:
                if os.path.islink(link):
                    os.unlink(link)
                os.symlink(nginx_path, link)
            except Exception as e:
                _log(f'   ⚠️ symlink: {e}')
            subprocess.run(['nginx', '-t'], check=True, capture_output=True, timeout=30)
            subprocess.run(['systemctl', 'reload', 'nginx'], check=True, timeout=30)
            _log(f'🌐 Nginx vhost: {reg.subdomain}.{base_domain}')

            # ── Обновляем статус ──────────────────────────────────────────────
            from datetime import datetime, timezone
            reg.status      = 'active'
            reg.deployed_at = datetime.now(timezone.utc)
            db.session.commit()
            _log(f'✅ Деплой завершён!')

            # ── Отправляем email ──────────────────────────────────────────────
            _send_welcome_email(reg, admin_pass, base_domain)

        except Exception as e:
            _log(f'❌ Ошибка деплоя: {e}')
            try:
                notify_deploy_failed(reg, str(e))
            except Exception:
                log.debug("suppressed exception", exc_info=True)
            reg.status = 'failed'
            try:
                db.session.commit()
            except Exception:
                db.session.rollback()
            log.error(f'Deploy failed for {reg.subdomain}: {e}', exc_info=True)


def _find_free_port(start: int = 5100, end: int = 5200) -> int:
    """Находит свободный порт в диапазоне."""
    import socket
    used = {r.deploy_port for r in Registration.query.filter(
        Registration.deploy_port.isnot(None)).all()}
    for port in range(start, end):
        if port in used:
            continue
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(('', port))
                return port
            except OSError:
                continue
    raise RuntimeError(f'Нет свободных портов в диапазоне {start}-{end}')


def _get_server_ip() -> str:
    """Возвращает основной IP сервера."""
    import socket
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(('8.8.8.8', 80))
            return s.getsockname()[0]
    except Exception:
        return '127.0.0.1'


def _make_license_key() -> str:
    """Генерирует лицензионный ключ."""
    import secrets, string
    chars = string.ascii_letters + string.digits + '-_'
    parts = [
        ''.join(secrets.choice(string.ascii_letters + string.digits)
                for _ in range(8))
        for _ in range(4)
    ]
    return '-'.join(parts)




_EMAIL_TEMPLATE_FIELD_KEYS = {
    'base.html':             ['brand_name', 'accent_color', 'footer_text'],
    'welcome_self.html':     ['title', 'intro', 'section_label', 'label_login',
                               'label_password', 'label_org', 'label_plan',
                               'label_lic_key', 'warning', 'button'],
    'welcome_saas.html':     ['title', 'intro', 'section_label', 'label_login',
                               'label_password', 'label_org', 'label_plan',
                               'label_lic_key', 'warning', 'button'],
    'deploy_error.html':     ['title', 'intro', 'section_label', 'label_org',
                               'label_subdomain', 'button'],
    'restore_password.html': ['title', 'intro', 'section_label', 'label_login_url',
                               'label_email', 'label_new_pass', 'warning', 'button'],
}
def _render_email(template_name: str, **ctx) -> str:
    """Рендерит Jinja шаблон письма из templates/emails/.
    Если в БД (ServerSetting) есть переопределённый шаблон (старый формат) — используем его.
    Поблочные переопределения полей (f_*) подгружаются для всех шаблонов в цепочке extends."""
    from jinja2 import Environment, FileSystemLoader, DictLoader, ChoiceLoader, select_autoescape
    tmpl_dir = os.path.join(_BASE_DIR, 'templates')
    overrides = {}
    for name in ('base.html', 'welcome_self.html', 'welcome_saas.html', 'deploy_error.html', 'restore_password.html'):
        ov = ServerSetting.get(f'email_tmpl_{name.replace(".html","")}', '')
        if ov:
            overrides[f'emails/{name}'] = ov
    env = Environment(
        loader=ChoiceLoader([DictLoader(overrides), FileSystemLoader(tmpl_dir)]),
        autoescape=select_autoescape(['html'])
    )
    tmpl = env.get_template(f'emails/{template_name}')
    field_ctx = {}
    tmpl_key = template_name.replace('.html', '')
    for fname in _EMAIL_TEMPLATE_FIELD_KEYS.get(template_name, []):
        val = ServerSetting.get(f'email_field_{tmpl_key}_{fname}', '')
        if val:
            field_ctx[f'f_{fname}'] = val
    for fname in _EMAIL_TEMPLATE_FIELD_KEYS.get('base.html', []):
        val = ServerSetting.get(f'email_field_base_{fname}', '')
        if val and f'f_{fname}' not in field_ctx:
            field_ctx[f'f_{fname}'] = val
    logo_url = ServerSetting.get('email_logo_url', '')
    if logo_url:
        field_ctx['f_logo_url'] = logo_url
    field_ctx.update(ctx)
    return tmpl.render(**field_ctx)

def _send_welcome_email(reg, admin_pass: str, base_domain: str):
    """Отправляет приветственное письмо клиенту."""
    import os
    def _gs(k, env_k, d=''):
        try:
            v = ServerSetting.get(k)
            if v: return v
        except Exception:
            log.debug("suppressed exception", exc_info=True)
        return os.environ.get(env_k, d)

    smtp_server = _gs('smtp_server', 'SMTP_SERVER', '')
    if not smtp_server:
        log.info(f'SMTP не настроен, пропускаем письмо для {reg.admin_email}')
        return
    try:
        import smtplib
        from email.mime.multipart import MIMEMultipart
        from email.utils import formataddr
        from email.header import Header
        from email.mime.text import MIMEText

        smtp_port    = int(_gs('smtp_port',      'SMTP_PORT',      '587'))
        smtp_user    = _gs('smtp_user',          'SMTP_USER',      '')
        smtp_pass    = _gs('smtp_pass',          'SMTP_PASS',      '')
        smtp_from    = _gs('smtp_from',          'SMTP_FROM',      f'noreply@{base_domain}')
        from_name    = _gs('smtp_from_name',     'SMTP_FROM_NAME', 'Учебный План 360°')

        is_self = getattr(reg, 'plan', '') == 'self_hosted'
        if is_self:
            url        = f'https://{base_domain}/login'
            url_label  = 'Личный кабинет'
            action_url = url
            note       = 'Дистрибутив для установки доступен в личном кабинете.'
            plan_label = 'Self-hosted (установка на вашем сервере)'
        else:
            url        = f'https://{reg.subdomain}.{base_domain}'
            url_label  = 'Адрес вашей системы'
            action_url = url + '/login'
            note       = 'Смените пароль при первом входе в систему.'
            plan_label = 'Облачный (SaaS)'

        body = ('Здравствуйте, ' + reg.admin_name + '!\n\n'
                'Ваш доступ к системе готов.\n\n'
                + url_label + ': ' + url + '\n'
                'Логин: ' + reg.admin_email + '\n'
                'Пароль: ' + admin_pass + '\n\n'
                + note + '\n\n'
                'Организация: ' + reg.org_name + '\n'
                'Тариф: ' + plan_label + '\n\n'
                'С уважением,\n' + from_name + '\nhttps://' + base_domain)
        try:
            html_body = _render_email('welcome_self.html' if is_self else 'welcome_saas.html',
                base_domain=base_domain, admin_name=reg.admin_name,
                org_name=reg.org_name, url=url, url_label=url_label,
                action_url=action_url, admin_pass=admin_pass,
                login_value='admin' if is_self else reg.admin_email,
                plan_label=plan_label, note=note, lic_key=None)
        except Exception:
            html_body = None

        msg = MIMEMultipart('alternative')
        msg['From']    = formataddr((str(Header(from_name, 'utf-8')), smtp_from))
        msg['Reply-To'] = formataddr((str(Header(from_name, 'utf-8')), smtp_from))
        msg['To']      = reg.admin_email
        msg['Subject'] = f'Ваш доступ готов — {reg.org_name}'
        msg.attach(MIMEText(body, 'plain', 'utf-8'))
        if html_body:
            msg.attach(MIMEText(html_body, 'html', 'utf-8'))

        # Порт 465 — SSL, порт 587/25 — STARTTLS
        if smtp_port == 465:
            import ssl as _ssl
            ctx = _ssl.create_default_context()
            with smtplib.SMTP_SSL(smtp_server, smtp_port,
                                  timeout=15, context=ctx) as server:
                server.login(smtp_user, smtp_pass)
                server.send_message(msg)
        else:
            with smtplib.SMTP(smtp_server, smtp_port, timeout=15) as server:
                server.ehlo()
                server.starttls()
                server.ehlo()
                server.login(smtp_user, smtp_pass)
                server.send_message(msg)
        log.info(f'Welcome email sent to {reg.admin_email}')
    except Exception as e:
        log.warning(f'Email send failed: {e}')


# ══════════════════════════════════════════════════════════════════════════════
# УПРАВЛЕНИЕ ИНСТАНСАМИ
# ══════════════════════════════════════════════════════════════════════════════



@bp.route('/admin/instances')
@require_admin
def admin_instances():
    """Все развёрнутые инстансы: живой статус, размер, входы пользователей (читается из базы инстанса на этом сервере)."""
    import subprocess, os

    regs = Registration.query.order_by(Registration.created_at.desc()).all()
    instances = []
    deploy_root = os.environ.get('DEPLOY_ROOT', '/opt/schoolplan')

    for reg in regs:
        svc = f'schoolplan-{reg.subdomain}'
        try:
            r = subprocess.run(['systemctl', 'is-active', svc], capture_output=True, text=True, timeout=3)
            svc_status = r.stdout.strip()  # active / inactive / failed
        except Exception:
            svc_status = 'unknown'

        inst_dir = os.path.join(deploy_root, reg.subdomain)
        disk_size = _instance_du(inst_dir)

        deletion_days_left = None
        if reg.deletion_requested_at:
            from datetime import timedelta, timezone as _tz
            dra = reg.deletion_requested_at
            if dra.tzinfo is None:
                dra = dra.replace(tzinfo=_tz.utc)
            target = dra + timedelta(days=30)
            deletion_days_left = max(0, (target - utcnow()).days)
        purge_hours_left = None
        if reg.status == 'unconfirmed' and reg.created_at:
            from utils import REG_CONFIRM_HOURS, _make_aware
            from datetime import timedelta
            purge_hours_left = max(0, -(-int(((_make_aware(reg.created_at) + timedelta(hours=REG_CONFIRM_HOURS)) - utcnow()).total_seconds()) // 3600))   # вверх
        instances.append({
            'purge_hours_left': purge_hours_left,
            'reg':        reg,
            'svc_status': svc_status,
            'disk_size':  disk_size,
            'inst_dir':   inst_dir,
            'svc_name':   svc,
            'plan':       reg.plan,
            'deletion_days_left': deletion_days_left,
            'logins':     _instance_login_stats(inst_dir) if reg.plan != 'self_hosted' else None,
        })

    # сначала упавшие, затем по активности за 7 дней, затем новые
    def _key(i):
        lg = i['logins'] or {}
        return (0 if i['svc_status'] == 'failed' else 1, -(lg.get('d7') or 0),
                -(i['reg'].created_at.timestamp() if i['reg'].created_at else 0))
    instances.sort(key=_key)
    summary = {'today': 0, 'd7': 0, 'd30': 0, 'users7': 0, 'with_data': 0}
    for i in instances:
        lg = i['logins']
        if lg and lg.get('ok'):
            summary['with_data'] += 1
            for k in ('today', 'd7', 'd30', 'users7'):
                summary[k] += lg.get(k) or 0

    return render_template('admin_instances.html',
                           instances=instances, summary=summary,
                           deploy_root=deploy_root,
                           base_domain=os.environ.get('BASE_DOMAIN', 'example.ru'))


_INST_CACHE = {}


def _instance_du(inst_dir):
    """Размер папки инстанса (du раз в 10 минут — на больших базах он небыстрый)."""
    import subprocess, time
    key = ('du', inst_dir)
    hit = _INST_CACHE.get(key)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    try:
        r2 = subprocess.run(['du', '-sh', inst_dir], capture_output=True, text=True, timeout=5)
        val = r2.stdout.split()[0] if r2.stdout else '—'
    except Exception:
        val = '—'
    _INST_CACHE[key] = (time.time(), val)
    return val


def _instance_db_path(inst_dir):
    import os
    path = os.path.join(inst_dir, 'instance', 'school.db')
    try:
        with open(os.path.join(inst_dir, '.env'), encoding='utf-8') as fh:
            for line in fh:
                if line.startswith('DATABASE_URL=sqlite:///'):
                    p = line.split('sqlite:///', 1)[1].strip()
                    path = '/' + p.lstrip('/')
                    break
    except OSError:
        pass
    return path


def _instance_login_stats(inst_dir):
    """Входы пользователей инстанса: сегодня, за 7 и 30 дней, по дням за 14 дней, пользователи, последний вход.
    База инстанса открывается только на чтение; результат кешируется на минуту."""
    import os, sqlite3, time
    from datetime import datetime, timedelta, timezone as _tz
    key = ('logins', inst_dir)
    hit = _INST_CACHE.get(key)
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    path = _instance_db_path(inst_dir)
    out = {'ok': False}
    if not os.path.exists(path):
        out['error'] = 'база не найдена'
        _INST_CACHE[key] = (time.time(), out)
        return out
    try:
        from zoneinfo import ZoneInfo
        msk = ZoneInfo('Europe/Moscow')
    except Exception:
        msk = _tz(timedelta(hours=3))
    now = datetime.now(msk)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    utc = lambda d: d.astimezone(_tz.utc).strftime('%Y-%m-%d %H:%M:%S')
    try:
        conn = sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=2)
        try:
            q = lambda sql, *a: conn.execute(sql, a).fetchone()
            W = "action = 'login' AND datetime(created_at) >= datetime(?)"
            out['today'] = q(f'SELECT COUNT(*) FROM system_logs WHERE {W}', utc(midnight))[0]
            out['d7'] = q(f'SELECT COUNT(*) FROM system_logs WHERE {W}', utc(now - timedelta(days=7)))[0]
            out['prev7'] = q("SELECT COUNT(*) FROM system_logs WHERE action = 'login' AND datetime(created_at) >= datetime(?) "
                             "AND datetime(created_at) < datetime(?)", utc(now - timedelta(days=14)), utc(now - timedelta(days=7)))[0]
            out['d30'] = q(f'SELECT COUNT(*) FROM system_logs WHERE {W}', utc(now - timedelta(days=30)))[0]
            out['users7'] = q(f'SELECT COUNT(DISTINCT user_id) FROM system_logs WHERE {W}', utc(now - timedelta(days=7)))[0]
            start = midnight - timedelta(days=13)
            per = dict(conn.execute(
                f"SELECT date(datetime(created_at, '+3 hours')) d, COUNT(*) FROM system_logs WHERE {W} GROUP BY d",
                (utc(start),)).fetchall())
            days = []
            for n in range(14):
                d = (start + timedelta(days=n)).date()
                days.append({'d': d.strftime('%d.%m'), 'n': per.get(d.isoformat(), 0)})
            peak = max([x['n'] for x in days] + [1])
            for x in days:
                x['h'] = round(x['n'] * 100 / peak)
            out['days'] = days
            out['users'] = q('SELECT COUNT(*) FROM users WHERE is_active = 1')[0]
            out['users30'] = q('SELECT COUNT(*) FROM users WHERE is_active = 1 AND last_login IS NOT NULL '
                               'AND datetime(last_login) >= datetime(?)', utc(now - timedelta(days=30)))[0]
            last = q("SELECT MAX(datetime(created_at)) FROM system_logs WHERE action = 'login'")[0] or \
                q('SELECT MAX(datetime(last_login)) FROM users')[0]
            out['last'] = None
            if last:
                lt = datetime.strptime(last[:19], '%Y-%m-%d %H:%M:%S').replace(tzinfo=_tz.utc).astimezone(msk)
                mins = int((now - lt).total_seconds() // 60)
                out['last'] = ('только что' if mins < 2 else f'{mins} мин назад' if mins < 60 else
                               f'{mins // 60} ч назад' if mins < 24 * 60 else
                               'вчера' if mins < 48 * 60 else lt.strftime('%d.%m.%Y'))
                out['last_full'] = lt.strftime('%d.%m.%Y %H:%M')
            out['ok'] = True
        finally:
            conn.close()
    except Exception as e:
        out = {'ok': False, 'error': str(e)[:120]}
    _INST_CACHE[key] = (time.time(), out)
    return out


@bp.route('/admin/instances/<int:rid>/action', methods=['POST'])
@require_admin
def admin_instance_action(rid):
    """Управление инстансом: start/stop/restart/delete."""
    import subprocess, shutil, os

    reg    = Registration.query.get_or_404(rid)
    action = request.form.get('action')
    svc    = f'schoolplan-{reg.subdomain}'

    if action in ('start', 'stop', 'restart'):
        try:
            subprocess.run(['systemctl', action, svc],
                           check=True, timeout=15)
            flash(f'✅ {svc}: {action}', 'success')
        except Exception as e:
            flash(f'❌ Ошибка: {e}', 'danger')

    elif action == 'delete':
        # Остановить и удалить сервис
        try:
            r = subprocess.run(['systemctl', 'is-active', svc],
                             capture_output=True, text=True, timeout=5)
            if r.stdout.strip() in ('active', 'activating', 'deactivating'):
                subprocess.run(['systemctl', 'stop', svc], timeout=15)
            r2 = subprocess.run(['systemctl', 'is-enabled', svc],
                              capture_output=True, text=True, timeout=5)
            if r2.stdout.strip() in ('enabled', 'enabled-runtime', 'static'):
                subprocess.run(['systemctl', 'disable', svc], timeout=10)
        except Exception:
            log.debug("suppressed exception", exc_info=True)
        # Удалить unit файл
        unit = f'/etc/systemd/system/{svc}.service'
        try:
            os.unlink(unit)
            subprocess.run(['systemctl', 'daemon-reload'], timeout=10)
        except Exception:
            log.debug("suppressed exception", exc_info=True)
        # Удалить nginx конфиг
        nginx_avail  = f'/etc/nginx/sites-available/{reg.subdomain}'
        nginx_enabled = f'/etc/nginx/sites-enabled/{reg.subdomain}'
        for p in (nginx_avail, nginx_enabled):
            try:
                os.unlink(p)
            except Exception:
                log.debug("suppressed exception", exc_info=True)
        try:
            subprocess.run(['systemctl', 'reload', 'nginx'], timeout=10)
        except Exception:
            log.debug("suppressed exception", exc_info=True)
        # Удалить папку инстанса
        deploy_root = os.environ.get('DEPLOY_ROOT', '/opt/schoolplan')
        inst_dir = os.path.join(deploy_root, reg.subdomain)
        try:
            shutil.rmtree(inst_dir)
        except Exception:
            log.debug("suppressed exception", exc_info=True)
        # Удалить запись из БД
        if reg.license_id:
            lic = License.query.get(reg.license_id)
            if lic:
                # Удалить связанные инсталляции лицензии (нет каскада в SQLite)
                from models import LicenseInstall
                LicenseInstall.query.filter_by(license_id=lic.id).delete()
                db.session.delete(lic)

        # Удалить связанный аккаунт клиента (личный кабинет), чтобы email
        # снова был доступен для регистрации
        if reg.admin_email:
            from models import ClientAccount
            client = ClientAccount.query.filter_by(email=reg.admin_email).first()
            if client:
                db.session.delete(client)

        db.session.delete(reg)
        db.session.commit()
        flash(f'✅ Инстанс {reg.subdomain} удалён (включая аккаунт {reg.admin_email})', 'success')
        return redirect(url_for('admin.admin_instances'))

    elif action == 'logs':
        # Вернуть последние строки лога
        try:
            r = subprocess.run(
                ['journalctl', '-u', svc, '-n', '50', '--no-pager'],
                capture_output=True, text=True, timeout=5
            )
            log_text = r.stdout
        except Exception as e:
            log_text = str(e)
        return log_text, 200, {'Content-Type': 'text/plain'}

    return redirect(url_for('admin.admin_instances'))


# ══════════════════════════════════════════════════════════════════════════════
# НАСТРОЙКИ СЕРВЕРА (домены, SMTP, SaaS)
# ══════════════════════════════════════════════════════════════════════════════




# ══════════════════════════════════════════════════════════════════════════════
# УПРАВЛЕНИЕ АДМИНИСТРАТОРАМИ
# ══════════════════════════════════════════════════════════════════════════════



@bp.route('/admin/users')
def admin_users():
    """Список администраторов."""
    if not session.get('admin_logged_in'): return redirect(url_for('admin.admin_login'))
    users = AdminUser.query.order_by(AdminUser.created_at.desc()).all()
    return render_template('admin_users.html', users=users)




@bp.route('/admin/users/create', methods=['GET', 'POST'])
def admin_user_create():
    """Создание нового администратора."""
    if not session.get('admin_logged_in'): return redirect(url_for('admin.admin_login'))
    if request.method == 'POST':
        if not _csrf_check():
            flash('CSRF ошибка', 'danger')
            return redirect(url_for('admin.admin_user_create'))
        username  = request.form.get('username', '').strip()
        email     = request.form.get('email', '').strip()
        full_name = request.form.get('full_name', '').strip()
        password  = request.form.get('password', '').strip()
        is_super  = request.form.get('is_superadmin') == '1'

        if not username or not email or not password:
            flash('Заполните все обязательные поля', 'danger')
        elif AdminUser.query.filter_by(username=username).first():
            flash(f'Пользователь {username} уже существует', 'danger')
        else:
            u = AdminUser(username=username, email=email, full_name=full_name,
                          is_superadmin=is_super)
            u.set_password(password)
            db.session.add(u)
            db.session.commit()
            flash(f'✅ Администратор {username} создан', 'success')
            return redirect(url_for('admin.admin_users'))
    return render_template('admin_user_form.html', user=None)




@bp.route('/admin/users/<int:uid>/edit', methods=['GET', 'POST'])
def admin_user_edit(uid):
    """Редактирование администратора."""
    if not session.get('admin_logged_in'): return redirect(url_for('admin.admin_login'))
    user = AdminUser.query.get_or_404(uid)
    if request.method == 'POST':
        if not _csrf_check():
            flash('CSRF ошибка', 'danger')
            return redirect(url_for('admin.admin_user_edit', uid=uid))
        user.email     = request.form.get('email', user.email).strip()
        user.full_name = request.form.get('full_name', '').strip()
        user.is_active = request.form.get('is_active') == '1'
        user.is_superadmin = request.form.get('is_superadmin') == '1'
        new_pwd = request.form.get('password', '').strip()
        if new_pwd:
            user.set_password(new_pwd)
        db.session.commit()
        flash(f'✅ Сохранено', 'success')
        return redirect(url_for('admin.admin_users'))
    return render_template('admin_user_form.html', user=user)




@bp.route('/admin/users/<int:uid>/toggle', methods=['POST'])
def admin_user_toggle(uid):
    """Активация/деактивация администратора."""
    if not session.get('admin_logged_in'): return redirect(url_for('admin.admin_login'))
    if not _csrf_check():
        return jsonify({'error': 'csrf'}), 400
    user = AdminUser.query.get_or_404(uid)
    user.is_active = not user.is_active
    db.session.commit()
    status = 'активирован' if user.is_active else 'деактивирован'
    flash(f'Пользователь {user.username} {status}', 'success')
    return redirect(url_for('admin.admin_users'))




@bp.route('/admin/users/<int:uid>/delete', methods=['POST'])
def admin_user_delete(uid):
    """Удаление администратора."""
    if not session.get('admin_logged_in'): return redirect(url_for('admin.admin_login'))
    if not _csrf_check():
        return jsonify({'error': 'csrf'}), 400
    user = AdminUser.query.get_or_404(uid)
    # Нельзя удалить себя
    if user.username == session.get('admin_username'):
        flash('Нельзя удалить собственную учётную запись', 'danger')
        return redirect(url_for('admin.admin_users'))
    # Нельзя удалить последнего администратора
    if AdminUser.query.count() <= 1:
        flash('Нельзя удалить последнего администратора', 'danger')
        return redirect(url_for('admin.admin_users'))
    db.session.delete(user)
    db.session.commit()
    flash(f'Пользователь {user.username} удалён', 'success')
    return redirect(url_for('admin.admin_users'))




@bp.route('/admin/profile', methods=['GET', 'POST'])
def admin_profile():
    """Редактирование профиля текущего администратора."""
    if not session.get('admin_logged_in'): return redirect(url_for('admin.admin_login'))
    username = session.get('admin_username', '')
    user = AdminUser.query.filter_by(username=username).first()
    if request.method == 'POST':
        if not _csrf_check():
            flash('CSRF ошибка', 'danger')
            return redirect(url_for('admin.admin_profile'))
        if user:
            user.full_name = request.form.get('full_name', '').strip()
            user.email     = request.form.get('email', user.email).strip()
            new_pwd = request.form.get('password', '').strip()
            if new_pwd:
                user.set_password(new_pwd)
            db.session.commit()
        else:
            flash('Редактирование суперадмина — измените ADMIN_PASSWORD в .env', 'info')
        flash('✅ Профиль сохранён', 'success')
        return redirect(url_for('admin.admin_profile'))
    return render_template('admin_profile.html', user=user,
                           username=username,
                           is_super=session.get('admin_is_super', False))





def _get_cabinet_password(reg):
    """Пароль не восстановим из хеша; legacy plaintext никогда не показываем."""
    return '—'


@bp.route('/admin/instances/<subdomain>/credentials')
@require_admin
def admin_instance_credentials(subdomain):
    """Возвращает логин/пароль инстанса из .env файла."""
    import os
    from models import Registration, ServerSetting
    base_domain = ServerSetting.get('base_domain', os.environ.get('BASE_DOMAIN', 'up-360.ru'))
    deploy_root = ServerSetting.get('deploy_root', os.environ.get('DEPLOY_ROOT', '/opt/schoolplan'))
    
    reg = Registration.query.filter_by(subdomain=subdomain).first()
    if not reg:
        return jsonify({'error': 'Инстанс не найден'}), 404
    
    env_path = os.path.join(deploy_root, subdomain, '.env')
    if not os.path.exists(env_path):
        return jsonify({'error': '.env файл не найден'}), 404
    
    env = {}
    for line in open(env_path):
        line = line.strip()
        if line and not line.startswith('#') and '=' in line:
            k, _, v = line.partition('=')
            env[k.strip()] = v.strip()
    
    # Пароль администратора инстанса отдаём только суперадмину; значение в журнал не пишем
    is_super = bool(session.get('admin_is_super'))
    if is_super:
        log.info(f"Просмотр пароля инстанса {subdomain}: {session.get('admin_username')} ({request.remote_addr})")
    else:
        log.warning(f"Отказано в просмотре пароля инстанса {subdomain}: {session.get('admin_username')} ({request.remote_addr})")
    resp = jsonify({
        'url':              f'https://{subdomain}.{base_domain}',
        'username':         env.get('ADMIN_USERNAME', 'admin'),
        'password':         env.get('ADMIN_PASSWORD', '—') if is_super else None,
        'cabinet_url':      f'https://{base_domain}/login',
        'cabinet_password': _get_cabinet_password(reg) if is_super else None,
        'admin_email':      reg.admin_email,
        'institution_type': reg.institution_type or 'spo',
    })
    resp.headers['Cache-Control'] = 'no-store'
    return resp


@bp.route('/admin/instances/<int:rid>/log')
@require_admin
def admin_instance_log(rid):
    """Возвращает лог деплоя для polling."""
    from models import Registration
    reg = Registration.query.get_or_404(rid)
    
    lines = (reg.deploy_log or '').strip().split('\n')
    html_lines = []
    icons = {
        '✅': ('check-circle-fill', '#22c55e', '#86efac'),
        '❌': ('x-circle-fill', '#ef4444', '#fca5a5'),
        '🚀': ('rocket-takeoff-fill', '#818cf8', '#c7d2fe'),
        '🐍': ('cpu', '#fbbf24', '#fde68a'),
        '🔑': ('key-fill', '#f472b6', '#fbcfe8'),
        '🗄': ('database-fill', '#60a5fa', '#bfdbfe'),
        '🔧': ('gear-fill', '#34d399', '#a7f3d0'),
        '🌐': ('globe', '#67e8f9', '#cffafe'),
        '📌': ('pin-fill', '#fb923c', '#fed7aa'),
        '📂': ('folder-fill', '#fbbf24', '#fde68a'),
        '⚙': ('sliders', '#a78bfa', '#ddd6fe'),
    }
    emojis = '✅❌🚀🐍🔑🗄🔧🌐📌📂⚙'
    
    for line in lines:
        if not line.strip(): continue
        icon, ic, tc = 'chevron-right', '#475569', '#94a3b8'
        for emoji, (i, c, t) in icons.items():
            if emoji in line:
                icon, ic, tc = i, c, t
                break
        clean = line
        for e in emojis + '️':
            clean = clean.replace(e, '')
        clean = clean.strip()
        html_lines.append(
            f'<div style="display:flex;align-items:flex-start;gap:8px;padding:2px 0;font-size:.75rem;font-family:monospace;line-height:1.6">'
            f'<i class="bi bi-{icon}" style="color:{ic};flex-shrink:0;margin-top:2px"></i>'
            f'<span style="color:{tc}">{escape(clean)}</span></div>'
        )
    
    return jsonify({
        'html': '\n'.join(html_lines) if html_lines else '<span style="color:#475569">Лог пуст</span>',
        'status': reg.status,
    })


@bp.route('/admin/instances/<int:rid>/send-credentials', methods=['POST'])
def admin_instance_send_credentials(rid):
    """Отправляет данные для входа клиенту на email."""
    if not session.get('admin_logged_in'): return redirect(url_for('admin.admin_login'))
    if not session.get('admin_logged_in'):
        return jsonify({'ok': False, 'error': 'Unauthorized'}), 401
    from models import Registration
    reg = Registration.query.get_or_404(rid)
    
    # Отправляем данные для всех типов планов

    try:
        base_domain = ServerSetting.get('base_domain',
                      os.environ.get('BASE_DOMAIN', 'example.ru'))
        
        # Ищем ClientAccount по email
        client = ClientAccount.query.filter_by(email=reg.admin_email).first()
        
        # Генерируем новый пароль
        new_pass = secrets.token_urlsafe(10)
        if client:
            client.set_password(new_pass)
            db.session.commit()
        else:
            client = _create_client_account(reg.admin_email, reg.admin_name, new_pass)

        _lic = License.query.get(reg.license_id) if reg.license_id else None
        if reg.plan in ('self_hosted', 'license_only') and not _lic:
            from utils import _selfhosted_license
            _lic = _selfhosted_license(reg)
        from utils import _credentials_email
        subject, body, html_body = _credentials_email(reg, new_pass, _lic.key if _lic else '')
        _send_email(reg.admin_email, subject, body, html_body)
        log.info(f'Credentials sent to {reg.admin_email} for {reg.subdomain}')
        return jsonify({'ok': True, 'email': reg.admin_email})
    except Exception as e:
        log.error(f'send-credentials error: {e}')
        return jsonify({'ok': False, 'error': str(e)}), 500



@bp.route('/admin/settings', methods=['GET', 'POST'])
@require_admin
def admin_settings():
    """Настройки: домены, SMTP, SaaS."""
    import smtplib

    msg_ok  = None
    msg_err = None

    if request.method == 'POST':
        action = request.form.get('action', 'save')
        if action == 'save_operator':
            val = request.form.get('operator_email', '').strip()
            s = ServerSetting.query.filter_by(key='operator_email').first()
            if s:
                s.value = val
            else:
                db.session.add(ServerSetting(key='operator_email', value=val, category='notifications'))
            db.session.commit()
            flash('✅ Email оператора сохранён', 'success')
            return redirect(url_for('admin.admin_settings'))
        if action == 'save_backup_destinations':
            keys = [
                'backup_sftp_enabled', 'backup_sftp_host', 'backup_sftp_port',
                'backup_sftp_user', 'backup_sftp_password', 'backup_sftp_path',
                'backup_yadisk_enabled', 'backup_yadisk_user', 'backup_yadisk_password', 'backup_yadisk_path',
                'backup_mailcloud_enabled', 'backup_mailcloud_user',
                'backup_mailcloud_password', 'backup_mailcloud_path',
            ]
            for key in keys:
                val = request.form.get(key, '')
                # Чекбоксы — если не пришли значит false
                if key.endswith('_enabled'):
                    val = 'true' if request.form.get(key) == 'true' else 'false'
                s = ServerSetting.query.filter_by(key=key).first()
                if s:
                    s.value = val
                else:
                    db.session.add(ServerSetting(key=key, value=val, category='backup'))
            db.session.commit()
            flash('✅ Настройки бэкапов сохранены', 'success')
            return redirect(url_for('admin.admin_settings'))
        action = request.form.get('action', 'save')

        if action == 'test_smtp':
            # Тест SMTP
            try:
                host = request.form.get('smtp_server', '').strip()
                port = int(request.form.get('smtp_port', 587))
                user = request.form.get('smtp_user', '').strip()
                pwd  = request.form.get('smtp_pass', '').strip()
                to   = request.form.get('smtp_test_to', user).strip()

                # Создаём письмо ДО подключения
                from email.mime.multipart import MIMEMultipart
                from email.mime.text import MIMEText as _MIMEText
                test_msg = MIMEMultipart()
                test_msg['From']    = user
                test_msg['To']      = to
                test_msg['Subject'] = 'Тест — Учебный План 360° License Server'
                test_msg.attach(_MIMEText('SMTP настроен корректно!', 'plain', 'utf-8'))

                if port == 465:
                    import ssl as _ssl
                    ctx = _ssl.create_default_context()
                    with smtplib.SMTP_SSL(host, port, timeout=15, context=ctx) as srv:
                        srv.login(user, pwd)
                        srv.send_message(test_msg)
                else:
                    with smtplib.SMTP(host, port, timeout=15) as srv:
                        srv.ehlo()
                        srv.starttls()
                        srv.ehlo()
                        srv.login(user, pwd)
                        srv.send_message(test_msg)
                msg_ok = f'✅ Письмо успешно отправлено на {to}'
            except Exception as e:
                msg_err = f'❌ Ошибка SMTP: {e}'

        else:
            # Сохранение настроек
            fields = {
                # Домены
                'base_domain':          'domain',
                'server_ip':            'domain',
                'license_server_url':   'domain',
                # SMTP
                'smtp_server':          'smtp',
                'smtp_port':            'smtp',
                'smtp_user':            'smtp',
                'smtp_pass':            'smtp',
                'smtp_from':            'smtp',
                'smtp_user_support':    'smtp',
                'smtp_pass_support':    'smtp',
                'smtp_from_support':    'smtp',
                'smtp_from_name':       'smtp',
                # SaaS
                'app_source_dir':       'saas',
                'deploy_root':          'saas',
                'deploy_port_start':    'saas',
                'deploy_port_end':      'saas',
                'deploy_workers':       'saas',
            }
            for key, cat in fields.items():
                val = request.form.get(key, '').strip()
                if val:
                    ServerSetting.set(key, val, cat)
                    # Синхронизируем с os.environ для деплоя
                    import os
                    os.environ[key.upper()] = val

            msg_ok = '✅ Настройки сохранены'

    # Читаем текущие значения
    def gs(k, env_key=None, default=''):
        """Читаем из БД, fallback на env."""
        import os
        db_val = ServerSetting.get(k)
        if db_val:
            return db_val
        if env_key:
            return os.environ.get(env_key, default)
        return os.environ.get(k.upper(), default)

    settings = {
        'base_domain':       gs('base_domain',       'BASE_DOMAIN',        'example.ru'),
        'server_ip':         gs('server_ip',         'SERVER_IP',          ''),
        'license_server_url':gs('license_server_url','LICENSE_SERVER_URL', ''),
        'smtp_server':       gs('smtp_server',       'SMTP_SERVER',        ''),
        'smtp_port':         gs('smtp_port',         'SMTP_PORT',          '587'),
        'smtp_user':         gs('smtp_user',         'SMTP_USER',          ''),
        'smtp_pass':         gs('smtp_pass',         'SMTP_PASS',          ''),
        'smtp_from':         gs('smtp_from',         'SMTP_FROM',          ''),
        'smtp_user_support': gs('smtp_user_support', 'SMTP_USER_SUPPORT',  ''),
        'smtp_pass_support': gs('smtp_pass_support', 'SMTP_PASS_SUPPORT',  ''),
        'smtp_from_support': gs('smtp_from_support', 'SMTP_FROM_SUPPORT',  f"support@{gs('base_domain','BASE_DOMAIN','up-360.ru')}"),
        'smtp_from_name':    gs('smtp_from_name',    'SMTP_FROM_NAME',     'Учебный План 360°'),
        'app_source_dir':    gs('app_source_dir',    'APP_SOURCE_DIR',     '/opt/school_app_src'),
        'deploy_root':       gs('deploy_root',       'DEPLOY_ROOT',        '/opt/schoolplan'),
        'deploy_port_start': gs('deploy_port_start', 'DEPLOY_PORT_START',  '5100'),
        'deploy_port_end':   gs('deploy_port_end',   'DEPLOY_PORT_END',    '5200'),
        'deploy_workers':    gs('deploy_workers',    'DEPLOY_WORKERS',     '2'),
        'operator_email':    gs('operator_email',    'OPERATOR_EMAIL',    ''),
        # Внешние хранилища бэкапов
        'backup_sftp_enabled':       gs('backup_sftp_enabled',       'BACKUP_SFTP_ENABLED',       'false'),
        'backup_sftp_host':          gs('backup_sftp_host',          'BACKUP_SFTP_HOST',          ''),
        'backup_sftp_port':          gs('backup_sftp_port',          'BACKUP_SFTP_PORT',          '22'),
        'backup_sftp_user':          gs('backup_sftp_user',          'BACKUP_SFTP_USER',          ''),
        'backup_sftp_password':      gs('backup_sftp_password',      'BACKUP_SFTP_PASSWORD',      ''),
        'backup_sftp_path':          gs('backup_sftp_path',          'BACKUP_SFTP_PATH',          '/backups/'),
        'backup_yadisk_enabled':     gs('backup_yadisk_enabled',     'BACKUP_YADISK_ENABLED',     'false'),
        'backup_yadisk_user':        gs('backup_yadisk_user',        'BACKUP_YADISK_USER',        ''),
        'backup_yadisk_password':    gs('backup_yadisk_password',    'BACKUP_YADISK_PASSWORD',    ''),
        'backup_yadisk_path':        gs('backup_yadisk_path',        'BACKUP_YADISK_PATH',        '/Backups/'),
        'backup_mailcloud_enabled':  gs('backup_mailcloud_enabled',  'BACKUP_MAILCLOUD_ENABLED',  'false'),
        'backup_mailcloud_user':     gs('backup_mailcloud_user',     'BACKUP_MAILCLOUD_USER',     ''),
        'backup_mailcloud_password': gs('backup_mailcloud_password', 'BACKUP_MAILCLOUD_PASSWORD', ''),
        'backup_mailcloud_path':     gs('backup_mailcloud_path',     'BACKUP_MAILCLOUD_PATH',     '/Backups/'),
    }

    return render_template('admin_settings.html',
                           s=settings,
                           msg_ok=msg_ok,
                           msg_err=msg_err)


# ══════════════════════════════════════════════════════════════════════════════
# ЛИЧНЫЙ КАБИНЕТ КЛИЕНТА
# ══════════════════════════════════════════════════════════════════════════════



@bp.route('/admin/backups')
@require_admin
def admin_backups():
    """Страница управления бэкапами."""
    import glob

    # Список существующих бэкапов
    backup_files = []
    for f in sorted(glob.glob(os.path.join(BACKUP_DIR, '*.tar.gz')), reverse=True):
        stat = os.stat(f)
        _bname = os.path.basename(f)
        backup_files.append({
            'name':     _bname,
            'size':     f'{stat.st_size / 1024 / 1024:.1f} МБ',
            'size_b':   stat.st_size,
            'is_ls':    _bname.startswith('license_server'),
            'created':  datetime.fromtimestamp(stat.st_mtime).strftime('%d.%m.%Y %H:%M'),
            'mtime':    stat.st_mtime,
        })

    # Инстансы для бэкапа
    deploy_root = ServerSetting.get('deploy_root',
                  os.environ.get('DEPLOY_ROOT', '/opt/schoolplan'))
    instances = Registration.query.filter_by(status='active').all()

    # Настройки внешних хранилищ
    def gs(k, d=''):
        return ServerSetting.get(k, d)
    s = {
        'backup_sftp_enabled':      gs('backup_sftp_enabled', 'false'),
        'backup_sftp_host':         gs('backup_sftp_host'),
        'backup_sftp_user':         gs('backup_sftp_user'),
        'backup_sftp_path':         gs('backup_sftp_path', '/backups/'),
        'backup_yadisk_enabled':    gs('backup_yadisk_enabled', 'false'),
        'backup_yadisk_path':       gs('backup_yadisk_path', '/Backups/'),
        'backup_mailcloud_enabled': gs('backup_mailcloud_enabled', 'false'),
        'backup_mailcloud_user':    gs('backup_mailcloud_user'),
        'backup_mailcloud_path':    gs('backup_mailcloud_path', '/Backups/'),
        'auto_backup_enabled':      gs('auto_backup_enabled', 'false'),
        'auto_backup_time':         gs('auto_backup_time', '02:00'),
        'auto_backup_days':         gs('auto_backup_days', '1,2,3,4,5,6,7'),
        'auto_backup_retention':    gs('auto_backup_retention', '14'),
    }
    return render_template('admin_backups.html',
                           backup_files=backup_files,
                           instances=instances,
                           backup_dir=BACKUP_DIR,
                           deploy_root=deploy_root,
                           s=s)




@bp.route('/admin/backups/create', methods=['POST'])
@require_admin
def admin_backup_create():
    """Создать бэкап."""
    import threading
    target   = request.form.get('target', 'license_server')
    instance = request.form.get('instance', '')

    _app = current_app._get_current_object()
    def _do_backup():
        with _app.app_context():
            try:
                ts   = datetime.now().strftime('%Y%m%d_%H%M%S')
                if target == 'license_server':
                    _backup_license_server(ts)
                elif target == 'instance' and instance:
                    _backup_instance(instance, ts)
                elif target == 'all':
                    _backup_license_server(ts)
                    regs = Registration.query.filter_by(status='active').all()
                    for reg in regs:
                        _backup_instance(reg.subdomain, ts)
                log.info(f'Backup completed: {target} {instance}')
            except Exception as e:
                log.error(f'Backup failed: {e}', exc_info=True)

    threading.Thread(target=_do_backup, daemon=True).start()
    flash(f'✅ Бэкап запущен в фоне', 'success')
    return redirect(url_for('admin.admin_backups'))




@bp.route('/admin/backups/download/<path:filename>')
@require_admin
def admin_backup_download(filename):
    """Скачать бэкап."""
    import flask
    safe = os.path.basename(filename)
    fp   = os.path.join(BACKUP_DIR, safe)
    if not os.path.exists(fp):
        flash('Файл не найден', 'danger')
        return redirect(url_for('admin.admin_backups'))
    return flask.send_file(fp, as_attachment=True, download_name=safe)




@bp.route('/admin/backups/delete/<path:filename>', methods=['POST'])
@require_admin
def admin_backup_delete(filename):
    """Удалить бэкап."""
    safe = os.path.basename(filename)
    fp   = os.path.join(BACKUP_DIR, safe)
    try:
        os.unlink(fp)
        flash(f'✅ {safe} удалён', 'success')
    except Exception as e:
        flash(f'❌ Ошибка: {e}', 'danger')
    return redirect(url_for('admin.admin_backups'))




@bp.route('/admin/backups/restore', methods=['POST'])
@require_admin
def admin_backup_restore():
    """Восстановление из бэкапа — инструкции."""
    filename = request.form.get('filename', '')
    flash(f'ℹ️ Для восстановления: скачайте {filename} и следуйте инструкции в README', 'info')
    return redirect(url_for('admin.admin_backups'))


# ── Функции бэкапа ────────────────────────────────────────────────────────────

def _backup_instance(subdomain: str, ts: str) -> str:
    """Бэкап инстанса SchoolPlan: instance/ + .env."""
    import tarfile
    from utils import _private_tar, _tar_add_file, _tar_add_sqlite

    deploy_root = ServerSetting.get('deploy_root',
                  os.environ.get('DEPLOY_ROOT', '/opt/schoolplan'))
    inst_dir = os.path.join(deploy_root, subdomain)

    if not os.path.exists(inst_dir):
        raise FileNotFoundError(f'Instance dir not found: {inst_dir}')

    name     = f'instance_{subdomain}_{ts}.tar.gz'
    out_path = os.path.join(BACKUP_DIR, name)

    EXCLUDE = {'venv', '__pycache__', '.git',
               'backups'}  # homework_bk_3734: uploads — ниже, только работы студентов  # uploads могут быть большими

    with _private_tar(out_path, 0o640) as tar:
        # .env
        env_file = os.path.join(inst_dir, '.env')
        if os.path.exists(env_file):
            tar.add(env_file, arcname=f'{subdomain}/.env')
        # instance/ (БД, логи)
        inst_data = os.path.join(inst_dir, 'instance')
        if os.path.exists(inst_data):
            for root_dir, dirs, files in os.walk(inst_data):
                # homework_bk_3734: из uploads в копию идут только работы студентов (instance/uploads/homework)
                _hw_rd = os.path.relpath(root_dir, inst_data).replace(os.sep, '/')
                if 'uploads' in dirs and _hw_rd != 'instance':
                    dirs.remove('uploads')
                if _hw_rd == 'instance/uploads':
                    files[:] = []
                    dirs[:] = [d for d in dirs if d == 'homework']
                    if dirs:
                        _hw_sz = sum(os.path.getsize(os.path.join(_r, _f)) for _r, _d, _fs in os.walk(os.path.join(root_dir, 'homework')) for _f in _fs)
                        if _hw_sz > 3 * 1024 ** 3:
                            dirs[:] = []
                            log.warning(f'Копия {inst_data}: работы студентов {_hw_sz // 1024 ** 2} МБ — больше 3 ГБ, не включены')
                dirs[:] = [d for d in dirs if d not in EXCLUDE]
                for f in files:
                    fp = os.path.join(root_dir, f)
                    rel = os.path.relpath(fp, inst_dir)
                    if rel in ('instance/school.db-wal', 'instance/school.db-shm', 'instance/school.db-journal'):
                        continue                                        # wal_fix_3729: они уже в снимке
                    if rel == 'instance/school.db':
                        _tar_add_sqlite(tar, fp, f'{subdomain}/{rel}')  # консистентный снимок, и в режиме WAL
                        continue
                    _tar_add_file(tar, fp, f'{subdomain}/{rel}')

    size = os.path.getsize(out_path) / 1024 / 1024
    log.info(f'Instance backup: {name} ({size:.1f} MB)')
    return out_path





@bp.route('/admin/backups/cleanup', methods=['POST'])
@require_admin
def admin_backups_cleanup():
    """Удалить старые бэкапы по количеству дней и лимиту на инстанс."""
    from datetime import datetime, timedelta
    days             = int(request.form.get('days', 30))
    max_per_instance = int(request.form.get('max_per_instance', 10))
    backup_dir       = ServerSetting.get('backup_dir',
                       os.environ.get('BACKUP_DIR',
                       os.path.join(os.path.dirname(os.path.abspath(__file__)), 'backups')))

    cutoff   = datetime.now() - timedelta(days=days)
    deleted  = 0
    errors   = 0

    # Группируем по инстансу
    from collections import defaultdict
    by_instance = defaultdict(list)

    for fname in os.listdir(backup_dir):
        if not fname.endswith('.tar.gz'):
            continue
        fpath = os.path.join(backup_dir, fname)
        mtime = datetime.fromtimestamp(os.path.getmtime(fpath))
        by_instance[fname.split('_')[1] if '_' in fname else 'ls'].append(
            (mtime, fpath, fname)
        )

    for instance, files in by_instance.items():
        # Сортируем по дате — новые первые
        files.sort(key=lambda x: x[0], reverse=True)
        for idx, (mtime, fpath, fname) in enumerate(files):
            remove = False
            if mtime < cutoff:
                remove = True
            if idx >= max_per_instance:
                remove = True
            if remove:
                try:
                    os.unlink(fpath)
                    deleted += 1
                    log.info(f'Backup cleanup: deleted {fname}')
                except Exception as e:
                    errors += 1
                    log.error(f'Backup cleanup error {fname}: {e}')

    if errors:
        flash(f'Удалено {deleted} бэкапов, ошибок: {errors}', 'warning')
    else:
        flash(f'✅ Удалено {deleted} старых бэкапов', 'success')
    return redirect(url_for('admin.admin_backups'))



@bp.route('/admin/backups/create-full', methods=['GET'])
@require_admin
def admin_backup_create_full():
    """Создать полный бэкап для миграции и скачать."""
    import threading, time
    ts = datetime.now().strftime('%Y%m%d_%H%M%S')
    _app = current_app._get_current_object()
    result = {'path': None, 'done': False}
    def _do():
        with _app.app_context():
            from utils import _backup_license_server
            result['path'] = _backup_license_server(ts)
            result['done'] = True
    t = threading.Thread(target=_do, daemon=True)
    t.start()
    t.join(timeout=60)
    if result['done'] and result['path'] and os.path.exists(result['path']):
        import flask
        fname = os.path.basename(result['path'])
        return flask.send_file(result['path'], as_attachment=True, download_name=fname)
    flash('✅ Бэкап создаётся в фоне — обновите страницу через 30 сек', 'info')
    return redirect(url_for('admin.admin_backups'))


@bp.route('/admin/backups/migration-script')
@require_admin
def admin_migration_script():
    """Скачать bash-скрипт для восстановления на новом сервере."""
    import flask
    script_path = os.path.join(_BASE_DIR, 'scripts', 'restore.sh')
    if os.path.exists(script_path):
        return flask.send_file(script_path, as_attachment=True,
                               download_name='restore.sh',
                               mimetype='text/plain')
    # Если скрипта нет — генерируем на лету
    base_domain = ServerSetting.get('base_domain',
                  os.environ.get('BASE_DOMAIN', 'up-360.ru'))
    script = f"""#!/bin/bash
# Восстановление License Server — {base_domain}
# Использование: bash restore.sh /path/to/license_server_*.tar.gz
set -e
BACKUP=$1
if [ -z "$BACKUP" ]; then echo "Укажи путь к бэкапу"; exit 1; fi
apt-get install -y python3 python3-venv nginx redis-server sqlite3 rsync -q
TMP=/tmp/ls_restore && rm -rf $TMP && mkdir -p $TMP
tar -xf $BACKUP -C $TMP
useradd -r -s /bin/false licserver 2>/dev/null || true
mkdir -p {_BASE_DIR}
rsync -a $TMP/license_server/ {_BASE_DIR}/
python3 -m venv {_BASE_DIR}/.venv
{_BASE_DIR}/.venv/bin/pip install -r $TMP/ls_requirements.txt -q
mkdir -p /opt/school_app_src
rsync -a $TMP/school_app_src/ /opt/school_app_src/
cp $TMP/systemd/*.service /etc/systemd/system/ 2>/dev/null || true
cp $TMP/nginx_configs/* /etc/nginx/sites-enabled/ 2>/dev/null || true
for sub in $TMP/instances/*/; do
    name=$(basename $sub)
    mkdir -p /opt/schoolplan/$name/instance
    [ -f $sub/school.db ] && cp $sub/school.db /opt/schoolplan/$name/instance/
    [ -f $sub/.env ] && cp $sub/.env /opt/schoolplan/$name/
done
systemctl daemon-reload && nginx -t && systemctl reload nginx
systemctl enable license-server && systemctl start license-server
echo "✅ Готово! Обновите DNS и получите SSL сертификат."
rm -rf $TMP
"""
    response = flask.make_response(script)
    response.headers['Content-Type'] = 'text/plain'
    response.headers['Content-Disposition'] = 'attachment; filename=restore.sh'
    return response

@bp.route('/admin/updates/instances')
@require_admin
def admin_update_instances():
    regs = Registration.query.filter_by(status='active').order_by(
        Registration.created_at.desc()).all()
    deploy_root = ServerSetting.get('deploy_root',
                  os.environ.get('DEPLOY_ROOT', '/opt/schoolplan'))
    instances = []
    for reg in regs:
        inst_dir = os.path.join(deploy_root, reg.subdomain)
        current_version = '0.0.0'
        try:
            for line in open(os.path.join(inst_dir, 'version.py')):
                if line.startswith('VERSION'):
                    current_version = line.split('=')[1].strip().strip("\"' ")
                    break
        except Exception:
            log.debug("suppressed exception", exc_info=True)
        job = _update_jobs.get(reg.subdomain, {})
        instances.append({
            'reg':             reg,
            'current_version': current_version,
            'job_status':      job.get('status', 'idle'),
            'job_log':         job.get('log', []),
        })
    try:
        import json as _j
        latest_release = _j.load(open(os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'release.json')))
    except Exception:
        latest_release = {}
    return render_template('admin_update_instances.html',
                           instances=instances,
                           latest_release=latest_release,
                           auto_enabled=ServerSetting.get('auto_update_enabled','false')=='true',
                           auto_plans=ServerSetting.get('auto_update_plans','cloud').split(','),
                           auto_time=ServerSetting.get('auto_update_time','03:00'))




@bp.route('/admin/updates/instances/settings', methods=['POST'])
@require_admin
def admin_update_instances_settings():
    ServerSetting.set('auto_update_enabled',
                      'true' if request.form.get('auto_enabled')=='on' else 'false', 'updates')
    ServerSetting.set('auto_update_plans', ','.join(request.form.getlist('plans')), 'updates')
    ServerSetting.set('auto_update_time',  request.form.get('auto_time','03:00'), 'updates')
    flash('Настройки автообновления сохранены', 'success')
    return redirect(url_for('admin.admin_update_instances'))


@bp.route('/admin/backups/settings', methods=['POST'])
@require_admin
def admin_backup_settings_save():
    """Сохранение настроек автоматических бэкапов."""
    if not _csrf_check():
        flash('CSRF ошибка', 'danger')
        return redirect(url_for('admin.admin_backups'))
    ServerSetting.set('auto_backup_enabled',
                      request.form.get('auto_backup_enabled', 'false'), 'backups')
    ServerSetting.set('auto_backup_time',
                      request.form.get('auto_backup_time', '02:00'), 'backups')
    days = ','.join(request.form.getlist('auto_backup_days')) or '1,2,3,4,5,6,7'
    ServerSetting.set('auto_backup_days', days, 'backups')
    ServerSetting.set('auto_backup_retention',
                      request.form.get('auto_backup_retention', '14'), 'backups')
    flash('✅ Расписание автобэкапов сохранено', 'success')
    return redirect(url_for('admin.admin_backups'))




@bp.route('/admin/updates/instances/run', methods=['POST'])
@require_admin
def admin_update_instances_run():
    import threading
    target = request.form.get('target', 'all')
    if target == 'all':
        # Обновляем только cloud-инстансы — у self_hosted и license_only нет папки
        regs = Registration.query.filter_by(status='active', plan='cloud').all()
    else:
        reg = Registration.query.filter_by(subdomain=target).first()
        regs = [reg] if reg else []
    _flask_app = current_app._get_current_object()
    for reg in regs:
        threading.Thread(target=_update_instance,
                         args=(reg.subdomain, False, _flask_app), daemon=True).start()
    flash(f'Обновление запущено для {len(regs)} инстансов', 'success')
    return redirect(url_for('admin.admin_update_instances'))




@bp.route('/admin/updates/instances/status')
@require_admin
def admin_update_instances_status():
    return jsonify({sub: {'status': j.get('status'), 'log': j.get('log', [])[-20:]}
                    for sub, j in _update_jobs.items()})


def _update_instance(subdomain: str, force: bool = False, flask_app=None):
    import tarfile, time as _t, json as _j, urllib.request as _ul, subprocess
    # Не запускать если уже идёт обновление
    existing = _update_jobs.get(subdomain, {})
    if existing.get('status') == 'running':
        log.info(f'Update already running for {subdomain} — skip')
        return

    job = {'status': 'running', 'log': [], 'started_at': datetime.now().isoformat()}
    _update_jobs[subdomain] = job
    def lg(m):
        job['log'].append(m)
        log.info(f'[upd:{subdomain}] {m}')
    try:
        with (flask_app or current_app._get_current_object()).app_context():
            deploy_root = ServerSetting.get('deploy_root',
                          os.environ.get('DEPLOY_ROOT', '/opt/schoolplan'))
            inst_dir = os.path.join(deploy_root, subdomain)
            if not os.path.exists(inst_dir):
                reg_obj = Registration.query.filter_by(subdomain=subdomain).first()
                if reg_obj and reg_obj.plan != 'cloud':
                    lg(f'Пропуск: план {reg_obj.plan} не требует обновления')
                    job['status'] = 'skipped'
                    return
                raise FileNotFoundError(f'Dir not found: {inst_dir}')
            rel = _j.load(open(os.path.join(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'release.json')))
            latest  = rel.get('version', '')
            dl_file = rel.get('file', f'school_app_v{latest}.tar.gz')
            lg(f'Latest: {latest}')
            current = '0.0.0'
            try:
                for line in open(os.path.join(inst_dir, 'version.py')):
                    if line.startswith('VERSION'):
                        current = line.split('=')[1].strip().strip("\"' ")
                        break
            except Exception:
                log.debug("suppressed exception", exc_info=True)
            lg(f'Current: {current}')
            if current == latest and not force:
                lg(f'Already up to date: {latest}')
                job['status'] = 'skipped'
                return
            if force and current == latest:
                lg(f'Force reinstall: {latest}')
            ts = datetime.now().strftime('%Y%m%d_%H%M%S')
            _backup_instance(subdomain, ts)
            lg('Backup done')
            port   = int(os.environ.get('PORT', 5001))
            dl_url = f'http://127.0.0.1:{port}/releases/{dl_file}'
            tmp    = f'/tmp/upd_{subdomain}_{ts}.tar.gz'
            _ul.urlretrieve(dl_url, tmp)
            lg(f'Downloaded: {os.path.getsize(tmp)//1024} KB')
            with tarfile.open(tmp, 'r:gz') as tar:
                names = [m.name for m in tar.getmembers() if m.isfile()]
            app_py = next((n for n in names if n.endswith('/app.py')), '')
            prefix = app_py[:-len('app.py')] if app_py else ''
            SKIP = {'.env', 'instance', 'venv', '__pycache__'}
            cnt = 0
            with tarfile.open(tmp, 'r:gz') as tar:
                for member in _safe_tar_members(tar):
                    n = member.name
                    if prefix and n.startswith(prefix):
                        n = n[len(prefix):]
                    n = n.lstrip('./')
                    if not n or n.split('/')[0] in SKIP:
                        continue
                    member.name = n
                    try:
                        try:
                            tar.extract(member, inst_dir, filter='data')
                        except TypeError:  # элемент уже прошёл _safe_tar_members
                            tar.extract(member, inst_dir)
                        cnt += 1
                    except Exception:
                        log.debug("suppressed exception", exc_info=True)
            os.unlink(tmp)
            lg(f'Extracted: {cnt} files')
            pip = os.path.join(inst_dir, 'venv', 'bin', 'pip')
            req = os.path.join(inst_dir, 'requirements.txt')
            if os.path.exists(pip) and os.path.exists(req):
                subprocess.run([pip, 'install', '-r', req, '-q', '--no-cache-dir'],
                               capture_output=True, timeout=300)
                lg('Dependencies updated')
            py  = os.path.join(inst_dir, 'venv', 'bin', 'python')
            env = os.path.join(inst_dir, '.env')
            mig = (
                "import sys,os,glob\n"
                f"sys.path.insert(0,{repr(inst_dir)})\n"
                f"[os.environ.__setitem__(k.strip(),v.strip()) for line in open({repr(env)}) "
                "if line.strip() and not line.startswith('#') and '=' in line "
                "for k,_,v in [line.strip().partition('=')]]\n"
                "from app import create_app;from extensions import db\n"
                "a=create_app();ctx=a.app_context();ctx.push();db.create_all()\n"
                # Запускаем файлы из migrations/ по порядку
                f"mig_dir=os.path.join({repr(inst_dir)},'migrations')\n"
                "for f in sorted(glob.glob(os.path.join(mig_dir,'*.py'))):\n"
                "    try:\n"
                "        exec(open(f).read())\n"
                "    except Exception as e:\n"
                "        print(f'skip {f}: {e}')\n"
                "print('OK')\n"
            )
            # upd_fix_3726: служба инстанса держит базу — останавливаем её на время миграций
            _svc0 = f'schoolplan-{subdomain}'
            try:
                subprocess.run(['systemctl', 'stop', _svc0], timeout=60)
            except Exception:
                log.debug("suppressed exception", exc_info=True)
            _idir = os.path.join(inst_dir, 'instance')
            try:
                _own = os.stat(_idir)
            except Exception:
                _own = None
            try:
                r = subprocess.run([py,'-c',mig], capture_output=True, text=True, timeout=300)
            except subprocess.TimeoutExpired:
                r = subprocess.CompletedProcess([py], 1, '', 'timeout 300 s')
            if _own is not None:
                try:
                    subprocess.run(['chown', '-R', f'{_own.st_uid}:{_own.st_gid}', _idir], timeout=60)
                except Exception:
                    log.debug("suppressed exception", exc_info=True)
            lg('Migrations: ' + ('OK' if 'OK' in r.stdout else r.stderr[:80]))
            svc = f'schoolplan-{subdomain}'
            try:
                subprocess.run(['systemctl','restart',svc], check=True, timeout=60)
                _t.sleep(2)
                r2 = subprocess.run(['systemctl','is-active',svc],
                                    capture_output=True, text=True, timeout=30)
                lg(f'Service {svc}: {r2.stdout.strip()}')
            except Exception as e:
                lg(f'Restart warning: {e}')
            lg(f'Done: {current} -> {latest}')
            job['status'] = 'done'
            try:
                with current_app._get_current_object().app_context():
                    reg2 = Registration.query.filter_by(subdomain=subdomain).first()
                    changelog = rel.get('changelog') or rel.get('release_notes') or ''
                    notify_update_done(subdomain, reg2.org_name if reg2 else subdomain,
                                       current, latest, changelog=changelog)
            except Exception:
                log.debug("suppressed exception", exc_info=True)
    except Exception as e:
        lg(f'ERROR: {e}')
        job['status'] = 'error'
        log.error(f'_update_instance {subdomain}: {e}', exc_info=True)
        try:
            with current_app._get_current_object().app_context():
                reg2 = Registration.query.filter_by(subdomain=subdomain).first()
                notify_update_failed(subdomain,
                                     reg2.org_name if reg2 else subdomain, str(e))
        except Exception:
            log.debug("suppressed exception", exc_info=True)


def _send_email(to: str, subject: str, body: str, html: str = None, from_email: str = None, auth_user: str = None, auth_pass: str = None):
    """Универсальная отправка email."""
    import smtplib
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText

    smtp_server = ServerSetting.get('smtp_server', os.environ.get('SMTP_SERVER', ''))
    if not smtp_server:
        log.warning(f'SMTP не настроен, письмо не отправлено: {subject}')
        return False
    try:
        smtp_port = int(ServerSetting.get('smtp_port', os.environ.get('SMTP_PORT', '587')))
        smtp_user = auth_user or ServerSetting.get('smtp_user', os.environ.get('SMTP_USER', ''))
        smtp_pass = auth_pass or ServerSetting.get('smtp_pass', os.environ.get('SMTP_PASS', ''))
        smtp_from = from_email or ServerSetting.get('smtp_from', smtp_user)

        msg = MIMEMultipart('alternative')
        from email.utils import formataddr
        from email.header import Header
        _fn = ServerSetting.get('smtp_from_name', '') or 'Учебный План 360°'
        msg['From']    = formataddr((str(Header(_fn, 'utf-8')), smtp_from))
        _rt = ServerSetting.get('smtp_from_support', '')
        if _rt:
            msg['Reply-To'] = _rt                     # ответ клиента уходит в поддержку, а не на noreply
        msg['To']      = to
        msg['Subject'] = subject
        msg.attach(MIMEText(body, 'plain', 'utf-8'))
        if html:
            msg.attach(MIMEText(html, 'html', 'utf-8'))

        if smtp_port == 465:
            import ssl as _ssl
            with smtplib.SMTP_SSL(smtp_server, smtp_port,
                                  timeout=15, context=_ssl.create_default_context()) as srv:
                srv.login(smtp_user, smtp_pass)
                srv.send_message(msg)
        else:
            with smtplib.SMTP(smtp_server, smtp_port, timeout=15) as srv:
                srv.ehlo(); srv.starttls(); srv.ehlo()
                srv.login(smtp_user, smtp_pass)
                srv.send_message(msg)
        log.info(f'Email sent: {subject} → {to}')
        return True
    except Exception as e:
        log.error(f'Email error ({subject}): {e}')
        return False


def _send_telegram(text: str):
    """Отправка сообщения в Telegram-бот."""
    import urllib.request as _ul, json as _j
    token   = ServerSetting.get('telegram_bot_token', os.environ.get('TELEGRAM_BOT_TOKEN', ''))
    chat_id = ServerSetting.get('telegram_chat_id',   os.environ.get('TELEGRAM_CHAT_ID', ''))
    if not token or not chat_id:
        return False
    try:
        payload = _j.dumps({'chat_id': chat_id, 'text': text,
                            'parse_mode': 'Markdown'}).encode('utf-8')
        req = _ul.Request(
            f'https://api.telegram.org/bot{token}/sendMessage',
            data=payload,
            headers={'Content-Type': 'application/json'}
        )
        with _ul.urlopen(req, timeout=10) as r:
            result = _j.loads(r.read())
        if result.get('ok'):
            log.info(f'Telegram sent: {text[:50]}...')
            return True
    except Exception as e:
        log.error(f'Telegram error: {e}')
    return False


def _notify(subject: str, email_body: str, telegram_text: str = None,
            to_email: str = None, html: str = None, category: str = None):
    """
    Отправляет оповещение через email и/или Telegram.
    to_email — клиентский адрес. Если None — шлём только оператору.
    """
    operator_email = ServerSetting.get('operator_email',
                     os.environ.get('OPERATOR_EMAIL', ''))
    base_domain = ServerSetting.get('base_domain', 'up-360.ru')
    if category == 'ticket':
        from_email = ServerSetting.get('smtp_from_support', f'support@{base_domain}')
        auth_user = ServerSetting.get('smtp_user_support', '') or None
        auth_pass = ServerSetting.get('smtp_pass_support', '') or None
    else:
        from_email = None
        auth_user = None
        auth_pass = None

    # Клиенту
    if to_email:
        _send_email(to_email, subject, email_body, html, from_email=from_email, auth_user=auth_user, auth_pass=auth_pass)

    # Проверяем, включён ли этот тип уведомлений для оператора/Telegram
    if category and ServerSetting.get(f"notify_{category}", "true") == "false":
        return
    # Оператору
    if operator_email and operator_email != to_email:
        op_body = '[Оператору]\n\n' + email_body
        _send_email(operator_email, f'[ADMIN] {subject}', op_body, from_email=from_email, auth_user=auth_user, auth_pass=auth_pass)

    # Telegram
    tg = telegram_text or ('*' + subject + '*\n\n' + email_body[:300])
    _send_telegram(tg)


# ── Конкретные типы уведомлений ────────────────────────────────────────────────

def notify_deploy_started(reg):
    """Деплой начался."""
    base_domain = ServerSetting.get('base_domain', 'example.ru')
    _notify(
        subject=f'Ваша система разворачивается — {reg.subdomain}.{base_domain}',
        email_body=(
            f'Здравствуйте, {reg.admin_name}!\n\n'
            f'Мы начали разворачивать вашу систему «Учебный План 360°».\n'
            f'Адрес: http://{reg.subdomain}.{base_domain}\n\n'
            f'Обычно это занимает 2–5 минут. Как только всё будет готово — '
            f'вы получите письмо с данными для входа.\n\n'
            f'Организация: {reg.org_name}\nТариф: {reg.plan}'
        ),
        telegram_text=(
            f'🚀 *Деплой начался*\n'
            f'Организация: {reg.org_name}\n'
            f'Поддомен: `{reg.subdomain}.{base_domain}`\n'
            f'Тариф: {reg.plan}'
        ),
        to_email=reg.admin_email,
        category='deploy',
    )


def notify_deploy_done(reg, admin_pass: str):
    """Оператору: система клиента развёрнута. Клиент получает своё письмо (_send_welcome_email);
    пароль клиента в письма оператору не попадает."""
    base_domain = ServerSetting.get('base_domain', 'example.ru')
    url = f'https://{reg.subdomain}.{base_domain}'
    _notify(
        subject=f'Развёрнута система: {reg.org_name}',
        email_body=(f'Организация: {reg.org_name}\nАдрес: {url}\n'
                    f'Контакт: {reg.admin_name}, {reg.admin_email}\n\n'
                    f'Клиенту отправлено письмо с данными для входа.'),
        telegram_text=f'✅ *Деплой завершён*\nОрганизация: {reg.org_name}\nURL: {url}',
        category='deploy',
    )

def notify_deploy_failed(reg, error: str):
    """Клиенту — спокойное письмо от поддержки; оператору — текст ошибки."""
    try:
        from utils import _brand_email, _send_support_email, _q
        text, html = _brand_email(
            'Создание системы задерживается',
            intro=f'Здравствуйте, {reg.admin_name}! При создании системы {_q(reg.org_name)} произошла ошибка.',
            paragraphs=['Мы уже получили уведомление и исправляем. Когда система будет готова, '
                        'придёт письмо с данными для входа — регистрироваться заново не нужно.'],
            note='Если вопрос срочный, просто ответьте на это письмо.', tone='warning')
        _send_support_email(reg.admin_email, f'Создание системы задерживается — {reg.org_name}', text, html)
    except Exception as e:
        log.warning(f'notify_deploy_failed (клиенту): {e}')
    _notify(
        subject=f'[ОШИБКА] Развёртывание {reg.subdomain}',
        email_body=(f'Организация: {reg.org_name}\nПоддомен: {reg.subdomain}\n'
                    f'Контакт: {reg.admin_name}, {reg.admin_email}\n\nОшибка:\n{(error or "")[:1500]}'),
        telegram_text=f'❌ *Деплой упал*\nОрганизация: {reg.org_name}\nОшибка: `{(error or "")[:200]}`',
        category='deploy',
    )

def notify_instance_down(subdomain: str, org_name: str):
    """Инстанс недоступен."""
    base_domain = ServerSetting.get('base_domain', 'example.ru')
    _notify(
        subject=f'[АЛЕРТ] Инстанс недоступен: {subdomain}',
        email_body=f'Инстанс {subdomain}.{base_domain} ({org_name}) не отвечает.',
        telegram_text=(
            f'🔴 *Инстанс недоступен*\n'
            f'`{subdomain}.{base_domain}`\n'
            f'Организация: {org_name}'
        ),
        category='monitor',
    )


def notify_instance_restored(subdomain: str, org_name: str):
    """Инстанс восстановлен."""
    base_domain = ServerSetting.get('base_domain', 'example.ru')
    _notify(
        subject=f'[OK] Инстанс восстановлен: {subdomain}',
        email_body=f'Инстанс {subdomain}.{base_domain} ({org_name}) снова работает.',
        telegram_text=(
            f'🟢 *Инстанс восстановлен*\n'
            f'`{subdomain}.{base_domain}`\n'
            f'Организация: {org_name}'
        ),
        category='monitor',
    )


def notify_update_done(subdomain: str, org_name: str, old_ver: str, new_ver: str, changelog: str = ''):
    """Делегируем в utils: письмо клиенту только при заполненном «Что нового», оператору — нет."""
    from utils import notify_update_done as _u
    _u(subdomain, org_name, old_ver, new_ver, changelog=changelog)

def notify_update_failed(subdomain: str, org_name: str, error: str):
    """Обновление инстанса упало."""
    _notify(
        subject=f'[ОШИБКА] Обновление {subdomain} не выполнено',
        email_body=f'Обновление {subdomain} ({org_name}) завершилось с ошибкой: {error[:300]}',
        telegram_text=(
            f'❌ *Обновление упало*\n'
            f'`{subdomain}` ({org_name})\n'
            f'Ошибка: `{error[:200]}`'
        ),
        category='update',
    )


def notify_license_expiring(reg, days_left: int):
    """Лицензия истекает."""
    base_domain = ServerSetting.get('base_domain', 'example.ru')
    _notify(
        subject=f'Лицензия истекает через {days_left} дней — {reg.org_name}',
        email_body=(
            f'Здравствуйте, {reg.admin_name}!\n\n'
            f'Ваша лицензия на «Учебный План 360°» истекает через {days_left} дней.\n\n'
            f'Организация: {reg.org_name}\n'
            f'Система: http://{reg.subdomain}.{base_domain}\n'
            f'Тариф: {reg.plan}\n\n'
            f'Для продления обратитесь к вашему менеджеру или через личный кабинет.'
        ),
        telegram_text=(
            f'⚠️ *Лицензия истекает*\n'
            f'Организация: {reg.org_name}\n'
            f'Осталось: *{days_left} дней*\n'
            f'Тариф: {reg.plan}'
        ),
        to_email=reg.admin_email,
        category='license',
    )


def notify_client_message(feedback_item, message):
    """Клиент написал новое сообщение в существующем обращении."""
    org = ''
    try:
        if feedback_item.license_id:
            lic = License.query.get(feedback_item.license_id)
            org = lic.customer if lic else ''
    except Exception:
        pass
    _notify(
        subject=f'Новое сообщение в обращении #{feedback_item.id}: {feedback_item.title}',
        email_body=(
            f'Организация: {org or "—"}\n'
            f'Обращение: #{feedback_item.id} — {feedback_item.title}\n\n'
            f'Сообщение от клиента:\n{message.body[:500]}'
        ),
        telegram_text=(
            f'💬 *Новое сообщение в обращении #{feedback_item.id}*\n'
            f'Организация: {org or "—"}\n'
            f'Тема: {feedback_item.title}'
        ),
        category='ticket',
    )


def notify_new_ticket(feedback_item, reg=None):
    """Новое обращение от клиента."""
    org = reg.org_name if reg else 'Неизвестная организация'
    _notify(
        subject=f'Новое обращение: {feedback_item.title}',
        email_body=(
            f'Организация: {org}\n'
            f'Тип: {feedback_item.type}\n'
            f'Тема: {feedback_item.title}\n\n'
            f'{feedback_item.description[:500]}'
        ),
        telegram_text=(
            f'📩 *Новое обращение*\n'
            f'Организация: {org}\n'
            f'Тема: {feedback_item.title}\n'
            f'Тип: {feedback_item.type}'
        ),
        category='ticket',
    )


def notify_ticket_answered(feedback_item, client_email: str):
    """Оператор ответил на обращение."""
    _notify(
        subject=f'Ответ на ваше обращение: {feedback_item.title}',
        email_body=(
            f'Здравствуйте!\n\n'
            f'На ваше обращение «{feedback_item.title}» получен ответ:\n\n'
            f'{feedback_item.developer_response}\n\n'
            f'Для просмотра перейдите в личный кабинет.'
        ),
        telegram_text=None,
        to_email=client_email,
        category='ticket',
    )


def notify_new_registration(reg):
    """Новая регистрация клиента."""
    _notify(
        subject=f'Новая регистрация: {reg.org_name}',
        email_body=(
            f'Новый клиент зарегистрировался.\n\n'
            f'Организация: {reg.org_name}\n'
            f'Поддомен: {reg.subdomain}\n'
            f'Email: {reg.admin_email}\n'
            f'Тариф: {reg.plan}'
        ),
        telegram_text=(
            f'🆕 *Новая регистрация*\n'
            f'Организация: {reg.org_name}\n'
            f'Поддомен: `{reg.subdomain}`\n'
            f'Email: {reg.admin_email}\n'
            f'Тариф: {reg.plan}'
        ),
    )


def notify_backup_done(filename: str, size_mb: float):
    """Бэкап завершён."""
    _notify(
        subject=f'Бэкап создан: {filename}',
        email_body=f'Бэкап {filename} ({size_mb:.1f} МБ) успешно создан.',
        telegram_text=f'💾 *Бэкап создан*\n`{filename}`\nРазмер: {size_mb:.1f} МБ',
        category='backup',
    )


def notify_backup_failed(error: str):
    """Бэкап упал."""
    _notify(
        subject='[ОШИБКА] Бэкап не выполнен',
        email_body=f'Ошибка при создании бэкапа: {error}',
        telegram_text=f'❌ *Бэкап упал*\n`{error[:200]}`',
        category='backup',
    )


# ── Планировщик проверки истечения лицензий ───────────────────────────────────

def _start_license_expiry_scheduler():
    """Проверяет истечение лицензий каждый день в 09:00."""
    import threading, time as _t
    from datetime import date

    def _loop():
        _t.sleep(60)
        last_run = None
        while True:
            try:
                now = datetime.now()
                today = now.date()
                if now.hour == 9 and now.minute == 0 and last_run != today:
                    last_run = today
                    with current_app._get_current_object().app_context():
                        regs = Registration.query.filter_by(status='active').all()
                        for reg in regs:
                            lic = License.query.get(reg.license_id) if reg.license_id else None
                            if not lic or not lic.expires_at:
                                continue
                            expires = lic.expires_at.date() if hasattr(lic.expires_at, 'date') else lic.expires_at
                            days_left = (expires - today).days
                            if days_left in (30, 14, 7, 3, 1):
                                notify_license_expiring(reg, days_left)
                                log.info(f'License expiry notice: {reg.subdomain} ({days_left}d)')
                _t.sleep(55)
            except Exception as e:
                log.error(f'license_expiry_scheduler: {e}')
                _t.sleep(60)

    threading.Thread(target=_loop, daemon=True).start()
    log.info('License expiry scheduler started')


# ── Мониторинг инстансов ──────────────────────────────────────────────────────

_instance_states: dict = {}  # {subdomain: 'up'/'down'}

@bp.route('/admin/settings/notifications', methods=['GET', 'POST'])
@require_admin
def admin_settings_notifications():
    """Настройки уведомлений: Telegram и email оператора."""
    msg_ok = msg_err = None

    if request.method == 'POST':
        action = request.form.get('action', 'save')

        if action == 'test_telegram':
            ok = _send_telegram(
                '✅ *Тест уведомлений*\n'
                'Учебный План 360° License Server работает корректно.'
            )
            msg_ok = 'Telegram: сообщение отправлено' if ok else None
            msg_err = 'Telegram: ошибка — проверьте токен и chat_id' if not ok else None
        elif action == 'test_email':
            op = ServerSetting.get('operator_email', '')
            ok = _send_email(op, 'Тест — Учебный План 360° License Server',
                             'Это тестовое письмо. Оповещения работают корректно.')
            msg_ok = f'Email отправлен на {op}' if ok else None
            msg_err = 'Email: ошибка — проверьте SMTP настройки' if not ok else None
        else:
            for key in ['telegram_bot_token', 'telegram_chat_id',
                        'operator_email',
                        'notify_deploy', 'notify_update', 'notify_license',
                        'notify_ticket', 'notify_monitor', 'notify_backup']:
                val = request.form.get(key, '').strip()
                if val:
                    ServerSetting.set(key, val, 'notifications')
                elif key.startswith('notify_'):
                    ServerSetting.set(key, 'false', 'notifications')
            # checkboxes
            for key in ['notify_deploy', 'notify_update', 'notify_license',
                        'notify_ticket', 'notify_monitor', 'notify_backup']:
                ServerSetting.set(key,
                    'true' if request.form.get(key) == 'on' else 'false',
                    'notifications')
            msg_ok = '✅ Настройки уведомлений сохранены'

    def gs(k):
        return ServerSetting.get(k, '')

    return render_template('admin_settings_notifications.html',
                           msg_ok=msg_ok, msg_err=msg_err,
                           tg_token=gs('telegram_bot_token'),
                           tg_chat=gs('telegram_chat_id'),
                           op_email=gs('operator_email'),
                           notify_deploy=gs('notify_deploy') != 'false',
                           notify_update=gs('notify_update') != 'false',
                           notify_license=gs('notify_license') != 'false',
                           notify_ticket=gs('notify_ticket') != 'false',
                           notify_monitor=gs('notify_monitor') != 'false',
                           notify_backup=gs('notify_backup') != 'false')

# ── Редактирование шаблонов писем (поблочно) ──────────────────────────────────
_EMAIL_TEMPLATE_FILES = {
    'base':             ('base.html',             'Базовый шаблон (шапка/футер)'),
    'welcome_self':     ('welcome_self.html',      'Приветствие — Self-hosted'),
    'welcome_saas':     ('welcome_saas.html',      'Приветствие — SaaS (облако)'),
    'deploy_error':     ('deploy_error.html',      'Ошибка развёртывания'),
    'restore_password': ('restore_password.html',  'Восстановление пароля'),
}
_EMAIL_TEMPLATE_FIELDS = {
    'base': [
        ('brand_name',   'Название бренда в шапке', 'plain', 'Учебный План 360°'),
        ('accent_color', 'Цвет акцента (кнопки/ссылки)', 'color', '#1a56db'),
        ('footer_text',  'Текст футера', 'plain', 'Если возникли вопросы — ответим в течение нескольких часов'),
    ],
    'welcome_self': [
        ('title',          'Заголовок', 'rich', 'Ваш доступ готов! 🎉'),
        ('intro',           'Приветственный текст', 'rich', 'Здравствуйте, <strong>{{ admin_name }}</strong>! Система настроена и готова к работе.'),
        ('section_label',   'Подзаголовок блока с данными', 'plain', 'Данные для входа'),
        ('label_login',      'Лейбл: Логин', 'plain', 'Логин'),
        ('label_password',   'Лейбл: Пароль', 'plain', 'Пароль'),
        ('label_org',         'Лейбл: Организация', 'plain', 'Организация'),
        ('label_plan',         'Лейбл: Тариф', 'plain', 'Тариф'),
        ('label_lic_key',       'Лейбл: Лицензионный ключ', 'plain', 'Лицензионный ключ'),
        ('warning',              'Текст предупреждения', 'rich', 'Дистрибутив для установки доступен в личном кабинете.'),
        ('button',                'Текст кнопки', 'plain', 'Войти в систему →'),
    ],
    'welcome_saas': [
        ('title',          'Заголовок', 'rich', 'Ваш доступ готов! 🎉'),
        ('intro',           'Приветственный текст', 'rich', 'Здравствуйте, <strong>{{ admin_name }}</strong>! Система настроена и готова к работе.'),
        ('section_label',   'Подзаголовок блока с данными', 'plain', 'Данные для входа'),
        ('label_login',      'Лейбл: Email/Логин', 'plain', 'Email'),
        ('label_password',   'Лейбл: Пароль', 'plain', 'Пароль'),
        ('label_org',         'Лейбл: Организация', 'plain', 'Организация'),
        ('label_plan',         'Лейбл: Тариф', 'plain', 'Тариф'),
        ('label_lic_key',       'Лейбл: Лицензионный ключ', 'plain', 'Лицензионный ключ'),
        ('warning',              'Текст предупреждения', 'rich', 'Смените пароль при первом входе в систему.'),
        ('button',                'Текст кнопки', 'plain', 'Войти в систему →'),
    ],
    'deploy_error': [
        ('title',         'Заголовок', 'rich', 'Ошибка развёртывания ⚠️'),
        ('intro',          'Вводный текст', 'rich', 'При развёртывании инстанса <strong>{{ subdomain }}</strong> произошла ошибка.'),
        ('section_label',  'Подзаголовок блока ошибки', 'plain', 'Детали ошибки'),
        ('label_org',        'Лейбл: Организация', 'plain', 'Организация'),
        ('label_subdomain',   'Лейбл: Поддомен', 'plain', 'Поддомен'),
        ('button',             'Текст кнопки', 'plain', 'Открыть панель инстансов →'),
    ],
    'restore_password': [
        ('title',           'Заголовок', 'rich', 'Новый пароль 🔑'),
        ('intro',            'Вводный текст', 'rich', 'Вы запросили восстановление доступа к личному кабинету.'),
        ('section_label',     'Подзаголовок блока с данными', 'plain', 'Данные для входа'),
        ('label_login_url',    'Лейбл: Личный кабинет', 'plain', 'Личный кабинет'),
        ('label_email',          'Лейбл: Email', 'plain', 'Email'),
        ('label_new_pass',         'Лейбл: Новый пароль', 'plain', 'Новый пароль'),
        ('warning',                  'Текст предупреждения', 'rich', 'Рекомендуем сменить пароль сразу после входа в личный кабинет.'),
        ('button',                    'Текст кнопки', 'plain', 'Войти в систему →'),
    ],
}
_EMAIL_TEMPLATE_PREVIEW_CTX = {
    'base_domain': 'up-360.ru',
    'org_name': 'ООО «Пример»',
    'admin_name': 'Иван Иванов',
    'url_label': 'Личный кабинет',
    'url': 'https://demo.up-360.ru',
    'action_url': 'https://demo.up-360.ru',
    'admin_pass': 'Pr1mer-Pass-Demo',
    'plan_label': 'Базовый',
    'lic_key': 'XXXX-XXXX-XXXX-XXXX',
    'note': 'Рекомендуем сменить пароль сразу после входа в личный кабинет.',
    'subdomain': 'demo',
    'error': 'Demo error text for preview purposes.',
    'login_url': 'https://up-360.ru/login',
    'email': 'demo@example.ru',
    'new_pass': 'Demo-New-Pass',
    'login_value': 'demo@example.ru',
}
import re as _re_email
def _sanitize_rich_html(value: str) -> str:
    """Допускает только <strong>, <b>, <em>, <i>, <a href="..."> и текст."""
    value = value.replace('\r\n', ' ').replace('\n', ' ')
    value = _re_email.sub(r'<(?!/?(strong|b|em|i|a)\b)[^>]*>', '', value, flags=_re_email.IGNORECASE)
    value = _re_email.sub(r'<a\s+(?:[^>]*?\s+)?href="([^"]*)"[^>]*>', r'<a href="\1">', value, flags=_re_email.IGNORECASE)
    return value.strip()
@bp.route('/admin/email-templates', methods=['GET', 'POST'])
@require_admin
def admin_email_templates():
    """Поблочное редактирование текстов писем (welcome, deploy_error, restore_password, base)."""
    msg_ok = msg_err = None
    if request.method == 'POST':
        action = request.form.get('action', 'save')
        tmpl_key = request.form.get('template_key', '')
        if tmpl_key not in _EMAIL_TEMPLATE_FIELDS:
            msg_err = 'Неизвестный шаблон'
        elif action == 'reset_all':
            for fname, _, _, _ in _EMAIL_TEMPLATE_FIELDS[tmpl_key]:
                ServerSetting.set(f'email_field_{tmpl_key}_{fname}', '', 'email_templates')
            if tmpl_key == 'base':
                ServerSetting.set('email_logo_url', '', 'email_templates')
            msg_ok = 'Все поля сброшены к значениям по умолчанию'
        elif action == 'upload_logo':
            logo_file = request.files.get('logo_file')
            if not logo_file or not logo_file.filename:
                msg_err = 'Файл не выбран'
            else:
                ext = logo_file.filename.rsplit('.', 1)[-1].lower() if '.' in logo_file.filename else ''
                if ext not in ('png', 'jpg', 'jpeg', 'svg', 'webp'):
                    msg_err = 'Поддерживаются только PNG, JPG, SVG, WEBP'
                else:
                    import time as _time_logo
                    fname_disk = f'logo_{int(_time_logo.time())}.{ext}'
                    save_path = os.path.join(_BASE_DIR, 'static', 'email-assets', fname_disk)
                    os.makedirs(os.path.dirname(save_path), exist_ok=True)
                    logo_file.save(save_path)
                    base_domain_for_url = ServerSetting.get('base_domain', 'up-360.ru')
                    logo_url = f'https://{base_domain_for_url}/static/email-assets/{fname_disk}'
                    ServerSetting.set('email_logo_url', logo_url, 'email_templates')
                    try:
                        from PIL import Image
                        img = Image.open(save_path).convert('RGBA')
                        favicon_path = os.path.join(_BASE_DIR, 'static', 'favicon.ico')
                        img.save(favicon_path, format='ICO', sizes=[(16, 16), (32, 32), (48, 48)])
                    except Exception as _fav_e:
                        log.warning(f'favicon generation failed: {_fav_e}')
                    msg_ok = 'Логотип загружен (также обновлён favicon)'
        elif action == 'remove_logo':
            ServerSetting.set('email_logo_url', '', 'email_templates')
            msg_ok = 'Логотип удалён, используется буква-плейсхолдер'
        else:
            for fname, _, ftype, _ in _EMAIL_TEMPLATE_FIELDS[tmpl_key]:
                form_key = f'field_{fname}'
                if form_key not in request.form:
                    continue
                val = request.form.get(form_key, '')
                if ftype == 'rich':
                    val = _sanitize_rich_html(val)
                ServerSetting.set(f'email_field_{tmpl_key}_{fname}', val, 'email_templates')
            msg_ok = 'Шаблон сохранён'
    active_key = request.args.get('t', 'welcome_self')
    if active_key not in _EMAIL_TEMPLATE_FIELDS:
        active_key = 'welcome_self'
    fields_info = []
    for fname, label, ftype, default in _EMAIL_TEMPLATE_FIELDS[active_key]:
        current = ServerSetting.get(f'email_field_{active_key}_{fname}', '') or default
        fields_info.append({
            'name': fname, 'label': label, 'type': ftype,
            'default': default, 'value': current,
            'is_override': bool(ServerSetting.get(f'email_field_{active_key}_{fname}', '')),
        })
    current_logo_url = ServerSetting.get('email_logo_url', '')
    templates_info = [{'key': k, 'label': v[1]} for k, v in _EMAIL_TEMPLATE_FILES.items()]
    preview_html = ''
    preview_error = None
    preview_template = _EMAIL_TEMPLATE_FILES[active_key][0]
    if active_key == 'base':
        preview_template = 'welcome_self.html'  # base.html сам по себе без контента — показываем пример письма
    extra_ctx = dict(_EMAIL_TEMPLATE_PREVIEW_CTX)
    try:
        preview_html = _render_email(
            preview_template,
            **extra_ctx
        )
    except Exception as e:
        preview_error = str(e)
    return render_template('admin_email_templates.html',
                           msg_ok=msg_ok, msg_err=msg_err,
                           templates_info=templates_info,
                           fields_info=fields_info,
                           active_key=active_key,
                           preview_html=preview_html,
                           preview_error=preview_error,
                           current_logo_url=current_logo_url)

@bp.route('/admin/monitoring')
@require_admin
def admin_monitoring():
    """Страница мониторинга."""
    import subprocess, os
    from models import Registration, FeedbackItem, License

    # Статистика из БД
    stats = {
        'instances_active':  Registration.query.filter_by(status='active').count(),
        'instances_total':   Registration.query.count(),
        'instances_failed':  Registration.query.filter_by(status='failed').count(),
        'feedback_new':      FeedbackItem.query.filter_by(status='new').count(),
        'feedback_total':    FeedbackItem.query.count(),
        'licenses_total':    License.query.count(),
        'licenses_active':   License.query.filter_by(is_active=True).count(),
    }

    # Системные метрики
    import psutil
    sys_stats = {
        'cpu':    psutil.cpu_percent(interval=1),
        'ram':    psutil.virtual_memory().percent,
        'ram_used': round(psutil.virtual_memory().used / 1024**3, 1),
        'ram_total': round(psutil.virtual_memory().total / 1024**3, 1),
        'disk':   psutil.disk_usage('/').percent,
        'disk_used': round(psutil.disk_usage('/').used / 1024**3, 1),
        'disk_total': round(psutil.disk_usage('/').total / 1024**3, 1),
    }

    # Статус инстансов
    instances = []
    regs = Registration.query.filter_by(status='active').all()
    for reg in regs:
        svc = f'schoolplan-{reg.subdomain}'
        try:
            r = subprocess.run(['systemctl', 'is-active', svc],
                             capture_output=True, text=True, timeout=3)
            status = r.stdout.strip()
        except Exception:
            status = 'unknown'

        # Размер папки
        inst_dir = f'/opt/schoolplan/{reg.subdomain}'
        try:
            r2 = subprocess.run(['du', '-sh', inst_dir],
                              capture_output=True, text=True, timeout=3)
            disk = r2.stdout.split()[0] if r2.stdout else '—'
        except Exception:
            disk = '—'

        instances.append({
            'subdomain':   reg.subdomain,
            'org_name':    reg.org_name,
            'plan':        reg.plan,
            'status':      status,
            'disk':        disk,
            'port':        reg.deploy_port,
            'inst_type':   reg.institution_type or 'spo',
            'created_at':  reg.created_at,
        })

    return render_template('admin_monitoring.html',
        stats=stats, sys_stats=sys_stats, instances=instances)


@bp.route('/admin/mailing')
@require_admin
def admin_mailing():
    """Главная страница рассылок."""
    from models import MailingCampaign, MailingTemplate
    campaigns = MailingCampaign.query.order_by(MailingCampaign.created_at.desc()).all()
    templates = MailingTemplate.query.order_by(MailingTemplate.created_at.desc()).all()
    return render_template('admin_mailing.html', campaigns=campaigns, templates=templates)


@bp.route('/admin/mailing/templates/create', methods=['GET', 'POST'])
@require_admin
def admin_mailing_template_create():
    """Создание шаблона письма."""
    from models import MailingTemplate
    from extensions import db
    if request.method == 'POST':
        if not _csrf_check():
            flash('CSRF ошибка', 'danger')
            return redirect(url_for('admin.admin_mailing'))
        t = MailingTemplate(
            name      = request.form.get('name', '').strip(),
            subject   = request.form.get('subject', '').strip(),
            body_html = request.form.get('body_html', '').strip(),
            body_text = request.form.get('body_text', '').strip(),
        )
        db.session.add(t)
        db.session.commit()
        flash(f'✅ Шаблон «{t.name}» создан', 'success')
        return redirect(url_for('admin.admin_mailing'))
    # Предзаполняем дефолтным шаблоном
    default_html = """<!DOCTYPE html>
<html><head><meta charset="UTF-8"></head>
<body style="font-family:system-ui,sans-serif;max-width:600px;margin:0 auto;padding:20px;color:#333">
  <div style="text-align:center;margin-bottom:24px">
    <div style="font-size:20px;font-weight:700;color:#1a56db">Учебный План 360°</div>
  </div>
  <h2 style="color:#1a56db">{{ subject }}</h2>
  <p>Здравствуйте{% if name %}, {{ name }}{% endif %}!</p>
  <p>Текст письма здесь...</p>
  <div style="margin:24px 0;text-align:center">
    <a href="https://up-360.ru/register?plan=cloud"
       style="background:#1a56db;color:#fff;padding:12px 28px;border-radius:9px;text-decoration:none;font-weight:600">
      Попробовать бесплатно →
    </a>
  </div>
  <hr style="border:none;border-top:1px solid #e8ecf0;margin:24px 0">
  <p style="font-size:.8rem;color:#94a3b8;text-align:center">
    Учебный План 360° | <a href="https://up-360.ru">up-360.ru</a><br>
    <a href="{{ unsubscribe_url }}" style="color:#94a3b8">Отписаться от рассылки</a>
  </p>
</body></html>"""
    return render_template('admin_mailing_template_edit.html',
                           template=None, default_html=default_html)


@bp.route('/admin/mailing/templates/<int:tid>/edit', methods=['GET', 'POST'])
@require_admin
def admin_mailing_template_edit(tid):
    """Редактирование шаблона."""
    from models import MailingTemplate
    from extensions import db
    t = MailingTemplate.query.get_or_404(tid)
    if request.method == 'POST':
        if not _csrf_check():
            flash('CSRF ошибка', 'danger')
            return redirect(url_for('admin.admin_mailing'))
        t.name      = request.form.get('name', '').strip()
        t.subject   = request.form.get('subject', '').strip()
        t.body_html = request.form.get('body_html', '').strip()
        t.body_text = request.form.get('body_text', '').strip()
        db.session.commit()
        flash(f'✅ Шаблон «{t.name}» сохранён', 'success')
        return redirect(url_for('admin.admin_mailing'))
    return render_template('admin_mailing_template_edit.html', template=t, default_html='')


@bp.route('/admin/mailing/templates/<int:tid>/delete', methods=['POST'])
@require_admin
def admin_mailing_template_delete(tid):
    from models import MailingTemplate
    from extensions import db
    if not _csrf_check():
        flash('CSRF ошибка', 'danger')
        return redirect(url_for('admin.admin_mailing'))
    t = MailingTemplate.query.get_or_404(tid)
    db.session.delete(t)
    db.session.commit()
    flash(f'✅ Шаблон удалён', 'success')
    return redirect(url_for('admin.admin_mailing'))


@bp.route('/admin/mailing/campaigns/create', methods=['GET', 'POST'])
@require_admin
def admin_mailing_campaign_create():
    """Создание кампании рассылки."""
    from models import MailingCampaign, MailingRecipient, MailingTemplate, MailUnsubscribe
    from extensions import db
    import csv, io
    templates = MailingTemplate.query.all()
    if request.method == 'POST':
        if not _csrf_check():
            flash('CSRF ошибка', 'danger')
            return redirect(url_for('admin.admin_mailing'))
        campaign = MailingCampaign(
            name      = request.form.get('name', '').strip(),
            subject   = request.form.get('subject', '').strip(),
            body_html = request.form.get('body_html', '').strip(),
            status    = 'draft',
        )
        db.session.add(campaign)
        db.session.flush()
        # Загружаем получателей из CSV
        csv_file = request.files.get('recipients_csv')
        added = 0
        skipped = 0
        if csv_file and csv_file.filename:
            content_csv = csv_file.read().decode('utf-8-sig', errors='replace')
            reader = csv.DictReader(io.StringIO(content_csv), delimiter=';')
            for row in reader:
                email = (row.get('email') or row.get('Email') or row.get('EMAIL') or '').strip().lower()
                if not email or '@' not in email:
                    continue
                if MailUnsubscribe.is_unsubscribed(email):
                    skipped += 1
                    continue
                name = (row.get('name') or row.get('Name') or row.get('Имя') or '').strip()
                org  = (row.get('org') or row.get('Org') or row.get('Организация') or '').strip()
                r = MailingRecipient(
                    campaign_id=campaign.id, email=email, name=name, org=org
                )
                db.session.add(r)
                added += 1
        campaign.total = added
        db.session.commit()
        flash(f'✅ Кампания создана: {added} получателей, {skipped} отписавшихся пропущено', 'success')
        return redirect(url_for('admin.admin_mailing_campaign', cid=campaign.id))
    return render_template('admin_mailing_campaign_create.html', templates=templates)


@bp.route('/admin/mailing/campaigns/<int:cid>')
@require_admin
def admin_mailing_campaign(cid):
    """Детали кампании."""
    from models import MailingCampaign, MailingRecipient
    campaign = MailingCampaign.query.get_or_404(cid)
    page = request.args.get('page', 1, type=int)
    status_filter = request.args.get('status', '')
    q = MailingRecipient.query.filter_by(campaign_id=cid)
    if status_filter:
        q = q.filter_by(status=status_filter)
    recipients = q.order_by(MailingRecipient.id).paginate(page=page, per_page=50, error_out=False)
    return render_template('admin_mailing_campaign.html', campaign=campaign, recipients=recipients, status_filter=status_filter)


@bp.route('/admin/mailing/campaigns/<int:cid>/edit', methods=['GET', 'POST'])
@require_admin
def admin_mailing_campaign_edit(cid):
    """Редактирование кампании и ручное добавление получателей."""
    from models import MailingCampaign, MailingRecipient, MailingTemplate, MailUnsubscribe
    from extensions import db
    import csv, io
    campaign = MailingCampaign.query.get_or_404(cid)
    templates = MailingTemplate.query.all()

    if request.method == 'POST':
        if not _csrf_check():
            flash('CSRF ошибка', 'danger')
            return redirect(url_for('admin.admin_mailing_campaign', cid=cid))

        action = request.form.get('action', 'save')

        if action == 'save':
            campaign.name     = request.form.get('name', '').strip()
            campaign.subject  = request.form.get('subject', '').strip()
            campaign.body_html = request.form.get('body_html', '').strip()
            db.session.commit()
            flash('✅ Кампания сохранена', 'success')

        elif action == 'add_manual':
            # Ручной ввод адресов — построчно
            lines = request.form.get('manual_recipients', '').strip().splitlines()
            added = skipped = 0
            for line in lines:
                line = line.strip()
                if not line:
                    continue
                # Формат: email или email;имя;организация
                parts = [p.strip() for p in line.split(';')]
                email = parts[0].lower()
                if not email or '@' not in email:
                    continue
                if MailUnsubscribe.is_unsubscribed(email):
                    skipped += 1
                    continue
                # Проверяем дубликат
                exists = MailingRecipient.query.filter_by(
                    campaign_id=cid, email=email).first()
                if exists:
                    skipped += 1
                    continue
                name = parts[1] if len(parts) > 1 else ''
                org  = parts[2] if len(parts) > 2 else ''
                r = MailingRecipient(
                    campaign_id=cid, email=email,
                    name=name, org=org, status='pending'
                )
                db.session.add(r)
                added += 1
            campaign.total = MailingRecipient.query.filter_by(campaign_id=cid).count()
            db.session.commit()
            flash(f'✅ Добавлено: {added}, пропущено (дубли/отписки): {skipped}', 'success')

        elif action == 'add_csv':
            csv_file = request.files.get('recipients_csv')
            added = skipped = 0
            if csv_file and csv_file.filename:
                content_csv = csv_file.read().decode('utf-8-sig', errors='replace')
                reader = csv.DictReader(io.StringIO(content_csv), delimiter=';')
                for row in reader:
                    email = (row.get('email') or row.get('Email') or '').strip().lower()
                    if not email or '@' not in email:
                        continue
                    if MailUnsubscribe.is_unsubscribed(email):
                        skipped += 1
                        continue
                    exists = MailingRecipient.query.filter_by(
                        campaign_id=cid, email=email).first()
                    if exists:
                        skipped += 1
                        continue
                    name = (row.get('name') or row.get('Name') or row.get('Имя') or '').strip()
                    org  = (row.get('org') or row.get('Org') or row.get('Организация') or '').strip()
                    r = MailingRecipient(
                        campaign_id=cid, email=email,
                        name=name, org=org, status='pending'
                    )
                    db.session.add(r)
                    added += 1
            campaign.total = MailingRecipient.query.filter_by(campaign_id=cid).count()
            db.session.commit()
            flash(f'✅ Из CSV добавлено: {added}, пропущено: {skipped}', 'success')

        elif action == 'delete_recipient':
            rid = request.form.get('recipient_id', type=int)
            if rid:
                r = MailingRecipient.query.get(rid)
                if r and r.campaign_id == cid:
                    db.session.delete(r)
                    campaign.total = max(0, campaign.total - 1)
                    db.session.commit()

        elif action == 'clear_pending':
            MailingRecipient.query.filter_by(
                campaign_id=cid, status='pending').delete()
            campaign.total = MailingRecipient.query.filter_by(campaign_id=cid).count()
            db.session.commit()
            flash('✅ Список очищен', 'success')

        return redirect(url_for('admin.admin_mailing_campaign_edit', cid=cid))

    page = request.args.get('page', 1, type=int)
    recipients = MailingRecipient.query.filter_by(campaign_id=cid).order_by(
        MailingRecipient.id).paginate(page=page, per_page=30, error_out=False)
    return render_template('admin_mailing_campaign_edit.html',
                           campaign=campaign, templates=templates,
                           recipients=recipients)


@bp.route('/admin/mailing/campaigns/<int:cid>/send', methods=['POST'])
@require_admin
def admin_mailing_campaign_send(cid):
    """Запуск рассылки в фоне."""
    from models import MailingCampaign
    from extensions import db
    if not _csrf_check():
        flash('CSRF ошибка', 'danger')
        return redirect(url_for('admin.admin_mailing_campaign', cid=cid))
    campaign = MailingCampaign.query.get_or_404(cid)
    if campaign.status not in ('draft', 'paused'):
        flash('❌ Кампания уже запущена или завершена', 'danger')
        return redirect(url_for('admin.admin_mailing_campaign', cid=cid))
    import subprocess, threading
    from datetime import datetime
    campaign.status = 'sending'
    campaign.started_at = datetime.utcnow()
    db.session.commit()

    def _run():
        import sys
        subprocess.run(
            [sys.executable, os.path.join(_BASE_DIR, 'scripts', 'send_campaign.py'), str(cid)],
            cwd=_BASE_DIR
        )
    threading.Thread(target=_run, daemon=True).start()
    flash(f'🚀 Рассылка запущена — {campaign.total} получателей', 'success')
    return redirect(url_for('admin.admin_mailing_campaign', cid=cid))


@bp.route('/admin/mailing/campaigns/<int:cid>/recipients/<int:rid>/edit', methods=['POST'])
@require_admin
def admin_mailing_recipient_edit(cid, rid):
    """Редактирование данных получателя."""
    from models import MailingRecipient
    from extensions import db
    if not _csrf_check():
        return redirect(url_for('admin.admin_mailing_campaign_edit', cid=cid))
    r = MailingRecipient.query.filter_by(id=rid, campaign_id=cid).first_or_404()
    r.name  = request.form.get('name', '').strip()
    r.org   = request.form.get('org', '').strip()
    r.email = request.form.get('email', r.email).strip().lower()
    db.session.commit()
    flash(f'✅ Получатель {r.email} обновлён', 'success')
    return redirect(url_for('admin.admin_mailing_campaign_edit', cid=cid))


@bp.route('/admin/mailing/campaigns/<int:cid>/recipients/<int:rid>/resend', methods=['POST'])
@require_admin
def admin_mailing_recipient_resend(cid, rid):
    """Повторная отправка письма получателю."""
    from models import MailingRecipient, MailingCampaign, MailUnsubscribe
    from extensions import db
    if not _csrf_check():
        return redirect(url_for('admin.admin_mailing_campaign_edit', cid=cid))
    r = MailingRecipient.query.filter_by(id=rid, campaign_id=cid).first_or_404()
    if MailUnsubscribe.is_unsubscribed(r.email):
        flash(f'❌ {r.email} отписался от рассылки', 'danger')
        return redirect(url_for('admin.admin_mailing_campaign_edit', cid=cid))
    # Сбрасываем статус на pending
    r.status = 'pending'
    r.sent_at = None
    r.error = None
    campaign = MailingCampaign.query.get(cid)
    db.session.commit()
    # Запускаем отправку одного письма
    import subprocess, threading
    def _run():
        import sys
        subprocess.run(
            [sys.executable, os.path.join(_BASE_DIR, 'scripts', 'send_campaign.py'), str(cid)],
            cwd=_BASE_DIR
        )
    threading.Thread(target=_run, daemon=True).start()
    flash(f'✅ Повторная отправка на {r.email} запущена', 'success')
    return redirect(url_for('admin.admin_mailing_campaign_edit', cid=cid))


@bp.route('/admin/mailing/campaigns/<int:cid>/pause', methods=['POST'])
@require_admin
def admin_mailing_campaign_pause(cid):
    from models import MailingCampaign
    from extensions import db
    if not _csrf_check():
        flash('CSRF ошибка', 'danger')
        return redirect(url_for('admin.admin_mailing_campaign', cid=cid))
    campaign = MailingCampaign.query.get_or_404(cid)
    campaign.status = 'paused'
    db.session.commit()
    flash('⏸️ Рассылка приостановлена', 'success')
    return redirect(url_for('admin.admin_mailing_campaign', cid=cid))


def _send_mailing_campaign(campaign_id: int, log, app=None):
    """Фоновая отправка рассылки."""
    import smtplib, ssl, time
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText
    from datetime import datetime
    if app is None:
        return
    with app.app_context():
        from models import MailingCampaign, MailingRecipient, MailUnsubscribe, ServerSetting
        from extensions import db
        from utils import make_unsubscribe_url
        campaign = MailingCampaign.query.get(campaign_id)
        if not campaign:
            return
        smtp_host = ServerSetting.get('smtp_server', 'smtp.timeweb.ru')
        smtp_port = int(ServerSetting.get('smtp_port', '465'))
        smtp_user = ServerSetting.get('smtp_user', '')
        smtp_pass = ServerSetting.get('smtp_pass', '')
        smtp_from = ServerSetting.get('smtp_from', '')
        smtp_name = ServerSetting.get('smtp_from_name', 'Учебный План 360°')
        base_url  = f"https://{ServerSetting.get('base_domain', 'up-360.ru')}"
        pending = MailingRecipient.query.filter_by(
            campaign_id=campaign_id, status='pending'
        ).all()
        for recipient in pending:
            if MailingCampaign.query.get(campaign_id).status == 'paused':
                log.info(f'[Mailing] Кампания {campaign_id} приостановлена')
                mailing_log.info('campaign_paused', campaign_id=campaign_id)
                return
            if MailUnsubscribe.is_unsubscribed(recipient.email):
                recipient.status = 'unsubscribed'
                db.session.commit()
                continue
            try:
                unsubscribe_url = make_unsubscribe_url(recipient.email, base_url)
                # Подставляем переменные в шаблон
                html = campaign.body_html
                html = html.replace('{{ name }}', recipient.name or '')
                html = html.replace('{{ email }}', recipient.email)
                html = html.replace('{{ org }}', recipient.org or '')
                html = html.replace('{{ unsubscribe_url }}', unsubscribe_url)
                html = html.replace('{{ subject }}', campaign.subject)
                msg = MIMEMultipart('alternative')
                msg['Subject'] = campaign.subject
                msg['From']    = f'{smtp_name} <{smtp_from}>'
                msg['To']      = recipient.email
                msg['List-Unsubscribe'] = f'<{unsubscribe_url}>'
                msg.attach(MIMEText(html, 'html', 'utf-8'))
                ctx = ssl.create_default_context()
                with smtplib.SMTP_SSL(smtp_host, smtp_port, context=ctx) as s:
                    s.login(smtp_user, smtp_pass)
                    s.send_message(msg)
                recipient.status = 'sent'
                recipient.sent_at = datetime.utcnow()
                campaign.sent += 1
                log.info(f'[Mailing] ✅ {recipient.email}')
                mailing_log.info('email_sent', email=recipient.email, campaign_id=campaign_id)
            except Exception as e:
                recipient.status = 'failed'
                recipient.error = str(e)[:200]
                campaign.failed += 1
                log.error(f'[Mailing] ❌ {recipient.email}: {e}')
                mailing_log.error('email_failed', email=recipient.email, campaign_id=campaign_id, error=str(e))
            db.session.commit()
            time.sleep(0.5)  # 2 письма в секунду
        campaign.status = 'done'
        campaign.finished_at = datetime.utcnow()
        db.session.commit()
        log.info(f'[Mailing] Кампания {campaign_id} завершена: {campaign.sent} отправлено, {campaign.failed} ошибок')
        mailing_log.info('campaign_finished', campaign_id=campaign_id, sent=campaign.sent, failed=campaign.failed)


@bp.route('/admin/unsubscribes')
@require_admin
def admin_unsubscribes():
    """Список отписавшихся от рассылки."""
    from models import MailUnsubscribe
    page = request.args.get('page', 1, type=int)
    search = request.args.get('q', '').strip()
    q = MailUnsubscribe.query
    if search:
        q = q.filter(MailUnsubscribe.email.ilike(f'%{search}%'))
    items = q.order_by(MailUnsubscribe.created_at.desc()).paginate(page=page, per_page=50, error_out=False)
    total = MailUnsubscribe.query.count()
    return render_template('admin_unsubscribes.html', items=items, total=total, search=search)


@bp.route('/admin/unsubscribes/delete/<int:uid>', methods=['POST'])
@require_admin
def admin_unsubscribe_delete(uid):
    """Удалить email из списка отписок (восстановить подписку)."""
    if not _csrf_check():
        flash('CSRF ошибка', 'danger')
        return redirect(url_for('admin.admin_unsubscribes'))
    from models import MailUnsubscribe
    from extensions import db
    record = MailUnsubscribe.query.get(uid)
    if record:
        db.session.delete(record)
        db.session.commit()
        flash(f'✅ {record.email} восстановлен', 'success')
    return redirect(url_for('admin.admin_unsubscribes'))


@bp.route('/admin/unsubscribes/export')
@require_admin
def admin_unsubscribes_export():
    """Экспорт списка отписавшихся в CSV."""
    from models import MailUnsubscribe
    from flask import Response
    import csv, io
    from datetime import datetime
    items = MailUnsubscribe.query.order_by(MailUnsubscribe.created_at.desc()).all()
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=';')
    writer.writerow(['Email', 'Причина', 'Дата'])
    for item in items:
        writer.writerow([item.email, item.reason or '', item.created_at.strftime('%d.%m.%Y %H:%M') if item.created_at else ''])
    buf.seek(0)
    ts = datetime.now().strftime('%Y%m%d')
    return Response('\ufeff' + buf.getvalue(),
                    mimetype='text/csv; charset=utf-8-sig',
                    headers={'Content-Disposition': f'attachment; filename=unsubscribes_{ts}.csv'})


# ── SSL-сертификаты (ls_ssl): реальное состояние и отзыв ─────────────────────
# Список читается из /etc/letsencrypt (быстро), живая проверка каждого домена — отдельным запросом
# (/admin/ssl/live.json): DNS, какой сертификат реально отдаёт сайт, доверие браузера, ответ сайта.
_SSL_LIVE_DIR = '/etc/letsencrypt/live'
_SSL_RENEW_DIR = '/etc/letsencrypt/renewal'
_SSL_REASONS = {
    'cessationofoperation': 'Сайт больше не работает',
    'superseded': 'Заменён другим сертификатом',
    'keycompromise': 'Закрытый ключ мог попасть к посторонним',
    'unspecified': 'Без причины',
}
_ssl_live_cache = {'at': None, 'data': None}
_NGX_ENABLED, _NGX_CONFD, _NGX_BACKUP_ROOT = '/etc/nginx/sites-enabled', '/etc/nginx/conf.d', '/root'


def _ssl_name_ok(name):
    import re
    return bool(name) and bool(re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,250}', name)) and '..' not in name


def _ssl_x509(path):
    """Данные сертификата через openssl: срок, издатель, отпечаток, домены."""
    import re
    info = {'ok': False}
    try:
        r = subprocess.run(['openssl', 'x509', '-in', path, '-noout', '-issuer', '-startdate', '-enddate',
                            '-serial', '-fingerprint', '-sha256', '-text'], capture_output=True, text=True, timeout=10)
    except Exception as e:
        info['error'] = str(e)
        return info
    if r.returncode != 0:
        info['error'] = (r.stderr or '').strip()[:200]
        return info
    out = r.stdout

    def _dt(key):
        m = re.search(rf'^{key}=(.+)$', out, re.M)
        if not m:
            return None
        try:
            return datetime.strptime(m.group(1).strip(), '%b %d %H:%M:%S %Y %Z').replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    info['not_before'], info['not_after'] = _dt('notBefore'), _dt('notAfter')
    m = re.search(r'^issuer=.*?CN\s*=\s*([^,\n]+)', out, re.M)
    info['issuer'] = m.group(1).strip() if m else ''
    m = re.search(r'^issuer=.*?O\s*=\s*([^,\n]+)', out, re.M)
    info['issuer_org'] = m.group(1).strip().strip('"') if m else ''
    m = re.search(r'^serial=(\S+)', out, re.M)
    info['serial'] = m.group(1).lower() if m else ''
    m = re.search(r'Fingerprint=([0-9A-Fa-f:]+)', out)
    info['fp'] = m.group(1).replace(':', '').lower() if m else ''
    info['domains'] = list(dict.fromkeys(re.findall(r'DNS:([^,\s]+)', out)))
    m = re.search(r'Public Key Algorithm:\s*(\S+)', out)
    alg = m.group(1) if m else ''
    info['key'] = 'ECDSA' if 'ec' in alg.lower() else ('RSA' if 'rsa' in alg.lower() else alg)
    info['ok'] = info['not_after'] is not None
    return info


def _ssl_nginx_refs():
    """Какие включённые сайты nginx подключают какой сертификат: {имя: [файлы]}."""
    import glob, re
    refs = {}
    files = glob.glob('/etc/nginx/sites-enabled/*') + glob.glob('/etc/nginx/conf.d/*.conf')
    for f in files:
        try:
            txt = open(os.path.realpath(f), encoding='utf-8', errors='replace').read()
        except OSError:
            continue
        for name in set(re.findall(r'/etc/letsencrypt/live/([^/\s;]+)/', txt)):
            refs.setdefault(name, []).append(os.path.basename(f))
    return refs


def _ssl_base_domain():
    try:
        return (ServerSetting.get('base_domain') or os.environ.get('BASE_DOMAIN') or 'up-360.ru').strip().lower()
    except Exception:
        return os.environ.get('BASE_DOMAIN', 'up-360.ru')


def _ssl_owner(domains, base):
    """Кому принадлежит сертификат: сайт, инстанс клиента, сервис или никто."""
    for d in domains:
        d = d.lower()
        if d in (base, 'www.' + base):
            return {'kind': 'site', 'label': 'Сайт и сервер лицензий'}
        if d.endswith('.' + base):
            sub = d[:-len(base) - 1]
            reg = Registration.query.filter_by(subdomain=sub).first()
            roots = {(ServerSetting.get('deploy_root') or '').strip(), os.environ.get('DEPLOY_ROOT', ''), '/opt/schoolplan'}
            inst = any(r and os.path.isdir(os.path.join(r, sub)) for r in roots)
            if reg:
                st = {'active': 'работает', 'deploying': 'разворачивается', 'failed': 'ошибка развёртывания',
                      'pending': 'ждёт одобрения', 'approved': 'одобрен'}.get(reg.status, reg.status or '')
                return {'kind': 'instance', 'label': reg.org_name or sub, 'sub': sub, 'status': st, 'reg_id': reg.id,
                        'has_dir': inst}
            if inst:
                return {'kind': 'instance', 'label': f'Инстанс {sub} (без регистрации)', 'sub': sub, 'status': '', 'has_dir': True}
    return None


def _ssl_timer():
    """Автопродление: таймер certbot или задание cron."""
    res = {'kind': '', 'active': False, 'next': None}
    try:
        r = subprocess.run(['systemctl', 'show', 'certbot.timer', '-p', 'ActiveState', '-p', 'NextElapseUSecRealtime',
                            '-p', 'LastTriggerUSec'], capture_output=True, text=True, timeout=5)
        kv = dict(l.split('=', 1) for l in r.stdout.splitlines() if '=' in l)
        if kv.get('ActiveState') == 'active':
            res.update(kind='systemd', active=True, next=kv.get('NextElapseUSecRealtime') or None,
                       last=kv.get('LastTriggerUSec') or None)
            return res
    except Exception:
        pass
    for f in ('/etc/cron.d/certbot',):
        if os.path.exists(f):
            res.update(kind='cron', active=True)
    return res


def _ssl_collect():
    base = _ssl_base_domain()
    refs = _ssl_nginx_refs()
    now = datetime.now(timezone.utc)
    certs = []
    names = sorted(n for n in (os.listdir(_SSL_LIVE_DIR) if os.path.isdir(_SSL_LIVE_DIR) else [])
                   if os.path.isdir(os.path.join(_SSL_LIVE_DIR, n)) and _ssl_name_ok(n))
    for n in names:
        x = _ssl_x509(os.path.join(_SSL_LIVE_DIR, n, 'cert.pem'))
        c = {'name': n, 'domains': x.get('domains') or [n], 'issuer': x.get('issuer', ''), 'issuer_org': x.get('issuer_org', ''),
             'key': x.get('key', ''), 'fp': x.get('fp', ''), 'serial': x.get('serial', ''), 'error': x.get('error', '')}
        if x.get('not_after'):
            c['expiry'] = x['not_after'].strftime('%d.%m.%Y')
            c['days_left'] = (x['not_after'] - now).days
            c['issued'] = x['not_before'].strftime('%d.%m.%Y') if x.get('not_before') else ''
            life = (x['not_after'] - x['not_before']).days if x.get('not_before') else 90
            c['life_pct'] = max(0, min(100, round(100 * c['days_left'] / max(life, 1))))
        else:
            c['expiry'], c['days_left'], c['issued'], c['life_pct'] = '?', None, '', 0
        c['nginx'] = refs.get(n, [])
        c['renew_conf'] = os.path.exists(os.path.join(_SSL_RENEW_DIR, n + '.conf'))
        c['owner'] = _ssl_owner(c['domains'], base)
        c['unused'] = not c['nginx'] and not c['owner']
        c['protected'] = bool(c['owner'] and c['owner']['kind'] == 'site')
        o = c['owner']                                     # сайт в nginx остался, а инстанса уже нет — можно убрать и отозвать
        c['unhook_ok'] = bool(c['nginx']) and not c['protected'] and (
            o is None or (o.get('kind') == 'instance' and not o.get('has_dir') and o.get('status') != 'работает'))
        certs.append(c)
    order = {True: 0, False: 1}
    certs.sort(key=lambda c: (order[c['days_left'] is not None and c['days_left'] <= 14], c['domains'][0] != base, c['name']))
    return certs, base


def _ssl_my_ips():
    ips = set()
    try:
        r = subprocess.run(['hostname', '-I'], capture_output=True, text=True, timeout=5)
        ips |= set(r.stdout.split())
    except Exception:
        pass
    try:
        v = (ServerSetting.get('server_ip') or '').strip()
        if v:
            ips.add(v)
    except Exception:
        pass
    try:
        from utils import _get_server_ip
        ips.add(_get_server_ip())
    except Exception:
        pass
    ips.discard('127.0.0.1')
    return ips


def _ssl_probe(domain, fp, my_ips):
    """Живая проверка домена: куда указывает DNS, какой сертификат отдаёт сайт, доверяет ли ему браузер."""
    import hashlib, http.client, socket, ssl, time
    res = {'domain': domain}
    t0 = time.monotonic()
    try:
        ips = sorted({a[4][0] for a in socket.getaddrinfo(domain, 443, proto=socket.IPPROTO_TCP)})
    except socket.gaierror:
        res.update(state='dns', text='Нет записи DNS')
        return res
    res['ips'] = ips
    res['here'] = bool(set(ips) & my_ips) if my_ips else None
    raw = ssl.create_default_context(); raw.check_hostname = False; raw.verify_mode = ssl.CERT_NONE
    try:
        with socket.create_connection((domain, 443), timeout=6) as s, raw.wrap_socket(s, server_hostname=domain) as t:
            der = t.getpeercert(True)
        res['served_fp'] = hashlib.sha256(der).hexdigest()
    except Exception as e:
        res.update(state='down', text='Сайт не отвечает по HTTPS', detail=str(e)[:160])
        return res
    res['same'] = bool(fp) and res['served_fp'] == fp
    try:
        with socket.create_connection((domain, 443), timeout=6) as s, ssl.create_default_context().wrap_socket(s, server_hostname=domain):
            pass
        res['trusted'] = True
    except ssl.SSLCertVerificationError as e:
        res['trusted'] = False
        res['detail'] = getattr(e, 'verify_message', '') or str(e)[:160]
    except Exception as e:
        res['trusted'] = None
        res['detail'] = str(e)[:160]
    try:
        hc = http.client.HTTPSConnection(domain, 443, timeout=6, context=raw)
        hc.request('HEAD', '/', headers={'User-Agent': 'up360-ssl-check'})
        res['http'] = hc.getresponse().status
        hc.close()
    except Exception:
        res['http'] = None
    res['ms'] = round((time.monotonic() - t0) * 1000)
    if res['same']:                                    # отдаёт наш сертификат — значит, домен ведёт сюда (в т.ч. через NAT)
        res['here'] = True
    if res['here'] is False:
        res.update(state='elsewhere', text='Домен указывает на другой сервер')
    elif not res['same']:
        res.update(state='other', text='Сайт отдаёт другой сертификат')
    elif res['trusted'] is False:
        res.update(state='untrusted', text='Браузер не доверяет')
    elif res['http'] and res['http'] >= 500:
        res.update(state='error', text=f'Сайт отвечает ошибкой {res["http"]}')
    else:
        res.update(state='ok', text='Работает')
    return res


def _ngx_blocks(s):
    """Верхнеуровневые блоки server { … } файла nginx: [(начало, конец)]. Скобки в комментариях пропускаются."""
    import re
    blocks, n = [], len(s)
    for m in re.finditer(r'(?m)^[ \t]*server[ \t]*\{', s):
        if blocks and m.start() < blocks[-1][1]:
            continue
        depth, j = 0, m.end() - 1
        while j < n:
            ch = s[j]
            if ch == '#':
                j = s.find('\n', j)
                j = n if j < 0 else j
                continue
            if ch == '{':
                depth += 1
            elif ch == '}':
                depth -= 1
                if depth == 0:
                    break
            j += 1
        blocks.append((m.start(), j + 1))
    return blocks


def _ssl_unhook(name, domains):
    """Убрать из nginx сайты домена удалённого инстанса: только блоки, где все server_name — этого сертификата.
    Копии файлов — в /root/nginx_backup_ssl_<время>. Если nginx -t не проходит — всё возвращается.
    Возвращает (список изменённых файлов, '') или (None, причина)."""
    import glob, re, shutil, time
    names = {d.lower() for d in domains} | {'www.' + d.lower() for d in domains}
    path = f'/etc/letsencrypt/live/{name}/'
    changed = []
    for f in sorted(glob.glob(os.path.join(_NGX_ENABLED, '*')) + glob.glob(os.path.join(_NGX_CONFD, '*.conf'))):
        real = os.path.realpath(f)
        try:
            s = open(real, encoding='utf-8').read()
        except OSError:
            continue
        if path not in s and not any(n in s for n in names):
            continue
        drop = []
        for a, b in _ngx_blocks(s):
            body = s[a:b]
            sn = set()
            for x in re.findall(r'(?m)^[ \t]*server_name\s+([^;]+);', body):
                sn |= set(x.lower().split())
            if path in body or (sn & names):
                if not sn or not sn <= names:
                    other = ', '.join(sorted(sn - names)) or 'без имени'
                    return None, f'в {os.path.basename(f)} блок с этим доменом обслуживает и другие ({other}) — его нужно править вручную'
                drop.append((a, b))
        if not drop:
            continue
        out, last = [], 0
        for a, b in drop:
            out.append(s[last:a]); out.append(f'# {name}: сайт убран со страницы сертификатов\n'); last = b
        out.append(s[last:])
        new = ''.join(out)
        changed.append({'f': f, 'real': real, 'old': s, 'new': new, 'empty': not _ngx_blocks(new),
                        'link': os.path.islink(f)})
    if not changed:
        return None, 'в nginx не найдено блоков этого домена'
    bdir = os.path.join(_NGX_BACKUP_ROOT, 'nginx_backup_ssl_' + time.strftime('%Y%m%d_%H%M%S'))
    os.makedirs(bdir, exist_ok=True)
    for c in changed:
        shutil.copy2(c['real'], os.path.join(bdir, os.path.basename(c['real'])))
        if c['empty'] and c['link']:
            os.unlink(c['f'])                              # отдельный сайт целиком — выключаем, файл в sites-available остаётся
        else:
            open(c['real'], 'w', encoding='utf-8').write(c['new'])
    t = subprocess.run(['nginx', '-t'], capture_output=True, text=True, timeout=30)
    if t.returncode != 0:
        for c in changed:
            if c['empty'] and c['link'] and not os.path.lexists(c['f']):
                os.symlink(c['real'], c['f'])
            else:
                open(c['real'], 'w', encoding='utf-8').write(c['old'])
        return None, 'nginx -t не прошёл, всё возвращено: ' + (t.stderr or '')[-200:]
    subprocess.run(['systemctl', 'reload', 'nginx'], capture_output=True, timeout=30)
    security_log.warning(f'[SSL] unhook {name}: {", ".join(os.path.basename(c["f"]) for c in changed)}, копия {bdir}')
    return [os.path.basename(c['f']) + (' (выключен)' if c['empty'] and c['link'] else '') for c in changed], ''


@bp.route('/admin/ssl')
@require_admin
def admin_ssl():
    """Страница SSL-сертификатов: всё, что лежит в /etc/letsencrypt, с хозяином и подключением в nginx."""
    certs, base = [], ''
    err = ''
    try:
        certs, base = _ssl_collect()
    except Exception as e:
        log.error(f'[SSL] {e}', exc_info=True)
        err = str(e)
    timer = _ssl_timer()
    soon = [c for c in certs if c['days_left'] is not None and c['days_left'] <= 30]
    nearest = min((c for c in certs if c['days_left'] is not None), key=lambda c: c['days_left'], default=None)
    stats = {'total': len(certs), 'soon': len(soon), 'expired': sum(1 for c in certs if (c['days_left'] or 0) < 0),
             'unused': sum(1 for c in certs if c['unused']), 'nearest': nearest}
    return render_template('admin_ssl.html', certs=certs, stats=stats, timer=timer, base=base, err=err,
                           reasons=_SSL_REASONS, op_email=(ServerSetting.get('operator_email') or f'support@{base or "up-360.ru"}'))


@bp.route('/admin/ssl/live.json')
@require_admin
def admin_ssl_live():
    """Живая проверка всех сертификатов (параллельно, результат кэшируется на минуту)."""
    from concurrent.futures import ThreadPoolExecutor
    now = datetime.now(timezone.utc)
    if (request.args.get('fresh') != '1' and _ssl_live_cache['at']
            and (now - _ssl_live_cache['at']).total_seconds() < 60):
        return jsonify(_ssl_live_cache['data'])
    certs, _base = _ssl_collect()
    ips = _ssl_my_ips()
    jobs = [(c['name'], c['domains'][0], c['fp']) for c in certs]
    with ThreadPoolExecutor(max_workers=8) as ex:
        res = list(ex.map(lambda j: (j[0], _ssl_probe(j[1], j[2], ips)), jobs))
    # внешний IP сервера = IP доменов, которые отдают наш же сертификат (сервер может стоять за NAT)
    public = {ip for _n, r in res if r.get('same') for ip in (r.get('ips') or [])}
    for _n, r in res:
        if r.get('state') == 'elsewhere' and public & set(r.get('ips') or []):
            r['here'] = True
            r.update(state='other', text='Сайт отдаёт другой сертификат')
    data = {'checked_at': now.astimezone().strftime('%H:%M:%S'), 'items': {n: r for n, r in res}, 'server_ips': sorted(ips),
            'public_ips': sorted(public)}
    _ssl_live_cache.update(at=now, data=data)
    return jsonify(data)


@bp.route('/admin/ssl/renew/<name>', methods=['POST'])
@require_admin
def admin_ssl_renew(name):
    """Принудительное обновление сертификата."""
    if not _csrf_check():
        flash('CSRF ошибка', 'danger')
        return redirect(url_for('admin.admin_ssl'))
    if not _ssl_name_ok(name) or not os.path.isdir(os.path.join(_SSL_LIVE_DIR, name)):
        flash('Недопустимое имя сертификата', 'danger')
        return redirect(url_for('admin.admin_ssl'))
    try:
        result = subprocess.run(['certbot', 'renew', '--cert-name', name, '--force-renewal', '--non-interactive'],
                                capture_output=True, text=True, timeout=180)
        if result.returncode == 0:
            subprocess.run(['systemctl', 'reload', 'nginx'], capture_output=True, timeout=30)
            _ssl_live_cache['at'] = None
            flash(f'Сертификат {name} перевыпущен, nginx перечитал настройки', 'success')
            security_log.info(f'[SSL] renew {name} by {session.get("admin_username", "admin")}')
        else:
            flash(f'Не удалось перевыпустить {name}: {(result.stderr or result.stdout)[-300:]}', 'danger')
    except Exception as e:
        flash(f'Ошибка: {e}', 'danger')
    return redirect(url_for('admin.admin_ssl'))


@bp.route('/admin/ssl/obtain', methods=['POST'])
@require_admin
def admin_ssl_obtain():
    """Получение нового сертификата для домена."""
    if not _csrf_check():
        flash('CSRF ошибка', 'danger')
        return redirect(url_for('admin.admin_ssl'))
    import re
    domain = request.form.get('domain', '').strip().lower()
    email = request.form.get('email', '').strip() or (ServerSetting.get('operator_email') or 'support@up-360.ru')
    if not domain or not re.fullmatch(r'[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+', domain):
        flash('Недопустимый домен', 'danger')
        return redirect(url_for('admin.admin_ssl'))
    if not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', email):
        flash('Недопустимый email', 'danger')
        return redirect(url_for('admin.admin_ssl'))
    try:
        result = subprocess.run(['certbot', '--nginx', '-d', domain, '--non-interactive', '--agree-tos', '-m', email],
                                capture_output=True, text=True, timeout=180)
        if result.returncode == 0:
            _ssl_live_cache['at'] = None
            flash(f'Сертификат для {domain} получен', 'success')
            security_log.info(f'[SSL] obtain {domain} by {session.get("admin_username", "admin")}')
        else:
            flash(f'Не удалось получить сертификат: {(result.stderr or result.stdout)[-300:]}', 'danger')
    except Exception as e:
        flash(f'Ошибка: {e}', 'danger')
    return redirect(url_for('admin.admin_ssl'))


@bp.route('/admin/ssl/revoke/<name>', methods=['POST'])
@require_admin
def admin_ssl_revoke(name):
    """Отзыв сертификата в Let's Encrypt и удаление его файлов с сервера."""
    if not _csrf_check():
        flash('CSRF ошибка', 'danger')
        return redirect(url_for('admin.admin_ssl'))
    if not _ssl_name_ok(name) or not os.path.isdir(os.path.join(_SSL_LIVE_DIR, name)):
        flash('Недопустимое имя сертификата', 'danger')
        return redirect(url_for('admin.admin_ssl'))
    if request.form.get('confirm', '').strip().lower() != name.lower():
        flash('Для отзыва введите имя сертификата точно', 'danger')
        return redirect(url_for('admin.admin_ssl'))
    reason = request.form.get('reason', 'cessationofoperation')
    if reason not in _SSL_REASONS:
        reason = 'unspecified'
    base = _ssl_base_domain()
    x = _ssl_x509(os.path.join(_SSL_LIVE_DIR, name, 'cert.pem'))
    doms = [d.lower() for d in (x.get('domains') or [name])]
    if base in doms or 'www.' + base in doms:
        flash('Сертификат основного сайта отозвать отсюда нельзя — сайт и админка перестанут открываться', 'danger')
        return redirect(url_for('admin.admin_ssl'))
    refs = _ssl_nginx_refs().get(name, [])
    unhooked = []
    if refs:
        cert = next((c for c in _ssl_collect()[0] if c['name'] == name), None)
        if request.form.get('unhook') != '1' or not cert or not cert.get('unhook_ok'):
            who = cert['owner']['label'] if cert and cert.get('owner') else ''
            flash(f'Сертификат подключён в nginx ({", ".join(refs)})' + (f' и принадлежит работающему сайту «{who}»' if who else '')
                  + '. Отзыв отменён: после удаления файлов nginx не запустится.', 'danger')
            return redirect(url_for('admin.admin_ssl'))
        unhooked, why = _ssl_unhook(name, doms)
        if unhooked is None:
            flash(f'Не удалось убрать {name} из nginx: {why}. Сертификат не отозван.', 'danger')
            return redirect(url_for('admin.admin_ssl'))
        left = _ssl_nginx_refs().get(name, [])
        if left:
            flash(f'Сертификат ещё упоминается в nginx ({", ".join(left)}). Сертификат не отозван.', 'danger')
            return redirect(url_for('admin.admin_ssl'))
    try:
        result = subprocess.run(['certbot', 'revoke', '--cert-name', name, '--reason', reason,
                                 '--delete-after-revoke', '--non-interactive'],
                                capture_output=True, text=True, timeout=180)
        out = (result.stderr or '') + (result.stdout or '')
        if result.returncode == 0:
            _ssl_live_cache['at'] = None
            flash(f'Сертификат {name} отозван ({_SSL_REASONS[reason].lower()}) и удалён с сервера'
                  + (f'; из nginx убрано: {", ".join(unhooked)}' if unhooked else ''), 'success')
            security_log.warning(f'[SSL] revoke {name} reason={reason} by {session.get("admin_username", "admin")}')
        elif 'already revoked' in out.lower():
            subprocess.run(['certbot', 'delete', '--cert-name', name, '--non-interactive'], capture_output=True, timeout=60)
            _ssl_live_cache['at'] = None
            flash(f'Сертификат {name} уже был отозван — файлы удалены с сервера', 'success')
        else:
            flash(f'Не удалось отозвать {name}: {out[-300:]}' + (f' (из nginx уже убрано: {", ".join(unhooked)})' if unhooked else ''), 'danger')
    except Exception as e:
        flash(f'Ошибка: {e}', 'danger')
    return redirect(url_for('admin.admin_ssl'))


@bp.route('/admin/security')
def admin_security():
    """Страница безопасности — заблокированные IP."""
    if not session.get('admin_logged_in'):
        return redirect(url_for('admin.admin_login'))
    from security import _failed_attempts, _blocked_ips, _lock, BRUTE_MAX_ATTEMPTS, BRUTE_BLOCK_TIME, BRUTE_WINDOW
    import subprocess, time
    blocked = get_blocked_ips()

    # Подозрительные IP (есть попытки но ещё не заблокированы)
    now = time.time()
    suspicious = []
    with _lock:
        for ip, attempts in _failed_attempts.items():
            recent = [t for t in attempts if now - t < BRUTE_WINDOW]
            if recent and ip not in _blocked_ips:
                suspicious.append({
                    'ip': ip,
                    'attempts': len(recent),
                    'last_seen': int(now - max(recent)),
                })
    suspicious.sort(key=lambda x: x['attempts'], reverse=True)

    # Fail2ban статистика
    fail2ban_status = []
    try:
        # Получаем список всех jail динамически
        r_list = subprocess.run(
            ['fail2ban-client', 'status'],
            capture_output=True, text=True, timeout=5
        )
        jails = []
        for line in r_list.stdout.splitlines():
            if 'Jail list' in line:
                jails = [j.strip() for j in line.split(':')[-1].split(',') if j.strip()]
        if not jails:
            jails = ['sshd', 'nginx-limit-req', 'nginx-auth', 'nginx-botsearch']
        for jail in jails:
            r = subprocess.run(
                ['fail2ban-client', 'status', jail],
                capture_output=True, text=True, timeout=5
            )
            if r.returncode == 0:
                banned = 0
                total = 0
                currently_failed = 0
                total_failed = 0
                banned_ips = []
                for line in r.stdout.splitlines():
                    if 'Currently banned' in line:
                        try: banned = int(line.split(':')[-1].strip())
                        except: pass
                    if 'Total banned' in line:
                        try: total = int(line.split(':')[-1].strip())
                        except: pass
                    if 'Currently failed' in line:
                        try: currently_failed = int(line.split(':')[-1].strip())
                        except: pass
                    if 'Total failed' in line:
                        try: total_failed = int(line.split(':')[-1].strip())
                        except: pass
                    if 'Banned IP list' in line:
                        ips = line.split(':')[-1].strip()
                        banned_ips = [ip.strip() for ip in ips.split() if ip.strip()]
                fail2ban_status.append({
                    'jail': jail,
                    'banned': banned,
                    'total': total,
                    'currently_failed': currently_failed,
                    'total_failed': total_failed,
                    'banned_ips': banned_ips[:5],  # первые 5 IP
                })
    except Exception:
        pass

    # Параметры защиты
    security_params = {
        'max_attempts': BRUTE_MAX_ATTEMPTS,
        'block_time': BRUTE_BLOCK_TIME // 60,
        'window': BRUTE_WINDOW // 60,
    }

    return render_template('admin_security.html',
        blocked=blocked,
        suspicious=suspicious,
        fail2ban_status=fail2ban_status,
        security_params=security_params,
    )


@bp.route('/admin/security/unblock/<ip>', methods=['POST'])
def admin_unblock_ip(ip):
    """Разблокировать IP вручную."""
    if not session.get('admin_logged_in'):
        return redirect(url_for('admin.admin_login'))
    from security import _blocked_ips, _failed_attempts, _lock
    with _lock:
        _blocked_ips.pop(ip, None)
        _failed_attempts.pop(ip, None)
    flash(f'IP {ip} разблокирован', 'success')


@bp.route('/admin/security/rotate-key', methods=['POST'])
def admin_rotate_encryption_key():
    """Ротация ключа шифрования сообщений на License Server.
    Расшифровывает все сообщения старым ключом, генерирует новый,
    зашифровывает новым. Перед операцией создаёт бэкап БД.
    """
    if not session.get('admin_logged_in'):
        return redirect(url_for('admin.admin_login'))
    if not _csrf_check():
        flash('CSRF ошибка', 'danger')
        return redirect(url_for('admin.admin_security'))
    import shutil, time
    from crypto_utils import _get_fernet, _get_or_create_encryption_key, ENC_PREFIX, decrypt_text, encrypt_text
    from cryptography.fernet import Fernet
    from extensions import db
    from models import FeedbackMessage

    try:
        # 1. Бэкап БД перед ротацией
        instance_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'instance')
        instance_dir = os.path.normpath(instance_dir)
        db_path = os.path.join(instance_dir, 'license_server.db')
        backup_path = os.path.join(instance_dir, f'license_server.db.bak_keyrotation_{int(time.time())}')
        shutil.copy2(db_path, backup_path)
        log.info(f'[KEY_ROTATION] DB backup: {backup_path}')

        # 2. Читаем все зашифрованные сообщения и расшифровываем старым ключом
        msgs = FeedbackMessage.query.all()
        plaintexts = {}
        for m in msgs:
            # После load event body уже расшифрован в памяти
            plaintexts[m.id] = m.body

        # 3. Генерируем новый ключ
        new_key = Fernet.generate_key()
        new_fernet = Fernet(new_key)

        # 4. Перешифровываем все сообщения новым ключом через прямой SQL
        count = 0
        for m in msgs:
            plaintext = plaintexts.get(m.id, '')
            if plaintext:
                new_encrypted = ENC_PREFIX + new_fernet.encrypt(plaintext.encode('utf-8')).decode('ascii')
                db.session.execute(
                    db.text('UPDATE feedback_messages SET body = :body WHERE id = :id'),
                    {'body': new_encrypted, 'id': m.id}
                )
                count += 1
        db.session.commit()

        # 5. Сохраняем новый ключ
        key_file = os.path.join(instance_dir, '.encryption_key')
        key_bak = os.path.join(instance_dir, f'.encryption_key.bak_{int(time.time())}')
        if os.path.exists(key_file):
            shutil.copy2(key_file, key_bak)
        with open(key_file, 'wb') as f:
            f.write(new_key)
        os.chmod(key_file, 0o600)

        # 6. Сбрасываем кэш Fernet в crypto_utils
        import crypto_utils
        crypto_utils._fernet = None

        log.info(f'[KEY_ROTATION] Успешно перешифровано {count} сообщений')
        flash(f'✅ Ключ шифрования обновлён. Перешифровано сообщений: {count}. Бэкап БД: {os.path.basename(backup_path)}', 'success')
    except Exception as e:
        log.error(f'[KEY_ROTATION] Ошибка: {e}', exc_info=True)
        flash(f'❌ Ошибка ротации ключа: {e}', 'danger')

    return redirect(url_for('admin.admin_security'))
    return redirect(url_for('admin.admin_security'))


@bp.route('/admin/updates/release/sign', methods=['POST'])
def admin_sign_release():
    """Подписывает указанный (или текущий) релизный архив."""
    if not session.get('admin_logged_in'):
        return redirect(url_for('admin.admin_login'))
    fname = request.form.get('filename', '').strip()
    if fname:
        # Защита от directory traversal — разрешён только базовое имя файла
        fname = os.path.basename(fname)
    else:
        from utils import _get_release_file, _load_release
        rel = _load_release()
        fname = _get_release_file(rel.get('version', ''))
    if not fname:
        flash('Файл релиза не найден', 'danger')
        return redirect(url_for('admin.admin_updates_release'))
    filepath = os.path.join(RELEASES_DIR, fname)
    if not os.path.isfile(filepath):
        flash(f'Файл {fname} не найден на диске', 'danger')
        return redirect(url_for('admin.admin_updates_release'))
    secret = get_release_secret()
    if not secret:
        flash('RELEASE_SECRET не настроен в настройках', 'danger')
        return redirect(url_for('admin.admin_updates_release'))
    try:
        sign_release(filepath, secret)
        from release_sign import sign as _ed_sign
        _ed_sign(filepath)
        sha = compute_sha256(filepath)
        flash(f'✅ Релиз подписан. SHA256: {sha[:32]}...', 'success')
    except Exception as e:
        flash(f'Ошибка подписи: {e}', 'danger')
    return redirect(url_for('admin.admin_updates_release'))


@bp.route('/admin/updates/release/verify', methods=['POST'])
def admin_verify_release():
    """Верифицирует подпись текущего релизного архива."""
    if not session.get('admin_logged_in'):
        return redirect(url_for('admin.admin_login'))
    from utils import _get_release_file, _load_release
    rel = _load_release()
    fname = _get_release_file(rel.get('version', ''))
    if not fname:
        return jsonify({'ok': False, 'error': 'Файл релиза не найден'})
    filepath = os.path.join(RELEASES_DIR, fname)
    secret = get_release_secret()
    if not secret:
        return jsonify({'ok': False, 'error': 'RELEASE_SECRET не настроен'})
    ok, msg = verify_release(filepath, secret)
    return jsonify({'ok': ok, 'message': msg,
                    'sha256': compute_sha256(filepath)[:32] + '...'})


# ──────────────────────────────────────────────────────────────────────────
#  SEO — управление meta-тегами лендинга
# ──────────────────────────────────────────────────────────────────────────

_SEO_DEFAULTS = {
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


@bp.route('/admin/seo', methods=['GET', 'POST'])
@require_admin
def admin_seo():
    if request.method == 'POST':
        for key in _SEO_DEFAULTS.keys():
            if key in request.form:
                val = (request.form.get(key) or '').strip()
                if key in ('yandex_verification', 'google_verification'):
                    m = _re_seo.search(r'content="([^"]+)"', val)          # вставили весь тег — берём код
                    val = m.group(1) if m else val
                SeoSettings.set(key, val)
        flash('SEO-настройки сохранены', 'success')
        return redirect(url_for('admin.admin_seo', tab=request.form.get('_tab') or None))

    tab = request.args.get('tab') or 'editor'
    if tab not in ('editor', 'checks', 'stats', 'files'):
        tab = 'editor'
    saved = SeoSettings.get_all()
    seo = {k: saved.get(k) or v for k, v in _SEO_DEFAULTS.items()}

    stats = PageView.daily_stats(days=14)
    today_visits = PageView.today_count()
    total_visits = PageView.total_count()

    conv_stats = []
    try:
        from sqlalchemy import func
        import datetime as _dt
        since = utcnow() - _dt.timedelta(days=14)
        reg_rows = (db.session.query(func.date(Registration.created_at).label('day'), func.count(Registration.id).label('regs'))
                    .filter(Registration.created_at >= since).group_by(func.date(Registration.created_at)).all())
        regs_by_day = {str(r.day): r.regs for r in reg_rows}
        total_regs_period = sum(regs_by_day.values())
        total_visits_period = sum(s['unique'] for s in stats)
        conv_rate = round(total_regs_period / total_visits_period * 100, 1) if total_visits_period else 0
        for s in stats:
            regs = regs_by_day.get(str(s['day']), 0)
            conv_stats.append({'day': s['day'], 'visits': s['unique'], 'regs': regs,
                               'rate': round(regs / s['unique'] * 100, 1) if s['unique'] else 0})
    except Exception:
        conv_rate = total_regs_period = total_visits_period = 0

    import os as _os, time as _time
    robots_custom = ServerSetting.get('robots_txt_custom', '')
    og_path = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), '..', 'static', 'og-image.png')
    og_image_exists = _os.path.exists(og_path)
    cache_bust = int(_os.path.getmtime(og_path)) if og_image_exists else 0
    sitemap_custom = ServerSetting.get('sitemap_xml_custom', '')
    base_domain = ServerSetting.get('base_domain', 'up-360.ru')
    robots_actual = robots_custom or (f"User-agent: *\nAllow: /\nAllow: /register\nAllow: /legal/\n\nDisallow: /admin/\n"
                                      f"Disallow: /api/\nDisallow: /metrics\n\nSitemap: https://{base_domain}/sitemap.xml")
    sitemap_actual = sitemap_custom or build_sitemap_xml(base_domain)
    audit = _seo_audit() if tab == 'checks' else None

    return render_template('admin_seo.html', bot_reasons=_pv_bot_reasons(), seo=seo, tab=tab, audit=audit, recommend=SEO_RECOMMEND, limits=SEO_LIMITS,
                           base_domain=base_domain,
                           stats=stats, today_visits=today_visits, total_visits=total_visits,
                           conv_stats=conv_stats, conv_rate=conv_rate,
                           total_regs_period=total_regs_period, total_visits_period=total_visits_period,
                           robots_custom=robots_actual, sitemap_custom=sitemap_actual,
                           robots_is_custom=bool(robots_custom), sitemap_is_custom=bool(sitemap_custom),
                           og_image_exists=og_image_exists, cache_bust=cache_bust)


@bp.route('/admin/seo/og-image', methods=['POST'])
@require_admin
def admin_seo_og_image_upload():
    """Загрузка OG-изображения для соцсетей (1200x630)."""
    import os
    from flask import current_app
    if not _csrf_check():
        flash('CSRF ошибка', 'danger')
        return redirect(url_for('admin.admin_seo'))
    f = request.files.get('og_image')
    if not f or not f.filename:
        flash('Файл не выбран', 'warning')
        return redirect(url_for('admin.admin_seo'))
    ext = f.filename.rsplit('.', 1)[-1].lower()
    if ext not in ('png', 'jpg', 'jpeg', 'webp'):
        flash('Поддерживаются: PNG, JPG, WEBP', 'danger')
        return redirect(url_for('admin.admin_seo'))
    static_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'static')
    save_path = os.path.join(static_dir, 'og-image.png')
    try:
        from PIL import Image
        import io
        img = Image.open(f.stream)
        img = img.convert('RGB')
        img = img.resize((1200, 630), Image.LANCZOS)
        img.save(save_path, 'PNG', optimize=True)
        flash('✅ OG-изображение загружено (1200×630px)', 'success')
    except ImportError:
        # Без Pillow — просто сохраняем как есть
        f.seek(0)
        f.save(save_path)
        flash('✅ OG-изображение загружено', 'success')
    except Exception as e:
        flash(f'❌ Ошибка: {e}', 'danger')
    return redirect(url_for('admin.admin_seo'))


@bp.route('/admin/seo/robots', methods=['POST'])
@require_admin
def admin_seo_robots_save():
    """Сохранение кастомного robots.txt."""
    if not _csrf_check():
        flash('CSRF ошибка', 'danger')
        return redirect(url_for('admin.admin_seo'))
    from models import ServerSetting
    content = request.form.get('robots_txt', '').strip()
    ServerSetting.set('robots_txt_custom', content, 'seo')
    flash('✅ robots.txt сохранён', 'success')
    return redirect(url_for('admin.admin_seo') + '#robots-editor')


@bp.route('/admin/seo/sitemap', methods=['POST'])
@require_admin
def admin_seo_sitemap_save():
    """Сохранение кастомного sitemap.xml."""
    if not _csrf_check():
        flash('CSRF ошибка', 'danger')
        return redirect(url_for('admin.admin_seo'))
    from models import ServerSetting
    content = request.form.get('sitemap_xml', '').strip()
    ServerSetting.set('sitemap_xml_custom', content, 'seo')
    flash('✅ sitemap.xml сохранён', 'success')
    return redirect(url_for('admin.admin_seo') + '#sitemap-editor')


# ──────────────────────────────────────────────────────────────────────────
#  Блог — управление статьями
# ──────────────────────────────────────────────────────────────────────────

def _slugify(text):
    import re
    text = text.lower().strip()
    translit = {
        'а':'a','б':'b','в':'v','г':'g','д':'d','е':'e','ё':'e','ж':'zh','з':'z',
        'и':'i','й':'y','к':'k','л':'l','м':'m','н':'n','о':'o','п':'p','р':'r',
        'с':'s','т':'t','у':'u','ф':'f','х':'h','ц':'ts','ч':'ch','ш':'sh','щ':'sch',
        'ъ':'','ы':'y','ь':'','э':'e','ю':'yu','я':'ya',' ':'-','_':'-',
    }
    result = ''.join(translit.get(c, c) for c in text)
    result = re.sub(r'[^a-z0-9\-]', '', result)
    result = re.sub(r'-+', '-', result).strip('-')
    return result or 'post'


@bp.route('/admin/blog')
@require_admin
def admin_blog():
    posts = BlogPost.query.order_by(BlogPost.created_at.desc()).all()
    return render_template('admin_blog.html', posts=posts)


@bp.route('/admin/blog/create', methods=['GET', 'POST'])
@require_admin
def admin_blog_create():
    if request.method == 'POST':
        f = request.form
        title = f.get('title', '').strip()
        slug = f.get('slug', '').strip() or _slugify(title)

        existing = BlogPost.query.filter_by(slug=slug).first()
        if existing:
            flash(f'Статья с адресом /blog/{slug} уже существует', 'error')
            return render_template('admin_blog_form.html', post=None)

        post = BlogPost(
            slug=slug,
            title=title,
            excerpt=f.get('excerpt', '').strip(),
            content=f.get('content', '').strip(),
            cover_emoji=f.get('cover_emoji', '📘').strip() or '📘',
            cover_image=f.get('cover_image', '').strip() or None,
            meta_title=f.get('meta_title', '').strip() or None,
            meta_description=f.get('meta_description', '').strip() or None,
            keywords=f.get('keywords', '').strip() or None,
            is_published=(f.get('is_published') == 'on'),
        )
        db.session.add(post)
        db.session.commit()
        flash(f'Статья "{title}" создана', 'success')
        return redirect(url_for('admin.admin_blog'))

    return render_template('admin_blog_form.html', post=None)


@bp.route('/admin/blog/<int:id>/edit', methods=['GET', 'POST'])
@require_admin
def admin_blog_edit(id):
    post = BlogPost.query.get_or_404(id)
    if request.method == 'POST':
        f = request.form
        post.title = f.get('title', '').strip()
        post.slug = f.get('slug', '').strip() or _slugify(post.title)
        post.excerpt = f.get('excerpt', '').strip()
        post.content = f.get('content', '').strip()
        post.cover_emoji = f.get('cover_emoji', '📘').strip() or '📘'
        post.cover_image = f.get('cover_image', '').strip() or None
        post.meta_title = f.get('meta_title', '').strip() or None
        post.meta_description = f.get('meta_description', '').strip() or None
        post.keywords = f.get('keywords', '').strip() or None
        post.is_published = (f.get('is_published') == 'on')
        db.session.commit()
        flash(f'Статья "{post.title}" обновлена', 'success')
        return redirect(url_for('admin.admin_blog'))

    return render_template('admin_blog_form.html', post=post)


def _link_token_ok():
    """Дополнительная проверка CSRF-токена POST-формы."""
    import hmac as _h
    exp = session.get('csrf_token') or ''
    got = request.form.get('_csrf_token', '') or request.form.get('csrf_token', '')
    return bool(exp) and _h.compare_digest(got, exp)


@bp.route('/admin/blog/<int:id>/delete', methods=['POST'])
@require_admin
def admin_blog_delete(id):
    if not _link_token_ok():
        flash('Ссылка устарела — обновите страницу и повторите', 'warning')
        return redirect(url_for('admin.admin_blog'))
    post = BlogPost.query.get_or_404(id)
    title = post.title
    db.session.delete(post)
    db.session.commit()
    flash(f'Статья "{title}" удалена', 'success')
    return redirect(url_for('admin.admin_blog'))


@bp.route('/admin/blog/<int:id>/toggle', methods=['POST'])
@require_admin
def admin_blog_toggle(id):
    if not _link_token_ok():
        flash('Ссылка устарела — обновите страницу и повторите', 'warning')
        return redirect(url_for('admin.admin_blog'))
    post = BlogPost.query.get_or_404(id)
    post.is_published = not post.is_published
    db.session.commit()
    return redirect(url_for('admin.admin_blog'))


@bp.route('/admin/blog/upload-image', methods=['POST'])
@require_admin
def admin_blog_upload_image():
    """Загрузка обложки для статьи блога. Возвращает JSON с путём к файлу."""
    file = request.files.get('image')
    if not file or not file.filename:
        return {'error': 'no file'}, 400

    ext = file.filename.rsplit('.', 1)[-1].lower()
    if ext not in ('jpg', 'jpeg', 'png', 'webp', 'gif'):
        return {'error': 'invalid extension'}, 400

    import secrets, os as _os
    filename = f'{secrets.token_hex(8)}.{ext}'
    save_dir = _os.path.join(_os.path.dirname(__file__), '..', 'static', 'blog')
    _os.makedirs(save_dir, exist_ok=True)
    file.save(_os.path.join(save_dir, filename))

    return {'path': f'/static/blog/{filename}'}


@bp.route('/admin/attachments/<int:aid>')
@require_admin
def admin_attachment_download(aid):
    """Скачивание вложения к обращению (для админа)."""
    from flask import send_from_directory
    att = FeedbackAttachment.query.get_or_404(aid)
    upload_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               'uploads', 'feedback')
    return send_from_directory(upload_dir, att.stored_name,
                                download_name=att.filename, as_attachment=True)


# ──────────────────────────────────────────────────────────────────────────
#  Отзывы клиентов для лендинга
# ──────────────────────────────────────────────────────────────────────────

@bp.route('/admin/testimonials')
@require_admin
def admin_testimonials():
    items = Testimonial.query.order_by(Testimonial.sort_order.asc(), Testimonial.created_at.desc()).all()
    return render_template('admin_testimonials.html', items=items)


@bp.route('/admin/testimonials/create', methods=['GET', 'POST'])
@require_admin
def admin_testimonial_create():
    if request.method == 'POST':
        f = request.form
        t = Testimonial(
            org_name=f.get('org_name', '').strip(),
            person_name=f.get('person_name', '').strip() or None,
            institution_type=f.get('institution_type', '') or None,
            text=f.get('text', '').strip(),
            rating=int(f.get('rating', 5)),
            avatar_emoji=f.get('avatar_emoji', '🏫').strip() or '🏫',
            sort_order=int(f.get('sort_order', 0) or 0),
            is_published=(f.get('is_published') == 'on'),
        )
        db.session.add(t)
        db.session.commit()
        _save_testimonial_logo(t, request.files.get('logo'))
        flash(f'Отзыв от "{t.org_name}" создан', 'success')
        return redirect(url_for('admin.admin_testimonials'))

    return render_template('admin_testimonial_form.html', item=None)


@bp.route('/admin/testimonials/<int:id>/edit', methods=['GET', 'POST'])
@require_admin
def admin_testimonial_edit(id):
    t = Testimonial.query.get_or_404(id)
    if request.method == 'POST':
        f = request.form
        t.org_name = f.get('org_name', '').strip()
        t.person_name = f.get('person_name', '').strip() or None
        t.institution_type = f.get('institution_type', '') or None
        t.text = f.get('text', '').strip()
        t.rating = int(f.get('rating', 5))
        t.avatar_emoji = f.get('avatar_emoji', '🏫').strip() or '🏫'
        t.sort_order = int(f.get('sort_order', 0) or 0)
        t.is_published = (f.get('is_published') == 'on')
        if f.get('remove_logo') == 'on':
            _delete_testimonial_logo(t)
        db.session.commit()
        _save_testimonial_logo(t, request.files.get('logo'))
        flash(f'Отзыв от "{t.org_name}" обновлён', 'success')
        return redirect(url_for('admin.admin_testimonials'))

    return render_template('admin_testimonial_form.html', item=t)


@bp.route('/admin/testimonials/<int:id>/delete', methods=['POST'])
@require_admin
def admin_testimonial_delete(id):
    if not _link_token_ok():
        flash('Ссылка устарела — обновите страницу и повторите', 'warning')
        return redirect(url_for('admin.admin_testimonials'))
    t = Testimonial.query.get_or_404(id)
    org = t.org_name
    db.session.delete(t)
    db.session.commit()
    flash(f'Отзыв от "{org}" удалён', 'success')
    return redirect(url_for('admin.admin_testimonials'))


@bp.route('/admin/testimonials/<int:id>/toggle', methods=['POST'])
@require_admin
def admin_testimonial_toggle(id):
    if not _link_token_ok():
        flash('Ссылка устарела — обновите страницу и повторите', 'warning')
        return redirect(url_for('admin.admin_testimonials'))
    t = Testimonial.query.get_or_404(id)
    t.is_published = not t.is_published
    db.session.commit()
    return redirect(url_for('admin.admin_testimonials'))


def _save_testimonial_logo(t, file_obj):
    """Сохраняет загруженный логотип отзыва."""
    if not file_obj or not file_obj.filename:
        return
    from werkzeug.utils import secure_filename
    import secrets as _secrets

    filename = secure_filename(file_obj.filename)
    ext = filename.rsplit('.', 1)[-1].lower() if '.' in filename else ''
    if ext not in {'png', 'jpg', 'jpeg', 'svg', 'webp'}:
        return

    static_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               'static', 'testimonials')
    os.makedirs(static_dir, exist_ok=True)

    # Удаляем старый логотип, если есть
    _delete_testimonial_logo(t)

    stored_name = f'{t.id}_{_secrets.token_hex(6)}.{ext}'
    file_obj.save(os.path.join(static_dir, stored_name))
    t.logo_filename = stored_name
    db.session.commit()


def _delete_testimonial_logo(t):
    """Удаляет файл логотипа отзыва, если он есть."""
    if not t.logo_filename:
        return
    static_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               'static', 'testimonials')
    path_ = os.path.join(static_dir, t.logo_filename)
    if os.path.exists(path_):
        try:
            os.remove(path_)
        except Exception:
            log.debug("suppressed exception", exc_info=True)
    t.logo_filename = None


@bp.route('/admin/instances/<int:rid>/cancel-deletion', methods=['POST'])
@require_admin
def admin_instance_cancel_deletion(rid):
    """Отменяет запрос на удаление данных (152-ФЗ) для регистрации."""
    reg = Registration.query.get_or_404(rid)
    reg.deletion_requested_at = None
    db.session.commit()
    flash(f'Запрос на удаление для {reg.subdomain} отменён', 'success')
    return redirect(url_for('admin.admin_instances'))


@bp.route('/admin/instances/<int:rid>/institution-type', methods=['POST'])
@require_admin
def admin_instance_institution_type(rid):
    """Меняет тип учреждения (СПО/вуз) — обновляет терминологию интерфейса."""
    import sqlite3
    reg = Registration.query.get_or_404(rid)
    new_type = request.form.get('institution_type', '')
    if new_type not in ('spo', 'vuz'):
        flash('Некорректный тип учреждения', 'danger')
        return redirect(url_for('admin.admin_instances'))

    old_type = reg.institution_type
    reg.institution_type = new_type
    db.session.commit()

    # Обновляем SystemSetting в БД самого инстанса
    deploy_root = os.environ.get('DEPLOY_ROOT', '/opt/schoolplan')
    school_db = os.path.join(deploy_root, reg.subdomain, 'instance', 'school.db')
    if os.path.exists(school_db):
        try:
            conn = sqlite3.connect(school_db)
            cur = conn.cursor()
            cur.execute("SELECT id FROM system_settings WHERE key='institution_type'")
            row = cur.fetchone()
            if row:
                cur.execute("UPDATE system_settings SET value=? WHERE key='institution_type'",
                           (new_type,))
            else:
                cur.execute(
                    "INSERT INTO system_settings (key, value, value_type, category) "
                    "VALUES ('institution_type', ?, 'string', 'general')",
                    (new_type,))
            conn.commit()
            conn.close()
            type_labels = {'school': 'Школа', 'spo': 'СПО', 'vuz': 'Вуз'}
            flash(f'✅ Тип учреждения {reg.subdomain} изменён: '
                  f'{type_labels.get(old_type, old_type)} → {type_labels.get(new_type, new_type)}',
                  'success')
        except Exception as e:
            flash(f'Ошибка обновления БД инстанса: {e}', 'danger')
    else:
        flash(f'⚠️ Тип изменён в License Server, но БД инстанса не найдена ({school_db})', 'warning')

    return redirect(url_for('admin.admin_instances'))


# ════════════════════════════════════════════════════════════════════════════
# Контакты на главной up-360.ru (добавлено ls_contacts.sh, переделано ls_contacts2.sh)
# Хранятся в ServerSetting (категория contacts), ВКонтакте и Max — в SeoSettings (vk_url, max_url),
# редактируются на /admin/contacts, в шаблоны попадают переменной site_contacts.
# ════════════════════════════════════════════════════════════════════════════
import re as _re_contacts

CONTACT_FIELDS = [
    ('show', 'Показывать блок «Контакты» на главной'),
    ('footer', 'Кнопки мессенджеров в подвале сайта'),
    ('title', 'Заголовок блока'),
    ('text', 'Пояснение под заголовком'),
    ('main', 'Главный способ связи'),
    ('phone', 'Телефон'),
    ('email', 'Email'),
    ('telegram', 'Telegram'),
    ('whatsapp', 'WhatsApp'),
    ('hours', 'Часы работы'),
    ('reply', 'Как быстро отвечаете'),
    ('address', 'Адрес'),
    ('org', 'Организация (ИП, ООО)'),
    ('inn', 'ИНН'),
    ('ogrn', 'ОГРН / ОГРНИП'),
]
CONTACT_DEFAULTS = {'title': 'Контакты', 'text': 'Поможем с переходом, переносом данных и настройкой. Пишите или звоните.',
                    'footer': '1', 'main': 'auto'}
CONTACT_SEO_KEYS = ('vk_url', 'max_url')
# канал: (подпись, цвет, призыв на кнопке)
CONTACT_CHANNELS = [
    ('telegram', 'Telegram', '#229ED9', 'Написать в Telegram'),
    ('max', 'Max', '#FF6B35', 'Написать в Max'),
    ('whatsapp', 'WhatsApp', '#25D366', 'Написать в WhatsApp'),
    ('vk', 'ВКонтакте', '#0077FF', 'Написать ВКонтакте'),
    ('email', 'Почта', '#1a56db', 'Написать на почту'),
    ('phone', 'Телефон', '#0f9d58', 'Позвонить'),
]


def _contacts_raw():
    out = {}
    for k, _ in CONTACT_FIELDS:
        v = ServerSetting.get('contacts_' + k, None)
        out[k] = CONTACT_DEFAULTS.get(k, '') if v is None or (v == '' and k in ('title', 'text')) else v
    try:
        seo = SeoSettings.get_all() or {}
    except Exception:
        seo = {}
    for k in CONTACT_SEO_KEYS:
        out[k] = (seo.get(k) or '').strip()
    return out


def _digits7(s):
    d = _re_contacts.sub(r'\D', '', s or '')
    return '7' + d[1:] if len(d) == 11 and d[0] == '8' else d


def site_contacts_data():
    """Контакты для шаблонов: значения, готовые ссылки и список каналов (главный — первым)."""
    c = _contacts_raw()
    digits, wa = _digits7(c['phone']), _digits7(c['whatsapp'])
    tg_name = _re_contacts.sub(r'^(https?://)?(t\.me/|telegram\.me/)?@?', '', (c['telegram'] or '').strip()).strip('/')
    vk, mx = c.get('vk_url', ''), c.get('max_url', '')
    vk_name = _re_contacts.sub(r'^(https?://)?(m\.)?vk\.(com|ru)/', '', vk).strip('/') if vk else ''
    links = {
        'phone': ('tel:+' + digits) if len(digits) >= 10 else '',
        'email': ('mailto:' + c['email']) if c['email'] else '',
        'telegram': ('https://t.me/' + tg_name) if tg_name else '',
        'telegram_name': ('@' + tg_name) if tg_name else '',
        'whatsapp': ('https://wa.me/' + wa) if len(wa) >= 10 else '',
        'vk': vk, 'max': mx,
    }
    shown = {'telegram': links['telegram_name'], 'max': 'Написать в Max', 'whatsapp': c['whatsapp'],
             'vk': ('vk.com/' + vk_name) if vk_name else 'Сообщество', 'email': c['email'], 'phone': c['phone']}
    channels = []
    for key, label, color, cta in CONTACT_CHANNELS:
        href = links.get(key) or ''
        if key == 'phone' and not href and c['phone']:
            href = ''
        if href or (key == 'phone' and c['phone']):
            channels.append({'key': key, 'label': label, 'color': color, 'cta': cta, 'href': href, 'value': shown[key],
                             'external': key in ('telegram', 'max', 'whatsapp', 'vk')})
    main = c.get('main') or 'auto'
    main_ch = next((x for x in channels if x['key'] == main and x['href']), None) or next((x for x in channels if x['href']), None)
    if main_ch:
        channels.remove(main_ch)
        channels.insert(0, main_ch)
    social = [x for x in channels if x['external']]
    has_any = bool(channels) or bool(c['address'])
    return dict(c, links=links, channels=channels, main_channel=main_ch, social=social,
                footer_social=(c.get('footer', '1') != '0' and bool(social)),
                visible=(c['show'] == '1' and has_any))


@bp.app_context_processor
def _inject_site_contacts():
    try:
        return {'site_contacts': site_contacts_data()}
    except Exception:
        return {'site_contacts': {'visible': False, 'links': {}, 'channels': [], 'social': [], 'footer_social': False}}


@bp.route('/admin/contacts', methods=['GET', 'POST'])
@require_admin
def admin_contacts():
    errors = []
    if request.method == 'POST':
        vals = {k: (request.form.get(k) or '').strip()[:500] for k, _ in CONTACT_FIELDS if k not in ('show', 'footer')}
        vals['show'] = '1' if request.form.get('show') else '0'
        vals['footer'] = '1' if request.form.get('footer') else '0'
        if vals['main'] not in ('auto',) + tuple(x[0] for x in CONTACT_CHANNELS):
            vals['main'] = 'auto'
        seo_vals = {k: (request.form.get(k) or '').strip()[:300] for k in CONTACT_SEO_KEYS}
        if vals['email'] and not _re_contacts.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', vals['email']):
            errors.append('Email указан с ошибкой — проверьте адрес')
        if vals['phone'] and len(_re_contacts.sub(r'\D', '', vals['phone'])) < 10:
            errors.append('В телефоне меньше 10 цифр — укажите с кодом, например +7 900 000-00-00')
        if vals['whatsapp'] and len(_re_contacts.sub(r'\D', '', vals['whatsapp'])) < 10:
            errors.append('WhatsApp — номер телефона с кодом, например +7 900 000-00-00')
        if vals['inn'] and not _re_contacts.fullmatch(r'\d{10}|\d{12}', vals['inn']):
            errors.append('ИНН — 10 цифр (организация) или 12 цифр (ИП)')
        if vals['ogrn'] and not _re_contacts.fullmatch(r'\d{13}|\d{15}', vals['ogrn']):
            errors.append('ОГРН — 13 цифр, ОГРНИП — 15 цифр')
        for k, label in (('vk_url', 'ВКонтакте'), ('max_url', 'Max')):
            v = seo_vals[k]
            if v and not v.startswith(('http://', 'https://')):
                v = 'https://' + v.lstrip('/')
                seo_vals[k] = v
            if v and not _re_contacts.match(r'^https?://[^\s/]+\.[^\s/]+', v):
                errors.append(f'{label}: укажите ссылку, например https://' + ('vk.com/up360' if k == 'vk_url' else 'max.ru/…'))
        if not errors:
            for k, v in vals.items():
                ServerSetting.set('contacts_' + k, v, 'contacts')
            for k, v in seo_vals.items():
                SeoSettings.set(k, v)
            flash('Контакты сохранены' + ('' if vals['show'] == '1' else '. Блок на главной скрыт — включите «Показывать»'), 'success')
            return redirect(url_for('admin.admin_contacts'))
        for e in errors:
            flash(e, 'danger')
        c = dict(vals, **seo_vals)
    else:
        c = _contacts_raw()
    return render_template('admin_contacts.html', c=c, fields=dict(CONTACT_FIELDS), preview=site_contacts_data(),
                           channels=CONTACT_CHANNELS)


# ════════════════════════════════════════════════════════════════════════════
# Еженедельная сводка входов по системам (добавлено ls_digest.sh)
# ════════════════════════════════════════════════════════════════════════════

def instances_login_digest():
    """Собирает сводку входов по всем системам: (тема, текст, html, текст для Telegram, итоги)."""
    import os, html as _h
    deploy_root = os.environ.get('DEPLOY_ROOT', '/opt/schoolplan')
    base_domain = os.environ.get('BASE_DOMAIN', ServerSetting.get('base_domain', 'up-360.ru'))
    _INST_CACHE.clear()
    rows, quiet, client = [], [], []
    for reg in Registration.query.order_by(Registration.created_at).all():
        dom = f'{reg.subdomain}.{base_domain}'
        if reg.plan == 'self_hosted':
            client.append(dom)
            continue
        lg = _instance_login_stats(os.path.join(deploy_root, reg.subdomain))
        if not lg or not lg.get('ok'):
            rows.append({'dom': dom, 'org': reg.org_name or '', 'err': (lg or {}).get('error', 'нет данных'), 'email': reg.admin_email})
            continue
        r = {'dom': dom, 'org': reg.org_name or '', 'email': reg.admin_email or '', 'd7': lg['d7'], 'prev7': lg.get('prev7', 0),
             'users7': lg['users7'], 'users': lg['users'], 'd30': lg['d30'], 'last': lg.get('last_full') or 'не было',
             'demo': reg.subdomain == 'demo'}
        rows.append(r)
        if not r['d7'] and not r['demo']:
            quiet.append(r)
    ok = [r for r in rows if 'err' not in r]
    ok.sort(key=lambda r: -r['d7'])
    tot = {'d7': sum(r['d7'] for r in ok), 'prev7': sum(r['prev7'] for r in ok), 'users7': sum(r['users7'] for r in ok),
           'active': sum(1 for r in ok if r['d7']), 'systems': len(ok)}
    def delta(a, b):
        return '' if a == b else (f' (+{a - b})' if a > b else f' (−{b - a})')
    subject = f'Входы за неделю: {tot["d7"]}{delta(tot["d7"], tot["prev7"])}, работали {tot["active"]} из {tot["systems"]} систем'
    lines = [f'Входы пользователей за последние 7 дней — {tot["d7"]}{delta(tot["d7"], tot["prev7"])} к прошлой неделе, '
             f'людей {tot["users7"]}, систем с входами {tot["active"]} из {tot["systems"]}.', '']
    for r in ok:
        lines.append(f'{r["dom"]}: {r["d7"]}{delta(r["d7"], r["prev7"])} входов, {r["users7"]} чел. из {r["users"]}, '
                     f'за 30 дней {r["d30"]}, последний вход {r["last"]}' + (' (демо)' if r['demo'] else ''))
    if quiet:
        lines += ['', 'Неделю никто не заходил — стоит написать администратору:']
        lines += [f'  {r["dom"]} — {r["org"]} — {r["email"]} (последний вход {r["last"]})' for r in quiet]
    err = [r for r in rows if 'err' in r]
    if err:
        lines += ['', 'Входы не прочитаны:'] + [f'  {r["dom"]}: {r["err"]}' for r in err]
    if client:
        lines += ['', f'На серверах клиентов (входы не видны): {", ".join(client)}']
    lines += ['', f'Страница: https://{base_domain}/admin/instances']
    text = '\n'.join(lines)
    e = _h.escape
    tr = ''.join(
        f'<tr><td style="padding:6px 10px;border-bottom:1px solid #eef2f7"><b>{e(r["dom"])}</b>'
        f'<div style="color:#64748b;font-size:12px">{e(r["org"][:80])}</div></td>'
        f'<td style="padding:6px 10px;border-bottom:1px solid #eef2f7;text-align:right"><b>{r["d7"]}</b>'
        f'<span style="color:#64748b">{e(delta(r["d7"], r["prev7"]))}</span></td>'
        f'<td style="padding:6px 10px;border-bottom:1px solid #eef2f7;text-align:right">{r["users7"]} из {r["users"]}</td>'
        f'<td style="padding:6px 10px;border-bottom:1px solid #eef2f7;color:#64748b">{e(r["last"])}</td></tr>' for r in ok)
    qhtml = ''
    if quiet:
        qhtml = ('<h3 style="font-size:15px;margin:22px 0 6px;color:#92400e">Неделю никто не заходил</h3><ul style="padding-left:18px;margin:0">'
                 + ''.join(f'<li style="margin:4px 0"><b>{e(r["dom"])}</b> — {e(r["org"][:80])}, '
                           f'<a href="mailto:{e(r["email"])}">{e(r["email"])}</a>; последний вход {e(r["last"])}</li>' for r in quiet)
                 + '</ul>')
    html = (f'<div style="font-family:Arial,sans-serif;max-width:680px;color:#0f172a">'
            f'<h2 style="font-size:18px;margin:0 0 6px">Входы за неделю: {tot["d7"]}'
            f'<span style="color:#64748b;font-weight:normal">{e(delta(tot["d7"], tot["prev7"]))}</span></h2>'
            f'<p style="margin:0 0 14px;color:#475569">Людей: {tot["users7"]} · систем с входами: {tot["active"]} из {tot["systems"]}</p>'
            f'<table style="border-collapse:collapse;width:100%;font-size:13px"><tr style="background:#f8fafc;color:#64748b;text-align:left">'
            f'<th style="padding:6px 10px">Система</th><th style="padding:6px 10px;text-align:right">Входов</th>'
            f'<th style="padding:6px 10px;text-align:right">Люди</th><th style="padding:6px 10px">Последний</th></tr>{tr}</table>'
            f'{qhtml}'
            + (f'<p style="color:#64748b;font-size:12px;margin-top:18px">На серверах клиентов: {e(", ".join(client))}</p>' if client else '')
            + f'<p style="margin-top:18px"><a href="https://{e(base_domain)}/admin/instances">Открыть страницу «Инстансы»</a></p></div>')
    tg = (f'📊 *Входы за неделю: {tot["d7"]}{delta(tot["d7"], tot["prev7"])}*\nЛюдей: {tot["users7"]}, систем с входами: '
          f'{tot["active"]} из {tot["systems"]}\n'
          + '\n'.join(f'• {r["dom"]}: {r["d7"]}' for r in ok[:10])
          + (('\n\nНикто не заходил: ' + ', '.join(r['dom'] for r in quiet)) if quiet else ''))
    return subject, text, html, tg, tot


def send_instances_login_digest():
    """Отправляет сводку оператору (почта из настроек) и в Telegram. Возвращает (кому, тема) или ошибку."""
    import os
    to = ServerSetting.get('operator_email', os.environ.get('OPERATOR_EMAIL', ''))
    subject, text, html, tg, _ = instances_login_digest()
    if not to:
        raise RuntimeError('не указана почта оператора (Настройки → operator_email)')
    _send_email(to, subject, text, html)
    try:
        _send_telegram(tg)
    except Exception:
        log.debug('telegram digest skipped', exc_info=True)
    return to, subject


@bp.route('/admin/instances/digest', methods=['POST'])
@require_admin
def admin_instances_digest():
    try:
        to, subject = send_instances_login_digest()
        flash(f'Сводка входов отправлена на {to}: «{subject}»', 'success')
    except Exception as e:
        flash(f'Сводка не отправлена: {e}', 'danger')
    return redirect(url_for('admin.admin_instances'))


# ════════════════════════════════════════════════════════════════════════════
# SEO: проверка сайта, карта сайта с блогом, разметка организации и вопросов (добавлено ls_seo.sh)
# ════════════════════════════════════════════════════════════════════════════
import re as _re_seo
import json as _json_seo

_SEO_DEFAULTS.update({'yandex_verification': '', 'google_verification': ''})

SEO_RECOMMEND = {
    'title': 'Электронный журнал и расписание колледжа и вуза — Учебный План 360°',
    'description': 'Облачная система для колледжей и вузов: электронный журнал, КТП, расписание, ведомости, РПД и филиалы. '
                   'Перенос из ММИС «Деканат». Бесплатно на время бета-теста.',
    'og_title': 'Учебный План 360° — журнал, расписание и ведомости для колледжа и вуза',
    'og_description': 'Электронный журнал, КТП, расписание, ведомости и РПД в одной системе. Перенос из ММИС «Деканат» без ручного ввода.',
}
SEO_LIMITS = {'title': (30, 70), 'description': (70, 160), 'og_title': (20, 70), 'og_description': (50, 200)}


def _seo_template_date(name):
    import os
    from datetime import datetime, timezone
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'templates', name)
    try:
        return datetime.fromtimestamp(os.path.getmtime(p), timezone.utc).strftime('%Y-%m-%d')
    except OSError:
        return None


def build_sitemap_xml(base_domain):
    """Карта сайта: главная, регистрация, блог и опубликованные статьи, документы.
    Дата изменения — настоящая (шаблона страницы или статьи), а не «сегодня» для всех."""
    from datetime import datetime, timezone
    from xml.sax.saxutils import escape
    base = f'https://{base_domain}'
    today = datetime.now(timezone.utc).strftime('%Y-%m-%d')
    pages = [('/', _seo_template_date('landing.html'), 'weekly', '1.0'),
             ('/register', _seo_template_date('register.html'), 'monthly', '0.8'),
             ('/guide', _seo_template_date('guide.html'), 'monthly', '0.7')]
    posts = []
    try:
        posts = BlogPost.query.filter_by(is_published=True).order_by(BlogPost.created_at.desc()).all()
    except Exception:
        posts = []
    if posts:
        newest = max((p.updated_at or p.created_at) for p in posts)
        pages.append(('/blog', newest.strftime('%Y-%m-%d') if newest else None, 'weekly', '0.7'))
        for p in posts:
            d = p.updated_at or p.created_at
            pages.append((f'/blog/{p.slug}', d.strftime('%Y-%m-%d') if d else None, 'monthly', '0.6'))
    pages += [('/legal/offer', _seo_template_date('legal_offer.html'), 'yearly', '0.2'),
              ('/legal/privacy', _seo_template_date('legal_privacy.html'), 'yearly', '0.2')]
    out = []
    for loc, lastmod, freq, prio in pages:
        out.append('  <url>\n    <loc>' + escape(base + loc) + '</loc>\n    <lastmod>' + (lastmod or today)
                   + f'</lastmod>\n    <changefreq>{freq}</changefreq>\n    <priority>{prio}</priority>\n  </url>')
    return '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n' \
        + '\n'.join(out) + '\n</urlset>\n'


def _strip_tags(s):
    import html as _h
    return _re_seo.sub(r'\s+', ' ', _h.unescape(_re_seo.sub(r'<[^>]+>', ' ', s or ''))).strip()


def _faq_from_html(page):
    """Вопросы и ответы, видимые на главной: <details><summary>…</summary>…</details> в разделе «Вопросы»."""
    i = page.find('id="faq"')
    if i < 0:
        return []
    j = page.find('</section>', i)
    part = page[i:j if j > 0 else None]
    out = []
    for q, a in _re_seo.findall(r'<details[^>]*>\s*<summary[^>]*>(.*?)</summary>(.*?)</details>', part, flags=_re_seo.S):
        q, a = _strip_tags(q), _strip_tags(a)
        if q and a and '{{' not in q:
            out.append((q, a))
    return out


def _org_jsonld(base_domain):
    seo = SeoSettings.get_all()
    org = {'@context': 'https://schema.org', '@type': 'Organization', 'name': 'Учебный План 360°',
           'url': f'https://{base_domain}/'}
    logo = ServerSetting.get('email_logo_url', '')
    if logo:
        org['logo'] = logo
    same = [u for u in (seo.get('vk_url'), seo.get('max_url')) if u]
    if same:
        org['sameAs'] = same
    cp = {}
    em, ph = ServerSetting.get('contacts_email', ''), ServerSetting.get('contacts_phone', '')
    if ServerSetting.get('contacts_show', '') == '1':
        if em:
            cp['email'] = em
        if ph:
            cp['telephone'] = ph
    if cp:
        cp.update({'@type': 'ContactPoint', 'contactType': 'customer support', 'availableLanguage': 'Russian'})
        org['contactPoint'] = cp
    return org


@bp.after_app_request
def _seo_landing_postprocess(resp):
    """Главная: коды подтверждения Яндекса и Google, разметка организации, вопросы-ответы строго по видимому FAQ."""
    try:
        if request.path != '/' or request.method != 'GET' or resp.status_code != 200 \
                or resp.direct_passthrough or 'text/html' not in (resp.content_type or ''):
            return resp
        page = resp.get_data(as_text=True)
        if '</head>' not in page:
            return resp
        base_domain = ServerSetting.get('base_domain', 'up-360.ru')
        seo = SeoSettings.get_all()
        add = []
        for key, name in (('yandex_verification', 'yandex-verification'), ('google_verification', 'google-site-verification')):
            v = (seo.get(key) or '').strip()
            if v and f'name="{name}"' not in page:
                v = _re_seo.sub(r'.*content="([^"]+)".*', r'\1', v)          # вставили весь тег — берём код
                add.append(f'<meta name="{name}" content="{_html_escape(v)}">')
        if '"@type": "Organization"' not in page and '"@type":"Organization"' not in page:
            add.append('<script type="application/ld+json">' + _json_seo.dumps(_org_jsonld(base_domain), ensure_ascii=False) + '</script>')
        faq = _faq_from_html(page)
        if faq:
            blob = _json_seo.dumps({'@context': 'https://schema.org', '@type': 'FAQPage', 'mainEntity': [
                {'@type': 'Question', 'name': q, 'acceptedAnswer': {'@type': 'Answer', 'text': a}} for q, a in faq]},
                ensure_ascii=False)
            old = _re_seo.search(r'<script type="application/ld\+json">\s*\{\s*"@context":\s*"https://schema\.org",\s*"@type":\s*"FAQPage".*?</script>',
                                 page, flags=_re_seo.S)
            new = '<script type="application/ld+json">' + blob + '</script>'
            if old:
                page = page[:old.start()] + new + page[old.end():]
            else:
                add.append(new)
        if not add and not faq:
            return resp
        page = page.replace('</head>', '\n'.join(add) + '\n</head>', 1)
        resp.set_data(page)
    except Exception:
        log.debug('seo postprocess skipped', exc_info=True)
    return resp


def _html_escape(s):
    import html as _h
    return _h.escape(s or '', quote=True)


def _seo_audit():
    """Проверка сайта глазами поисковика: страницы запрашиваются внутри приложения (без интернета),
    скорость и переход на https — настоящим запросом к сайту."""
    import os, time
    from flask import current_app
    base_domain = ServerSetting.get('base_domain', 'up-360.ru')
    saved = SeoSettings.get_all()
    seo = {k: saved.get(k) or v for k, v in _SEO_DEFAULTS.items()}
    res = []

    def add(group, title, status, detail='', fix='', field=None):
        res.append({'group': group, 'title': title, 'status': status, 'detail': detail, 'fix': fix, 'field': field})

    c = current_app.test_client()
    ua = {'User-Agent': 'up360-seo-audit bot'}
    r = c.get('/', headers=ua)
    page = r.get_data(as_text=True) if r.status_code == 200 else ''
    if r.status_code != 200:
        add('Главная', 'Главная открывается', 'fail', f'ответ {r.status_code}')
    head = page.split('</head>', 1)[0] if page else ''

    for key, label in (('title', 'Заголовок страницы (title)'), ('description', 'Описание (description)')):
        n = len(seo.get(key) or '')
        lo, hi = SEO_LIMITS[key]
        if not n:
            add('Тексты', label, 'fail', 'не заполнено', 'Заполните на вкладке «Тексты и превью»', key)
        elif n > hi:
            add('Тексты', label, 'warn', f'{n} знаков — в выдаче Яндекса и Google обрежется после ~{hi}',
                f'Сократите до {hi} знаков или подставьте рекомендацию', key)
        elif n < lo:
            add('Тексты', label, 'warn', f'{n} знаков — коротко, поисковик может взять текст со страницы',
                f'Лучше {lo}–{hi} знаков', key)
        else:
            add('Тексты', label, 'ok', f'{n} знаков')
    h1 = _re_seo.findall(r'<h1[\s>]', page)
    add('Страница', 'Один главный заголовок H1', 'ok' if len(h1) == 1 else 'warn', f'найдено {len(h1)}',
        '' if len(h1) == 1 else 'На странице должен быть ровно один H1')
    canon = _re_seo.search(r'<link rel="canonical" href="([^"]+)"', head)
    want = f'https://{base_domain}/'
    add('Страница', 'Канонический адрес', 'ok' if canon and canon.group(1) == want else 'warn',
        canon.group(1) if canon else 'нет', '' if canon and canon.group(1) == want else f'Укажите {want}', 'canonical')
    noidx = _re_seo.search(r'<meta name="robots" content="[^"]*noindex', head)
    add('Страница', 'Страница открыта для индексации', 'fail' if noidx else 'ok', 'noindex' if noidx else 'index, follow')
    imgs = _re_seo.findall(r'<img\b[^>]*>', page)
    noalt = [i for i in imgs if ' alt=' not in i]
    add('Страница', 'Картинки с подписями (alt)', 'ok' if not noalt else 'warn',
        f'без alt: {len(noalt)} из {len(imgs)}' if noalt else f'картинок {len(imgs)}')
    kb = len(page.encode()) // 1024
    add('Скорость', 'Вес страницы', 'ok' if kb < 200 else 'warn', f'{kb} КБ', '' if kb < 200 else 'Больше 200 КБ — грузится медленнее')
    if 'fonts.googleapis.com' in head:
        add('Скорость', 'Шрифты', 'warn', 'грузятся с Google Fonts',
            'Из России Google Fonts иногда открываются медленно; шрифт можно хранить на своём сервере')
    try:
        import urllib.request
        t0 = time.time()
        with urllib.request.urlopen(urllib.request.Request(f'http://{base_domain}/', headers=ua), timeout=5) as u:
            final, code = u.geturl(), u.status
        ms = int((time.time() - t0) * 1000)
        add('Скорость', 'Переход с http на https', 'ok' if final.startswith('https://') else 'warn', final,
            '' if final.startswith('https://') else 'Настройте в nginx перенаправление на https')
        add('Скорость', 'Время ответа сайта', 'ok' if ms < 800 else 'warn', f'{ms} мс')
    except Exception as e:
        add('Скорость', 'Сайт снаружи', 'warn', f'не проверено: {str(e)[:80]}')

    blocks = _re_seo.findall(r'<script type="application/ld\+json">(.*?)</script>', page, flags=_re_seo.S)
    types, bad = [], 0
    for b in blocks:
        try:
            d = _json_seo.loads(b)
            types.append(d.get('@type'))
        except Exception:
            bad += 1
    add('Разметка', 'Разметка читается', 'ok' if blocks and not bad else 'fail', f'блоков {len(blocks)}, с ошибкой {bad}')
    for t, label in (('Organization', 'Организация (логотип, контакты, соцсети)'), ('SoftwareApplication', 'Продукт и цена'),
                     ('FAQPage', 'Вопросы и ответы')):
        add('Разметка', label, 'ok' if t in types else 'warn', 'есть' if t in types else 'нет')
    faq = _faq_from_html(page)
    if 'FAQPage' in types:
        jd = next(_json_seo.loads(b) for b in blocks if '"FAQPage"' in b)
        n = len(jd.get('mainEntity') or [])
        add('Разметка', 'Вопросы в разметке = вопросы на странице', 'ok' if n == len(faq) else 'warn',
            f'в разметке {n}, на странице {len(faq)}')

    r = c.get('/robots.txt', headers=ua)
    rb = r.get_data(as_text=True)
    blocked = _re_seo.search(r'User-agent:\s*\*[^U]*?Disallow:\s*/\s*$', rb, flags=_re_seo.M | _re_seo.S)
    add('Файлы', 'robots.txt', 'ok' if r.status_code == 200 and 'Sitemap:' in rb and not blocked else 'fail',
        'сайт закрыт от всех роботов' if blocked else ('нет строки Sitemap' if 'Sitemap:' not in rb else 'в порядке'))
    r = c.get('/sitemap.xml', headers=ua)
    sm = r.get_data(as_text=True)
    locs = _re_seo.findall(r'<loc>([^<]+)</loc>', sm)
    try:
        import xml.dom.minidom
        xml.dom.minidom.parseString(sm.encode())
        ok_xml = True
    except Exception:
        ok_xml = False
    nposts = BlogPost.query.filter_by(is_published=True).count()
    blog_in = sum(1 for l in locs if '/blog/' in l)
    add('Файлы', 'Карта сайта', 'ok' if ok_xml and locs else 'fail', f'адресов {len(locs)}' if ok_xml else 'ошибка в XML')
    if nposts:
        add('Файлы', 'Статьи блога в карте сайта', 'ok' if blog_in >= nposts else 'warn', f'{blog_in} из {nposts}',
            '' if blog_in >= nposts else 'Очистите свою карту сайта на вкладке «Файлы» — автоматическая включает статьи')
    lastmods = set(_re_seo.findall(r'<lastmod>([^<]+)</lastmod>', sm))
    if len(locs) > 2 and len(lastmods) == 1:
        add('Файлы', 'Даты изменения в карте сайта', 'warn', 'у всех страниц одна дата',
            'Поисковики перестают доверять дате, если она у всех «сегодня»')
    og = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'static', 'og-image.png')
    if os.path.exists(og):
        size = ''
        try:
            from PIL import Image
            with Image.open(og) as im:
                size = f'{im.width}×{im.height}'
                good = (im.width, im.height) == (1200, 630)
        except Exception:
            good = True
        add('Файлы', 'Картинка для соцсетей', 'ok' if good else 'warn', size or 'есть', '' if good else 'Нужно 1200×630')
    else:
        add('Файлы', 'Картинка для соцсетей', 'warn', 'не загружена', 'Загрузите на вкладке «Файлы» (1200×630)')
    fav = c.get('/favicon.ico', headers=ua).status_code
    add('Файлы', 'Значок сайта /favicon.ico', 'ok' if fav == 200 else 'warn', f'ответ {fav}',
        '' if fav == 200 else 'Яндекс показывает значок в выдаче, ищет его по адресу /favicon.ico')

    add('Поисковики', 'Подтверждение в Яндекс Вебмастере', 'ok' if seo.get('yandex_verification') else 'warn',
        'код указан' if seo.get('yandex_verification') else 'не указан',
        '' if seo.get('yandex_verification') else 'webmaster.yandex.ru → Добавить сайт → «Метатег» → код вставьте в поле ниже',
        'yandex_verification')
    add('Поисковики', 'Подтверждение в Google Search Console', 'ok' if seo.get('google_verification') else 'warn',
        'код указан' if seo.get('google_verification') else 'не указан',
        '' if seo.get('google_verification') else 'search.google.com/search-console → «Тег HTML» → код вставьте в поле ниже',
        'google_verification')
    add('Поисковики', 'Яндекс Метрика', 'ok' if seo.get('ym_id') else 'warn', seo.get('ym_id') or 'не указана', '', 'ym_id')
    if nposts:
        nodesc = BlogPost.query.filter(BlogPost.is_published.is_(True),
                                       db.or_(BlogPost.meta_description.is_(None), BlogPost.meta_description == ''),
                                       db.or_(BlogPost.excerpt.is_(None), BlogPost.excerpt == '')).count()
        add('Блог', 'Описание у статей', 'ok' if not nodesc else 'warn', f'без описания: {nodesc} из {nposts}',
            '' if not nodesc else 'Заполните «Краткое описание» или meta description у статей')
    else:
        add('Блог', 'Статьи', 'warn', 'опубликованных нет', 'Статьи приводят посетителей из поиска по узким запросам')
    score = round(100 * sum(1 for x in res if x['status'] == 'ok') / max(1, len(res)))
    return {'items': res, 'score': score, 'fail': sum(1 for x in res if x['status'] == 'fail'),
            'warn': sum(1 for x in res if x['status'] == 'warn')}


@bp.route('/favicon.ico')
def seo_favicon():
    """Значок сайта по стандартному адресу (Яндекс берёт его отсюда для выдачи) — логотип из настроек."""
    import os
    from flask import abort, send_file
    static_dir = os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'static'))
    ico = os.path.join(static_dir, 'favicon.ico')                    # создаётся при загрузке логотипа
    if os.path.isfile(ico):
        return send_file(ico, mimetype='image/x-icon', max_age=7 * 24 * 3600)
    url = ServerSetting.get('email_logo_url', '') or ''
    rel = url.split('/static/', 1)[1] if '/static/' in url else ''
    path = os.path.realpath(os.path.join(static_dir, rel)) if rel else ''
    if not path or not path.startswith(static_dir + os.sep) or not os.path.isfile(path):
        abort(404)
    return send_file(path, mimetype='image/png', max_age=7 * 24 * 3600)


# ═══ ls_branches_v1: облачные серверы филиалов ══════════════════════════════
# «Повторный деплой» и всё ниже — версия развёртывания из utils.py (выше в этом файле была старая копия).
from utils import _deploy_instance, _find_free_port  # noqa: E402,F811


def _br_head_of(rid):
    v = ServerSetting.get(f'branch_of_{rid}', '')
    return int(v) if str(v).isdigit() else None


def _br_after_deploy(reg_id, head_id, flask_app):
    """Развернуть филиал тем же конвейером, затем привязать лицензию к головной."""
    _deploy_instance(reg_id, flask_app)
    with flask_app.app_context():
        reg, head = Registration.query.get(reg_id), Registration.query.get(head_id)
        if not reg or reg.status != 'active' or not reg.license_id:
            return
        lic = License.query.get(reg.license_id)
        hl = License.query.get(head.license_id) if head and head.license_id else None
        if lic:
            lic.expires_at = hl.expires_at if hl else lic.expires_at
            lic.note = ((lic.note or '') + f'\nФилиал {head.subdomain if head else head_id}: входит в лицензию головной').strip()
            db.session.commit()


@bp.route('/admin/branches')
@require_admin
def admin_branches():
    """Облачные клиенты и их серверы филиалов."""
    import re as _re
    regs = Registration.query.order_by(Registration.org_name).all()
    parent = {r.id: _br_head_of(r.id) for r in regs}
    heads = [r for r in regs if r.plan == 'cloud' and not parent.get(r.id) and r.status == 'active']
    kids = {}
    for r in regs:
        if parent.get(r.id):
            kids.setdefault(parent[r.id], []).append(r)
    base_domain = ServerSetting.get('base_domain', os.environ.get('BASE_DOMAIN', 'example.ru'))
    return render_template('admin_branches.html', heads=heads, kids=kids, base_domain=base_domain, csrf=_csrf_token())


@bp.route('/admin/branches/create', methods=['POST'])
@require_admin
def admin_branch_create():
    import re as _re
    if not _csrf_check():
        flash('Сессия устарела — повторите', 'warning')
        return redirect(url_for('admin.admin_branches'))
    head = Registration.query.get(request.form.get('head_id', type=int) or 0)
    name = ' '.join((request.form.get('name') or '').split())[:120]
    sub = (request.form.get('subdomain') or '').strip().lower()
    deploy_root = ServerSetting.get('deploy_root', os.environ.get('DEPLOY_ROOT', '/opt/schoolplan'))
    err = None
    if not head or head.status != 'active' or head.plan != 'cloud':
        err = 'Головная организация не найдена или не облачная'
    elif not name:
        err = 'Укажите название филиала'
    elif not _re.fullmatch(r'[a-z0-9][a-z0-9-]{2,30}[a-z0-9]', sub):
        err = 'Адрес: латиница, цифры и дефис, 4–32 символа, без дефиса по краям'
    elif Registration.query.filter_by(subdomain=sub).first() or os.path.exists(os.path.join(deploy_root, sub)):
        err = f'Адрес {sub} уже занят'
    if err:
        flash(err, 'danger')
        return redirect(url_for('admin.admin_branches'))
    reg = Registration(org_name=f'{head.org_name} — {name}'[:200], subdomain=sub, admin_email=head.admin_email,
                       admin_name=head.admin_name, plan=head.plan, institution_type=head.institution_type,
                       max_users=head.max_users, status='pending', deploy_log='')
    if hasattr(reg, 'consent_pd_at'):
        reg.consent_pd_at = head.consent_pd_at
    db.session.add(reg)
    db.session.commit()
    ServerSetting.set(f'branch_of_{reg.id}', str(head.id), 'branches')
    app = current_app._get_current_object()
    threading.Thread(target=_br_after_deploy, args=(reg.id, head.id, app), daemon=True).start()
    log.info(f'Создаётся сервер филиала {sub} для {head.subdomain} ({session.get("admin_username")})')
    flash(f'Создаётся сервер филиала {sub} — обычно 2–5 минут. Данные для входа придут на {head.admin_email}.', 'success')
    return redirect(url_for('admin.admin_registration_detail', rid=reg.id))


# ═══ mail_log_v1: журнал писем ══════════════════════════════════════════════
import mail_log as _mail_log  # noqa: E402
_mail_log.install()


def _ml_clients():
    """{почта: «организация · поддомен»} — почта администраторов инстансов из регистраций."""
    out = {}
    for r in Registration.query.all():
        e = (r.admin_email or '').strip().lower()
        if e:
            out.setdefault(e, f'{r.org_name} · {r.subdomain}' if getattr(r, 'subdomain', None) else r.org_name)
    return out


def _ml_local(ts):
    from datetime import datetime as _d, timezone as _tz
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo('Europe/Moscow')
    except Exception:
        tz = None
    try:
        d = _d.strptime(ts, '%Y-%m-%d %H:%M:%S').replace(tzinfo=_tz.utc)
        return (d.astimezone(tz) if tz else d).strftime('%d.%m.%Y %H:%M')
    except Exception:
        return ts


@bp.route('/admin/mail-log')
@require_admin
def admin_mail_log():
    clients = _ml_clients()
    views = (('clients', 'Клиентам'), ('all', 'Все'), ('relay', 'Почтовый мост'), ('failed', 'Ошибки'))
    view = request.args.get('view', 'clients')
    view = view if view in dict(views) else 'clients'
    q = (request.args.get('q') or '').strip()
    days = request.args.get('days', 30, type=int)
    days = days if days in (1, 7, 30, 180) else 30
    rows = _mail_log.query(q=q, kind={'relay': 'relay', 'failed': 'failed'}.get(view, ''), only_clients=(view == 'clients'),
                           client_emails=clients, days=days)
    for r in rows:
        r['local'] = _ml_local(r['ts'])
        r['orgs'] = [clients[x] for x in {y.strip().lower() for y in (r['rcpt'] or '').split(',')} if x in clients]
    st = _mail_log.stats()
    return render_template('admin_mail_log.html', rows=rows, views=views, view=view, q=q, days=days, st=st,
                           since_local=_ml_local(st['since']) if st['since'] else '')


# ═══ upd_page_v2: страница «Обновление инстансов» ═══════════════════════════
def _upd_norm(v):
    return (v or '').strip().lstrip('vV')


def _upd_rows(instances, latest):
    """Строки страницы: облако — версия из кода инстанса и состояние службы, self-hosted — версия, о которой сообщила установка."""
    import subprocess as _sp
    from datetime import datetime as _dt, timezone as _tz
    lat = _upd_norm(latest)
    rows = []
    for it in instances:
        reg = it['reg']
        cloud = reg.plan == 'cloud'
        ver, seen, active, host = _upd_norm(it['current_version']), None, None, None
        if not cloud:
            ver = ''
            if reg.license_id:
                inst = (LicenseInstall.query.filter_by(license_id=reg.license_id)
                        .order_by(LicenseInstall.last_seen.desc()).first())
                if inst:
                    ver, seen, host = _upd_norm(inst.app_version), inst.last_seen, inst.hostname
        else:
            try:
                active = _sp.run(['systemctl', 'is-active', f'schoolplan-{reg.subdomain}'], capture_output=True, text=True,
                                 timeout=5).stdout.strip() == 'active'
            except Exception:
                active = None
        if ver in ('', '0.0.0'):
            state = 'unknown'
        elif lat and ver == lat:
            state = 'ok'
        else:
            state = 'behind'
        job = it.get('job_status') or 'idle'
        if job == 'running':
            state = 'running'
        elif job in ('error', 'failed'):
            state = 'error'
        ago = ''
        if seen:
            s = seen if seen.tzinfo else seen.replace(tzinfo=_tz.utc)
            h = (_dt.now(_tz.utc) - s).total_seconds() / 3600
            ago = 'меньше часа назад' if h < 1 else (f'{int(h)} ч назад' if h < 48 else f'{int(h // 24)} дн. назад')
        rows.append({'reg': reg, 'cloud': cloud, 'ver': ver, 'state': state, 'active': active, 'ago': ago, 'host': host,
                     'job': job, 'log': it.get('job_log') or []})
    order = {'error': 0, 'running': 1, 'behind': 2, 'unknown': 3, 'ok': 4}
    rows.sort(key=lambda r: (order.get(r['state'], 5), r['reg'].subdomain))
    return rows


@bp.app_context_processor
def _upd_ctx():
    def upd_server_tz():
        from datetime import datetime as _dt
        now = _dt.now().astimezone()
        off = int(now.utcoffset().total_seconds() // 3600) if now.utcoffset() else 0
        return now.tzname() or 'UTC', off
    return {'upd_rows': _upd_rows, 'upd_csrf': _csrf_token, 'upd_server_tz': upd_server_tz, 'upd_norm': _upd_norm}


@bp.route('/admin/updates/instances/run2', methods=['POST'])
@require_admin
def admin_update_instances_run2():
    """Обновить или переустановить: один инстанс или все облачные; ответ — JSON для страницы."""
    import threading
    if not _csrf_check():
        return jsonify({'ok': False, 'error': 'Сессия устарела — обновите страницу'}), 400
    target = (request.form.get('target') or '').strip()
    force = request.form.get('force') == '1'
    if target == 'all':
        regs = Registration.query.filter_by(status='active', plan='cloud').all()
    else:
        reg = Registration.query.filter_by(subdomain=target, status='active').first()
        regs = [reg] if reg and reg.plan == 'cloud' else []
    if not regs:
        return jsonify({'ok': False, 'error': 'Облачный инстанс не найден'}), 404
    app_ = current_app._get_current_object()
    for reg in regs:
        threading.Thread(target=_update_instance, args=(reg.subdomain, force, app_), daemon=True).start()
    log.info(f'{"Переустановка" if force else "Обновление"} запущено: {", ".join(r.subdomain for r in regs)} '
             f'({session.get("admin_username")})')
    return jsonify({'ok': True, 'started': [r.subdomain for r in regs]})


# ═══ rel_page_v2: страница «Управление релизом» ═════════════════════════════
def _rel_ver(name):
    import re as _re
    m = _re.search(r'(\d+)\.(\d+)\.(\d+)', name or '')
    return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)


def _rel_files_v2(release):
    """Архивы выпусков: по версии (новые сверху), текущий отмечен; ссылка school_app_latest не показывается."""
    from datetime import datetime as _dt
    cur_file = (release or {}).get('file') or ''
    cur_ver = _rel_ver((release or {}).get('version') or '')
    out, total = [], 0
    for f in os.listdir(RELEASES_DIR):
        p = os.path.join(RELEASES_DIR, f)
        if os.path.islink(p) or not os.path.isfile(p) or not (f.endswith('.tar.gz') or f.endswith('.zip')):
            continue
        st = os.stat(p)
        total += st.st_size
        v = _rel_ver(f)
        out.append({'name': f, 'ver': '.'.join(map(str, v)) if v != (0, 0, 0) else '', 'v': v, 'size': st.st_size,
                    'size_h': f'{st.st_size / 1024 / 1024:.1f} МБ'.replace('.', ','), 'mtime': _dt.fromtimestamp(st.st_mtime),
                    'url': f'/releases/{f}', 'signed': os.path.exists(p + '.sig'),
                    'current': f == cur_file or (not cur_file and v == cur_ver), 'older': v < cur_ver})
    out.sort(key=lambda x: (x['v'], x['mtime']), reverse=True)
    return out, total


def _rel_cloud_on(version):
    """Сколько облачных инстансов уже на этой версии."""
    deploy_root = ServerSetting.get('deploy_root', os.environ.get('DEPLOY_ROOT', '/opt/schoolplan'))
    regs = Registration.query.filter_by(status='active', plan='cloud').all()
    on = 0
    for r in regs:
        try:
            for line in open(os.path.join(deploy_root, r.subdomain, 'version.py'), encoding='utf-8'):
                if line.startswith('VERSION') and '=' in line:
                    on += line.split('=')[1].strip().strip("\"' ").lstrip('v') == (version or '').lstrip('v')
                    break
        except Exception:
            pass
    return on, len(regs)


@bp.app_context_processor
def _rel_ctx():
    return {'rel_files_v2': _rel_files_v2, 'rel_cloud_on': _rel_cloud_on, 'rel_csrf': _csrf_token}


# ═══ totp_v1: вход в админку с кодом из приложения ══════════════════════════
import admin_totp as _T  # noqa: E402

_TOTP_KEYS = ('admin_logged_in', 'admin_username', 'admin_is_super')
_TOTP_FREE = ('admin.admin_totp_verify', 'admin.admin_logout', 'admin.admin_login', 'admin.admin_login_alias', 'static')
_TOTP_SETUP = ('admin.admin_totp', 'admin.admin_totp_start', 'admin.admin_totp_confirm')


def _totp_sk():
    return current_app.config.get('SECRET_KEY') or current_app.secret_key or ''


@bp.after_app_request
def _totp_after_login(resp):
    """Пароль принят → вход не завершён: данные входа уходят в ожидание, нужен код."""
    try:
        if (request.endpoint in ('admin.admin_login', 'admin.admin_login_alias') and request.method == 'POST'
                and session.get('admin_logged_in')):
            user = session.get('admin_username') or ''
            if _T.enabled(ServerSetting, user) and session.get('totp_ok') != user:
                pending = {k: session.get(k) for k in _TOTP_KEYS}
                session.clear()
                session['totp_pending'] = {'s': pending, 't': int(__import__('time').time()), 'n': 0}
                return redirect(url_for('admin.admin_totp_verify'))
    except Exception as e:
        log.error(f'totp: {e}')
    return resp


@bp.before_app_request
def _totp_guard():
    """Сессия без подтверждённого кода — выход; если коды обязательны, а не настроены — только страница настройки."""
    if not session.get('admin_logged_in') or request.endpoint in _TOTP_FREE:
        return None
    user = session.get('admin_username') or ''
    try:
        on = _T.enabled(ServerSetting, user)
    except Exception:
        return None
    if on and session.get('totp_ok') != user:
        session.clear()
        flash('Войдите заново: для вашей учётной записи включён вход с кодом', 'warning')
        return redirect(url_for('admin.admin_login'))
    if not on and _T.required(ServerSetting) and request.endpoint not in _TOTP_SETUP and request.path.startswith('/admin'):
        flash('Включите вход с кодом из приложения — без него админка недоступна', 'warning')
        return redirect(url_for('admin.admin_totp'))
    return None


@bp.route('/admin/login/code', methods=['GET', 'POST'])
def admin_totp_verify():
    import time as _time
    p = session.get('totp_pending')
    if not p or _time.time() - p.get('t', 0) > 300:
        session.pop('totp_pending', None)
        if p:
            flash('Время на ввод кода вышло — войдите заново', 'warning')
        return redirect(url_for('admin.admin_login'))
    user = (p.get('s') or {}).get('admin_username') or ''
    err = None
    if request.method == 'POST':
        if not _csrf_check():
            err = 'Страница устарела — введите код ещё раз'
        else:
            how = _T.verify(ServerSetting, user, request.form.get('code', ''), _totp_sk())
            if how:
                pending = p['s']
                session.clear()
                for k, v in pending.items():
                    session[k] = v
                session['totp_ok'] = user
                try:
                    record_success(get_client_ip())
                except Exception:
                    pass
                auth_log.info('admin_login_totp', username=user, ip=request.remote_addr, method=how)
                if how == 'backup':
                    flash(f'Вход по резервному коду. Осталось кодов: {_T.backup_left(ServerSetting, user)}', 'warning')
                return redirect(url_for('admin.admin_dashboard'))
            p['n'] = p.get('n', 0) + 1
            try:
                record_failed_attempt(get_client_ip())
            except Exception:
                pass
            security_log.warning('admin_totp_fail', username=user, ip=request.remote_addr)
            if p['n'] >= 5:
                session.pop('totp_pending', None)
                flash('Пять неверных кодов — войдите заново', 'danger')
                return redirect(url_for('admin.admin_login'))
            session['totp_pending'] = p
            err = f'Код не подошёл. Осталось попыток: {5 - p["n"]}'
    return render_template('admin_totp_verify.html', user=user, err=err, csrf=_csrf_token(),
                           logo_url=ServerSetting.get('email_logo_url', ''))


def _totp_admins():
    """Все учётные записи админки: из .env и из базы."""
    out = []
    env_user = current_app.config.get('ADMIN_USERNAME', 'admin')
    if current_app.config.get('ADMIN_PASSWORD'):
        out.append({'user': env_user, 'name': 'главный администратор (.env)', 'super': True})
    for a in AdminUser.query.filter_by(is_active=True).order_by(AdminUser.username).all():
        if a.username != env_user:
            out.append({'user': a.username, 'name': a.full_name or a.email, 'super': bool(a.is_superadmin)})
    for o in out:
        o['on'] = _T.enabled(ServerSetting, o['user'])
    return out


@bp.route('/admin/security/2fa')
@require_admin
def admin_totp():
    user = session.get('admin_username') or ''
    setup = session.get('totp_setup')
    raw = bytes.fromhex(setup['raw']) if setup and setup.get('user') == user else None
    return render_template('admin_totp.html', user=user, on=_T.enabled(ServerSetting, user),
                           left=_T.backup_left(ServerSetting, user), raw_b32=_T.b32(raw) if raw else None,
                           qr=_T.qr_svg(_T.uri(raw, user)) if raw else None, codes=session.pop('totp_codes', None),
                           admins=_totp_admins() if session.get('admin_is_super') else None,
                           required=_T.required(ServerSetting), is_super=bool(session.get('admin_is_super')), csrf=_csrf_token())


@bp.route('/admin/security/2fa/start', methods=['POST'])
@require_admin
def admin_totp_start():
    if not _csrf_check():
        flash('Страница устарела — повторите', 'warning')
        return redirect(url_for('admin.admin_totp'))
    session['totp_setup'] = {'user': session.get('admin_username'), 'raw': _T.new_secret().hex()}
    return redirect(url_for('admin.admin_totp') + '#setup')


@bp.route('/admin/security/2fa/confirm', methods=['POST'])
@require_admin
def admin_totp_confirm():
    user = session.get('admin_username') or ''
    act = request.form.get('act')
    if not _csrf_check():
        flash('Страница устарела — повторите', 'warning')
        return redirect(url_for('admin.admin_totp'))
    if act == 'enable':
        setup = session.get('totp_setup')
        if not setup or setup.get('user') != user:
            return redirect(url_for('admin.admin_totp'))
        raw = bytes.fromhex(setup['raw'])
        step = _T.match(raw, request.form.get('code', ''))
        if step is None:
            flash('Код не подошёл — проверьте время на телефоне и введите новый код', 'danger')
            return redirect(url_for('admin.admin_totp') + '#setup')
        session['totp_codes'] = _T.enable(ServerSetting, user, raw, _totp_sk(), used_step=step)
        session.pop('totp_setup', None)
        session['totp_ok'] = user
        security_log.warning('admin_totp_enabled', username=user, ip=request.remote_addr)
        flash('Вход с кодом включён. Сохраните резервные коды — они показываются один раз', 'success')
    elif act in ('disable', 'new_backup'):
        if not _T.verify(ServerSetting, user, request.form.get('code', ''), _totp_sk()):
            flash('Код не подошёл', 'danger')
            return redirect(url_for('admin.admin_totp'))
        if act == 'disable':
            if _T.required(ServerSetting):
                flash('Вход с кодом обязателен для всех — отключить нельзя', 'warning')
                return redirect(url_for('admin.admin_totp'))
            _T.disable(ServerSetting, user)
            session.pop('totp_ok', None)
            security_log.warning('admin_totp_disabled', username=user, ip=request.remote_addr)
            flash('Вход с кодом выключен', 'info')
        else:
            raw = _T.get_raw(ServerSetting, user, _totp_sk())
            last = int(ServerSetting.get(_T._k('last', user), '0') or 0)
            session['totp_codes'] = _T.enable(ServerSetting, user, raw, _totp_sk(), used_step=last)
            flash('Новые резервные коды — старые больше не действуют', 'success')
    elif act in ('reset_other', 'require') and session.get('admin_is_super'):
        if act == 'reset_other':
            other = request.form.get('user', '')
            if other and other != user:
                _T.disable(ServerSetting, other)
                security_log.warning('admin_totp_reset', username=other, by=user, ip=request.remote_addr)
                flash(f'Вход с кодом для {other} сброшен — настроит заново при входе', 'info')
        else:
            on = request.form.get('on') == '1'
            if on and not _T.enabled(ServerSetting, user):
                flash('Сначала включите вход с кодом для себя', 'warning')
            else:
                ServerSetting.set('totp_required_all', '1' if on else '', _T.CAT)
                flash('Вход с кодом ' + ('обязателен для всех администраторов' if on else 'по желанию'), 'success')
    return redirect(url_for('admin.admin_totp'))

# ═══ users_page_v2: страница «Администраторы» ═══════════════════════════════
def _au_when(dt):
    """Последний вход: по Москве и «сколько назад»."""
    from datetime import datetime as _d, timezone as _tz
    if not dt:
        return None
    if isinstance(dt, str):
        try:
            dt = _d.fromisoformat(dt)
        except ValueError:
            return None
    d = dt if dt.tzinfo else dt.replace(tzinfo=_tz.utc)
    try:
        from zoneinfo import ZoneInfo
        loc = d.astimezone(ZoneInfo('Europe/Moscow'))
    except Exception:
        loc = d
    h = (_d.now(_tz.utc) - d).total_seconds() / 3600
    ago = 'меньше часа назад' if h < 1 else (f'{int(h)} ч назад' if h < 24 else (f'{int(h // 24)} дн. назад'))
    return {'exact': loc.strftime('%d.%m.%Y %H:%M'), 'ago': ago}


def _au_rows(users):
    env_user = current_app.config.get('ADMIN_USERNAME', 'admin')
    rows = []
    if current_app.config.get('ADMIN_PASSWORD'):
        rows.append({'env': True, 'id': None, 'user': env_user, 'name': 'Резервный вход из файла .env', 'email': None,
                     'super': True, 'active': True, 'totp': _T.enabled(ServerSetting, env_user),
                     'last': _au_when(ServerSetting.get(f'admin_last_login:{env_user}', '') or None)})
    for u in users:
        rows.append({'env': False, 'id': u.id, 'user': u.username, 'name': u.full_name, 'email': u.email,
                     'super': bool(u.is_superadmin), 'active': bool(u.is_active), 'totp': _T.enabled(ServerSetting, u.username),
                     'last': _au_when(u.last_login)})
    return rows


@bp.after_app_request
def _au_track_env_login(resp):
    """Последний вход главного администратора из .env (у него нет строки в базе)."""
    try:
        if request.method == 'POST' and request.endpoint in ('admin.admin_login', 'admin.admin_login_alias', 'admin.admin_totp_verify') \
                and session.get('admin_logged_in') and session.get('admin_username') == current_app.config.get('ADMIN_USERNAME', 'admin'):
            from datetime import datetime as _d, timezone as _tz
            ServerSetting.set(f'admin_last_login:{session.get("admin_username")}', _d.now(_tz.utc).isoformat(), 'security_totp')
    except Exception:
        pass
    return resp


@bp.app_context_processor
def _au_ctx():
    return {'au_rows': _au_rows, 'au_required': lambda: _T.required(ServerSetting), 'au_csrf': _csrf_token}


def _pv_bot_reasons():
    """ls-pv-honest: почему заходы признаны роботами — для вкладки «Посещения»."""
    try:
        return PageView.bot_reasons(days=14)
    except Exception:
        return []
