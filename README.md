# UP-360 / Учебный План 360°

Монорепозиторий образовательной платформы и сервера лицензирования. Подготовлен из серверного архива: исходный код сохранён, рабочие базы, секреты, резервные копии, пользовательские файлы и бинарные релизы исключены.

Текущая версия клиентского приложения в исходном архиве: **3.7.56**.

## Состав

| Каталог | Назначение |
|---|---|
| `school_app/` | Flask-приложение «Учебный План 360°»: учебные планы, нагрузка, расписание, журнал, ведомости, КТП, РПД, роли и филиалы |
| `license_server/` | Лицензии, регистрация и развёртывание инстансов, личный кабинет, обращения, обновления, бэкапы и метрики |
| `deploy/` | Примеры systemd, Prometheus и Alertmanager без рабочих секретов |
| `docs/` | Заметки по архитектуре, миграции и аудит подготовки |
| `scripts/` | Проверка репозитория перед коммитом |

Оба приложения используют Python, Flask и SQLAlchemy. По умолчанию работают с SQLite; предусмотрены MySQL/MariaDB и PostgreSQL. Для production используйте Gunicorn за Nginx и HTTPS.

## Быстрый запуск School App

Требуется Python 3.10 или новее.

```bash
cd school_app
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

В `.env` обязательно замените `SECRET_KEY` и `ADMIN_PASSWORD`, затем запустите:

```bash
python app.py
```

Приложение создаст новую базу и начальные данные. По умолчанию оно доступно на `http://127.0.0.1:5000`.

Для самостоятельной установки на Ubuntu/Debian предусмотрен установщик:

```bash
sudo bash school_app/install.sh --help
sudo bash school_app/install.sh --type spo --key YOUR_LICENSE_KEY
```

Параметры `--domain`, `--port`, `--no-nginx`, `--prefix` и `--service` позволяют адаптировать установку. Не передавайте SMTP-пароль аргументом командной строки: установщик принимает его через `UP360_SMTP_PASSWORD` или интерактивный ввод.

## Быстрый запуск License Server

```bash
cd license_server
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Замените все `CHANGE_ME`, проверьте пути `LS_BASE_DIR`, `APP_SOURCE_DIR` и `DEPLOY_ROOT`, затем выполните:

```bash
python app.py
```

Локальный адрес: `http://127.0.0.1:5001`. В примере фоновые планировщики отключены через `LS_ENABLE_SCHEDULERS=0`. В production включите их только после настройки каталогов, прав, Redis, резервного копирования и блокировки планировщика.

Redis используется Flask-Limiter. При временной недоступности предусмотрен внутрипроцессный fallback, но для нескольких workers нужен общий Redis.

## Проверки

Из корня репозитория:

```bash
python3 scripts/check_repository.py
python3 -m compileall -q school_app license_server
find school_app license_server -name '*.sh' -print0 | xargs -0 -n1 bash -n
```

Smoke-тесты приложений:

```bash
cd school_app && python3 -m unittest discover -s tests -v
cd ../license_server && python3 -m unittest discover -s tests -v
```

Те же проверки выполняются в GitHub Actions для push и pull request.

## Развёртывание

- `deploy/systemd/license-server.service` — обобщённый пример unit-файла. Проверьте пользователя, пути и права перед установкой.
- `deploy/prometheus/` — сбор метрик и базовые alert-правила.
- `deploy/alertmanager/alertmanager.yml` — шаблон; замените `CHANGE_ME` только в приватной серверной конфигурации.
- Реальные `.env`, TLS-ключи, конфигурации с паролями и каталоги инстансов держите вне Git.

Примеры не являются готовой безопасной установкой без проверки прав доступа, firewall, HTTPS, резервного копирования и политики хранения персональных данных.

## Релизы

Не храните архивы релизов в истории Git. Используйте GitHub Releases или защищённый сервер обновлений. `license_server/scripts/build_release.sh` содержит существующий сценарий сборки и Ed25519-подписи; перед использованием задайте его пути через переменные окружения и запускайте только на отдельном стенде.

`license_server/release.json` намеренно сброшен к версии `0.0.0`: исходный бинарный релиз не включён в репозиторий.

## Публикация на GitHub

```bash
git init
git add .
git status
python3 scripts/check_repository.py
git commit -m "Initial cleaned import"
git branch -M main
git remote add origin git@github.com:<YOUR_ACCOUNT>/<YOUR_REPOSITORY>.git
git push -u origin main
```

Сначала рекомендуется приватный репозиторий. Перед публичным открытием дополнительно проверьте права на сторонние шрифты, библиотеки, изображения и другие ресурсы в `static/`.

Файл лицензии намеренно не добавлен: без него исходный код не считается open source. Выберите лицензию осознанно или оставьте репозиторий закрытым.

Подробности очистки и замечания — в `docs/repository-audit.md`. Правила безопасности — в `SECURITY.md`.
