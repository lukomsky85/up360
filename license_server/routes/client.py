"""License Server — маршруты Client."""
import os, json, logging, secrets, subprocess, threading
from functools import wraps
from datetime import datetime, timezone, timedelta
from flask import (request, session, redirect, url_for,
                   render_template, jsonify, flash, send_file, Blueprint, abort)
from extensions import db, limiter
from models import FeedbackAttachment, utcnow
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
bp  = Blueprint('client', __name__)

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
        client_id = session.get('client_id')
        if not client_id:
            return redirect(url_for('client.client_login'))
        acc = db.session.get(ClientAccount, client_id)
        if not acc or not acc.is_active:
            session.clear()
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




@bp.route('/restore', methods=['GET', 'POST'])
@limiter.limit('5 per hour', methods=['POST'])
def restore_access():
    """Восстановление доступа по email."""
    base_domain = ServerSetting.get('base_domain',
                  os.environ.get('BASE_DOMAIN', 'example.ru'))
    email = request.args.get('email', '') or request.form.get('email', '')
    sent = False
    error = None

    if request.method == 'POST':
        email = request.form.get('email', '').strip().lower()
        acc = ClientAccount.query.filter_by(email=email).first()
        if acc:
            # Пароль НЕ меняем — отправляем одноразовую ссылку (действует 1 час).
            # В БД храним только хеш токена.
            import hashlib as _hl, time as _tm
            _token = secrets.token_urlsafe(32)
            ServerSetting.set(f'pwreset_{_hl.sha256(_token.encode()).hexdigest()}',
                              f'{acc.id}:{int(_tm.time()) + 3600}', 'pwreset')
            _link = f'https://{base_domain}/restore/{_token}'
            # Отправляем письмо
            try:
                subject = 'Восстановление доступа — Учебный План 360°'
                body = (
                    f"Здравствуйте!\n\n"
                    f"Кто-то (возможно, вы) запросил восстановление доступа к личному кабинету.\n\n"
                    f"Чтобы задать новый пароль, перейдите по ссылке (действует 1 час):\n"
                    f"{_link}\n\n"
                    f"Если вы не запрашивали восстановление — просто проигнорируйте письмо, "
                    f"ваш текущий пароль не изменился.\n\n"
                    f"С уважением,\nУчебный План 360°"
                )
                try:
                    from utils import _brand_email
                    _t, _h = _brand_email('Восстановление доступа к личному кабинету',
                        intro='Кто-то (возможно, вы) запросил новый пароль для личного кабинета Учебного Плана 360°.',
                        note='Ссылка действует 1 час. Если вы ничего не запрашивали, просто удалите письмо — пароль не изменился.',
                        button=('Задать новый пароль', _link))
                except Exception:
                    _h = None
                _send_email(email, subject, body, _h)
                sent = True
                log.info(f'Restore access sent to {email}')
            except Exception as e:
                log.warning(f'Restore email failed: {e}')
                error = 'Ошибка отправки письма. Обратитесь в поддержку.'
        else:
            # Не говорим что email не найден (безопасность)
            sent = True

    return render_template('restore_access.html',
                           email=email, sent=sent, error=error,
                           base_domain=base_domain)


_RESET_FORM = '''<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Новый пароль — Учебный План 360°</title>
<style>
 body{font-family:system-ui,sans-serif;background:#f4f6fa;margin:0;padding:40px 16px;color:#1e293b}
 .card{max-width:400px;margin:0 auto;background:#fff;border-radius:12px;padding:28px;box-shadow:0 2px 12px rgba(0,0,0,.06)}
 h1{font-size:1.3rem;margin:0 0 16px} label{display:block;font-size:.9rem;margin:12px 0 4px}
 input{width:100%;box-sizing:border-box;padding:10px;border:1px solid #cbd5e1;border-radius:8px;font-size:1rem}
 button{margin-top:18px;width:100%;padding:11px;border:0;border-radius:8px;background:#1a56db;color:#fff;font-size:1rem;cursor:pointer}
 .err{background:#fee2e2;color:#991b1b;padding:10px;border-radius:8px;margin-bottom:12px}
 .ok{background:#dcfce7;color:#166534;padding:10px;border-radius:8px}
 a{color:#1a56db}
</style></head><body><div class="card">
{% if state == 'invalid' %}
  <h1>Ссылка недействительна</h1>
  <p>Ссылка устарела или уже использована.</p>
  <p><a href="/restore">Запросить новую ссылку</a></p>
{% elif state == 'done' %}
  <h1>Пароль изменён</h1>
  <p class="ok">Теперь вы можете войти с новым паролем.</p>
  <p><a href="/login">Перейти ко входу</a></p>
{% else %}
  <h1>Новый пароль</h1>
  {% if error %}<div class="err">{{ error }}</div>{% endif %}
  <form method="post">
    <input type="hidden" name="_csrf_token" value="{{ csrf_token() }}">
    <label>Новый пароль (не менее 8 символов)</label>
    <input type="password" name="password" required minlength="8" autocomplete="new-password">
    <label>Повторите пароль</label>
    <input type="password" name="password2" required minlength="8" autocomplete="new-password">
    <button type="submit">Сохранить пароль</button>
  </form>
{% endif %}
</div></body></html>'''


