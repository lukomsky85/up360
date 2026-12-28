"""3.6.0: рабочие программы дисциплин (РПД).

Список с фильтрами и счётчиками по состояниям, карточка, редактор (титул и тексты, содержание с часами, компетенции,
литература и ресурсы), маршрут согласования, выгрузка в Word, файлы. Доступ — utils/rpd.Access.
"""
import os
import secrets

from flask import Blueprint, abort, flash, redirect, render_template, request, send_file, session, url_for

from decorators import login_required
from extensions import db

rpd_bp = Blueprint('rpd', __name__, url_prefix='/rpd')
PER_PAGE = 50
FILE_MAX = 25 * 1024 * 1024


def _user():
    from models import User
    return User.query.get(session.get('user_id'))


def _acc():
    from utils.rpd import Access
    acc = Access(_user())
    if not acc.any:
        abort(403)
    return acc


def _get(rid, acc):
    from models import Rpd
    r = Rpd.query.get_or_404(rid)
    if not acc.can_view(r):
        abort(403)
    return r


def _touch(r, user, comment=None):
    from utils import rpd as R
    r.updated_at, r.updated_by_id = R.now(), user.id
    R.log(r, user, 'edit', comment)


@rpd_bp.route('/')
@login_required
def index():
    from models import Rpd, Department, AcademicPlan, PlanRow
    from utils import rpd as R
    acc = _acc()
    years = [y for (y,) in acc.query().with_entities(Rpd.academic_year).distinct().order_by(Rpd.academic_year.desc()) if y]
    year = request.args.get('year')
    if year is None:
        year = years[0] if years else ''
    status = request.args.get('status') or ''
    kind = request.args.get('kind') or ''
    dep = request.args.get('dep', type=int)
    q = (request.args.get('q') or '').strip()
    arch = request.args.get('arch') == '1'
    tab = request.args.get('tab') or 'list'
    if tab == 'missing' and not acc.can_create:
        tab = 'list'
    page = max(request.args.get('page', 1, type=int), 1)
    deps = Department.query.order_by(Department.name).all()
    if not acc.method:
        deps = [d for d in deps if d.id in acc.head_deps]
    counts = R.summary(acc, year or None)
    ctx = dict(years=years, year=year, status=status, kind=kind, dep=dep, q=q, arch=arch, tab=tab, deps=deps, counts=counts,
               R=R, acc=acc, page=page)

    if tab == 'missing':                                   # строки планов без РПД
        has = db.select(Rpd.plan_row_id).where(Rpd.plan_row_id.isnot(None), Rpd.archived.is_(False))
        rq = (PlanRow.query.join(AcademicPlan, PlanRow.plan_id == AcademicPlan.id)
              .filter(~PlanRow.id.in_(has), db.or_(PlanRow.optional.is_(False), PlanRow.optional.is_(None))))
        if year:
            rq = rq.filter(AcademicPlan.year == year)
        if dep:
            rq = rq.filter(PlanRow.department_id == dep)
        elif not acc.method:
            rq = rq.filter(PlanRow.department_id.in_(acc.head_deps or {-1}))
        if q:
            rq = rq.filter(db.or_(PlanRow.title.ilike(f'%{q}%'), PlanRow.code.ilike(f'%{q}%')))
        total = rq.count()
        rows = rq.order_by(PlanRow.title, AcademicPlan.title).offset((page - 1) * PER_PAGE).limit(PER_PAGE).all()
        return render_template('rpd/index.html', rows=rows, total=total, pages=(total + PER_PAGE - 1) // PER_PAGE, **ctx)

    rq = acc.query().filter(Rpd.archived.is_(arch))
    if year:
        rq = rq.filter(Rpd.academic_year == year)
    if status:
        rq = rq.filter(Rpd.status == status)
    if kind:
        rq = rq.filter(Rpd.kind == kind)
    if dep:
        rq = rq.filter(Rpd.department_id == dep)
    if q:
        rq = rq.filter(db.or_(Rpd.title.ilike(f'%{q}%'), Rpd.code.ilike(f'%{q}%'), Rpd.authors.ilike(f'%{q}%')))
    total = rq.count()
    items = rq.order_by(Rpd.title, Rpd.id).offset((page - 1) * PER_PAGE).limit(PER_PAGE).all()
    flags = {r.id: R.check_hours(r)[1] for r in items}
    return render_template('rpd/index.html', items=items, flags=flags, total=total,
                           pages=(total + PER_PAGE - 1) // PER_PAGE, **ctx)


@rpd_bp.route('/<int:rid>')
@login_required
def view(rid):
    from utils import rpd as R
    acc = _acc()
    r = _get(rid, acc)
    rows, bad, nosem = R.check_hours(r)
    st = r.j('structure', [])
    by, all_ = R.totals(st)
    others = []
    if r.plan_row_id:
        from models import Rpd
        others = Rpd.query.filter(Rpd.plan_row_id == r.plan_row_id, Rpd.id != r.id).order_by(Rpd.id.desc()).all()
    return render_template('rpd/view.html', r=r, R=R, acc=acc, texts=r.j('texts', {}), st=st, all_=all_,
                           kinds=[k for k in R.KINDS if all_.get(k)], check=rows, bad=bad, nosem=nosem,
                           comps=r.j('comps', []), lit=r.j('lit', {}), res=r.j('res', {}), related=r.j('related', {}),
                           practice=r.j('practice', {}), others=others)


@rpd_bp.route('/<int:rid>/edit', methods=['GET', 'POST'])
@login_required
def edit(rid):
    import json
    from utils import rpd as R
    acc = _acc()
    r = _get(rid, acc)
    if not acc.can_edit(r):
        flash('Править можно черновик или РПД на доработке. Верните РПД в черновик, чтобы внести изменения.', 'warning')
        return redirect(url_for('rpd.view', rid=r.id))
    tab = request.args.get('tab') or 'texts'
    if request.method == 'POST':
        user = _user()
        tab = request.form.get('tab') or tab
        if tab == 'texts':
            texts = r.j('texts', {})
            for k, *_ in R.TEXTS:
                texts[k] = (request.form.get('t_' + k) or '').strip()
            for k in ('protocol', 'm_protocol'):
                texts[k] = (request.form.get('t_' + k) or '').strip()
            for k in list(texts):
                if k.startswith('mmis_') and ('t_' + k) in request.form:
                    texts[k] = request.form['t_' + k].strip()
            r.put('texts', {k: v for k, v in texts.items() if v})
            r.title = (request.form.get('title') or r.title).strip()[:300] or r.title
            r.authors = (request.form.get('authors') or '').strip() or None
            r.head_of_dep = (request.form.get('head_of_dep') or '').strip()[:200] or None
            r.gos_name = (request.form.get('gos_name') or '').strip() or None
            r.year_title = request.form.get('year_title', type=int)
            if r.kind == 'practice':
                r.put('practice', {k: (request.form.get('p_' + k) or '').strip() for k in ('type', 'method', 'report')})
        elif tab == 'structure':
            try:
                st = R.clean_structure(json.loads(request.form.get('structure') or '[]'))
            except (ValueError, TypeError, AttributeError):
                flash('Не удалось прочитать содержание — изменения не сохранены', 'danger')
                return redirect(url_for('rpd.edit', rid=r.id, tab='structure'))
            r.put('structure', st)
        elif tab == 'comps':
            r.put('comps', R.parse_comps(request.form.get('comps')))
            r.put('related', {'prev': R.text_lines(request.form.get('prev')), 'next': R.text_lines(request.form.get('next'))})
        elif tab == 'lists':
            r.put('lit', {k: R.parse_items(request.form.get('lit_' + k)) for k, _ in R.LIT})
            res = {k: R.parse_items(request.form.get('res_' + k)) for k, _ in R.RES}
            res['rooms'] = R.parse_rooms(request.form.get('rooms'))
            r.put('res', res)
        _touch(r, user, {'texts': 'титул и тексты', 'structure': 'содержание', 'comps': 'компетенции',
                         'lists': 'литература и ресурсы'}.get(tab))
        db.session.commit()
        flash('Сохранено', 'success')
        if request.form.get('next') == 'view':
            return redirect(url_for('rpd.view', rid=r.id))
        return redirect(url_for('rpd.edit', rid=r.id, tab=tab))
    lit, res = r.j('lit', {}), r.j('res', {})
    related = r.j('related', {})
    return render_template('rpd/edit.html', r=r, R=R, tab=tab, texts=r.j('texts', {}), st=r.j('structure', []),
                           plan=R.plan_hours(r), comps_text=R.comps_text(r.j('comps', [])),
                           prev='\n'.join(related.get('prev') or []), next_='\n'.join(related.get('next') or []),
                           lit={k: R.items_text(lit.get(k)) for k, _ in R.LIT},
                           res={k: R.items_text(res.get(k)) for k, _ in R.RES}, rooms=R.rooms_text(res.get('rooms')),
                           practice=r.j('practice', {}))


@rpd_bp.route('/<int:rid>/status', methods=['POST'])
@login_required
def status(rid):
    from utils import rpd as R
    acc = _acc()
    r = _get(rid, acc)
    try:
        a = R.transition(r, _user(), acc, request.form.get('action'), request.form.get('comment'))
    except ValueError as e:
        flash(str(e).capitalize(), 'warning')
        return redirect(url_for('rpd.view', rid=r.id))
    db.session.commit()
    flash(f'Состояние: {R.label(r.status)[0].lower()}', 'success')
    return redirect(url_for('rpd.view', rid=r.id))


@rpd_bp.route('/<int:rid>/archive', methods=['POST'])
@login_required
def archive(rid):
    from utils import rpd as R
    acc = _acc()
    r = _get(rid, acc)
    if not acc.can_manage(r):
        abort(403)
    r.archived = not r.archived
    R.log(r, _user(), 'archive', 'в архив' if r.archived else 'из архива')
    db.session.commit()
    flash('РПД перенесена в архив' if r.archived else 'РПД возвращена из архива', 'success')
    return redirect(url_for('rpd.view', rid=r.id))


@rpd_bp.route('/<int:rid>/copy', methods=['POST'])
@login_required
def copy(rid):
    from models import Rpd
    from utils import rpd as R
    acc = _acc()
    src = _get(rid, acc)
    if not acc.can_manage(src):
        abort(403)
    user = _user()
    r = Rpd(plan_row_id=src.plan_row_id, plan_id=src.plan_id, department_id=src.department_id, title=src.title, code=src.code,
            kind=src.kind, academic_year=src.academic_year, year_title=src.year_title, status='draft', updated_by_id=user.id)
    R.copy_into(r, src)
    db.session.add(r)
    db.session.flush()
    R.log(r, user, 'create', f'Копия РПД № {src.id}')
    if request.form.get('archive_old') and not src.archived:
        src.archived = True
        R.log(src, user, 'archive', f'в архив — создана новая версия № {r.id}')
    db.session.commit()
    flash('Создана новая версия в черновике', 'success')
    return redirect(url_for('rpd.view', rid=r.id))


@rpd_bp.route('/new', methods=['POST'])
@login_required
def new():
    from models import PlanRow, Rpd
    from utils import rpd as R
    acc = _acc()
    row = PlanRow.query.get_or_404(request.form.get('plan_row_id', type=int))
    if not acc.method and row.department_id not in acc.head_deps:
        abort(403)
    user = _user()
    r = Rpd(plan_row_id=row.id, plan_id=row.plan_id, department_id=row.department_id, title=row.title, code=row.code,
            kind='practice' if 'практик' in (row.title or '').lower() else 'disc',
            academic_year=row.plan.year if row.plan else None, status='draft', updated_by_id=user.id)
    src = (Rpd.query.filter(Rpd.title == row.title, Rpd.archived.is_(False),
                            Rpd.department_id == row.department_id)
           .order_by(Rpd.updated_at.desc()).first())
    if src:
        R.copy_into(r, src)
    else:
        r.put('structure', R.seed_from_plan(row))
    db.session.add(r)
    db.session.flush()
    R.log(r, user, 'create', f'По строке плана; содержание взято из РПД № {src.id}' if src else 'По строке плана')
    db.session.commit()
    flash('РПД создана' + (' — содержание скопировано из РПД этой же дисциплины, проверьте часы' if src else ''), 'success')
    return redirect(url_for('rpd.view', rid=r.id))


@rpd_bp.route('/<int:rid>/docx')
@login_required
def docx(rid):
    import io
    from utils import rpd as R
    acc = _acc()
    r = _get(rid, acc)
    org = ''
    try:
        from utils.settings import get_setting
        org = get_setting('org_name') or get_setting('license_customer') or ''
    except Exception:
        pass
    data = R.docx(r, org=str(org or ''))
    name = R.safe_name(f'РПД {r.code + " " if r.code else ""}{r.title}') + '.docx'
    return send_file(io.BytesIO(data), as_attachment=True, download_name=name,
                     mimetype='application/vnd.openxmlformats-officedocument.wordprocessingml.document')


@rpd_bp.route('/<int:rid>/files', methods=['POST'])
@login_required
def upload(rid):
    from models import RpdFile
    from utils import rpd as R
    acc = _acc()
    r = _get(rid, acc)
    if not acc.can_files(r):
        abort(403)
    f = request.files.get('file')
    if not f or not f.filename:
        flash('Выберите файл', 'warning')
        return redirect(url_for('rpd.view', rid=r.id) + '#files')
    data = f.stream.read(FILE_MAX + 1)
    if len(data) > FILE_MAX:
        flash('Файл больше 25 МБ', 'warning')
        return redirect(url_for('rpd.view', rid=r.id) + '#files')
    stored = secrets.token_hex(16)
    path = os.path.join(R.files_dir(), stored)
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'wb') as fh:
        fh.write(data)
    user = _user()
    name = os.path.basename(f.filename.replace('\\', '/'))[:255] or 'файл'
    db.session.add(RpdFile(rpd_id=r.id, name=name, stored=stored, size=len(data), uploaded_by_id=user.id))
    R.log(r, user, 'file', f'Добавлен файл «{name}»')
    db.session.commit()
    flash('Файл добавлен', 'success')
    return redirect(url_for('rpd.view', rid=r.id) + '#files')


@rpd_bp.route('/<int:rid>/files/<int:fid>')
@login_required
def file(rid, fid):
    from models import RpdFile
    from utils import rpd as R
    acc = _acc()
    r = _get(rid, acc)
    f = RpdFile.query.filter_by(id=fid, rpd_id=r.id).first_or_404()
    path = os.path.join(R.files_dir(), f.stored)
    if not os.path.exists(path):
        abort(404)
    return send_file(path, as_attachment=True, download_name=f.name)


@rpd_bp.route('/<int:rid>/files/<int:fid>/delete', methods=['POST'])
@login_required
def delete_file(rid, fid):
    from models import RpdFile
    from utils import rpd as R
    acc = _acc()
    r = _get(rid, acc)
    if not acc.can_files(r):
        abort(403)
    f = RpdFile.query.filter_by(id=fid, rpd_id=r.id).first_or_404()
    path = os.path.join(R.files_dir(), f.stored)
    if os.path.exists(path):
        os.remove(path)
    R.log(r, _user(), 'file', f'Удалён файл «{f.name}»')
    db.session.delete(f)
    db.session.commit()
    flash('Файл удалён', 'success')
    return redirect(url_for('rpd.view', rid=r.id) + '#files')
