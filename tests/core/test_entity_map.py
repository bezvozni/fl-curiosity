"""The entity maps in entity-map/ match the code (fl_curiosity.entity_map).

When this fails, regenerate: run.py --module fl_curiosity.entity_map, and commit entity-map/.
"""

import unittest

from fl_curiosity import entity_map


class EntityMapTests(unittest.TestCase):
    def test_maps_are_generated_from_the_current_code(self):
        for platform in entity_map.PLATFORMS:
            with self.subTest(platform=platform):
                path = entity_map.MAPS / f"{platform}.md"
                self.assertEqual(
                    path.read_text(encoding="utf-8"),
                    entity_map.render(platform),
                    f"{path.name} is stale: run fl_curiosity.entity_map",
                )

    def test_schema_comments_describe_tables_and_columns(self):
        tables, columns = entity_map.comments(
            "-- Jobs seen.\nCREATE TABLE jobs (\n    id TEXT PRIMARY KEY, -- Upwork id\n);\n"
        )
        self.assertEqual({"jobs": "Jobs seen."}, tables)
        self.assertEqual({("jobs", "id"): "Upwork id"}, columns)


if __name__ == "__main__":
    unittest.main()