@bp.route('/restore/<token>', methods=['GET', 'POST'])
@limiter.limit('10 per hour', methods=['POST'])
def restore_by_token(token):
    # Установка нового пароля по одноразовой ссылке из письма.
    import hashlib as _hl, time as _tm
    from flask import render_template_string
    key = f'pwreset_{_hl.sha256(token.encode()).hexdigest()}'
    row = ServerSetting.query.filter_by(key=key).first()
    acc = None
    if row and row.value:
        try:
            acc_id, exp = row.value.split(':', 1)
            if int(exp) >= _tm.time():
                acc = ClientAccount.query.get(int(acc_id))
        except ValueError:
            pass
    if not acc or not acc.is_active:
        if row:
            db.session.delete(row)
            db.session.commit()
        return render_template_string(_RESET_FORM, state='invalid', error=None), 400

    error = None
    if request.method == 'POST':
        p1 = request.form.get('password', '')
        p2 = request.form.get('password2', '')
        if not _csrf_check():
            error = 'Сессия устарела — обновите страницу и попробуйте снова'
        elif len(p1) < 8:
            error = 'Пароль должен быть не короче 8 символов'
        elif p1 != p2:
            error = 'Пароли не совпадают'
        else:
            acc.set_password(p1)
            acc.plain_password = None
            db.session.delete(row)
            db.session.commit()
            log.info(f'Пароль личного кабинета изменён по ссылке: {acc.email}')
            return render_template_string(_RESET_FORM, state='done', error=None)
    return render_template_string(_RESET_FORM, state='form', error=error)


@bp.route('/login', methods=['GET', 'POST'])
@limiter.limit('10 per minute')
def client_login():
    """Вход в личный кабинет клиента."""
    if session.get('client_id'):
        return redirect(url_for('client.client_dashboard'))

    error = None
    if request.method == 'POST':
        email = request.form.get('email', '').strip().lower()
        pwd   = request.form.get('password', request.form.get('pwd', '')).strip()
        acc   = ClientAccount.query.filter_by(email=email, is_active=True).first()
        if acc and acc.check_password(pwd):
            session.clear()
            session['client_id']   = acc.id
            session['client_email']= acc.email
            session['client_name'] = acc.name
            acc.last_login = utcnow()
            db.session.commit()
            return redirect(url_for('client.client_dashboard'))
        error = 'Неверный email или пароль'

    return render_template('client_login.html', error=error, logo_url=ServerSetting.get('email_logo_url', ''))



@bp.route('/logout-client')
def client_logout():
    session.pop('client_id', None)
    session.pop('client_email', None)
    session.pop('client_name', None)
    return redirect(url_for('client.client_login'))



@bp.route('/dashboard')
@require_client
def client_dashboard():
    """Личный кабинет — обзор систем клиента."""
    import subprocess, os
    acc  = ClientAccount.query.get(session['client_id'])
    if not acc: return redirect(url_for("client.client_logout"))
    regs = acc.registrations

    base_domain = ServerSetting.get('base_domain',
                  os.environ.get('BASE_DOMAIN', 'example.ru'))

    instances = []
    from utils import _selfhosted_license, _selfhosted_release, SELF_HOSTED_PLANS
    _rel = _selfhosted_release()
    for reg in regs:
        svc = f'schoolplan-{reg.subdomain}'
        if reg.plan in SELF_HOSTED_PLANS:
            status = 'self'
        else:
          try:
            r = subprocess.run(['systemctl', 'is-active', svc],
                               capture_output=True, text=True, timeout=3)
            status = r.stdout.strip()
          except Exception:
            status = 'unknown'
        deletion_days_left = None
        if reg.deletion_requested_at:
            from datetime import timedelta, timezone as _tz
            dra = reg.deletion_requested_at
            if dra.tzinfo is None:
                dra = dra.replace(tzinfo=_tz.utc)
            target = dra + timedelta(days=30)
            deletion_days_left = max(0, (target - utcnow()).days)
        item = {'reg': reg, 'status': status,
                'url': f'http://{reg.subdomain}.{base_domain}',
                'deletion_days_left': deletion_days_left}
        if reg.plan in SELF_HOSTED_PLANS:
            item.update(url='', lic_key=_selfhosted_license(reg).key, release=_rel)
        instances.append(item)

    deletion_pending = any(i['deletion_days_left'] is not None for i in instances)

    return render_template('client_dashboard.html',
                           acc=acc, instances=instances,
                           base_domain=base_domain,
                           deletion_pending=deletion_pending)



