"""
routes/update.py — веб-интерфейс системы обновлений
Доступно только администратору.
"""
import json
import threading
from flask import (
    Blueprint, render_template, redirect, url_for,
    flash, jsonify, request, current_app
)
from decorators import login_required, admin_required

update_bp = Blueprint('update', __name__, url_prefix='/admin/update')

# Глобальное состояние процесса обновления
_update_state = {
    'running':   False,
    'progress':  0,
    'message':   '',
    'error':     None,
    'done':      False,
    'success':   False,
}


@update_bp.route('/')
@login_required
@admin_required
def index():
    """Страница управления обновлениями."""
    from utils.updater import get_local_version, list_backups
    local   = get_local_version()
    backups = list_backups()
    update_url = _get_update_url()
    return render_template(
        'admin/update.html',
        local=local,
        backups=backups,
        update_url=update_url,
    )


@update_bp.route('/check', methods=['POST'])
@login_required
@admin_required
def check():
    """AJAX: проверить наличие обновлений."""
    try:
        from utils.updater import check_for_updates
        result = check_for_updates(_get_update_url())
        return jsonify(result)
    except Exception as e:
        return jsonify({'available': False, 'error': str(e)}), 500


@update_bp.route('/start', methods=['POST'])
@login_required
@admin_required
def start():
    """Запустить обновление в фоновом потоке."""
    global _update_state

    if _update_state['running']:
        return jsonify({'ok': False, 'message': 'Обновление уже выполняется'}), 409

    manifest_json = request.form.get('manifest') or request.json.get('manifest', '{}')
    try:
        manifest = json.loads(manifest_json)
    except Exception:
        return jsonify({'ok': False, 'message': 'Неверный манифест'}), 400

    if not manifest.get('download_url'):
        return jsonify({'ok': False, 'message': 'Нет ссылки на загрузку'}), 400

    _update_state = {
        'running': True, 'progress': 0,
        'message': 'Запуск обновления…',
        'error': None, 'done': False, 'success': False,
    }

    def run_update():
        global _update_state
        from utils.updater import apply_update

        def progress(pct, msg):
            _update_state['progress'] = pct
            _update_state['message']  = msg

        ok, msg = apply_update(manifest, progress_cb=progress)
        _update_state.update({
            'running':  False,
            'done':     True,
            'success':  ok,
            'message':  msg,
            'error':    None if ok else msg,
            'progress': 100 if ok else _update_state['progress'],
        })

    t = threading.Thread(target=run_update, daemon=True)
    t.start()

    return jsonify({'ok': True, 'message': 'Обновление запущено'})


@update_bp.route('/progress')
@login_required
@admin_required
def progress():
    """AJAX: текущий прогресс обновления."""
    return jsonify(_update_state)


@update_bp.route('/rollback/<backup_name>', methods=['POST'])
@login_required
@admin_required
def rollback(backup_name):
    """Откатиться к резервной копии."""
    from pathlib import Path
    from utils.updater import rollback as do_rollback, list_backups, APP_DIR

    # Находим бэкап по имени
    backup_path = APP_DIR / 'instance' / 'backups' / backup_name
    if not backup_path.exists():
        flash(f'Резервная копия не найдена: {backup_name}', 'danger')
        return redirect(url_for('update.index'))

    ok, msg = do_rollback(backup_path)
    flash(msg, 'success' if ok else 'danger')
    return redirect(url_for('update.index'))


def _get_update_url():
    """Читает URL сервера обновлений из настроек."""
    try:
        from models import SystemSetting
        s = SystemSetting.query.filter_by(key='update_server_url').first()
        if s and s.value:
            return s.value.strip()
    except Exception:
        pass
    import os
    return os.environ.get('UPDATE_SERVER_URL', '')
