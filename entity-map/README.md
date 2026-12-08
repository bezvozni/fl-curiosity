# Карты сущностей fl-curiosity

Карта площадки — что она собирает: страницы (по одной на файл `kinds/<вид>.py`), какие таблицы
заполняет `records` каждой страницы на её образцах, к каким страницам она ведёт, и все таблицы
схемы базы.

| Площадка | Файл |
|---|---|
| Fiverr | [fiverr.md](fiverr.md) |
| Upwork | [upwork.md](upwork.md) |
| Freelancehunt | [freelancehunt.md](freelancehunt.md) |

Общее ядро (сборщик, очередь, устройство баз, шлюз) описано в [README](../README.md) и
docstring-ах `collection/collector.py`, `results.py`, `gateway.py`.

## Обновление

Карты строит `entity_map.py` из реестра `kinds/`, схемы `<площадка>/db/schema.sql` и образцов
`tests/fixtures/<площадка>/samples/`. Руками их не править: CI (`tests/core/test_entity_map.py`)
падает, если карта отличается от кода.

```powershell
python -X utf8 -B fl-curiosity/run.py --module fl_curiosity.entity_map          # перезаписать
python -X utf8 -B fl-curiosity/run.py --module fl_curiosity.entity_map --check  # только сравнить
```

Описание поля — комментарий в схеме базы, описание страницы — первая фраза docstring её файла
в `kinds/`. Контракт страницы и правила — ADR-0006.
