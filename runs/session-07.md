# Сессия 7 — наблюдаемость агента

**Трассировка:** Langfuse callback для агента и extractor; `flush()` после хода
**Идентификатор:** `profitist` — GitHub-логин оператора
**Демонстрационный пользователь:** `profitist-demo-2e3dff0e`, отдельное пространство памяти
**Сессия Langfuse:** `profitist-demo-2e3dff0e:session-07`
**Промпт:** `food-agent-system`, метка `session-07`, версия 1
**Источник метрик:** API локального Langfuse

`trace_config` в `src/observability.py` передаёт user id, session id и теги
`food-agent`, `session-06`, `session-07`. CLI получает промпт с меткой `session-07`;
`memory_prompt` добавляет к нему профиль из Store. В генерациях сохранены
`promptName=food-agent-system` и `promptVersion=1`.

## Диалог с инструментами

Два хода выполнены на реальной модели. Первый запрос потребовал найти продукты
без глютена и лактозы, затем проверить гречку и молоко. Второй — проверить киноа
и сравнить её с гречкой по предыдущему ответу.

Фактические вызовы: `food_search`, `food_check` (buckwheat), `food_check` (milk),
`food_check` (quinoa). По данным каталога гречка и киноа подходят под оба фильтра;
молоко содержит лактозу. Вызовов записи памяти не было.

На первом ходу модель добавила замечание о пармезане, которое противоречит учебному
каталогу. Качество всех рекомендаций отдельно не оценивалось.

## Задержка и токены

На первом ходу два вызова узла `model` заняли 5,242 и 3,660 с — всего 8,902 с из
8,939 с всей trace. Всего за два хода: **5 729 токенов**. Наибольший отдельный
вызов — 1 662 токена, второй вызов второго хода.

| Ход и вызов | Задержка, с | Вход без кеша | Вход из кеша | Выход | Всего |
|---|---:|---:|---:|---:|---:|
| 1.1 | 5.235 | 941 | 0 | 130 | 1071 |
| 1.2 | 3.657 | 1198 | 0 | 267 | 1465 |
| 2.1 | 2.401 | 723 | 768 | 40 | 1531 |
| 2.2 | 2.483 | 148 | 1408 | 106 | 1662 |

`food_search` занял 0,002 с; два `food_check` первого хода округлены Langfuse до
0,000 с, проверка киноа — 0,002 с. Время родительских span не суммировалось с
дочерними. Для второго хода вход из кеша прибавлен к `usageDetails.input`;
итог сверен по `usageDetails.total`. Тарифы не настроены, поэтому `totalCost=0`
не трактуется как отсутствие стоимости.

## Проверка

`tests/test_observability.py` вызывает настоящий
`SummarizationMiddleware.before_model` с `FakeListChatModel`: проверяются сводка,
уменьшение истории и сохранение последних восьми сообщений с исходными id.
Отдельный тест проверяет группировку метаданных и разделение пользователей.

```bash
PYTHONPATH=src .venv/bin/python -m pytest tests -q
```

Результат: `7 passed, 5 warnings`. Ruff для изменённых Python-файлов:
`All checks passed!`. Предупреждения относятся к устаревшему импорту внутри trustcall
и сериализации контекста Pydantic.

## Langfuse traces

- Ход 1: [экспорт](traces/trace-session-07-turn-1.json),
  [Langfuse](http://localhost:3000/project/assistant/traces/65cfc95cf530b20b0e2789f8c1076ecf).
- Ход 2: [экспорт](traces/trace-session-07-turn-2.json),
  [Langfuse](http://localhost:3000/project/assistant/traces/47a14357df9b1969fece423b3050663e).
- [Полный протокол](traces/session-06-07-verification.json),
  [сценарий повторения](../scripts/run_sessions.py).

Повторный запуск создаёт новую версию промпта и сохраняет данные в отдельный
каталог `runs/traces/profitist-demo-<id>`:

```bash
PYTHONPATH=src .venv/bin/python scripts/run_sessions.py
```

Повторная выгрузка завершённых traces без вызовов модели:

```bash
PYTHONPATH=src .venv/bin/python scripts/run_sessions.py --refresh-traces
```

Тесты и реальные запуски завершились успешно. Ключи в экспортах скрыты.
