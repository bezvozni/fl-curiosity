"""Entity maps entity-map/<platform>.md, generated from the code so they never go stale.

Sources, all in the repository:
- the registry <platform>/kinds (ENTITIES): every entity, its file and its docstring;
- the database schema <platform>/db/schema_v*.sql: tables, columns, keys, links, and the
  ``--`` comments above a table or after a column as their descriptions;
- the tables an entity writes: the SQL in its own file, plus the statements its ``save``
  runs on its samples (samples.py), traced in a scratch database;
- a platform on the shared layout (results.py, db/core.py with SCHEMA from db/schema.sql):
  its map lists what ``records`` of each page returns on its samples (tables with fields,
  ids only, lists, lookups) and every table of its schema;
- the entities a page leads to: ``leads_to`` of its samples.

CI fails when a map differs from what the code gives (tests/core/test_entity_map.py).
After changing an entity, a schema or a sample, regenerate (from earnings):
    python -X utf8 -B fl-curiosity/run.py --module fl_curiosity.entity_map
and commit entity-map/. ``--check`` only compares.
"""

import argparse
import importlib
import json
import re
import sqlite3
import sys
import tempfile
from pathlib import Path

from . import samples
from .paths import REPO_ROOT

MAPS = REPO_ROOT / "entity-map"
PLATFORMS = {"fiverr": "Fiverr", "upwork": "Upwork", "freelancehunt": "Freelancehunt"}
WRITES = re.compile(r"\b(?:INSERT(?:\s+OR\s+\w+)?\s+INTO|UPDATE|REPLACE\s+INTO)\s+(\w+)", re.I)
OBSERVED_AT = "2026-12-05T00:00:00+00:00"


def schema_file(platform):
    found = sorted((REPO_ROOT / platform / "db").glob("schema_v*.sql"))
    if len(found) != 1:
        raise ValueError(f"{platform}: expected one db/schema_v*.sql, found {found}")
    return found[0]


def comments(sql):
    """{table: description} and {(table, column): description} from the schema's comments."""
    tables, columns = {}, {}
    above, table = [], None
    for line in sql.splitlines():
        stripped = line.strip()
        created = re.match(r"CREATE TABLE(?: IF NOT EXISTS)? (\w+)", stripped, re.I)
        if created:
            table = created[1]
            if above:
                tables[table] = " ".join(above)
            above = []
        elif stripped.startswith("--"):
            above.append(stripped.lstrip("-").strip())
        elif not stripped:
            above = []
        if table and stripped.startswith(")"):
            table = None
        elif table and "--" in stripped and not stripped.startswith("--"):
            column = stripped.split()[0].strip('"')
            columns[(table, column)] = stripped.split("--", 1)[1].strip()
    return tables, columns


def describe_schema(path):
    """Tables with their columns, unique keys and foreign keys, in schema order."""
    sql = path.read_text(encoding="utf-8")
    table_notes, column_notes = comments(sql)
    db = sqlite3.connect(":memory:")
    db.executescript(sql)
    names = [
        row[0]
        for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            " ORDER BY rowid"
        )
    ]
    tables = []
    for name in names:
        columns = []
        for _, column, kind, notnull, default, key in db.execute(f"PRAGMA table_info({name})"):
            constraints = []
            if key:
                constraints.append("PK")
            if notnull and not key:
                constraints.append("NOT NULL")
            if default is not None:
                constraints.append(f"DEFAULT {default}")
            note = column_notes.get((name, column), "")
            columns.append((column, kind or "", constraints, note))
        links = [
            (row[2], row[3], row[4])
            for row in db.execute(f"PRAGMA foreign_key_list({name})")  # table, from, to
        ]
        unique = []
        for index in db.execute(f"PRAGMA index_list({name})"):
            if index[2] and index[3] != "pk":
                keys = [row[2] for row in db.execute(f"PRAGMA index_info({index[1]})")]
                unique.append(tuple(keys))
        for target, column, _ in links:
            for position, item in enumerate(columns):
                if item[0] == column:
                    columns[position] = (item[0], item[1], item[2] + [f"FK→{target}"], item[3])
        tables.append(
            {
                "name": name,
                "note": table_notes.get(name, ""),
                "columns": columns,
                "links": links,
                "unique": unique,
            }
        )
    db.close()
    return tables


