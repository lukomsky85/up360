"""Демо-данные «Демонстрационного колледжа» для demo.up-360.ru.

fill() вызывается из deploy/demo_reset.py в контексте приложения на чистой базе, где уже есть роли,
права, время пар и виды занятий (seeds.seed_database). Все люди и организация вымышленные.

Даты считаются от сегодняшнего дня: журнал заполнен с 1 сентября по вчерашний день, КТП расставлены
по расписанию. Случайность привязана к самим записям, поэтому при ежечасном сбросе оценки и пропуски
прошлых занятий не меняются — добавляются только занятия новых дней.
"""
import hashlib
import random
from datetime import date, datetime, time, timedelta, timezone

PASSWORD_DEMO = 'demo360'
MAIL = 'demo.up-360.ru'

# ── Справочник: отделения, преподаватели, группы, дисциплины ─────────────────

FACULTIES = [
    ('oit', 'Отделение информационных технологий', 'ОИТ'),
    ('oeu', 'Отделение экономики и управления', 'ОЭУ'),
    # 3.7.16: отделение Северного филиала — то же название, что в головной (у филиалов названия свои)
    ('sev', 'Отделение информационных технологий', 'ОИТ-С'),
]

# 3.7.16: филиал (всё вымышленное). Его отделение — 'sev', звонки и аудитории свои.
BRANCH = dict(name='Северный филиал', full_name='Северный филиал Демонстрационного колледжа',
              address='г. Северогорск, ул. Лесная, 8', head_name='Ветров Алексей Павлович', head_position='Директор филиала',
              phone='+7 900 000-00-01', email='sever@' + 'demo.up-360.ru')
BRANCH_FACULTIES = {'sev'}
BRANCH_TIMES = [(1, '08:00', '09:30'), (2, '09:40', '11:10'), (3, '11:40', '13:10'), (4, '13:20', '14:50'),
                (5, '15:00', '16:30'), (6, '16:40', '18:10')]
BRANCH_ROOMS = [('101', 28, 'Учебная', False), ('102', 26, 'Учебная', False), ('201', 24, 'Учебная', False),
                ('305', 14, 'Компьютерный класс', True), ('306', 14, 'Компьютерный класс', True),
                ('Спортзал', 40, 'Спортивный зал', False)]

# ключ, ФИО, отделение, логин (None — без входа), пол для e-mail не нужен
TEACHERS = [
    ('orlov',     'Орлов Андрей Николаевич',      'oit', 'prepod'),
    ('sokolova',  'Соколова Марина Викторовна',   'oit', 'zavotd'),
    ('kravtsov',  'Кравцов Денис Олегович',       'oit', 'kravtsov'),
    ('efimova',   'Ефимова Татьяна Сергеевна',    'oit', 'efimova'),
    ('zakharov',  'Захаров Павел Ильич',          'oit', None),
    ('melnikova', 'Мельникова Анна Дмитриевна',   'oit', 'melnikova'),
    ('golubeva',  'Голубева Елена Петровна',      'oeu', None),
    ('nikitin',   'Никитин Олег Валерьевич',      'oeu', 'nikitin'),
    ('tarasov',   'Тарасов Игорь Михайлович',     'oit', None),
    ('lapteva',   'Лаптева Ольга Игоревна',       'oeu', 'lapteva'),
    ('fomina',    'Фомина Наталья Алексеевна',    'oeu', 'fomina'),
    ('shirokov',  'Широков Виктор Андреевич',     'oeu', None),
    # Северный филиал
    ('volkova',   'Волкова Ирина Андреевна',      'sev', 'zavotd_sev'),
    ('belyaev',   'Беляев Константин Сергеевич',  'sev', 'prepod_sev'),
    ('kuzmina',   'Кузьмина Ольга Викторовна',    'sev', None),
    ('gromov',    'Громов Артём Юрьевич',         'sev', None),
]

SPECIALTIES = {
    'isp': ('09.02.07 Информационные системы и программирование', 'ИСП', 'oit'),
    'bu':  ('38.02.01 Экономика и бухгалтерский учёт (по отраслям)', 'БУ', 'oeu'),
    'isps': ('09.02.07 Информационные системы и программирование', 'ИСПс', 'sev'),      # группы Северного филиала
}
PLAN_OF = {'isps': 'isp'}          # учебные планы общие: филиал учится по планам головной

# Дисциплина: пар в неделю, преподаватель, форма аттестации в конце семестра
COURSE_SUBJECTS = {
    ('isp', 1): [('Русский язык', 1, 'golubeva', 'Экзамен'), ('Литература', 1, 'golubeva', 'Зачёт с оценкой'),
                 ('Иностранный язык', 1, 'melnikova', 'Зачёт с оценкой'), ('Математика', 2, 'efimova', 'Экзамен'),
                 ('История', 1, 'nikitin', 'Зачёт с оценкой'), ('Физическая культура', 1, 'tarasov', 'Зачёт'),
                 ('Информатика', 2, 'orlov', 'Зачёт с оценкой'), ('Физика', 1, 'zakharov', 'Зачёт с оценкой')],
    ('isp', 2): [('Основы алгоритмизации и программирования', 2, 'orlov', 'Экзамен'),
                 ('Операционные системы и среды', 2, 'kravtsov', 'Зачёт с оценкой'),
                 ('Элементы высшей математики', 1, 'efimova', 'Экзамен'),
                 ('Компьютерные сети', 1, 'kravtsov', 'Зачёт с оценкой'),
                 ('Иностранный язык в профессиональной деятельности', 1, 'melnikova', 'Зачёт с оценкой'),
                 ('Физическая культура', 1, 'tarasov', 'Зачёт')],
    ('isp', 3): [('МДК.01.01 Разработка программных модулей', 3, 'orlov', 'Экзамен'),
                 ('МДК.11.01 Технология разработки и защиты баз данных', 2, 'sokolova', 'Экзамен'),
                 ('Стандартизация, сертификация и техническое документирование', 1, 'kravtsov', 'Зачёт с оценкой'),
                 ('Иностранный язык в профессиональной деятельности', 1, 'melnikova', 'Зачёт с оценкой'),
                 ('Физическая культура', 1, 'tarasov', 'Зачёт')],
    ('bu', 1):  [('Русский язык', 1, 'golubeva', 'Экзамен'), ('Литература', 1, 'golubeva', 'Зачёт с оценкой'),
                 ('Иностранный язык', 1, 'melnikova', 'Зачёт с оценкой'), ('Математика', 2, 'shirokov', 'Экзамен'),
                 ('История', 1, 'nikitin', 'Зачёт с оценкой'), ('Обществознание', 1, 'nikitin', 'Зачёт с оценкой'),
                 ('Информатика', 1, 'orlov', 'Зачёт с оценкой'), ('Физическая культура', 1, 'tarasov', 'Зачёт')],
    ('bu', 2):  [('Экономика организации', 2, 'lapteva', 'Экзамен'), ('Менеджмент', 1, 'lapteva', 'Зачёт с оценкой'),
                 ('МДК.01.01 Практические основы бухгалтерского учёта активов организации', 2, 'fomina', 'Экзамен'),
                 ('Налоги и налогообложение', 1, 'fomina', 'Зачёт с оценкой'), ('Статистика', 1, 'shirokov', 'Зачёт с оценкой'),
                 ('Иностранный язык в профессиональной деятельности', 1, 'melnikova', 'Зачёт с оценкой'),
                 ('Физическая культура', 1, 'tarasov', 'Зачёт')],
    # Северный филиал: свои преподаватели, Орлов ведёт информатику и в головной, и в филиале
    ('isps', 1): [('Русский язык', 1, 'kuzmina', 'Экзамен'), ('Иностранный язык', 1, 'kuzmina', 'Зачёт с оценкой'),
                  ('Математика', 2, 'belyaev', 'Экзамен'), ('История', 1, 'kuzmina', 'Зачёт с оценкой'),
                  ('Физическая культура', 1, 'gromov', 'Зачёт'), ('Информатика', 1, 'orlov', 'Зачёт с оценкой')],
    ('isps', 2): [('Основы алгоритмизации и программирования', 2, 'belyaev', 'Экзамен'),
                  ('Операционные системы и среды', 2, 'volkova', 'Зачёт с оценкой'),
                  ('Элементы высшей математики', 1, 'belyaev', 'Экзамен'),
                  ('Компьютерные сети', 1, 'volkova', 'Зачёт с оценкой'), ('Физическая культура', 1, 'gromov', 'Зачёт')],
}

GROUPS = [('isp', 1, 22), ('isp', 2, 21), ('isp', 3, 19), ('bu', 1, 20), ('bu', 2, 18), ('isps', 1, 16), ('isps', 2, 15)]
CURATORS = {('isp', 1): 'efimova', ('isp', 2): 'kravtsov', ('isp', 3): 'orlov', ('bu', 1): 'golubeva', ('bu', 2): 'fomina',
            ('isps', 1): 'kuzmina', ('isps', 2): 'belyaev'}

