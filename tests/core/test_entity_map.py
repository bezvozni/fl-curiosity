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


if __name__ == "__main__":
    unittest.main()
