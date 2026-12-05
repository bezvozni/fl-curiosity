from pathlib import Path

SCHEMA = Path(__file__).resolve().parent / "schema.sql"


def save_project_categories(db, project_record_id, categories):
    if (
        not isinstance(categories, list)
        or not categories
        or any(type(value) is not int or value <= 0 for value in categories)
    ):
        raise ValueError("Project must have a nonempty list of positive category IDs")
    for identity in dict.fromkeys(categories):
        record_id = db.execute("INSERT INTO records DEFAULT VALUES").lastrowid
        db.execute(
            "INSERT INTO project_categories(record_id, project_record_id, category_id) VALUES (?, ?, ?)",
            (record_id, project_record_id, identity),
        )


def known_project_categories(db, project_id):
    row = db.execute(
        """
        SELECT p.record_id FROM projects p
        WHERE p.project_id=? AND EXISTS (
            SELECT 1 FROM project_categories c WHERE c.project_record_id=p.record_id)
        ORDER BY p.record_id DESC LIMIT 1
    """,
        (project_id,),
    ).fetchone()  # Берём один последний известный набор, не объединяем всю историю.
    if row is None:
        return None, []
    return row[0], [
        item[0]
        for item in db.execute(
            "SELECT category_id FROM project_categories WHERE project_record_id=? ORDER BY record_id",
            (row[0],),
        )
    ]


def migrate_project_categories(db):
    schema = SCHEMA.read_text(encoding="utf-8")
    for statement in schema.split(";"):
        if statement.strip().startswith(
            (
                "CREATE TABLE IF NOT EXISTS project_categories (",
                "CREATE INDEX IF NOT EXISTS project_categories_category ",
            )
        ):
            db.execute(statement)
    if "category_id" not in {row[1] for row in db.execute("PRAGMA table_info(projects)")}:
        return
    rows = db.execute("""
        SELECT p.record_id, p.category_id, r.created_at
        FROM projects p JOIN records r ON r.id=p.record_id
        WHERE p.category_id IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM project_categories c
            WHERE c.project_record_id=p.record_id AND c.category_id=p.category_id)
    """).fetchall()
    for project_record_id, category_id, created_at in rows:
        record_id = db.execute(
            "INSERT INTO records(created_at) VALUES (?)", (created_at,)
        ).lastrowid
        db.execute(
            "INSERT INTO project_categories VALUES (?, ?, ?)",
            (record_id, project_record_id, category_id),
        )
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("Foreign key check failed during category migration")
    db.execute("DROP INDEX IF EXISTS projects_category_id")
    db.execute(
        "ALTER TABLE projects DROP COLUMN category_id"
    )  # В той же транзакции после переноса всех известных связей.