@bp.route('/dashboard/instance/<int:rid>/restart', methods=['POST'])
@require_client
def client_restart_instance(rid):
    """Клиент перезапускает свой инстанс."""
    _r = Registration.query.get(rid)
    if _r and _r.plan in ('self_hosted', 'license_only'):
        flash('Система установлена на вашем сервере — управляйте ей там', 'warning')
        return redirect(url_for('client.client_dashboard'))
    import subprocess
    acc = ClientAccount.query.get(session['client_id'])
    reg = Registration.query.get_or_404(rid)

    # Проверяем что это инстанс этого клиента
    if reg.admin_email.lower() != acc.email.lower():
        flash('Нет доступа', 'danger')
        return redirect(url_for('client.client_dashboard'))

    svc = f'schoolplan-{reg.subdomain}'
    try:
        subprocess.run(['systemctl', 'restart', svc], check=True, timeout=15)
        flash(f'✅ {reg.subdomain} перезапущен', 'success')
    except Exception as e:
        flash(f'❌ Ошибка: {e}', 'danger')

    return redirect(url_for('client.client_dashboard'))


@bp.route('/dashboard/instance/<int:rid>/reset-admin-password', methods=['POST'])
@require_client
def client_reset_instance_admin_password(rid):
    """Клиент сбрасывает пароль пользователя admin своего инстанса SchoolPlan."""
    _r = Registration.query.get(rid)
    if _r and _r.plan in ('self_hosted', 'license_only'):
        flash('Система установлена на вашем сервере — управляйте ей там', 'warning')
        return redirect(url_for('client.client_dashboard'))
    from werkzeug.security import generate_password_hash
    acc = ClientAccount.query.get(session['client_id'])
    reg = Registration.query.get_or_404(rid)
    if reg.admin_email.lower() != acc.email.lower():
        flash('Нет доступа', 'danger')
        return redirect(url_for('client.client_dashboard'))
    deploy_root = ServerSetting.get('deploy_root',
                  os.environ.get('DEPLOY_ROOT', '/opt/schoolplan'))
    db_path = f'{deploy_root}/{reg.subdomain}/instance/school.db'
    if not os.path.exists(db_path):
        flash('❌ Не удалось найти базу данных инстанса', 'danger')
        return redirect(url_for('client.client_dashboard'))
    new_pass = secrets.token_urlsafe(9)
    pw_hash = generate_password_hash(new_pass)
    try:
        import sqlite3
        conn = sqlite3.connect(db_path, timeout=10)
        cur = conn.cursor()
        cur.execute("UPDATE users SET password_hash = ? WHERE username = 'admin'", (pw_hash,))
        if cur.rowcount == 0:
            conn.close()
            flash('❌ Пользователь admin не найден в базе инстанса', 'danger')
            return redirect(url_for('client.client_dashboard'))
        conn.commit()
        conn.close()
    except Exception as e:
        log.error(f'reset-admin-password sqlite error for {reg.subdomain}: {e}')
        flash(f'❌ Ошибка при сбросе пароля: {e}', 'danger')
        return redirect(url_for('client.client_dashboard'))
    base_domain = ServerSetting.get('base_domain',
                  os.environ.get('BASE_DOMAIN', 'example.ru'))
    instance_url = f'https://{reg.subdomain}.{base_domain}'
    try:
        from utils import _brand_email
        _t, html_body = _brand_email(f'Новый пароль администратора — {reg.org_name}',
            intro='Пароль пользователя admin в вашей системе сброшен по запросу из личного кабинета.',
            rows=[('Адрес системы', instance_url, 'link'), ('Логин', 'admin', 'code'), ('Новый пароль', new_pass, 'code')],
            note='Смените пароль после входа: Профиль → Безопасность.', button=('Войти в систему', instance_url + '/login'))
    except Exception as e:
        log.warning(f'reset-admin-password render_email: {e}')
        html_body = None
    body = (f'Пароль администратора инстанса «{reg.org_name}» сброшен.\n\n'
            f'Адрес: {instance_url}\n'
            f'Логин: admin\n'
            f'Новый пароль: {new_pass}\n')
    try:
        _send_email(acc.email, f'Новый пароль администратора — {reg.org_name}', body, html_body)
    except Exception as e:
        log.warning(f'reset-admin-password send_email: {e}')
    flash(f'✅ Новый пароль администратора: {new_pass} (также отправлен на {acc.email})', 'success')
    return redirect(url_for('client.client_dashboard'))


@bp.route('/dashboard/install/<int:rid>')
@require_client
def client_install(rid):
    """Ключ, архив и команда установки для системы на своём сервере."""
    from utils import _selfhosted_license, _selfhosted_release, SELF_HOSTED_PLANS
    acc = ClientAccount.query.get(session['client_id'])
    if not acc:
        return redirect(url_for('client.client_logout'))
    reg = Registration.query.get(rid)
    if not reg or reg.id not in [r.id for r in acc.registrations] or reg.plan not in SELF_HOSTED_PLANS:
        abort(404)
    base_domain = ServerSetting.get('base_domain', os.environ.get('BASE_DOMAIN', 'example.ru'))
    return render_template('register_download.html', reg=reg, base_domain=base_domain,
                           lic_key=_selfhosted_license(reg).key, rel=_selfhosted_release())


