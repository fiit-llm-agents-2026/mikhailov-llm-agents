# Сессия 8 — развёртывание агента

**Стек:** FastAPI, PostgreSQL, Docker Compose, aiogram
**Модель:** `MODEL_CHEAP` из `.env`
**Статус:** API запущен, проверка через Telegram ещё не выполнена

---

## Прогон 1 — запуск API

```bash
docker compose up -d --build api db
```

Образ собрался, API прошёл healthcheck: `/health` вернул
`{"status":"ok"}`. История диалогов и долговременная память перенесены
в отдельную PostgreSQL. Подготовлен Telegram-бот, который обращается к API.

Реальный запрос к модели завершился ошибкой соединения с `polza.ai`:
`SSL: UNEXPECTED_EOF_WHILE_READING`. Проверка с хоста также закончилась
сбросом соединения. [Trace ошибки](traces/session-08/trace-session-08-api-error.json).

---

## Прогон 2 — перезапуск

```bash
docker compose restart api
```

Все три checkpoint сохранились с прежними идентификаторами:
[до перезапуска](traces/session-08/postgres-before-restart.json),
[после перезапуска](traces/session-08/postgres-after-restart.json).
Пользовательский ввод сохранился, но успешный ответ модели после
перезапуска пока не проверен.
