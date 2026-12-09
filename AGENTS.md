# Agent instructions

<!-- carousel-core-rules v2026-12-09e источник: bezvozni/agentic-carousel protocols/CORE_RULES.md -->
## Правила карусели для всех агентов (v2026-12-09e)

Для всех агентов (Codex, Claude Code и других) во всех репозиториях.

**Начало работы.**
- Прочитать этот блок до любой правки. Если в репозитории его нет, прочитать `protocols/CORE_RULES.md` в `bezvozni/agentic-carousel`.
- Координатор, запуская другую сессию или поток, пишет первой строкой брифа: «Сначала прочитай AGENTS.md репозитория и следуй блоку carousel-core-rules».
- Правила обновляются в `main`, а сессия читает копию из своей ветки. Поэтому в начале задачи, после сжатия контекста и перед открытием PR сверить версию: `git fetch origin main`, затем `git show origin/main:AGENTS.md | grep -m1 carousel-core-rules`. Если в `main` версия новее — смержить `origin/main` в свою ветку, перечитать блок и работать по нему. CI отклоняет PR, чья строка версии старше блока в `main`.

**Сначала готовый инструмент.**
- Прежде чем писать свою страницу, просмотрщик, сервис или прослойку, проверить, нет ли готового инструмента, который это уже делает: например, Grafana для графиков и логов, Datasette для SQLite или штатный интерфейс самой системы. Начинать с уже установленного.
- Если готовый инструмент подходит, прямо сказать об этом до начала работы и рекомендовать его, даже когда Ars попросил сделать своё. Свой код писать, только когда готового нет или он явно не подходит, и назвать причину.
- Прежде чем обещать возможность инструмента, проверить, что она есть в установленной версии и конфигурации: пробным запуском, документацией этой версии или проверкой. По памяти не обещать.
- Правило не расширяет разрешения: скачивание и установка нового инструмента по-прежнему требуют согласия Ars.

**Чужая работа — через Ars.**
- Пока харнессы не дают одному чату позвать другой, агент не берётся сам за работу в зоне другого чата или проекта: правку, проверку, разбор чужого кода. Признак: вопрос касается кода, данных или решений, у которых есть свой владелец (другой проект, репозиторий или модуль со своим чатом).
- Вместо этого агент в том же ответе даёт Ars готовый промпт для ответственного чата, одним блоком для копирования: кому (чат или проект), контекст в две-три строки со ссылками (issue, файлы, коммит), что сделать или проверить и что вернуть. Сам делает только свою часть, например описывает контракт своего модуля для этой проверки.
- Если ответственного нет или агент его не знает, спрашивает Ars, брать ли работу самому.
- Записать задачу в issue по-прежнему нужно сразу; правило меняет только то, кто её делает.

**GitHub Flow: кто и чем пишет на GitHub.**
- Все агенты работают по GitHub Flow: короткая ветка от `main` → PR → ревью → слияние в `main`.
- Чем пушить, открывать PR и писать комментарии, зависит только от того, где работает агент:

| Где работает агент | Чем пишет на GitHub |
|---|---|
| Облако: Claude на claude.ai/code и в тредах проектов | GitHub App Claude. Токен Ars в облако не передаётся. |
| ПК: любой агент, в том числе Claude Code локально, Codex, Antigravity, Grok, Gemini CLI, DeepSeek, Cursor | Наш бот `D:/coding-agents/tools/github-bot/github_bot.py`: автор — ветки, PR, комментарии; проверяющий — одобрение и слияние. Родные интеграции харнессов на ПК для записи не используются. |
| ПК, шаг, которого бот не умеет (создать issue, изменить настройку репозитория) | Вход Ars через `gh`, только с его явного разрешения на этот шаг; агент пишет об этом в PR. |

- Так на GitHub видно, что сделал агент, а что Ars. Правило одно для всех репозиториев; личная просьба Ars в конкретном чате важнее, если он назвал другой способ.
- Если нужный способ не работает (приложение или бот не установлены на репозиторий, 404), сообщить Ars и остановиться, а не переходить молча на другой способ.

**Одна правка — одно issue, одна ветка и один PR.**
- Не коммитить прямо в `main`/`master`. Каждую самостоятельную правку начинать новой веткой от свежего `origin/main`.
- Исправления по ревью — в той же ветке. Несвязанная правка — новая ветка и новый PR.
- На каждую правку своё issue в её репозитории: найти подходящее или создать до начала работы. PR закрывает его (`Closes #<issue>`). PR сливается только после явного «да» Ars; автоматического merge нет.
- Исследование и ревью без правки файлов ветки не требуют.
- PR открывается как draft. В описании PR строка `Правила: carousel-core-rules v2026-12-09e` — по какой версии работал агент.
- Ревью делает отдельная свежая сессия, не автор. Ревьюер проверяет и то, что PR содержит одну правку.
- Если правило соблюсти нельзя (например, имя ветки задаёт платформа), написать в описании PR раздел `## Отклонения`: какое правило и почему. Молча не отступать. Проверка `Agent rules` в CI смотрит имя ветки, draft, `Closes #` и что строка версии не старше блока в `main`.

