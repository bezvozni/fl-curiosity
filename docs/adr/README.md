# Architecture Decision Records (ADR)

Архитектурные решения `fl-curiosity` в формате [MADR](https://adr.github.io/madr/) с обязательной привязкой к исполняемым проверкам (Architecture Fitness Functions).

## Реестр решений

| ID | Статус | Решение | Автоматическая проверка (Fitness Functions) |
|---|---|---|---|
| [ADR-0001](0001-request-gateway-only-network.md) | Accepted | Вся сеть парсеров идёт строго через Request Gateway (`18890`); прямой VPN Hub (`18889`) и `session_provider` запрещены | `check.py` (`direct_vpn_hub`, `session_provider_forbidden`), `tests/core/test_gateway.py`, `tests/core/test_check_guards.py` |
| [ADR-0002](0002-immutable-raw-and-pure-parsing.md) | Accepted | Конвейер `HTTP → raw → чистый parse() → транзакционный Store`; общий `Store` и схемы площадок не сливаются | `tests/fiverr/test_collect.py`, `tests/core/test_platforms.py`, `tests/core/test_legacy_fields.py`, `tests/upwork/test_database.py` |
| [ADR-0003](0003-explicit-failure-and-captcha-policy.md) | Accepted, пункт 3 superseded by ADR-0007, CAPTCHA-часть superseded by ADR-0009, lease — ADR-0010 | Ошибки доступа и схемы не считаются пустым успехом; занятый шлюз не тратит попытку | `tests/fiverr/test_collect.py`, `tests/upwork/test_fetch.py` |
| [ADR-0004](0004-unified-tests-and-offline-ci.md) | Accepted | Все тесты и фикстуры находятся в `tests/`; единый офлайн-гейт `check.py` и GitHub Actions CI | `check.py` (`stray_test_file`, `adr_*`), `tests/core/test_check_guards.py`, `.github/workflows/ci.yml` |
| [ADR-0005](0005-platform-code-layout.md) | Superseded by ADR-0006 | Единый шаблон кода площадки: команды в корневом `runs/`; в площадке `entities`, `shot`/`plan`, `fetch/`, `parsing/`, `db/`, `urls`, техника в `internals/`; импорты только вниз; рецепты новой сущности и площадки | `tests/fiverr/test_layout.py`, `tests/core/test_entity_contract.py` |
| [ADR-0006](0006-layout-for-editing.md) | Accepted | Код площадки под удобство правки: один файл на вид страницы `kinds/<вид>.py` (запрос, разбор, шот, SQL, план, `KIND`), общее в `reviews.py` и `db/core.py`; переразбор сохранённых страниц `replay.py` и образцы для тестов | `tests/fiverr/test_layout.py`, `tests/core/test_entity_contract.py` |
| [ADR-0007](0007-retry-unknown-captcha-outcomes.md) | Superseded by ADR-0008 (паузы) и ADR-0009 (CAPTCHA) | Неизвестный исход CAPTCHA и lease повторяется как обычная ошибка, даже если CAPTCHA оплачена; карантинов и pins нет | `tests/fiverr/test_collect.py` |
| [ADR-0008](0008-one-retry-rule.md) | Accepted | Одно правило повторов: любая ошибка ждёт 1 мин, 5 мин, 30 мин, 2 ч, затем сутки; окончательно только «страницы нет»; статуса `blocked` нет | `tests/fiverr/test_collect.py` |
| [ADR-0009](0009-captcha-belongs-to-the-gateway.md) | Accepted | CAPTCHA целиком задача шлюза: у сборщиков нет флага, решателя, квоты и счётчика; нерешённый challenge — обычная ошибка с повтором | `tests/core/test_gateway.py`, `tests/fiverr/test_collect.py` |
| [ADR-0010](0010-site-adapters.md) | Accepted | Три слоя: шлюз — сеть, защита, CAPTCHA, паузы; адаптер `<площадка>/fetch.py` — хосты, API, заголовки, медиа; парсеры и сборщики сети не знают. Недостающее в шлюзе — помеченные заглушки и [требования к шлюзу](../gateway-requests.md) | `check.py` (`network_outside_gateway`), `tests/core/test_gateway.py`, `tests/upwork/test_fetch.py`, `tests/freelancehunt/test_collect.py` |
| [ADR-0011](0011-one-results-layout.md) | Accepted | Одно устройство баз для всех площадок (`results.py`): `versions` — единственное место с данными, новая строка только при изменении; `entities`, `links`, `files`, `queue` без владельцев; представление на вид сущности — последняя версия по id сайта | `tests/fiverr/test_database.py`, `tests/fiverr/test_collect.py`, `tests/upwork/test_database.py`, `tests/core/test_entity_map.py` |
| [ADR-0012](0012-relational-results.md) | Accepted | Таблицы с колонками на каждую сущность (`X`, `X_version`, списки по `version_id`, справочники, `X_current`), схема с комментариями в `<площадка>/db/schema.sql`, деньги в центах, ключи проверяются; JSON только в `raw_tail` | `tests/fiverr/test_database.py`, `tests/upwork/test_database.py`, `tests/upwork/test_discrepancies.py`, `tests/core/test_entity_map.py` |
| [ADR-0013](0013-freelancehunt-on-the-shared-collector.md) | Accepted | Freelancehunt на общем сборщике и реляционной базе: лента API, проект, профили, отзывы, работы — по странице на запрос; `Store`, `marketplaces.sqlite`, общий CLI и техника FH времён браузера удалены | `tests/freelancehunt/test_collect.py`, `tests/core/test_entity_contract.py`, `tests/core/test_entity_map.py` |

## Правила ведения

1. **Неизменяемость принятых решений:** принятый ADR не переписывается задним числом. Если решение меняется, создаётся новый файл `NNNN-short-title.md` со статусом `Supersedes ADR-XXXX`, а в старом статус меняется на `Superseded by ADR-YYYY`.
2. **Новый ADR начинается с шаблона:** скопировать [0000-template.md](0000-template.md) и добавить строку в таблицу выше.
3. **Обязательная проверяемость:** каждый ADR должен содержать секцию `## Verification` со ссылками в backticks на реальные тесты или guard-правила. `check.py --quick` и GitHub Actions автоматически проверяют, что все ADR проиндексированы здесь и все указанные в `Verification` файлы существуют.
