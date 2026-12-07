# Fiverr

Одна база (Ars, 06.12.2026): `D:/coding-agents/earnings/fiverr.sqlite` хранит и результаты, и очередь сборщика, и список скачанных медиа; сами файлы — рядом с базами, в `downloads/fiverr/`. Устройство базы общее для всех площадок (`../results.py`, [ADR-0011](../docs/adr/0011-one-results-layout.md), 07.12.2026). Прежние базы (`queue.sqlite`, v6 `fiverr-catalogue.sqlite`, `fiverr-v7.sqlite`) код не читает; их можно удалить.

## Карта файлов (ADR-0006: удобно править)

| Где | Что |
|---|---|
| `../runs/fiverr_collect.py` → `collect.py` | сборщик: очередь `queue` в базе, работники страниц и медиа, разбор и сохранение через `kinds/`, отладочные файлы сбоев в `incidents/`, пульс `status.json`; сети не знает |
| `../runs/fiverr_discover.py` → `discover.py`, `sdk.py`, `discovery.py` | один вызов поиска гигов: JSON-запрос → JSON-результат, без базы |
| `kinds/<сущность>.py` | всё об одной сущности Fiverr: URL-признак её страницы, разбор, `records` — что страница видела (сущности и связи, без SQL), к каким сущностям ведёт, полнота, discovery-вызов. Сущности: `directory` (справочник категорий), `category` (счётчики фильтров категории), `listing` (выдачи и ранги по группам фильтров), `gig`, `seller`, `reviews` (все отзывы продавца по страницам), `portfolio`, `sitemap`. Что пишет каждая — в [карте сущностей Fiverr](../entity-map/fiverr.md) |
| `kinds/__init__.py`, `../kind.py` | реестр сущностей `ENTITIES` и общий контракт строки `Kind`; образцы страниц — `tests/fixtures/fiverr/samples/` (`../samples.py`) |
| `db/schema.sql`, `db/core.py` | таблицы Fiverr с комментарием к каждой колонке и `saving(records)`; запись, версии, очередь и файлы — общие в `../results.py` |
| `fetch.py` | адаптер сайта ([ADR-0010](../docs/adr/0010-site-adapters.md)): `get(url)` — страница через шлюз, `media(url)` — файл CDN кусками по 8 МБ (`Range`): сеть, паузы, защиту и CAPTCHA делает шлюз |
| `parsing/page.py`, `parsing/portfolio.py` | общий декодер perseus JSON и модели гига, выдачи и портфолио (одни на все сущности) |
| `parser.py`, `urls.py` | канонический `parse()` (ADR-0002); все URL-правила |

## База

Таблицы с колонками ([ADR-0012](../docs/adr/0012-relational-results.md)). Схема и смысл каждой колонки описаны в `db/schema.sql`, а общая запись — в `../results.py`. Деньги хранятся в центах, время в ISO UTC, `NULL` значит «страница не сказала».

| Сущность | Таблицы | Списки версии |
|---|---|---|
| продавец | `seller` (username), `seller_version` | `seller_language`, `seller_skill`, `seller_certification`, `seller_education`, `seller_work_experience`, `seller_gig` |
| гиг | `gig` (gig_id), `gig_version` | `gig_package`, `gig_package_feature`, `gig_tag`, `gig_faq`, `gig_attribute`, `gig_media` |
| отзыв | `review` (id отзыва), `review_version` | — |
| проект портфолио | `portfolio_project` (id проекта), `portfolio_project_version` | `portfolio_item`, `portfolio_industry` |
| страница выдачи | `listing_page` (адрес с фильтрами и номером), `listing_page_version` | `listing_page_gig` (ранг, гиг) |

Справочники: `category`, `subcategory`, `nested_subcategory` (номера уровней пересекаются, поэтому таблицы разные), `skill`, `tag`, `industry`. Отзывы пишет только API отзывов продавца, не страница гига. Ещё есть `files` (скачанные медиа, `downloads/fiverr/`) и `queue`. Новая версия пишется только при изменении содержимого, иначе сдвигается `last_seen_at`. `X_current` даёт одну строку на id с текущей версией:

```sql
SELECT g.gig_id, g.title, g.rating, g.ratings_count, g.min_price_cents, s.level, s.country_code
FROM gig_current g LEFT JOIN seller_current s ON s.username = g.seller_username
WHERE g.subcategory_id = 99 ORDER BY g.ratings_count DESC;
```

