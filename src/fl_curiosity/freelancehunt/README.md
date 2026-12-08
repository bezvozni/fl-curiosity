# Freelancehunt

Сбор в одну реляционную базу `freelancehunt.sqlite` в корне заработка общим сборщиком
`collection/collector.py` ([ADR-0013](../docs/adr/0013-freelancehunt-on-the-shared-collector.md)).
Устройство то же, что у Fiverr и Upwork ([ADR-0012](../docs/adr/0012-relational-results.md)):
сущность = файл `kinds/`, таблица `X` по id сайта и версии строками в `X_version`.

| Файл | Что делает |
|---|---|
| `../runs/freelancehunt_collect.py`, `collect.py` | запуск; `Site`: виды, порядок, частота пересбора, какие файлы качать |
| `kinds/feed.py` | лента API `v2/projects` (50 на страницу): проекты, навыки, теги, статусы |
| `kinds/project.py` | страница проекта: просмотры, вложения, ставки (`bid`) |
| `kinds/employer.py`, `kinds/freelancer.py` | профили: показатели, оценки, навыки, специализации, языки, работы |
| `kinds/reviews.py` | отзывы профиля (JSON `dofetchreviews`, постранично) |
| `kinds/work.py` | работа портфолио и её файлы (картинки, видео, ссылки YouTube) |
| `fields.py`, `urls.py` | разбор полей (деньги в центах + валюта, время UTC) и адреса |
| `db/schema.sql`, `db/core.py` | схема с комментариями для SQL-агентов и запись |
| `fetch.py` | адаптер сайта: заголовки XHR для отзывов, проверка хоста, файлы по 8 МБ |

Пересбор: страница 1 ленты — раз в минуту, остальные — раз в час; открытый проект — раз в 6 ч,
закрытый — никогда; профили и отзывы — раз в неделю; работы — раз в месяц.
Файлы вложений и портфолио — в `downloads/freelancehunt/` рядом с базами.

Неполнота честная: гостю видны не все ставки (`project_page_version.bids_shown` против
`bids_count`), YouTube не скачивается (ссылка остаётся в `work_media`).

Образцы реальных страниц — `../tests/fixtures/freelancehunt/samples/`, проверки —
`../tests/freelancehunt/test_collect.py`, карта сущностей — `../entity-map/freelancehunt.md`.
