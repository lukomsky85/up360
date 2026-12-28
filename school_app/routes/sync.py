"""Серверы филиалов (3.7.23): страница связи, ключи подключения, обмен головной и филиала по HTTPS."""
import json

from flask import Blueprint, after_this_request, current_app, flash, jsonify, redirect, render_template, request, \
    send_file, session, url_for

from decorators import admin_required, login_required
from extensions import csrf, db
from utils import sync as SY
from utils import sync_core as SC

sync_bp = Blueprint('sync', __name__)


def _demo():
    from utils.demo import is_demo
    if is_demo():
        flash('В демо-версии серверы филиалов не подключаются', 'warning')
        return True
    return False


def _back():
    """3.7.40: куда вернуться после действия. Не на адрес кнопки (POST): после «Выдать ключ» в адресной строке остаётся
    /admin/branches/<id>/server/key, и возврат туда по ссылке давал «Method Not Allowed»."""
    from urllib.parse import urlparse
    ref = urlparse(request.referrer or '')
    if ref.path and (not ref.netloc or ref.netloc == request.host) and '/server/' not in ref.path \
            and (ref.path == url_for('sync.index') or ref.path.startswith('/admin/branches')):
        return redirect(ref.path)
    return redirect(url_for('sync.index'))


def _log(action, details):
    from models import SystemLog
    try:
        db.session.add(SystemLog(user_id=session.get('user_id'), action=action, resource_type='sync',
                                 details=details[:500], ip_address=request.remote_addr))
        db.session.commit()
    except Exception:
        db.session.rollback()


def _errors(limit=30):
    rc, c = SY.raw()
    try:
        if not SC.is_installed(c):
            return []
        return [dict(zip(('ts', 'peer', 'tbl', 'message'), r)) for r in
                c.execute('SELECT ts, peer, tbl, message FROM sync_errors ORDER BY id DESC LIMIT ?', (limit,))]
    finally:
        rc.close()


def _page(**extra):
    from utils import branches as B
    st = SY.state()
    ctx = {'st': st, 'version': SY.app_version(), 'errors': _errors(), 'peers': {}, 'branches': []}
    if st.get('role') != 'branch':
        B.unscoped()
        ctx['branches'] = B.all_branches()
        ctx['peers'] = SY.peers()
    else:
        try:
            ctx['stats'] = json.loads(st.get('last_stats') or '{}')
        except Exception:
            ctx['stats'] = {}
        rc, c = SY.raw()
        try:
            ctx['branch_name'] = SC.get(c, 'branch_name') or ''
        finally:
            rc.close()
    ctx.update(extra)
    return render_template('admin/sync.html', **ctx)


@sync_bp.route('/admin/sync')
@login_required
@admin_required
def index():
    return _page()


@sync_bp.route('/admin/branches/<int:id>/server/key', methods=['POST'])
@login_required
@admin_required
def issue_key(id):
    from models import Branch
    if _demo():
        return redirect(url_for('sync.index'))
    br = db.session.get(Branch, id)
    if br is None:
        flash('Филиал не найден', 'warning')
        return redirect(url_for('sync.index'))
    try:
        key = SY.issue_key(id)
    except SY.SyncError as e:
        flash(str(e), 'danger')
        return redirect(url_for('sync.index'))
    SY.forget_cache(current_app._get_current_object())
    _log('sync_key', f'Выдан ключ подключения сервера филиала «{br.name}»')
    resp = _page(new_key=key, new_key_branch=br, head_url=request.host_url.rstrip('/'))
    return resp, 200, {'Cache-Control': 'no-store'}


@sync_bp.route('/admin/branches/<int:id>/server/revoke', methods=['POST'])
@login_required
@admin_required
def revoke(id):
    from models import Branch
    br = db.session.get(Branch, id)
    SY.revoke(id)
    SY.forget_cache(current_app._get_current_object())
    _log('sync_revoke', f'Отключён сервер филиала «{br.name if br else id}»')
    flash('Сервер филиала отключён. Его данные снова можно править здесь, а его изменения сюда больше не приходят.', 'success')
    return _back()


