"""«Работы студентов» (3.7.34): преподаватель видит сданные по его занятиям работы, скачивает и проверяет."""
import os

from flask import Blueprint, abort, flash, g, redirect, render_template, request, send_file, session, url_for

from decorators import login_required
from extensions import db
from utils import homework_submit as HS
from utils.journal import current_user

works_bp = Blueprint('works', __name__, url_prefix='/works')
TABS = (('submitted', 'Ждут проверки'), ('returned', 'На доработке'), ('checked', 'Проверенные'))


def _checker():
    u = current_user()
    if not u or (u.role_name or '') not in HS.CHECKERS:
        return None
    return u


@works_bp.route('/')
@login_required
def index():
    u = _checker()
    if not u:
        flash('«Работы студентов» — для преподавателей', 'warning')
        return redirect(url_for('auth.dashboard_by_role'))
    status = request.args.get('status') or 'submitted'
    status = status if status in HS.STATUS else 'submitted'
    group_id = request.args.get('group', type=int)
    rows = HS.queue(u, status, group_id)
    all_rows = rows if not group_id else HS.queue(u, status)
    groups = sorted({(r['group_id'], r['group_name'] or '—') for r in all_rows}, key=lambda x: x[1])
    from utils.journal import MARK_VALUES
    return render_template('works/index.html', rows=rows, status=status, tabs=TABS, counts=HS.counts(u), groups=groups,
                           group_id=group_id, marks=MARK_VALUES, human_size=HS.human_size, local=HS.local,
                           no_teacher=(u.role_name != 'admin' and not u.teacher_id))


@works_bp.route('/<int:sub_id>/check', methods=['POST'])
@login_required
def check(sub_id):
    u = _checker()
    if not u:
        return redirect(url_for('auth.dashboard_by_role'))
    ok, text = HS.check(sub_id, u, request.form.get('action'), request.form.get('mark'), request.form.get('comment'),
                        to_journal=request.form.get('to_journal') == '1')
    flash(text, 'success' if ok else 'warning')
    return redirect(url_for('works.index', status=request.form.get('status') or None, group=request.form.get('group', type=int)))


@works_bp.route('/<int:sub_id>/file')
@login_required
def file(sub_id):
    from models import LessonRecord
    u = _checker()
    sub = HS.get(sub_id)
    if not u or not sub:
        abort(404)
    if not HS.can_check(u, db.session.get(LessonRecord, sub['lesson_record_id'])):
        abort(403)
    p = HS.path_of(sub)
    if not os.path.exists(p):
        abort(404)
    return send_file(p, as_attachment=True, download_name=sub['file_name'] or 'work')


def init_app(app):
    app.register_blueprint(works_bp)

    @app.context_processor
    def _works_badge():
        """Сколько работ ждут проверки — для пункта меню преподавателя."""
        def works_waiting():
            if 'works_waiting' not in g:
                n = 0
                try:
                    if (session.get('role_name') or '') in ('teacher', 'department_head'):
                        n = HS.waiting_count(current_user())
                except Exception:
                    db.session.rollback()
                g.works_waiting = n
            return g.works_waiting
        return {'works_waiting': works_waiting}