def traced_writes(platform, item):
    """Tables that save() writes for each sample of the entity, and the kinds it leads to."""
    kinds = samples.registry(platform)
    database_module = importlib.import_module(f"fl_curiosity.{platform}.db.core")
    written, leads = set(), set()
    for _, sample in samples.load(platform, item.kind):
        if "parse_error" in sample["expected"]:
            continue
        data = item.parse(samples.body_of(sample), sample["url"])
        for url in item.leads_to(data):
            target = kinds.kind_of(url)
            if target is not None:
                leads.add(target.kind)
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "map.sqlite"
            database_module.prepare(database)
            with database_module.transaction(database) as db:
                db.set_trace_callback(lambda statement: written.update(WRITES.findall(statement)))
                item.save(db, data, OBSERVED_AT)
                db.set_trace_callback(None)
    return written, leads


def freelancehunt_samples(kind):
    """Freelancehunt samples keep their own format (freelancehunt/replay.py)."""
    folder = REPO_ROOT / "tests" / "fixtures" / "freelancehunt" / "samples"
    found = []
    for path in sorted(folder.glob("*.json")):
        if not path.name.endswith(".raw.json"):
            if json.loads(path.read_text(encoding="utf-8")).get("kind") == kind:
                found.append(path)
    return found


def describe_entities(platform, table_names):
    kinds = importlib.import_module(f"fl_curiosity.{platform}.kinds")
    known = {name.lower(): name for name in table_names}
    entities = []
    for item in kinds.ENTITIES:
        module = getattr(kinds, item.kind)
        source = Path(module.__file__).read_text(encoding="utf-8")
        written = {known[name.lower()] for name in WRITES.findall(source) if name.lower() in known}
        leads = set()
        if platform in samples.PLATFORMS:
            traced, leads = traced_writes(platform, item)
            written |= {known[name.lower()] for name in traced if name.lower() in known}
            sampled = [path.name for path, _ in samples.load(platform, item.kind)]
            route = item.task
        else:
            sampled = [path.name for path in freelancehunt_samples(item.kind)]
            route = "/" + item.path
        doc = (module.__doc__ or "").strip().split("\n\n")[0].replace("\n", " ")
        entities.append(
            {
                "kind": item.kind,
                "file": f"{platform}/kinds/{item.kind}.py",
                "route": route,
                "doc": doc,
                "tables": [name for name in table_names if name in written],
                "leads": sorted(leads),
                "samples": sampled,
            }
        )
    return entities


def cell(text):
    return str(text).replace("|", "\\|").replace("\n", " ")


def layout_schema(platform):
    """schema.sql of a platform on the shared layout (results.py), else None."""
    database_module = importlib.import_module(f"fl_curiosity.{platform}.db.core")
    if getattr(database_module, "results", None) is None:
        return None
    return database_module.SCHEMA


def traced_records(platform, item):
    """What records() returns on the entity's samples: tables with fields, ids only, lookups."""
    from .results import Ref, Seen

    module = importlib.import_module(f"fl_curiosity.{platform}.kinds.{item.kind}")
    kinds = samples.registry(platform)
    versions, names, refs, lists, leads = set(), set(), set(), set(), set()
    for _, sample in samples.load(platform, item.kind):
        if "parse_error" in sample["expected"]:
            continue
        data = item.parse(samples.body_of(sample), sample["url"])
        for url in item.leads_to(data):
            target = kinds.kind_of(url)
            if target is not None:
                leads.add(target.kind)
        for record in module.records(data):
            if isinstance(record, Seen):
                (versions if record.row is not None else names).add(record.table)
                lists.update(record.lists or {})
            elif isinstance(record, Ref):
                refs.add(record.table)
    return versions, names - versions, refs, lists, leads


