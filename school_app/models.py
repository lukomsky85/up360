"""
🏫 Учебный План - Модели данных
✅ ИСПРАВЛЕНО: Все имена таблиц во множественном числе
✅ ИСПРАВЛЕНО: Все ForeignKey ссылаются на правильные таблицы
✅ ИСПРАВЛЕНО: Все back_populates соответствуют связям
✅ ИСПРАВЛЕНО: Timezone-aware datetime везде
✅ ИСПРАВЛЕНО: Конфликты отношений SystemSetting ↔ User
"""

import json
from datetime import datetime, timezone, timedelta

from werkzeug.security import generate_password_hash, check_password_hash

from extensions import db


# ============================================================================
# МОДЕЛЬ: Пользователь
# ============================================================================
class User(db.Model):
    """Модель Пользователь системы"""
    __tablename__ = 'users'
    
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(50), unique=True, nullable=False)
    email = db.Column(db.String(100), unique=True, nullable=True)
    # Werkzeug scrypt-хеши длиннее 128 символов; VARCHAR(128) усекает их в MySQL.
    password_hash = db.Column(db.String(256), nullable=False)
    role = db.Column(db.String(20), nullable=True)
    role_id = db.Column(db.Integer, db.ForeignKey('roles.id'), nullable=True)
    teacher_id = db.Column(db.Integer, db.ForeignKey('teachers.id'), nullable=True)
    
    # НОВОЕ ПОЛЕ: ФИО сотрудника (для не-преподавателей)
    full_name = db.Column(db.String(100), nullable=True)
    
    # НОВОЕ ПОЛЕ: Привязка пользователя к кафедре (для сотрудников)
    department_id = db.Column(db.Integer, db.ForeignKey('departments.id'), nullable=True)
    
    created_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    is_active = db.Column(db.Boolean, default=True)
    is_verified = db.Column(db.Boolean, default=True)
    email_confirmed_at = db.Column(db.DateTime(timezone=True), nullable=True)   # подтверждение email по ссылке
    must_change_password = db.Column(db.Boolean, nullable=False, default=False, server_default='0')  # 3.4.2: стартовый пароль
    last_login = db.Column(db.DateTime(timezone=True), nullable=True)
    registration_ip = db.Column(db.String(45), nullable=True)
    organization = db.Column(db.String(200), nullable=True)
    branch_id = db.Column(db.Integer, db.ForeignKey('branches.id', ondelete='SET NULL'), nullable=True)   # 3.7.16: сотрудник филиала
    
    # === СВЯЗИ ===
    role_obj = db.relationship('Role', back_populates='users', lazy=True)
    teacher = db.relationship('Teacher', back_populates='user_account', lazy=True, uselist=False)
    department = db.relationship('Department', backref='staff_members', lazy=True)
    
    notifications = db.relationship('Notification', back_populates='user', lazy=True, cascade='all, delete-orphan')
    logs = db.relationship('SystemLog', back_populates='user', lazy=True)
    
    # ✅ ИСПРАВЛЕНО: back_populates должен совпадать с именем в SystemSetting
    created_settings = db.relationship('SystemSetting', 
                                      foreign_keys='SystemSetting.created_by', 
                                      back_populates='creator', 
                                      lazy='dynamic')
    updated_settings = db.relationship('SystemSetting', 
                                      foreign_keys='SystemSetting.updated_by', 
                                      back_populates='updater', 
                                      lazy='dynamic')
    
    custom_permissions = db.relationship('UserPermission', back_populates='user', lazy=True)
    created_timetable_entries = db.relationship('TimetableEntry', back_populates='creator', lazy=True)
    created_orders = db.relationship('Order', back_populates='creator', lazy=True)
    created_workloads = db.relationship('Workload', back_populates='creator', lazy=True)
    
    # Обращения пользователя (Feedback)
    feedbacks = db.relationship('Feedback', back_populates='user', lazy='dynamic')
    
    # === СВОЙСТВА ===
    @property
    def role_name(self):
        """Безопасное получение имени роли"""
        try:
            if self.role_obj and self.role_obj.name:
                return self.role_obj.name
        except:
            pass
        if self.role:
            return self.role
        return 'teacher'
    
    @property
    def permissions(self):
        if self.role_obj:
            return [p.name for p in self.role_obj.permissions]
        return []
    
    def has_permission(self, permission_name):
        return permission_name in self.permissions
    
    def has_any_permission(self, permission_names):
        user_perms = self.permissions
        return any(perm in user_perms for perm in permission_names)
    
    def has_all_permissions(self, permission_names):
        user_perms = self.permissions
        return all(perm in user_perms for perm in permission_names)
    
    def get_permissions(self):
        """Получить все разрешения (роль + индивидуальные)"""
        permissions = set(self.permissions)
        for user_perm in self.custom_permissions:
            if user_perm.granted:
                permissions.add(user_perm.permission.name)
            else:
                permissions.discard(user_perm.permission.name)
        return permissions
    
    def set_password(self, password):
        """Установить хеш пароля"""
        self.password_hash = generate_password_hash(password)
    
    def check_password(self, password):
        """Проверить пароль"""
        return check_password_hash(self.password_hash, password)
    
    def __str__(self):
        return self.username
    
    def __repr__(self):
        return f'<User {self.username}>'


# ============================================================================
# МОДЕЛЬ: Преподаватель
# ============================================================================
class Teacher(db.Model):
    """Модель Преподаватель"""
    __tablename__ = 'teachers'
    
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(100), nullable=True)
    phone = db.Column(db.String(20), nullable=True)
    department_id = db.Column(db.Integer, db.ForeignKey('departments.id'), nullable=True)
    # 3.4.8: кадровые сведения, как в ММИС
    position = db.Column(db.String(150), nullable=True)          # должность
    degree = db.Column(db.String(100), nullable=True)            # учёная степень
    academic_title = db.Column(db.String(100), nullable=True)    # учёное звание
    rate = db.Column(db.Float, nullable=True)                    # ставка
    employment = db.Column(db.String(60), nullable=True)         # основное место / совместитель
    note = db.Column(db.Text, nullable=True)
    
    created_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    
    # === СВЯЗИ ===
    user_account = db.relationship('User', back_populates='teacher', lazy=True, uselist=False)
    curated_groups = db.relationship('StudentGroup', back_populates='curator', lazy=True)
    timetable_entries = db.relationship('TimetableEntry', back_populates='teacher', lazy=True)
    workloads = db.relationship('Workload', back_populates='teacher', lazy=True)
    given_grades = db.relationship('Grade', back_populates='teacher', lazy=True)
    grade_sheets = db.relationship('GradeSheet', back_populates='teacher', lazy=True)
    
    department = db.relationship('Department',
                                back_populates='teachers',
                                foreign_keys='Teacher.department_id',
                                lazy=True)
    
    dean_of_faculty = db.relationship('Faculty',
                                     back_populates='dean',
                                     foreign_keys='Faculty.dean_id',
                                     lazy=True,
                                     uselist=False)
    
    headed_departments = db.relationship('Department',
                                        back_populates='head',
                                        foreign_keys='Department.head_id',
                                        lazy=True,
                                        uselist=False)
    
    plan_assignments = db.relationship('PlanSubject', back_populates='teacher', lazy=True)
    
    def __str__(self):
        return self.name
    
    def __repr__(self):
        return f'<Teacher {self.id}: {self.name}>'
    
    @property
    def department_name(self):
        return self.department.full_name if self.department else '—'
    
    @property
    def is_department_head(self):
        return self.headed_departments is not None
    
    @property
    def headed_department_name(self):
        if self.headed_departments:
            return self.headed_departments.name
        return None
    
    @property
    def full_info(self):
        info = self.name
        if self.department:
            info += f" ({self.department_name})"
        if self.is_department_head:
            info += " ★"
        return info


# ============================================================================
# МОДЕЛЬ: Предмет
# ============================================================================
class Subject(db.Model):
    """Модель Предмет/Дисциплина"""
    __tablename__ = 'subjects'
    
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(100), nullable=False, unique=True)
    department_id = db.Column(db.Integer, db.ForeignKey('departments.id'), nullable=True)
    faculty_id = db.Column(db.Integer, db.ForeignKey('faculties.id'), nullable=True)
    
    # === СВЯЗИ ===
    department = db.relationship('Department', back_populates='subjects', lazy=True)
    faculty = db.relationship('Faculty', back_populates='subjects', lazy=True)
    workloads = db.relationship('Workload', back_populates='subject', lazy=True)
    timetable_entries = db.relationship('TimetableEntry', back_populates='subject', lazy=True)
    grades = db.relationship('Grade', back_populates='subject', lazy=True)
    grade_sheets = db.relationship('GradeSheet', back_populates='subject', lazy=True)
    plan_subjects = db.relationship('PlanSubject', back_populates='subject', lazy=True)
    
    def __str__(self):
        return self.title
    
    def __repr__(self):
        return f'<Subject {self.id}: {self.title}>'


# ============================================================================
# МОДЕЛЬ: Вид занятия
# ============================================================================
class ClassType(db.Model):
    """Модель Вид занятия (Лекция, Практика, Лабораторная)"""
    __tablename__ = 'class_types'
    
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(50), nullable=False, unique=True)
    code = db.Column(db.String(10), nullable=True)
    icon = db.Column(db.String(20), default='📚')
    
    # === СВЯЗИ ===
    timetable_entries = db.relationship('TimetableEntry', back_populates='class_type', lazy=True)
    workloads = db.relationship('Workload', back_populates='class_type', lazy=True)
    plan_subjects = db.relationship('PlanSubject', back_populates='class_type', lazy=True)
    
    def __str__(self):
        return self.name
    
    def __repr__(self):
        return f'<ClassType {self.id}: {self.name}>'