@bp.route('/dashboard/profile', methods=['GET', 'POST'])
@require_client
def client_profile():
    """Смена пароля и данных профиля."""
    acc = ClientAccount.query.get(session['client_id'])
    msg_ok = msg_err = None

    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'change_password':
            cur  = request.form.get('current_password', '')
            new1 = request.form.get('new_password', '')
            new2 = request.form.get('confirm_password', '')
            if not acc.check_password(cur):
                msg_err = 'Неверный текущий пароль'
            elif len(new1) < 8:
                msg_err = 'Новый пароль слишком короткий (минимум 8 символов)'
            elif new1 != new2:
                msg_err = 'Пароли не совпадают'
            else:
                acc.set_password(new1)
                db.session.commit()
                msg_ok = '✅ Пароль изменён'
        elif action == 'change_name':
            name = request.form.get('name', '').strip()
            if name:
                acc.name = name
                session['client_name'] = name
                db.session.commit()
                msg_ok = '✅ Имя обновлено'

    return render_template('client_profile.html',
                           acc=acc, msg_ok=msg_ok, msg_err=msg_err)


@bp.route('/dashboard/profile/export')
@require_client
def client_profile_export():
    """Экспорт персональных данных клиента (152-ФЗ, право на доступ)."""
    from flask import Response
    import json as _json

    acc = ClientAccount.query.get(session['client_id'])
    if not acc:
        return redirect(url_for("client.client_logout"))

    regs = acc.registrations
    license_ids = [r.license_id for r in regs if r.license_id]

    tickets_q = FeedbackItem.query.filter(
        (FeedbackItem.license_id.in_(license_ids)) |
        (FeedbackItem.page_url == f'client-cabinet:{acc.email}')
    ) if license_ids else FeedbackItem.query.filter_by(page_url=f'client-cabinet:{acc.email}')

    data = {
        'export_date': utcnow().isoformat(),
        'account': {
            'id': acc.id,
            'email': acc.email,
            'name': acc.name,
            'created_at': acc.created_at.isoformat() if acc.created_at else None,
            'last_login': acc.last_login.isoformat() if acc.last_login else None,
        },
        'registrations': [{
            'id': r.id,
            'org_name': r.org_name,
            'subdomain': r.subdomain,
            'admin_email': r.admin_email,
            'admin_name': r.admin_name,
            'plan': r.plan,
            'institution_type': r.institution_type,
            'status': r.status,
            'created_at': r.created_at.isoformat() if r.created_at else None,
            'deployed_at': r.deployed_at.isoformat() if r.deployed_at else None,
            'consent_pd_at': r.consent_pd_at.isoformat() if r.consent_pd_at else None,
        } for r in regs],
        'support_tickets': [{
            'id': t.id,
            'title': t.title,
            'description': t.description,
            'status': t.status,
            'created_at': t.created_at.isoformat() if t.created_at else None,
        } for t in tickets_q.all()],
    }

    response = Response(_json.dumps(data, ensure_ascii=False, indent=2),
                         mimetype='application/json')
    response.headers['Content-Disposition'] = f'attachment; filename=my_data_{acc.id}.json'
    return response


@bp.route('/dashboard/cancel-deletion', methods=['POST'])
@require_client
def client_cancel_deletion():
    """Клиент отменяет собственный запрос на удаление данных (152-ФЗ)."""
    acc = ClientAccount.query.get(session['client_id'])
    if not acc:
        return redirect(url_for("client.client_logout"))

    for r in acc.registrations:
        if r.deletion_requested_at:
            r.deletion_requested_at = None
    db.session.commit()

    flash('Запрос на удаление отменён. Ваши данные не будут удалены.', 'success')
    return redirect(url_for('client.client_dashboard'))


@bp.route('/dashboard/profile/delete-request', methods=['POST'])
@require_client
def client_profile_delete_request():
    """Запрос на удаление аккаунта и связанных данных (152-ФЗ, право на удаление)."""
    acc = ClientAccount.query.get(session['client_id'])
    if not acc:
        return redirect(url_for("client.client_logout"))

    regs = acc.registrations
    reg_info = ', '.join(f'{r.org_name} ({r.subdomain})' for r in regs) or 'нет активных систем'

    item = FeedbackItem(
        license_id   = regs[0].license_id if regs and regs[0].license_id else None,
        type         = 'other',
        priority     = 'high',
        title        = f'Запрос на удаление аккаунта: {acc.email}',
        description  = (
            f'Клиент {acc.name} ({acc.email}) запросил удаление аккаунта и связанных '
            f'персональных данных в соответствии с Федеральным законом № 152-ФЗ.\n\n'
            f'Связанные системы: {reg_info}\n\n'
            f'Согласно п. 8.4 Публичной оферты данные должны быть удалены не позднее '
            f'30 дней с момента подтверждения запроса.'
        ),
        page_url     = f'client-cabinet:{acc.email}',
        status       = 'new',
    )
    db.session.add(item)

    # Помечаем все регистрации клиента к удалению через 30 дней
    for r in regs:
        if not r.deletion_requested_at:
            r.deletion_requested_at = utcnow()

    db.session.commit()

    try:
        from routes.admin import notify_new_ticket
        notify_new_ticket(item, regs[0] if regs else None)
    except Exception:
        log.debug("suppressed exception", exc_info=True)

    flash('Запрос на удаление принят. Данные будут удалены автоматически через 30 дней. '
          'Если вы измените решение, обратитесь в поддержку до истечения этого срока.', 'success')
    return redirect(url_for('client.client_profile'))