**Решения и тесты.**
- Значимое решение (дорого менять; следующий агент может нарушить, не зная причины) записывается ADR: `docs/adr/NNNN-<суть>.md` по шаблону `docs/adr/0000-template.md` и строка в `docs/adr/README.md`. Принятый ADR не переписывают: новое решение — новый ADR, старый получает `Superseded by`.
- В ADR раздел `## Verification`: пути в backticks к тестам или проверкам, которые падают при нарушении решения. Без проверки ADR остаётся `Proposed`.
- Изменение поведения идёт с тестом в том же PR. Тесты работают без сети и секретов, CI гоняет их на каждом PR. Проверка `ADR` в CI смотрит реестр и что файлы из `Verification` существуют.
- Если в репозитории уже есть свой журнал решений, вести его и не заводить второй; шаблон ADR — только там, где журнала нет.

**Ветки, worktree и папки.**
- Имя ветки: `<агент>/<issue>-<правка>`, например `claude/45-branch-layout`. Агент — `claude`, `codex`, у других агентов — их имя; `<issue>` — номер issue правки; `<правка>` — суть короткими английскими словами (a-z, цифры, дефис), например `fix-upwork-timeout`, а не общее `fix`. Номера чата больше нет: связь с чатом даёт метка `Session:`. Вторая ветка на то же issue получает суффикс `-2`. Если имя задаёт платформа, оставить его и написать в `## Отклонения`.
- Раскладка на ПК (`D:/coding-agents`). Основная копия `<проект>/<репо>` всегда на `main`: в ней не работают, только обновляют. Worktree агента лежит рядом, с коротким именем папки (длинные пути на Windows ломают тесты): `git worktree add ../<репо>.wt/<агент>-<issue> -b <агент>/<issue>-<правка> origin/main`. Worktree, которые Claude Code desktop создаёт сам для сессии в `<репо>/.claude/worktrees/<имя>`, тоже допустимы: их не переносят, пока сессия жива. Копии для запуска (сборщики, прод) — `<репо>.run/<имя>`: агенты в них не правят и не переключают ветку. Облачная сессия работает в своём клоне, раскладка её не касается.
- Личные инструкции (пути этого ПК, личные данные, привычки Ars) в репозиторий не кладутся, и `AGENTS.md` репозитория на них не ссылается: в нём только общие правила проекта. Личное лежит в глобальных файлах агентов в домашней папке: `~/.claude/CLAUDE.md` для Claude Code, `~/.codex/AGENTS.md` для Codex; то, что нужно одному проекту, — отдельным разделом с его названием. `AGENTS.override.md` не использовать: он заменяет `AGENTS.md` репозитория, а не дополняет. Облако глобальных файлов не видит: то, что нужно облаку, кладётся в инструкции проекта Claude или в приватную карусель.
- Начиная работу: `git fetch origin`, затем `git merge-base HEAD origin/main`. Пусто — историю на GitHub переписали: не pull и не merge. Свою незапушенную работу сохранить (`git bundle create <файл> <ветка>`), создать worktree заново от `origin/main` и перенести правки cherry-pick. Основную копию — `git reset --hard origin/main`, только если она чистая и из неё ничего не запущено (Планировщик задач Windows, автозапуск): копию, из которой работает прод, обновляет только её владелец.
- Жизненный цикл. Ветку и worktree создаёт агент, начиная правку. После слияния PR ветку на GitHub удаляет сам GitHub (в репозитории включено автоудаление). Локальные слитые worktree и ветки убирает одна команда `python D:/coding-agents/agentic-carousel/github-workflow/worktrees.py clean-merged --apply` (без `--apply` только показывает план); обзор всего — `worktrees.py status --fetch`. Запускает её Ars или агент по его просьбе. Ветка без PR дольше 14 дней — агент спрашивает Ars, продолжать или закрыть.
- Когда Ars просит внести что-то для всех агентов, агент делает правку своей веткой и сам сливает её в `main`: просьба Ars и есть «да». Остальные правки сливаются только после явного «да» Ars.
- Когда Ars просит «подтяни общие обновления», агент мержит `origin/main` в свою текущую ветку и перечитывает этот блок. Сам по себе агент новых правил не узнаёт.
- Каждый коммит агента заканчивается метками `Harness: <программа и версия>`, `Model: <модель>`, `Effort: <уровень усилия>` и `Session: <полный UUID сессии>`. Значения берутся из настроек сессии в момент коммита; чего агент не знает, пишет `unknown`, не угадывает. Сменились модель или усилие — новый коммит.
- В описании PR таблица «Who did what» из шаблона: кто писал, проверял, ревьюил PR и сливал, с программой, моделью, усилием и сессией. Каждый участник заполняет свою строку. Метки — заявления: CI их не проверяет, ревьюер смотрит, что они есть.
- Чужие ветки и worktree не трогать: не пушить в них, не править там файлы, не переключать там ветку. Подтянуть чужую работу можно `git fetch` и merge/rebase в свою ветку.