def schema_tables(schema):
    """(table, columns) of a schema.sql, in the order it creates them."""
    db = sqlite3.connect(":memory:")
    try:
        db.executescript(schema)
        names = [
            row[0]
            for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY rowid"
            )
        ]
        return [
            (name, [row[1] for row in db.execute(f'PRAGMA table_info("{name}")')]) for name in names
        ]
    finally:
        db.close()


def names_list(values):
    return ", ".join(f"`{name}`" for name in sorted(values)) or "—"


def render_layout(platform, schema):
    title = PLATFORMS[platform]
    kinds = importlib.import_module(f"fl_curiosity.{platform}.kinds")
    lines = [
        f"# Карта сущностей {title}",
        "",
        "<!-- Generated by fl_curiosity.entity_map from the code; do not edit by hand. -->",
        "",
        f"Сгенерировано из кода: реестр `{platform}/kinds/__init__.py`, схема"
        f" `{platform}/db/schema.sql`, образцы `tests/fixtures/{platform}/samples/`."
        " Обновление: `python -X utf8 -B fl-curiosity/run.py --module fl_curiosity.entity_map`.",
        "",
        "База — общее устройство `results.py`: у сущности `X` таблица `X` (id сайта, первый и"
        " последний показ) и `X_version` (поля колонками; новая строка только при изменении),"
        " списки версии — таблицы со ссылкой `version_id`, справочники по своему ключу;"
        " представление `X_current` — одна строка на id с текущей версией. Смысл колонок —"
        f" комментарии в `{platform}/db/schema.sql`.",
        "",
        "## Страницы",
        "",
        "Одна страница — один файл `kinds/<страница>.py` и одна строка в `ENTITIES`"
        " (порядок строк — порядок сопоставления URL). Контракт: `kind.py`. Таблицы — что"
        " `records` вернул на образцах.",
        "",
        "| Страница | Файл | Задача очереди | Версии | Только id | Списки | Справочники | Ведёт к"
        " | Образцы |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for item in kinds.ENTITIES:
        versions, names, refs, lists, leads = traced_records(platform, item)
        count = len(samples.load(platform, item.kind))
        lines.append(
            f"| `{item.kind}` | [{platform}/kinds/{item.kind}.py](../{platform}/kinds/"
            f"{item.kind}.py) | `{item.task}` | {names_list(versions)} | {names_list(names)} |"
            f" {names_list(lists)} | {names_list(refs)} | {names_list(leads)} |"
            f" {count or '**нет**'} |"
        )
    lines.append("")
    for item in kinds.ENTITIES:
        module = getattr(kinds, item.kind)
        doc = (module.__doc__ or "").strip().split("\n\n")[0].replace("\n", " ")
        lines.append(f"- **`{item.kind}`** — {cell(doc)}")
    lines += ["", "## Таблицы", "", "| Таблица | Колонки |", "|---|---|"]
    for name, columns in schema_tables(schema):
        lines.append(f"| `{name}` | {cell(', '.join(columns))} |")
    return "\n".join(lines).rstrip() + "\n"


def render(platform):
    title = PLATFORMS[platform]
    layout = layout_schema(platform)
    if layout is not None:
        return render_layout(platform, layout)
    schema = schema_file(platform)
    tables = describe_schema(schema)
    table_names = [table["name"] for table in tables]
    entities = describe_entities(platform, table_names)
    owned = {name for entity in entities for name in entity["tables"]}
    route_title = "Задача очереди" if platform in samples.PLATFORMS else "Путь URL"
    lines = [
        f"# Карта сущностей {title}",
        "",
        "<!-- Generated by fl_curiosity.entity_map from the code; do not edit by hand. -->",
        "",
        f"Сгенерировано из кода: реестр `{platform}/kinds/__init__.py`, схема базы"
        f" `{schema.relative_to(REPO_ROOT).as_posix()}`, образцы"
        f" `tests/fixtures/{platform}/samples/`. Обновление:"
        " `python -X utf8 -B fl-curiosity/run.py --module fl_curiosity.entity_map`.",
        "",
        "## Сущности",
        "",
        "Одна сущность — один файл `kinds/<сущность>.py` и одна строка в `ENTITIES`"
        " (порядок строк — порядок сопоставления URL). Контракт: `kind.py`."
        " «Пишет таблицы» — SQL в файле сущности и то, что её `save` записал на образцах;"
        " у сущности без образца видны только таблицы из её собственного SQL.",
        "",
        f"| Сущность | Файл | {route_title} | Пишет таблицы | Ведёт к | Образцы |",
        "|---|---|---|---|---|---|",
    ]
    for entity in entities:
        lines.append(
            "| `{kind}` | [{file}](../{file}) | {route} | {tables} | {leads} | {samples} |".format(
                kind=entity["kind"],
                file=entity["file"],
                route=f"`{entity['route']}`",
                tables=", ".join(f"`{name}`" for name in entity["tables"]) or "—",
                leads=", ".join(f"`{name}`" for name in entity["leads"]) or "—",
                samples=len(entity["samples"]) or "**нет**",
            )
        )
    lines += [""]
    for entity in entities:
        lines += [f"- **`{entity['kind']}`** — {cell(entity['doc'])}"]
    shared = [name for name in table_names if name not in owned]
    lines += [
        "",
        "Таблицы, которые не пишет напрямую ни одна сущность (общие записи `db/core.py`,"
        " журналы, служебные): " + (", ".join(f"`{name}`" for name in shared) or "—") + ".",
        "",
        "## Связи таблиц",
        "",
        "```mermaid",
        "erDiagram",
    ]
    for table in tables:
        for target, column, to in table["links"]:
            lines.append(f'    {target} ||--o{{ {table["name"]} : "{column} → {to}"')
    for table in tables:
        lines.append(f"    {table['name']} {{")
        for column, kind, constraints, _ in table["columns"]:
            keys = [key for key in ("PK", "FK") if any(c.startswith(key) for c in constraints)]
            kind = re.sub(r"[^A-Za-z0-9_]", "_", kind) or "ANY"
            lines.append(f"        {kind} {column}" + (" " + ",".join(keys) if keys else ""))
        lines.append("    }")
    lines += ["```", "", "## Таблицы", ""]
    for table in tables:
        lines += [f"### `{table['name']}`", ""]
        if table["note"]:
            lines += [cell(table["note"]), ""]
        writers = [entity["kind"] for entity in entities if table["name"] in entity["tables"]]
        if writers:
            lines += ["Пишут: " + ", ".join(f"`{name}`" for name in writers) + ".", ""]
        for keys in table["unique"]:
            lines += ["Уникально: (" + ", ".join(keys) + ").", ""]
        lines += ["| Поле | Тип | Ограничения | Описание |", "|---|---|---|---|"]
        for column, kind, constraints, note in table["columns"]:
            lines.append(
                f"| `{column}` | {kind or '—'} | {cell(', '.join(constraints))} | {cell(note)} |"
            )
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--check", action="store_true", help="compare only; exit 1 if stale")
    parser.add_argument("--platform", choices=sorted(PLATFORMS))
    args = parser.parse_args(argv)
    stale = []
    for platform in [args.platform] if args.platform else PLATFORMS:
        path = MAPS / f"{platform}.md"
        text = render(platform)
        current = path.read_text(encoding="utf-8") if path.exists() else None
        if current == text:
            continue
        stale.append(path.relative_to(REPO_ROOT).as_posix())
        if not args.check:
            path.write_text(text, encoding="utf-8", newline="\n")
    print(("stale: " if args.check else "written: ") + (", ".join(stale) or "none"))
    if args.check and stale:
        sys.exit(1)


if __name__ == "__main__":
    main()
