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
            return redirect(url_for('client_login'))
        return f(*args, **kwargs)
    return decorated


def require_admin(f):
    """Проверка сессии для веб-панели"""
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get('admin_logged_in'):
            return redirect(url_for('admin_login'))
        return f(*args, **kwargs)
    return decorated