@sync_bp.route('/admin/setup', methods=['GET', 'POST'])
@login_required
@admin_required
def setup():
    """Режим работы: одна организация / филиалы в этой системе / филиалы на своих серверах / сервер филиала."""
    from utils import setup_mode as SM
    cur = SM.mode()
    counts = SM._counts()
    if request.method == 'POST':
        m = request.form.get('mode')
        if m not in ('single', 'branches', 'head', 'branch'):
            flash('Выберите, как будет работать система', 'warning')
            return redirect(url_for('sync.setup'))
        if cur == 'branch' and m != 'branch':
            flash('Этот сервер подключён к головной как филиал — режим меняется только вместе с отключением в головной', 'warning')
            return redirect(url_for('sync.setup'))
        if m == 'branch':
            return connect()
        if m == 'single' and counts.get('branches'):
            flash('В системе есть филиалы — чтобы работать одной организацией, сначала удалите их в разделе «Филиалы»', 'warning')
            return redirect(url_for('sync.setup'))
        SM.save(m)
        _log('deployment_mode', f'Режим работы: {SM.LABELS[m]}')
        flash(f'Режим работы: {SM.LABELS[m].lower()}', 'success')
        if m == 'branches':
            return redirect(url_for('branches.create') if not counts.get('branches') else url_for('branches.index'))
        if m == 'head':
            return redirect(url_for('sync.index'))
        return redirect(url_for('auth.dashboard_by_role'))
    return render_template('admin/setup_mode.html', cur=cur, counts=counts, labels=SM.LABELS, version=SY.app_version(),
                           first=cur is None)


@sync_bp.route('/admin/sync/connect', methods=['POST'])
@login_required
@admin_required
def connect():
    if _demo():
        return redirect(url_for('sync.index'))
    if SY.state().get('role'):
        flash('Этот сервер уже работает в связке — сначала отключите его', 'warning')
        return redirect(url_for('sync.index'))
    if request.form.get('confirm') != '1':
        flash('Подтвердите, что данные этого сервера будут заменены', 'warning')
        return redirect(url_for('sync.index'))
    url, key = request.form.get('head_url', ''), (request.form.get('key') or '').strip()
    try:
        res = SY.connect(url, key)
    except Exception as e:
        flash(f'Не подключено: {e}. Данные этого сервера не изменились.', 'danger')
        return _back()
    SY.forget_cache(current_app._get_current_object())
    session.clear()
    flash(f'Сервер подключён как филиал «{res["branch_name"]}». Войдите учётной записью, выданной в головной организации. '
          f'Прежняя база сохранена в резервных копиях.', 'success')
    return redirect(url_for('auth.login'))


@sync_bp.route('/admin/sync/standalone', methods=['POST'])
@login_required
@admin_required
def standalone():
    """3.7.41: сервер филиала начинает работать самостоятельно — без головной."""
    from utils import branch_ops as BO
    if _demo():
        return redirect(url_for('sync.index'))
    st = SY.state()
    if st.get('role') != 'branch':
        flash('Этот сервер не подключён к головной', 'info')
        return redirect(url_for('sync.index'))
    if request.form.get('confirm') != '1' or (request.form.get('word') or '').strip().lower() != 'самостоятельно':
        flash('Не переведено: отметьте согласие и введите слово «самостоятельно»', 'warning')
        return redirect(url_for('sync.index') + '#syAlone')
    try:
        res = BO.go_standalone(request.form.get('org_title', ''))
    except Exception as e:
        current_app.logger.exception('standalone')
        flash(f'Не переведено, данные не изменились: {e}', 'danger')
        return redirect(url_for('sync.index') + '#syAlone')
    SY.forget_cache(current_app._get_current_object())
    _log('sync_standalone', f'Сервер филиала «{res["branch_name"]}» переведён в самостоятельную работу; копия {res["backup"]}')
    flash(f'Готово: сервер работает самостоятельно{" как «" + res["title"] + "»" if res.get("title") else ""}. '
          f'Связи с головной больше нет, все данные правятся здесь. Резервная копия до перевода — {res["backup"]}. '
          f'В головной организации отключите сервер этого филиала.', 'success')
    return redirect(url_for('sync.index'))


