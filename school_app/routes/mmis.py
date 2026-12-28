"""Перенос из ММИС «Деканат» через веб (3.5.0) — для администратора учебного заведения.

1) скачать утилиту выгрузки и запустить на компьютере с ММИС;
2) загрузить получившийся mmis_export_….zip (частями — подходит и для больших файлов);
3) пробный перенос (рабочая база не меняется) → отчёт;
4) перенос: перед ним автоматически делается копия базы; повторный перенос обновляет данные без дублей;
5) файл со стартовыми паролями новых учётных записей — скачать и удалить.
"""
from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, send_file, session, url_for

from decorators import admin_required, login_required
from extensions import db

mmis_bp = Blueprint('mmis', __name__, url_prefix='/admin/mmis')


@mmis_bp.before_request
def _no_demo():
    """В демо-версии перенос недоступен (загрузка и запуск)."""
    try:
        from utils.demo import is_demo
    except Exception:
        return None
    if is_demo() and request.method != 'GET':
        if request.path.endswith('/upload'):
            return jsonify({'ok': False, 'error': 'В демо-версии перенос из ММИС недоступен'}), 403
        flash('В демо-версии перенос из ММИС недоступен', 'warning')
        return redirect(url_for('mmis.index'))


@mmis_bp.before_request
def _head_only():
    """3.7.16: перенос меняет данные всей организации — его запускает администратор головной организации."""
    from utils import branches as B
    if B.locked_branch_id() is not None:
        if request.path.endswith('/upload') or request.path.endswith('/status'):
            return jsonify({'ok': False, 'error': 'Перенос из ММИС запускает администратор головной организации'}), 403
        flash('Перенос из ММИС запускает администратор головной организации', 'warning')
        return redirect(url_for('auth.dashboard_by_role'))


def _log(action, details):
    from models import SystemLog
    db.session.add(SystemLog(user_id=session.get('user_id'), action=action, resource_type='mmis',
                             details=details[:500], ip_address=request.remote_addr))
    db.session.commit()


@mmis_bp.route('/')
@login_required
@admin_required
def index():
    from utils import mmis_jobs as MJ
    from utils import branches as B
    return render_template('admin/mmis.html', export=MJ.export_info(), st=MJ.status(), files=MJ.account_files(),
                           chunk=MJ.CHUNK_MAX, branches=B.all_branches() if B.enabled() else [])


@mmis_bp.route('/upload', methods=['POST'])
@login_required
@admin_required
def upload():
    from utils import mmis_jobs as MJ
    f = request.files.get('chunk')
    try:
        index, total = int(request.form.get('index', -1)), int(request.form.get('total', 0))
        if not f or index < 0 or total < 1 or index >= total:
            raise ValueError('неверная часть файла')
        done, info = MJ.save_chunk(f.stream, index, total, request.form.get('name'))
    except (ValueError, OSError) as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    if done:
        _log('mmis_upload', f"Загружена выгрузка ММИС {info.get('name')} ({info.get('size', 0) // 1024} КБ), "
                            f"студентов {info.get('students')}, оценок {info.get('grades')}")
    return jsonify({'ok': True, 'done': done, 'info': info})


@mmis_bp.route('/start', methods=['POST'])
@login_required
@admin_required
def start():
    from utils import mmis_jobs as MJ
    mode = 'apply' if request.form.get('mode') == 'apply' else 'dry'
    scope = 'current' if request.form.get('scope') == 'current' else 'all'
    what = request.form.get('what') or 'all'
    branch = request.form.get('branch', type=int) or None
    if branch:
        from models import Branch
        if db.session.get(Branch, branch) is None:
            flash('Перенос не запущен: такого филиала нет', 'warning')
            return redirect(url_for('mmis.index'))
    try:
        MJ.start(mode, scope=scope, skip_accounts=(what == 'no_accounts'), only_plans=(what == 'plans'),
                 user=session.get('username'), only_rpd=(what == 'rpd'), only_tt=(what == 'timetable'),
                 tt_overwrite=(request.form.get('tt_overwrite') == '1'),
                 sheets_overwrite=(request.form.get('sheets_overwrite') == '1'), branch=branch)
    except ValueError as e:
        flash(f'Перенос не запущен: {e}', 'warning')
        return redirect(url_for('mmis.index'))
    _log('mmis_' + mode, f'Запущен {"перенос" if mode == "apply" else "пробный перенос"} из ММИС: scope={scope}, what={what}'
         + (f', в филиал #{branch}' if branch else '')
         + (', с перезаписью правок расписания' if request.form.get('tt_overwrite') == '1' else '')
         + (', с перезаписью оценок, выставленных в системе' if request.form.get('sheets_overwrite') == '1' else ''))
    flash('Пробный перенос запущен — рабочая база не меняется' if mode == 'dry' else
          'Перенос запущен. Перед ним сделана копия базы. Не закрывайте страницу — ход переноса виден ниже', 'info')
    return redirect(url_for('mmis.index') + '#run')


@mmis_bp.route('/status')
@login_required
@admin_required
def status():
    from utils import mmis_jobs as MJ
    return jsonify(MJ.status())


@mmis_bp.route('/export/delete', methods=['POST'])
@login_required
@admin_required
def delete_export():
    from utils import mmis_jobs as MJ
    if MJ.running():
        flash('Сейчас идёт перенос — удалить выгрузку можно после него', 'warning')
    else:
        MJ.delete_export()
        _log('mmis_delete', 'Удалена загруженная выгрузка ММИС')
        flash('Выгрузка удалена с сервера', 'success')
    return redirect(url_for('mmis.index'))


@mmis_bp.route('/accounts/<name>')
@login_required
@admin_required
def accounts(name):
    from utils import mmis_jobs as MJ
    f = MJ.account_path(name) or abort(404)
    _log('mmis_accounts_download', f'Скачан файл стартовых паролей {name}')
    return send_file(f, as_attachment=True, download_name=name, mimetype='text/csv')


@mmis_bp.route('/accounts/<name>/delete', methods=['POST'])
@login_required
@admin_required
def accounts_delete(name):
    import os
    from utils import mmis_jobs as MJ
    f = MJ.account_path(name) or abort(404)
    os.remove(f)
    _log('mmis_accounts_delete', f'Удалён файл стартовых паролей {name}')
    flash('Файл с паролями удалён', 'success')
    return redirect(url_for('mmis.index'))
