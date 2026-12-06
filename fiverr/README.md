# Fiverr

Одна база (Ars, 06.12.2026): `D:/coding-agents/earnings/fiverr-v7.sqlite` хранит и результаты, и очередь сборщика, и список скачанных медиа. Прежние `queue.sqlite`, база наблюдений v6 (`fiverr-catalogue.sqlite`, `fiverr.sqlite`), кампании, области категорий, ранги v6 и перенос архива в v7 удалены (issue #91); старые файлы на ПК код больше не читает.

## Карта файлов (ADR-0006: удобно править)

| Где | Что |
|---|---|
| `../runs/fiverr_collect.py` → `collect.py` | сборщик: очередь `queue` в v7, работники страниц и медиа, каждый со своим транспортом, разбор и сохранение через `kinds/`, отладочные файлы сбоев в `incidents/`, пульс `status.json` |
| `../runs/fiverr_discover.py` → `discover.py`, `sdk.py`, `discovery.py` | один вызов поиска гигов: JSON-запрос → JSON-результат, без базы |
| `kinds/<сущность>.py` | всё об одной сущности Fiverr: URL-признак её страницы, разбор, SQL сохранения в v7, к каким сущностям ведёт, полнота, discovery-вызов. Сущности: `directory` (справочник категорий → все категории с фильтрами), `listing` (выдачи и ранги по группам фильтров), `gig`, `seller`, `reviews` (все отзывы продавца по страницам), `portfolio`, `sitemap`. Таблицы и поля — в [карте сущностей Fiverr](../entity-map/fiverr.md) |
| `kinds/__init__.py`, `../kind.py` | реестр сущностей `ENTITIES` и общий контракт строки `Kind`; образцы страниц — `tests/fixtures/fiverr/samples/` (`../samples.py`) |
| `db/schema_v7.sql`, `db/core.py` | одна схема v7 (ключи — id Fiverr, журналы `*_snapshots`, `queue`, `media_files`), открытие, транзакция, общие продавцы/категории/медиа |
| `fetch/transport.py` | транспорт страниц через Hub (с учётом решённых CAPTCHA в `captcha-solves.json`) и транспорт файлов CDN |
| `parsing/page.py`, `parsing/portfolio.py` | общий декодер perseus JSON и модели гига, выдачи и портфолио (одни на все сущности) |
| `parser.py`, `urls.py` | канонический `parse()` (ADR-0002); все URL-правила |

## База v7

Текущие таблицы по id Fiverr: `gigs` (gig_id), `sellers` (username + seller_id), `reviews` (review_id), `categories`, `portfolio_projects`, `listings` (выдача с фильтрами и сортировкой без номера страницы). Журналы снимков `gig_snapshots`, `gig_card_snapshots`, `seller_snapshots`, `review_snapshots`, `portfolio_*_snapshots`: новая строка только при изменении содержимого, иначе сдвигается `last_seen_at`. `listing_positions` — история позиций: ранги одного гига в группе `seller_language=uk`, `seller_location=UA`, `filter=new` и т. п. сравниваются во времени. `media` — ссылки на медиа со страниц, `media_files` — скачанные файлы. Миграций нет: новая версия строится с нуля. Сырые страницы не храним (Ars, 05.12.2026): если чего-то не хватает, правим разбор на будущее.

## Сборщик (`collect.py`)

```powershell
python -X utf8 -B fl-curiosity/run.py --module fl_curiosity.runs.fiverr_collect --workers 4 --media-workers 2 --solve-challenges
```

Опции: `--db` (по умолчанию база v7 в корне earnings), `--directory` (папка сборщика, по умолчанию `data/fiverr/collect`: `incidents/`, `media/`, `status.json`, `captcha-solves.json`), `--workers`, `--media-workers`, `--pause`, `--max-requests N` (проба: остановится после N запросов или когда делать нечего).

- Очередь `queue`: каждый URL один раз. `pending` ждёт `ready_at`; `done` снова берётся, когда наступит `ready_at` = время обновления из `REFRESH` (выдачи раз в сутки, справочник, гиги, продавцы и отзывы раз в неделю, портфолио раз в месяц, файл — никогда); `failed` — только 404/410. Ссылка на уже известную страницу её не сбрасывает, так что гиг в v7 ждёт своего обновления. При старте `running` возвращается в `pending` (одна программа на базу).
- Начало — справочник `/categories`; `kinds/directory.py` ведёт к каждой категории (от `/categories/a/b`) с пятью фильтрами продавца (`seller_language` uk/ru, `seller_location` UA/RU/BY) и двумя сортировками (`rating`, `new`). Выдача ведёт к следующей странице и гигам, гиг — к продавцу и портфолио, продавец — к своим гигам и всем отзывам.
- Сначала берутся страницы деталей (отзывы, портфолио, продавцы, гиги), потом выдачи. Медиа качают отдельные работники.
- Медиа: из каждого слайда галереи гига, работы, видео-визитки продавца и проекта портфолио берётся один лучший вариант (`videoSrc`, `mediaUrl`, `media.original`, `src`, `media.medium`); файл скачивается кусками по 8 МБ в `media/<sha256>.<расширение>` и записывается в `media_files`.
- Сбой — пауза `store.RETRY_PAUSES` (1 мин … сутки) и новая попытка (ADR-0008); тело ответа, заголовки и ошибка — в `incidents/<время>-<хеш>.json` + `.body.gz` (из него делается образец: `samples.py --from-incident`). Отсутствие маршрута в Hub попытку не тратит.

Новая сущность: скопировать ближайший файл из `kinds/`, поменять разбор и SQL, таблицы — в `db/schema_v7.sql`, URL-правило — в `urls.py`, строку — в `ENTITIES`. Изменился сайт: страница из `incidents/` → образец (`samples.py --from-incident`) → правка разбора → `samples.py --refresh`.

## Поиск гигов (discovery)

Один вызов читает одну страницу или один список и возвращает `DiscoveryResult`: гиги, follow-ups (что можно читать дальше) и ограничения источника. Порядок обхода, повторы и сохранение — у вызывающего; вызов не открывает БД и не запускает сбор.

| Вызов | Вход | Результат |
|---|---|---|
| `sitemap(url)` | официальный sitemap gigs/users/tags, XML или gzip | гиги, дочерние sitemap, продавцы или теги |
| `category(url)` | выдача категории с фильтрами и страницей | гиги и следующая страница |
| `seller(url)` | профиль продавца | его `gigsData` |
| `search(url)` | `/search/gigs` или `/gigs/<tag>` | гиги и следующая страница |
| `related(url)` | страница гига | связанные id/URL и follow-up на продавца |
| `external(items, source=...)` | известные URL | проверенные ссылки, без сети |

```python
from fl_curiosity.fiverr.sdk import FiverrDiscovery

result = FiverrDiscovery().category(
    "https://www.fiverr.com/categories/video-animation/ugc-videos?page=1"
)
result.to_dict()  # {"source", "source_url", "gigs", "followups", "pagination", "limitations"}
```

`FiverrDiscovery(fetch=callback)` принимает функцию, возвращающую `{"status": 200, "content": bytes, "url": effective_url}`, для офлайн-проверок. Ошибки HTTP, схемы, challenge и подмены ресурса — исключения, не пустой успех. `pagination=end` означает конец выдачи, а не полноту Fiverr. Редирект не может изменить путь, ключи или порядок повторяющихся значений запроса. Образцы и их SHA-256 — `tests/fixtures/fiverr/discovery/provenance.json`. Не проверены на реальных ответах: HTML тегов и непустой `moreServices`.
