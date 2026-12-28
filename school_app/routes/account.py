"""Профиль (3.7.12): одна страница для любой учётной записи — личные данные, работа, пароль, уведомления, входы.

Заменяет /admin/profile, /admin/profile/edit, /teacher/profile, /teacher/profile/edit и (кроме обязательной
смены стартового пароля) /change-password — старые адреса ведут сюда.
"""
from datetime import datetime, timezone

from flask import Blueprint, flash, redirect, render_template, request, session, url_for

from decorators import login_required
from extensions import db
from config import PASSWORD_MIN_LENGTH

account_bp = Blueprint('account', __name__, url_prefix='/profile')

ROLE_LABEL = {'admin': 'Администратор', 'dean': 'Деканат', 'department_head': 'Заведующий кафедрой', 'dispatcher': 'Диспетчер',
              'methodist': 'Методист', 'teacher': 'Преподаватель', 'curator': 'Куратор', 'root': 'Владелец',
              'student': 'Студент'}
MIN_PASSWORD = PASSWORD_MIN_LENGTH
PLACEHOLDER = 'Преподаватель не указан'


def _me():
    from models import User
    return db.session.get(User, session.get('user_id') or 0)


def _log(user, action, details):
    from models import SystemLog
    db.session.add(SystemLog(user_id=user.id, action=action, resource_type='profile', resource_id=user.id,
                             details=details[:500], ip_address=request.remote_addr))


def _work(user):
    """Сведения о работе: карточка преподавателя, руководство, кураторство, короткие счётчики."""
    from models import GradeSheet, StudentGroup
    t = user.teacher if user.teacher_id else None
    if not t:
        return None
    w = {'teacher': t, 'department': t.department, 'faculty': t.department.faculty if t.department and getattr(t.department, 'faculty', None) else None}
    try:
        w['heads'] = t.headed_departments
    except Exception:
        w['heads'] = None
    try:
        w['dean_of'] = t.dean_of_faculty
    except Exception:
        w['dean_of'] = None
    w['curated'] = StudentGroup.query.filter_by(curator_id=t.id).order_by(StudentGroup.name).all()
    w['sheets_open'] = GradeSheet.query.filter_by(teacher_id=t.id, status='draft').count()
    w['sheets_sent'] = GradeSheet.query.filter(GradeSheet.teacher_id == t.id, GradeSheet.status.in_(('pending', 'submitted'))).count()
    try:
        from utils.journal import journal_pairs
        w['journals'] = len({p for p in journal_pairs(t.id) if p[0] and p[1]})
    except Exception:
        w['journals'] = None
    return w


@account_bp.route('/')
@login_required
def index():
    from models import Notification, SystemLog
    user = _me()
    if not user:
        return redirect(url_for('auth.login'))
    logins = SystemLog.query.filter_by(user_id=user.id, action='login').order_by(SystemLog.created_at.desc()).limit(5).all()
    actions = SystemLog.query.filter(SystemLog.user_id == user.id, SystemLog.action != 'login') \
        .order_by(SystemLog.created_at.desc()).limit(6).all()
    unread = Notification.query.filter_by(user_id=user.id, is_read=False).count() if hasattr(Notification, 'is_read') else 0
    return render_template('account/index.html', user=user, role_label=ROLE_LABEL.get(user.role_name, user.role_name or ''),
                           work=_work(user), logins=logins, actions=actions, unread=unread, min_password=MIN_PASSWORD,
                           must_change=bool(getattr(user, 'must_change_password', False)))


@account_bp.route('/', methods=['POST'])
@login_required
def save():
    """Личные данные: ФИО, email, телефон (телефон и email попадают и в карточку преподавателя)."""
    from models import User
    user = _me()
    full_name = (request.form.get('full_name') or '').strip()[:100]
    email = (request.form.get('email') or '').strip()[:100]
    phone = (request.form.get('phone') or '').strip()[:20]
    if email and ('@' not in email or '.' not in email.split('@')[-1]):
        flash('Проверьте email: похоже, в адресе ошибка', 'danger')
        return redirect(url_for('account.index') + '#personal')
    changed, email_changed = [], False
    if full_name and full_name != (user.full_name or ''):
        user.full_name = full_name
        changed.append('ФИО')
    if (email or None) != (user.email or None):
        if email and User.query.filter(User.email == email, User.id != user.id).first():
            flash('Этот email уже указан у другой учётной записи', 'danger')
            return redirect(url_for('account.index') + '#personal')
        user.email = email or None
        user.email_confirmed_at = None
        email_changed = bool(email)
        changed.append('email')
    t = user.teacher if user.teacher_id else None
    if t is not None:
        if (phone or None) != (t.phone or None):
            t.phone = phone or None
            changed.append('телефон')
        if email and t.email != email:
            t.email = email
    if not changed:
        flash('Изменений нет', 'info')
        return redirect(url_for('account.index'))
    _log(user, 'edit_profile', 'Изменено в профиле: ' + ', '.join(changed))
    db.session.commit()
    if email_changed:
        sent = _send_confirm(user)
        flash(f'Сохранено. На {user.email} отправлено письмо — подтвердите адрес, чтобы получать уведомления на почту'
              if sent else 'Сохранено. Письмо для подтверждения email не отправлено: почта системы не настроена', 'success' if sent else 'warning')
    else:
        flash('Сохранено: ' + ', '.join(changed), 'success')
    return redirect(url_for('account.index'))


@account_bp.route('/password', methods=['POST'])
@login_required
def password():
    user = _me()
    cur = request.form.get('current_password') or ''
    new = request.form.get('new_password') or ''
    rep = request.form.get('confirm_password') or ''
    back = url_for('account.index') + '#password'
    if not user.check_password(cur):
        flash('Текущий пароль указан неверно', 'danger')
        return redirect(back)
    if len(new) < MIN_PASSWORD:
        flash(f'Новый пароль — не короче {MIN_PASSWORD} символов', 'danger')
        return redirect(back)
    if new != rep:
        flash('Новый пароль и повтор не совпадают', 'danger')
        return redirect(back)
    if new == cur:
        flash('Новый пароль совпадает с текущим', 'warning')
        return redirect(back)
    user.set_password(new)
    if hasattr(user, 'must_change_password'):
        user.must_change_password = False
    _log(user, 'change_password', 'Пользователь сменил пароль')
    db.session.commit()
    flash('Пароль изменён', 'success')
    return redirect(url_for('account.index'))


def _send_confirm(user):
    try:
        from utils.email_confirm import send_confirmation
        return send_confirmation(user)
    except Exception:
        return False


@account_bp.route('/resend-confirm', methods=['POST'])
@login_required
def resend():
    user = _me()
    if user and user.email and not user.email_confirmed_at:
        if _send_confirm(user):
            flash(f'Письмо для подтверждения отправлено на {user.email}', 'success')
        else:
            flash('Письмо не отправлено: почта системы не настроена. Обратитесь к администратору', 'warning')
    return redirect(url_for('account.index') + '#personal')
