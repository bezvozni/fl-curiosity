# FL Parsing

Приватный репозиторий парсеров Freelancehunt, Fiverr и Upwork, часть [O-Fiverr](https://github.com/users/bezvozni/projects/2).

- [Устройство, команды и проверки](fl-parsing/README.md).
- [Правила разработки](fl-parsing/AGENTS.md).
- [Freelancehunt](fl-parsing/freelancehunt/README.md), [Fiverr](fl-parsing/fiverr/README.md), [Upwork](fl-parsing/upwork/README.md).
- [Контекст первой выгрузки](SNAPSHOT-CONTEXT.md), [манифест](SOURCE-MANIFEST.json), [решения](docs/DECISIONS.md).
- [Сохранённая история восстановления](coordination/CODEX-parser-recovery.md).

Папка исходников остаётся `fl-parsing`, внутренний Python-пакет — `fl_parsing`.
Единственный вход: `python -X utf8 -B fl-parsing/run.py`.
Зависимости парсеров: `python -m pip install -r requirements-parsing-browser.txt`.
Dev-зависимости и Black описаны в документации пакета.

Парсер использует внешний публичный API [Antibot Bypass](https://github.com/bezvozni/antibot-bypass).
Его исходники и зависимости устанавливаются отдельно: `python -m pip install -r requirements-antibot-bypass.txt` и путь checkout Antibot Bypass в `PYTHONPATH`.
Общий telemetry SDK/коллектор web_monitors и полный legacy для части исторических проверок также остаются внешними зависимостями.
Снимок сохраняет код и контекст; независимый запуск на чистой машине этой выгрузкой не подтверждается.

Рабочие БД, raw, актуальные очереди, checkpoints, cookies, credentials, оплаченные CAPTCHA receipts и бинарники не включены.
Исторические публичные ответы и старая очередь Upwork сохранены только как фиксированные тестовые образцы по существующим путям; их нельзя возобновлять как рабочие задания.
Не запускать живой сбор, платные CAPTCHA или перезапуск служб без соответствующего поручения.