@bp.route('/dashboard/support', methods=['GET', 'POST'])
@require_client
def client_support():
    """Форма обращения в поддержку + история."""
    acc  = ClientAccount.query.get(session['client_id'])
    sent = False

    if request.method == 'POST':
        subject = request.form.get('subject', '').strip()
        body    = request.form.get('body', '').strip()[:MAX_DESCRIPTION_LEN]
        subject = subject[:200]
        reg_id  = request.form.get('instance_id', type=int)
        if subject and body:
            reg = None
            if reg_id:
                reg = Registration.query.filter_by(
                    id=reg_id, admin_email=acc.email
                ).first()
                if not reg:
                    abort(403, 'Инстанс не принадлежит текущему клиенту')
            item = FeedbackItem(
                license_id   = reg.license_id if reg else None,
                type         = request.form.get('type', 'question'),
                priority     = 'medium',
                title        = subject,
                description  = body,
                page_url     = f'client-cabinet:{acc.email}',
                status       = 'new',
            )
            db.session.add(item)
            db.session.commit()

            # Прикреплённый файл (опционально)
            _saved, _failed = _save_feedback_files(item.id, None, request.files.getlist('attachment'), 'client')
            if _failed:
                flash('Не все файлы загружены: ' + '; '.join(_failed), 'error')

            try:
                from routes.admin import notify_new_ticket
                notify_new_ticket(item, reg)
            except Exception:
                log.debug("suppressed exception", exc_info=True)
            sent = True
            return redirect(url_for('client.client_tickets'))

    if not acc: return redirect(url_for("client.client_logout"))
    regs = acc.registrations
    return render_template('client_support.html',
                           acc=acc, regs=regs, sent=sent)



@bp.route('/dashboard/tickets')
@require_client
def client_tickets():
    """История обращений клиента."""
    acc  = ClientAccount.query.get(session['client_id'])
    if not acc: return redirect(url_for("client.client_logout"))
    regs = acc.registrations

    # Собираем обращения по всем лицензиям клиента
    license_ids = [r.license_id for r in regs if r.license_id]
    if license_ids:
        tickets = FeedbackItem.query\
            .filter(FeedbackItem.license_id.in_(license_ids))\
            .order_by(FeedbackItem.created_at.desc())\
            .all()
    else:
        # Ищем по email в page_url
        tickets = FeedbackItem.query\
            .filter(FeedbackItem.page_url == f'client-cabinet:{acc.email}')\
            .order_by(FeedbackItem.created_at.desc())\
            .all()

    return render_template('client_tickets.html', acc=acc, tickets=tickets)



def _ticket_allowed(acc, ticket):
    """Обращение принадлежит клиенту: по его лицензиям или создано из его кабинета."""
    if not acc or not ticket:
        return False
    license_ids = [r.license_id for r in acc.registrations if r.license_id]
    return ticket.license_id in license_ids or ticket.page_url == f'client-cabinet:{acc.email}'


def _ts(dt):
    """(ISO с поясом для браузера, текст по UTC на случай без JS)."""
    aware = _make_aware(dt) if dt else None
    if not aware:
        return '', ''
    return aware.isoformat(), aware.strftime('%d.%m.%Y %H:%M') + ' UTC'


