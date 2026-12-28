"""
routes/updates.py — маршруты системы обновлений

GET  /admin/updates          — страница статуса обновлений
POST /admin/updates/check    — ручная проверка
POST /admin/updates/apply    — применить обновление (SSE-стрим прогресса)
GET  /admin/updates/progress — Server-Sent Events прогресс обновления
"""
import threading
from flask import (Blueprint, render_template, redirect, url_for,
                   flash, jsonify, Response, stream_with_context, current_app, session)
from decorators import login_required, admin_required

updates_bp = Blueprint('updates', __name__, url_prefix='/admin/updates')

# Глобальный статус текущего обновления
_update_state = {
    'running':  False,
    'progress': [],
    'success':  None,
    'message':  '',
}


@updates_bp.route('/')
@login_required
@admin_required
def index():
    """Страница системы обновлений."""
    import sys, os
    from utils.updater import get_cached_update, VERSION, _app_dir, managed_home
    cached = get_cached_update()
    if managed_home():
        from utils.updater import managed_status, managed_auto_enabled, managed_rollback_info
        return render_template('admin/updates_managed.html',
                               update_info=cached, current_version=VERSION,
                               st=managed_status(), auto_on=managed_auto_enabled(),
                               rollback=managed_rollback_info(),
                               python_version=sys.version.split()[0],
                               install_dir=managed_home())

    # Системная информация
    try:
        from extensions import db
        dialect = db.engine.dialect.name
        db_type = {'sqlite':'SQLite','mysql':'MySQL','postgresql':'PostgreSQL'}.get(dialect, dialect)
    except Exception:
        db_type = 'Неизвестно'

    try:
        from flask import current_app
        routes_count = len(list(current_app.url_map.iter_rules()))
    except Exception:
        routes_count = 0

    import pathlib
    tpl_dir = _app_dir() / 'templates'
    templates_count = sum(1 for _ in tpl_dir.rglob('*.html')) if tpl_dir.exists() else 0

    return render_template('admin/updates.html',
                           update_info=cached,
                           current_version=VERSION,
                           update_state=_update_state,
                           python_version=sys.version.split()[0],
                           db_type=db_type,
                           routes_count=routes_count,
                           templates_count=templates_count,
                           install_dir=str(_app_dir()))


@updates_bp.route('/check', methods=['POST'])
@login_required
@admin_required
def check():
    """Ручная проверка обновлений — сбрасывает кеш и проверяет заново."""
    try:
        from utils.updater import check_update
        # Сбрасываем кеш перед проверкой
        try:
            from models import SystemSetting
            from extensions import db
            for k in ['update_has_update', 'update_latest', 'update_checked_at',
                      'update_download_url', 'update_notes']:
                s = SystemSetting.query.filter_by(key=k).first()
                if s:
                    s.value = ''
            db.session.commit()
        except Exception:
            pass

        result = check_update()
        if result.get('status') == 'not_configured':
            pass  # молчим — пользователь и так видит что сервер не настроен
        elif result.get('error'):
            flash(f'⚠️ {result["error"]}', 'warning')
        elif result.get('has_update'):
            flash(f'🔔 Доступно обновление до версии {result["latest"]}', 'info')
        else:
            flash(f'✅ Установлена актуальная версия ({result["current"]})', 'success')
    except Exception as e:
        flash(f'❌ Ошибка проверки: {e}', 'danger')
    return redirect(url_for('updates.index'))