# ============================================================================
# МОДЕЛЬ: Учебная нагрузка
# ============================================================================
class Workload(db.Model):
    """Модель Учебная нагрузка преподавателя"""
    __tablename__ = 'workloads'
    
    id = db.Column(db.Integer, primary_key=True)
    
    # === Основная информация ===
    order_number = db.Column(db.String(20), nullable=True)
    academic_plan_id = db.Column(db.Integer, db.ForeignKey('academic_plans.id'), nullable=True)
    faculty_id = db.Column(db.Integer, db.ForeignKey('faculties.id'), nullable=True)
    block = db.Column(db.String(50), nullable=True)
    
    # === Дисциплина ===
    subject_id = db.Column(db.Integer, db.ForeignKey('subjects.id'), nullable=False)
    work_type = db.Column(db.String(100), nullable=True)
    department_id = db.Column(db.Integer, db.ForeignKey('departments.id'), nullable=True)
    
    # === Параметры курса ===
    course = db.Column(db.Integer, nullable=True)
    semester = db.Column(db.String(20), nullable=True)
    session_type = db.Column(db.String(20), nullable=True)
    group_id = db.Column(db.Integer, db.ForeignKey('student_groups.id'), nullable=True)
    student_count = db.Column(db.Integer, default=0)
    weeks_count = db.Column(db.Integer, default=16)
    
    # === Виды занятий и часы ===
    class_type_id = db.Column(db.Integer, db.ForeignKey('class_types.id'), nullable=True)
    
    # === Часы (все с default=0) ===
    hours_per_stream = db.Column(db.Integer, default=0)
    hours_per_group = db.Column(db.Integer, default=0)
    hours_per_student = db.Column(db.Integer, default=0)
    auditory_hours = db.Column(db.Integer, default=0)
    other_hours = db.Column(db.Integer, default=0)
    ksr_hours = db.Column(db.Integer, default=0)
    individual_hours = db.Column(db.Integer, default=0)
    control_works_hours = db.Column(db.Integer, default=0)
    rating_assessment_hours = db.Column(db.Integer, default=0)
    essays_hours = db.Column(db.Integer, default=0)
    rgr_hours = db.Column(db.Integer, default=0)
    control_works_parttime_hours = db.Column(db.Integer, default=0)
    consultations_spo_hours = db.Column(db.Integer, default=0)
    additional_hours = db.Column(db.Integer, default=0)
    actually_completed_hours = db.Column(db.Integer, default=0)
    budget_hours = db.Column(db.Integer, default=0)
    extra_budget_hours = db.Column(db.Integer, default=0)
    foreign_hours = db.Column(db.Integer, default=0)
    exam_hours = db.Column(db.Integer, default=0)
    self_study_hours = db.Column(db.Integer, default=0)
    electronic_hours = db.Column(db.Integer, default=0)
    
    # === Производные поля ===
    total_hours = db.Column(db.Integer, default=0)
    load_per_student = db.Column(db.Float, default=0)
    load_per_group = db.Column(db.Float, default=0)
    hours_per_week = db.Column(db.Float, default=0)
    extra_budget_share = db.Column(db.Float, default=0)
    foreign_share = db.Column(db.Float, default=0)
    zet = db.Column(db.Float, default=0)
    
    # === Преподаватель ===
    teacher_id = db.Column(db.Integer, db.ForeignKey('teachers.id'), nullable=False)
    
    # === Дополнительные параметры ===
    stream_number = db.Column(db.Integer, nullable=True)
    first_group_indicator = db.Column(db.Boolean, default=False)
    recommended_auditorium = db.Column(db.String(50), nullable=True)
    schedule_time = db.Column(db.String(50), nullable=True)
    control_types = db.Column(db.String(100), nullable=True)
    education_level = db.Column(db.String(50), nullable=True)
    study_form = db.Column(db.String(50), nullable=True)
    normalizing_coefficient = db.Column(db.Float, default=1.0)
    notes = db.Column(db.Text, nullable=True)
    exam_questions_count = db.Column(db.Integer, default=0)
    
    # === Мета-данные ===
    created_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))
    created_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    
    # === Связи ===
    academic_plan = db.relationship('AcademicPlan', back_populates='workloads', lazy=True)
    faculty = db.relationship('Faculty', back_populates='workloads_faculty', lazy=True)
    department = db.relationship('Department', back_populates='workloads', lazy=True)
    class_type = db.relationship('ClassType', back_populates='workloads', lazy=True)
    subject = db.relationship('Subject', back_populates='workloads', lazy=True)
    group = db.relationship('StudentGroup', back_populates='workloads', lazy=True)
    teacher = db.relationship('Teacher', back_populates='workloads', lazy=True)
    creator = db.relationship('User', back_populates='created_workloads', lazy=True)
    
    def calculate_loads(self):
        """Авто-расчёт производных полей нагрузки"""
        self.auditory_hours = self.auditory_hours or 0
        self.other_hours = self.other_hours or 0
        self.total_hours = self.auditory_hours + self.other_hours
        self.zet = round(self.total_hours / 36, 2) if self.total_hours else 0
        self.hours_per_week = round(self.total_hours / 16, 2) if self.total_hours else 0
        
        if self.student_count and self.student_count > 0:
            self.load_per_student = round(self.total_hours / self.student_count, 2)
        else:
            self.load_per_student = 0
        
        if self.group_id:
            self.load_per_group = self.total_hours
        else:
            self.load_per_group = 0


# ============================================================================
# МОДЕЛЬ: Учебный план
# ============================================================================
class AcademicPlan(db.Model):
    """Модель Учебный план"""
    __tablename__ = 'academic_plans'
    
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    specialty = db.Column(db.String(100), nullable=True)
    year = db.Column(db.String(10), nullable=False)
    total_hours = db.Column(db.Integer, default=0)
    created_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    # 3.4.7: учебный план из ММИС — титул и реквизиты
    code = db.Column(db.String(30), nullable=True)                # шифр направления, 26.05.05
    title = db.Column(db.String(300), nullable=True)              # титул плана полностью
    start_year = db.Column(db.Integer, nullable=True)             # год начала подготовки (набора)
    study_form = db.Column(db.String(40), nullable=True)          # очная / заочная / очно-заочная
    plan_type = db.Column(db.String(60), nullable=True)           # специалитет, бакалавриат, СПО…
    qualification = db.Column(db.String(200), nullable=True)
    faculty_id = db.Column(db.Integer, db.ForeignKey('faculties.id', ondelete='SET NULL'), nullable=True)
    terms_per_course = db.Column(db.Integer, nullable=True)
    approved = db.Column(db.String(120), nullable=True)           # «протокол № 5 от 30.06.2025»
    
    subjects = db.relationship('PlanSubject', back_populates='plan', lazy=True, cascade='all, delete-orphan')
    workloads = db.relationship('Workload', back_populates='academic_plan', lazy=True)


class PlanRow(db.Model):
    """3.4.7: строка учебного плана как в ММИС — дисциплина или практика с индексом и часами по семестрам.
    terms — JSON {"номер семестра": {"Лек": 20, "Пр": 20, "СР": 66, "Контроль": 0, "Итого": 108, "ЗЕТ": 3, "ctl": ["За"]}}"""
    __tablename__ = 'academic_plan_rows'

    id = db.Column(db.Integer, primary_key=True)
    plan_id = db.Column(db.Integer, db.ForeignKey('academic_plans.id', ondelete='CASCADE'), nullable=False, index=True)
    code = db.Column(db.String(40), nullable=True)                 # Б1.О.08
    title = db.Column(db.String(300), nullable=False)
    cycle_code = db.Column(db.String(40), nullable=True)           # Б1.О
    cycle_title = db.Column(db.String(300), nullable=True)
    department_id = db.Column(db.Integer, db.ForeignKey('departments.id', ondelete='SET NULL'), nullable=True)
    subject_id = db.Column(db.Integer, db.ForeignKey('subjects.id', ondelete='SET NULL'), nullable=True)
    zet = db.Column(db.Float, nullable=True)
    hours = db.Column(db.Float, nullable=True)
    elective = db.Column(db.Boolean, default=False)
    optional = db.Column(db.Boolean, default=False)                # факультатив
    kind = db.Column(db.Integer, nullable=True)                    # ТипОбъекта ММИС
    sort = db.Column(db.Integer, default=0)
    terms = db.Column(db.Text, nullable=True)

    plan = db.relationship('AcademicPlan', backref=db.backref('rows', lazy=True, cascade='all, delete-orphan',
                                                              passive_deletes=True))
    department = db.relationship('Department', lazy=True)
    subject = db.relationship('Subject', lazy=True)

    def terms_dict(self):
        import json
        try:
            return {int(k): v for k, v in json.loads(self.terms or '{}').items()}
        except Exception:
            return {}


class PlanSubject(db.Model):
    """Модель Предмет в учебном плане"""
    __tablename__ = 'plan_subjects'
    
    id = db.Column(db.Integer, primary_key=True)
    plan_id = db.Column(db.Integer, db.ForeignKey('academic_plans.id'), nullable=False)
    subject_id = db.Column(db.Integer, db.ForeignKey('subjects.id'), nullable=False)
    class_type_id = db.Column(db.Integer, db.ForeignKey('class_types.id'), nullable=True)
    semester = db.Column(db.String(20), nullable=False)
    hours = db.Column(db.Integer, nullable=False)
    exam_type = db.Column(db.String(20), nullable=True)
    teacher_id = db.Column(db.Integer, db.ForeignKey('teachers.id'), nullable=True)
    
    plan = db.relationship('AcademicPlan', back_populates='subjects', lazy=True)
    subject = db.relationship('Subject', back_populates='plan_subjects', lazy=True)
    class_type = db.relationship('ClassType', back_populates='plan_subjects', lazy=True)
    teacher = db.relationship('Teacher', back_populates='plan_assignments', lazy=True)


# ============================================================================
# МОДЕЛЬ: Студент и Группа
# ============================================================================
class Student(db.Model):
    """Модель Студент"""
    __tablename__ = 'students'
    
    id = db.Column(db.Integer, primary_key=True)
    full_name = db.Column(db.String(100), nullable=False)
    group_id = db.Column(db.Integer, db.ForeignKey('student_groups.id'), nullable=False)
    email = db.Column(db.String(100), nullable=True)
    phone = db.Column(db.String(20), nullable=True)
    enrollment_year = db.Column(db.String(4), nullable=False)
    status = db.Column(db.String(20), default='active')
    record_book = db.Column(db.String(30), nullable=True)                 # 3.4.3: № зачётной книжки
    
    # === СВЯЗИ ===
    group = db.relationship('StudentGroup', back_populates='students', lazy=True)
    grades = db.relationship('Grade', back_populates='student', lazy=True, cascade='all, delete-orphan')
    orders = db.relationship('Order', secondary='order_student',
                            back_populates='students', lazy=True,
                            overlaps='order_students_list,order_records')
    order_records = db.relationship('OrderStudent', back_populates='student',
                                   lazy=True, cascade='all, delete-orphan',
                                   overlaps='orders,students')