@sync_bp.route('/admin/sync/now', methods=['POST'])
@login_required
@admin_required
def now():
    import fcntl
    from utils import backups as BK
    lock = open(BK.backup_dir() / '.sync.lock', 'w')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        flash('Синхронизация уже идёт — обновите страницу через минуту', 'info')
        return redirect(url_for('sync.index'))
    try:
        st = SY.sync_once()
        flash(f'Синхронизировано: отправлено {st["sent"]}, получено {st["got"] + st["deleted"]}'
              + (f', отклонено {st["rejected_there"] + st["rejected_here"]} (см. ниже)' if st['rejected_there'] + st['rejected_here'] else ''),
              'success')
    except Exception as e:
        flash(f'Синхронизация не прошла: {e}', 'danger')
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()
    return redirect(url_for('sync.index'))


@sync_bp.route('/admin/sync/errors/clear', methods=['POST'])
@login_required
@admin_required
def clear_errors():
    rc, c = SY.raw()
    try:
        if SC.is_installed(c):
            c.execute('DELETE FROM sync_errors'); c.commit()
    finally:
        rc.close()
    flash('Список ошибок очищен', 'success')
    return redirect(url_for('sync.index'))


# ── API головной для серверов филиалов ───────────────────────────────────────

def _api_peer():
    rc, c = SY.raw()
    try:
        if not SC.is_installed(c) or SC.get(c, 'node') != SC.HEAD:
            return None, (jsonify({'error': 'этот сервер не головная организация'}), 404)
        try:
            bid = SY.auth_peer(c, request.headers.get('X-Sync-Key', ''))
        except SY.SyncError as e:
            return None, (jsonify({'error': str(e)}), 401)
    finally:
        rc.close()
    v = request.headers.get('X-Sync-Version', '')
    if v and v != SY.app_version():
        return None, (jsonify({'error': f'версии различаются: головная {SY.app_version()}, филиал {v}', 'version': SY.app_version()}), 409)
    return bid, None


def _addr():
    return (request.headers.get('X-Forwarded-For') or request.remote_addr or '').split(',')[0].strip()[:60]


@sync_bp.route('/sync/api/hello', methods=['POST'])
@csrf.exempt
def api_hello():
    from models import Branch
    bid, err = _api_peer()
    if err:
        return err
    br = db.session.get(Branch, bid)
    return jsonify({'ok': True, 'version': SY.app_version(), 'branch_id': bid, 'branch_name': br.name if br else ''})


@sync_bp.route('/sync/api/snapshot', methods=['POST'])
@csrf.exempt
def api_snapshot():
    import shutil
    bid, err = _api_peer()
    if err:
        return err
    path, seq, removed = SY.head_snapshot(bid, _addr())
    SY.forget_cache(current_app._get_current_object())

    @after_this_request
    def _cleanup(resp):
        resp.call_on_close(lambda: shutil.rmtree(path.parent, ignore_errors=True))
        return resp
    resp = send_file(str(path), as_attachment=True, download_name=f'branch_{bid}.db', mimetype='application/octet-stream')
    resp.headers['X-Sync-Seq'] = str(seq)
    return resp


@sync_bp.route('/sync/api/pull', methods=['GET'])
@csrf.exempt
def api_pull():
    bid, err = _api_peer()
    if err:
        return err
    after = request.args.get('after', type=int) or 0
    return jsonify(SY.head_pull(bid, after, _addr()))


@sync_bp.route('/sync/api/push', methods=['POST'])
@csrf.exempt
def api_push():
    bid, err = _api_peer()
    if err:
        return err
    try:
        request.max_content_length = 256 * 1024 * 1024      # пакет изменений больше общего лимита загрузки
    except Exception:
        pass
    data = request.get_json(silent=True) or {}
    changes = data.get('changes') or []
    if not isinstance(changes, list):
        return jsonify({'error': 'неверный пакет'}), 400
    try:
        return jsonify(SY.head_push(bid, changes, _addr()))
    except Exception as e:
        current_app.logger.warning(f'Приём от филиала {bid}: {e}')
        return jsonify({'error': f'головная не приняла пакет: {e}'}), 500