# Темы: разделы и темы. Часы распределяются по объёму дисциплины.
TOPICS = {
    'Информатика': [('Информация и информационные процессы', ['Информация и её свойства', 'Системы счисления',
                     'Кодирование информации', 'Логика и логические операции']),
                    ('Алгоритмы и программы', ['Понятие алгоритма, способы записи', 'Основные алгоритмические конструкции',
                     'Знакомство с языком Python', 'Ветвления и циклы']),
                    ('Информационные технологии', ['Электронные таблицы', 'Базы данных: основные понятия',
                     'Компьютерные сети и интернет', 'Информационная безопасность'])],
    'Математика': [('Алгебра', ['Действительные числа', 'Степени и корни', 'Логарифмы', 'Показательные уравнения']),
                   ('Тригонометрия', ['Тригонометрические функции', 'Основные тождества', 'Тригонометрические уравнения']),
                   ('Функции и графики', ['Свойства функций', 'Преобразования графиков', 'Производная и её смысл'])],
    'Элементы высшей математики': [('Линейная алгебра', ['Матрицы и действия с ними', 'Определители',
                                     'Системы линейных уравнений', 'Метод Гаусса']),
                                    ('Математический анализ', ['Предел функции', 'Производная', 'Интеграл'])],
    'Русский язык': [('Язык и речь', ['Язык как система', 'Функциональные стили речи', 'Текст и его признаки']),
                     ('Орфография и пунктуация', ['Правописание корней', 'Правописание приставок', 'Знаки препинания в сложном предложении'])],
    'Литература': [('Литература XIX века', ['А. С. Пушкин: лирика', 'М. Ю. Лермонтов «Герой нашего времени»',
                    'Н. В. Гоголь «Мёртвые души»', 'И. С. Тургенев «Отцы и дети»']),
                   ('Литература XX века', ['Поэзия Серебряного века', 'М. А. Булгаков «Мастер и Маргарита»'])],
    'История': [('Россия в XX веке', ['Революция 1917 года', 'Гражданская война', 'Индустриализация',
                 'Великая Отечественная война']), ('Современная Россия', ['Россия в 1990-е годы', 'Россия в XXI веке'])],
    'Обществознание': [('Человек и общество', ['Общество как система', 'Человек и деятельность', 'Познание']),
                       ('Экономика и право', ['Экономика и рынок', 'Основы права', 'Права и свободы человека'])],
    'Физика': [('Механика', ['Кинематика', 'Законы Ньютона', 'Законы сохранения']),
               ('Молекулярная физика', ['Основы МКТ', 'Термодинамика']), ('Электродинамика', ['Электрическое поле', 'Постоянный ток'])],
    'Иностранный язык': [('Повседневное общение', ['Знакомство и о себе', 'Мой колледж', 'Город и транспорт']),
                         ('Грамматика', ['Present Simple и Present Continuous', 'Past Simple', 'Модальные глаголы'])],
    'Иностранный язык в профессиональной деятельности': [('Профессия', ['Моя специальность', 'Рабочее место',
                         'Деловое письмо']), ('Тексты по специальности', ['Чтение технической документации', 'Презентация проекта'])],
    'Физическая культура': [('Лёгкая атлетика', ['Бег на короткие дистанции', 'Бег на длинные дистанции']),
                            ('Спортивные игры', ['Волейбол', 'Баскетбол']), ('ОФП', ['Общая физическая подготовка'])],
    'Основы алгоритмизации и программирования': [('Основы алгоритмизации', ['Алгоритм и его свойства',
                         'Блок-схемы', 'Типы данных и переменные']),
                         ('Программирование на Python', ['Ветвления', 'Циклы', 'Списки и строки', 'Функции', 'Словари и множества']),
                         ('Объектно-ориентированное программирование', ['Классы и объекты', 'Наследование'])],
    'Операционные системы и среды': [('Общие сведения об ОС', ['Назначение и функции ОС', 'Процессы и потоки',
                         'Управление памятью']), ('Работа в ОС', ['Файловые системы', 'Командная строка Linux',
                         'Пользователи и права доступа', 'Службы и журналы'])],
    'Компьютерные сети': [('Основы сетей', ['Модель OSI', 'Стек TCP/IP', 'IP-адресация и маски']),
                          ('Сетевое оборудование', ['Коммутаторы и VLAN', 'Маршрутизация', 'Беспроводные сети'])],
    'МДК.01.01 Разработка программных модулей': [('Проектирование модулей', ['Жизненный цикл ПО', 'Требования и ТЗ',
                         'UML-диаграммы']), ('Разработка', ['Модульная структура программы', 'Работа с файлами',
                         'Обработка исключений', 'Тестирование модулей', 'Отладка и профилирование']),
                         ('Командная разработка', ['Системы контроля версий: Git', 'Код-ревью', 'Документирование кода'])],
    'МДК.11.01 Технология разработки и защиты баз данных': [('Проектирование БД', ['Модели данных',
                         'ER-диаграммы', 'Нормализация']), ('Язык SQL', ['SELECT и фильтрация', 'Соединения таблиц',
                         'Группировка и агрегаты', 'Изменение данных']), ('Защита данных', ['Пользователи и роли СУБД',
                         'Резервное копирование'])],
    'Стандартизация, сертификация и техническое документирование': [('Стандартизация',
                         ['Основы стандартизации', 'ГОСТ 19 и ГОСТ 34']), ('Документирование', ['Техническое задание',
                         'Руководство пользователя', 'Сертификация ПО'])],
    'Экономика организации': [('Организация как субъект рынка', ['Организация и её виды', 'Основные средства',
                         'Оборотные средства']), ('Ресурсы и результаты', ['Трудовые ресурсы и оплата труда',
                         'Себестоимость продукции', 'Цена и ценообразование', 'Прибыль и рентабельность'])],
    'Менеджмент': [('Основы управления', ['Сущность менеджмента', 'Функции менеджмента', 'Мотивация']),
                   ('Управленческие решения', ['Принятие решений', 'Коммуникации в организации'])],
    'МДК.01.01 Практические основы бухгалтерского учёта активов организации': [('Документирование',
                         ['Первичные документы', 'План счетов', 'Двойная запись']), ('Учёт активов', ['Учёт денежных средств',
                         'Учёт расчётов', 'Учёт основных средств', 'Учёт материалов'])],
    'Налоги и налогообложение': [('Налоговая система', ['Налоговая система РФ', 'Элементы налога']),
                                 ('Основные налоги', ['НДС', 'Налог на прибыль', 'НДФЛ', 'Страховые взносы'])],
    'Статистика': [('Общая теория статистики', ['Предмет и метод статистики', 'Статистическое наблюдение',
                    'Сводка и группировка']), ('Анализ данных', ['Средние величины', 'Ряды динамики', 'Индексы'])],
}

# ── 3.7.49: демо вуза — те же люди, группы и сценарии, вузовские названия ───────────────
# Тип берётся из настроек инстанса (institution_type задаёт сервер лицензий): demo.up-360.ru — колледж,
# demo-vuz.up-360.ru — вуз. Ключи (isp, bu, oit…) общие, меняются только названия.
IS_VUZ = False
VUZ_TITLES = {
    'Русский язык': 'Русский язык и культура речи', 'Литература': 'Философия', 'Математика': 'Математический анализ',
    'История': 'История России', 'Обществознание': 'Правоведение', 'Физическая культура': 'Физическая культура и спорт',
    'Основы алгоритмизации и программирования': 'Алгоритмы и структуры данных',
    'Операционные системы и среды': 'Операционные системы',
    'Элементы высшей математики': 'Линейная алгебра и аналитическая геометрия',
    'Иностранный язык в профессиональной деятельности': 'Профессиональный иностранный язык',
    'МДК.01.01 Разработка программных модулей': 'Технологии программирования',
    'МДК.11.01 Технология разработки и защиты баз данных': 'Проектирование и защита баз данных',
    'Стандартизация, сертификация и техническое документирование': 'Стандартизация и сертификация программного обеспечения',
    'МДК.01.01 Практические основы бухгалтерского учёта активов организации': 'Бухгалтерский учёт и анализ',
    'Индивидуальный проект': 'Курсовой проект',
}
VUZ_TOPICS = {
    'Философия': [('Философия и её история', ['Предмет и функции философии', 'Античная философия', 'Философия Нового времени',
                   'Русская философия']), ('Проблемы философии', ['Бытие и сознание', 'Познание и истина', 'Человек и общество'])],
    'Математический анализ': [('Пределы и непрерывность', ['Числовые последовательности', 'Предел функции', 'Непрерывность']),
                              ('Дифференциальное исчисление', ['Производная', 'Исследование функций', 'Ряд Тейлора']),
                              ('Интегральное исчисление', ['Неопределённый интеграл', 'Определённый интеграл'])],
    'Правоведение': [('Основы права', ['Право и государство', 'Конституционное право', 'Гражданское право']),
                     ('Право в профессии', ['Трудовое право', 'Защита информации и персональных данных'])],
}
VUZ_FACULTIES = {'oit': ('Факультет информационных технологий', 'ФИТ'), 'oeu': ('Экономический факультет', 'ЭФ'),
                 'sev': ('Факультет информационных технологий', 'ФИТ-С')}
