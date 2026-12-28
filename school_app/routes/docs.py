"""
🏫 Учебный План - Маршруты документации
"""

from flask import Blueprint, render_template, request, redirect, url_for

# Создание Blueprint
docs_bp = Blueprint('docs', __name__, url_prefix='/docs')


@docs_bp.route('/')
def docs_index():
    """Главная страница документации"""
    return redirect(url_for('docs.getting_started'))


@docs_bp.route('/getting-started')
def getting_started():
    """Быстрый старт"""
    sections = [
        {
            'id': 'introduction',
            'title': 'Введение',
            'content': '''
                <p>Система "Учебный План" — это комплексная платформа для автоматизации учебного процесса.</p>
                <p>Она предназначена для:</p>
                <ul>
                    <li>Учета учебной нагрузки преподавателей</li>
                    <li>Ведения электронных ведомостей</li>
                    <li>Управления студентами и группами</li>
                    <li>Составления расписания занятий</li>
                    <li>Формирования отчетов и аналитики</li>
                </ul>
            '''
        },
        {
            'id': 'requirements',
            'title': 'Требования',
            'content': '''
                <div class="alert alert-info">
                    <i class="fas fa-info-circle me-2"></i>
                    <strong>Минимальные требования:</strong>
                </div>
                <ul>
                    <li>Python 3.10 или выше</li>
                    <li>2 GB RAM (минимум)</li>
                    <li>10 GB свободного места на диске</li>
                    <li>Доступ к интернету (для загрузки зависимостей)</li>
                </ul>
            '''
        },
        {
            'id': 'installation',
            'title': 'Установка',
            'content': '''
                <h5>Шаг 1: Клонируйте репозиторий</h5>
                <pre><code>git clone https://github.com/your-org/school-app.git
cd school-app</code></pre>
                
                <h5>Шаг 2: Создайте виртуальное окружение</h5>
                <pre><code>python -m venv venv
# Windows:
venv\\Scripts\\activate
# Linux/Mac:
source venv/bin/activate</code></pre>
                
                <h5>Шаг 3: Установите зависимости</h5>
                <pre><code>pip install -r requirements.txt</code></pre>
                
                <h5>Шаг 4: Настройте базу данных</h5>
                <pre><code># База создастся автоматически при первом запуске
python app.py</code></pre>
            '''
        },
        {
            'id': 'first-login',
            'title': 'Первый вход',
            'content': '''
                <div class="alert alert-success">
                    <i class="fas fa-check-circle me-2"></i>
                    <strong>Учетные данные по умолчанию:</strong>
                </div>
                <table class="table table-bordered">
                    <thead>
                        <tr>
                            <th>Роль</th>
                            <th>Логин</th>
                            <th>Пароль</th>
                        </tr>
                    </thead>
                    <tbody>
                        <tr>
                            <td>Администратор</td>
                            <td><code>admin</code></td>
                            <td><code>admin123</code></td>
                        </tr>
                        <tr>
                            <td>Методист</td>
                            <td><code>methodist</code></td>
                            <td><code>methodist123</code></td>
                        </tr>
                        <tr>
                            <td>Деканат</td>
                            <td><code>dean</code></td>
                            <td><code>dean123</code></td>
                        </tr>
                        <tr>
                            <td>Преподаватель</td>
                            <td><code>ivanov</code></td>
                            <td><code>teacher123</code></td>
                        </tr>
                            <td>Диспетчер</td>
                            <td><code>dispatcher</code></td>
                            <td><code>dispatcher123</code></td> 
                    </tbody>
                </table>
                <div class="alert alert-warning">
                    <i class="fas fa-exclamation-triangle me-2"></i>
                    <strong>Важно:</strong> Сразу после первого входа смените пароли!
                </div>
            '''
        }
    ]
    
    return render_template('docs/getting_started.html', sections=sections)


