def notify_role_colleagues(current_user, action, resource_type, resource_id=None, message=None):
    """
    Отправить уведомление всем коллегам с той же ролью
    
    Args:
        current_user: текущий пользователь
        action: действие (create_order, edit_student, etc.)
        resource_type: тип объекта (order, student, gradesheet)
        resource_id: ID объекта (опционально)
        message: кастомное сообщение (опционально)
    """
    if not current_user or not current_user.role_name:
        return
    
    # Шаблон сообщения по умолчанию
    templates = {
        'create_order': '{user} создал приказ {resource}',
        'sign_order': '{user} подписал приказ {resource}',
        'edit_student': '{user} изменил данные студента {resource}',
        'create_gradesheet': '{user} создал ведомость {resource}',
        'sign_gradesheet': '{user} подписал ведомость {resource}',
        'edit_gradesheet': '{user} редактирует ведомость {resource}',
        'default': '{user} выполнил действие "{action}" с {resource}'
    }
    
    template = templates.get(action, templates['default'])
    final_message = message or template.format(
        user=current_user.username,
        action=action,
        resource=f"{resource_type} #{resource_id}" if resource_id else resource_type
    )
    
    # Найти коллег с той же ролью
    colleagues = User.query.filter(
        User.role_name == current_user.role_name,
        User.id != current_user.id
    ).all()
    
    for colleague in colleagues:
        notification = Notification(
            user_id=colleague.id,
            title=f"🔄 Действие коллеги",
            message=final_message,
            type='info',
            link=f"/{resource_type}s/{resource_id}" if resource_id else None,
            created_at=datetime.utcnow()
        )
        db.session.add(notification)
    
    db.session.commit()
    return len(colleagues)  # Количество отправленных уведомлений