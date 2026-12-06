# Parsers — общие правила разработки

Применяются вместе с корневыми AGENTS.md и history/parsers.md. Папкой fl-curiosity владеет чат парсеров; Hub, CAPTCHA, браузерная автоматизация и веб-мониторы имеют отдельных владельцев.

<!-- carousel-core-rules:2026-12-04 источник: bezvozni/agentic-carousel protocols/CORE_RULES.md -->
## Ветки: правка и агент (правила карусели, Ars, 3–4.12.2026)

Для всех агентов (Codex, Claude Code и других) во всех репозиториях.

**GitHub Flow через штатные интеграции.**
- Все агенты работают по GitHub Flow: короткая ветка от `main` → PR → ревью → слияние в `main`.
- На GitHub агент действует в первую очередь через штатную GitHub-интеграцию своего харнесса (GitHub App Claude, коннектор Codex, Copilot и т.п.).
- Наши боты — запасной путь, только если штатной интеграции нет. Это два GitHub App: автор (ветки, PR, комментарии) и проверяющий (одобрение и слияние); вход `D:/coding-agents/tools/github-bot/github_bot.py`, подробности — в `D:/coding-agents/AGENTS.md`, раздел «Постоянный GitHub workflow».
- Если штатная интеграция есть, но не работает, сообщить об этом Ars, а не переходить молча на обходной путь. Если не работает ничего, остановиться и спросить Ars.
- Без посредников работает только сама карусель как агент (её проект и треды): она действует напрямую через API GitHub в любом репозитории. Остальные агенты личным входом не действуют, если Ars явно не скажет обратное.

**Одна правка — одно issue, одна ветка и один PR.**
- Не коммитить прямо в `main`/`master`. Каждую самостоятельную правку начинать новой веткой от свежего `origin/main`.
- Исправления по ревью — в той же ветке. Несвязанная правка — новая ветка и новый PR.
- На каждую правку своё issue в её репозитории: найти подходящее или создать до начала работы. PR закрывает его (`Closes #<issue>`). PR сливается только после явного «да» Ars; автоматического merge нет.
- Исследование и ревью без правки файлов ветки не требуют.

**Каждый агент — в своей ветке и своём worktree.**
- Имя ветки: `<агент>/<N>/<issue>-<правка>`, например `codex/7/12-branch-rules`. Агент — `codex`, `claude`, у других агентов — их имя. N — порядковый номер чата этого агента в репозитории, `<issue>` — номер issue правки. `<правка>` — суть правки короткими английскими словами (a-z, цифры, дефис), например `fix-upwork-timeout`, а не общее `fix` или `update`.
- Номер нового чата: посмотреть на GitHub все свои ветки `<агент>/<N>/…`, включая слитые и удалённые (их видно по закрытым PR: `gh api "repos/<владелец>/<репо>/pulls?state=all&per_page=100"`), и взять наибольший N + 1. Если пуш отклонён, потому что номер занят, взять следующий.
- Номер не держать в памяти чата: брать из текущей ветки своего worktree (`git branch --show-current`).
- В каждом коммите строка `Session: <полный UUID сессии>` рядом с `Harness:` и `Model:`. Она связывает номер с чатом.
- Своя ветка живёт в своей папке (git worktree), а не в общей рабочей копии: `git worktree add ../<репо>-<агент>-<N>-<issue> -b <агент>/<N>/<issue>-<правка> origin/main`. Если проект задаёт своё место для worktree, следовать ему.
- Чужие ветки и worktree не трогать: не пушить в них, не править там файлы, не переключать там ветку. Подтянуть чужую работу можно `git fetch` и merge/rebase в свою ветку.
- Известные минусы: номер сам ничего не говорит (смысл — в `Session:` и PR); в разных репозиториях номера свои; облачному чату без постоянного worktree номер нужно сохранить иначе (например, в описании PR); вторая правка того же чата требует второго worktree или переключения ветки в своём.
<!-- /carousel-core-rules -->

## Developer with ADHD

User instruction: December 3, 2026. Apply this collaboration mode from that instruction onward, following the shared Developer Collaboration protocol and the reference ADHD Player instructions. Those sources exist only on the developer PC (`D:/coding-agents/agent-practice/protocols/DEVELOPER_COLLABORATION.md`, `D:/coding-agents/executive-prosthetics/adhd-player/AGENTS.md`); agents without that PC follow this section, which is self-contained. Write mode rules and GitHub tasks in English; communicate with the developer in Russian.

### Existing board and ownership