@docs_bp.route('/api')
def api_docs():
    """API документация"""
    endpoints = [
        {
            'method': 'GET',
            'path': '/api/users',
            'description': 'Получить список пользователей',
            'params': [
                {'name': 'page', 'type': 'int', 'required': False, 'default': '1'},
                {'name': 'per_page', 'type': 'int', 'required': False, 'default': '20'},
                {'name': 'role', 'type': 'string', 'required': False, 'default': 'all'}
            ],
            'response': '''
{
    "users": [
        {
            "id": 1,
            "username": "admin",
            "role": "admin",
            "created_at": "2024-01-01T00:00:00"
        }
    ],
    "total": 10,
    "page": 1,
    "per_page": 20
}'''
        },
        {
            'method': 'POST',
            'path': '/api/users',
            'description': 'Создать нового пользователя',
            'params': [
                {'name': 'username', 'type': 'string', 'required': True},
                {'name': 'password', 'type': 'string', 'required': True},
                {'name': 'role', 'type': 'string', 'required': True},
                {'name': 'teacher_id', 'type': 'int', 'required': False}
            ],
            'response': '''
{
    "id": 11,
    "username": "new_user",
    "role": "teacher",
    "created_at": "2024-01-15T10:30:00"
}'''
        },
        {
            'method': 'GET',
            'path': '/api/students',
            'description': 'Получить список студентов',
            'params': [
                {'name': 'group_id', 'type': 'int', 'required': False},
                {'name': 'status', 'type': 'string', 'required': False, 'default': 'active'}
            ],
            'response': '''
{
    "students": [
        {
            "id": 1,
            "full_name": "Иванов И.И.",
            "group": "ИВТ-101",
            "status": "active"
        }
    ],
    "total": 150
}'''
        },
        {
            'method': 'GET',
            'path': '/api/gradesheets',
            'description': 'Получить список ведомостей',
            'params': [
                {'name': 'group_id', 'type': 'int', 'required': False},
                {'name': 'status', 'type': 'string', 'required': False},
                {'name': 'semester', 'type': 'string', 'required': False}
            ],
            'response': '''
{
    "gradesheets": [
        {
            "id": 1,
            "name": "Математика ИВТ-101",
            "subject": "Математика",
            "status": "signed"
        }
    ],
    "total": 25
}'''
        },
        {
            'method': 'POST',
            'path': '/api/auth/login',
            'description': 'Аутентификация пользователя',
            'params': [
                {'name': 'username', 'type': 'string', 'required': True},
                {'name': 'password', 'type': 'string', 'required': True}
            ],
            'response': '''
{
    "token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...",
    "user": {
        "id": 1,
        "username": "admin",
        "role": "admin"
    },
    "expires_at": "2024-01-16T10:30:00"
}'''
        }
    ]
    
    return render_template('docs/api.html', endpoints=endpoints)


@docs_bp.route('/faq')
def faq():
    """Частые вопросы"""
    categories = [
        {
            'name': 'Общие вопросы',
            'icon': 'fa-question-circle',
            'questions': [
                {
                    'q': 'Как начать работу с системой?',
                    'a': '''
                        <p>Для начала работы:</p>
                        <ol>
                            <li>Получите учетные данные у администратора</li>
                            <li>Войдите в систему через <a href="/login">страницу входа</a></li>
                            <li>Изучите интерфейс вашего раздела</li>
                            <li>При необходимости пройдите обучение</li>
                        </ol>
                    '''
                },
                {
                    'q': 'Какие браузеры поддерживаются?',
                    'a': '''
                        <p>Система поддерживает все современные браузеры:</p>
                        <ul>
                            <li>Google Chrome (версия 90+)</li>
                            <li>Mozilla Firefox (версия 88+)</li>
                            <li>Safari (версия 14+)</li>
                            <li>Microsoft Edge (версия 90+)</li>
                        </ul>
                    '''
                },
                {
                    'q': 'Как восстановить забытый пароль?',
                    'a': '''
                        <p>Обратитесь к администратору системы для сброса пароля. 
                        Самостоятельный сброс через email пока не реализован.</p>
                    '''
                }
            ]
        },
        {
            'name': 'Преподаватели',
            'icon': 'fa-chalkboard-teacher',
            'questions': [
                {
                    'q': 'Как создать ведомость?',
                    'a': '''
                        <ol>
                            <li>Перейдите в раздел "Мои ведомости"</li>
                            <li>Нажмите "Создать ведомость"</li>
                            <li>Выберите группу, предмет, семестр</li>
                            <li>Заполните оценки студентов</li>
                            <li>Сохраните и отправьте на подпись</li>
                        </ol>
                    '''
                },
                {
                    'q': 'Как посмотреть свою нагрузку?',
                    'a': '''
                        <p>В личном кабинете перейдите в раздел "Моя нагрузка". 
                        Там отображаются все ваши предметы, группы и количество часов.</p>
                    '''
                },
                {
                    'q': 'Можно ли изменить оценку после сохранения?',
                    'a': '''
                        <p>Да, если ведомость ещё не подписана деканатом. 
                        После подписания изменения может внести только администратор.</p>
                    '''
                }
            ]
        },
        {
            'name': 'Деканат',
            'icon': 'fa-university',
            'questions': [
                {
                    'q': 'Как подписать ведомость?',
                    'a': '''
                        <ol>
                            <li>Перейдите в "Ведомости на подписании"</li>
                            <li>Откройте нужную ведомость</li>
                            <li>Проверьте данные</li>
                            <li>Нажмите "Подписать" или "Вернуть на доработку"</li>
                        </ol>
                    '''
                },
                {
                    'q': 'Как создать приказ об отчислении?',
                    'a': '''
                        <ol>
                            <li>Перейдите в раздел "Приказы"</li>
                            <li>Нажмите "Создать приказ"</li>
                            <li>Выберите тип "Об отчислении"</li>
                            <li>Добавьте студентов и причины</li>
                            <li>Сохраните и подпишите</li>
                        </ol>
                    '''
                },
                {
                    'q': 'Как экспортировать отчет?',
                    'a': '''
                        <p>В любом разделе с таблицами есть кнопка "Экспорт". 
                        Доступные форматы: CSV, Excel, PDF.</p>
                    '''
                }
            ]
        },
        {
            'name': 'Администраторы',
            'icon': 'fa-crown',
            'questions': [
                {
                    'q': 'Как добавить нового пользователя?',
                    'a': '''
                        <ol>
                            <li>Перейдите в "Администрирование" → "Пользователи"</li>
                            <li>Нажмите "Новый пользователь"</li>
                            <li>Заполните данные и выберите роль</li>
                            <li>При необходимости привяжите к преподавателю</li>
                        </ol>
                    '''
                },
                {
                    'q': 'Как сделать резервную копию?',
                    'a': '''
                        <p>В разделе "Администрирование" → "Бэкапы" нажмите "Создать копию". 
                        Файл сохранится в папке проекта.</p>
                    '''
                },
                {
                    'q': 'Как изменить права доступа?',
                    'a': '''
                        <p>Перейдите в "Права доступа" → "Роли". 
                        Выберите роль и отредактируйте список разрешений.</p>
                    '''
                }
            ]
        }
    ]
    
    return render_template('docs/faq.html', categories=categories)