@updates_bp.route('/apply', methods=['POST'])
@login_required
@admin_required
def apply():
    """Запускает обновление в фоновом потоке."""
    global _update_state

    if _update_state['running']:
        flash('⚠️ Обновление уже выполняется', 'warning')
        return redirect(url_for('updates.index'))

    import os as _os
    from utils.updater import _app_dir, managed_home
    if managed_home():
        from utils.updater import managed_request
        try:
            managed_request('apply', _who())
            flash('Обновление запущено. Сайт будет недоступен 1–3 минуты, страница обновится сама.', 'info')
        except Exception as e:
            flash(f'Обновление не запущено: {e}', 'warning')
        return redirect(url_for('updates.index'))
    if not _os.access(str(_app_dir()), _os.W_OK):
        flash('ℹ️ В облачной версии обновления устанавливает провайдер автоматически — '
              'ничего делать не нужно.', 'info')
        return redirect(url_for('updates.index'))

    from utils.updater import get_cached_update, _get_license_key
    info = get_cached_update()
    if not info.get('has_update'):
        flash('ℹ️ Нет доступных обновлений', 'info')
        return redirect(url_for('updates.index'))

    download_url = info.get('download_url', '')
    if not download_url:
        flash('❌ URL обновления не найден', 'danger')
        return redirect(url_for('updates.index'))

    # Читаем ключ ЗДЕСЬ — пока мы в app context (вне контекста db недоступна)
    from utils.updater import _get_license_key
    license_key = _get_license_key()
    if not license_key:
        flash('❌ Лицензионный ключ не настроен. '
              'Зайдите в Настройки → Сервер обращений и убедитесь что ключ сохранён.', 'danger')
        return redirect(url_for('updates.index'))

    current_app.logger.info(
        f'[UPDATE] Starting update: url={download_url[:40]}... '
        f'key={license_key[:8]}...(len={len(license_key)})'
    )

    # Сбрасываем состояние
    _update_state.update({
        'running':  True,
        'progress': ['🚀 Запуск обновления...'],
        'success':  None,
        'message':  '',
    })

    # Захватываем app для использования в потоке (нужно для Windows и migration context)
    _app = current_app._get_current_object()

    def _run():
        from utils.updater import Updater
        updater = Updater(download_url, license_key,
                          info.get('sha256', ''), info.get('signature', ''))
        # Перехватываем прогресс
        original_log = updater.log
        def patched_log(msg):
            original_log(msg)
            _update_state['progress'].append(msg)
        updater.log = patched_log

        # Миграции запускаем в app context
        updater._app = _app

        ok, msg = updater.run()
        _update_state.update({
            'running': False,
            'success': ok,
            'message': msg,
        })

    t = threading.Thread(target=_run, daemon=True)
    t.start()

    flash('🔄 Обновление запущено. Следите за прогрессом ниже.', 'info')
    return redirect(url_for('updates.progress_page'))


@updates_bp.route('/progress')
@login_required
@admin_required
def progress_page():
    """Страница с прогрессом обновления."""
    from utils.updater import VERSION
    return render_template('admin/update_progress.html',
                           update_state=_update_state,
                           current_version=VERSION)


@updates_bp.route('/progress/stream')
@login_required
@admin_required
def progress_stream():
    """Server-Sent Events: стримит прогресс обновления."""
    import time

    def generate():
        sent = 0
        while True:
            lines = _update_state['progress']
            while sent < len(lines):
                line = lines[sent].replace('\n', ' ')
                yield f'data: {line}\n\n'
                sent += 1

            if not _update_state['running']:
                status = 'success' if _update_state['success'] else 'error'
                yield f'data: __done__{status}__\n\n'
                break
            time.sleep(0.3)

    return Response(
        stream_with_context(generate()),
        mimetype='text/event-stream',
        headers={
            'Cache-Control':   'no-cache',
            'X-Accel-Buffering': 'no',
        }
    )


def _who():
    from flask import g
    u = getattr(g, 'user', None) or getattr(g, 'current_user', None)
    return str(getattr(u, 'username', '') or session.get('username') or 'администратор')


def _managed_only():
    from utils.updater import managed_home
    return bool(managed_home())