VUZ_DEPTS = {'oit': ('Кафедра информационных систем и технологий', 'ИСиТ'), 'oeu': ('Кафедра экономики и учёта', 'ЭиУ'),
             'sev': ('Кафедра информационных систем и технологий', 'ИСиТ-С')}
VUZ_SPECIALTIES = {'isp': ('09.03.02 Информационные системы и технологии', 'ИСТ'), 'bu': ('38.03.01 Экономика', 'ЭК'),
                   'isps': ('09.03.02 Информационные системы и технологии', 'ИСТс')}


def T(title):
    """Название дисциплины для типа демо (у вуза — вузовское)."""
    return VUZ_TITLES.get(title, title) if IS_VUZ else title


def _vuz_apply():
    """Переключить справочники на вуз: факультеты, направления, дисциплины, темы КТП, филиал, зав. кафедрой."""
    global IS_VUZ, FACULTIES, SPECIALTIES, COURSE_SUBJECTS, TOPICS, BRANCH, TEACHERS
    if IS_VUZ:
        return
    IS_VUZ = True
    FACULTIES = [(k, VUZ_FACULTIES[k][0], VUZ_FACULTIES[k][1]) for k, _n, _s in FACULTIES]
    SPECIALTIES = {k: (VUZ_SPECIALTIES[k][0], VUZ_SPECIALTIES[k][1], v[2]) for k, v in SPECIALTIES.items()}
    COURSE_SUBJECTS = {k: [(T(t), p, tk, e) for t, p, tk, e in rows] for k, rows in COURSE_SUBJECTS.items()}
    fix = lambda x: x.replace('колледж', 'университет')
    TOPICS = {T(k): [(fix(sec), [fix(t) for t in ts]) for sec, ts in v] for k, v in TOPICS.items()}
    TOPICS.update(VUZ_TOPICS)
    BRANCH = dict(BRANCH, full_name='Северный филиал Демонстрационного университета')
    TEACHERS = [(k, n, f, 'zavkaf' if k == 'kravtsov' else lg) for k, n, f, lg in TEACHERS]   # Кравцов — зав. кафедрой


MALE_LAST = ['Алексеев', 'Андреев', 'Баранов', 'Белов', 'Борисов', 'Васильев', 'Волков', 'Воробьёв', 'Гаврилов',
             'Голованов', 'Григорьев', 'Давыдов', 'Дмитриев', 'Егоров', 'Жуков', 'Зайцев', 'Иванов', 'Ильин',
             'Карпов', 'Ковалёв', 'Комаров', 'Королёв', 'Кузнецов', 'Лебедев', 'Макаров', 'Медведев', 'Миронов',
             'Морозов', 'Николаев', 'Новиков', 'Осипов', 'Павлов', 'Петров', 'Поляков', 'Романов', 'Савельев',
             'Семёнов', 'Сергеев', 'Смирнов', 'Соловьёв', 'Степанов', 'Тихонов', 'Фёдоров', 'Филиппов', 'Чернов', 'Яковлев']
MALE_FIRST = ['Александр', 'Алексей', 'Артём', 'Владислав', 'Даниил', 'Денис', 'Дмитрий', 'Егор', 'Иван', 'Илья',
              'Кирилл', 'Максим', 'Матвей', 'Михаил', 'Никита', 'Роман', 'Семён', 'Тимофей', 'Ярослав']
FEMALE_FIRST = ['Алина', 'Анастасия', 'Анна', 'Валерия', 'Варвара', 'Вероника', 'Дарья', 'Екатерина', 'Елизавета',
                'Ксения', 'Мария', 'Милана', 'Полина', 'Софья', 'Ульяна', 'Юлия', 'Виктория', 'Алёна']
PATRON_M = ['Александрович', 'Алексеевич', 'Андреевич', 'Дмитриевич', 'Игоревич', 'Михайлович', 'Николаевич',
            'Олегович', 'Павлович', 'Сергеевич', 'Викторович', 'Юрьевич']
PATRON_F = [p[:-2] + 'на' for p in PATRON_M]


def _rng(*key):
    """Детерминированный генератор для записи: одинаковые ключи — одинаковые оценки при каждом сбросе."""
    return random.Random(int(hashlib.sha256('|'.join(map(str, key)).encode()).hexdigest()[:12], 16))


def _female(last):
    return last + 'а'                            # все фамилии в списке на -ов/-ев/-ёв/-ин


def _student_names(n, salt):
    r, out, seen = _rng('students', salt), [], set()
    while len(out) < n:
        last = r.choice(MALE_LAST)
        if r.random() < 0.5:
            name = f'{last} {r.choice(MALE_FIRST)} {r.choice(PATRON_M)}'
        else:
            name = f'{_female(last)} {r.choice(FEMALE_FIRST)} {r.choice(PATRON_F)}'
        if name not in seen:
            seen.add(name); out.append(name)
    return sorted(out)