class StudentGroup(db.Model):
    """Модель Учебная группа"""
    __tablename__ = 'student_groups'
    
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(20), nullable=False)          # 3.7.16: уникальность — в пределах филиала (проверяет код)
    specialty = db.Column(db.String(100), nullable=True)
    year = db.Column(db.Integer, default=1)
    department = db.Column(db.String(100), nullable=True)
    curator_id = db.Column(db.Integer, db.ForeignKey('teachers.id'), nullable=True)
    faculty_id = db.Column(db.Integer, db.ForeignKey('faculties.id'), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    # 3.4.0: учебный год группы и архив (группы прошлых лет из переноса — история оценок остаётся при них)
    academic_year = db.Column(db.String(9), nullable=True)
    is_archived = db.Column(db.Boolean, nullable=False, default=False, server_default='0')

    @classmethod
    def active(cls):
        """Группы, которые показываем в списках и выборе: без архивных."""
        return cls.query.filter(db.or_(cls.is_archived == False, cls.is_archived.is_(None)))  # noqa: E712
    
    # === СВЯЗИ ===
    curator = db.relationship('Teacher', back_populates='curated_groups', lazy=True)
    timetable_entries = db.relationship('TimetableEntry', back_populates='group', lazy=True)
    students = db.relationship('Student', back_populates='group', lazy=True)
    grade_sheets = db.relationship('GradeSheet', back_populates='group', lazy=True)
    faculty = db.relationship('Faculty', back_populates='groups', lazy=True)
    grades = db.relationship('Grade', back_populates='group', lazy=True)
    workloads = db.relationship('Workload', back_populates='group', lazy=True)
    
    def __str__(self):
        return self.name
    
    def __repr__(self):
        return f'<StudentGroup {self.name}>'


# ============================================================================
# МОДЕЛЬ: Оценки и Ведомости
# ============================================================================
class Grade(db.Model):
    """Модель Оценка"""
    __tablename__ = 'grades'
    
    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey('students.id'), nullable=False)
    subject_id = db.Column(db.Integer, db.ForeignKey('subjects.id'), nullable=False)
    teacher_id = db.Column(db.Integer, db.ForeignKey('teachers.id'), nullable=False)
    group_id = db.Column(db.Integer, db.ForeignKey('student_groups.id'), nullable=False)
    grade_sheet_id = db.Column(db.Integer, db.ForeignKey('grade_sheets.id'), nullable=True)
    grade = db.Column(db.String(10), nullable=True)
    grade_date = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    semester = db.Column(db.String(20), nullable=False)
    academic_year = db.Column(db.String(9), nullable=False)
    exam_type = db.Column(db.String(20), nullable=True)
    course_topic = db.Column(db.Text, nullable=True)                 # 3.7.11: тема курсовой работы/проекта (ММИС)
    
    student = db.relationship('Student', back_populates='grades', lazy=True)
    subject = db.relationship('Subject', back_populates='grades', lazy=True)
    teacher = db.relationship('Teacher', back_populates='given_grades', lazy=True)
    group = db.relationship('StudentGroup', back_populates='grades', lazy=True)
    grade_sheet = db.relationship('GradeSheet', back_populates='grades_list', lazy=True)


class GradeSheet(db.Model):
    """Модель Ведомость"""
    __tablename__ = 'grade_sheets'
    
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    group_id = db.Column(db.Integer, db.ForeignKey('student_groups.id'), nullable=False)
    subject_id = db.Column(db.Integer, db.ForeignKey('subjects.id'), nullable=False)
    teacher_id = db.Column(db.Integer, db.ForeignKey('teachers.id'), nullable=False)
    semester = db.Column(db.String(20), nullable=False)
    academic_year = db.Column(db.String(9), nullable=False)
    exam_type = db.Column(db.String(20), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    status = db.Column(db.String(20), default='draft')
    # 3.4.3: реквизиты ведомости, как в ММИС
    course = db.Column(db.Integer, nullable=True)
    hours = db.Column(db.Float, nullable=True)
    zet = db.Column(db.Float, nullable=True)
    exam_date = db.Column(db.Date, nullable=True)
    closed_at = db.Column(db.DateTime(timezone=True), nullable=True)
    session = db.Column(db.Integer, nullable=True)                         # 3.7.11: сессия (ММИС)
    plan_row_id = db.Column(db.Integer, nullable=True)                     # 3.7.11: строка учебного плана
    
    group = db.relationship('StudentGroup', back_populates='grade_sheets', lazy=True)
    subject = db.relationship('Subject', back_populates='grade_sheets', lazy=True)
    teacher = db.relationship('Teacher', back_populates='grade_sheets', lazy=True)
    grades_list = db.relationship('Grade', back_populates='grade_sheet', lazy=True, cascade='all, delete-orphan')


# ============================================================================
# МОДЕЛЬ: Системные логи и настройки
# ============================================================================
class SystemLog(db.Model):
    """Журнал системных событий"""
    __tablename__ = 'system_logs'
    
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    action = db.Column(db.String(100), nullable=False)
    resource_type = db.Column(db.String(50), nullable=True)
    resource_id = db.Column(db.Integer, nullable=True)
    details = db.Column(db.Text, nullable=True)
    ip_address = db.Column(db.String(45), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    
    user = db.relationship('User', back_populates='logs', lazy=True)
    
    def __repr__(self):
        return f'<SystemLog #{self.id}: {self.action}>'
    
    @property
    def action_icon(self):
        return {
            'create_user': 'bi-person-plus',
            'edit_user': 'bi-person-gear',
            'delete_user': 'bi-person-dash',
            'login': 'bi-box-arrow-in-right',
            'logout': 'bi-box-arrow-right',
            'view_student': 'bi-eye',
            'view_teacher': 'bi-eye',
        }.get(self.action, 'bi-journal-text')
    
    @property
    def action_class(self):
        if 'create' in self.action:
            return 'bg-success'
        elif 'edit' in self.action:
            return 'bg-info'
        elif 'delete' in self.action:
            return 'bg-danger'
        else:
            return 'bg-secondary'


class SystemSetting(db.Model):
    """Модель Настройки системы"""
    __tablename__ = 'system_settings'
    
    id = db.Column(db.Integer, primary_key=True)
    key = db.Column(db.String(100), nullable=False, unique=True, index=True)
    value = db.Column(db.Text, nullable=True)  # ✅ Всегда строка в БД
    value_type = db.Column(db.String(20), default='string')  # ✅ 'string', 'int', 'bool', 'float'
    description = db.Column(db.String(200), nullable=True)
    category = db.Column(db.String(50), default='general', index=True)
    is_public = db.Column(db.Boolean, default=False)
    
    # ✅ DateTime с timezone=True для совместимости с datetime.now(timezone.utc)
    created_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), 
                          onupdate=lambda: datetime.now(timezone.utc))
    
    created_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    updated_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    
    # ✅ ИСПРАВЛЕНО: back_populates должен совпадать с именами в User модели
    creator = db.relationship('User', 
                             foreign_keys=[created_by], 
                             back_populates='created_settings',  # ✅ Должно совпадать с User.created_settings
                             lazy='joined')
    updater = db.relationship('User', 
                             foreign_keys=[updated_by], 
                             back_populates='updated_settings',  # ✅ Должно совпадать с User.updated_settings
                             lazy='joined')
    
    def get_typed_value(self):
        """Возвращает значение с правильным типом"""
        if self.value is None:
            return None
        try:
            if self.value_type == 'int':
                return int(self.value)
            elif self.value_type == 'bool':
                return str(self.value).lower() in ('true', '1', 'yes', 'on', 'да')
            elif self.value_type == 'float':
                return float(self.value)
            elif self.value_type == 'json':
                return json.loads(self.value) if self.value else {}
        except (ValueError, TypeError, json.JSONDecodeError):
            return self.value
        return self.value
    
    def set_typed_value(self, value):
        """Устанавливает значение с автоматическим определением типа"""
        if value is None:
            self.value = None
            self.value_type = 'string'
            return
        if isinstance(value, bool):
            self.value_type = 'bool'
            self.value = str(value).lower()
        elif isinstance(value, int):
            self.value_type = 'int'
            self.value = str(value)
        elif isinstance(value, float):
            self.value_type = 'float'
            self.value = str(value)
        elif isinstance(value, (dict, list)):
            self.value_type = 'json'
            self.value = json.dumps(value, ensure_ascii=False)
        else:
            self.value_type = 'string'
            self.value = str(value)
    
    @classmethod
    def get(cls, key, default=None, typed=True):
        """Получение настройки по ключу"""
        try:
            setting = cls.query.filter_by(key=key).first()
            if setting:
                return setting.get_typed_value() if typed else setting.value
            return default
        except Exception as e:
            from flask import current_app
            current_app.logger.debug(f'Error getting setting {key}: {e}')
            return default
    
    @classmethod
    def set(cls, key, value, user_id=None, value_type=None, 
            description=None, category=None, commit=True):
        """Сохранение настройки"""
        try:
            setting = cls.query.filter_by(key=key).first()
            
            if not setting:
                setting = cls(key=key)
                if value_type:
                    setting.value_type = value_type
                if description:
                    setting.description = description
                if category:
                    setting.category = category
                if user_id:
                    setting.created_by = user_id
            
            if value_type:
                setting.value_type = value_type
            setting.set_typed_value(value)
            
            if user_id:
                setting.updated_by = user_id
            setting.updated_at = datetime.now(timezone.utc)
            
            db.session.add(setting)
            
            if commit:
                db.session.commit()
            
            return setting
            
        except Exception as e:
            db.session.rollback()
            from flask import current_app
            current_app.logger.error(f'Error saving setting {key}: {e}')
            return None
    
    @classmethod
    def get_dict(cls, keys=None, typed=True):
        """Получение нескольких настроек как словарь"""
        try:
            query = cls.query
            if keys:
                query = query.filter(cls.key.in_(keys))
            
            return {
                s.key: s.get_typed_value() if typed else s.value 
                for s in query.all()
            }
        except Exception:
            return {}
    
    def __repr__(self):
        return f'<SystemSetting {self.key}: {self.value}>'
    
    @property
    def category_icon(self):
        """Иконка Bootstrap Icons для категории"""
        return {
            'general': 'bi-gear',
            'email': 'bi-envelope',
            'academic': 'bi-mortarboard',
            'security': 'bi-shield-lock',
            'notification': 'bi-bell',
            'backup': 'bi-hdd',
            'appearance': 'bi-palette',
            'system': 'bi-sliders',
        }.get(self.category, 'bi-gear')
    
    @property
    def is_critical(self):
        """Проверка: является ли настройка критической"""
        return self.key in {'secret_key', 'database_uri', 'smtp_password'}


# ============================================================================
# МОДЕЛЬ: Система прав доступа (RBAC)
# ============================================================================
class Permission(db.Model):
    """Модель Разрешение"""
    __tablename__ = 'permissions'
    
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(50), nullable=False, unique=True)
    description = db.Column(db.String(200), nullable=True)
    category = db.Column(db.String(50), default='general')
    
    roles = db.relationship('Role', secondary='role_permissions', back_populates='permissions',
                            lazy=True, overlaps='role_permissions')
    
    def __repr__(self):
        return f'<Permission {self.name}>'


ROLE_DISPLAY_NAMES = {
    'admin':           'Администратор',
    'dean':            'Деканат',
    'department_head': 'Заведующий кафедрой',
    'dispatcher':      'Диспетчер',
    'methodist':       'Методист',
    'teacher':         'Преподаватель',
    'student':         'Студент',
    'parent':          'Родитель',
    'curator':         'Куратор',
}

