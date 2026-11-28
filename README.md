# Афиша мастерской

Сервис записи на мастер-классы. Организатор публикует занятие с датой и количеством мест. Участник бронирует место, получает подтверждение в кабинете и может отменить запись. Любой зарегистрированный пользователь может организовать своё занятие.

[Десять лабораторных и вопросы для защиты](LABS.md) · [Результаты демонстрации](DEMO.md) · [Спецификация OpenAPI](openapi.json) · [План курса](https://github.com/lexforfree/web_prog/blob/main/lab_plan.md)

## Локальный запуск на Windows

Нужен Python 3.12. В корне проекта выполните в PowerShell

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe application.py
```

Откройте [афишу](http://127.0.0.1:8000). Первая база SQLite пуста. Создайте аккаунт, в кабинете откройте «Организовать занятие» и укажите будущую дату. Чтобы проверить последнее место, задайте вместимость 1 и откройте второй аккаунт в другом окне браузера. В локальном режиме без Redis уведомления ждут обработки в SQL.

## Полный стенд

```sh
docker compose up --build -d
docker compose ps
docker compose logs api worker
```

Афиша доступна на [локальном HTTPS-адресе](https://localhost:8443). Порт 8080 перенаправляет на 8443. Для стенда создаётся самоподписанный сертификат localhost. Для внешнего домена нужен сертификат этого домена и соответствующая настройка Nginx. PostgreSQL хранит пользователей, сессии, занятия и записи. Redis обслуживает кэш и очередь. Worker публикует подтверждение в кабинет участника. Обновить кабинет можно кнопкой под уведомлениями.

## Испытания

```powershell
.\.venv\Scripts\python.exe -m coverage run --source=application,database,domain,jobs -m pytest -q
.\.venv\Scripts\python.exe -m coverage report -m
.\.venv\Scripts\python.exe demo.py
.\.venv\Scripts\python.exe explain_demo.py
```

Тесты по умолчанию используют отдельный файл SQLite для каждого сценария и fakeredis. Скрипт демонстрации обращается к WSGI-приложению с HTTP-методами, заголовками и JSON. Он создаёт временную базу и показывает статусы и идентификаторы запросов. Для проверки с сетевыми PostgreSQL и Redis предусмотрен отдельный стенд

```sh
docker compose -p studio-check -f docker-compose.test.yml up --build --abort-on-container-exit --exit-code-from tests
docker compose -p studio-check -f docker-compose.test.yml down
```

## Устройство проекта

| Файл | Назначение |
|---|---|
| application.py | HTTP-маршруты Bottle, сборка приложения, обработка ошибок и CORS |
| domain.py | Правила записи, права организатора, сессии и кэш каталога |
| database.py | Соединения, транзакции, миграции и запросы каталога |
| 001_schema.sql, 002_indexes.sql | Таблицы, ограничения целостности, затем индексы |
| jobs.py | Повторная публикация заданий и идемпотентная доставка подтверждений |
| index.html, studio.js, studio.css | Афиша и личный кабинет |
| test_studio.py | Проверки HTTP, БД, кэша, очереди и параллельной записи |

## Конфигурация

| Переменная | Значение без настройки | Назначение |
|---|---|---|
| DATABASE_URL | sqlite:///workshops.db | Подключение приложения и worker к одной базе |
| REDIS_URL | Кэш отключён в API | В Docker установлен адрес внутреннего Redis. Worker требует Redis |
| CORS_ORIGINS | Пустой список | Разрешённые сторонние origin через запятую |
| LOG_LEVEL | INFO | Уровень журнала приложения |
| TEST_DATABASE_URL, TEST_REDIS_URL | SQLite и fakeredis | Для тестов используйте отдельные службы тестового стенда |
