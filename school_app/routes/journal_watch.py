"""«Ведение журнала» (3.7.31): кто заполняет журнал, кто нет; напомнить; еженедельные напоминания."""
import threading

from flask import Blueprint, current_app, flash, redirect, render_template, request, url_for

from decorators import login_required
from utils import journal_watch as JW
from utils.journal import current_user

journal_watch_bp = Blueprint('journal_watch', __name__, url_prefix='/journal-watch')


def _viewer():
    u = current_user()
    if not u or (u.role_name or '') not in JW.VIEW_ROLES:
        flash('Страница «Ведение журнала» доступна администратору, методисту, деканату и заведующему кафедрой', 'warning')
        return None
    return u


@journal_watch_bp.route('/')
@login_required
def index():
    u = _viewer()
    if not u:
        return redirect(url_for('auth.dashboard_by_role'))
    days = request.args.get('days', type=int) or JW.WINDOW_DAYS
    days = days if days in (7, 14, 30) else JW.WINDOW_DAYS
    data = JW.table(u, days)
    depts = sorted({r['dept'] for r in data['rows'] if r['dept']})
    return render_template('journal_watch/index.html', d=data, days=days, depts=depts,
                           is_admin=u.role_name == 'admin', enabled=JW.enabled(), can_remind=u.role_name in ('admin', 'dean', 'methodist'))


@journal_watch_bp.route('/remind', methods=['POST'])
@login_required
def remind():
    u = _viewer()
    if not u or u.role_name not in ('admin', 'dean', 'methodist'):
        return redirect(url_for('journal_watch.index'))
    try:
        from utils.demo import is_demo
        if is_demo():
            flash('В демо-версии напоминания не отправляются', 'warning')
            return redirect(url_for('journal_watch.index'))
    except Exception:
        pass
    ids = {int(x) for x in request.form.getlist('ids') if x.isdigit()}
    if not ids:
        flash('Отметьте преподавателей', 'warning')
        return redirect(url_for('journal_watch.index'))
    app, base = current_app._get_current_object(), request.host_url

    def run():
        with app.test_request_context('/', base_url=base):
            try:
                n, s = JW.remind_teachers(teacher_ids=ids, base_url=base)
                app.logger.info(f'Напоминание о журнале: уведомлений {n}, писем {s}')
            except Exception as e:
                app.logger.warning(f'Напоминание о журнале: {e}')
    threading.Thread(target=run, name='journal-remind-now', daemon=True).start()
    flash(f'Напоминания отправляются: {len(ids)}. Каждому — уведомление в системе, '
          f'а у кого подтверждена почта — ещё и письмо.', 'success')
    return redirect(url_for('journal_watch.index', days=request.form.get('days') or None))


@journal_watch_bp.route('/toggle', methods=['POST'])
@login_required
def toggle():
    u = current_user()
    if not u or u.role_name != 'admin':
        return redirect(url_for('journal_watch.index'))
    on = request.form.get('on') == '1'
    JW.set_enabled(on)
    flash('Еженедельные напоминания ' + ('включены' if on else 'выключены'), 'success')
    return redirect(url_for('journal_watch.index'))


def init_app(app):
    app.register_blueprint(journal_watch_bp)

    @app.before_request
    def _journal_weekly():
        if app.testing or request.endpoint in (None, 'static') or (request.endpoint or '').endswith('.static'):
            return None
        try:
            JW.maybe_weekly(current_app._get_current_object(), base_url=request.host_url)
        except Exception as e:                       # напоминания не должны мешать работе
            app.logger.warning(f'Напоминания о журнале: {e}')
        return None