class Role(db.Model):
    """Модель Роль"""
    __tablename__ = 'roles'
    
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(50), unique=True, nullable=False)
    description = db.Column(db.String(200), nullable=True)
    is_default = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    @property
    def display_name(self):
        try:
            from utils.terminology import role_label
            return role_label(self.name)
        except Exception:
            return ROLE_DISPLAY_NAMES.get(self.name, self.name)
    
    users = db.relationship('User', back_populates='role_obj', lazy=True)
    permissions = db.relationship('Permission', secondary='role_permissions', back_populates='roles',
                                  lazy=True, overlaps='role_permissions')
    
    def __str__(self):
        return self.name
    
    def __repr__(self):
        return f'<Role {self.name}>'


class RolePermission(db.Model):
    """Связь ролей и разрешений"""
    __tablename__ = 'role_permissions'
    
    id = db.Column(db.Integer, primary_key=True)
    role_id = db.Column(db.Integer, db.ForeignKey('roles.id'), nullable=False)
    permission_id = db.Column(db.Integer, db.ForeignKey('permissions.id'), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    
    role = db.relationship('Role', backref='role_permissions', lazy=True,
                           overlaps='permissions,roles')
    permission = db.relationship('Permission', backref='role_permissions', lazy=True,
                                 overlaps='permissions,roles')
    
    def __str__(self):
        return f'{self.role.name} - {self.permission.name}'


class UserPermission(db.Model):
    """Индивидуальные разрешения пользователя"""
    __tablename__ = 'user_permissions'
    
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    permission_id = db.Column(db.Integer, db.ForeignKey('permissions.id'), nullable=False)
    granted = db.Column(db.Boolean, default=True)
    
    user = db.relationship('User', back_populates='custom_permissions', lazy=True)
    permission = db.relationship('Permission', backref='user_permission_links', lazy=True)
    
    __table_args__ = (db.UniqueConstraint('user_id', 'permission_id', name='unique_user_permission'),)


# ============================================================================
# МОДЕЛЬ: Уведомления
# ============================================================================
class Notification(db.Model):
    """Модель Уведомление"""
    __tablename__ = 'notifications'
    
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    title = db.Column(db.String(100), nullable=False)
    message = db.Column(db.Text, nullable=False)
    type = db.Column(db.String(20), default='info')
    is_read = db.Column(db.Boolean, default=False)
    read_at = db.Column(db.DateTime(timezone=True), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    link = db.Column(db.String(500), nullable=True)
    
    user = db.relationship('User', back_populates='notifications', lazy=True)
    
    def mark_as_read(self):
        self.is_read = True
        self.read_at = datetime.now(timezone.utc)
        db.session.commit()
    
    def __str__(self):
        return self.title
    
    def __repr__(self):
        return f'<Notification {self.id}>'
    
    @property
    def type_class(self):
        return {
            'info': 'bg-info',
            'success': 'bg-success',
            'warning': 'bg-warning',
            'danger': 'bg-danger'
        }.get(self.type, 'bg-secondary')


# ============================================================================
# МОДЕЛЬ: Факультет и Кафедра
# ============================================================================
class Faculty(db.Model):
    """Модель Факультет"""
    __tablename__ = 'faculties'
    
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)         # 3.7.16: уникальность — в пределах филиала
    branch_id = db.Column(db.Integer, db.ForeignKey('branches.id', ondelete='SET NULL'), nullable=True, index=True)
    short_name = db.Column(db.String(20), nullable=True)
    description = db.Column(db.Text, nullable=True)
    dean_id = db.Column(db.Integer, db.ForeignKey('teachers.id'), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    
    dean = db.relationship('Teacher', foreign_keys=[dean_id], back_populates='dean_of_faculty', lazy=True)
    departments = db.relationship('Department', back_populates='faculty', lazy=True, cascade='all, delete-orphan')
    groups = db.relationship('StudentGroup', back_populates='faculty', lazy=True)
    subjects = db.relationship('Subject', back_populates='faculty', lazy=True)
    workloads_faculty = db.relationship('Workload', back_populates='faculty', lazy=True)
    branch = db.relationship('Branch', back_populates='faculties', lazy=True)
    
    @property
    def students_count(self):
        return db.session.query(db.func.count(Student.id)).join(StudentGroup).filter(
            StudentGroup.faculty_id == self.id
        ).scalar() or 0
    
    @property
    def teachers_count(self):
        return db.session.query(db.func.count(Teacher.id)).join(Department).filter(
            Department.faculty_id == self.id
        ).scalar() or 0
    
    def __str__(self):
        return self.name
    
    def __repr__(self):
        return f'<Faculty {self.id}: {self.name}>'


class Department(db.Model):
    """Модель Кафедра"""
    __tablename__ = 'departments'
    
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    short_name = db.Column(db.String(20), nullable=True)
    faculty_id = db.Column(db.Integer, db.ForeignKey('faculties.id'), nullable=True)
    head_id = db.Column(db.Integer, db.ForeignKey('teachers.id'), nullable=True)
    room = db.Column(db.String(20), nullable=True)
    phone = db.Column(db.String(20), nullable=True)
    email = db.Column(db.String(100), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    
    head = db.relationship('Teacher',
                          back_populates='headed_departments',
                          foreign_keys='Department.head_id',
                          lazy=True,
                          uselist=False)
    teachers = db.relationship('Teacher',
                              back_populates='department',
                              foreign_keys='Teacher.department_id',
                              lazy=True)
    faculty = db.relationship('Faculty',
                             back_populates='departments',
                             lazy=True)
    auditoriums = db.relationship('Auditorium',
                                 back_populates='department',
                                 lazy=True)
    subjects = db.relationship('Subject',
                              back_populates='department',
                              lazy=True)
    workloads = db.relationship('Workload',
                               back_populates='department',
                               lazy=True)
    
    def __str__(self):
        return self.name
    
    def __repr__(self):
        return f'<Department {self.id}: {self.name}>'
    
    @property
    def full_name(self):
        if self.faculty:
            return f"{self.faculty.short_name or self.faculty.name} • {self.short_name or self.name}"
        return self.name
    
    @property
    def head_teacher(self):
        return self.head
    
    @property
    def head_teacher_name(self):
        return self.head.name if self.head else '—'
    
    @property
    def teachers_count(self):
        return len(self.teachers) if self.teachers else 0


# ============================================================================
# МОДЕЛЬ: Приказы
# ============================================================================
class Order(db.Model):
    """Модель Приказ"""
    __tablename__ = 'orders'
    
    id = db.Column(db.Integer, primary_key=True)
    order_number = db.Column(db.String(50), nullable=False)  # 3.7.16: номера приказов у филиалов свои
    branch_id = db.Column(db.Integer, db.ForeignKey('branches.id', ondelete='SET NULL'), nullable=True, index=True)
    order_type = db.Column(db.String(20), nullable=False)
    title = db.Column(db.String(200), nullable=False)
    content = db.Column(db.Text, nullable=True)
    date = db.Column(db.Date, nullable=False, default=lambda: datetime.now(timezone.utc).date())
    effective_date = db.Column(db.Date, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    created_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    status = db.Column(db.String(20), default='draft')
    file_path = db.Column(db.String(300), nullable=True)
    
    creator = db.relationship('User', back_populates='created_orders', lazy=True)
    students = db.relationship('Student', secondary='order_student',
                              back_populates='orders', lazy=True,
                              overlaps='order_students_list,order_records')
    
    @property
    def type_label(self):
        labels = {
            'enrollment': '📝 О зачислении',
            'expulsion': '❌ Об отчислении',
            'transfer': '🔄 О переводе',
            'restoration': '✅ О восстановлении'
        }
        return labels.get(self.order_type, self.order_type)
    
    @property
    def status_label(self):
        labels = {
            'draft': '⏳ Черновик',
            'signed': '✓ Подписан',
            'archived': '📁 Архив'
        }
        return labels.get(self.status, self.status)
    
    def __str__(self):
        return f'Приказ {self.order_number} от {self.date}'
    
    def __repr__(self):
        return f'<Order {self.order_number}>'


class OrderStudent(db.Model):
    """Связь приказ-студент (многие-ко-многим)"""
    __tablename__ = 'order_student'
    
    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey('orders.id'), nullable=False)
    student_id = db.Column(db.Integer, db.ForeignKey('students.id'), nullable=False)
    reason = db.Column(db.String(200), nullable=True)
    previous_group_id = db.Column(db.Integer, db.ForeignKey('student_groups.id'), nullable=True)
    new_group_id = db.Column(db.Integer, db.ForeignKey('student_groups.id'), nullable=True)
    
    order = db.relationship('Order', backref='order_students_list', lazy=True,
                           overlaps='orders,students')
    student = db.relationship('Student', back_populates='order_records', lazy=True,
                             overlaps='orders,students')
    previous_group = db.relationship('StudentGroup', foreign_keys=[previous_group_id], lazy=True)
    new_group = db.relationship('StudentGroup', foreign_keys=[new_group_id], lazy=True)


# ============================================================================
# МОДЕЛЬ: Аудитория и Расписание
# ============================================================================
class Auditorium(db.Model):
    """Модель Аудитория"""
    __tablename__ = 'auditoriums'
    
    id = db.Column(db.Integer, primary_key=True)
    number = db.Column(db.String(20), nullable=False)        # 3.7.16: у филиалов свои аудитории с теми же номерами
    branch_id = db.Column(db.Integer, db.ForeignKey('branches.id', ondelete='SET NULL'), nullable=True, index=True)
    building = db.Column(db.String(50), nullable=True)
    capacity = db.Column(db.Integer, default=0)
    type = db.Column(db.String(50), nullable=True)
    department_id = db.Column(db.Integer, db.ForeignKey('departments.id'), nullable=True)
    has_projector = db.Column(db.Boolean, default=False)
    has_computers = db.Column(db.Boolean, default=False)
    notes = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    
    department = db.relationship('Department', back_populates='auditoriums', lazy=True)
    timetable_entries = db.relationship('TimetableEntry', back_populates='auditorium', lazy=True)
    branch = db.relationship('Branch', lazy=True)
    
    def __str__(self):
        if self.building:
            return f"Корпус {self.building}, ауд. {self.number}"
        return f"ауд. {self.number}"
    
    def __repr__(self):
        return f'<Auditorium {self.number}>'


class TimetableEntry(db.Model):
    """Модель Запись расписания"""
    __tablename__ = 'timetable_entries'
    
    id = db.Column(db.Integer, primary_key=True)
    
    # === Внешние ключи ===
    group_id = db.Column(db.Integer, db.ForeignKey('student_groups.id'), nullable=False)
    subject_id = db.Column(db.Integer, db.ForeignKey('subjects.id'), nullable=False)
    teacher_id = db.Column(db.Integer, db.ForeignKey('teachers.id'), nullable=False)
    auditorium_id = db.Column(db.Integer, db.ForeignKey('auditoriums.id'), nullable=True)
    class_type_id = db.Column(db.Integer, db.ForeignKey('class_types.id'), nullable=True)
    created_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    
    # === Время занятия ===
    lesson_date = db.Column(db.Date, nullable=True)
    day_of_week = db.Column(db.Integer, nullable=True)
    lesson_number = db.Column(db.Integer, nullable=True)
    start_time = db.Column(db.Time, nullable=True)
    end_time = db.Column(db.Time, nullable=True)
    week_type = db.Column(db.String(10), default='both')
    is_recurring = db.Column(db.Boolean, default=True)
    
    # === Мета-данные ===
    semester = db.Column(db.String(20), nullable=False, default='Осень')
    academic_year = db.Column(db.String(9), nullable=False, default='2023-2024')
    notes = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    
    # === Связи ===
    group = db.relationship('StudentGroup', back_populates='timetable_entries', lazy=True)
    subject = db.relationship('Subject', back_populates='timetable_entries', lazy=True)
    teacher = db.relationship('Teacher', back_populates='timetable_entries', lazy=True)
    auditorium = db.relationship('Auditorium', back_populates='timetable_entries', lazy=True)
    class_type = db.relationship('ClassType', back_populates='timetable_entries', lazy=True)
    creator = db.relationship('User', back_populates='created_timetable_entries', lazy=True)
    
    @property
    def is_one_time(self):
        return not self.is_recurring and self.lesson_date is not None
    
    @property
    def day_name(self):
        if self.lesson_date is not None and not self.is_recurring:
            return self.lesson_date.strftime('%d.%m')
        if self.day_of_week:
            days = {1: 'Пн', 2: 'Вт', 3: 'Ср', 4: 'Чт', 5: 'Пт', 6: 'Сб'}
            return days.get(self.day_of_week, 'Нд')
        return '—'
    
    @property
    def display_date(self):
        if self.lesson_date is not None and not self.is_recurring:
            return self.lesson_date.strftime('%d.%m.%Y')
        if self.day_of_week:
            days = {1: 'Пн', 2: 'Вт', 3: 'Ср', 4: 'Чт', 5: 'Пт', 6: 'Сб'}
            day = days.get(self.day_of_week, 'Нд')
            return f'{day} ({self.week_type_label})'
        return '—'
    
    @property
    def week_type_label(self):
        labels = {'both': 'Все', 'odd': 'Нечет', 'even': 'Чет'}
        return labels.get(self.week_type, 'Все')
    
    @property
    def time_display(self):
        if self.start_time and self.end_time:
            return f'{self.start_time.strftime("%H:%M")}-{self.end_time.strftime("%H:%M")}'
        if self.lesson_number:
            lesson_time = LessonTime.query.filter_by(lesson_number=self.lesson_number).first()
            if lesson_time:
                return lesson_time.time_range
        return '—'
    
    @property
    def short_info(self):
        return f'{self.display_date} {self.lesson_number or ""} пара: {self.subject.title}'
    
    @property
    def full_info(self):
        info = [
            f'📅 {self.display_date}',
            f'🔢 {self.lesson_number or "—"} пара',
            f'⏰ {self.time_display}',
            f'👥 {self.group.name}',
            f'📚 {self.subject.title}',
            f'👨‍🏫 {self.teacher.name}',
        ]
        if self.auditorium:
            info.append(f'🚪 ауд. {self.auditorium.number}')
        if self.class_type:
            info.append(f'{self.class_type.icon} {self.class_type.name}')
        if self.notes:
            info.append(f'📝 {self.notes}')
        return ' | '.join(info)
    
    def get_conflicts(self, exclude_id=None):
        conflicts = []
        if self.is_recurring:
            base_query = TimetableEntry.query.filter_by(
                day_of_week=self.day_of_week,
                lesson_number=self.lesson_number,
                week_type=self.week_type,
                is_recurring=True
            )
        else:
            base_query = TimetableEntry.query.filter_by(
                lesson_date=self.lesson_date,
                lesson_number=self.lesson_number,
                is_recurring=False
            )
        
        if exclude_id:
            base_query = base_query.filter(TimetableEntry.id != exclude_id)
        
        if base_query.filter_by(group_id=self.group_id).first():
            conflicts.append('группа')
        if base_query.filter_by(teacher_id=self.teacher_id).first():
            conflicts.append('преподаватель')
        if self.auditorium_id and base_query.filter_by(auditorium_id=self.auditorium_id).first():
            conflicts.append('аудитория')
        
        return conflicts
    
    def has_conflict(self, exclude_id=None):
        return len(self.get_conflicts(exclude_id)) > 0
    
    def __str__(self):
        return f'{self.display_date} {self.lesson_number} пара - {self.subject.title}'
    
    def __repr__(self):
        return f'<TimetableEntry #{self.id}: {self.display_date} {self.lesson_number}пара {self.group.name} {self.subject.title}>'


class LessonTime(db.Model):
    """Модель Время проведения пар"""
    __tablename__ = 'lesson_times'
    
    id = db.Column(db.Integer, primary_key=True)
    lesson_number = db.Column(db.Integer, nullable=False)    # 3.7.16: у филиала свои звонки
    branch_id = db.Column(db.Integer, db.ForeignKey('branches.id', ondelete='CASCADE'), nullable=True, index=True)
    start_time = db.Column(db.String(5), nullable=False)
    end_time = db.Column(db.String(5), nullable=False)
    is_active = db.Column(db.Boolean, default=True)
    break_duration = db.Column(db.Integer, default=10)
    
    def __str__(self):
        return f'{self.lesson_number} пара: {self.start_time}-{self.end_time}'
    
    @property
    def time_range(self):
        return f'{self.start_time}-{self.end_time}'


# ============================================================================
# МОДЕЛЬ: Активность пользователей
# ============================================================================
class UserActivity(db.Model):
    """Отслеживание активности пользователей (онлайн/офлайн)"""
    __tablename__ = 'user_activities'
    
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False, unique=True)
    last_seen = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    current_page = db.Column(db.String(200), nullable=True)
    is_typing = db.Column(db.Boolean, default=False)
    
    user = db.relationship('User', backref='activity', lazy=True)
    
    @classmethod
    def update_activity(cls, user_id, page_url=None):
        activity = cls.query.filter_by(user_id=user_id).first()
        if not activity:
            activity = cls(user_id=user_id)
            db.session.add(activity)
        activity.last_seen = datetime.now(timezone.utc)
        if page_url:
            activity.current_page = page_url
        db.session.commit()
        return activity
    
    @classmethod
    def get_online_users_by_role(cls, role_name, minutes_threshold=5):
        threshold = datetime.now(timezone.utc) - timedelta(minutes=minutes_threshold)
        return cls.query.join(User).filter(
            User.role == role_name,
            cls.last_seen >= threshold
        ).all()
    
    @property
    def is_online(self):
        threshold = datetime.now(timezone.utc) - timedelta(minutes=5)
        return self.last_seen >= threshold if self.last_seen else False


# ============================================================================
# МОДЕЛЬ: Обратная связь (Feedback)
# ============================================================================
class Feedback(db.Model):
    """Обращения пользователей: ошибки и пожелания"""
    __tablename__ = 'feedbacks'
    
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    
    TYPE_CHOICES = ['bug', 'feature', 'question', 'other']
    type = db.Column(db.String(20), nullable=False)
    
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text, nullable=False)
    
    page_url = db.Column(db.String(500), nullable=True)
    browser_info = db.Column(db.String(200), nullable=True)
    priority = db.Column(db.String(20), default='medium')
    
    STATUS_CHOICES = ['new', 'in_progress', 'resolved', 'rejected']
    status = db.Column(db.String(20), default='new')
    
    created_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))
    resolved_at = db.Column(db.DateTime(timezone=True), nullable=True)
    
    developer_response = db.Column(db.Text, nullable=True)

    # ── Синхронизация с License Server ───────────────────────────────────
    remote_id      = db.Column(db.String(100), nullable=True)
    synced_at      = db.Column(db.DateTime(timezone=True), nullable=True)
    last_synced_at = db.Column(db.DateTime(timezone=True), nullable=True)
    is_read        = db.Column(db.Boolean, default=False, nullable=False, server_default='0')

    # ✅ ОТНОШЕНИЕ
    user = db.relationship('User', back_populates='feedbacks', lazy=True)
    
    def __repr__(self):
        return f'<Feedback #{self.id}: {self.type} - {self.title}>'
    
    @property
    def priority_class(self):
        return {
            'low': 'bg-secondary',
            'medium': 'bg-info',
            'high': 'bg-warning text-dark',
            'critical': 'bg-danger'
        }.get(self.priority, 'bg-secondary')
    
    @property
    def status_class(self):
        return {
            'new': 'bg-primary',
            'in_progress': 'bg-warning text-dark',
            'resolved': 'bg-success',
            'rejected': 'bg-secondary'
        }.get(self.status, 'bg-secondary')

