# ADR-0013: Freelancehunt на общем сборщике и реляционной базе; Store удалён

- **Status:** Accepted; завершает перевод площадок по [ADR-0011](0011-one-results-layout.md) и [ADR-0012](0012-relational-results.md)
- **Date:** 2026-12-07

## Context

Fiverr и Upwork уже работали на общем сборщике (`collection/collector.py`) и реляционной базе (`storage/records.py`, ADR-0012). Freelancehunt оставался на собственной технике времён браузера: снимок страницы из нескольких запросов (`shot`), `WatchStore`, супервизор, deploy, база `freelancehunt-v2.sqlite` с JSON-полями. Рядом жили общий `Store` с базой `marketplaces.sqlite`, общий CLI и `runner.py` для старого пути. 07.12.2026 Ars решил удалить все три базы и перевести площадки на одно устройство ([issue #123](https://github.com/bezvozni/fl-curiosity/issues/123)); он сказал «делай» и про Freelancehunt и попросил дождаться его перед перезапуском сборщиков.

## Decision

1. Freelancehunt — такая же площадка, как Fiverr и Upwork: `freelancehunt/collect.py` (Site), адаптер `fetch.py` (`get(url)`, `media(url)`), виды страниц в `kinds/` по общему `kind.Kind`, схема `db/schema.sql`, база `freelancehunt.sqlite` в корне earnings, файлы в `downloads/freelancehunt/`.
2. Один запрос — одна страница. Виды:
   - `feed` — лента проектов публичного API (`api.freelancehunt.com/v2/projects`). Она даёт проект с типами сайта: бюджет с валютой, навыки, теги, статус, заказчика и даты;
   - `project` — страница проекта: ставки, вложения, просмотры, статус;
   - `employer` и `freelancer` — профили;
   - `reviews` — страница отзывов профиля. Это JSON-эндпоинт, адаптер посылает XHR-заголовок;
   - `work` — работа портфолио.

   Отзывы больше не собираются внутри снимка профиля, а идут отдельными страницами.
3. Относительное время сайта («был 3 часа назад», «последний проект 3 месяца назад») не хранится: оно меняется при каждом чтении и создавало бы версию без изменения фактов. Число ставок не входит в версию проекта из ленты: его даёт `project_page`.
4. Удалены `store.py` (`Store`, `marketplaces.sqlite`), `runner.py`, `parallel.py`, `snapshots.py`, общий CLI старого пути и `monitored.py`. Из Freelancehunt удалены `internals/` (watch, supervise, deploy, pool, jobs, http, files), `legacy/`, `replay.py` и прежние API-парсеры. `run.py collect <площадка>` запускает сборщик площадки.
5. Не перенесено: скачивание видео YouTube из портфолио. Нужен прокси шлюза для yt-dlp ([требование 3](../gateway-contract.md)). URL видео сохраняется в `work_media`.

## Consequences

- **Плюсы:**
  - у трёх площадок один сборщик, одно устройство базы и одни образцы (`samples.py`);
  - образцы Freelancehunt — настоящие страницы сайта в общем формате;
  - удалены около 7 тысяч строк кода прежней техники.
- **Компромиссы:**
  - база Freelancehunt начинается с нуля, а `freelancehunt-v2.sqlite` больше не пишется;
  - профиль сохраняется без отзывов, пока не прочитана страница отзывов;
  - ставки, скрытые сайтом от гостей, не видны: `bids_count` их считает, а `bids_shown` нет.

## Verification

- `tests/freelancehunt/test_collect.py` — лента API, страница проекта со ставками и вложениями, профили с отзывами и работами, канонические URL очереди и правила обновления.
- `tests/core/test_entity_contract.py` — каждый вид Freelancehunt имеет настоящий образец и проходит общий контракт.
- `tests/core/test_entity_map.py` — карта `entity-map/freelancehunt.md` со списком таблиц из `schema.sql`.