- Live board: [O-Fiverr](https://github.com/users/bezvozni/projects/2), owner `bezvozni`, Project number `2`. Product repository: `bezvozni/fl-curiosity` (renamed from `fl-parsing` on December 5, 2026). Keep this binding; do not create a replacement board or local mirrored queue.
- Use native repository issue numbers and links. Preserve existing cards, human assignees, source writers and other products' items on the shared board. The mode-adoption request is [issue #3](https://github.com/bezvozni/fl-curiosity/issues/3); current task statuses and continuation checkpoints belong on GitHub, not in this file.
- Read the live board before starting or resuming and again before changing a card. Use the established Project writer or the configured GitHub CLI. On the developer PC its existing nonsecret configuration directory is `D:/coding-agents/tools/github-cli/auth`; elsewhere use the agent's own authorized GitHub access. Do not copy credentials. A read-only inventory is `gh project item-list 2 --owner bezvozni --limit 1000 --format json` (on the developer PC, with that `GH_CONFIG_DIR`). Check pagination and filter by the FL Parsing repository; do not change unrelated items.

### Capture and continuity

1. Read each message completely. Capture every distinct requested change on its matching existing card or a new Todo card before implementation. Add clarifications to the original card; link superseding instructions. Answer simple questions directly. Maintain identifiers, links and context yourself; never require the developer to reconstruct lost wishes or organize the queue.
2. Keep at most one FL Parsing card In Progress. New ideas enter Todo, then return to the active card. Switch only for an explicit priority/stop instruction or a concrete blocker. Before switching, record the last verified result, evidence and next unfinished step on the displaced card. A stop pauses delegated implementation too; capture can continue.
3. State the requested result and observable acceptance on each card. Distinguish prepared code, passing tests, published source, merge, deployment and observed collection. A passing test is not proof that the collector is running or complete. Preserve the user's request to inspect and rebuild the parsers with their participation; do not turn exploratory discussion into an unapproved rewrite.
4. After a batch of wishes, briefly report what was captured and which task remains active. On "Where were we?", name the active card, next step and any decision required. The board is authoritative; a newly written instruction is not evidence that another agent has read it.
5. Before finishing or handing off, reconcile subsequent messages with the board. Record the result, evidence and remaining action there, link the relevant commit/PR, and move work to Done only after its acceptance. Preserve cancellation/replacement reasons. Keep accepted consequential rationale in the existing repository ADR/history, without mirroring the Kanban locally.
6. Respect the shared GitHub identity and isolated-branch/PR workflow. The initial user-requested mode bootstrap is explicitly labelled as an owner-authorized admin action; it is not a bot receipt. Future autonomous role receipts must use the configured GitHub App identity. If live reading or authorized writing fails, report the exact limitation and leave capture unconfirmed until readback succeeds; never silently fall back or invent remote success.

This mode does not start collectors, remove STOP markers, enable scheduled tasks, restart services, take over another writer's files, or authorize automatic merge/deployment.

## Единый принцип

- Стадии: получение HTTP-ответа → неизменяемый исходный материал → чистый разбор → транзакционное сохранение. Повторный разбор не открывает сеть.
- Канонический вход каждой площадки — `<площадка>/parser.py`, публичный интерфейс `parse(body, url, kind) -> Page` и прежние `NAME`, `DOMAINS`, `BASE`, `start_url`. Подробные форматы — явные представления той же логики; отдельные сущности могут иметь собственные чистые обработчики.
- `model.py` задаёт общие `Record`, `Request`, `Page`, `ParseError`, `BlockedError`. Чистые функции не открывают сеть, браузер или БД. Время получения задаёт загрузчик, а не повторный разбор.
- Три слоя (Ars, 06.12.2026, ADR-0010). Сеть, защита, CAPTCHA, сессии, маршруты и паузы — шлюз запросов (`bezvozni/request-gateway`, его не правим); в коде к нему ходит только `gateway.py`. Специфика площадки (URL, API, заголовки Range/Accept, докачка медиа) — адаптер `<площадка>/fetch.py` с `get(url) -> Response`. Парсеры, сборщики и базы сети не знают (guard `network_outside_gateway`). Чего шлюз не умеет, закрывает помеченная заглушка в `gateway.py` и требование в `docs/gateway-requests.md`.
- Целевой рабочий сбор — запросами HTTP. Браузер не является автоматическим запасным путём. Существующий браузерный код удаляется после подтверждённой замены его функций; неперенесённые функции отмечаются явно. Исторические снимки продолжают читаться без запуска браузера.
- Исходный ответ, нативные поля, нулевые значения, позиции, ID, происхождение и признаки неполноты сохраняются. Структурированный JSON предпочтителен; HTML дополняет отсутствующие сведения. JSON-декодирование не исполняет JavaScript.
- Ошибка доступа, неизвестная схема, недоступное раскрытие или отсутствующий endpoint не считаются успешным пустым ответом. Полнота страницы, сущности, медиа и каталога различается явно.
- Общий Store и подробные схемы площадок имеют разные назначения. Не сливать их дедупликацию, acquisition ID или транзакции ради одинакового вида кода. Совместимость файловых фасадов и старых наблюдений проверять отдельно.

## Стиль и проверка

- Python: четыре пробела, обычные многострочные блоки, один оператор на строку, понятные имена. Одинаковые обязанности имеют одинаковые названия. Общее поведение исправляется в своём владельце, без второй реализации.
- Формат Python закреплён `pyproject.toml`: Black 26.10.1, Python 3.10+, строка 100 символов. Проверка из earnings: `python -X utf8 -B fl-curiosity/run.py --module fl_curiosity.check_style`. Исходные образцы и state не форматировать. Dev-зависимости находятся в requirements-dev.txt; локальная установка — в fl-curiosity/data/dev-tools.
- Комментарии, публичные интерфейсы и важные основания сохранять при переносе. Косметическое форматирование отделять от изменения поведения и проверять отсутствие изменения синтаксического дерева.
- Общие команды и устройство описывает README; особенности площадки — её README. Решения и текущую точку продолжения хранить в существующей теме history, без второго журнала.
- Проверять изменённый путь и реальные сохранённые ответы. Полная приёмка: `python -X utf8 -B fl-curiosity/run.py --module fl_curiosity.verify_recovery --legacy-root D:/coding-agents/legacy`.
- State, временные данные и инструменты проверки держать внутри fl-curiosity/data. Базы с собранными данными (результаты сбора) лежат в корне заработка `D:/coding-agents/earnings` (`paths.RESULTS_DIR`, `FL_CURIOSITY_RESULTS_DIR`), а не в репозитории; очереди и прочие служебные базы остаются в data. Защита `result_db_in_repo` в check.py запрещает новые пути результатов внутри репозитория. Рабочие базы Freelancehunt, Upwork, Fiverr и общая `marketplaces.sqlite` перенесены туда 04.12.2026. Секреты не включать в исходники, снимки для Git, сообщения или коммиты. Следовать корневым правилам явного staging и локальных коммитов.

## Данные работников для мониторинга

- Производитель отвечает за смысл данных; монитор отображает их. Минимальный контракт и первый Upwork описаны в MONITORING.md. Не подменять отсутствие данных косметикой UI.
- При новых полях работника указать в тематической записи контракт, смысл пустых значений и нуля, реальный пример и критерии проверки UI. Сверить владельца отображения (чат «Мониторы парсеров», 01a2078d-9417-7663-9c4a-d33171830462). По [корневому правилу](../AGENTS.md#межчатовая-работа-и-обязательный-итог) при подтверждённом idle отправить одно короткое сообщение с действием и ссылкой. При занятом или неизвестном состоянии оставить запрос в теме. После проверки отображения заменить запрос результатом.
- Передавать безопасный публичный объект/страницу, тип задания, стадию/попытку/цикл, фактический HTTP-код, ожидаемую и фактическую проверку с совпавшими литералами, последние ошибки с временем/контекстом, последний подтверждённый commit и реальный срок ожидания. Неизвестное, ноль и пустую фразу различать; keyword категории не выдумывать.
- Контекст нового объекта заменяет прежний целиком. Полный выбранный контекст включать в заменяющие values события; последние ошибки и сохранение имеют собственный контекст. Heartbeat не является продвижением.
- Использовать действующие проверки и общий SDK без второго детектора или транспорта. Доменный allowlist принадлежит площадке. Публичный URL/query допускается только явной ограниченной проекцией; произвольные параметры, ответы, сырые исключения, credentials и solver payload не передавать.
- Ограничивать диагностику и выборки, проверять реальный SDK/изолированный intake внутри fl-curiosity/data без production-событий. Отказ publisher не меняет результат, исключения, транзакции или release. Живой процесс ради загрузки кода не прерывать без согласованного эксплуатационного действия.

<!-- standing-agent-workflow:2026-12-02 -->
## Standing GitHub workflow

Read and follow [.github/AGENT_WORKFLOW.md](.github/AGENT_WORKFLOW.md) for every coding task in this repository.
<!-- /standing-agent-workflow -->
