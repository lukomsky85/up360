"""Сводка куратора (3.2.99): неделя группы на одной странице и еженедельная рассылка."""
from datetime import date, timedelta

from flask import (Blueprint, abort, current_app, flash, redirect, render_template, request, url_for)

from decorators import login_required
from utils import curator_digest as CD
from utils.journal import current_user

curator_bp = Blueprint('curator', __name__, url_prefix='/curator')


@curator_bp.route('/')
@login_required
def index():
    user = current_user()
    groups = CD.groups_for(user)
    if not groups:
        flash('Вы не назначены куратором ни одной группы.', 'info')
        return redirect('/')
    gid = request.args.get('group_id', type=int)
    group = next((g for g in groups if g.id == gid), None) or groups[0]
    try:
        monday = date.fromisoformat(request.args.get('week') or '')
    except ValueError:
        monday = None
    if monday is None:
        today = date.today()
        monday = today - timedelta(days=today.weekday())        # на странице — текущая неделя
    d_from, d_to = CD.week_bounds(monday)
    is_admin = user.role_name == 'admin'
    return render_template('curator/index.html', groups=groups, group=group, d=CD.build(group, d_from, d_to),
                           prev_week=(d_from - timedelta(days=7)).isoformat(),
                           next_week=(d_from + timedelta(days=7)).isoformat(),
                           is_current=d_from <= date.today() <= d_to, is_future=d_from > date.today(),
                           is_admin=is_admin, enabled=CD.enabled() if is_admin else None,
                           last_sent=_last_sent() if is_admin else None, risk_rules=CD,
                           no_curator=[g for g in groups if not g.curator_id] if user.role_name in ('admin', 'dean') else [])


def _last_sent():
    from models import SystemSetting
    s = SystemSetting.query.filter_by(key=CD.LAST_KEY).first()
    return (s.value or '') if s else ''


@curator_bp.route('/settings', methods=['POST'])
@login_required
def settings():
    user = current_user()
    if not user or user.role_name != 'admin':
        abort(403)
    from utils.settings import set_setting
    on = request.form.get('enabled') == '1'
    set_setting(CD.ENABLED_KEY, on, category='notifications',
                description='Еженедельная сводка кураторам по понедельникам')
    flash('Еженедельная сводка кураторам включена' if on else 'Еженедельная сводка кураторам выключена', 'success')
    return redirect(request.referrer or url_for('curator.index'))


@curator_bp.route('/send-now', methods=['POST'])
@login_required
def send_now():
    user = current_user()
    if not user or user.role_name != 'admin':
        abort(403)
    d_from, d_to = CD.week_bounds()
    groups, recipients = CD.send_all(d_from, d_to, base_url=request.host_url)
    if recipients:
        flash(f'Сводка за {CD.week_label(d_from, d_to)} отправлена: групп {groups}, получателей {recipients}', 'success')
    else:
        flash('Некому отправить: ни у одной группы нет куратора с учётной записью в системе', 'warning')
    return redirect(request.referrer or url_for('curator.index'))


def _is_curator():
    """Показывать ли пункт меню «Сводка куратора»."""
    from flask import session
    if not session.get('user_id'):
        return False
    try:
        from models import StudentGroup
        from utils.journal import VIEW_ALL_ROLES
        user = current_user()
        if not user:
            return False
        if user.role_name in VIEW_ALL_ROLES:
            return True
        return bool(user.teacher_id) and StudentGroup.active().filter_by(curator_id=user.teacher_id).first() is not None
    except Exception:
        return False


def init_app(app):
    app.register_blueprint(curator_bp)

    @app.context_processor
    def _curator_ctx():
        return {'is_curator': _is_curator()}

    @app.before_request
    def _curator_weekly():
        if app.testing or request.endpoint in (None, 'static'):
            return None
        try:
            CD.maybe_send_weekly(current_app._get_current_object(), base_url=request.host_url)
        except Exception as e:                  # сводка не должна мешать работе
            app.logger.warning(f'Сводка кураторам: {e}')
        return None
