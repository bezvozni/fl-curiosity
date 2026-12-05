# ADR-0004: Единая директория tests/, офлайн quality gate и GitHub Actions CI

- **Status:** Accepted
- **Date:** 2026-12-02

## Context

Ранее 49 Python-тестов, 14 проверок Freelancehunt, 3 Node-теста и 11 каталогов с фикстурами были разбросаны по корню и папкам площадок. Часть тестов (например, `test_gateway`, `test_telemetry`) не попадала в общий прогон, один тест зависел от файла вне репозитория (`recovery/fh-listing.json`), а автоматического CI в GitHub не было.

## Decision

1. Все тесты, проверки и фикстуры хранятся строго в `tests/` (`core/`, `fiverr/`, `freelancehunt/`, `upwork/`, `fixtures/`), пути задаются централизованно в `tests/paths.py`.
2. Единая точка локальной и CI-проверки — `check.py`:
   - `--quick`: архитектурные/гигиенические guards (раскладка, запрет `18889`, запрет `session_provider`, поиск утечек секретов, целостность ссылок ADR) + Black (`pyproject.toml`) + Node-тесты;
   - полный режим: всё вышеперечисленное + полный офлайн прогон `verify_recovery.py`.
3. Репозиторий автономен для CI: все фикстуры лежат внутри `tests/fixtures/`, а `.github/workflows/ci.yml` запускает `check.py` офлайн на каждый `push` в `main` и `pull_request` без браузеров и платных CAPTCHA.

## Consequences

- **Плюсы:** чистый корень и папки площадок, быстрая локальная проверка за ~5 секунд, невозможность случайно закоммитить сломанный тест, секрет или возврат `18889`.
- **Компромиссы:** все новые тесты и фикстуры должны добавляться в `tests/` и импортировать пути через `fl_curiosity.tests.paths`.

## Verification

- `check.py` — guard `stray_test_file`, проверка стиля, Node-тестов, Python-тестов и целостности ADR.
- `tests/paths.py` — единый реестр путей к фикстурам и временному `data/tmp/tests`.
- `tests/core/test_check_guards.py` — юнит-тесты всех guard-правил и проверки ссылок ADR.
- `verify_recovery.py` — автообнаружение всех `tests/{core,fiverr,freelancehunt,upwork}/test*.py` и проверок Freelancehunt.
- `.github/workflows/ci.yml` — автоматический запуск `check.py --quick` и `check.py --only python` в GitHub Actions.