@updates_bp.route('/upload', methods=['POST'])
@login_required
@admin_required
def upload():
    """Установка архива, загруженного вручную (сервер без доступа в интернет)."""
    from flask import request
    if not _managed_only():
        flash('Загрузка архива доступна при установке через install.sh', 'warning')
        return redirect(url_for('updates.index'))
    from utils.updater import managed_save_upload, managed_request
    f = request.files.get('archive')
    sig = (request.form.get('sig') or '').strip().lower()
    sf = request.files.get('sig_file')
    if not sig and sf and sf.filename:
        sig = sf.read(400).decode('ascii', 'ignore').strip().lower()
    if not f or not f.filename:
        flash('Выберите архив school_app_v….tar.gz', 'warning')
        return redirect(url_for('updates.index'))
    try:
        name = managed_save_upload(f, sig)
        managed_request('apply_file', _who(), file=name, sig=sig)
        flash('Архив загружен, установка началась. Сайт будет недоступен 1–3 минуты.', 'info')
    except Exception as e:
        flash(f'Архив не принят: {e}', 'warning')
    return redirect(url_for('updates.index'))


@updates_bp.route('/rollback', methods=['POST'])
@login_required
@admin_required
def rollback():
    from flask import request
    if not _managed_only():
        return redirect(url_for('updates.index'))
    from utils.updater import managed_request
    try:
        managed_request('rollback', _who(), with_db=request.form.get('with_db') == '1')
        flash('Возврат предыдущей версии запущен. Сайт будет недоступен около минуты.', 'info')
    except Exception as e:
        flash(f'Не запущено: {e}', 'warning')
    return redirect(url_for('updates.index'))


@updates_bp.route('/auto', methods=['POST'])
@login_required
@admin_required
def auto():
    from flask import request
    if not _managed_only():
        return redirect(url_for('updates.index'))
    from utils.updater import managed_set_auto
    on = request.form.get('on') == '1'
    try:
        managed_set_auto(on)
        flash('Автообновление ночью включено' if on else 'Автообновление выключено', 'success')
    except Exception as e:
        flash(f'Не сохранено: {e}', 'warning')
    return redirect(url_for('updates.index'))


@updates_bp.route('/status')
@login_required
@admin_required
def status_api():
    """JSON API: статус + полный лог обновления (для polling)."""
    from utils.updater import get_cached_update, VERSION, managed_home
    if managed_home():
        from utils.updater import managed_status
        st = managed_status()
        return jsonify({'current_version': VERSION, 'managed': True,
                        'state': st.get('state'), 'step': st.get('step'),
                        'from': st.get('from'), 'to': st.get('to'),
                        'message': st.get('message'), 'finished': st.get('finished'),
                        'log': st.get('log', [])[-60:]})
    info = get_cached_update()
    return jsonify({
        'current_version':  VERSION,
        'update_available': info.get('has_update', False),
        'latest_version':   info.get('latest', VERSION),
        'running':          _update_state['running'],
        'success':          _update_state['success'],
        'message':          _update_state['message'],
        'progress_count':   len(_update_state['progress']),
        'progress_lines':   _update_state['progress'],   # ← полный лог для polling
    })


@updates_bp.route('/test-download')
@login_required
@admin_required
def test_download():
    """Тест загрузки — показывает ключ и пробует запрос."""
    from utils.updater import _get_license_key, get_cached_update
    key = _get_license_key()
    info = get_cached_update()
    url = info.get('download_url', '')

    result = {
        'key_length': len(key),
        'key_preview': key[:12] + '...' if len(key) > 12 else '(пусто)',
        'download_url': url,
        'has_update': info.get('has_update'),
    }

    if url and key:
        try:
            import requests
            r = requests.head(url, headers={'Authorization': f'Bearer {key}'}, timeout=10)
            result['http_status'] = r.status_code
            result['http_reason'] = r.reason
        except Exception as e:
            result['error'] = str(e)

    return jsonify(result)


@updates_bp.route('/dismiss-notice', methods=['POST'])
def dismiss_update_notice():
    """Скрыть баннер обновления — запомнить в сессии и в БД."""
    if 'user_id' not in session:
        return '', 401
    try:
        from version import VERSION
        from models import SystemSetting
        from extensions import db
        # Запоминаем в сессии — моментально, без перезагрузки
        session['update_notice_dismissed'] = VERSION
        # Запоминаем в БД — для следующих сессий
        from utils import whats_new as _wn                 # 3.7.37: «прочитано» у каждого своё
        _wn.mark_seen(session['user_id'], VERSION, session.get('role_name'))
    except Exception:
        pass
    return '', 204