def _plan_items(subject, pairs_per_week, weeks):
    """Строки КТП: разделы, темы с часами, контрольные, самостоятельная, итоговая аттестация."""
    sections = TOPICS.get(subject) or [('Основной раздел', [f'Тема {i}' for i in range(1, 7)])]
    total_pairs = max(4, pairs_per_week * weeks)
    reserved = len(sections) + 1                # контрольная на раздел + аттестация
    topics = [t for _, ts in sections for t in ts]
    per = max(1, (total_pairs - reserved) // len(topics))
    extra = (total_pairs - reserved) - per * len(topics)
    items, k = [], 0
    for si, (sec, ts) in enumerate(sections, 1):
        items.append({'kind': 'section', 'title': f'Раздел {si}. {sec}', 'hours': 0, 'lesson_type': None, 'homework': ''})
        for t in ts:
            p = per + (1 if k < extra else 0); k += 1
            lt = 'Практическое занятие' if (k % 3 == 0 and p >= 1) else 'Теоретическое занятие'
            if subject == 'Физическая культура':
                lt = 'Практическое занятие'
            items.append({'kind': 'topic', 'title': t, 'hours': max(1, p) * 2, 'lesson_type': lt,
                          'homework': '' if lt == 'Практическое занятие' else f'Конспект по теме «{t}», вопросы к занятию'})
        items.append({'kind': 'topic', 'title': f'Контрольная работа по разделу {si}', 'hours': 2,
                      'lesson_type': 'Контрольная работа', 'homework': ''})
        if si == 1 and subject != 'Физическая культура':
            items.append({'kind': 'topic', 'title': f'Подготовка сообщения по разделу {si}', 'hours': 4,
                          'lesson_type': 'Самостоятельная работа', 'homework': 'Сообщение 3–5 минут'})
    items.append({'kind': 'topic', 'title': 'Промежуточная аттестация', 'hours': 2,
                  'lesson_type': 'Промежуточная аттестация', 'homework': ''})
    return items



# ── 3.7.46: библиотека и литература РПД (для СПО и для вуза — по типу организации) ──
LIB_AUTHORS = ['Белов С. П.', 'Карпова А. В.', 'Мельников Д. А.', 'Гордеева Н. И.', 'Савельев К. Р.', 'Лебедева О. М.',
               'Широкова Е. А.', 'Демидов В. Л.', 'Ковалёва И. С.', 'Тимофеев А. Н.', 'Полякова Т. Ю.', 'Зуев Г. Б.']
LIB_PUBLISHERS = [('Москва', 'Учебная книга'), ('Санкт-Петербург', 'Наука и практика'), ('Москва', 'Профкнига'),
                  ('Северогорск', 'Северное издательство'), ('Москва', 'Высшая школа-Демо')]
LIB_FUND = ['Математика', 'Физика', 'Химия', 'История России', 'Русский язык и культура речи', 'Иностранный язык в профессиональной деятельности',
            'Физическая культура', 'Безопасность жизнедеятельности', 'Экономика организации', 'Инженерная графика',
            'Электротехника и электроника', 'Метрология, стандартизация и сертификация', 'Основы алгоритмизации и программирования',
            'Компьютерные сети', 'Базы данных', 'Психология общения', 'Правовое обеспечение профессиональной деятельности',
            'Информационные технологии в профессиональной деятельности', 'Менеджмент', 'Экологические основы природопользования']
_CODE = __import__('re').compile(r'^((?:МДК|ОП|ОГСЭ|ЕН|ПМ|УП|ПП|ОУД|СГ|Б\d)[.\w]*)\s+(.*)$')


def _seed_library(today, acad_dash, teachers, students, users):
    """Каталог библиотеки и РПД с литературой: в норме, мало экземпляров, устаревшие издания, электронные (ЭБС),
    издание не из библиотеки, РПД без основной литературы.
    3.7.48: ИРБИС «подключён» — заполнены настройки сервера, а записи лежат на учебном сервере ИРБИС
    (таблица library_demo_irbis, см. utils.library.DemoIrbis). Книги из РПД уже найдены в ИРБИС (источник irbis),
    на сервере есть и книги, которых в каталоге Учебного Плана ещё нет — их находит поиск из РПД;
    несколько книг загружены файлом выгрузки."""
    import json
    from extensions import db
    from models import Rpd, SystemSetting
    from utils import library as LB
    try:
        from utils.terminology import get_institution_type
        vuz = get_institution_type() == 'vuz'
    except Exception:
        vuz = False
    # таблица — в той же транзакции, что и всё демо (отдельное соединение SQLite здесь ждёт блокировку)
    db.session.execute(db.text(
        'CREATE TABLE IF NOT EXISTS library_books (id INTEGER PRIMARY KEY, source VARCHAR(10) NOT NULL, '
        'ext_id VARCHAR(80) NOT NULL, title VARCHAR(500), authors VARCHAR(500), year INTEGER, publisher VARCHAR(200), '
        'city VARCHAR(100), pages VARCHAR(40), isbn VARCHAR(60), url VARCHAR(500), copies INTEGER DEFAULT 0, '
        'gost TEXT, search TEXT, updated_at DATETIME, UNIQUE (source, ext_id))'))
    db.session.execute(db.text('CREATE INDEX IF NOT EXISTS ix_library_books_year ON library_books (year)'))
    LB._ready = True
    db.session.execute(db.text('DELETE FROM library_books'))
    db.session.execute(db.text('CREATE TABLE IF NOT EXISTS library_demo_irbis (mfn INTEGER PRIMARY KEY, fields TEXT NOT NULL)'))
    db.session.execute(db.text('DELETE FROM library_demo_irbis'))
    for key, value in (('irbis_host', '10.0.12.5'), ('irbis_port', '6666'), ('irbis_user', 'UCHPLAN'), ('irbis_db', 'IBIS'),
                       ('irbis_password', 'demo')):
        st = SystemSetting.query.filter_by(key=key).first()
        if not st:
            st = SystemSetting(key=key, category='library'); db.session.add(st)
        st.value = value
    kind_word = 'учебник для вузов' if vuz else 'учебник для СПО'
    aid_word = 'учебное пособие для вузов' if vuz else 'учебное пособие для СПО'
    org = 'Демонстрационный ' + ('университет' if vuz else 'колледж')
    who = {}                                                   # дисциплина → (преподаватель, студентов)
    for (spec, course), items in list(COURSE_SUBJECTS.items()) + [(('isp', 3), [(T('Индивидуальный проект'), 1, 'sokolova', '')])]:
        for title, _ppw, tkey, _exam in items:
            t, n = who.get(title, (tkey, 0))
            who[title] = (t, n + len(students.get((spec, course), [])))
    n_book, made_rpd, Y = 0, 0, today.year
    mfn = 0

    def book(author, title, sub, year, copies, url='', pages=None, src='irbis'):
        """src: irbis — запись на сервере ИРБИС, уже найдена из РПД; server — только на сервере ИРБИС;
        file — загружена файлом выгрузки."""
        nonlocal n_book, mfn
        n_book += 1
        r = _rng('lib', title, n_book)
        city, pub = LIB_PUBLISHERS[r.randrange(len(LIB_PUBLISHERS))]
        sur, ini = author.split(' ', 1)
        fields = [(700, f'^A{sur}^B{ini}'), (200, f'^A{title}^E{sub}'), (210, f'^A{city}^C{pub}^D{year}'),
                  (215, f'^A{pages or r.randrange(160, 480)}')]
        if url:
            fields.append((951, f'^I{url}'))
        fields += [(910, f'^A0^B{n_book}{i:03d}') for i in range(copies)]
        if r.random() < 0.15 and copies > 3:                   # пара экземпляров списана — ИРБИС их не считает
            fields += [(910, f'^A6^B{n_book}9{i:02d}') for i in range(2)]
        if src == 'file':
            b = LB.to_book(fields, f'demo:{n_book}')
            LB.upsert(b, 'file')
            return b['gost']
        mfn += 1
        db.session.execute(db.text('INSERT INTO library_demo_irbis (mfn, fields) VALUES (:m, :f)'),
                           {'m': mfn, 'f': json.dumps(fields, ensure_ascii=False)})
        b = LB.to_book(fields, f'IBIS:{mfn}')
        if src == 'irbis':
            LB.upsert(b, 'irbis')
        return b['gost']

    for title, (tkey, n) in sorted(who.items()):
        r = _rng('rpd', title)
        m = _CODE.match(title)
        code, topic = (m.group(1), m.group(2)) if m else (None, title)
        a1, a2, a3 = r.sample(LIB_AUTHORS, 3)
        short = r.random() < 0.25                                # мало экземпляров
        main = [book(a1, topic, kind_word, Y - r.randrange(0, 4), max(2, int(n * 0.2)) if short else int(n * 0.6) + r.randrange(3, 10))]
        main.append(book(a2, topic + ': практикум', aid_word, Y - r.randrange(0, 3), 0, url=f'https://ebs.{MAIL}/book/{n_book + 1}'))
        old = book(a3, 'Основы дисциплины «' + topic + '»', 'учебное пособие', Y - r.randrange(8, 14), r.randrange(5, 30))
        extra = []
        if r.random() < 0.3:
            main.append(old)                                   # устаревшее издание в основной литературе
        else:
            extra.append(old)
        if r.random() < 0.2:                                   # издание, которого нет в библиотеке
            main.append(f'{r.choice(LIB_AUTHORS).split()[0]}, {r.choice(LIB_AUTHORS).split(" ", 1)[1]} {topic}. Справочник. – '
                        f'Москва, {Y - 1}. – 210 с.')
        t = teachers.get(tkey)
        method = [book(t.name.split()[0] + ' ' + '. '.join(x[0] for x in t.name.split()[1:3]) + '.' if t else a1,
                       'Методические указания по дисциплине «' + topic + '»', 'для обучающихся', Y - 1, 30, pages=r.randrange(24, 60))]
        empty = r.random() < 0.08                              # РПД без основной литературы
        if r.random() < 0.5:                                   # свежее издание есть в ИРБИС, в РПД его ещё нет
            book(r.choice(LIB_AUTHORS), topic, kind_word + ', 2-е изд., перераб. и доп.', Y, r.randrange(15, 60), src='server')
        lit = {'main': [] if empty else [{'text': x, 'url': ''} for x in main],
               'extra': [{'text': x, 'url': ''} for x in extra], 'method': [{'text': x, 'url': ''} for x in method]}
        mine = tkey == 'orlov'
        rp = Rpd(title=title, code=code, kind='disc', academic_year=acad_dash, year_title=Y,
                 status='draft' if mine else r.choice(['approved', 'approved', 'checked', 'review', 'published']),
                 authors=t.name if t else None, department_id=t.department_id if t else None,
                 gos_name='ФГОС ВО' if vuz else 'ФГОС СПО')
        rp.put('texts', {'goals': f'Формирование у обучающихся знаний и умений в области «{topic}», необходимых для освоения '
                                  f'образовательной программы {org.lower()}а.'})
        rp.put('lit', lit)
        db.session.add(rp)
        made_rpd += 1
    for i, (a, ttl) in enumerate([('Белов С. П.', 'Цифровая грамотность'), ('Карпова А. В.', 'Основы проектной деятельности'),
                                  ('Зуев Г. Б.', 'Охрана труда'), ('Лебедева О. М.', 'Деловая культура и этика')]):
        book(a, ttl, aid_word, Y - i, 12 + i * 5, src='file')
    # остальной фонд на сервере ИРБИС: находится поиском из РПД и попадает в каталог Учебного Плана
    for i, ttl in enumerate(LIB_FUND):
        r = _rng('fund', ttl)
        for k in range(2):
            el = r.random() < 0.3
            book(LIB_AUTHORS[(i * 2 + k) % len(LIB_AUTHORS)], ttl, (kind_word if k == 0 else aid_word), Y - r.randrange(0, 9),
                 0 if el else r.randrange(5, 70), url=f'https://ebs.{MAIL}/book/f{i}{k}' if el else '', src='server')
    return n_book, made_rpd


def fill(today=None):
    from extensions import db
    from models import (AcademicPlan, Attendance, Auditorium, ClassType, Department, Faculty, Grade, GradeSheet,
                        Holiday, JournalMark, LessonRecord, LessonTime, Notification, Order, OrderStudent,
                        PlanSubject, Role, Student, StudentGroup, Subject, SystemSetting, Teacher, ThematicPlan,
                        ThematicPlanItem, TimetableEntry, User, Workload)
    try:
        from models import Branch, TeacherBranch                 # 3.7.16
    except ImportError:
        Branch = TeacherBranch = None
    from utils import ktp as K
    from utils.journal import period_range
    from utils.demo import accounts as _demo_accounts

    try:
        from utils.terminology import get_institution_type
        if get_institution_type() == 'vuz':
            _vuz_apply()
    except ImportError:
        pass
    DEMO_ACCOUNTS = _demo_accounts('vuz' if IS_VUZ else 'spo')

    today = today or date.today()
    now = datetime.now(timezone.utc)
    sem_code, year_label = K.current_semester(today)            # 'autumn', '2026/2027'
    Y = int(year_label[:4])
    acad_dash = f'{Y}-{Y + 1}'
    sem_ru = 'Осень' if sem_code == 'autumn' else 'Весна'
    try:                                                     # 3.7.27: колонка students.user_id и роль «студент»
        from utils.student_portal import ensure_schema_now
        ensure_schema_now()
    except ImportError:
        pass
    roles = {r.name: r for r in Role.query.all()}

    def setting(key, value, category='general'):
        s = SystemSetting.query.filter_by(key=key).first()
        if not s:
            s = SystemSetting(key=key, category=category); db.session.add(s)
        s.value = value

    setting('system_name', 'Учебный План 360° — демо')
    setting('academic_year', acad_dash, 'academic')
    setting('semester', sem_ru, 'academic')
    setting('timezone', 'Europe/Moscow')
    setting('smtp_enabled', 'false', 'email')

    # ── Отделения, преподаватели ──
    branch = None
    if Branch is not None:
        branch = Branch(**BRANCH); db.session.add(branch); db.session.flush()
    fac, dept = {}, {}
    for key, name, short in FACULTIES:
        if key in BRANCH_FACULTIES and branch is None:
            continue
        in_br = key in BRANCH_FACULTIES
        f = Faculty(name=name, short_name=short, description=('Демонстрационный факультет' if IS_VUZ else 'Демонстрационное отделение')
                    + (' филиала' if in_br else ''),
                    **({'branch_id': branch.id} if in_br else {}))
        db.session.add(f); db.session.flush(); fac[key] = f
        dn, ds = VUZ_DEPTS[key] if IS_VUZ else (name, short)
        d = Department(name=dn + (' (Северный филиал)' if in_br else ''), short_name=ds, faculty_id=f.id,
                       room='каб. 101' if key in ('oit', 'sev') else 'каб. 201')
        db.session.add(d); db.session.flush(); dept[key] = d
    teachers = {}
    for key, name, fk, _login in TEACHERS:
        if fk not in dept:
            continue
        t = Teacher(name=name, department_id=dept[fk].id, email=f'{key}@{MAIL}', phone='+7 900 000-00-00')
        db.session.add(t); db.session.flush(); teachers[key] = t
    fac['oit'].dean_id = teachers['sokolova'].id
    fac['oeu'].dean_id = teachers['lapteva'].id
    if branch is not None:
        fac['sev'].dean_id = teachers['volkova'].id
        for k in ('volkova', 'belyaev', 'kuzmina', 'gromov', 'orlov'):          # Орлов работает в двух местах
            db.session.add(TeacherBranch(teacher_id=teachers[k].id, branch_id=branch.id))
        lt0 = {l.lesson_number for l in LessonTime.query.all()}
        for n, a_, b_ in BRANCH_TIMES:
            if n in lt0:
                db.session.add(LessonTime(lesson_number=n, start_time=a_, end_time=b_, is_active=True, branch_id=branch.id))
    else:                                                    # версия без филиалов — их данных не создаём
        GROUPS[:] = [g for g in GROUPS if SPECIALTIES[g[0]][2] in fac]

    # ── Пользователи ──
    demo_by_user = {a['username']: a for a in DEMO_ACCOUNTS}
    users = {}
    admin = User.query.filter_by(username='admin').first()
    for a in DEMO_ACCOUNTS:
        if a.get('branch') and branch is None:
            continue
        if a['role'] not in roles:                           # роли «студент» нет в версиях без кабинета
            continue
        u = admin if a['username'] == 'admin' else User(username=a['username'])
        if u is None:
            u = User(username='admin')
        u.role, u.role_id = a['role'], roles[a['role']].id if a['role'] in roles else None
        u.full_name, u.email = a['full_name'], f"{a['username']}@{MAIL}"
        u.is_active = True; u.is_verified = True
        u.email_confirmed_at = now
        u.set_password(PASSWORD_DEMO)
        db.session.add(u); db.session.flush(); users[a['username']] = u
    users['prepod'].teacher_id = teachers['orlov'].id
    users['zavotd'].teacher_id = teachers['sokolova'].id
    if 'zavkaf' in users:                                    # 3.7.49: вуз — зав. кафедрой
        users['zavkaf'].teacher_id = teachers['kravtsov'].id
        dept['oit'].head_id = teachers['kravtsov'].id
    if branch is not None:
        users['prepod_sev'].teacher_id = teachers['belyaev'].id
        users['zavotd_sev'].teacher_id = teachers['volkova'].id
        users['zavotd_sev'].branch_id = branch.id               # видит только свой филиал
    for key, name, _fk, login in TEACHERS:
        if key not in teachers:
            continue
        if login and login not in demo_by_user:
            u = User(username=login, role='teacher', role_id=roles['teacher'].id, full_name=name,
                     email=f'{login}@{MAIL}', teacher_id=teachers[key].id, is_active=True, is_verified=True,
                     email_confirmed_at=now)
            u.set_password(hashlib.sha256(f'{login}{Y}x'.encode()).hexdigest()[:20])   # вход только у учебных ролей
            db.session.add(u); users[login] = u
    db.session.flush()

    # ── Аудитории ──
    rooms = []
    for num, cap, typ, comp in [('101', 30, 'Учебная', False), ('102', 30, 'Учебная', False), ('103', 28, 'Учебная', False),
                                ('201', 30, 'Учебная', False), ('204', 26, 'Учебная', False), ('305', 16, 'Компьютерный класс', True),
                                ('306', 16, 'Компьютерный класс', True), ('307', 18, 'Компьютерный класс', True),
                                ('Спортзал', 60, 'Спортивный зал', False), ('Актовый зал', 120, 'Лекционная', False)]:
        a = Auditorium(number=num, building='Главный корпус', capacity=cap, type=typ, has_projector=True,
                       has_computers=comp)
        db.session.add(a); rooms.append(a)
    if branch is not None:                                   # у филиала свои аудитории — номера те же, корпус другой
        for num, cap, typ, comp in BRANCH_ROOMS:
            a = Auditorium(number=num, building='Корпус филиала', capacity=cap, type=typ, has_projector=True,
                           has_computers=comp, branch_id=branch.id)
            db.session.add(a); rooms.append(a)
    db.session.flush()

    # ── Дисциплины ──
    subjects = {}
    for (spec, _c), rows in COURSE_SUBJECTS.items():
        for title, _p, tkey, _e in rows:
            if title not in subjects:
                fk = next(t[2] for t in TEACHERS if t[0] == tkey)
                s = Subject(title=title, department_id=dept[fk].id, faculty_id=fac[fk].id)
                db.session.add(s); subjects[title] = s
    db.session.flush()
    ctypes = {c.name: c for c in ClassType.query.all()}
    ct_theory = ctypes.get('Лекция') or next(iter(ctypes.values()), None)
    ct_practice = ctypes.get('Практическое занятие') or ct_theory

    # ── Группы и студенты ──
    groups, students = {}, {}
    for spec, course, size in GROUPS:
        sname, prefix, fk = SPECIALTIES[spec]
        enrolled = Y - course + 1
        g = StudentGroup(name=f'{prefix}-{enrolled % 100:02d}', specialty=sname, year=course,
                         department=fac[fk].name, curator_id=teachers[CURATORS[(spec, course)]].id, faculty_id=fac[fk].id)
        db.session.add(g); db.session.flush(); groups[(spec, course)] = g
        st = []
        for i, name in enumerate(_student_names(size, g.name)):
            s = Student(full_name=name, group_id=g.id, enrollment_year=str(enrolled), status='active',
                        email=None, phone=None)
            db.session.add(s); st.append(s)
        db.session.flush(); students[(spec, course)] = st
    # особые случаи для отчётов и приказов
    students[('isp', 2)][5].status = 'academic'
    expelled = students[('bu', 2)][-1]          # по нему готовится приказ об отчислении (черновик)

    # 3.7.27: учебные входы студентов — первый студент группы получает имя из DEMO_ACCOUNTS и вход
    demo_students = {}
    for a in DEMO_ACCOUNTS:
        if a['role'] != 'student' or a['username'] not in users or a.get('group') not in students:
            continue
        s = students[a['group']][0]
        s.full_name = a['full_name']
        u = users[a['username']]
        u.must_change_password = False
        if a.get('branch') and branch is not None:
            u.branch_id = branch.id
        demo_students[s.id] = u.id
    db.session.flush()
    for sid, uid in demo_students.items():
        db.session.execute(db.text('UPDATE students SET user_id=:u WHERE id=:s'), {'u': uid, 's': sid})
    for a in DEMO_ACCOUNTS:                                  # 3.7.33: вход родителя учебного студента
        if a['role'] != 'parent' or a['username'] not in users or a.get('child') not in users:
            continue
        kid = next((sid for sid, uid in demo_students.items() if uid == users[a['child']].id), None)
        if kid is None:
            continue
        users[a['username']].must_change_password = False
        db.session.execute(db.text('INSERT INTO parent_links (user_id, student_id, created_at) VALUES (:u, :s, :t)'),
                           {'u': users[a['username']].id, 's': kid, 't': datetime.now()})

    # «Профиль» студента: средний балл и доля пропусков
    profile = {}
    for key, st in students.items():
        for i, s in enumerate(st):
            r = _rng('profile', s.full_name, key)
            kind = r.choices(['strong', 'good', 'avg', 'weak'], [3, 5, 4, 1])[0]
            mean = {'strong': 4.7, 'good': 4.1, 'avg': 3.5, 'weak': 2.9}[kind]
            absence = {'strong': 0.03, 'good': 0.06, 'avg': 0.1, 'weak': 0.22}[kind]
            profile[s.id] = (mean, absence)
    for sid in demo_students:                                # учебный студент — «хорошист» с парой пропусков
        profile[sid] = (4.2, 0.07)

    # ── Праздники и каникулы ──
    for title, ds, de, typ, off in [
        ('День знаний', date(Y, 9, 1), None, 'school', False),
        ('День народного единства', date(Y, 11, 4), None, 'federal', True),
        ('Зимняя сессия', date(Y, 12, 22), date(Y, 12, 30), 'school', False),
        ('Новогодние каникулы', date(Y, 12, 31), date(Y + 1, 1, 11), 'vacation', True),
        ('Зимние каникулы', date(Y + 1, 1, 26), date(Y + 1, 2, 7), 'vacation', True),
        ('День защитника Отечества', date(Y + 1, 2, 23), None, 'federal', True),
        ('Международный женский день', date(Y + 1, 3, 9), None, 'federal', True),
        ('Праздник Весны и Труда', date(Y + 1, 5, 1), None, 'federal', True),
        ('День Победы', date(Y + 1, 5, 11), None, 'federal', True),
        ('День России', date(Y + 1, 6, 12), None, 'federal', True),
    ]:
        db.session.add(Holiday(title=title, date_start=ds, date_end=de, event_type=typ, is_day_off=off,
                               created_by='admin'))
    db.session.flush()
    holidays = [(h.date_start, h.date_end) for h in Holiday.query.filter_by(is_day_off=True).all()]

    # ── Расписание (повторяется каждую неделю) ──
    lt = {l.lesson_number: l for l in LessonTime.query.filter(LessonTime.branch_id.is_(None)).all()} \
        if hasattr(LessonTime, 'branch_id') else {l.lesson_number: l for l in LessonTime.query.all()}
    lt_br = {l.lesson_number: l for l in LessonTime.query.filter_by(branch_id=branch.id).all()} if branch is not None else {}
    def _t(v):
        return v if isinstance(v, time) else datetime.strptime(str(v)[:5], '%H:%M').time()
    busy_g, busy_t, busy_r, entries = set(), set(), set(), []
    for (spec, course), g in groups.items():
        load = {d: 0 for d in range(1, 6)}
        gb = branch.id if branch is not None and SPECIALTIES[spec][2] in BRANCH_FACULTIES else None
        ltg = lt_br if gb else lt
        for title, ppw, tkey, _e in COURSE_SUBJECTS[(spec, course)]:
            for k in range(ppw):
                placed = False
                for day in sorted(load, key=lambda d: (load[d], d)):
                    for num in range(1, 5):
                        if (g.id, day, num) in busy_g or (tkey, day, num) in busy_t:
                            continue
                        want_pc = title.startswith(('Информатика', 'Основы алгоритмизации', 'МДК.01.01 Разработка',
                                                    'МДК.11.01', 'Операционные', 'Компьютерные', 'Алгоритмы',
                                                    'Технологии программирования', 'Проектирование и защита'))
                        cand = [r for r in rooms if (r.id, day, num) not in busy_r and getattr(r, 'branch_id', None) == gb and
                                (r.number == 'Спортзал' if title == T('Физическая культура')
                                 else (r.has_computers if want_pc else r.type == 'Учебная'))]
                        if not cand:
                            continue
                        room = cand[0]
                        busy_g.add((g.id, day, num)); busy_t.add((tkey, day, num)); busy_r.add((room.id, day, num))
                        load[day] += 1
                        e = TimetableEntry(group_id=g.id, subject_id=subjects[title].id, teacher_id=teachers[tkey].id,
                                           auditorium_id=room.id, class_type_id=(ct_practice.id if ct_practice else None),
                                           created_by=users['admin'].id, day_of_week=day, lesson_number=num,
                                           start_time=_t(ltg[num].start_time) if num in ltg else None,
                                           end_time=_t(ltg[num].end_time) if num in ltg else None,
                                           week_type='both', is_recurring=True, semester=sem_ru, academic_year=acad_dash)
                        db.session.add(e); entries.append(e)
                        placed = True
                        break
                    if placed:
                        break
    db.session.flush()

    # ── Нагрузка и учебные планы ──
    plans = {}
    for spec, (sname, prefix, fk) in SPECIALTIES.items():
        if spec in PLAN_OF:
            continue
        courses = sorted(c for s, c in COURSE_SUBJECTS if s == spec)
        for course in courses:
            enrolled = Y - course + 1
            p = AcademicPlan(name=f'Учебный план {prefix}, набор {enrolled}', specialty=sname, year=str(enrolled))
            db.session.add(p); db.session.flush(); plans[(spec, course)] = p
            total = 0
            for c in range(1, 4 if spec == 'isp' else 3):
                rows = COURSE_SUBJECTS.get((spec, c), [])
                for title, ppw, tkey, exam in rows:
                    for half in (1, 2):
                        h = ppw * 2 * (17 if half == 1 else 21)
                        total += h
                        db.session.add(PlanSubject(plan_id=p.id, subject_id=subjects[title].id,
                                                   class_type_id=ct_theory.id if ct_theory else None,
                                                   semester=str((c - 1) * 2 + half), hours=h,
                                                   exam_type=exam if half == 2 or exam == 'Экзамен' else 'Зачёт с оценкой',
                                                   teacher_id=teachers[tkey].id))
            p.total_hours = total
    # 3.7.42: для страницы «Вычитка часов» — несколько дисциплин, где план не сходится с расписанием
    HOURS_SHIFT = {(('isp', 1), 'Физика'): 8, (('bu', 2), 'Налоги и налогообложение'): 12,
                   (('isp', 2), 'Компьютерные сети'): -6}
    NOT_PLACED = {('isp', 3): [(T('Индивидуальный проект'), 1, 'sokolova', 'Зачёт с оценкой')]}
    for gkey, extra in NOT_PLACED.items():
        for title, *_ in extra:
            if title not in subjects:
                subjects[title] = Subject(title=title); db.session.add(subjects[title])
    db.session.flush()
    for (spec, course), g in groups.items():
        fk = SPECIALTIES[spec][2]
        for title, ppw, tkey, exam in COURSE_SUBJECTS[(spec, course)] + NOT_PLACED.get((spec, course), []):
            for sem, weeks in (('Осень', 17), ('Весна', 21)):
                aud = ppw * 2 * weeks + HOURS_SHIFT.get(((spec, course), title), 0)
                db.session.add(Workload(
                    order_number=f'{Y}-НГ', academic_plan_id=plans[(PLAN_OF.get(spec, spec), course)].id, faculty_id=fac[fk].id,
                    subject_id=subjects[title].id, work_type='Аудиторная', department_id=teachers[tkey].department_id,
                    course=course, semester=sem, group_id=g.id, student_count=len(students[(spec, course)]),
                    weeks_count=weeks, class_type_id=ct_theory.id if ct_theory else None, auditory_hours=aud,
                    consultations_spo_hours=2, exam_hours=6 if exam == 'Экзамен' else 0,
                    total_hours=aud + 2 + (6 if exam == 'Экзамен' else 0), budget_hours=aud,
                    hours_per_week=ppw * 2, teacher_id=teachers[tkey].id, control_types=exam,
                    education_level='Бакалавриат' if IS_VUZ else 'СПО', study_form='Очная', created_by=users['metodist'].id))
    db.session.flush()

    # ── КТП и журнал ──
    sem_list = [('autumn', 'Осень')] + ([('spring', 'Весна')] if sem_code == 'spring' else [])
    end_journal = today - timedelta(days=1)
    status_for = {}         # особые статусы КТП для показа согласования
    status_for[(('isp', 3), T('Стандартизация, сертификация и техническое документирование'))] = 'review'
    status_for[(('isp', 1), 'Физика')] = 'returned'
    status_for[(('bu', 1), 'Информатика')] = 'draft'
    no_ktp = {(('isp', 2), T('Физическая культура')), (('bu', 2), 'Статистика')}
    lesson_rows = mark_rows = att_rows = 0
    for (gkey, g) in groups.items():
        st = [s for s in students[gkey] if s.status == 'active' or s.id == expelled.id]
        for title, ppw, tkey, exam in COURSE_SUBJECTS[gkey]:
            subj, teacher = subjects[title], teachers[tkey]
            ents = [{'lesson_date': e.lesson_date, 'is_recurring': e.is_recurring, 'day_of_week': e.day_of_week,
                     'lesson_number': e.lesson_number, 'week_type': e.week_type}
                    for e in entries if e.group_id == g.id and e.subject_id == subj.id]
            for code, ru in sem_list:
                d_from, d_to = K.plan_period(code, year_label)
                slots = K.timetable_slots(ents, holidays, d_from, d_to)
                items_src = _plan_items(title, ppw, max(1, len(slots) // max(1, ppw)))
                plan = None
                item_objs = []
                if (gkey, title) not in no_ktp:
                    stt = status_for.get((gkey, title), 'approved') if code == sem_code else 'approved'
                    plan = ThematicPlan(group_id=g.id, subject_id=subj.id, teacher_id=teacher.id, semester=code,
                                        academic_year=year_label, status=stt,
                                        created_by=users.get('prepod').id if tkey == 'orlov' else None,
                                        submitted_at=now - timedelta(days=40) if stt != 'draft' else None,
                                        approved_by=users['metodist'].id if stt == 'approved' else None,
                                        approved_at=now - timedelta(days=35) if stt == 'approved' else None,
                                        review_comment=('Добавьте лабораторные работы во второй раздел и укажите '
                                                        'домашние задания.' if stt == 'returned' else None))
                    db.session.add(plan); db.session.flush()
                    dates, _missing = K.assign_dates(items_src, slots)
                    for pos, (it, dt) in enumerate(zip(items_src, dates)):
                        o = ThematicPlanItem(plan_id=plan.id, position=pos, kind=it['kind'], title=it['title'],
                                             hours=it['hours'] or None, lesson_type=it['lesson_type'],
                                             homework=it['homework'] or None, planned_date=dt)
                        db.session.add(o); item_objs.append((it, o))
                    db.session.flush()
                # Проведённые занятия: темы по порядку КТП
                queue = []
                for it, o in item_objs:
                    if it['kind'] == 'topic' and it['lesson_type'] != 'Самостоятельная работа':
                        queue += [(it, o)] * max(1, (it['hours'] + 1) // 2)
                fallback = [t for _, ts in (TOPICS.get(title) or []) for t in ts] or ['Занятие']
                for idx, (d, num) in enumerate(s for s in slots if s[0] <= end_journal):
                    it, o = queue[idx] if idx < len(queue) else ({'title': fallback[idx % len(fallback)],
                                                                   'lesson_type': '', 'homework': ''}, None)
                    control = it.get('lesson_type') in K.CONTROL_TYPES
                    db.session.add(LessonRecord(subject_id=subj.id, teacher_id=teacher.id, group_id=g.id,
                                                lesson_date=d, lesson_number=num, topic=it['title'],
                                                homework=it.get('homework') or None, is_control=control,
                                                ktp_item_id=o.id if o is not None else None))
                    lesson_rows += 1
                    for s in st:
                        if s.id == expelled.id and d > today - timedelta(days=21):
                            db.session.add(Attendance(student_id=s.id, subject_id=subj.id, teacher_id=teacher.id,
                                                      group_id=g.id, lesson_date=d, lesson_number=num,
                                                      status='absent'))
                            att_rows += 1
                            continue                                    # последние недели не ходит
                        mean, absence = profile[s.id]
                        r = _rng('lesson', g.name, title, d.isoformat(), num, s.full_name)
                        x = r.random()
                        if s.id == expelled.id:
                            absence = 0.5
                        if x < absence:
                            att = 'excused' if r.random() < 0.25 else 'absent'
                            db.session.add(Attendance(student_id=s.id, subject_id=subj.id, teacher_id=teacher.id,
                                                      group_id=g.id, lesson_date=d, lesson_number=num, status=att,
                                                      marked_by=users['prepod'].id if tkey == 'orlov' else None))
                            att_rows += 1
                            continue
                        if x < absence + 0.02:
                            db.session.add(Attendance(student_id=s.id, subject_id=subj.id, teacher_id=teacher.id,
                                                      group_id=g.id, lesson_date=d, lesson_number=num, status='late'))
                            att_rows += 1
                        if title == 'Физическая культура' and not control:
                            continue
                        if control or r.random() < 0.3:
                            v = max(2, min(5, round(r.gauss(mean, 0.7))))
                            db.session.add(JournalMark(student_id=s.id, group_id=g.id, subject_id=subj.id,
                                                       teacher_id=teacher.id, lesson_date=d, lesson_number=num,
                                                       value=str(v)))
                            mark_rows += 1
        db.session.flush()

    # ── Ведомости ──
    prev_year = f'{Y - 1}-{Y}'
    sheets = 0
    def grade_for(s, exam, key):
        mean, _ = profile[s.id]
        r = _rng('grade', s.full_name, key)
        if exam == 'Зачёт':
            return 'зач' if r.random() < (0.97 if mean >= 3.3 else 0.75) else 'незач'
        return str(max(2, min(5, round(r.gauss(mean, 0.6)))))
    for (spec, course), g in groups.items():
        if course == 1:
            continue
        for title, ppw, tkey, exam in COURSE_SUBJECTS[(spec, course - 1)][:5]:
            gs = GradeSheet(name=f'{title} — {g.name}', group_id=g.id, subject_id=subjects[title].id,
                            teacher_id=teachers[tkey].id, semester='Весна', academic_year=prev_year,
                            exam_type=exam, status='signed', created_at=datetime(Y, 6, 10, tzinfo=timezone.utc))
            db.session.add(gs); db.session.flush(); sheets += 1
            for s in students[(spec, course)]:
                db.session.add(Grade(student_id=s.id, subject_id=subjects[title].id, teacher_id=teachers[tkey].id,
                                     group_id=g.id, grade_sheet_id=gs.id, grade=grade_for(s, exam, gs.name),
                                     grade_date=datetime(Y, 6, 20, tzinfo=timezone.utc), semester='Весна',
                                     academic_year=prev_year, exam_type=exam))
    # текущий семестр: на подписании и черновики
    for gkey, title, status in ([(('isp', 3), T('Стандартизация, сертификация и техническое документирование'), 'pending'),
                                (('bu', 2), 'Менеджмент', 'pending'),
                                (('isp', 2), T('Основы алгоритмизации и программирования'), 'draft'),
                                (('isp', 3), T('МДК.01.01 Разработка программных модулей'), 'draft')]
                               + ([(('isps', 2), 'Компьютерные сети', 'pending'),
                                   (('isps', 2), T('Основы алгоритмизации и программирования'), 'draft')] if ('isps', 2) in groups else [])):
        g = groups[gkey]
        row = next(r for r in COURSE_SUBJECTS[gkey] if r[0] == title)
        gs = GradeSheet(name=f'{title} — {g.name}', group_id=g.id, subject_id=subjects[title].id,
                        teacher_id=teachers[row[2]].id, semester=sem_ru, academic_year=acad_dash,
                        exam_type=row[3], status=status)
        db.session.add(gs); db.session.flush(); sheets += 1
        if status == 'pending':
            for s in students[gkey]:
                if s.status == 'active':
                    db.session.add(Grade(student_id=s.id, subject_id=subjects[title].id, teacher_id=teachers[row[2]].id,
                                         group_id=g.id, grade_sheet_id=gs.id, grade=grade_for(s, row[3], gs.name),
                                         grade_date=now - timedelta(days=2), semester=sem_ru,
                                         academic_year=acad_dash, exam_type=row[3]))

    # ── Приказы ──
    dean_user = users['zavotd']
    o1 = Order(order_number=f'{Y}-128-к', order_type='enrollment', title='О зачислении на 1 курс',
               content='Зачислить на 1 курс очной формы обучения на бюджетной основе.', date=date(Y, 8, 28),
               effective_date=date(Y, 9, 1), created_by=dean_user.id, status='signed')
    db.session.add(o1); db.session.flush()
    for key in (('isp', 1), ('bu', 1)):
        for s in students[key]:
            db.session.add(OrderStudent(order_id=o1.id, student_id=s.id, reason='Зачисление по итогам приёма',
                                        new_group_id=groups[key].id))
    leave = students[('isp', 2)][5]
    o2 = Order(order_number=f'{Y}-141-с', order_type='transfer', title='О предоставлении академического отпуска',
               content='Предоставить академический отпуск по заявлению студента.', date=date(Y, 9, 20),
               effective_date=date(Y, 9, 22), created_by=dean_user.id, status='signed')
    db.session.add(o2); db.session.flush()
    db.session.add(OrderStudent(order_id=o2.id, student_id=leave.id, reason='Академический отпуск по заявлению',
                                previous_group_id=groups[('isp', 2)].id))
    o3 = Order(order_number=f'{Y}-156-с', order_type='expulsion', title='Об отчислении',
               content='Отчислить по собственному желанию.', date=max(date(Y, 9, 2), today - timedelta(days=5)),
               created_by=dean_user.id, status='draft')
    db.session.add(o3); db.session.flush()
    db.session.add(OrderStudent(order_id=o3.id, student_id=expelled.id, reason='По собственному желанию',
                                previous_group_id=groups[('bu', 2)].id))

    if branch is not None and ('isps', 1) in groups:          # у филиала своя нумерация приказов
        o4 = Order(order_number=f'{Y}-128-к', order_type='enrollment', title='О зачислении на 1 курс (Северный филиал)',
                   content='Зачислить на 1 курс очной формы обучения на бюджетной основе.', date=date(Y, 8, 29),
                   effective_date=date(Y, 9, 1), created_by=users['zavotd_sev'].id, status='signed', branch_id=branch.id)
        db.session.add(o4); db.session.flush()
        for s in students[('isps', 1)]:
            db.session.add(OrderStudent(order_id=o4.id, student_id=s.id, reason='Зачисление по итогам приёма',
                                        new_group_id=groups[('isps', 1)].id))

    # ── Замены (3.2.99): на ближайшие учебные дни — одна замена Орловым и одна отменённая пара ──
    subs_made = 0
    db.session.commit()
    try:
        from models import Substitution
        days, d = [], today + timedelta(days=1)
        while len(days) < 2:
            if d.isoweekday() <= 5:
                days.append(d)
            d += timedelta(days=1)
        orlov = teachers['orlov'].id
        for i, d in enumerate(days):
            head_rooms = {r.id for r in rooms if getattr(r, 'branch_id', None) is None}
            todays = [e for e in entries if e.day_of_week == d.isoweekday() and e.auditorium_id in head_rooms]
            for e in todays:
                if e.teacher_id == orlov:
                    continue
                if i == 0:
                    same = {x.teacher_id for x in todays if x.lesson_number == e.lesson_number}
                    if orlov in same:
                        continue
                    db.session.add(Substitution(date=d, timetable_id=e.id, group_id=e.group_id, lesson_number=e.lesson_number,
                                                subject_id=e.subject_id, teacher_id=e.teacher_id, kind='replace',
                                                new_teacher_id=orlov, reason='Курсы повышения квалификации',
                                                created_by=users['admin'].id))
                else:
                    db.session.add(Substitution(date=d, timetable_id=e.id, group_id=e.group_id, lesson_number=e.lesson_number,
                                                subject_id=e.subject_id, teacher_id=e.teacher_id, kind='cancel',
                                                reason='Аудитория на ремонте', created_by=users['admin'].id))
                subs_made += 1
                break
        # 3.7.42: прошедшая отмена — в «Вычитке часов» не считается проведённой
        d = today - timedelta(days=7)
        while d.isoweekday() > 5:
            d -= timedelta(days=1)
        g_bu1 = groups.get(('bu', 1))
        past = [e for e in entries if g_bu1 is not None and e.group_id == g_bu1.id and e.day_of_week == d.isoweekday()]
        if past:
            e = past[0]
            db.session.add(Substitution(date=d, timetable_id=e.id, group_id=e.group_id, lesson_number=e.lesson_number,
                                        subject_id=e.subject_id, teacher_id=e.teacher_id, kind='cancel',
                                        reason='Преподаватель на больничном', created_by=users['admin'].id))
            subs_made += 1
        db.session.flush()
    except Exception:
        db.session.rollback()
        subs_made = 0

    # ── 3.7.34: сданные работы — у «Преподавателя» раздел «Работы» не пустой, у студента видно проверку ──
    hw_made = 0
    _sp = None
    try:
        import os
        import shutil
        from datetime import datetime as _dt, timezone as _tz
        from utils import homework_submit as HS
        HS._ready = False
        HS.ensure()
        _sp = db.session.begin_nested()
        shutil.rmtree(HS.folder(), ignore_errors=True)            # файлы прошлой демо-базы
        me_sid = next((sid for sid, uid in demo_students.items() if 'student' in users and uid == users['student'].id), None)
        me = db.session.get(Student, me_sid) if me_sid else None
        tid = users['prepod'].teacher_id if 'prepod' in users else None
        recs = (LessonRecord.query.filter(LessonRecord.teacher_id == tid, LessonRecord.homework.isnot(None), LessonRecord.homework != '',
                                          LessonRecord.lesson_date <= today, LessonRecord.lesson_date >= today - timedelta(days=21))
                .order_by(LessonRecord.lesson_date.desc()).all()) if tid else []
        own = [r for r in recs if me and r.group_id == me.group_id]
        recs = own or recs
        if recs:
            gid = recs[0].group_id
            recs = [r for r in recs if r.group_id == gid][:3]
            mates = Student.query.filter(Student.group_id == gid).order_by(Student.full_name).all()
            first = [me] if me and me.group_id == gid else []
            mates = first + [x for x in mates if not first or x.id != me.id]
            now = _dt.now(_tz.utc).replace(tzinfo=None)
            plan = [(0, 0, 'submitted', None, None, 'Сделал все задачи, в последней не уверен.'),
                    (0, 1, 'submitted', None, None, None), (0, 2, 'submitted', None, None, None),
                    (0, 3, 'submitted', None, None, 'Прикладываю отчёт и фото схемы.')]
            if len(recs) > 1:
                plan += [(1, 0, 'checked', '5', 'Хорошая работа, аккуратно оформлено.', None),
                         (1, 4, 'returned', None, 'Не хватает выводов — допишите и сдайте заново.', None)]
            for ri, si, status, mark, tcom, scom in plan:
                if ri >= len(recs) or si >= len(mates):
                    continue
                rec, stu = recs[ri], mates[si]
                d = os.path.join(HS.folder(), str(stu.id))
                os.makedirs(d, exist_ok=True)
                stored = f'demo{rec.id}_{stu.id}.txt'
                body = (f'Демонстрационная работа\n{stu.full_name}\nЗадание: {rec.homework}\n\n'
                        'В настоящей системе здесь будет файл студента: документ, таблица, фото или архив.\n')
                open(os.path.join(d, stored), 'w', encoding='utf-8').write(body)
                db.session.execute(db.text(
                    'INSERT INTO homework_submissions (lesson_record_id, student_id, file_name, stored_name, file_size, comment, status, mark, '
                    'teacher_comment, submitted_at, checked_at, checked_by) VALUES (:r, :s, :f, :n, :z, :c, :st, :m, :tc, :t, :ct, :cb)'),
                    {'r': rec.id, 's': stu.id, 'f': f'Работа_{stu.full_name.split()[0]}.txt', 'n': stored, 'z': len(body.encode()),
                     'c': scom, 'st': status, 'm': mark, 'tc': tcom, 't': now - timedelta(hours=3 + si * 5 + ri * 20),
                     'ct': now - timedelta(hours=2) if status != 'submitted' else None,
                     'cb': users['prepod'].id if status != 'submitted' else None})
                hw_made += 1
        _sp.commit()
    except Exception as _he:
        if _sp is not None and _sp.is_active:
            _sp.rollback()
        print(f'  работы студентов в демо не созданы: {_he}')
        hw_made = 0

    # ── 3.7.46: библиотека и литература РПД ──
    lib_books = lib_rpd = 0
    _sl = None
    try:
        _sl = db.session.begin_nested()
        lib_books, lib_rpd = _seed_library(today, acad_dash, teachers, students, users)
        _sl.commit()
    except Exception as _le:
        if _sl is not None and _sl.is_active:
            _sl.rollback()
        print(f'  библиотека в демо не создана: {_le}')

    # ── Уведомления ──
    for login, title, msg, typ, link in [
        ('metodist', 'КТП на проверке', f'Кравцов Д. О. отправил КТП «{T("Стандартизация, сертификация и техническое документирование")}» '
         'на проверку.', 'info', '/ktp/'),
        ('prepod', 'Ведомость подписана', 'Ведомость «Информатика» за прошлый год подписана.', 'success', '/teacher/gradesheets'),
        ('zavotd', 'Ведомости на подписание', 'Две ведомости ждут вашей подписи.', 'warning', '/dean/'),
        ('admin', 'Добро пожаловать в демо', 'Это демонстрационная версия: все данные вымышленные.', 'info', None),
    ] + ([
        ('student', 'Добро пожаловать в кабинет', 'Здесь ваше расписание, оценки и пропуски, задания и зачётка.', 'info', '/my/'),
    ] if 'student' in users else []) + ([
        ('roditel', 'Артём: новое за день', f'Оценки: {T("Математика")} — 5; Информатика — 4. Задания: {T("Математика")} (завтра).',
         'info', '/my/'),
    ] if 'roditel' in users else []) + ([
        ('zavotd_sev', 'Ведомость на подписание', 'Волкова И. А.: ведомость «Компьютерные сети» ждёт подписи.', 'warning', '/dean/'),
        ('admin', 'Северный филиал', 'В демо есть филиал: выберите его в шапке или войдите как '
         f'«{"Декан филиала" if IS_VUZ else "Зав. отделением филиала"}».',
         'info', '/admin/branches'),
    ] if branch is not None else []) + ([
        ('student_sev', 'Добро пожаловать в кабинет', 'Здесь ваше расписание, оценки и пропуски, задания и зачётка.', 'info', '/my/'),
    ] if 'student_sev' in users else []):
        db.session.add(Notification(user_id=users[login].id, title=title, message=msg, type=typ, link=link))

    db.session.commit()
    return {'групп': len(groups), 'студентов': sum(len(v) for v in students.values()), 'преподавателей': len(teachers),
            'пар в расписании': len(entries), 'занятий в журнале': lesson_rows, 'оценок': mark_rows,
            'отметок посещаемости': att_rows, 'ведомостей': sheets, 'замен': subs_made,
            'филиалов': 1 if branch is not None else 0, 'входов студентов': len(demo_students), 'работ студентов': hw_made,
            'книг в библиотеке': lib_books, 'РПД': lib_rpd}