def _ticket_timeline(ticket, acc):
    """Лента переписки: исходное обращение, сообщения, файлы — по времени."""
    from models import restore_plaintext_body
    def _initial(name):
        return ((name or '').strip()[:1] or 'В').upper()
    msgs = FeedbackMessage.query.filter_by(feedback_id=ticket.id).order_by(FeedbackMessage.created_at.asc()).all()
    atts = FeedbackAttachment.query.filter_by(feedback_id=ticket.id).order_by(FeedbackAttachment.created_at.asc()).all()
    by_msg = {}
    loose = []
    for a in atts:
        (by_msg.setdefault(a.message_id, []) if a.message_id else loose).append(a)

    items = []
    iso, text = _ts(ticket.created_at)
    who0 = (ticket.username or '').strip() or 'Вы'
    items.append({'support': False, 'who': who0, 'initial': _initial(who0 if who0 != 'Вы' else acc.name), 'body': ticket.description or '',
                  'files': [], 'iso': iso, 'text': text, 'at': _make_aware(ticket.created_at)})
    for m in msgs:
        iso, text = _ts(m.created_at)
        sup = m.sender_type != 'client'
        who = (m.sender_name or 'Поддержка') if sup else ((m.sender_name or '').strip() or 'Вы')
        items.append({'support': sup, 'who': who, 'initial': _initial(who),
                      'body': restore_plaintext_body(m), 'files': by_msg.get(m.id, []), 'iso': iso, 'text': text,
                      'at': _make_aware(m.created_at)})
    if not any(i['support'] for i in items) and ticket.developer_response:
        iso, text = _ts(ticket.responded_at)          # ответ до появления истории переписки
        items.append({'support': True, 'who': 'Поддержка', 'initial': 'П', 'body': ticket.developer_response,
                      'files': [], 'iso': iso, 'text': text, 'at': _make_aware(ticket.responded_at)})
    for a in loose:
        iso, text = _ts(a.created_at)
        sup = a.uploaded_by == 'support'
        items.append({'support': sup, 'who': 'Поддержка' if sup else 'Вы', 'initial': _initial(acc.name), 'body': '',
                      'files': [a], 'iso': iso, 'text': text, 'at': _make_aware(a.created_at)})
    first, rest = items[0], items[1:]
    floor = datetime.min.replace(tzinfo=timezone.utc)
    rest.sort(key=lambda i: i['at'] or floor)
    return [first] + rest


_TRANSLIT = dict(zip('абвгдеёжзийклмнопрстуфхцчшщъыьэюя',
                     ['a', 'b', 'v', 'g', 'd', 'e', 'yo', 'zh', 'z', 'i', 'y', 'k', 'l', 'm', 'n', 'o', 'p', 'r', 's',
                      't', 'u', 'f', 'kh', 'ts', 'ch', 'sh', 'shch', '', 'y', '', 'e', 'yu', 'ya']))


def _clean_upload_name(name):
    """Имя файла латиницей: «Отчёт по нагрузке (2).pdf» → «Otchyot_po_nagruzke_2.pdf». Без пути и служебных символов."""
    import re as _re, unicodedata as _ud
    name = (name or '').replace('\\', '/').rsplit('/', 1)[-1]
    out = []
    for ch in _ud.normalize('NFC', name):
        low = ch.lower()
        if low in _TRANSLIT:
            t = _TRANSLIT[low]
            out.append(t.capitalize() if ch != low and t else t)
        else:
            out.append(ch)
    name = _ud.normalize('NFKD', ''.join(out)).encode('ascii', 'ignore').decode('ascii')
    stem, dot, ext = name.rpartition('.')
    if not dot:
        stem, ext = name, ''
    stem = _re.sub(r'[^A-Za-z0-9_-]+', '_', stem).strip('_-')[:100] or 'file'
    ext = _re.sub(r'[^A-Za-z0-9]', '', ext).lower()[:10]
    return f'{stem}.{ext}' if ext else stem


@bp.route('/dashboard/tickets/<int:tid>')
@require_client
def client_ticket_detail(tid):
    """Детали конкретного обращения."""
    acc    = ClientAccount.query.get(session['client_id'])
    ticket = FeedbackItem.query.get_or_404(tid)

    # Проверяем доступ
    if not acc: return redirect(url_for("client.client_logout"))
    regs = acc.registrations
    license_ids = [r.license_id for r in regs if r.license_id]
    allowed = (
        ticket.license_id in license_ids or
        ticket.page_url == f'client-cabinet:{acc.email}'
    )
    if not allowed:
        return redirect(url_for('client.client_tickets'))

    attachments = FeedbackAttachment.query.filter_by(feedback_id=ticket.id)\
                  .order_by(FeedbackAttachment.created_at.asc()).all()
    timeline = _ticket_timeline(ticket, acc)
    unread = FeedbackMessage.query.filter(FeedbackMessage.feedback_id == ticket.id,
                                          FeedbackMessage.sender_type != 'client',
                                          FeedbackMessage.is_read == False).all()  # noqa: E712
    if unread:
        for m in unread:
            m.is_read, m.read_at = True, utcnow()
        db.session.commit()
    created_iso, created_text = _ts(ticket.created_at)
    return render_template('client_ticket_detail.html',
                           acc=acc, ticket=ticket, attachments=attachments, timeline=timeline,
                           has_support=any(i['support'] for i in timeline),
                           created_iso=created_iso, created_text=created_text)


