# Карты сущностей fl-curiosity

Карта площадки — что она собирает: сущности (по одной на файл `kinds/<сущность>.py`),
таблицы базы, которые каждая пишет, к каким сущностям ведут её страницы, связи таблиц
(Mermaid `erDiagram`) и поля с типами и ограничениями.

| Ресурс | Файл | Как получена |
|---|---|---|
| Fiverr | [fiverr.md](fiverr.md) | генерируется из кода |
| Upwork | [upwork.md](upwork.md) | генерируется из кода |
| Freelancehunt | [freelancehunt.md](freelancehunt.md) | генерируется из кода |
| Ядро коллектора (`model.py`, `store.py`, `transport.py`, …) | [core.md](core.md) | ручная, состояние кода на 05.12.2026 |

## Обновление

Карты площадок строит `entity_map.py` из реестра `kinds/`, схемы `db/schema_v*.sql`
(комментарии `--` над таблицей и после столбца становятся описаниями) и образцов
`tests/fixtures/<площадка>/samples/`. Руками их не править: CI
(`tests/core/test_entity_map.py`) падает, если карта отличается от кода.

```powershell
python -X utf8 -B fl-curiosity/run.py --module fl_curiosity.entity_map          # перезаписать
python -X utf8 -B fl-curiosity/run.py --module fl_curiosity.entity_map --check  # только сравнить
```

Описание поля добавляется комментарием в схеме базы, описание сущности — первой
фразой docstring её файла в `kinds/`. Контракт сущности и правила — ADR-0006.

Экспорт диаграммы в SVG (mermaid-cli):

```powershell
npx -y @mermaid-js/mermaid-cli -i entity-map\fiverr.md -o entity-map\fiverr.svg
```
