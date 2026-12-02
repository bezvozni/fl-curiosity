# ADR-0001: Request Gateway как единственный сетевой слой парсеров

- **Status:** Accepted
- **Date:** 2026-12-02

## Context

Ранее парсеры работали через `session_provider` и обращались напрямую к VPN Hub (`127.0.0.1:18889`) и отдельным клиентам решателей. Это приводило к дублированию логики сессий, прокси, обхода защиты и утечке инфраструктурных деталей в код площадок.

Сетевой стек вынесен в отдельный сервис **Request Gateway** (`http://127.0.0.1:18890`), который инкапсулирует маршрутизацию, ротацию прокси и решение защит.

## Decision

1. Все парсеры (`fiverr`, `freelancehunt`, `upwork`) и общий `HubTransport` работают **строго через Request Gateway (`127.0.0.1:18890`)**:
   - по умолчанию используется `GET /v1/fetch` (Upwork, страницы Fiverr, API Freelancehunt);
   - для многошаговых/медийных сессий используется `POST /v1/sessions` + `/check` с `use_session=True` (HTML-шоты Freelancehunt, медиа CDN Fiverr).
2. Прямые обращения к VPN Hub (`18889`), прямые сетевые fallback-пути и импорты `session_provider` в рабочем коде **запрещены**.
3. Контейнерные имена прокси-хостов (`routes:18888`), возвращаемые Docker-шлюзом при работе по loopback, переписываются на `127.0.0.1` внутри `gateway.py`.

## Consequences

- **Плюсы:** единая точка сетевого контроля, отсутствие дублирования логики решателей в парсерах, простая диагностика через `/v1/health`.
- **Компромиссы:** парсеры зависят от запущенного локального Request Gateway и не могут обходить его напрямую.

## Verification

- `check.py` — статические guard-правила `direct_vpn_hub` (запрет `18889`) и `session_provider_forbidden` (запрет `session_provider`) в рабочем коде.
- `tests/core/test_gateway.py` — контракт `GatewayClient`, сессий `/v1/sessions`, `/v1/fetch` и loopback-перезаписи контейнерного прокси.
- `tests/core/test_check_guards.py` — регрессия самих guard-правил на синтетических нарушениях.
- `tests/upwork/test_service.py` — проверка готовности строго через `18890/v1/health`.