@bp.route('/dashboard/tickets/<int:tid>/reply', methods=['POST'])
@require_client
def client_ticket_reply(tid):
    """Ответ клиента в обращении (текст и/или файл)."""
    acc = ClientAccount.query.get(session['client_id'])
    ticket = FeedbackItem.query.get_or_404(tid)
    if not acc:
        return redirect(url_for('client.client_logout'))
    if not _ticket_allowed(acc, ticket):
        return redirect(url_for('client.client_tickets'))
    body = (request.form.get('body') or '').strip()[:MAX_MESSAGE_LEN]
    _files = [f for f in request.files.getlist('attachment') if f and f.filename]
    has_file = bool(_files)
    if not body and not has_file:
        flash('Напишите сообщение или прикрепите файл', 'error')
        return redirect(url_for('client.client_ticket_detail', tid=tid))
    msg = FeedbackMessage(feedback_id=ticket.id, sender_type='client',
                          sender_name=(acc.name or acc.email)[:100], body=body or '(файл)')
    db.session.add(msg)
    if ticket.status in ('resolved', 'rejected'):
        ticket.status = 'in_progress'
    ticket.is_read = False
    ticket.updated_at = utcnow()
    db.session.commit()
    _saved, _failed = _save_feedback_files(ticket.id, msg.id, _files, 'client') if has_file else (0, [])
    if _failed:
        flash('Сообщение отправлено, но не все файлы загружены: ' + '; '.join(_failed), 'error')
    else:
        flash('Сообщение отправлено', 'success')
    item_id, msg_id = ticket.id, msg.id
    from flask import current_app as _ca
    app_obj = _ca._get_current_object()
    def _run():
        with app_obj.app_context():
            try:
                from routes.admin import notify_client_message
                _it, _m = FeedbackItem.query.get(item_id), FeedbackMessage.query.get(msg_id)
                if _it and _m:
                    notify_client_message(_it, _m)
            except Exception as _e:
                log.warning(f'notify_client_message (кабинет) #{item_id}: {_e}')
    threading.Thread(target=_run, daemon=True).start()
    return redirect(url_for('client.client_ticket_detail', tid=tid) + '#tkReply')


# ── Создание аккаунта при деплое ─────────────────────────────────────────────
def _create_client_account(email: str, name: str, password: str):
    """Создаёт или обновляет аккаунт клиента."""
    try:
        acc = ClientAccount.query.filter_by(email=email.lower()).first()
        if not acc:
            acc = ClientAccount(email=email.lower(), name=name)
            db.session.add(acc)
        acc.set_password(password)
        db.session.commit()
        log.info(f'Client account created/updated: {email}')
        return acc
    except Exception as e:
        db.session.rollback()
        log.error(f'_create_client_account error: {e}')
        return None


# ══════════════════════════════════════════════════════════════════════════════
# СИСТЕМА БЭКАПОВ
# ══════════════════════════════════════════════════════════════════════════════

BACKUP_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'backups')
os.makedirs(BACKUP_DIR, exist_ok=True)


# ── Вложения к обращениям ───────────────────────────────────────────────────

ALLOWED_ATTACHMENT_EXT = {'png', 'jpg', 'jpeg', 'gif', 'webp', 'pdf',
                           'doc', 'docx', 'xls', 'xlsx', 'txt', 'log', 'zip'}
MAX_ATTACHMENT_SIZE = 10 * 1024 * 1024  # 10 MB
MAX_ATTACHMENTS_PER_MESSAGE = 5          # файлов за одну отправку
MAX_MESSAGE_LEN = 5000                   # символов в сообщении переписки
MAX_DESCRIPTION_LEN = 10000              # символов в описании обращения

_SIG_OLE = b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1'
_SIGNATURES = {
    'png': (b'\x89PNG\r\n\x1a\n',), 'jpg': (b'\xff\xd8\xff',), 'jpeg': (b'\xff\xd8\xff',),
    'gif': (b'GIF87a', b'GIF89a'), 'pdf': (b'%PDF-',),
    'zip': (b'PK\x03\x04', b'PK\x05\x06'), 'docx': (b'PK\x03\x04',), 'xlsx': (b'PK\x03\x04',),
    'doc': (_SIG_OLE,), 'xls': (_SIG_OLE,),
}


def _attachment_content_ok(ext, head):
    """Содержимое файла должно соответствовать расширению (по сигнатуре), а не только называться так."""
    if ext == 'webp':
        return head[:4] == b'RIFF' and head[8:12] == b'WEBP'
    if ext == 'pdf':
        return b'%PDF-' in head[:1024]
    if ext in ('txt', 'log'):
        return b'\x00' not in head                       # текст не содержит нулевых байтов
    sigs = _SIGNATURES.get(ext)
    return bool(sigs) and any(head.startswith(s) for s in sigs)


def delete_feedback_item(item):
    """Удаляет обращение вместе с вложениями: файлы на диске и записи. Сообщения удаляются каскадом ORM.
    Без этого записи вложений оставались «сиротами» и подцеплялись к новым обращениям с тем же номером."""
    upload_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'uploads', 'feedback')
    for att in FeedbackAttachment.query.filter_by(feedback_id=item.id).all():
        try:
            os.remove(os.path.join(upload_dir, os.path.basename(att.stored_name)))
        except FileNotFoundError:
            pass
        except OSError:
            log.warning('не удалось удалить файл вложения %s', att.stored_name, exc_info=True)
        db.session.delete(att)
    db.session.flush()
    db.session.delete(item)


