# Карты сущностей fl-curiosity

Отдельная карта сущностей на каждый ресурс. Каждая — полная схема: все сущности,
поля с типами данных и ограничениями, связи с кардинальностью и описанием.
Диаграммы в формате Mermaid (`erDiagram`) рендерятся на GitHub/GitLab/VS Code.

| Ресурс | Файл | Сущностей |
|---|---|---|
| Ядро коллектора (`model.py`, `store.py`, `transport.py`, `gateway.py`, …) | [core.md](core.md) | 37 |
| Freelancehunt | [freelancehunt.md](freelancehunt.md) | 37 |
| Fiverr | [fiverr.md](fiverr.md) | 89 |
| Upwork | [upwork.md](upwork.md) | 62 |

## Как читать

- **Диаграмма связей** — визуальный граф: стрелка `A ||--o{ B` означает
  «одна A ↔ много B» (`||--||` — один-к-одному, `}o--o{` — многие-ко-многим).
- **Справочник сущностей и полей** — таблица для каждой сущности: поле, тип
  (`TEXT`/`INTEGER`/`REAL`/`BLOB` для SQLite, аннотация Python для dataclass),
  ограничения (`PK`, `FK→Таблица.колонка`, `NOT NULL`, `UNIQUE`, `CHECK`, `DEFAULT`)
  и смысл поля.

## Обновление

Разборы-источники: `data/entity-map/{core,freelancehunt,fiverr,upwork}.json`.
Генератор Markdown: `data/entity-map/generate_maps.py`.

```powershell
python -X utf8 -B data\entity-map\generate_maps.py
```

Экспорт диаграммы в PNG/SVG/PDF (mermaid-cli):

```powershell
npx -y @mermaid-js/mermaid-cli -i entity-map\core.md -o entity-map\core.svg
```
