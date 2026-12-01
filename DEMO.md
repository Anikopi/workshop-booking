# Демонстрация и результаты проверок

## Маршруты и уведомление

Вывод `python demo.py` для временной SQLite и fakeredis. Последнее поле каждой строки — идентификатор запроса. У каждого запуска свои значения.

```text
POST   /api/members                                            201  2142f5fc52df4fa0a00959e6258c7bad
POST   /api/sessions                                           201  ee05a09c0fa84a68a3158a1a73098bed
POST   /api/members                                            201  575f5401144d45bda84608d20e7c7c07
POST   /api/sessions                                           201  3ed201eded7e4f0cbafff5a6fe6c3288
POST   /api/members                                            201  62971ce464c443a88b63f7ea214de9b6
POST   /api/sessions                                           201  cbf81ddcb6d849e49391487c3eeb0d76
POST   /api/workshops                                          201  da5dc8b2a7f7494094341c57e4b90df8
GET    /api/workshops                                          200  ef423d0053374792a7b87289be7c9444
POST   /api/workshops/9575b768077c420ba42c7ce4b1f654ca/bookings 201  5428797e24b74260931ed980df976c7c
POST   /api/workshops/9575b768077c420ba42c7ce4b1f654ca/bookings 409  baebf22ea4a140cba59e2496002f5e28
DELETE /api/workshops/9575b768077c420ba42c7ce4b1f654ca         403  dad0617ef951471fa334e77690e9245d
GET    /api/me                                                 200  320f381a24e744aeaf8fe90d1fd472f7
Запись подтверждена · Линогравюра на бумаге
DELETE /api/workshops/9575b768077c420ba42c7ce4b1f654ca/bookings/me 204  8aa0e68bad884569843232259ec97e11
DELETE /api/workshops/9575b768077c420ba42c7ce4b1f654ca         204  1d13c06bc59541ffa4c4939527955721
```

## План запроса

Фактический вывод `python explain_demo.py` для 5000 занятий. После создания индекса SQLite выполняет диапазонный поиск и исключает временное дерево для сортировки.

```text
Without schedule index:
SCAN w
SEARCH m USING INDEX sqlite_autoindex_members_1 (id=?)
USE TEMP B-TREE FOR ORDER BY
With schedule index:
SEARCH w USING INDEX ix_workshops_start (starts_at>?)
SEARCH m USING INDEX sqlite_autoindex_members_1 (id=?)
```

## Проверки исходного стенда

Локальный прогон завершился результатом **24 passed**. Конкурентная проверка стартовала с двух потоков на барьере, один запрос получил 201, другой 409. После завершения в SQLite оставались одна бронь, одно событие и одно занятое место. Отдельные тесты проверяют последнюю заполненную страницу расписания, формат даты, выдачу иллюстрации и заголовки ответов 404 и 405.

| Модуль | Покрытие строк |
|---|---:|
| application.py | 92% |
| database.py | 98% |
| domain.py | 98% |
| jobs.py | 65% |
| **Всего** | **92%** |

Покрытие измерено для четырёх модулей приложения командой из README. Оба файла Docker Compose прошли `docker compose config --quiet`.

## Первый прогон полного стенда

В [прогоне GitHub Actions](https://github.com/Anikopi/workshop-booking/actions/runs/46281734915) те же 24 теста прошли с PostgreSQL и Redis. Покрытие на этом стенде составило 91%. Nginx вернул 308 на HTTP-запрос, а запрос к `/api/health` по HTTPS завершился успешно.

[Проверка в Chrome](checks/browser_smoke.py) создаёт аккаунт и занятие, бронирует последнее место, дожидается подтверждения от фонового обработчика, отменяет запись и выходит из кабинета. На ширине 320, 390, 768 и 1280 пикселей проверяются границы страницы и доступность обеих колонок.

## Два экземпляра API

На расширенном стенде прошли 28 тестов с PostgreSQL и Redis. Покрытие четырёх модулей составило 93%. Проверка отправила запросы на оба API через Nginx и дождалась двух доступных целей Prometheus. [Журнал выполнения](https://github.com/Anikopi/workshop-booking/actions/runs/46719224691) · [Пример трассировки](evidence/request-trace.txt) · [Замеры до и после индекса](evidence/query-plan.txt)