**Прод только из `main`.**
- Прод и сборщики работают из копии запуска `<репо>.run/prod`: detached на коммите из `origin/main`. Ветки `prod` нет, автодеплоя нет. Агенты в этой копии не правят, не коммитят и не переключают ветку.
- Данные, state, очереди и логи лежат вне папки кода, чтобы смена коммита их не трогала.
- Деплой — команда проекта по шаблону `github-workflow/templates/deploy` карусели: отказ при грязной копии и при коммите не из `origin/main` (`git merge-base --is-ancestor`), затем зависимости, перезапуск, проверка живости, SHA и время в журнал; в телеметрии `service.version` = SHA. Запускает Ars или агент по его просьбе.
- Откат: деплой прежнего SHA из `main`, затем revert плохого коммита в `main` через PR.
- `worktrees.py status` помечает копию запуска не на коммите из `origin/main` как `DRIFT`.
<!-- /carousel-core-rules -->

## Repository rules

Rules for coding agents (and people) changing this repository. Setup, checks and the
contribution flow are in [CONTRIBUTING.md](CONTRIBUTING.md); architecture decisions are in
[docs/adr/](docs/adr/README.md).

## Architecture

- Three layers ([ADR-0010](docs/adr/0010-site-adapters.md)). Only `gateway.py` talks to the
  network; the request gateway owns protection, CAPTCHA, sessions, routes and pauses.
  Site specifics (URLs, APIs, headers, media download) live in the adapter
  `<site>/fetch.py` with `get(url) -> Response`. Parsers, collectors and storage never open
  the network (guard `network_outside_gateway`).
- Stages: fetch a response, parse it with a pure function, save it in one transaction.
  Re-parsing a saved page never opens the network.
- Each entity kind is one module in `<site>/kinds/` implementing the `Kind` contract
  ([ADR-0006](docs/adr/0006-layout-for-editing.md)), with a real page as a sample in
  `tests/fixtures/<site>/samples/`.
- Result databases are relational: typed columns, lists in their own tables, links by keys,
  no JSON as the main storage. Rows are keyed by the site's natural ids; a new version is
  written only when the content changed.
- Unexpected pages are normal on the network. One general rule applies: keep everything
  needed for debugging (incident report), retry with pauses, then mark the page as given up
  and move on. Do not add special cases for single pages.
- An access error, an unknown schema or a missing endpoint is never a successful empty
  result. Completeness of a page, an entity, media and a catalogue is recorded explicitly.
- Keep native fields, zero values, positions, ids and provenance. Prefer structured JSON
  from the page; HTML fills what JSON lacks. Decoding JSON never executes JavaScript.

## Code style

- Python 3.11+, Black 26.10.1, Ruff and mypy as configured in `pyproject.toml`; lines up to
  100 characters. Do not reformat fixtures or state.
- Plain multi-line blocks, one statement per line, clear names. The same responsibility has
  the same name everywhere. Shared behaviour is fixed in its owner, never duplicated.
- Keep comments, public interfaces and important reasons when moving code. Separate
  formatting from behaviour changes.
- The README describes shared commands and layout; each site's README its specifics.

## Changes

- One change: one issue, one branch from fresh `main`, one pull request that closes the
  issue. Review fixes stay in the same branch. Never commit to `main` directly.
- Branch name: `<agent>/<issue>-<change>`, e.g. `claude/3-carousel-rules-v2026-12-09`; pull
  requests open as drafts and name the rules version (carousel block above, CI `Agent rules`).
- Every commit carries the trailers `Harness:`, `Model:`, `Effort:`, `Role:` (and
  `Session:` for agents); every PR the matching labels. CI checks them.
- Work in your own worktree; do not push to or edit another writer's branch.
- Check the changed path against real saved pages; full acceptance is `pytest`.
- Keep state and temporary files in `data/` (git-ignored). Result databases live outside the
  repository (`FL_CURIOSITY_RESULTS_DIR`); guard `result_db_in_repo` enforces it.
- Never commit secrets, credentials or personal data. Pseudonymize people in new samples
  ([tests/fixtures/README.md](tests/fixtures/README.md)).

## Monitoring data

The collector owns the meaning of the telemetry it emits; a monitor only displays it
([MONITORING.md](MONITORING.md)). Distinguish unknown, zero and empty. Send only bounded,
public projections of URLs and context: no raw responses, exceptions, credentials or solver
payloads. A failing telemetry exporter never changes collection results.

## Workflow

Read and follow [.github/AGENT_WORKFLOW.md](.github/AGENT_WORKFLOW.md) for every coding task.