class FeedbackMessage(db.Model):
    """
    История переписки по обращению.
    Каждый ответ — отдельная запись.
    sender_type: 'user' | 'support' | 'system'
    """
    __tablename__ = 'feedback_messages'

    id          = db.Column(db.Integer, primary_key=True)
    feedback_id = db.Column(db.Integer, db.ForeignKey('feedbacks.id',
                            ondelete='CASCADE'), nullable=False)

    sender_type = db.Column(db.String(20), nullable=False, default='support')
    # 'user'    — сообщение от пользователя (уточнение)
    # 'support' — ответ от поддержки / License Server
    # 'system'  — системное уведомление (смена статуса и т.д.)

    # Кто отправил (для user/support — опционально)
    sender_name = db.Column(db.String(100), nullable=True)

    body        = db.Column(db.Text, nullable=False)
    body_hash   = db.Column(db.String(64), nullable=True, index=True)
    is_read     = db.Column(db.Boolean, default=False, nullable=False, server_default='0')
    read_at     = db.Column(db.DateTime(timezone=True), nullable=True)

    # ID сообщения на License Server (для синхронизации)
    remote_msg_id = db.Column(db.String(50), nullable=True)

    created_at  = db.Column(
        db.DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False
    )
    is_read     = db.Column(db.Boolean, default=False)

    # Отношение
    feedback    = db.relationship(
        'Feedback',
        backref=db.backref('messages', lazy='dynamic',
                           order_by='FeedbackMessage.created_at',
                           cascade='all, delete-orphan')
    )

    def __repr__(self):
        return f'<FeedbackMessage #{self.id} [{self.sender_type}] fb={self.feedback_id}>'

    def to_dict(self):
        return {
            'id':          self.id,
            'sender_type': self.sender_type,
            'sender_name': self.sender_name,
            'body':        self.body,
            'created_at':  self.created_at.isoformat() if self.created_at else None,
        }


# ============================================================================
# МОДЕЛЬ: Посещаемость
# ============================================================================

