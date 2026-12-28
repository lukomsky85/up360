"""
🏫 Учебный План - Система учета учебной нагрузки
Модуль маршрутов (Blueprints)
"""

from flask import Blueprint

def register_routes(app):
    from routes.auth import auth_bp
    from routes.admin import admin_bp
    from routes.methodist import methodist_bp
    from routes.dean import dean_bp
    from routes.teacher import teacher_bp
    from routes.notifications import notifications_bp
    from routes.dispatcher import dispatcher_bp
    
    app.register_blueprint(auth_bp)
    app.register_blueprint(admin_bp, url_prefix='/admin')
    app.register_blueprint(methodist_bp)
    app.register_blueprint(dean_bp, url_prefix='/dean')
    app.register_blueprint(teacher_bp, url_prefix='/teacher')
    app.register_blueprint(notifications_bp, url_prefix='/notifications')
    app.register_blueprint(dispatcher_bp, url_prefix='/dispatcher')
    
    print("✅ Маршруты зарегистрированы:")
    print("   📝 Auth: /, /login, /logout")
    print("   👑 Admin: /admin/*")
    print("   📊 Methodist: /dashboard, /teachers, /workload, /plans")
    print("   🎓 Dean: /dean/*")
    print("   👨‍🏫 Teacher: /teacher/*")