Сущность, известная только по id (гиг с карточки выдачи), есть в `X_current` с `version_id` NULL, пока не прочитана её страница. Миграций нет: новое устройство строится с нуля. Сырые страницы не храним (Ars, 05.12.2026): если чего-то не хватает, правим разбор на будущее.

## Сборщик (`collect.py`)

```powershell
python -X utf8 -B fl-curiosity/run.py --module fl_curiosity.runs.fiverr_collect --workers 4 --media-workers 2
```

Опции: `--db` (по умолчанию `fiverr.sqlite` в корне earnings), `--files` (медиа, по умолчанию `downloads/fiverr` рядом с базами), `--directory` (папка сборщика, по умолчанию `data/fiverr/collect`: `incidents/`, `status.json`), `--workers`, `--media-workers`, `--max-requests N` (проба: остановится после N запросов или когда делать нечего).

- Очередь `queue`: каждый URL один раз. `pending` ждёт `ready_at`; `done` снова берётся, когда наступит `ready_at` = время обновления из `REFRESH` (выдачи раз в сутки, справочник, гиги, продавцы и отзывы раз в неделю, портфолио раз в месяц, файл — никогда); `failed` — 404/410 сразу, а любая другая ошибка (переход на чужую страницу, незнакомая разметка, странный статус) — после последней паузы повторов; инцидент со ссылками, статусом и телом остаётся в `incidents/`. Ссылка на уже известную страницу её не сбрасывает, так что гиг ждёт своего обновления. Работник, взяв страницу, отодвигает её `ready_at` на 10 минут; больше ничего работников не разводит, а лишняя загрузка не даёт новой версии (Ars, 07.12.2026).
- Начало — справочник `/categories`; `kinds/directory.py` ведёт к странице каждой категории (от `/categories/a/b`), а `kinds/category.py` по счётчикам самого сайта ставит в очередь только те из пяти фильтров продавца (`seller_language` uk/ru, `seller_location` UA/RU/BY) с двумя сортировками (`rating`, `new`), где есть гиги. Выдача ведёт к следующей странице и гигам, гиг — к продавцу и портфолио, продавец — к своим гигам и отзывам (следующая страница отзывов — пока все отзывы страницы новые).
- Сначала берутся страницы деталей (отзывы, портфолио, продавцы, гиги), потом выдачи. Медиа качают отдельные работники.
- Медиа: из каждого слайда галереи гига, работы, видео-визитки продавца и проекта портфолио берётся один лучший вариант (`videoSrc`, `mediaUrl`, `media.original`, `src`, `media.medium`); адаптер скачивает файл кусками по 8 МБ, он ложится в `downloads/fiverr/<sha256>.<расширение>` и записывается в `files`. Куски — обычный `/v1/fetch` с заголовком `Range` (CDN `fiverr-res.cloudinary.com` — домен Fiverr в шлюзе).
- Сбой — пауза `results.RETRY_PAUSES` (1 мин … сутки) и новая попытка (ADR-0008); тело ответа, заголовки и ошибка — в `incidents/<время>-<хеш>.json` + `.body.gz` (из него делается образец: `samples.py --from-incident`). Занятый шлюз (`503 pool_busy`, недоступен) попытку не тратит: задание ждёт 30 с.

Новая страница: скопировать ближайший файл из `kinds/`, поменять разбор и `records`; новое поле — колонка в `db/schema.sql` и строка в `records`; URL-правило — в `urls.py`, строку — в `ENTITIES`. Изменился сайт: страница из `incidents/` → образец (`samples.py --from-incident`) → правка разбора → `samples.py --refresh`.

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

`FiverrDiscovery(page=get)` принимает функцию `get(url) -> gateway.Response` вместо адаптера `fetch.get` для офлайн-проверок. Ошибки HTTP, схемы, challenge и подмены ресурса — исключения, не пустой успех. `pagination=end` означает конец выдачи, а не полноту Fiverr. Редирект не может изменить путь, ключи или порядок повторяющихся значений запроса. Образцы и их SHA-256 — `tests/fixtures/fiverr/discovery/provenance.json`. Не проверены на реальных ответах: HTML тегов и непустой `moreServices`.