class Attendance(db.Model):
    """Запись посещаемости на конкретном занятии."""
    __tablename__ = 'attendances'

    id           = db.Column(db.Integer, primary_key=True)
    student_id   = db.Column(db.Integer, db.ForeignKey('students.id'),
                             nullable=False)
    timetable_id = db.Column(db.Integer, db.ForeignKey('timetable_entries.id'),
                             nullable=True)   # если занятие из расписания
    # Для ручного ввода без расписания
    subject_id   = db.Column(db.Integer, db.ForeignKey('subjects.id'),
                             nullable=True)
    teacher_id   = db.Column(db.Integer, db.ForeignKey('teachers.id'),
                             nullable=True)
    group_id     = db.Column(db.Integer, db.ForeignKey('student_groups.id'),
                             nullable=False)
    lesson_date  = db.Column(db.Date, nullable=False)
    lesson_number= db.Column(db.Integer, nullable=True)  # номер пары
    status       = db.Column(db.String(20), nullable=False, default='present')
    # present / absent / late / excused
    note         = db.Column(db.String(200), nullable=True)
    marked_by    = db.Column(db.Integer, db.ForeignKey('users.id'),
                             nullable=True)
    created_at   = db.Column(db.DateTime(timezone=True),
                             default=lambda: datetime.now(timezone.utc))
    updated_at   = db.Column(db.DateTime(timezone=True),
                             default=lambda: datetime.now(timezone.utc),
                             onupdate=lambda: datetime.now(timezone.utc))

    # === Связи ===
    student    = db.relationship('Student',        backref='attendances', lazy=True)
    timetable  = db.relationship('TimetableEntry', backref='attendances', lazy=True)
    subject    = db.relationship('Subject',        backref='attendances', lazy=True)
    teacher    = db.relationship('Teacher',        backref='attendances', lazy=True)
    group      = db.relationship('StudentGroup',   backref='attendances', lazy=True)
    marker     = db.relationship('User',           backref='marked_attendances',
                                 lazy=True, foreign_keys=[marked_by])

    __table_args__ = (
        db.UniqueConstraint('student_id', 'lesson_date', 'lesson_number',
                            'subject_id', name='uq_attendance'),
    )

    STATUS_LABELS = {
        'present': ('Присутствовал', 'success'),
        'absent':  ('Отсутствовал',  'danger'),
        'late':    ('Опоздал',       'warning'),
        'excused': ('Уважительная',  'info'),
    }

    @property
    def status_label(self):
        return self.STATUS_LABELS.get(self.status, (self.status, 'secondary'))[0]

    @property
    def status_color(self):
        return self.STATUS_LABELS.get(self.status, (self.status, 'secondary'))[1]

    def __repr__(self):
        return f'<Attendance {self.student_id} {self.lesson_date} {self.status}>'


class LessonRecord(db.Model):
    """Запись о проведённом уроке: тема и домашнее задание."""
    __tablename__ = 'lesson_records'

    id            = db.Column(db.Integer, primary_key=True)
    timetable_id  = db.Column(db.Integer, db.ForeignKey('timetable_entries.id'), nullable=True)
    subject_id    = db.Column(db.Integer, db.ForeignKey('subjects.id'), nullable=False)
    teacher_id    = db.Column(db.Integer, db.ForeignKey('teachers.id'), nullable=True)
    group_id      = db.Column(db.Integer, db.ForeignKey('student_groups.id'), nullable=False)
    lesson_date   = db.Column(db.Date, nullable=False)
    lesson_number = db.Column(db.Integer, nullable=True)
    topic         = db.Column(db.String(500), nullable=True)   # Тема урока
    homework      = db.Column(db.Text, nullable=True)          # Домашнее задание
    is_control    = db.Column(db.Boolean, nullable=False, default=False,
                              server_default='0')            # Контрольный урок (оценки весят ×2)
    ktp_item_id   = db.Column(db.Integer, nullable=True, index=True)  # строка КТП (thematic_plan_items.id)
    lesson_type   = db.Column(db.String(40), nullable=True)           # 3.7.53: вид занятия (из списка КТП)
    created_at    = db.Column(db.DateTime(timezone=True),
                              default=lambda: datetime.now(timezone.utc))
    updated_at    = db.Column(db.DateTime(timezone=True),
                              default=lambda: datetime.now(timezone.utc),
                              onupdate=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        db.UniqueConstraint('group_id', 'subject_id', 'lesson_date', 'lesson_number',
                            name='uq_lesson_record'),
    )

    def __repr__(self):
        return f'<LessonRecord {self.group_id}/{self.subject_id} {self.lesson_date}>'


class FeedbackAttachment(db.Model):
    """Файловое вложение к сообщению переписки по обращению."""
    __tablename__ = 'feedback_attachments'

    id          = db.Column(db.Integer, primary_key=True)
    feedback_id = db.Column(db.Integer, db.ForeignKey('feedbacks.id',
                            ondelete='CASCADE'), nullable=False)
    message_id  = db.Column(db.Integer, db.ForeignKey('feedback_messages.id',
                            ondelete='SET NULL'), nullable=True)
    filename    = db.Column(db.String(255), nullable=False)
    stored_name = db.Column(db.String(255), nullable=False)
    size_bytes  = db.Column(db.Integer, nullable=True)
    uploaded_by = db.Column(db.String(20), nullable=False, default='user')  # user/support
    created_at  = db.Column(
        db.DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False
    )

    feedback    = db.relationship('Feedback',
                                  backref=db.backref('attachments', lazy='dynamic',
                                                     cascade='all, delete-orphan'))
    message     = db.relationship('FeedbackMessage',
                                  backref=db.backref('attachments', lazy='dynamic'))

    @property
    def size_human(self):
        if not self.size_bytes:
            return ''
        if self.size_bytes < 1024:
            return f'{self.size_bytes} B'
        if self.size_bytes < 1024 * 1024:
            return f'{self.size_bytes // 1024} КБ'
        return f'{self.size_bytes / (1024*1024):.1f} МБ'


# ══════════════════════════════════════════════════════════════════════════════
# ПРАЗДНИКИ И СОБЫТИЯ
# ══════════════════════════════════════════════════════════════════════════════
class Holiday(db.Model):
    __tablename__ = 'holidays'

    TYPES = {
        'federal':  ('Государственный праздник', '#dc2626', '<i class="bi bi-flag-fill"></i>',   '★'),
        'vacation': ('Каникулы',                 '#d97706', '<i class="bi bi-sun-fill"></i>',     '☀'),
        'school':   ('Мероприятие',              '#2563eb', '<i class="bi bi-mortarboard-fill"></i>', '🎓'),
        'other':    ('Другое',                   '#6b7280', '<i class="bi bi-calendar-event"></i>', '●'),
    }

    id          = db.Column(db.Integer, primary_key=True)
    title       = db.Column(db.String(200), nullable=False)
    date_start  = db.Column(db.Date, nullable=False)
    date_end    = db.Column(db.Date, nullable=True)   # None = однодневное
    event_type  = db.Column(db.String(20), nullable=False, default='other')
    description = db.Column(db.Text, nullable=True)
    is_day_off  = db.Column(db.Boolean, default=False, nullable=False)
    created_at  = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    created_by  = db.Column(db.String(100), nullable=True)

    @property
    def color(self):
        return self.TYPES.get(self.event_type, self.TYPES['other'])[1]

    @property
    def icon(self):
        return self.TYPES.get(self.event_type, self.TYPES['other'])[2]

    @property
    def select_icon(self):
        return self.TYPES.get(self.event_type, self.TYPES['other'])[3]

    @property
    def type_label(self):
        return self.TYPES.get(self.event_type, self.TYPES['other'])[0]

    @property
    def date_end_actual(self):
        return self.date_end or self.date_start

    @property
    def duration_days(self):
        return (self.date_end_actual - self.date_start).days + 1

    def to_dict(self):
        return {
            'id':          self.id,
            'title':       self.title,
            'start':       self.date_start.isoformat(),
            'end':         (self.date_end + timedelta(days=1)).isoformat() if self.date_end else None,
            'color':       self.color,
            'type':        self.event_type,
            'is_day_off':  self.is_day_off,
            'description': self.description or '',
        }


class JournalMark(db.Model):
    """Текущая оценка в электронном журнале (одна на ученика за урок)."""
    __tablename__ = 'journal_marks'

    id            = db.Column(db.Integer, primary_key=True)
    student_id    = db.Column(db.Integer, db.ForeignKey('students.id', ondelete='CASCADE'),
                              nullable=False, index=True)
    group_id      = db.Column(db.Integer, db.ForeignKey('student_groups.id'), nullable=False)
    subject_id    = db.Column(db.Integer, db.ForeignKey('subjects.id'), nullable=False)
    teacher_id    = db.Column(db.Integer, db.ForeignKey('teachers.id'), nullable=True)
    lesson_date   = db.Column(db.Date, nullable=False)
    lesson_number = db.Column(db.Integer, nullable=False, default=0)
    value         = db.Column(db.String(5), nullable=False)
    comment       = db.Column(db.String(200), nullable=True)
    created_by    = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    created_at    = db.Column(db.DateTime(timezone=True),
                              default=lambda: datetime.now(timezone.utc))
    updated_at    = db.Column(db.DateTime(timezone=True),
                              default=lambda: datetime.now(timezone.utc),
                              onupdate=lambda: datetime.now(timezone.utc))

    student = db.relationship('Student')

    __table_args__ = (
        db.UniqueConstraint('student_id', 'group_id', 'subject_id', 'lesson_date', 'lesson_number',
                            name='uq_journal_mark_cell'),
        db.Index('ix_journal_marks_lesson', 'group_id', 'subject_id', 'lesson_date'),
    )

    def __repr__(self):
        return f'<JournalMark {self.student_id} {self.lesson_date} {self.value}>'

class ThematicPlan(db.Model):
    """КТП — календарно-тематический план дисциплины для группы на семестр."""
    __tablename__ = 'thematic_plans'

    id             = db.Column(db.Integer, primary_key=True)
    group_id       = db.Column(db.Integer, db.ForeignKey('student_groups.id'), nullable=False, index=True)
    subject_id     = db.Column(db.Integer, db.ForeignKey('subjects.id'), nullable=False)
    teacher_id     = db.Column(db.Integer, db.ForeignKey('teachers.id'), nullable=True, index=True)
    semester       = db.Column(db.String(10), nullable=False)          # autumn | spring
    academic_year  = db.Column(db.String(9), nullable=False)           # 2026/2027
    status         = db.Column(db.String(10), nullable=False, default='draft')
    review_comment = db.Column(db.Text, nullable=True)
    submitted_at   = db.Column(db.DateTime(timezone=True), nullable=True)
    approved_by    = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    approved_at    = db.Column(db.DateTime(timezone=True), nullable=True)
    created_by     = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    created_at     = db.Column(db.DateTime(timezone=True),
                               default=lambda: datetime.now(timezone.utc))
    updated_at     = db.Column(db.DateTime(timezone=True),
                               default=lambda: datetime.now(timezone.utc),
                               onupdate=lambda: datetime.now(timezone.utc))

    group   = db.relationship('StudentGroup')
    subject = db.relationship('Subject')
    teacher = db.relationship('Teacher')
    items   = db.relationship('ThematicPlanItem', backref='plan', lazy=True,
                              cascade='all, delete-orphan', order_by='ThematicPlanItem.position')

    __table_args__ = (
        db.UniqueConstraint('group_id', 'subject_id', 'semester', 'academic_year', name='uq_thematic_plan'),
    )

    def __repr__(self):
        return f'<ThematicPlan {self.group_id}/{self.subject_id} {self.semester} {self.academic_year}>'


