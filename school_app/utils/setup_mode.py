"""Режим работы системы (3.7.23): выбирается при первом входе администратора в новую систему и меняется в
«Система → Режим работы».

  single   — одна организация, без филиалов;
  branches — головная организация, филиалы в этой же системе (один сервер);
  head     — головная организация, у филиалов свои серверы (можно сочетать с филиалами в этой системе);
  branch   — сервер филиала, подключён к головной (определяется синхронизацией, а не настройкой).

Уже работающие системы спрашивать не нужно: режим определяется сам по тому, что в них есть."""
from flask import g, redirect, request, session, url_for

KEY = 'deployment_mode'
MODES = ('single', 'branches', 'head', 'branch')
LABELS = {'single': 'Одна организация', 'branches': 'Головная, филиалы в этой системе',
          'head': 'Головная, у филиалов свои серверы', 'branch': 'Сервер филиала'}
ALLOWED = {'sync.setup', 'sync.connect', 'auth.logout', 'auth.login', 'auth.change_password', 'static', 'demo.demo_login'}


def _stored():
    from models import SystemSetting
    r = SystemSetting.query.filter_by(key=KEY).first()
    return r.value if r and r.value in MODES else None


def save(mode):
    from extensions import db
    from models import SystemSetting
    r = SystemSetting.query.filter_by(key=KEY).first()
    if r:
        r.value = mode
    else:
        db.session.add(SystemSetting(key=KEY, value=mode))
    db.session.commit()
    g.pop('_deploy_mode', None)


def _counts():
    from extensions import db
    out = {}
    for t in ('students', 'student_groups', 'branches'):
        try:
            out[t] = db.session.execute(db.text(f'SELECT COUNT(*) FROM {t}')).scalar() or 0
        except Exception:
            db.session.rollback()
            out[t] = 0
    return out


def sync_role():
    try:
        from utils import sync as SY
        return SY.state().get('role')
    except Exception:
        return None


def guess(counts=None, role=None):
    """Режим для уже работающей системы."""
    counts = counts or _counts()
    role = role if role is not None else sync_role()
    if role == 'branch':
        return 'branch'
    if role == 'head':
        return 'head'
    return 'branches' if counts.get('branches') else 'single'


def is_fresh(counts=None):
    counts = counts or _counts()
    return not counts.get('students') and not counts.get('student_groups') and not counts.get('branches')


def mode():
    """Текущий режим; None — новая система, режим ещё не выбран."""
    if hasattr(g, '_deploy_mode'):
        return g._deploy_mode
    m = None
    try:
        role = sync_role()
        if role == 'branch':
            m = 'branch'
        else:
            m = _stored()
            if m is None:
                c = _counts()
                if not is_fresh(c):
                    m = guess(c, role)
                    save(m)
            elif m == 'branch':
                m = guess(role=role)
    except Exception:
        from extensions import db
        db.session.rollback()
        m = 'single'
    g._deploy_mode = m
    return m


def init_app(app):
    @app.context_processor
    def _deploy_ctx():
        try:
            m = mode() if session.get('user_id') else None
        except Exception:
            m = None
        return {'deploy_mode': m, 'deploy_mode_label': LABELS.get(m, '')}

    @app.before_request
    def _ask_mode():
        """Новая система: первым делом администратор выбирает, как она будет работать."""
        if app.testing or not session.get('user_id') or request.endpoint in ALLOWED \
                or (request.endpoint or '').endswith('.static') or (request.endpoint or '').startswith('sync.api'):
            return None
        if (session.get('role_name') or '') != 'admin':
            return None
        try:
            from utils.demo import is_demo
            if is_demo():
                return None
            if mode() is None:
                return redirect(url_for('sync.setup'))
        except Exception:
            return None
        return None
