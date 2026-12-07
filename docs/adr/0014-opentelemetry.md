# ADR-0014: Телеметрия сборщиков на OpenTelemetry; самописная телеметрия удалена

- **Status:** Accepted
- **Date:** 2026-12-07

## Context

Сборщики слали события через `telemetry.py` поверх общего `web-monitors/kit/track.py`: снимок
всего накопленного состояния (`state_snapshot`) на каждое изменение счётчика, подробности только
для Upwork (`if project == "upwork"`), контекст на ContextVar, который не доходил до рабочих
потоков. С 11:10 07.12.2026 сборщики не слали в стек ничего. Проект телеметрии ведёт общий
стек (Alloy, Tempo, Loki, Prometheus, Grafana) и навык `telemetry`; Ars попросил перевести на
него сборщики Fiverr, Upwork и Freelancehunt ([issue #139](https://github.com/bezvozni/fl-curiosity/issues/139)).

## Decision

1. Отметки ставятся только API OpenTelemetry (`telemetry.py`). SDK, OTLP-экспорт и
   автоинструментация (`threading`, `urllib`, `logging`) включаются при запуске обёрткой
   `opentelemetry-instrument` с переменными `OTEL_*` (MONITORING.md). Сервис — по процессу на
   площадку: `parser-fiverr`, `parser-upwork`, `parser-freelancehunt`.
2. Трасса на страницу: `collect page` с шагами `take task`, `fetch page` (в ней POST шлюза с
   `traceparent`), `parse page`, `save records`. Исход — `parser.outcome`: `done`, `unchanged`
   (новое значение: сохранено без новой версии), `unavailable`, `retry`, `failed`. Ожидания —
   spans `wait gateway` и `wait queue`.
3. Метрики по таблице навыка: `parser.tasks`, `parser.task.duration`, `parser.records.saved`,
   `parser.queue.size`, `parser.waits`, `parser.wait.duration`.
4. Логи — стандартный `logging` (логгер `fl_curiosity`), только редкие события для человека.
5. Удалены `telemetry.observe` и всё вокруг него, `upwork/observations.py`, вызовы
   `telemetry.check/stage/http_request`. Два канала не держим.
6. Инструментация `sqlite3` не включается: span на каждый SQL-оператор и корневые трассы на
   каждый опрос очереди засоряют дерево; время записи видно в `save records`.

## Consequences

- **Плюсы:**
  - все три площадки видны одинаково; работа в потоках видна;
  - трасса идёт от сборщика через шлюз;
  - без стека или с `OTEL_SDK_DISABLED=true` сборщик работает так же.
- **Компромиссы:**
  - нужен venv с пакетами OpenTelemetry и запуск через `opentelemetry-instrument`;
  - панели Grafana, которые читали старые поля (`worker`, `event_name`, `step`, `values_*`),
    переводит проект телеметрии;
  - мониторы web-monitors, читавшие `track.py`, больше не получают событий сборщиков.

## Verification

- `tests/core/test_telemetry.py` — spans страницы и их вложенность, исходы, статус ERROR, метрики, gauge очереди.
- `tests/fiverr/test_collect.py` — сборщик работает без настроенного SDK (провайдер по умолчанию ничего не делает).