class ThematicPlanItem(db.Model):
    """Строка КТП: раздел (заголовок) или тема занятия."""
    __tablename__ = 'thematic_plan_items'

    id           = db.Column(db.Integer, primary_key=True)
    plan_id      = db.Column(db.Integer, db.ForeignKey('thematic_plans.id', ondelete='CASCADE'),
                             nullable=False, index=True)
    position     = db.Column(db.Integer, nullable=False, default=0)
    kind         = db.Column(db.String(10), nullable=False, default='topic')   # section | topic
    title        = db.Column(db.String(500), nullable=False)
    hours        = db.Column(db.Integer, nullable=True)
    lesson_type  = db.Column(db.String(40), nullable=True)
    homework     = db.Column(db.Text, nullable=True)
    planned_date = db.Column(db.Date, nullable=True)

    def __repr__(self):
        return f'<ThematicPlanItem {self.plan_id}#{self.position} {self.title[:30]}>'


class MarkHistory(db.Model):
    """История изменений оценок, пропусков и оценок в ведомостях (3.2.98).
    Пишется автоматически при каждом изменении (utils/mark_history.py); имена — снимком на момент изменения."""
    __tablename__ = 'mark_history'

    id             = db.Column(db.Integer, primary_key=True)
    kind           = db.Column(db.String(10), nullable=False)          # mark | absence | grade | move
    student_id     = db.Column(db.Integer, nullable=True, index=True)
    student_name   = db.Column(db.String(200), nullable=True)
    group_id       = db.Column(db.Integer, nullable=True)
    subject_id     = db.Column(db.Integer, nullable=True)
    lesson_date    = db.Column(db.Date, nullable=True)
    lesson_number  = db.Column(db.Integer, nullable=True)
    grade_sheet_id = db.Column(db.Integer, nullable=True)
    old_value      = db.Column(db.String(40), nullable=True)
    new_value      = db.Column(db.String(40), nullable=True)
    user_id        = db.Column(db.Integer, nullable=True)
    user_name      = db.Column(db.String(200), nullable=True)
    ip_address     = db.Column(db.String(45), nullable=True)
    created_at     = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), index=True)

    __table_args__ = (db.Index('ix_mark_history_journal', 'group_id', 'subject_id'),)


class Substitution(db.Model):
    """Замена или отмена пары на конкретную дату (3.2.99)."""
    __tablename__ = 'substitutions'

    id              = db.Column(db.Integer, primary_key=True)
    date            = db.Column(db.Date, nullable=False, index=True)
    timetable_id    = db.Column(db.Integer, db.ForeignKey('timetable_entries.id', ondelete='SET NULL'), nullable=True)
    group_id        = db.Column(db.Integer, db.ForeignKey('student_groups.id'), nullable=False)
    lesson_number   = db.Column(db.Integer, nullable=False)
    subject_id      = db.Column(db.Integer, db.ForeignKey('subjects.id'), nullable=False)      # по расписанию
    teacher_id      = db.Column(db.Integer, db.ForeignKey('teachers.id'), nullable=True)       # по расписанию
    kind            = db.Column(db.String(10), nullable=False, default='replace')               # replace | cancel
    new_teacher_id  = db.Column(db.Integer, db.ForeignKey('teachers.id'), nullable=True)
    new_subject_id  = db.Column(db.Integer, db.ForeignKey('subjects.id'), nullable=True)       # своя дисциплина заменяющего
    new_auditorium_id = db.Column(db.Integer, db.ForeignKey('auditoriums.id'), nullable=True)
    reason          = db.Column(db.String(300), nullable=True)
    created_by      = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    created_at      = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    group       = db.relationship('StudentGroup', foreign_keys=[group_id], lazy='joined')
    subject     = db.relationship('Subject', foreign_keys=[subject_id], lazy='joined')
    new_subject = db.relationship('Subject', foreign_keys=[new_subject_id], lazy='joined')
    teacher     = db.relationship('Teacher', foreign_keys=[teacher_id], lazy='joined')
    new_teacher = db.relationship('Teacher', foreign_keys=[new_teacher_id], lazy='joined')
    new_auditorium = db.relationship('Auditorium', foreign_keys=[new_auditorium_id], lazy='joined')

    __table_args__ = (db.UniqueConstraint('group_id', 'date', 'lesson_number', name='uq_substitution_slot'),)

    @property
    def lesson_subject_id(self):
        return self.new_subject_id or self.subject_id



# ============================================================================
# 3.4.0: история движения студентов, пересдачи, соответствие записей при переносе
# ============================================================================
MOVEMENT_KINDS = {
    'enroll': 'Зачисление', 'next_course': 'Перевод на следующий курс', 'transfer': 'Перевод',
    'expel': 'Отчисление', 'academic_leave': 'Академический отпуск', 'restore': 'Восстановление',
    'graduate': 'Окончание обучения', 'other': 'Другое',
}


class StudentMovement(db.Model):
    """Событие в истории студента: зачисление, перевод, отпуск, отчисление, восстановление, выпуск."""
    __tablename__ = 'student_movements'

    id            = db.Column(db.Integer, primary_key=True)
    student_id    = db.Column(db.Integer, db.ForeignKey('students.id', ondelete='CASCADE'), nullable=False, index=True)
    kind          = db.Column(db.String(20), nullable=False, default='other')
    title         = db.Column(db.String(150), nullable=True)          # название вида как в исходной системе
    date          = db.Column(db.Date, nullable=True)
    date_to       = db.Column(db.Date, nullable=True)                 # окончание (академ. отпуск)
    from_group_id = db.Column(db.Integer, db.ForeignKey('student_groups.id', ondelete='SET NULL'), nullable=True)
    to_group_id   = db.Column(db.Integer, db.ForeignKey('student_groups.id', ondelete='SET NULL'), nullable=True)
    from_group_name = db.Column(db.String(60), nullable=True)
    to_group_name   = db.Column(db.String(60), nullable=True)
    status_before = db.Column(db.String(20), nullable=True)
    status_after  = db.Column(db.String(20), nullable=True)
    order_number  = db.Column(db.String(60), nullable=True)
    order_date    = db.Column(db.Date, nullable=True)
    note          = db.Column(db.String(300), nullable=True)
    created_at    = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    student    = db.relationship('Student', foreign_keys=[student_id], lazy=True)
    from_group = db.relationship('StudentGroup', foreign_keys=[from_group_id], lazy=True)
    to_group   = db.relationship('StudentGroup', foreign_keys=[to_group_id], lazy=True)

    @property
    def kind_label(self):
        return self.title or MOVEMENT_KINDS.get(self.kind, self.kind)


class GradeAttempt(db.Model):
    """Попытка сдачи: первая сдача и пересдачи. В Grade.grade — итоговая оценка."""
    __tablename__ = 'grade_attempts'

    id         = db.Column(db.Integer, primary_key=True)
    grade_id   = db.Column(db.Integer, db.ForeignKey('grades.id', ondelete='CASCADE'), nullable=False, index=True)
    attempt    = db.Column(db.Integer, nullable=False, default=1)      # 1 — сдача, 2.. — пересдачи
    value      = db.Column(db.String(10), nullable=True)
    date       = db.Column(db.Date, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    grade = db.relationship('Grade', backref=db.backref('attempts', lazy=True, cascade='all, delete-orphan',
                                                        order_by='GradeAttempt.attempt'))


class ImportMap(db.Model):
    """Соответствие «запись в исходной системе → запись у нас». Повторный перенос обновляет, а не дублирует."""
    __tablename__ = 'import_map'

    id         = db.Column(db.Integer, primary_key=True)
    source     = db.Column(db.String(20), nullable=False)              # 'mmis'
    kind       = db.Column(db.String(30), nullable=False)              # 'student', 'group', 'teacher', ...
    src_id     = db.Column(db.String(64), nullable=False)
    obj_id     = db.Column(db.Integer, nullable=False)
    updated_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    __table_args__ = (db.UniqueConstraint('source', 'kind', 'src_id', name='uq_import_map'),)


# ============================================================================
# 3.4.1: нагрузка в формате ММИС — строка = дисциплина × группа × вид занятий, по учебным годам
# ============================================================================
class LoadRow(db.Model):
    """Строка учебной нагрузки кафедры (как в ММИС «Нагрузка»)."""
    __tablename__ = 'load_rows'

    id            = db.Column(db.Integer, primary_key=True)
    academic_year = db.Column(db.String(9), nullable=False, index=True)          # 2026-2027
    department_id = db.Column(db.Integer, db.ForeignKey('departments.id', ondelete='SET NULL'), nullable=True, index=True)
    faculty_name  = db.Column(db.String(200), nullable=True)
    plan_name     = db.Column(db.String(250), nullable=True)
    specialty     = db.Column(db.String(250), nullable=True)
    block         = db.Column(db.String(60), nullable=True)
    subject_id    = db.Column(db.Integer, db.ForeignKey('subjects.id', ondelete='SET NULL'), nullable=True, index=True)
    subject_name  = db.Column(db.String(300), nullable=True)                     # как в источнике
    group_id      = db.Column(db.Integer, db.ForeignKey('student_groups.id', ondelete='SET NULL'), nullable=True, index=True)
    group_name    = db.Column(db.String(120), nullable=True)
    course        = db.Column(db.Integer, nullable=True)
    semester      = db.Column(db.Integer, nullable=True)
    session       = db.Column(db.Integer, nullable=True)
    students      = db.Column(db.Integer, nullable=True)
    budget        = db.Column(db.Float, nullable=True)
    extra_budget  = db.Column(db.Float, nullable=True)
    foreigners    = db.Column(db.Float, nullable=True)
    weeks         = db.Column(db.Integer, nullable=True)
    kind          = db.Column(db.String(20), nullable=True, index=True)          # Лек, Пр, Лаб, КР, КП, ВКР, Прак, ГЭК…
    hours         = db.Column(db.Float, nullable=False, default=0)
    hours_fact    = db.Column(db.Float, nullable=True)
    control       = db.Column(db.String(40), nullable=True)                      # вид контроля
    exam          = db.Column(db.Boolean, nullable=True)
    credit        = db.Column(db.Boolean, nullable=True)
    credit_graded = db.Column(db.Boolean, nullable=True)
    ksr           = db.Column(db.Float, nullable=True)
    control_works = db.Column(db.Float, nullable=True)
    essays        = db.Column(db.Integer, nullable=True)
    rgr           = db.Column(db.Integer, nullable=True)
    stream        = db.Column(db.Integer, nullable=True)
    subgroup      = db.Column(db.Integer, nullable=True)
    zet           = db.Column(db.Float, nullable=True)
    elective      = db.Column(db.Boolean, nullable=True)
    teacher_id    = db.Column(db.Integer, db.ForeignKey('teachers.id', ondelete='SET NULL'), nullable=True, index=True)
    teacher_name  = db.Column(db.String(200), nullable=True)                     # если преподаватель не назначен (вакансия)
    note          = db.Column(db.String(500), nullable=True)
    created_at    = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at    = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc),
                              onupdate=lambda: datetime.now(timezone.utc))

    subject    = db.relationship('Subject', lazy='joined')
    group      = db.relationship('StudentGroup', lazy='joined')
    teacher    = db.relationship('Teacher', lazy='joined')
    department = db.relationship('Department', lazy='joined')

    @property
    def title(self):
        return self.subject.title if self.subject else (self.subject_name or '—')

    @property
    def gname(self):
        return self.group.name if self.group else (self.group_name or '—')