@docs_bp.route('/roles')
def roles_docs():
    """Документация по ролям и правам"""
    roles = [
        {
            'name': 'Администратор',
            'icon': 'fa-crown',
            'color': 'danger',
            'description': 'Полный доступ ко всем функциям системы. Может управлять пользователями, настройками, правами доступа и всеми данными.',
            'permissions': [
                {'category': 'Пользователи', 'rights': ['Просмотр', 'Создание', 'Редактирование', 'Удаление', 'Назначение ролей']},
                {'category': 'Система', 'rights': ['Настройки', 'Логи', 'Бэкапы', 'Права доступа', 'Роли']},
                {'category': 'Структура', 'rights': ['Факультеты', 'Кафедры', 'Преподаватели', 'Предметы']},
                {'category': 'Учебный процесс', 'rights': ['Нагрузка', 'Планы', 'Ведомости', 'Приказы']},
                {'category': 'Отчеты', 'rights': ['Все отчеты', 'Экспорт данных', 'Аналитика']}
            ],
            'limitations': 'Не может удалять собственную учетную запись'
        },
        {
            'name': 'Методист',
            'icon': 'fa-chart-pie',
            'color': 'info',
            'description': 'Управление учебным процессом: планы, нагрузка, преподаватели, предметы. Не имеет доступа к студентам и ведомостям.',
            'permissions': [
                {'category': 'Преподаватели', 'rights': ['Просмотр', 'Создание', 'Редактирование', 'Удаление']},
                {'category': 'Предметы', 'rights': ['Просмотр', 'Создание', 'Редактирование', 'Удаление']},
                {'category': 'Нагрузка', 'rights': ['Просмотр', 'Создание', 'Редактирование', 'Удаление']},
                {'category': 'Планы', 'rights': ['Просмотр', 'Создание', 'Редактирование', 'Удаление']},
                {'category': 'Структура', 'rights': ['Факультеты (просмотр)', 'Кафедры (просмотр)']},
                {'category': 'Отчеты', 'rights': ['По нагрузке', 'По преподавателям', 'Экспорт']}
            ],
            'limitations': 'Нет доступа к студентам, группам, ведомостям, приказам'
        },
        {
            'name': 'Деканат',
            'icon': 'fa-university',
            'color': 'success',
            'description': 'Работа со студентами, группами, ведомостями и приказами. Полный контроль над учебным процессом студентов.',
            'permissions': [
                {'category': 'Студенты', 'rights': ['Просмотр', 'Создание', 'Редактирование', 'Отчисление']},
                {'category': 'Группы', 'rights': ['Просмотр', 'Создание', 'Редактирование', 'Удаление']},
                {'category': 'Ведомости', 'rights': ['Просмотр', 'Подписание', 'Возврат', 'Экспорт']},
                {'category': 'Приказы', 'rights': ['Просмотр', 'Создание', 'Подписание', 'Архивация']},
                {'category': 'Отчеты', 'rights': ['По успеваемости', 'По группам', 'Экспорт данных']},
                {'category': 'Преподаватели', 'rights': ['Просмотр (список)']},
                {'category': 'Предметы', 'rights': ['Просмотр (список)']}
            ],
            'limitations': 'Нет доступа к настройкам системы, пользователям, нагрузке преподавателей'
        },
        {
            'name': 'Преподаватель',
            'icon': 'fa-chalkboard-teacher',
            'color': 'primary',
            'description': 'Доступ только к своим данным: нагрузка, планы, ведомости, студенты своих групп.',
            'permissions': [
                {'category': 'Профиль', 'rights': ['Просмотр', 'Редактирование']},
                {'category': 'Нагрузка', 'rights': ['Просмотр своей нагрузки']},
                {'category': 'Планы', 'rights': ['Просмотр своих планов']},
                {'category': 'Ведомости', 'rights': ['Создание', 'Редактирование', 'Отправка на подпись']},
                {'category': 'Студенты', 'rights': ['Просмотр студентов своих групп']},
                {'category': 'Оценки', 'rights': ['Просмотр', 'Создание', 'Редактирование (до подписания)']}
            ],
            'limitations': 'Нет доступа к другим преподавателям, настройкам, приказам, отчетам деканата'
        },
        {
            'name': 'Диспетчер',
            'icon': 'fa-headset',
            'color': 'warning',
            'description': 'Управление расписанием занятий и аудиториями. Контроль конфликтов и публикация расписания.',
            'permissions': [
                {'category': 'Расписание', 'rights': ['Просмотр', 'Создание', 'Редактирование', 'Удаление']},
                {'category': 'Аудитории', 'rights': ['Просмотр', 'Создание', 'Редактирование', 'Удаление']},
                {'category': 'Конфликты', 'rights': ['Просмотр', 'Разрешение']},
                {'category': 'Экспорт', 'rights': ['Расписание (CSV/PDF)', 'Публикация']},
                {'category': 'Группы', 'rights': ['Просмотр']},
                {'category': 'Преподаватели', 'rights': ['Просмотр']}
            ],
            'limitations': 'Нет доступа к оценкам, ведомостям, приказам, настройкам системы'
        }
    ]
    
    permission_matrix = [
        {'feature': 'Пользователи', 'admin': True, 'methodist': False, 'dean': False, 'teacher': False, 'dispatcher': False},
        {'feature': 'Преподаватели', 'admin': True, 'methodist': True, 'dean': False, 'teacher': False, 'dispatcher': False},
        {'feature': 'Студенты', 'admin': True, 'methodist': False, 'dean': True, 'teacher': False, 'dispatcher': False},
        {'feature': 'Группы', 'admin': True, 'methodist': True, 'dean': True, 'teacher': False, 'dispatcher': False},
        {'feature': 'Предметы', 'admin': True, 'methodist': True, 'dean': False, 'teacher': False, 'dispatcher': False},
        {'feature': 'Нагрузка', 'admin': True, 'methodist': True, 'dean': False, 'teacher': True, 'dispatcher': False},
        {'feature': 'Планы', 'admin': True, 'methodist': True, 'dean': False, 'teacher': True, 'dispatcher': False},
        {'feature': 'Ведомости', 'admin': True, 'methodist': False, 'dean': True, 'teacher': True, 'dispatcher': False},
        {'feature': 'Приказы', 'admin': True, 'methodist': False, 'dean': True, 'teacher': False, 'dispatcher': False},
        {'feature': 'Расписание', 'admin': True, 'methodist': False, 'dean': False, 'teacher': False, 'dispatcher': True},
        {'feature': 'Аудитории', 'admin': True, 'methodist': False, 'dean': False, 'teacher': False, 'dispatcher': True},
        {'feature': 'Отчеты', 'admin': True, 'methodist': True, 'dean': True, 'teacher': False, 'dispatcher': False},
        {'feature': 'Настройки', 'admin': True, 'methodist': False, 'dean': False, 'teacher': False, 'dispatcher': False},
        {'feature': 'Логи', 'admin': True, 'methodist': False, 'dean': False, 'teacher': False, 'dispatcher': False},
        {'feature': 'Бэкапы', 'admin': True, 'methodist': False, 'dean': False, 'teacher': False, 'dispatcher': False},
    ]
    
    return render_template('docs/roles.html', roles=roles, permission_matrix=permission_matrix)