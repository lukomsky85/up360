#!/usr/bin/env python3
"""Чистка осиротевших вложений обращений (License Server).

  python3 scripts/cleanup_feedback_orphans.py                       # только отчёт
  python3 scripts/cleanup_feedback_orphans.py --apply               # убрать сирот в карантин
  python3 scripts/cleanup_feedback_orphans.py --apply --include-predating   # + вложения, загруженные ЗАДОЛГО до обращения

Сироты:
  A. запись вложения ссылается на несуществующее обращение (остаток удалённого обращения);
  B. запись вложения ссылается на несуществующее сообщение;
  C. файл в uploads/feedback без записи в базе;
  D. (только отчёт, если нет --include-predating) вложение старше самого обращения более чем на сутки —
     признак того, что номер обращения был использован повторно и «чужое» вложение прилипло к новому.
Ничего не удаляется безвозвратно: файлы перемещаются в uploads/_quarantine/<время>/, строки базы
сохраняются в quarantine.json рядом с файлами.
"""
import argparse, datetime as dt, json, os, shutil, sys

ap = argparse.ArgumentParser()
ap.add_argument('--apply', action='store_true')
ap.add_argument('--include-predating', action='store_true')
args = ap.parse_args()

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(BASE); sys.path.insert(0, BASE)
import logging; logging.disable(logging.CRITICAL)
from app import app
from extensions import db
from models import FeedbackAttachment, FeedbackItem, FeedbackMessage

UP = os.path.join(BASE, 'uploads', 'feedback')

with app.app_context():
    items = {i.id: i for i in FeedbackItem.query.all()}
    msg_ids = {m.id for m in FeedbackMessage.query.with_entities(FeedbackMessage.id).all()}
    atts = FeedbackAttachment.query.order_by(FeedbackAttachment.id).all()
    known_files = {os.path.basename(a.stored_name) for a in atts}

    A = [a for a in atts if a.feedback_id not in items]
    B = [a for a in atts if a.feedback_id in items and a.message_id is not None and a.message_id not in msg_ids]
    C = [f for f in (os.listdir(UP) if os.path.isdir(UP) else []) if f not in known_files and not f.startswith('.')]
    D = []
    for a in atts:
        it = items.get(a.feedback_id)
        if it and a.created_at and it.created_at and (it.created_at - a.created_at).total_seconds() > 86400:
            D.append(a)

    def line(a):
        it = items.get(a.feedback_id)
        return (f'  вложение #{a.id} «{a.filename}» обращение #{a.feedback_id}'
                + (f' (создано {it.created_at:%Y-%m-%d}, вложение от {a.created_at:%Y-%m-%d})' if it else ' (обращения нет)'))
    print(f'A. вложения несуществующих обращений: {len(A)}'); [print(line(a)) for a in A]
    print(f'B. вложения несуществующих сообщений: {len(B)}'); [print(line(a)) for a in B]
    print(f'C. файлы без записи в базе:           {len(C)}'); [print('  ' + f) for f in C]
    print(f'D. вложения старше своего обращения:  {len(D)}'); [print(line(a)) for a in D]

    todo = A + B + (D if args.include_predating else [])
    if not args.apply:
        print('\nПробный прогон — ничего не изменено. --apply уберёт A, B, C (и D с --include-predating) в карантин.')
        sys.exit(0)
    if not (todo or C):
        print('\nЧистить нечего.'); sys.exit(0)
    q = os.path.join(BASE, 'uploads', '_quarantine', dt.datetime.now().strftime('%Y%m%d_%H%M%S'))
    os.makedirs(q, mode=0o700)
    saved = []
    for a in todo:
        src = os.path.join(UP, os.path.basename(a.stored_name))
        if os.path.exists(src):
            shutil.move(src, os.path.join(q, os.path.basename(a.stored_name)))
        saved.append({c.name: str(getattr(a, c.name)) for c in a.__table__.columns})
        db.session.delete(a)
    for f in C:
        shutil.move(os.path.join(UP, f), os.path.join(q, f))
    db.session.commit()
    with open(os.path.join(q, 'quarantine.json'), 'w', encoding='utf-8') as fh:
        json.dump(saved, fh, ensure_ascii=False, indent=1)
    print(f'\nГотово: {len(todo)} записей и {len(C)} файлов перенесены в {q}')