# ============================================================================
# 3.6.0: РАБОЧИЕ ПРОГРАММЫ ДИСЦИПЛИН (РПД) — как в ММИС
# ============================================================================
class Rpd(db.Model):
    """Рабочая программа дисциплины или практики, привязанная к строке учебного плана.
    Тексты, содержание и списки хранятся JSON (см. utils/rpd.py):
      texts     {"goals": "...", "know": "...", ...}
      structure [{"name": "Раздел 1", "topics": [{"name": "Тема 1.1", "sem": 1, "h": {"Лек": 2, "Пр": 2}, "note": ""}]}]
      lit       {"main": [{"text": "...", "url": ""}], "extra": [...], "method": [...]}
      res       {"internet": [...], "software": [...], "infosys": [...], "rooms": [{"room": "502", "text": "..."}]}
      comps     [{"code": "ПК-1", "name": "...", "ind": [{"code": "ПК-1.1", "name": "..."}]}]
      related   {"prev": ["..."], "next": ["..."]}
      practice  {"type": "...", "report": "...", "method": "..."}"""
    __tablename__ = 'rpd'

    id = db.Column(db.Integer, primary_key=True)
    plan_row_id = db.Column(db.Integer, db.ForeignKey('academic_plan_rows.id', ondelete='SET NULL'), nullable=True, index=True)
    plan_id = db.Column(db.Integer, db.ForeignKey('academic_plans.id', ondelete='SET NULL'), nullable=True, index=True)
    department_id = db.Column(db.Integer, db.ForeignKey('departments.id', ondelete='SET NULL'), nullable=True, index=True)
    title = db.Column(db.String(300), nullable=False)
    code = db.Column(db.String(40), nullable=True)                     # индекс дисциплины в плане, Б1.О.08
    kind = db.Column(db.String(12), default='disc')                    # disc | practice | gia
    academic_year = db.Column(db.String(10), nullable=True, index=True)
    year_title = db.Column(db.Integer, nullable=True)                  # год на титуле
    status = db.Column(db.String(12), default='draft', index=True)     # см. utils/rpd.STATUS
    archived = db.Column(db.Boolean, default=False)                    # старая версия (в ММИС — скрыта)
    mmis_state = db.Column(db.Integer, nullable=True)
    authors = db.Column(db.Text, nullable=True)
    head_of_dep = db.Column(db.String(200), nullable=True)
    gos_name = db.Column(db.Text, nullable=True)
    texts = db.Column(db.Text, nullable=True)
    structure = db.Column(db.Text, nullable=True)
    lit = db.Column(db.Text, nullable=True)
    res = db.Column(db.Text, nullable=True)
    comps = db.Column(db.Text, nullable=True)
    related = db.Column(db.Text, nullable=True)
    practice = db.Column(db.Text, nullable=True)
    review_comment = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_by_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    checked_at = db.Column(db.DateTime(timezone=True), nullable=True)
    checked_by_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    approved_at = db.Column(db.DateTime(timezone=True), nullable=True)
    approved_by_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    published_at = db.Column(db.DateTime(timezone=True), nullable=True)

    plan_row = db.relationship('PlanRow', lazy=True)
    plan = db.relationship('AcademicPlan', lazy=True)
    department = db.relationship('Department', lazy=True)
    updated_by = db.relationship('User', foreign_keys=[updated_by_id], lazy=True)
    checked_by = db.relationship('User', foreign_keys=[checked_by_id], lazy=True)
    approved_by = db.relationship('User', foreign_keys=[approved_by_id], lazy=True)

    def j(self, field, default=None):
        try:
            v = json.loads(getattr(self, field) or 'null')
        except Exception:
            v = None
        return default if v is None else v

    def put(self, field, value):
        setattr(self, field, json.dumps(value, ensure_ascii=False))


class RpdLog(db.Model):
    """История РПД: смена состояния, правки, замечания."""
    __tablename__ = 'rpd_log'

    id = db.Column(db.Integer, primary_key=True)
    rpd_id = db.Column(db.Integer, db.ForeignKey('rpd.id', ondelete='CASCADE'), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    user_name = db.Column(db.String(200), nullable=True)
    action = db.Column(db.String(30), nullable=False)                  # edit | status | import | file
    status_from = db.Column(db.String(12), nullable=True)
    status_to = db.Column(db.String(12), nullable=True)
    comment = db.Column(db.Text, nullable=True)
    at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    rpd = db.relationship('Rpd', backref=db.backref('log', lazy=True, cascade='all, delete-orphan', passive_deletes=True,
                                                   order_by='RpdLog.at.desc()'))


class RpdFile(db.Model):
    """Файл, приложенный к РПД (хранится в instance/rpd_files/)."""
    __tablename__ = 'rpd_files'

    id = db.Column(db.Integer, primary_key=True)
    rpd_id = db.Column(db.Integer, db.ForeignKey('rpd.id', ondelete='CASCADE'), nullable=False, index=True)
    name = db.Column(db.String(255), nullable=False)
    stored = db.Column(db.String(80), nullable=False)
    size = db.Column(db.Integer, default=0)
    uploaded_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    uploaded_by_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)

    rpd = db.relationship('Rpd', backref=db.backref('files', lazy=True, cascade='all, delete-orphan', passive_deletes=True))


# ============================================================================
# 3.7.0: ШАБЛОН РАСПИСАНИЯ (неделя: дни × пары) и связь с занятиями по датам
# ============================================================================
class ScheduleSlot(db.Model):
    """Пара в шаблоне недели группы на семестр. week_type: both — каждую неделю, odd — числитель, even — знаменатель.
    stream — общий ключ пар потока (одна лекция для нескольких групп): такие пары не считаются конфликтом."""
    __tablename__ = 'schedule_slots'

    id = db.Column(db.Integer, primary_key=True)
    academic_year = db.Column(db.String(9), nullable=False, index=True)
    term = db.Column(db.String(10), nullable=False, index=True)              # autumn | spring
    group_id = db.Column(db.Integer, db.ForeignKey('student_groups.id', ondelete='CASCADE'), nullable=False, index=True)
    day = db.Column(db.Integer, nullable=False)                              # 1 = Пн … 6 = Сб
    pair = db.Column(db.Integer, nullable=False)
    week_type = db.Column(db.String(5), nullable=False, default='both')
    subgroup = db.Column(db.Integer, nullable=True)
    subject_id = db.Column(db.Integer, db.ForeignKey('subjects.id', ondelete='CASCADE'), nullable=False)
    kind = db.Column(db.String(10), nullable=True)                           # Лек, Пр, Лаб, Сем
    class_type_id = db.Column(db.Integer, db.ForeignKey('class_types.id', ondelete='SET NULL'), nullable=True)
    teacher_id = db.Column(db.Integer, db.ForeignKey('teachers.id', ondelete='SET NULL'), nullable=True, index=True)
    auditorium_id = db.Column(db.Integer, db.ForeignKey('auditoriums.id', ondelete='SET NULL'), nullable=True, index=True)
    stream = db.Column(db.String(40), nullable=True, index=True)
    note = db.Column(db.String(200), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    created_by = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)

    group = db.relationship('StudentGroup', lazy='joined')
    subject = db.relationship('Subject', lazy='joined')
    teacher = db.relationship('Teacher', lazy='joined')
    auditorium = db.relationship('Auditorium', lazy='joined')
    class_type = db.relationship('ClassType', lazy=True)


class ScheduleGen(db.Model):
    """Какие занятия по датам созданы из шаблона (их можно пересоздать, не трогая введённые вручную)."""
    __tablename__ = 'schedule_gen'

    entry_id = db.Column(db.Integer, db.ForeignKey('timetable_entries.id', ondelete='CASCADE'), primary_key=True)
    slot_id = db.Column(db.Integer, db.ForeignKey('schedule_slots.id', ondelete='SET NULL'), nullable=True, index=True)


# ============================================================================
# 3.7.16: ФИЛИАЛЫ — одна система, у филиала свои отделения, группы, аудитории, звонки, реквизиты
# Записи без филиала (branch_id = NULL) принадлежат головной организации.
# ============================================================================
class Branch(db.Model):
    """Филиал. Отделения (факультеты) филиала — Faculty.branch_id; через них — группы и студенты."""
    __tablename__ = 'branches'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)                      # краткое: «Филиал в г. Тобольске»
    full_name = db.Column(db.String(500), nullable=True)                  # полное, для шапок документов
    address = db.Column(db.String(300), nullable=True)
    head_name = db.Column(db.String(150), nullable=True)                  # руководитель
    head_position = db.Column(db.String(150), nullable=True)              # «Директор филиала»
    phone = db.Column(db.String(60), nullable=True)
    email = db.Column(db.String(120), nullable=True)
    kpp = db.Column(db.String(9), nullable=True)
    sort_order = db.Column(db.Integer, nullable=False, default=0)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    faculties = db.relationship('Faculty', back_populates='branch', lazy=True)

    def __str__(self):
        return self.name


class TeacherBranch(db.Model):
    """Преподаватель работает в филиале (кроме тех, где у него и так есть нагрузка, расписание или кафедра)."""
    __tablename__ = 'teacher_branches'

    id = db.Column(db.Integer, primary_key=True)
    teacher_id = db.Column(db.Integer, db.ForeignKey('teachers.id', ondelete='CASCADE'), nullable=False, index=True)
    branch_id = db.Column(db.Integer, db.ForeignKey('branches.id', ondelete='CASCADE'), nullable=False, index=True)

    teacher = db.relationship('Teacher', lazy=True)
    branch = db.relationship('Branch', lazy=True)

    __table_args__ = (db.UniqueConstraint('teacher_id', 'branch_id', name='uq_teacher_branch'),)