def _save_feedback_files(feedback_id, message_id, files, uploaded_by='client'):
    """Сохраняет несколько файлов. Возвращает (сколько сохранено, список «имя: причина» для отклонённых)."""
    files = [f for f in files if f and f.filename]
    saved, failed = 0, []
    for f in files[:MAX_ATTACHMENTS_PER_MESSAGE]:
        errs = []
        if _save_feedback_attachment(feedback_id, message_id, f, uploaded_by, errors=errs):
            saved += 1
        else:
            failed.append(f'{f.filename}: {errs[0] if errs else "не удалось сохранить"}')
    for f in files[MAX_ATTACHMENTS_PER_MESSAGE:]:
        failed.append(f'{f.filename}: не больше {MAX_ATTACHMENTS_PER_MESSAGE} файлов за раз')
    return saved, failed


def _save_feedback_attachment(feedback_id, message_id, file_obj, uploaded_by='client', errors=None):
    """Сохраняет загруженный файл и создаёт запись FeedbackAttachment.
    При отказе возвращает None, а причину добавляет в `errors` (если передан список)."""
    import secrets
    from werkzeug.utils import secure_filename

    def _no(reason):
        if errors is not None:
            errors.append(reason)
        return None

    if message_id is not None and not FeedbackMessage.query.filter_by(
            id=message_id, feedback_id=feedback_id).first():
        return _no('сообщение не относится к этому обращению')

    filename = _clean_upload_name(file_obj.filename) or secure_filename(file_obj.filename)
    if not filename:
        return _no('недопустимое имя файла')

    ext = filename.rsplit('.', 1)[-1].lower() if '.' in filename else ''
    if ext not in ALLOWED_ATTACHMENT_EXT:
        return _no('формат не поддерживается')

    # Проверка размера
    file_obj.seek(0, 2)
    size = file_obj.tell()
    file_obj.seek(0)
    if size == 0:
        return _no('пустой файл')
    if size > MAX_ATTACHMENT_SIZE:
        return _no('больше 10 МБ')

    # Содержимое должно соответствовать расширению
    head = file_obj.read(8192)
    file_obj.seek(0)
    if not _attachment_content_ok(ext, head):
        return _no('содержимое не соответствует формату .' + ext)

    upload_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               'uploads', 'feedback')
    os.makedirs(upload_dir, exist_ok=True)

    stored_name = f'{secrets.token_hex(12)}.{ext}'
    file_obj.save(os.path.join(upload_dir, stored_name))

    att = FeedbackAttachment(
        feedback_id=feedback_id,
        message_id=message_id,
        filename=filename,
        stored_name=stored_name,
        size_bytes=size,
        uploaded_by=uploaded_by,
    )
    db.session.add(att)
    db.session.commit()
    return att


@bp.route('/dashboard/tickets/<int:tid>/upload', methods=['POST'])
@require_client
def client_ticket_upload(tid):
    """Загрузка файла к существующему обращению (от клиента)."""
    acc = ClientAccount.query.get(session['client_id'])
    ticket = FeedbackItem.query.get_or_404(tid)

    if not acc:
        return redirect(url_for("client.client_logout"))
    regs = acc.registrations
    license_ids = [r.license_id for r in regs if r.license_id]
    allowed = (
        ticket.license_id in license_ids or
        ticket.page_url == f'client-cabinet:{acc.email}'
    )
    if not allowed:
        return redirect(url_for('client.client_tickets'))

    _saved, _failed = _save_feedback_files(ticket.id, None, request.files.getlist('attachment'), 'client')
    if _failed:
        flash('Не все файлы загружены: ' + '; '.join(_failed), 'error')
    return redirect(url_for('client.client_ticket_detail', tid=tid))


@bp.route('/dashboard/attachments/<int:aid>')
@require_client
def client_attachment_download(aid):
    """Скачивание вложения — с проверкой прав доступа."""
    from flask import send_from_directory

    acc = ClientAccount.query.get(session['client_id'])
    att = FeedbackAttachment.query.get_or_404(aid)
    ticket = FeedbackItem.query.get(att.feedback_id)

    if not acc or not ticket:
        return redirect(url_for("client.client_logout"))
    regs = acc.registrations
    license_ids = [r.license_id for r in regs if r.license_id]
    allowed = (
        ticket.license_id in license_ids or
        ticket.page_url == f'client-cabinet:{acc.email}'
    )
    if not allowed:
        return redirect(url_for('client.client_tickets'))

    upload_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               'uploads', 'feedback')
    return send_from_directory(upload_dir, att.stored_name,
                                download_name=att.filename, as_attachment=True)
